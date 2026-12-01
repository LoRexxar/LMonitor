"""以开怪为零点对照同一首领的各次尝试。"""
from collections import Counter, defaultdict
from itertools import groupby
from math import ceil
from pathlib import PurePath
from urllib.parse import urlencode

from django.urls import reverse
from django.utils.text import Truncator

from botend.services import combat_boss_mechanics
from botend.services import combat_log_analysis as analysis
from botend.services import combat_log_localization as localization
from botend.services.combat_log_facts import DAMAGE
from botend.services.combat_replay_activity import boss_groups

COLORS = ("#3483cf", "#d37818", "#138b78", "#a36bc4", "#c5536b", "#6b8b34")
PHASE_GAP_MS = 15_000


def fields(query, *omit):
    return [(k, v) for k, values in query.lists() if k not in omit for v in values]


def link(params, **changes):
    q = params.copy()
    for k, v in changes.items():
        if v is None:
            q.pop(k, None)
        else:
            q[k] = v
    return "?" + q.urlencode()


def clock(ms):
    minutes, seconds = divmod(ms // 1000, 60)
    return f"{minutes}:{seconds:02d}"


def health(db, s):
    bosses = boss_groups(db, s["report"], s).get(-s["id"], [])
    if not bosses:
        return []
    tables = ["sample"]
    if s["report"].summary.get("state_revision", 0) >= 1:
        tables.append("replay_hp")
    marks = ",".join("?" for _ in bosses)
    condition = f"actor IN ({marks}) AND line BETWEEN ? AND ? AND ms BETWEEN ? AND ? AND maximum>0 AND hp BETWEEN 0 AND maximum"
    sources = [f"SELECT actor,ms,line,hp,maximum FROM {table} WHERE {condition}" for table in tables]
    origin = s["start_ms"]
    bucket = max(1000, ceil(s["duration_ms"] / 450))
    bounds = (*bosses, s["start_line"], s["end_line"], origin, s["observed_end"])
    rows = db.execute(f"""WITH samples AS ({' UNION ALL '.join(sources)}),
        first_pts AS (
            SELECT actor,(ms-?)/? AS tick,MIN(ms) AS ms,100.0*hp/maximum AS pct,MAX(maximum) AS max_hp
            FROM samples GROUP BY actor,tick
        ),
        last_pts AS (
            SELECT actor,(ms-?)/? AS tick,MAX(ms) AS ms,100.0*hp/maximum AS pct
            FROM samples GROUP BY actor,tick
        )
        SELECT f.actor,a.name,a.guid,f.ms AS ms1,f.pct AS pct1,l.ms AS ms2,l.pct AS pct2,f.max_hp
        FROM first_pts f JOIN last_pts l ON l.actor=f.actor AND l.tick=f.tick
        JOIN actor a ON a.id=f.actor
        ORDER BY f.actor,f.tick""", (*bounds * len(sources), origin, bucket, origin, bucket))
    actors = []
    for _, grouped in groupby(rows, key=lambda row: row["actor"]):
        data = list(grouped)
        first = data[0]
        points = []
        for r in data:
            points.append((r["ms1"], r["pct1"]))
            if r["ms2"] != r["ms1"] or r["pct2"] != r["pct1"]:
                points.append((r["ms2"], r["pct2"]))
        actors.append(dict(name=first["name"], unit=localization.npc_id(first["guid"]) or first["name"],
                           max_hp=max(r["max_hp"] for r in data),
                           start=data[0]["ms1"], end=data[-1]["ms2"],
                           points=points))
    if not actors:
        return []
    largest = max(actors, key=lambda actor: actor["max_hp"])
    counts = Counter(actor["unit"] for actor in actors)
    main = [actor for actor in actors
            if counts[actor["unit"]] < 2 and actor["max_hp"] >= largest["max_hp"] * 0.25]
    damaged = []
    for actor in main:
        percentages = [pct for _, pct in actor["points"]]
        if max(percentages) - min(percentages) >= 1:
            damaged.append(actor)
    return phase_curves(damaged or main or [largest], s["start_ms"], max(1000, ceil(s["duration_ms"] / 450)))


def phase_curves(actors, origin, bucket):
    segments = []
    for actor in actors:
        points = actor["points"]
        start = 0
        trough_idx = 0
        recovering = False
        for i in range(1, len(points)):
            ms, pct = points[i]
            trough_ms, trough_pct = points[trough_idx]
            recovery = pct - trough_pct
            if recovering and recovery >= 0:
                trough_idx = i
                continue
            recovering = False
            if pct <= trough_pct:
                trough_idx = i
            elif (trough_pct <= 55 and recovery >= 25
                  or ms - points[i-1][0] >= 30_000 and recovery >= 15):
                segments.append((actor, points[start:trough_idx + 1], trough_ms, start > 0))
                start = trough_idx + 1
                # Track the rise until health starts falling again.
                trough_idx = i
                recovering = True
        segments.append((actor, points[start:], actor["end"], start > 0))

    curves = []
    phase = 0
    active = []
    phase_start = origin
    for actor, points, end, reset in sorted(segments, key=lambda segment: segment[1][0][0]):
        start = points[0][0] if reset else actor["start"]
        initial = points[0][1]
        synchronized = reset and any(
            other_reset and other["unit"] != actor["unit"] and start - other_start < PHASE_GAP_MS
            for other, other_start, other_reset in active
        )
        different = all(other["unit"] != actor["unit"] for other, _, _ in active)
        retired = all(other["last_ms"] < start or other["zero_ms"] is not None and other["zero_ms"] <= start
                      for other, _, _ in active)
        late = start - phase_start >= PHASE_GAP_MS and initial >= 85
        if not synchronized and (reset or retired or (different and late)):
            phase += 1
            phase_start = start
            active = []
        # Detect resets and minima before sampling the chart, including multiple events in one bucket.
        sampled = [list(group)[-1] for _, group in groupby(points, key=lambda point: (point[0] - start) // bucket)]
        if sampled[0] != points[0]:
            sampled.insert(0, points[0])
        peak_idx = max(range(len(points)), key=lambda i: points[i][1]) if reset else 0
        combat_points = points[peak_idx:]
        curve = dict(name=actor["name"], unit=actor["unit"], phase=f"P{phase}",
                     start_sec=(start-origin)/1000, end_sec=(end-origin)/1000,
                     last_ms=end, zero_ms=next((ms for ms, pct in combat_points if pct == 0), None),
                     minimum=min(pct for _, pct in combat_points),
                     points=[[(ms-origin)/1000, round(pct, 2)] for ms, pct in sampled])
        active.append((curve, start, reset))
        curves.append(curve)
    return curves


def death_rows(db, s, limit):
    return db.execute("""SELECT f.line,f.ms,f.dst,a.name
        FROM fact f JOIN actor a ON a.id=f.dst
        WHERE f.boss=? AND f.line BETWEEN ? AND ? AND f.kind='UNIT_DIED' AND a.family='Player' AND f.ms>=?
        ORDER BY f.ms,f.line LIMIT ?""",
        (s["id"], s["start_line"], s["end_line"], s["start_ms"], limit)).fetchall()


def attempt_progress(db, s):
    origin = s["start_ms"]
    end = s["end_ms"]
    if end is None:
        end = db.execute("SELECT MAX(ms) FROM fact WHERE boss=? AND line BETWEEN ? AND ?",
                         (s["id"], s["start_line"], s["end_line"])).fetchone()[0]
    s["observed_end"] = max(end or origin, origin)
    s["duration_ms"] = s["observed_end"] - origin
    s["duration_label"] = clock(s["duration_ms"])
    s["curves"] = localization.cached(s["report"], f"boss-review-hp-v3:{s['id']}", lambda: health(db, s))
    milestones = []
    for phase, grouped in groupby(s["curves"], key=lambda curve: curve["phase"]):
        group = list(grouped)
        lowest = min(group, key=lambda curve: curve["minimum"])
        milestones.append(dict(phase=phase, name=lowest["name"], start_sec=group[0]["start_sec"],
                               end_sec=max(curve["end_sec"] for curve in group),
                               min_hp=round(lowest["minimum"], 1)))
    last = milestones[-1] if milestones else None
    kill = s["result"] == "击杀"
    hp = last["min_hp"] if last else None
    label = "击杀" if kill else "血量未观测"
    if last and not kill:
        name = f"{last['name']} " if len(milestones) > 1 else ""
        label = f"{last['phase']} · {name}{hp:.1f}%"
    s.update(stage_index=len(milestones), stage_boss=last["name"] if last else "", stage_hp=hp,
             stage_label=label, phase_milestones=milestones,
             progress_key=(int(kill), len(milestones), -hp if hp is not None else -100, s["duration_ms"]/1000))

    def first_death():
        rows = death_rows(db, s, 1)
        return [rows[0]["name"], clock(rows[0]["ms"] - origin)] if rows else []

    s["first_death"] = localization.cached(s["report"], f"boss-review-first-death:{s['id']}", first_death)


def early_deaths(db, s):
    report = s["report"].pk
    origin = s["start_ms"]
    damage = sorted(DAMAGE)
    marks = ",".join("?" for _ in damage)
    deaths = []
    for line, ms, actor, name in death_rows(db, s, 3):
        hit = db.execute(f"""SELECT f.spell,a.name,f.amount FROM fact f LEFT JOIN ability a ON a.id=f.spell
            WHERE f.boss=? AND f.dst=? AND f.line>=? AND f.line<?
                AND f.ms BETWEEN ? AND ? AND f.kind IN ({marks})
            ORDER BY f.ms DESC,f.line DESC LIMIT 1""",
            (s["id"], actor, s["start_line"], line, max(origin, ms-10_000), ms, *damage)).fetchone()
        offset = ms - origin
        phase = next((m["phase"] for m in reversed(s["phase_milestones"]) if m["start_sec"] <= offset/1000), "—")
        spell, spell_name, amount = hit if hit else (None, None, None)
        deaths.append(dict(name=name, phase=phase, ms=offset, time=clock(offset), spell=spell,
                           spell_name=spell_name or spell, amount=amount,
                           review=reverse("combat_review", args=[report, s["id"], "death", line]),
                           replay=reverse("combat_replay", args=[report, s["id"]]) + f"?t={offset}"))
    return deaths


def fatal_skills(shown):
    by_spell = defaultdict(list)
    total = 0
    for s in shown:
        for death in s["early_deaths"]:
            total += 1
            if death["spell"] is not None:
                by_spell[death["spell"]].append(death)
    top = sorted(by_spell.values(), key=lambda deaths: (-len(deaths), deaths[0]["spell_name"]))[:10]
    return [
        dict(name=deaths[0]["spell_name"], count=len(deaths), share=100*len(deaths)/total,
             phase=Counter(d["phase"] for d in deaths).most_common(1)[0][0],
             time=clock(sum(d["ms"] for d in deaths) // len(deaths)))
        for deaths in top
    ]


def _mechanic_comparison(shown):
    core, seen = {}, set()
    attempts = []
    for sample in shown:
        summary = sample["mechanics"]
        by_id = {item["id"]: item for item in summary["items"]}
        attempts.append((sample, summary, by_id))
        for key, item in by_id.items():
            core.setdefault(key, item)
            if item["status"] != "unseen":
                seen.add(key)
    priority = {"critical": 0, "important": 1, "info": 2}
    columns = sorted(core.values(), key=lambda item: (item["source"] != "custom", priority[item["severity"]],
                                                       item["id"] not in seen))[:8]
    rows = [dict(number=sample["number"], fail_total=summary["fail_total"], warn_total=summary["warn_total"],
                 url=sample["url"] + "&panel=mechanics", cells=[by_id.get(item["id"]) for item in columns])
            for sample, summary, by_id in attempts]
    return dict(columns=columns, rows=rows)


def comparison(samples, params):
    brackets = sorted({s["key_bracket"] for s in samples})
    bracket = params.get("bracket", brackets[0] if brackets else "")
    all_levels = params.get("panel") == "dungeon_boss" and bracket == "all"
    if brackets and not all_levels and bracket not in brackets:
        raise ValueError("所选钥匙层数或词缀不在当前首领范围中。")
    kept, excluded = analysis.unique_attempts([s for s in samples if all_levels or s["key_bracket"] == bracket])
    ctx = dict(excluded_attempts=excluded, bracket=bracket, brackets=brackets,
               bracket_fields=fields(params, "bracket", "base", "attempt", "compare_attempt", "phase"))
    if not kept:
        return ctx

    kept.sort(key=lambda s: (s["start_ms"], str(s["report"].pk), s["id"]))
    reports = defaultdict(list)
    for number, s in enumerate(kept, 1):
        s.update(key=f"{s['report'].pk}.{s['start_line']}", number=number)
        reports[s["report"].pk].append(s)
    for report_samples in reports.values():
        with analysis.database(report_samples[0]["report"]) as db:
            for s in report_samples:
                attempt_progress(db, s)
                if len(reports) > 1:
                    s["short_source"] = Truncator(PurePath(s["source_log"]).stem).chars(24)

    ranked = sorted(kept, key=lambda s: s["progress_key"], reverse=True)
    keys = {s["key"]: s for s in ranked}
    base_key = params.get("base")
    if base_key and base_key not in keys:
        raise ValueError("所选基准场次不在当前范围内。")
    wanted = set(params.getlist("compare_attempt") or params.getlist("attempt"))
    selected = [s for s in ranked if s["key"] in wanted] if wanted else ranked
    base = keys.get(base_key) or (selected or ranked)[0]
    others = [s for s in selected if s is not base]
    shown = [base, *(others if wanted else others[:5])]
    shown_keys = {s["key"] for s in shown}
    charts = []
    shown_reports = defaultdict(list)
    for i, s in enumerate(shown):
        s["color"] = COLORS[i % len(COLORS)]
        shown_reports[s["report"].pk].append(s)
        charts.extend(dict(number=s["number"], color=s["color"], phase=c["phase"], name=c["name"],
                           points=c["points"]) for c in s["curves"])
    for report_samples in shown_reports.values():
        with analysis.database(report_samples[0]["report"]) as db:
            for s in report_samples:
                s["early_deaths"] = early_deaths(db, s)
                s["mechanics"] = localization.cached(
                    s["report"], f"boss-mechanics-v2:{s['id']}", lambda: combat_boss_mechanics.attempt_summary(db, s)
                )

    groups = []
    for (kill, phase), grouped in groupby(ranked, key=lambda s: (1, 0) if s["result"] == "??" else (0, s["stage_index"])):
        group = list(grouped)
        key = "kill" if kill else f"P{phase}" if phase else "unobserved"
        label = "击杀" if kill else "止步 P1" if phase == 1 else f"进入 P{phase}" if phase else "血量未观测"
        groups.append(dict(key=key, label=label, attempts=group))
    active = params.get("phase", "")
    if not any(group["key"] == active for group in groups):
        active = ""
    for i, group in enumerate(groups):
        group["open"] = group["key"] == active if active else i == 0
        group["hidden"] = bool(active and group["key"] != active)
        group["url"] = link(params, phase=group["key"]) + "#attempts"

    # The workspace applies attempt to its scope before calling comparison.
    # Keep the chooser in that scope with a comparison-specific selection.
    chooser_fields = fields(params, "base", "compare_attempt")
    restore_url = ""
    if params.getlist("attempt"):
        restored = params.copy()
        restored.pop("attempt")
        restored.setlist("compare_attempt", [s["key"] for s in shown])
        restore_url = "?" + restored.urlencode() + "#attempts"
    ctx.update(choices=kept, base=base, best=ranked[0],
               build=base["report"].summary["sessions"][base["session"]-1]["build"],
               groups=groups, active_phase=active, all_phases_url=link(params, phase=None) + "#attempts",
               chooser_fields=chooser_fields, restore_url=restore_url, shown=shown, shown_keys=shown_keys,
               charts=charts, duration=max(1, ceil(max(s["duration_ms"] for s in shown)/1000)),
               fatal_skills=fatal_skills(shown), mechanic_comparison=_mechanic_comparison(shown))
    return ctx

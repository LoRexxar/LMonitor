"""以开怪为零点对照同一首领的各次尝试。"""
from collections import Counter, defaultdict
from contextlib import ExitStack
from itertools import groupby
from math import ceil
from pathlib import PurePath
from urllib.parse import urlencode

from django.urls import reverse
from django.utils.text import Truncator

from botend.services import combat_boss_mechanics, combat_loading
from botend.services import combat_log_analysis as analysis
from botend.services import combat_log_localization as localization
from botend.services.combat_log_facts import DAMAGE
from botend.services.combat_replay_activity import boss_groups

COLORS = ("#3483cf", "#d37818", "#138b78", "#a36bc4", "#c5536b", "#6b8b34")
PHASE_GAP_MS = 15_000
ZERO_HP_PCT = 0.05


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
    return phase_curves(damaged or main or [largest], origin, bucket, encounter_id=s.get("game_id"))


def _health_segments(actor):
    points = actor["points"]
    start = trough_idx = 0
    first_zero_idx = 0 if points[0][1] < ZERO_HP_PCT else None
    peak_idx = None
    for i, (ms, pct) in enumerate(points[1:], 1):
        at_zero = pct < ZERO_HP_PCT
        if peak_idx is not None:
            peak = points[peak_idx][1]
            if pct >= peak:
                peak_idx = trough_idx = i
                continue
            if peak - pct < 15:
                if pct < points[trough_idx][1]:
                    trough_idx = i
                continue
            peak_idx = None
            trough_idx = i
            first_zero_idx = i if at_zero else None
            continue

        trough_pct = points[trough_idx][1]
        recovery = pct - trough_pct
        if pct <= trough_pct or (trough_pct < ZERO_HP_PCT and at_zero):
            trough_idx = i
            if at_zero and first_zero_idx is None:
                first_zero_idx = i
        elif (trough_pct <= 55 and recovery >= 25
              or trough_pct <= 1 and recovery >= 10
              or ms - points[i-1][0] >= 30_000 and recovery >= 15):
            cut_end = first_zero_idx if trough_pct < ZERO_HP_PCT and first_zero_idx is not None else trough_idx
            yield actor, points[start:cut_end + 1], points[cut_end][0], start > 0
            start = trough_idx + 1
            peak_idx = trough_idx = i
            first_zero_idx = None

    if peak_idx is None and first_zero_idx is not None and points[-1][1] < ZERO_HP_PCT:
        yield actor, points[start:first_zero_idx + 1], points[first_zero_idx][0], start > 0
    else:
        yield actor, points[start:], actor["end"], start > 0


def _phase_curve(segment, phase, origin, bucket, *, kind="combat", post_idx=None):
    points = segment["points"]
    start, end = segment["start"], segment["end"]
    peak_idx = segment["peak_idx"]
    if kind == "regen":
        points = points[:peak_idx + 1]
        end, minimum = points[-1]
        zero_ms = None
    else:
        if post_idx is not None:
            points = points[post_idx:]
            start = points[0][0]
            peak_idx = 0
        combat_points = points[peak_idx:]
        minimum = min(pct for _, pct in combat_points)
        zero_ms = next((ms for ms, pct in combat_points if pct < ZERO_HP_PCT), None)

    sampled = [list(group)[-1] for _, group in groupby(points, key=lambda point: (point[0] - start) // bucket)]
    if sampled[0] != points[0]:
        sampled.insert(0, points[0])
    return dict(name=segment["actor"]["name"], unit=segment["actor"]["unit"], phase=f"P{phase}", kind=kind,
                start_sec=(start-origin)/1000, end_sec=(end-origin)/1000, last_ms=end,
                zero_ms=zero_ms, minimum=minimum,
                points=[[(ms-origin)/1000, round(pct, 2)] for ms, pct in sampled])


def _regen_targets(group, encounter_id):
    resets = [segment for segment in group if segment["reset"]]
    if not any(
        segment["points"][segment["peak_idx"]][0] - segment["start"] >= 8_000
        and segment["peak_hp"] - segment["points"][0][1] >= 10
        for segment in resets
    ):
        return []
    if localization.canonical_encounter_id(encounter_id) == 3429:
        altar_target = next((segment for segment in group if str(segment["actor"]["unit"]) == "257911"), None)
        if altar_target is not None:
            return [altar_target]
    primary = min(resets, key=lambda segment: segment["peak_hp"])
    return [primary] if max(s["peak_hp"] for s in resets) - primary["peak_hp"] >= 15 else resets


def phase_curves(actors, origin, bucket, encounter_id=None):
    segments = (segment for actor in actors for segment in _health_segments(actor))
    raw_groups = []
    active = []
    phase_start = origin
    for actor, points, end, reset in sorted(segments, key=lambda segment: segment[1][0][0]):
        start = points[0][0] if reset else actor["start"]
        initial = points[0][1]
        synchronized = reset and any(
            other["reset"] and other["actor"]["unit"] != actor["unit"] and start - other["start"] < PHASE_GAP_MS
            for other in active
        )
        different = all(other["actor"]["unit"] != actor["unit"] for other in active)
        retired = all(other["end"] < start or other["zero_ms"] is not None and other["zero_ms"] <= start
                      for other in active)
        late = start - phase_start >= PHASE_GAP_MS and initial >= 85
        if not synchronized and (reset or retired or (different and late)):
            phase_start = start
            active = []
            raw_groups.append(active)
        peak_idx = max(range(len(points)), key=lambda i: points[i][1]) if reset else 0
        zero_ms = next((ms for ms, pct in points[peak_idx:] if pct < ZERO_HP_PCT), None)
        active.append(dict(actor=actor, points=points, start=start, end=end, reset=reset,
                           peak_idx=peak_idx, peak_hp=points[peak_idx][1], zero_ms=zero_ms))

    curves = []
    phase = 0
    for group in raw_groups:
        phase += 1
        targets = _regen_targets(group, encounter_id)
        if not targets:
            curves.extend(_phase_curve(segment, phase, origin, bucket) for segment in group)
            continue
        curves.extend(_phase_curve(segment, phase, origin, bucket, kind="regen") for segment in targets)
        primary = min(targets, key=lambda segment: segment["peak_hp"])
        regen_peak_ms = primary["points"][primary["peak_idx"]][0]
        post_indices = []
        entered_combat = False
        for segment in group:
            points, peak_idx = segment["points"], segment["peak_idx"]
            post_idx = peak_idx
            if abs(points[peak_idx][0] - regen_peak_ms) > 5_000:
                post_idx = next((i for i, (ms, _) in enumerate(points) if ms >= regen_peak_ms), len(points) - 1)
            post_indices.append(post_idx)
            post = points[post_idx:]
            if post[-1][0] - post[0][0] >= 3_000 and post[0][1] - min(pct for _, pct in post) >= 1.5:
                entered_combat = True
        if entered_combat:
            phase += 1
            ordered = sorted(zip(group, post_indices),
                             key=lambda item: (item[0]["actor"]["start"], item[0]["actor"]["name"]))
            curves.extend(_phase_curve(segment, phase, origin, bucket, post_idx=post_idx)
                          for segment, post_idx in ordered)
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
    s["curves"] = localization.cached(s["report"], f"boss-review-hp-v6:{s['id']}", lambda: health(db, s), persistent=True)
    milestones = []
    for phase, grouped in groupby(s["curves"], key=lambda curve: curve["phase"]):
        group = list(grouped)
        start_sec = min(curve["start_sec"] for curve in group)
        end_sec = max(curve["end_sec"] for curve in group)
        if all(curve.get("kind") == "regen" for curve in group):
            primary = min(group, key=lambda curve: curve["minimum"])
            hp = round(primary["minimum"], 1)
            milestones.append(dict(phase=phase, name=f"{primary['name']}（复活回血）",
                                   start_sec=start_sec, end_sec=end_sec, min_hp=hp,
                                   hp_label=f"回血至 {hp:.1f}%", kind="regen", targets=[(primary["name"], hp)]))
        elif len(group) > 1:
            targets = [(curve["name"], round(curve["minimum"], 1)) for curve in group]
            average = round(sum(curve["minimum"] for curve in group) / len(group), 1)
            milestones.append(dict(phase=phase, name=" + ".join(name for name, _ in targets),
                                   start_sec=start_sec, end_sec=end_sec, min_hp=average,
                                   hp_label=" / ".join(f"{hp:.1f}%" for _, hp in targets), kind="multi", targets=targets))
        else:
            only = group[0]
            milestones.append(dict(phase=phase, name=only["name"], start_sec=start_sec,
                                   end_sec=end_sec, min_hp=round(only["minimum"], 1)))
    last = milestones[-1] if milestones else None
    kill = s["result"] == "击杀"
    hp = last["min_hp"] if last else None
    kind = last.get("kind") if last else None
    label = "击杀" if kill else "血量未观测"
    if last and not kill:
        if kind == "regen":
            target_name = last["targets"][0][0]
            label = f"{last['phase']} · 复活{target_name}（{last['hp_label']}）"
        elif kind == "multi":
            targets_label = " / ".join(f"{name} {value:.1f}%" for name, value in last["targets"])
            label = f"{last['phase']} · {targets_label}"
        else:
            name = f"{last['name']} " if len(milestones) > 1 else ""
            label = f"{last['phase']} · {name}{hp:.1f}%"
    if kind == "regen":
        progress_key = (int(kill), len(milestones), 0, round(last["end_sec"] - last["start_sec"], 1), -hp)
    else:
        progress_key = (int(kill), len(milestones), 1, -hp if hp is not None else -100, s["duration_ms"]/1000)
    s.update(stage_index=len(milestones), stage_boss=last["name"] if last else "", stage_hp=hp,
             stage_label=label, phase_milestones=milestones, progress_key=progress_key)

    def first_death():
        rows = death_rows(db, s, 1)
        return [rows[0]["name"], clock(rows[0]["ms"] - origin)] if rows else []

    s["first_death"] = localization.cached(s["report"], f"boss-review-first-death:{s['id']}", first_death, persistent=True)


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
    with ExitStack() as stack:
        combat_loading.message("正在计算各场首领血线与阶段进度…")
        connections = {}
        for report_id, report_samples in reports.items():
            db = connections[report_id] = stack.enter_context(analysis.database(report_samples[0]["report"]))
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
        for i, s in enumerate(shown):
            s["color"] = COLORS[i % len(COLORS)]
            charts.extend(dict(number=s["number"], color=s["color"], phase=c["phase"], name=c["name"],
                               points=c["points"]) for c in s["curves"])
        combat_loading.message("正在汇总重点场次的早期减员与机制检查…")
        for s in shown:
            db = connections[s["report"].pk]
            s["early_deaths"] = early_deaths(db, s)
            s["mechanics"] = localization.cached(
                s["report"], f"boss-mechanics-v4:{s['id']}",
                lambda: combat_boss_mechanics.attempt_summary(db, s), persistent=True,
            )

    groups = []
    for (kill, phase), grouped in groupby(ranked, key=lambda s: (1, 0) if s["result"] == "击杀" else (0, s["stage_index"])):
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

"""按战斗范围批量读取事件，执行专属规则、冒险手册和日志机制检查。"""

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from heapq import nsmallest
from itertools import chain
from json import dumps, loads
from math import hypot
from pathlib import Path
import re
from urllib.parse import urlencode

from django.urls import reverse

from botend.journal_models import JournalEncounter, JournalState
from botend.services import combat_mechanic_guide, combat_replay_activity
from botend.services import combat_log_analysis as analysis
from botend.services import combat_log_localization as localization
from botend.services.combat_log_facts import DAMAGE

_RULES = Path(__file__).resolve().parents[1] / "data" / "combat_mechanics" / "boss_rules.json"
_AURA = ("SPELL_AURA_APPLIED", "SPELL_AURA_APPLIED_DOSE", "SPELL_AURA_REMOVED", "SPELL_AURA_REFRESH")
_KINDS = (*sorted(DAMAGE), *_AURA, "SPELL_DISPEL", "SPELL_CAST_SUCCESS", "UNIT_DIED")
_FALLBACK_DAMAGE = tuple(sorted(DAMAGE - {"SWING_DAMAGE"}))
_STATUS = {"fail": "失误", "warn": "告警", "pass": "正常", "recorded": "已观测", "unseen": "未触发"}
_ORDER = {status: index for index, status in enumerate(_STATUS)}
_SEVERITY = {"critical": 0, "important": 1, "info": 2}
_ROLE_NAMES = {"tank": "坦克", "healer": "治疗", "dps": "输出"}
_STAGE = re.compile(r"阶段|^P\d|^Phase\b", re.IGNORECASE)
_LIMIT = (1 << 63) - 1
_WCL_RAID_DIFFICULTY = {1: 17, 2: 14, 3: 14, 4: 15, 5: 16}


@lru_cache(maxsize=1)
def _rules():
    return loads(_RULES.read_text(encoding="utf-8"))


def _marks(values):
    return ",".join("?" for _ in values)


def _clock(ms):
    minutes, seconds = divmod(ms // 1000, 60)
    return f"{minutes}:{seconds:02d}.{ms % 1000:03d}"


def _notable(tags):
    return any(tag in ("致命", "可打断") or tag.startswith("可驱散") for tag in tags)


def _resolve_encounter(raw_id):
    eid = localization.number(raw_id)
    return eid if str(eid) in _rules() else localization.canonical_encounter_id(eid)


def _wcl_boss(report, fight):
    sessions = report.summary.get("sessions") or [{}]
    return fight["kind"] == "首领" and (hasattr(report, "wcl_source") or sessions[0].get("format") == "WCL")


def _resolve_difficulty(report, fight):
    level = localization.number(fight["level"])
    return _WCL_RAID_DIFFICULTY.get(level, level) if _wcl_boss(report, fight) else level


def _journal(encounter, difficulty, *, raw_encounter=None, strict_difficulty=False, handbook=None):
    release = JournalState.objects.filter(pk="wow-zhCN").values_list("active_release_id", flat=True).first()
    if not release or not encounter:
        return None
    encounter_ids = {encounter, raw_encounter} if raw_encounter else {encounter}
    payloads = {}
    for payload in JournalEncounter.objects.filter(
        instance__release_id=release, payload__dungeon_encounter_id__in=encounter_ids
    ).values_list("payload", flat=True):
        payloads.setdefault(localization.number(payload["dungeon_encounter_id"]), payload)
    payload = payloads.get(raw_encounter, payloads.get(encounter))
    if payload is None:
        return None
    sections = payload.get("sections", ())
    if strict_difficulty:
        visible = [s for s in sections if not s.get("difficulty_ids")
                   or difficulty in map(localization.number, s["difficulty_ids"])]
    else:
        matched = [s for s in sections if difficulty in map(localization.number, s.get("difficulty_ids", ()))]
        visible = matched if any(localization.number(s.get("spell_id")) for s in matched) else sections
    parents = {section["id"]: section for section in sections}

    def phase(section):
        chain = []
        while section:
            title = section.get("title", "")
            if title and not localization.number(section.get("spell_id")) and section.get("type") != 3:
                chain.append(title)
            section = parents.get(section.get("parent"))
        chain.reverse()
        return next((title for title in chain if _STAGE.search(title)), chain[0] if chain else "全程")

    def text(section):
        descriptions = section.get("descriptions") or {}
        return (descriptions.get(str(difficulty)) or descriptions.get("0") or "").strip()

    tips = defaultdict(list)
    if handbook is not None:
        for section in visible:
            if section.get("type") == 3 and section.get("roles"):
                for line in text(section).splitlines():
                    for name in re.findall(r"\[([^\]]+)\]", line):
                        tips[name].append(line.lstrip("• ").replace("[", "").replace("]", ""))

    result = {}
    for section in visible:
        spell = localization.number(section.get("spell_id"))
        if not spell:
            continue
        tags = list(section.get("tags", ()))
        descriptions = section.get("descriptions") or {}
        title = section.get("title") or str(spell)
        kind = "interrupt" if "可打断" in tags else "dispel" if any(t.startswith("可驱散") for t in tags) else "observed"
        severity = "critical" if "致命" in tags else "important" if (
            kind != "observed" or any(t in tags for t in ("重要", "高难度机制"))
        ) else "info"
        hint = text(section)
        rule = dict(id=f"journal-{spell}", title=title, phase=phase(section), check_type=kind, severity=severity,
                    tags=tags, roles=list(section.get("roles", ())), descriptions=descriptions,
                    spells=[str(spell)], spell_names=[title], source="journal", summary_hint=hint)
        if spell not in result or _SEVERITY[severity] < _SEVERITY[result[spell]["severity"]]:
            result[spell] = rule
            if handbook is not None:
                handbook[str(spell)] = dict(title=title, text=hint, icon=section.get("icon"),
                                             tip=" ".join(dict.fromkeys(tips[title])), roles=rule["roles"])
    return list(result.values())


class SpellCatalog:
    def __init__(self, db):
        self.names = {}
        self.aliases = defaultdict(set)
        for spell, name, raw in db.execute("SELECT a.id,a.name,r.name FROM main.ability r JOIN ability a ON a.id=r.id"):
            self.names[spell] = name
            for alias in (name, raw):
                if alias and localization.chinese(alias):
                    self.aliases[alias.strip()].add(spell)

    def resolve(self, rule, *, punish=False, reserved=()):
        ids, names = ("punish_spells", "punish_names") if punish else ("spells", "spell_names")
        explicit = set(rule.get(ids, ())) & self.names.keys()
        aliases = set().union(*(self.aliases.get(name, ()) for name in rule.get(names, ())))
        return explicit | (aliases - set(reserved))


def _opportunities(db, bounds, spells, fallback):
    if not spells and not fallback:
        return []
    clause = "" if fallback else "AND o.spell IN (SELECT value FROM json_each(?))"
    args = () if fallback else (dumps(sorted(spells)),)
    return [dict(r) for r in db.execute(f"""
        SELECT o.line,o.spell,o.outcome,f.ms,f.src,f.dst,r.src responder
        FROM opportunity o INDEXED BY opportunity_boss JOIN fact f ON f.line=o.line
        JOIN main.actor s ON s.id=f.src AND s.family IN ('Creature','Vehicle')
        LEFT JOIN fact r ON r.line=o.response_line AND r.boss=o.boss AND r.line BETWEEN ? AND ?
        WHERE o.boss=? AND o.line BETWEEN ? AND ? AND f.ms BETWEEN ? AND ? {clause}
        ORDER BY f.ms,f.line
    """, (*bounds[1:3], *bounds, *args))]


def _facts(db, report, bounds, spells, fallback):
    selected = dumps(sorted(spells))
    cte, args = "", []
    if fallback:
        debuff = "f.kind='SPELL_AURA_APPLIED' AND f.aura_type='DEBUFF'" if report.summary.get("state_revision") else "0"
        cte = f"""WITH fallback AS (
            SELECT f.spell FROM fact f INDEXED BY fact_boss_time
            JOIN main.actor s ON s.id=f.src JOIN main.actor d ON d.id=f.dst
            WHERE f.boss=? AND f.line BETWEEN ? AND ? AND f.ms BETWEEN ? AND ?
              AND f.kind IN ({_marks(_FALLBACK_DAMAGE)},'SPELL_AURA_APPLIED')
              AND (f.kind!='SPELL_AURA_APPLIED' OR ({debuff}))
              AND s.family IN ('Creature','Vehicle') AND d.family='Player' AND f.src=f.credited
              AND f.spell NOT IN (SELECT value FROM json_each(?))
            GROUP BY f.spell ORDER BY COUNT(*) DESC,f.spell LIMIT 8
        )"""
        args.extend((*bounds, *_FALLBACK_DAMAGE, selected))
    fallback_spells = """OR (s.family IN ('Creature','Vehicle')
                AND (d.family='Player' OR f.kind='SPELL_CAST_SUCCESS')
                AND f.spell IN (SELECT spell FROM fallback))""" if fallback else ""
    aura = "f.aura_type,f.aura_stacks" if report.summary.get("state_revision") else "NULL aura_type,NULL aura_stacks"
    return [dict(r) for r in db.execute(f"""
        {cte}
        SELECT f.line,f.ms,f.src,f.dst,f.kind,f.spell,f.extra_spell,f.amount,f.dst_spec,{aura},
               s.family source_family,s.guid source_guid,d.family target_family
        FROM fact f INDEXED BY fact_boss_time
        LEFT JOIN main.actor s ON s.id=f.src LEFT JOIN main.actor d ON d.id=f.dst
        WHERE f.boss=? AND f.line BETWEEN ? AND ? AND f.ms BETWEEN ? AND ?
          AND f.kind IN ({_marks(_KINDS)})
          AND ((f.kind='UNIT_DIED' AND d.family IN ('Player','Creature','Vehicle'))
            OR (f.kind NOT IN ('UNIT_DIED','SPELL_DISPEL') AND (
                (s.family NOT IN ('Player','Pet') AND f.src=f.credited
                    AND (d.family='Player' OR (f.kind='SPELL_CAST_SUCCESS' AND s.family IN ('Creature','Vehicle')))
                    AND f.spell IN (SELECT value FROM json_each(?)))
                {fallback_spells}))
            OR (f.kind='SPELL_DISPEL' AND d.family='Player'
                AND f.extra_spell IN (SELECT value FROM json_each(?))))
        ORDER BY f.ms,f.line
    """, (*args, *bounds, *_KINDS, selected, selected))]


def _actors(db, ids):
    return {r["id"]: dict(r) for r in db.execute("""SELECT a.id,a.name,a.guid,a.family
        FROM json_each(?) j JOIN actor a ON a.id=j.value""", (dumps(sorted(ids - {None})),))}


def _positions(db, report, fight, bounds, moments):
    if not moments:
        return {}
    result = defaultdict(list)
    players = sorted(combat_replay_activity.player_ids(db, report, fight))
    # 只读行号上最近的一条，过旧或缺坐标就舍弃，避免为已阵亡玩家倒扫历史。
    sql = """
        SELECT s.actor,s.line sample_line,s.ms,s.map,s.x,s.y,s.hp
        FROM sample s INDEXED BY sample_actor_line
        WHERE s.actor=? AND s.line BETWEEN ? AND ?
        ORDER BY s.line DESC LIMIT 1
    """
    for line, ms in moments:
        for player in players:
            row = db.execute(sql, (player, bounds[1], line)).fetchone()
            if (row and row["ms"] >= ms - 3000 and row["map"] is not None
                    and row["x"] is not None and row["y"] is not None):
                result[line].append(row)
    return result


def _splash_moments(rows):
    removed = [(row["line"], row["ms"]) for row in rows if row["kind"] == "SPELL_AURA_REMOVED"]
    if removed:
        return removed
    moments, latest = [], {}
    for row in rows:
        if row["kind"] not in DAMAGE:
            continue
        player, ms = row["dst"], row["ms"]
        if player in latest and ms - latest[player] <= 1500:
            continue
        latest[player] = ms
        moments.append((row["line"], ms))
    return moments


@dataclass
class Observation:
    row: dict
    status: str
    detail: str
    targets: tuple = ()
    hits: tuple = ()
    nearby: tuple = ()
    death_lines: tuple = ()


def _time(row):
    return row["ms"], row["line"]


def _clusters(rows, width, *, rolling=False):
    group = []
    for row in rows:
        if group and row["ms"] - group[-1 if rolling else 0]["ms"] > width:
            yield group
            group = []
        group.append(row)
    if group:
        yield group


def _targets(rows):
    return tuple(dict.fromkeys(row["dst"] for row in rows if row["target_family"] == "Player"))


def _damage(rows):
    return tuple(row for row in rows if row["kind"] in DAMAGE)


def _punishments(rows):
    return [r for r in rows if r["target_family"] == "Player" and
            (r["kind"] in DAMAGE or r["kind"] in ("SPELL_CAST_SUCCESS", "SPELL_AURA_APPLIED", "SPELL_AURA_APPLIED_DOSE"))]


def _by_target(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["dst"]].append(row)
    return groups


class FightEvents:
    def __init__(self, facts, casts, spells, end):
        self.spells, self.end = spells, end
        self.facts, self.casts = facts, casts
        self.by_spell = defaultdict(list)
        self.dispels = defaultdict(list)
        self.deaths = defaultdict(list)
        self.positions = {}
        for row in facts:
            self.by_spell[row["spell"]].append(row)
            if row["kind"] == "SPELL_DISPEL":
                self.dispels[row["extra_spell"]].append(row)
            elif row["kind"] == "UNIT_DIED":
                self.deaths[row["dst"]].append(_time(row))
        self.casts_by_spell = defaultdict(list)
        for row in casts:
            self.casts_by_spell[row["spell"]].append(row)

    def events(self, spells):
        return sorted((row for spell in spells for row in self.by_spell[spell]), key=_time)

    def opportunities(self, spells):
        return sorted((row for spell in spells for row in self.casts_by_spell[spell]), key=_time)

    def death_in_window(self, actor, row, end_ms):
        deaths = self.deaths.get(actor, ())
        index = bisect_right(deaths, _time(row))
        if index < len(deaths) and deaths[index][0] <= end_ms:
            return deaths[index][1]

    def death_after(self, row):
        if row["target_family"] == "Player":
            return self.death_in_window(row["dst"], row, row["ms"] + 3000)

    def caster_died_after(self, row, window_ms=6000):
        return self.death_in_window(row["src"], row, row["ms"] + window_ms)

    def nearby(self, row, radius):
        positions = self.positions.get(row["line"], ())
        center = next((p for p in positions if p["actor"] == row["dst"]), None)
        if not center:
            return ()
        nearby = []
        for point in positions:
            player = point["actor"]
            if player == row["dst"] or point["hp"] <= 0 or point["map"] != center["map"]:
                continue
            deaths = self.deaths[player]
            if bisect_right(deaths, _time(row)) > bisect_right(deaths, (point["ms"], point["sample_line"])):
                continue
            distance = hypot(point["x"] - center["x"], point["y"] - center["y"])
            if distance <= radius:
                nearby.append((player, round(distance, 1)))
        return tuple(sorted(nearby, key=lambda item: (item[1], item[0])))


def _interrupt(data, rule, rows, punish, spells):
    observations = []
    outcomes = {"打断": ("pass", "成功打断"), "完成": ("fail", "敌方完成读条"),
                "失败": ("warn", "读条失败，未记录打断")}
    kicked = killed = 0
    for row in data.opportunities(spells):
        outcome = row["outcome"] if row["responder"] is not None else "未知"
        status, detail = outcomes.get(outcome, ("warn", "读条结果未观测"))
        targets = ()
        if outcome == "打断":
            kicked += 1
            targets = (row["responder"],)
        elif outcome == "未知" and data.caster_died_after(row) is not None:
            killed += 1
            status, detail = "pass", "读条中被击杀中断"
        observations.append(Observation(row, status, detail, targets))
    counts = Counter(item.status for item in observations)
    total = len(observations)
    short = f"{kicked} / {total} 打断"
    headline = short
    if killed:
        headline += f" · {killed} 次读条中击杀"
    elif total:
        headline += f"（{kicked / total:.0%}）"
    if total:
        headline += f" · 漏断 {counts['fail']} 次"
    if counts["warn"]:
        headline += f" · 未确认 {counts['warn']} 次"
    return observations, headline, short


def _soak(data, rule, rows, punish, spells):
    required, width = rule["min_targets"], rule.get("cluster_ms", 1500)
    combined = sorted([*_damage(rows), *_punishments(punish)], key=_time)
    observations = []
    too_few = penalized = 0
    for group in _clusters(combined, width):
        hits = tuple(r for r in group if r["spell"] in spells and r["kind"] in DAMAGE)
        penalty = [r for r in group if r["spell"] not in spells]
        targets = _targets(hits)
        missing = len(targets) < required
        too_few += missing
        penalized += bool(penalty)
        status = "fail" if missing or penalty else "pass"
        detail = f"{len(targets)} 人参与 · 要求至少 {required} 人"
        if penalty:
            detail += " · 触发 " + "、".join(dict.fromkeys(data.spells.names[r["spell"]] for r in penalty))
        observations.append(Observation(hits[0] if hits else group[0], status, detail,
                                        _targets((*hits, *penalty)), _damage(group)))
    total = len(observations)
    return observations, f"分摊 {total} 轮 · {too_few} 轮不足 {required} 人 · 惩罚 {penalized} 轮", f"{total} 轮 · {too_few} 轮不足"


def _avoidable(data, rule, rows, punish, spells):
    excluded = {_ROLE_NAMES[role] for role in rule.get("exclude_roles", ())}
    safe = rule.get("max_safe_ticks", 0)
    damage = _damage(rows)
    hits = [row for row in damage if row["role"] not in excluded]
    label = "非坦" if excluded == {"坦克"} else "非" + "、".join(sorted(excluded)) if excluded else "玩家"
    if excluded and not hits:
        casts = [row for row in rows if row["kind"] == "SPELL_CAST_SUCCESS"] or data.opportunities(spells)
        if damage or casts:
            observed = (f"{'、'.join(sorted(excluded))}承受 {len(damage)} 次" if damage else
                        f"观测到 {len(casts)} 次施法")
            groups = _clusters(sorted(chain(damage, casts), key=_time), 1500)
            observations = [Observation(next((r for r in group if r.get("kind") in DAMAGE), group[0]),
                                        "pass", f"本轮无{label}受击") for group in groups]
            return observations, f"0 名{label}受击（{observed}）", f"0 {label}受击"
    observations = []
    for player, player_hits in _by_target(hits).items():
        for group in _clusters(player_hits, rule.get("cluster_ms", 3000), rolling=True):
            died = any(data.death_after(row) is not None for row in group)
            status = "fail" if len(group) > safe or died else "warn"
            detail = f"连续受击 {len(group)} 次"
            if died:
                detail += " · 3 秒内阵亡"
            observations.append(Observation(group[0], status, detail, (player,), tuple(group)))
    players = len({row["dst"] for row in hits})
    deaths = {ident for row in hits if (ident := data.death_after(row)) is not None}
    return observations, f"{players} 名{label}受击 · {len(hits)} 次 · {len(deaths)} 次随后阵亡", f"{players} 人受击"


def _dispels(data, rule, rows, punish, spells):
    aura = [r for r in rows if r["kind"] in ("SPELL_AURA_APPLIED", "SPELL_AURA_REMOVED")]
    dispels = [r for spell in spells for r in data.dispels[spell]]
    window = rule.get("window_s", 30) * 1000
    max_delay = rule.get("max_delay_s")
    observations, delays = [], []

    def conclude(start, stop, dispel=None, removed=None):
        involved = (start["dst"],)
        if dispel:
            elapsed = (dispel["ms"] - start["ms"]) / 1000
            delays.append(elapsed)
            late = max_delay is not None and elapsed > max_delay
            detail = f"{elapsed:.1f} 秒后驱散" + (" · 超时" if late else "")
            observations.append(Observation(start, "fail" if late else "pass", detail, (*involved, dispel["src"])))
            return
        elapsed = (removed["ms"] if removed else stop) - start["ms"]
        status = "fail" if max_delay is not None and elapsed >= max_delay * 1000 else "warn"
        detail = "光环已移除，未观察到驱散" if removed else "未观察到驱散"
        observations.append(Observation(start, status, detail, involved))

    for target_rows in _by_target(sorted([*aura, *dispels], key=_time)).values():
        start = removed = None
        for row in target_rows:
            if row["kind"] == "SPELL_AURA_APPLIED":
                if start:
                    conclude(start, row["ms"], removed=removed)
                start, removed = row, None
            elif start and row["ms"] - start["ms"] <= window:
                if row["kind"] == "SPELL_AURA_REMOVED":
                    removed = row
                elif not removed or row["ms"] - removed["ms"] <= 250:
                    conclude(start, row["ms"], dispel=row)
                    start = removed = None
        if start:
            conclude(start, data.end, removed=removed)
    total, done = len(observations), len(delays)
    duration = f"（均耗 {sum(delays) / done:.1f} 秒）" if done else ""
    return observations, f"{total} 次点名 · {done} 次驱散{duration}", f"{done} / {total} 驱散"


def _debuff_episodes(rows, wave_width):
    episodes = defaultdict(list)
    for player, group in _by_target(r for r in rows if r["kind"] in _AURA).items():
        active = {}
        for row in group:
            key = row["src"], row["spell"]
            kind, current = row["kind"], active.get(key)
            if kind == "SPELL_AURA_REMOVED":
                if current:
                    current["end"] = row
                    del active[key]
                continue
            next_wave = (wave_width and current and kind == "SPELL_AURA_APPLIED_DOSE"
                         and row["ms"] - current["start"]["ms"] > wave_width)
            if not current or kind == "SPELL_AURA_APPLIED" or next_wave:
                if current:
                    current["replaced_at"] = row["ms"]
                current = dict(start=row, peak=row, end=None, blast=None, damage=[], punishment=[], replaced_at=None)
                active[key] = current
                episodes[player].append(current)
            elif (row["aura_stacks"] or 1) > (current["peak"]["aura_stacks"] or 1):
                current["peak"] = row
    return episodes


def _debuff_wave_summary(episodes, width):
    observations = []
    by_line = {row["line"]: (stacks, observation) for row, stacks, observation in episodes}
    for wave in _clusters(sorted((row for row, _, _ in episodes), key=_time), width):
        records = [by_line[row["line"]] for row in wave]
        peaks, items = zip(*records)
        players = tuple(dict.fromkeys(row["dst"] for row in wave))
        status = min((item.status for item in items), key=_ORDER.__getitem__)
        hits = tuple(hit for item in items for hit in item.hits)
        deaths = tuple(line for item in items for line in item.death_lines)
        observations.append(Observation(wave[0], status, f"全团 {len(players)} 人 · 最高 {max(peaks)} 层",
                                        players, hits, death_lines=deaths))
    peak = max((stacks for _, stacks, _ in episodes), default=0)
    fails = sum(item.status == "fail" for item in observations)
    return observations, f"共 {len(observations)} 波 · {fails} 波超限 · 峰值 {peak} 层", f"峰值 {peak} 层"


def _debuff(data, rule, rows, punish, spells):
    wave_width = rule.get("cluster_ms", 4000) if rule.get("group_by_wave") else None
    by_target = _debuff_episodes(rows, wave_width)
    episodes = list(chain.from_iterable(by_target.values()))
    openings = {player: [_time(e["start"]) for e in group] for player, group in by_target.items()}
    width = rule.get("cluster_ms", 1500)
    radius = rule.get("splash_radius_yards")
    exclude_carrier = rule.get("punish_exclude_carrier")
    ignore_leftovers = rule.get("ignore_leftovers")
    leftovers = []

    def attach(events, anchors, *, penalty=False):
        timed = sorted(((e, anchor) for e in episodes if (anchor := anchors(e))), key=lambda pair: _time(pair[1]))
        times = [anchor["ms"] for _, anchor in timed]
        cross_target = penalty and (exclude_carrier or not ignore_leftovers)
        for row in events:
            player, ms = row["dst"], row["ms"]
            index = bisect_right(openings.get(player, ()), _time(row)) - 1
            pending = by_target[player][index] if index >= 0 else None
            if pending and pending["end"] and _time(pending["end"]) < _time(row):
                pending = None
            near = timed[bisect_left(times, ms-width):bisect_right(times, ms+width)]
            closest = min(
                ((e, anchor) for e, anchor in near if e["start"]["ms"] <= ms
                 and (cross_target or e["start"]["dst"] == player)),
                key=lambda pair: (pair[0]["start"]["dst"] != player, abs(pair[1]["ms"]-ms)), default=None
            )
            if closest and (penalty or not pending):
                pending = closest[0]
            if not pending:
                if not (penalty and ignore_leftovers):
                    leftovers.append(row)
                continue
            if penalty and exclude_carrier and player == pending["start"]["dst"]:
                continue
            pending["punishment" if penalty else "damage"].append(row)
            if radius and not penalty and pending["blast"] is None:
                pending["blast"] = row

    if radius:
        attach(_damage(rows), lambda episode: episode["end"])
    attach(_punishments(punish), lambda episode: episode["end"] or episode["blast"], penalty=True)

    records = []
    warn, fail = rule.get("warn_stacks", _LIMIT), rule.get("fail_stacks", _LIMIT)
    for episode in episodes:
        start, top, end, blast, penalties = (episode[k] for k in ("start", "peak", "end", "blast", "punishment"))
        stacks = top["aura_stacks"] or 1
        detonation = (end or blast) if radius else None
        row = detonation or top
        nearby = data.nearby(detonation, radius) if detonation else ()
        death = None
        if rule.get("fail_on_death"):
            until = (end["ms"] if end else data.end) + 3000
            if episode["replaced_at"] is not None:
                until = min(until, episode["replaced_at"])
            death = data.death_in_window(start["dst"], start, until)
        status = "fail" if stacks >= fail or penalties or death is not None else "warn" if stacks >= warn or nearby else "pass"
        detail = f"最高 {stacks} 层" if warn != _LIMIT else "观测到点名"
        if penalties:
            detail += " · 触发 " + "、".join(dict.fromkeys(data.spells.names[p["spell"]] for p in penalties))
        if death is not None:
            detail += " · 期间或随后阵亡"
        if nearby:
            detail += f" · {len(nearby)} 名存活队友位于 {radius:g} 码内"
        hits = (*episode["damage"], *_damage(penalties))
        involved = tuple(dict.fromkeys((start["dst"], *_targets(penalties), *(pid for pid, _ in nearby))))
        deaths = () if death is None else (death,)
        records.append((start, stacks, Observation(row, status, detail, involved, hits, nearby, deaths)))

    if wave_width:
        return _debuff_wave_summary(records, wave_width)
    observations = [item for _, _, item in records]
    for group in _clusters(sorted(leftovers, key=_time), width):
        row = group[0]
        names = "、".join(dict.fromkeys(data.spells.names[event["spell"]] for event in group))
        blast = next((event for event in group if event["spell"] in spells), None)
        nearby = data.nearby(blast, radius) if blast else ()
        verdict = "fail" if any(event["spell"] not in spells for event in group) else "warn" if nearby else "pass"
        involved = tuple(dict.fromkeys((*_targets(group), *(pid for pid, _ in nearby))))
        observations.append(Observation(blast or row, verdict, f"触发 {names} · 未关联到点名", involved, _damage(group), nearby))
    peak = max((stacks for _, stacks, _ in records), default=0)
    short = f"最高 {peak} 层" if warn != _LIMIT else f"{len(episodes)} 次点名"
    headline = f"{len(episodes)} 次点名 · {sum(item.status == 'fail' for item in observations)} 次失误"
    if warn != _LIMIT:
        headline += f" · 最高 {peak} 层"
    return observations, headline, short


def _observed(data, rule, rows, punish, spells):
    observations = []
    for row in rows:
        if row["target_family"] != "Player":
            continue
        if row["kind"] in DAMAGE:
            death = data.death_after(row) is not None
            observations.append(Observation(row, "warn" if death else "pass",
                                            "受击后 3 秒内阵亡" if death else "观测到受击", (row["dst"],), (row,)))
        elif row["kind"] == "SPELL_AURA_APPLIED":
            observations.append(Observation(row, "pass", "观测到光环施加", (row["dst"],)))
    casts = data.opportunities(spells)
    observations.extend(Observation(row, "pass", "敌方读条 · " + row["outcome"]) for row in casts)
    if not casts:
        observations.extend(Observation(row, "pass", "观测到敌方施法") for row in rows
                            if row["kind"] == "SPELL_CAST_SUCCESS")
    short = f"{len(observations)} 次观测"
    return observations, short, short


def _raid_wave(data, rule, rows, punish, spells):
    """仅按同一 NPC 实例、实测触发事件和有限时间窗归并，不推断责任。"""
    sources = defaultdict(list)
    for row in rows:
        if localization.npc_id(row["source_guid"]) == rule["npc"]:
            sources[row["src"]].append(row)
    waves = []
    for events in sources.values():
        anchors = [r for r in events if r["spell"] == rule["spells"][0] and r["kind"] == rule["anchor"]]
        starts = [group[0] for group in _clusters(anchors, 6000 if rule["anchor"] == "SPELL_DAMAGE" else 800)]
        times = [r["ms"] for r in events]
        for i, start in enumerate(starts):
            end = start["ms"] + rule["window_ms"]
            if i + 1 < len(starts):
                end = min(end, starts[i + 1]["ms"])
            window = events[bisect_left(times, start["ms"]):bisect_left(times, end)]
            players = [r for r in window if r["target_family"] == "Player"]
            marked = tuple(dict.fromkeys(r["dst"] for r in players if r["kind"] == "SPELL_AURA_APPLIED"))
            hits = tuple(r for r in players if r["kind"] in DAMAGE)
            damaged = set(r["dst"] for r in hits)
            targets = tuple(dict.fromkeys((*marked, *(r["dst"] for r in hits))))
            deaths = {line for hit in hits if (line := data.death_after(hit)) is not None}
            detail = f"光环 {len(marked)} 人 · 受击 {len(damaged)} 人 / {len(hits)} 次"
            if deaths:
                detail += f" · 受击后 3 秒内阵亡 {len(deaths)} 次"
            waves.append(Observation(start, "warn" if deaths else "recorded", detail, targets, hits))
    waves.sort(key=lambda wave: _time(wave.row))
    return waves, f"记录 {len(waves)} 轮，按施法者分组", f"{len(waves)} 轮"


_CHECKS = {
    "raid_wave": _raid_wave,
    "interrupt": _interrupt, "soak_or_split": _soak, "avoidable_damage": _avoidable,
    "dispel": _dispels, "debuff_tracking": _debuff, "observed": _observed,
}


def _fallback(data, covered):
    counts = Counter(r["spell"] for r in data.casts if r["spell"] not in covered)
    counts.update(r["spell"] for r in data.facts if r["spell"] not in covered and
                  r["source_family"] in ("Creature", "Vehicle") and r["target_family"] == "Player" and
                  (r["kind"] in _FALLBACK_DAMAGE or
                   (r["kind"] == "SPELL_AURA_APPLIED" and r["aura_type"] == "DEBUFF")))
    used, rules = set(), []
    for spell, _ in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])):
        title = data.spells.names.get(spell) or spell
        if title in used:
            continue
        used.add(title)
        rules.append(dict(id=f"log-{spell}", title=title, phase="全程", check_type="observed",
                          severity="info", tags=[], spells=[spell], spell_names=[title], source="log",
                          summary_hint="按本场读条、伤害和减益归并观测记录。"))
        if len(rules) == 8:
            break
    return rules


def _read_checks(db, report, fight, *, spells=None, handbook=None):
    encounter = _resolve_encounter(fight["game_id"])
    bounds = (fight["id"], fight["start_line"], fight["end_line"], fight["start_ms"], fight["end_ms"] or _LIMIT)
    difficulty = _resolve_difficulty(report, fight)
    journal = _journal(encounter, difficulty, handbook=handbook, raw_encounter=localization.number(fight["game_id"]),
                       strict_difficulty=_wcl_boss(report, fight) and difficulty in _WCL_RAID_DIFFICULTY.values())
    spells = spells if spells is not None else SpellCatalog(db)
    custom = [dict(rule, source="custom", tags=[]) for rule in _rules().get(str(encounter), ())
              if rule["check_type"] != "raid_wave" or rule["spells"][0] in spells.names]
    identities = {sid for rule in custom for sid in (*rule["spells"], *rule.get("punish_spells", ()))}
    names = {name for rule in custom for name in (*rule["spell_names"], *rule.get("punish_names", ()))}
    checks = []
    for rule in custom:
        selected = spells.resolve(rule, reserved=identities - set(rule["spells"]))
        punish = spells.resolve(rule, punish=True, reserved=identities - set(rule.get("punish_spells", ())))
        recognized = set(rule["spells"]) | set(rule.get("punish_spells", ())) | selected | punish
        for official in journal or ():
            if recognized.intersection(official["spells"]) or official["title"] in (*rule["spell_names"], *rule.get("punish_names", ())):
                rule["tags"] = list(dict.fromkeys((*rule["tags"], *official["tags"])))
        checks.append((rule, selected, punish))
    covered = set().union(*(main | punish for _, main, punish in checks))
    for rule in journal or ():
        if rule["title"] in names or identities.intersection(rule["spells"]):
            continue
        matched = spells.resolve(rule)
        if not matched or matched - covered:
            checks.append((rule, matched - covered, set()))
    relevant = set().union(*(main | punish for _, main, punish in checks))
    casts = _opportunities(db, bounds, relevant, journal is None)
    facts = _facts(db, report, bounds, relevant, journal is None)
    by_player = {row["dst"]: row["dst_spec"] for row in facts if row["target_family"] == "Player" and row["dst_spec"]}
    roles = dict(db.execute("SELECT s.id,s.role FROM json_each(?) j JOIN spec s ON s.id=j.value",
                            (dumps(sorted({row["dst_spec"] for row in facts if row["dst_spec"]})),)))
    for row in facts:
        row["role"] = roles.get(row["dst_spec"] or by_player.get(row["dst"]))

    data = FightEvents(facts, casts, spells, fight["end_ms"] or max((r["ms"] for r in facts), default=fight["start_ms"]))
    if journal is None:
        for rule in _fallback(data, covered):
            checks.append((rule, spells.resolve(rule, reserved=covered), set()))
    moments = {(line, ms) for rule, main, _ in checks if rule.get("splash_radius_yards")
               for line, ms in _splash_moments(data.events(main))}
    data.positions = _positions(db, report, fight, bounds, sorted(moments))

    results = []
    for rule, main, penalized in checks:
        observations, headline, short = _CHECKS[rule["check_type"]](data, rule, data.events(main),
                                                                 data.events(penalized), main)
        if not observations and rule["source"] == "journal" and not _notable(rule["tags"]):
            continue
        counts = Counter(item.status for item in observations)
        status = next((state for state in ("fail", "warn", "pass", "recorded") if counts[state]), "unseen")
        hits = {row["line"]: row for item in observations for row in item.hits}
        deaths = {line for item in observations for line in item.death_lines}
        deaths.update(line for row in hits.values() if (line := data.death_after(row)) is not None)
        fields = {key: rule[key] for key in (
            "id", "title", "phase", "source", "check_type", "severity", "tags", "summary_hint"
        )}
        fields.update(roles=rule.get("roles", []), descriptions=rule.get("descriptions", {}),
                      status=status, status_label=_STATUS[status],
                      headline=headline if observations else "本场未观察到触发",
                      short_metric=short if observations else "—", fail_count=counts["fail"],
                      warn_count=counts["warn"], trigger_count=len(observations), deaths=len(deaths),
                      total_damage=sum(row["amount"] or 0 for row in hits.values()))
        if handbook is not None:
            fields["guide_spells"] = rule["spells"]
        results.append((fields, rule.get("replay"), observations, deaths))
    return encounter, bool(custom), journal is not None, results


def _ranked(observations, limit):
    limited = sorted(observations, key=lambda item: (_ORDER[item.status], _time(item.row)))[:limit]
    return sorted(limited, key=lambda item: _time(item.row))


def _player_summary(observations, actors):
    counts = defaultdict(Counter)
    details = {}
    for item in observations:
        hits = Counter(row["dst"] for row in item.hits)
        damage = Counter()
        for row in item.hits:
            damage[row["dst"]] += row["amount"] or 0
        for ident in item.targets:
            if actors.get(ident, {}).get("family") != "Player":
                continue
            score = counts[ident]
            score["count"] += hits[ident] or 1
            score["damage"] += damage[ident]
            score["abnormal"] += item.status in ("fail", "warn")
            rank = _ORDER[item.status]
            if ident not in details or rank < details[ident][0]:
                details[ident] = (rank, item.detail)
    ordered = sorted(counts, key=lambda ident: (-counts[ident]["abnormal"], -counts[ident]["damage"],
                                                -counts[ident]["count"], actors[ident]["name"], ident))
    return len(ordered), [
        dict(name=actors[ident]["name"], guid=actors[ident]["guid"], count=counts[ident]["count"],
             damage=counts[ident]["damage"], abnormal=counts[ident]["abnormal"], detail=details[ident][1])
        for ident in ordered[:8]
    ]


def _supported(fight):
    return bool(fight and fight["kind"] == "首领" and fight["start_ms"] is not None and fight["end_line"] is not None)


def _ordered_mechanics(items):
    phases = {}
    for item in items:
        phase, status = item["phase"], _ORDER[item["status"]]
        phases[phase] = min(phases.get(phase, status), status)
    ranked = {phase: index for index, phase in enumerate(sorted(phases, key=phases.__getitem__))}
    return sorted(items, key=lambda item: (ranked[item["phase"]], _ORDER[item["status"]],
                                          item["source"] != "custom", _SEVERITY[item["severity"]]))


def evaluate_fight(report, sample, *, wave=None, replay_back=""):
    """读取单场的机制检查，钥匙首领链接使用原回放的时间轴。"""
    empty = dict(is_boss=False, message="请选择单场首领战或大秘境的首领波次。")
    if not sample or (not _supported(sample) and not (sample["kind"] == "钥匙" and wave and wave["id"] < 0)):
        return empty
    with analysis.database(report) as db:
        fight = sample
        if sample["kind"] == "钥匙":
            child = db.execute("SELECT * FROM fight WHERE id=? AND parent=?", (-wave["id"], sample["id"])).fetchone()
            fight = dict(child) if child else None
        if not _supported(fight):
            return empty
        handbook = {}
        encounter, custom, journal, results = _read_checks(db, report, fight, handbook=handbook)
        ids = {ident for _, _, observations, _ in results for item in observations
               for ident in (*item.targets, item.row["src"], item.row["dst"])}
        actors = _actors(db, ids)

    base = reverse("combat_replay", args=[report.pk, sample["id"]])

    def replay_url(offset, rule=None):
        query = {"t": offset}
        if wave and sample["kind"] == "钥匙":
            query["wave"] = wave["id"]
        if rule:
            query["mech"] = rule
        if replay_back:
            query["back"] = replay_back
        return base + "?" + urlencode(query)

    items, deaths = [], set()
    origin = sample["start_ms"]
    for fields, _, observations, died in results:
        fields["player_count"], fields["players"] = _player_summary(observations, actors)
        if fields["check_type"] == "observed" and (fields["source"] == "log" or not fields["summary_hint"]):
            fields["observed"] = combat_mechanic_guide.observed_summary(observations)
        fields["occurrences"] = []
        for item in _ranked(observations, 40):
            row = item.row
            offset = max(0, row["ms"] - origin)
            detail = item.detail
            target_name = actors.get(row["dst"], {}).get("name", "")
            if fields["check_type"] == "raid_wave":
                target_name = "、".join(actors[i]["name"] for i in item.targets[:3] if i in actors)
                if len(item.targets) > 3:
                    target_name += f" 等 {len(item.targets)} 人"
            if item.nearby:
                detail += " · 附近队友 " + "、".join(
                    f"{actors[ident]['name']}（{distance:g} 码）" for ident, distance in item.nearby
                )
            fields["occurrences"].append(dict(
                t_ms=offset, clock=_clock(offset), line=row["line"], actor_name=actors.get(row["src"], {}).get("name", ""),
                target_name=target_name, status=item.status,
                status_label=_STATUS[item.status], detail=detail, evidence_url=analysis.evidence_url(report, row["line"]),
                replay_url=replay_url(offset, fields["id"])
            ))
        fields["focus"] = next((o for o in fields["occurrences"] if o["status"] == fields["status"]), None)
        fields["exceptions"] = sum(o["status"] in ("warn", "fail") for o in fields["occurrences"])
        items.append(fields)
        deaths.update(died)
    combat_mechanic_guide.explain(items, handbook, encounter)
    return dict(is_boss=True, encounter_id=encounter, has_custom_rules=custom, items=_ordered_mechanics(items),
                mode_label="专属精调规则 + 冒险手册" if custom else "冒险手册自动识别" if journal else "日志自动识别",
                statuses=Counter(item["status"] for item in items), deaths=len(deaths),
                replay_url=replay_url(max(0, fight["start_ms"] - origin)))


def attempt_summary(db, sample):
    """横评只序列化指标与状态。"""
    fields = ("id", "title", "phase", "source", "severity", "status", "status_label", "fail_count", "warn_count", "short_metric")
    if not _supported(sample):
        return dict(has_custom_rules=False, fail_total=0, warn_total=0, items=[])
    _, custom, _, results = _read_checks(db, sample["report"], sample)
    items = [{key: item[key] for key in fields} for item, _, _, _ in results]
    return dict(has_custom_rules=custom, fail_total=sum(item["fail_count"] for item in items),
                warn_total=sum(item["warn_count"] for item in items), items=items)


def _replay_geometry(item, *, aura=False):
    kind = item["check_type"]
    if kind == "dispel":
        return dict(shape="ring", color="#a3e635", duration_ms=6000)
    if kind == "interrupt":
        return dict(shape="pulse", color="#ff6b6b", radius_yards=10, duration_ms=2000)
    color = "#f59e0b" if item["severity"] == "critical" else "#38bdf8"
    if aura:
        return dict(shape="ring", color=color, duration_ms=4000)
    return dict(shape="pulse", color=color, radius_yards=8, duration_ms=2200)


def _replay_priority(candidate):
    item, _, observation = candidate
    return item["source"] != "custom", _ORDER[observation.status], _SEVERITY[item["severity"]], *_time(observation.row)


def _replay_payload(db, report, fight):
    key = fight["kind"] == "钥匙"
    candidates = db.execute("""
        SELECT * FROM fight WHERE parent=? AND kind='首领' ORDER BY start_ms,id
    """, (fight["id"],)) if key else (fight,)
    children = [child for child in candidates if _supported(child)]
    encounter_id = None
    custom = journal = False
    rules, pending, ordered, automatic = {}, [], [], {}
    if children:
        spells = SpellCatalog(db)
        for child in children:
            encounter, tuned, official, results = _read_checks(db, report, child, spells=spells)
            if not key:
                encounter_id = encounter
            custom |= tuned
            journal |= official
            custom_events = ((item, geometry, observation)
                             for item, geometry, observations, _ in results if item["source"] == "custom"
                             for observation in observations)
            ordered = nsmallest(600, chain(ordered, custom_events), key=_replay_priority)
            for item, geometry, observations, _ in results:
                if item["source"] != "custom":
                    events = ((item, geometry, observation) for observation in observations)
                    automatic[item["id"]] = nsmallest(
                        40, chain(automatic.get(item["id"], ()), events), key=_replay_priority
                    )
                meta = {name: item[name] for name in (
                    "id", "title", "phase", "severity", "source", "check_type", "status",
                    "status_label", "fail_count", "warn_count", "trigger_count"
                )}
                aura = item["check_type"] == "debuff_tracking" or any(
                    o.row.get("kind") in _AURA for o in observations
                )
                meta["replay"] = geometry or _replay_geometry(item, aura=aura)
                previous = rules.get(item["id"])
                if previous is None:
                    rules[item["id"]] = meta
                else:
                    for name in ("fail_count", "warn_count", "trigger_count"):
                        previous[name] += meta[name]
                    if _ORDER[meta["status"]] < _ORDER[previous["status"]]:
                        previous.update(status=meta["status"], status_label=meta["status_label"])

    ordered = nsmallest(600, chain(ordered, *automatic.values()), key=_replay_priority)
    actors = _actors(db, {ident for _, _, observation in ordered
                          for ident in (observation.row["dst"], *observation.targets)}) if ordered else {}
    origin = fight["start_ms"]
    for item, geometry, observation in ordered:
        row = observation.row
        time = row["ms"] - origin
        visual = geometry or _replay_geometry(item, aura=row.get("kind") in _AURA)
        shape = {name: visual.get(name) for name in ("shape", "color", "radius_yards", "cone_angle_deg", "cone_range_yards")}
        if getattr(report, "wcl_source", {}).get("batch"):
            # 这批资料只有单位采样点，不能从施法方向推断伤害范围。
            shape.update(shape="ring", radius_yards=None, cone_angle_deg=None, cone_range_yards=None)
        involved = (row["dst"],) if item["check_type"] == "dispel" else (row["dst"], *observation.targets)
        if item["check_type"] == "avoidable_damage" and observation.status == "pass":
            involved = observation.targets
        targets = [ident for ident in dict.fromkeys(involved)
                   if actors.get(ident, {}).get("family") == "Player"][:8]
        target_id = row["dst"]
        if item["check_type"] == "raid_wave":
            # 触发施法可能没有玩家目标，展示同一轮中有光环、伤害证据的角色。
            target_id = targets[0] if targets else None
        pending.append(dict(t=time, end_t=time + visual["duration_ms"], rule_id=item["id"], title=item["title"],
                            phase=item["phase"], severity=item["severity"], status=observation.status,
                            status_label=_STATUS[observation.status], source_id=row["src"], target_id=target_id,
                            targets=targets, detail=observation.detail, line=row["line"],
                            evidence_url=analysis.evidence_url(report, row["line"]), **shape))
    mode = "专属精调规则 + 冒险手册" if custom else "冒险手册自动识别" if journal else "日志自动识别"
    return dict(encounter_id=encounter_id, has_custom_rules=custom, mode_label=mode,
                rules=list(rules.values()), events=sorted(pending, key=lambda event: (event["t"], event["line"])))


def replay_mechanics(db, report, fight):
    """用当前回放的时间轴汇总首领事件，优先保留异常轮次。"""
    if fight["start_ms"] is None or (fight["kind"] != "钥匙" and not _supported(fight)):
        return dict(encounter_id=None, has_custom_rules=False, mode_label="", rules=[], events=[])
    return localization.cached(report, f"replay-mechanics-v9:{fight['id']}",
                               lambda: _replay_payload(db, report, fight), persistent=True)

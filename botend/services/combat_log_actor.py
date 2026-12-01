"""角色施法时间线、光环已观测区间与地图分层的位置采样。"""

import json
from collections import defaultdict

from django.db.models import Max

from botend.constants.wow import SPEC_ROLE
from botend.models import PlayerSpecTopPlayer
from botend.services import combat_log_visuals as visuals
from botend.services.combat_log_analysis import aura_coverage
from botend.services.combat_log_facts import DAMAGE, GEAR_SLOTS, HEAL
from botend.services.combat_log_index import event_label
from botend.services.combat_log_visuals import CAST_KINDS


def roster_summary(report, fight, roster):
    """汇总当前场次的参战玩家，仅查询本地索引和站内评分。"""
    if not roster:
        return []
    axis = "keystone" if fight["kind"] == "钥匙" else "boss"
    bounds = (fight["start_line"], fight["end_line"])
    markers = ",".join("?" for _ in roster)
    damage_kinds, heal_kinds = sorted(DAMAGE), sorted(HEAL)
    damage_markers = ",".join("?" for _ in damage_kinds)
    heal_markers = ",".join("?" for _ in heal_kinds)
    gear_slots = dict(enumerate(GEAR_SLOTS))
    profiles, specs = {}, {}

    with visuals.player_database(report) as db:
        end = fight["end_ms"]
        if end is None:
            end = db.execute("SELECT MAX(ms) FROM fact WHERE line BETWEEN ? AND ?", bounds).fetchone()[0]
        duration = (end if end is not None else fight["start_ms"]) - fight["start_ms"]
        damage_totals, heal_totals = {}, {}
        if fight["end_ms"] is not None and visuals.has_index_table(db, "player_total"):
            for guid, metric, amount in db.execute(
                "SELECT guid, metric, amount FROM player_total WHERE fight=?",
                (fight["id"],),
            ):
                if metric == "damage":
                    damage_totals[guid] = amount or 0
                elif metric == "heal":
                    heal_totals[guid] = amount or 0
        else:
            for guid, damage in db.execute(f"""
                SELECT a.guid, SUM(f.amount)
                FROM fact f JOIN actor a ON a.id=f.credited
                WHERE f.{axis}=? AND f.kind IN ({damage_markers}) AND f.line BETWEEN ? AND ? AND a.guid IN ({markers})
                GROUP BY a.guid
            """, (fight["id"], *damage_kinds, *bounds, *roster)):
                damage_totals[guid] = damage or 0
            for guid, heal in db.execute(f"""
                SELECT a.guid, SUM(f.amount)
                FROM fact f JOIN actor a ON a.id=f.credited
                WHERE f.{axis}=? AND f.kind IN ({heal_markers}) AND f.line BETWEEN ? AND ? AND a.guid IN ({markers})
                GROUP BY a.guid
            """, (fight["id"], *heal_kinds, *bounds, *roster)):
                heal_totals[guid] = heal or 0
        death_totals = {guid: count for guid, count in db.execute(f"""
            SELECT a.guid, COUNT(*)
            FROM fact f JOIN actor a ON a.id=f.dst
            WHERE f.{axis}=? AND f.kind='UNIT_DIED' AND f.line BETWEEN ? AND ? AND a.guid IN ({markers})
            GROUP BY a.guid
        """, (fight["id"], *bounds, *roster))}
        totals = {
            guid: (damage_totals.get(guid, 0), heal_totals.get(guid, 0), death_totals.get(guid, 0))
            for guid in roster
        }
        if visuals.has_index_table(db, "combatant_profile"):
            for guid, spec, payload in db.execute(f"""
                SELECT b.guid,b.spec,p.payload FROM combatant_build b
                LEFT JOIN combatant_profile p USING (session,guid,line)
                WHERE b.session=? AND b.line BETWEEN ? AND ? AND b.guid IN ({markers})
                ORDER BY b.line DESC
            """, (fight["session"], *bounds, *roster)):
                if spec in visuals.SPECS:
                    specs.setdefault(guid, spec)
                if payload and guid not in profiles:
                    profile = json.loads(payload)
                    level = profile.get("item_level")
                    if not level:
                        levels = [item["itemLevel"] for item in profile.get("gear", ()) if item.get("itemLevel")
                                  and gear_slots.get(item["slot"], item["slot"]) not in ("shirt", "tabard")]
                        level = round(sum(levels) / len(levels), 1) if levels else None
                    if level is not None:
                        profiles[guid] = level

    names = {guid: player["name"].partition("-") for guid, player in roster.items()}
    raw_names = {parts[0] for parts in names.values() if parts[0]}
    candidate_names = raw_names | {n.lower() for n in raw_names} | {n.capitalize() for n in raw_names}
    by_realm, by_name = {}, {}
    if candidate_names:
        qs = PlayerSpecTopPlayer.objects.filter(character_name__in=candidate_names, score__isnull=False)
        latest_season = PlayerSpecTopPlayer.objects.aggregate(latest=Max("season_id"))["latest"]
        if latest_season is not None:
            qs = qs.filter(season_id=latest_season)
        for row in qs.values("character_name", "realm").annotate(best=Max("score")):
            name, realm, score = row["character_name"].lower(), row["realm"].casefold().replace(" ", "-"), row["best"]
            by_realm[name, realm] = max(by_realm.get((name, realm), score), score)
            by_name[name] = max(by_name.get(name, score), score)

    roles = {"tank": "坦克", "healer": "治疗", "dps": "输出"}
    order = {role: rank for rank, role in enumerate(roles)}
    players = []
    for guid, player in roster.items():
        spec_id = specs.get(guid) or min(player["specs"], default=0)
        spec = visuals.SPECS.get(spec_id, {})
        role = spec.get("role") or SPEC_ROLE.get((spec.get("class_name"), spec.get("spec_name")))
        name, _, realm = names[guid]
        name = name.lower()
        score = by_realm.get((name, realm.casefold().replace(" ", "-"))) if realm else by_name.get(name)
        damage, heal, deaths = totals.get(guid, (0, 0, 0))
        players.append(dict(player, **visuals.identity([spec_id], player.get("class_name")),
            role=role, role_label=roles.get(role), item_level=profiles.get(guid), rio_score=score,
            dps=(damage or 0) * 1000 / duration if duration > 0 else None,
            hps=(heal or 0) * 1000 / duration if duration > 0 else None, deaths=deaths))
    return sorted(players, key=lambda p: (order.get(p["role"], len(order)),
                                          -(p["hps" if p["role"] == "healer" else "dps"] or 0)))


def performance(db, fight, actor, duration):
    ident = actor["id"]
    axis = "keystone" if fight["kind"] == "钥匙" else "boss"
    rows = db.execute(f"""SELECT kind,
        SUM(CASE WHEN credited=:actor THEN amount END),SUM(CASE WHEN dst=:actor THEN amount END),
        SUM(CASE WHEN credited=:actor THEN excess END),
        SUM(credited=:actor),SUM(dst=:actor),
        SUM(credited=:actor AND amount IS NULL),SUM(dst=:actor AND amount IS NULL)
        FROM fact WHERE {axis}=:fight AND line BETWEEN :first AND :last
        AND (credited=:actor OR dst=:actor) GROUP BY kind""",
        dict(actor=ident, fight=fight["id"], first=fight["start_line"], last=fight["end_line"]))
    totals = {metric:0 for metric in ("damage", "taken", "heal", "overheal", "deaths", "interrupts", "dispels")}
    unknown = 0
    for kind, given, taken, waste, outgoing, incoming, unknown_out, unknown_in in rows:
        if kind in DAMAGE:
            totals["damage"] += given or 0
            totals["taken"] += taken or 0
            unknown += unknown_out + unknown_in
        elif kind in HEAL:
            totals["heal"] += given or 0
            totals["overheal"] += waste or 0
            unknown += unknown_out
        elif kind == "UNIT_DIED":
            totals["deaths"] += incoming
        elif kind == "SPELL_INTERRUPT":
            totals["interrupts"] += outgoing
        elif kind == "SPELL_DISPEL":
            totals["dispels"] += outgoing
    total_heal = totals["heal"] + totals["overheal"]
    totals["overheal_pct"] = 100 * totals["overheal"] / total_heal if total_heal else None
    totals["unknown"] = unknown
    for metric, rate in (("damage", "dps"), ("heal", "hps"), ("taken", "dtps")):
        totals[rate] = totals[metric] * 1000 / duration if duration > 0 else None
    return totals


def inspect(report, fight_id, guid, after, start_offset=0, end_offset=None, *, mode="legacy", kind=""):
    if kind and kind not in CAST_KINDS:
        raise ValueError("未知的施法动作类型。")
    if end_offset is not None and end_offset < start_offset:
        raise ValueError("结束时间须晚于开始时间。")
    with visuals.player_database(report) as db:
        actor = db.execute("SELECT * FROM actor WHERE guid=? AND family='Player'", (guid,)).fetchone()
        fight = db.execute("SELECT * FROM fight WHERE id=?", (fight_id,)).fetchone()
        if not fight or fight["start_line"] is None:
            raise LookupError
        bounds = [fight["start_line"], fight["end_line"]]
        participant = visuals.participants(db, report, fight, active_only=mode == "casts").get(guid)
        if not participant:
            raise LookupError
        actor = dict(actor) if actor else dict(id=None, guid=guid, name=participant["name"])
        actor.update(visuals.identity(participant.get("specs", ()), participant.get("class_name")))
        source_icons = visuals.report_icons(db, report)
        builds = visuals.talents(db, report, fight, actor) if mode != "casts" else None
        origin = fight["start_ms"]
        end = fight["end_ms"]
        if end is None:
            end = db.execute("SELECT MAX(ms) FROM fact WHERE line BETWEEN ? AND ?", bounds).fetchone()[0] or origin
        stop = min(end, origin + end_offset) if end_offset is not None else end
        start = min(origin + start_offset, stop)
        kinds = (kind,) if kind else tuple(action for action in CAST_KINDS if action != "SPELL_CAST_FAILED")
        markers = ",".join("?" for _ in kinds)
        cast_from, cast_to = (start, stop) if mode == "casts" else (origin, end)
        axis = "keystone" if fight["kind"] == "钥匙" else "boss"
        casts = [
            dict(r, kind_label=event_label(r["kind"]), sec=round((r["ms"] - origin) / 1000, 3))
            for r in db.execute(
                f"""
            SELECT f.line,f.ms,f.kind,f.spell spell_id,a.name spell,t.name target FROM fact f JOIN ability a ON a.id=f.spell
            JOIN actor t ON t.id=f.dst WHERE f.{axis}=? AND f.line BETWEEN ? AND ? AND f.src=? AND f.line>?
            AND f.ms BETWEEN ? AND ? AND f.kind IN ({markers})
            ORDER BY f.line LIMIT 81""",
                [fight_id, *bounds, actor["id"], after, cast_from, cast_to, *kinds],
            )
        ] if mode != "player" else []
        auras = []
        if mode != "casts" and report.summary.get("state_revision"):
            auras = aura_coverage(db, dict(fight, report=report), {"target": guid}, start, stop, include_debuffs=True)
        # 按时间桶选出一条真实采样，采样点和证据行保持一一对应。
        maps = defaultdict(list)
        step = max(1000, (end - origin) // 220)
        samples = db.execute(
            """SELECT s.* FROM sample s JOIN (SELECT min(line) chosen FROM sample
            WHERE actor=? AND line BETWEEN ? AND ? GROUP BY map,(ms-?)/?) g ON s.line=g.chosen ORDER BY s.line""",
            [actor["id"], *bounds, origin, step],
        ) if mode != "casts" else ()
        for r in samples:
            maps[r["map"]].append(dict(r, sec=round((r["ms"] - origin) / 1000, 2)))
        for points in maps.values():
            x0, x1 = min(p["x"] for p in points), max(p["x"] for p in points)
            y0, y1 = min(p["y"] for p in points), max(p["y"] for p in points)
            scale = min(360 / max(1, x1 - x0), 144 / max(1, y1 - y0))
            for p in points:
                p.update(cx=round(10 + (p["x"] - x0) * scale, 2), cy=round(154 - (p["y"] - y0) * scale, 2))
        metrics = performance(db, fight, actor, end - origin) if mode != "casts" else {}
        health = {}
        if mode != "casts" and report.summary.get("state_revision") and visuals.has_index_table(db, "replay_hp"):
            health = dict(db.execute("""SELECT count(*) samples, min(hp) lowest,
                min(CASE WHEN maximum>0 THEN 100.0*hp/maximum END) lowest_percent
                FROM replay_hp WHERE actor=? AND line BETWEEN ? AND ?""", (actor["id"], *bounds)).fetchone())
    icons = visuals.player_metadata(report, visuals.spell_icons, [c["spell_id"] for c in casts] + [a["spell"] for a in auras], source_icons)
    for c in casts:
        c["icon"] = icons.get(visuals.localization.number(c["spell_id"]))
    for a in auras:
        a["icon"] = icons.get(visuals.localization.number(a["spell"]))
    return dict(
        builds=builds, actor=actor, player_metrics=metrics, health=health,
        fight=fight,
        casts=casts[:80],
        cursor=casts[79]["line"] if len(casts) > 80 else None,
        auras=sorted(auras, key=lambda a: -a["covered_ms"]),
        aura_start=(start - origin) / 1000, aura_end=(stop - origin) / 1000,
        maps=dict(maps),
    )

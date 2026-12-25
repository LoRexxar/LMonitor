"""日志库三维回放。场地按战斗和楼层选择，所有动作只取当前交战。"""

import json

from botend.services import combat_replay_grotto_kithix, combat_replay_ulatek, combat_replay_venom
from botend.services.combat_log_localization import canonical_encounter_id


# 交战编号 -> 已有场景资源键、楼层、底图左上角北/西坐标、中心像素、每像素码数、首领 NPC。
# 资源键只用于取模型，不能拿它当作当前日志的战斗号。
ARENAS = {
    3470: (41, 2606, 525, 476.25, 501, 335, 952.5 / 1002, (259927,)),
    3445: (50, 2608, 885, 127.5, 531, 189, 930 / 1002, (258558, 258557)),
    3455: (59, 2608, 885, 127.5, 433, 465, 930 / 1002, (259181,)),
    3497: (64, 2609, 940, 1033.75, 492.5, 210, 1147.5 / 1002, (261835, 261848, 261843)),
    3420: (69, 2609, 940, 1033.75, 547.5, 481.5, 1147.5 / 1002, (257347,)),
    3421: (71, 2607, 1088, 508.5, 501, 469, 1017 / 1002, (257361, 257368)),
    3429: (77, 2610, 1755, 581.25, 501, 515, 1162.5 / 1002, (257911, 259854)),
    3492: (78, 2610, 1755, 581.25, 500, 174, 1162.5 / 1002, (257758,)),
    # 单首领团本直接使用世界坐标原点，不经过底图像素缩放。
    3379: (3379, 2632, 4755, -12083, 0, 0, 1, (252959,)),
    3513: (3513, 2669, 1828.49, 0, 0, 0, 1, (267861,)),
}


def primary_npcs(encounter):
    profile = ARENAS.get(canonical_encounter_id(encounter))
    return profile[-1] if profile else ()


def arena(fight, maps):
    if fight["kind"] != "首领" or not maps:
        return None
    profile = ARENAS.get(canonical_encounter_id(fight["game_id"]))
    if profile and profile[1] in maps:
        key, floor, north, west, u, v, scale, primary = profile
        return dict(key=key, floor=floor, x=north-v*scale, y=west-u*scale, primary=primary)
    # 没有匹配的场地时仍可按实际码数回看移动和施法，不能套用其他房间。
    return dict(key=0, floor=None, primary=[])


def timeline(db, fight, end, *, facing):
    begin = fight["start_ms"]
    bounds = (fight["start_line"], fight["end_line"], begin, end)
    if fight["kind"] != "首领":
        raise LookupError
    maps = {row[0] for row in db.execute(
        "SELECT DISTINCT map FROM sample WHERE line BETWEEN ? AND ? AND ms BETWEEN ? AND ?", bounds
    )}
    scene = arena(fight, maps)
    if scene is None:
        raise LookupError
    if scene["key"] == 78:
        track = combat_replay_ulatek.timeline(db, fight, end, facing=facing)
    else:
        track = _actions(db, bounds)
    if scene["key"] in (3379, 3513):
        for spell in track["spells"]:
            if str(spell).isdigit() and int(spell) in combat_replay_grotto_kithix.CAST_NAMES:
                track["spells"][spell] = combat_replay_grotto_kithix.CAST_NAMES[int(spell)]
    if scene["key"]:
        track["specials"] = combat_replay_venom.build(db, bounds, scene, facing, track["casts"])
    return dict(track, scene=scene, name=fight["name"])


def _actions(db, bounds):
    """保留实际近战和施法成功，读条被打断或缺少结算时不补造成功动画。"""
    # 玩家只需要动作时间，不重复传输右侧施法时间轴的每条读条和技能名。
    players = {row[0] for row in db.execute("SELECT id FROM actor WHERE family='Player'")}
    rows = db.execute("""
        SELECT ms-?, kind, src, dst, spell, extra_spell FROM fact
        WHERE line BETWEEN ? AND ? AND ms BETWEEN ? AND ? AND kind IN
        ('SPELL_CAST_START','SPELL_CAST_SUCCESS','SPELL_CAST_FAILED','SPELL_INTERRUPT',
         'SWING_DAMAGE','SWING_MISSED')
        ORDER BY ms,line
    """, (bounds[2], *bounds))
    starts, actions, casts = {}, [], []
    for t, kind, src, dst, spell, extra in rows:
        if kind == "SPELL_CAST_START":
            if src not in players:
                starts[src, spell] = t
        elif kind == "SPELL_CAST_SUCCESS":
            actions.append((t, src, 0))
            start = starts.pop((src, spell), None)
            if start is not None and 0 < t-start <= 60000:
                casts.append((start, t, spell, dst, src))
        elif kind == "SPELL_INTERRUPT":
            starts.pop((dst, extra), None)
        elif kind == "SPELL_CAST_FAILED":
            starts.pop((src, spell), None)
        else:
            actions.append((t, src, 1))
    names = dict(db.execute(
        "SELECT id,name FROM ability WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted({str(row[2]) for row in casts})),),
    ))
    casts.sort(key=lambda row: row[0])
    return dict(actions=actions, casts=casts, spells=names)

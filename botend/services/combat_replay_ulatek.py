"""乌拉特克战斗的三维补充轨道。位置、生命和读秒仍由普通回放提供。"""

from botend.services.combat_log_localization import canonical_encounter_id

MAP = 2610
WAVES = {"1298570", "1311807", "1319282", "1292211"}


def supports(fight):
    return fight["kind"] == "首领" and canonical_encounter_id(fight["game_id"]) == 3492


def timeline(db, fight, end, *, facing):
    """只读本次交战。施法点只认同一行施法者的坐标，不拿目标坐标代替。"""
    if not supports(fight):
        raise LookupError
    begin = fight["start_ms"]
    bounds = (fight["start_line"], fight["end_line"], begin, end)
    if not db.execute(
        "SELECT 1 FROM sample WHERE line BETWEEN ? AND ? AND ms BETWEEN ? AND ? AND map=? LIMIT 1",
        (*bounds, MAP),
    ).fetchone():
        raise LookupError
    # 一次顺序读取动作和指定机制。兼容没有 replay_aura 的早期日志索引。
    rows = db.execute("""
        SELECT ms-?, kind, src, dst, spell, line
        FROM fact WHERE line BETWEEN ? AND ? AND ms BETWEEN ? AND ?
        AND (kind IN ('SPELL_CAST_START','SPELL_CAST_SUCCESS','SWING_DAMAGE','SWING_MISSED','UNIT_DIED')
          OR (spell IN ('1295360','1300312','1307612') AND kind IN ('SPELL_AURA_APPLIED','SPELL_AURA_REMOVED'))
          OR (spell='1292403' AND kind='SPELL_DAMAGE'))
        ORDER BY ms,line
    """, (begin, *bounds))
    starts, carrying, eggs, casts, waves, hits, actions = {}, {}, [], [], [], [], []

    def sample(line, actor):
        row = db.execute(
            f"SELECT x,y,{'facing' if facing else 'NULL'} FROM sample WHERE line=? AND actor=? AND map=?",
            (line, actor, MAP),
        ).fetchone()
        return tuple(row) if row else None

    players = {row[0] for row in db.execute(
        "SELECT id FROM actor WHERE family='Player' AND id IN (SELECT DISTINCT actor FROM sample WHERE line BETWEEN ? AND ?)",
        bounds[:2],
    )}
    for t, kind, src, dst, spell, line in rows:
        spell = str(spell)
        if kind == "SPELL_CAST_START":
            if src not in players:
                starts[src, spell] = t
        elif kind == "SPELL_CAST_SUCCESS":
            # 玩家成功施法和近战命中驱动动作，首领读条要求起止成对。
            if src in players:
                actions.append((t, src, 0))
            start = starts.pop((src, spell), None)
            if start is not None and 0 < t - start <= 60000:
                casts.append((start, t, spell, dst, src))
            if spell in WAVES:
                waves.append((start, t, spell, sample(line, src)))
        elif kind.startswith("SWING_"):
            actions.append((t, src, 1))
        elif kind == "SPELL_DAMAGE":
            hits.append((t, dst, sample(line, dst)))
        elif kind == "SPELL_AURA_APPLIED":
            if dst in players:
                carrying.setdefault((dst, spell), t)
        elif kind == "SPELL_AURA_REMOVED":
            start = carrying.pop((dst, spell), None)
            if start is not None:
                eggs.append((start, t, dst, spell))
        elif kind == "UNIT_DIED":
            for key in [k for k in carrying if k[0] == dst]:
                eggs.append((carrying.pop(key), t, *key))
    for key, start in carrying.items():
        eggs.append((start, end - begin + 1, *key))
    return dict(actions=actions, casts=casts, waves=waves, hits=hits, eggs=sorted(eggs))

"""乌拉特克战斗的三维补充轨道。位置、生命和读秒仍由普通回放提供。"""

from botend.services.combat_log_localization import canonical_encounter_id, npc_id

MAP = 2610
WAVES = {"1298570", "1311807", "1319282", "1292211"}


def supports(fight):
    return fight["kind"] == "首领" and canonical_encounter_id(fight["game_id"]) == 3492


def _ground(db, bounds, eggs, hatching, removed, deaths):
    """区分可定位的卵巢和只有拾取记录的蛇卵。所有时刻相对本场开战。"""
    first, last, begin, end = bounds
    ground, guards = [], []
    for actor, guid in db.execute("SELECT id,guid FROM actor WHERE family IN ('Creature','Vehicle')"):
        npc = npc_id(guid)
        if npc not in (263535, 271194, 264045):
            continue
        point = db.execute("""
            SELECT ms,x,y FROM sample WHERE actor=? AND line BETWEEN ? AND ?
            AND ms BETWEEN ? AND ? AND map=? ORDER BY ms,line LIMIT 1
        """, (actor, *bounds, MAP)).fetchone()
        if point is None:
            continue
        t, x, y = point
        if npc == 264045:
            if actor in deaths:
                guards.append((y, deaths[actor]))
            continue
        # 位置固定的卵巢常有数秒不受击。存续期看光环移除或死亡，不按玩家断采样隐藏。
        stop = min(removed.get(actor, float("inf")), deaths.get(actor, float("inf")))
        if stop == float("inf"):
            stop = db.execute("""
                SELECT MAX(ms) FROM sample WHERE actor=? AND line BETWEEN ? AND ?
                AND ms BETWEEN ? AND ? AND map=?
            """, (actor, *bounds, MAP)).fetchone()[0] - begin
        if stop > t - begin:
            ground.append(dict(kind="clutch", actor=actor, start=t-begin, end=stop, x=x, y=y))

    for pickup, _, actor, spell in eggs:
        # 光环这一行经常不带坐标。只用拾取者本人前后 1 秒内的同地图采样。
        ms = begin + pickup
        near = db.execute("""
            SELECT ms,x,y FROM sample WHERE actor=? AND line BETWEEN ? AND ? AND ms BETWEEN ? AND ?
            AND map=? ORDER BY ABS(ms-?),line LIMIT 1
        """, (actor, first, last, max(begin, ms-1000), min(end, ms+1000), MAP, ms)).fetchone()
        if not near or not pickup:
            continue
        _, x, y = near
        big = spell == "1300312"
        # 没有实体的普通卵沿用教学回放四秒拾取预示，不把预示时间当生成时间。
        start = max(0, pickup-4000)
        shield = None
        if big:
            cast = max((t for t in hatching if 0 < pickup-t <= 60000), default=None)
            if cast is not None:
                start = cast
                # 2610 两翼在世界坐标 y 轴两侧，只以同翼守卫的确切死亡为解除时刻。
                shield = max((t for side, t in guards if side*y > 0 and start < t <= pickup), default=None)
        ground.append(dict(kind="big" if big else "small", start=start, end=pickup, x=x, y=y,
                           actor=actor, shield=shield))
    return sorted(ground, key=lambda item: item["start"])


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
          OR (spell IN ('1290990','1311807','1319282') AND kind='SPELL_AURA_REMOVED')
          OR (spell='1292403' AND kind='SPELL_DAMAGE'))
        ORDER BY ms,line
    """, (begin, *bounds))
    starts, carrying, eggs, casts, waves, hits, actions = {}, {}, [], [], [], [], []
    hatching, removed, deaths, channels = [], {}, {}, {}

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
            if spell == "1306862":
                hatching.append(t)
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
                waves.append([start, t, spell, sample(line, src)])
                if spell in ("1311807", "1319282"):
                    channels[src, spell] = waves[-1]
        elif kind.startswith("SWING_"):
            actions.append((t, src, 1))
        elif kind == "SPELL_DAMAGE":
            hits.append((t, dst, sample(line, dst)))
        elif kind == "SPELL_AURA_APPLIED":
            if dst in players:
                carrying.setdefault((dst, spell), t)
        elif kind == "SPELL_AURA_REMOVED":
            if spell == "1290990":
                removed[dst] = t
            wave = channels.pop((dst, spell), None)
            if wave:
                wave.append(t)
            start = carrying.pop((dst, spell), None)
            if start is not None:
                eggs.append((start, t, dst, spell))
        elif kind == "UNIT_DIED":
            deaths[dst] = t
            for key in [k for k in carrying if k[0] == dst]:
                eggs.append((carrying.pop(key), t, *key))
    for key, start in carrying.items():
        eggs.append((start, end - begin + 1, *key))
    ground = _ground(db, bounds, eggs, hatching, removed, deaths)
    return dict(actions=actions, casts=casts, waves=waves, hits=hits, eggs=sorted(eggs), ground=ground)

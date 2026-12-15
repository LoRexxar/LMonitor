"""客户端效果只描述指定构建的字段。战士法反实证另按公开场次限定。"""

# SpellMisc.Attributes_1 的 No Reflection 位。缺失此位不提供正向证据。
NO_REFLECTION = 0x80
# 仅直接施加到目标的周期伤害和周期吸取。持续地面光环单列。
PERIODIC_DAMAGE = {3, 53, 89}
ENEMY_TARGETS = {2, 6, 15, 16, 24, 28, 77, 104, 110}
UNIT_TARGETS = ENEMY_TARGETS | {25}
AURA_EFFECTS = {6, 27, 35, 65, 119, 128, 129, 143}
TRIGGER_EFFECTS = {32, 64, 140, 141, 142, 148, 151, 160}


def effects_for(journal, effects, difficulty=8):
    grouped = {}
    for row in effects:
        grouped.setdefault(row['EffectIndex'], []).append(row)
    return [row for key in sorted(grouped, key=int) for row in journal.select(grouped[key], difficulty)]


def spell_mechanics(selected, misc, duration):
    result = []
    for row in selected:
        effect = int(row['Effect'])
        aura = int(row.get('EffectAura') or 0)
        tick = int(row.get('EffectAuraPeriod') or 0)
        trigger = int(row.get('EffectTriggerSpell') or 0)
        targets = {int(row.get(f'ImplicitTarget_{slot}') or 0) for slot in (0, 1)}
        kind = {
            2: 'direct_damage', 10: 'heal', 28: 'summon', 38: 'remove_aura', 68: 'interrupt_cast',
            98: 'knockback',
        }.get(effect)
        if effect in AURA_EFFECTS:
            kind = 'aura'
            if tick and aura in PERIODIC_DAMAGE:
                if effect != 6:
                    kind = 'area_periodic'
                elif targets & UNIT_TARGETS and (duration < 0 or duration > tick):
                    kind = 'dot'
                else:
                    kind = 'periodic_unknown'
            elif tick and aura == 8:
                kind = 'hot'
        if kind or trigger:
            result.append(dict(
                kind=kind or 'trigger', effect=effect, aura=aura, tick=tick or None,
                duration=duration if effect in AURA_EFFECTS and duration else None,
                target='敌方单位' if targets & ENEMY_TARGETS else '指定单位' if 25 in targets
                       else '施法者或附近区域' if targets & {1, 22, 18} else '',
                targets=sorted(targets - {0}),
                trigger=trigger if effect in TRIGGER_EFFECTS or aura in {23, 227} else None,
            ))
    return dict(effects=result, no_reflection=bool(int(misc.get('Attributes_1') or 0) & NO_REFLECTION),
                spell_misc_id=int(misc['ID']) if misc.get('ID') else None)


# 经人工核对的公开 WCL 返伤片段，ID 为 NPC 游戏编号和来袭技能编号。
# 三个时间依次为原始施法、法反移除、23920 对原施法者返伤。单位为报告毫秒。
# 这些是指定 PTR 样本的观察，WCL 未提供可核实的客户端构建号。
REVIEWED_REFLECTION = {
    (42333, 1326283): {
        'state': 'confirmed', 'code': '29D4TQ38yLWjrh6n', 'fight': 2,
        'source': 'WCL 四次成对出现：定向施法、战士法反光环消耗、23920 向原施法者返伤',
        'pairs': [
            [3910365, 3910443, 3910515], [3941348, 3941751, 3942148],
            [3973367, 3973524, 3973692], [4004391, 4004696, 4005004],
        ],
    },
    (42333, 1323494): {
        'state': 'candidate', 'code': '29D4TQ38yLWjrh6n', 'fight': 2,
        'source': 'WCL 一次较宽时间窗内见定向施法与返伤，原技能归属仍待直接证据',
        'pairs': [[3892409, 3893283, 3894202]],
    },
}



def reflection_candidates(events, actors):
    """WCL 用 23920 表示返伤。时序配对作为候选，不能从缺位推断。"""
    casts = {}
    aura_ends = {}
    candidates = {}
    for event in events:
        sid, kind = event.get('abilityGameID'), event['type']
        source, target, timestamp = event.get('sourceID'), event.get('targetID'), event['timestamp']
        if kind == 'cast' and sid and sid > 1 and source in actors and target not in actors and target and target > 0:
            pair = (source, target)
            old = casts.get(pair)
            ambiguous = old is not None and timestamp - old[1] <= 500 and sid != old[0]
            casts[pair] = (sid, timestamp, ambiguous)
        elif sid == 23920 and kind == 'removebuff' and source == target:
            aura_ends[source] = timestamp
        elif sid == 23920 and kind == 'damage' and source not in actors and target in actors:
            cast = casts.get((target, source))
            removed = aura_ends.pop(source, None)
            if cast and not cast[2] and removed is not None and 0 <= removed - cast[1] <= 500 and 0 <= timestamp - removed <= 800:
                npc = actors[target]['gameID']
                candidates.setdefault((npc, cast[0]), []).append([cast[1], removed, timestamp])
    return [dict(npc=npc, spell=sid, pairs=pairs) for (npc, sid), pairs in candidates.items()]

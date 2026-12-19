"""大秘境难度的 DB2 字段与明确标记，实战事件独立统计。"""

DIFFICULTY = 8
PASSIVE, CHANNEL = 0x40, 0x44
NO_REFLECTION, ALLOW_REFLECTION, REFLECTION_DEFENDS = 0x80, 0x1, 0x20000000
SILENCE, ALWAYS_INTERRUPT = 0x1, 0x2000

CONTROL_MECHANICS = {
    1: 'charm', 2: 'disorient', 5: 'fear', 6: 'grip', 7: 'root',
    9: 'silence', 10: 'sleep', 12: 'stun', 13: 'freeze', 14: 'incapacitate',
    17: 'polymorph', 24: 'horror', 27: 'daze', 30: 'sap',
}
CONTROL_AURAS = {5: 'confuse', 6: 'charm', 7: 'fear', 12: 'stun', 26: 'root', 27: 'silence', 298: 'stun'}
MOVE_EFFECTS = {98: 'knockback', 124: 'pull', 144: 'knockback', 145: 'pull'}


def number(row, field):
    value = row.get(field)
    return int(value) if value not in (None, '') else None


# 每个选择器只说明当前效果的目标。来源点、落点、上限和连锁数不代表实际命中人数。
def selectors(row):
    return {value for key in ('ImplicitTarget_0', 'ImplicitTarget_1') if (value := number(row, key))}


def cast_style(a0, a1, cast_ms):
    if a0 is not None and a0 & PASSIVE:
        return 'passive'
    if a1 is None:
        return 'unknown'
    if a1 & CHANNEL:
        return 'channel'
    if cast_ms is None or cast_ms < 0:
        return 'unknown'
    return 'cast' if cast_ms else 'instant'


def field_evidence(build, difficulty, sources, effects, cast_ms):
    """新导入和旧快照共用这一入口。缺少字段时不按零值解释。"""
    misc = sources.get('SpellMisc', {})
    category = sources.get('SpellCategories', {})
    a0, a1, a7 = (number(misc, k) for k in ('Attributes_0', 'Attributes_1', 'Attributes_7'))
    prevention = number(category, 'PreventionType')
    reflection = []
    if a1 is not None and a1 & NO_REFLECTION:
        reflection.append('blocked')
    if a7 is not None:
        if a7 & REFLECTION_DEFENDS:
            reflection.append('defends')
        if a7 & ALLOW_REFLECTION:
            reflection.append('allowed')
    controls = {CONTROL_MECHANICS.get(number(category, 'Mechanic'))}
    selected = set()
    for row in effects:
        selected.update(selectors(row))
        kind = number(row, 'Effect')
        controls.add(MOVE_EFFECTS.get(kind))
        if kind == 68:
            controls.add('interrupt')
        controls.add(CONTROL_MECHANICS.get(number(row, 'EffectMechanic')))
        controls.add(CONTROL_AURAS.get(number(row, 'EffectAura')))
    return dict(build=build, difficulty=difficulty, sources=sources, effects=effects,
                cast_style=cast_style(a0, a1, cast_ms),
                targets=sorted(selected),
                controls=sorted(controls - {None}), reflection=reflection,
                silence=None if prevention is None else bool(prevention & SILENCE),
                interrupt_flag=None if a7 is None else bool(a7 & ALWAYS_INTERRUPT))


def classify_spell(build, misc, category, interrupts, limits, effects, cast_ms):
    selected = [{key: number(row, key) for key in (
        'ID', 'DifficultyID', 'EffectIndex', 'Effect', 'EffectAura', 'EffectMechanic',
        'ImplicitTarget_0', 'ImplicitTarget_1', 'EffectChainTargets',
    )} for row in effects]
    sources = {
        name: {'id': number(row, 'ID'), 'difficulty': number(row, 'DifficultyID'),
               **{field: number(row, field) for field in fields}}
        for name, row, fields in (
            ('SpellMisc', misc, ('Attributes_0', 'Attributes_1', 'Attributes_2', 'Attributes_4', 'Attributes_7', 'CastingTimeIndex')),
            ('SpellCategories', category, ('DefenseType', 'PreventionType', 'Mechanic')),
            ('SpellInterrupts', interrupts, ('InterruptFlags', 'ChannelInterruptFlags_0', 'ChannelInterruptFlags_1')),
            ('SpellTargetRestrictions', limits, ('MaxTargets',)),
        ) if row
    }
    return field_evidence(build, DIFFICULTY, sources, selected, cast_ms)

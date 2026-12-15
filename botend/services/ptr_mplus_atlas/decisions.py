"""冒险手册难度下的客户端判定。真实日志证据独立归集。"""

DIFFICULTY = 8
ABILITY, PASSIVE, NO_IMMUNITIES = 0x10, 0x40, 0x20000000
CHANNEL, NO_REFLECTION = 0x44, 0x80
ALLOW_REFLECTION, ALWAYS_INTERRUPT, REFLECTION_DEFENDS = 0x1, 0x2000, 0x20000000
SILENCE = 0x1
# SpellInterruptFlags 和 SpellAuraInterruptFlags 是两个独立的位域。
DAMAGE_CANCELS = 0x400
CHANNEL_DAMAGE = 0x2
CHANNEL_ENTERING_COMBAT = 0x10000000
CONTROL_MECHANICS = {
    1: 'charm', 2: 'disorient', 5: 'fear', 6: 'displacement', 7: 'root',
    9: 'silence', 10: 'sleep', 12: 'stun', 13: 'freeze', 14: 'incapacitate',
    17: 'polymorph', 24: 'fear', 27: 'daze', 30: 'incapacitate',
}
CONTROL_AURAS = {5: 'confuse', 6: 'charm', 7: 'fear', 12: 'stun', 26: 'root', 27: 'silence', 298: 'stun'}
MOVE_EFFECTS = {98: 'knockback', 124: 'pull', 144: 'knockback', 145: 'pull'}


def number(row, field):
    value = row.get(field)
    return int(value) if value not in (None, '') else None


def selectors(row):
    return {value for key in ('ImplicitTarget_0', 'ImplicitTarget_1') if (value := number(row, key))}


def target_type(effects, limits):
    targets = set().union(*(selectors(effect) for effect in effects))
    if (number(limits, 'MaxTargets') or 0) > 1 or any(
        (number(effect, 'EffectChainTargets') or 0) > 1 for effect in effects
    ):
        return 'area'
    if targets == {6}:
        return 'enemy'
    if targets == {25}:
        return 'unit'
    if targets == {1}:
        return 'self'
    if targets and targets <= {21, 35, 45, 57}:
        return 'friendly'
    if targets & {15, 16, 18, 22, 24, 30, 31, 63, 104, 110}:
        return 'area'
    return 'unknown'


def inflicted_controls(effects, category):
    result = set()
    category_control = CONTROL_MECHANICS.get(number(category, 'Mechanic'))
    for effect in effects:
        kind = number(effect, 'Effect')
        if kind in MOVE_EFFECTS:
            result.add(MOVE_EFFECTS[kind])
        elif kind == 68:
            result.add('interrupt')
        elif kind in {6, 27, 35, 65, 119, 128, 129, 143}:
            mechanic = CONTROL_MECHANICS.get(number(effect, 'EffectMechanic')) or category_control
            control = mechanic or CONTROL_AURAS.get(number(effect, 'EffectAura'))
            if control:
                result.add(control)
    return sorted(result)


def static_reflection(a0, a1, a7, defense, target, effects):
    if a1 is not None and a1 & NO_REFLECTION:
        return 'blocked', 'SpellMisc Attributes_1 命中 0x80 禁止反射位'
    if a7 is not None and a7 & REFLECTION_DEFENDS:
        return 'defends', 'SpellMisc Attributes_7 命中 0x20000000，只标记防御效果'
    if None in (a0, a1, a7):
        return 'unknown', '缺少反射判定所需的 SpellMisc 字段'
    if a0 & (PASSIVE | NO_IMMUNITIES):
        return 'unknown', '被动或无视免疫字段使常规反射推断不适用'
    if target != 'enemy' or not any(number(effect, 'Effect') == 2 and selectors(effect) == {6} for effect in effects):
        return 'unknown', '缺少直接命中的敌对单体伤害依据'
    if a7 & ALLOW_REFLECTION:
        return 'likely', '命中明确允许反射位且有敌对单体直接伤害'
    if defense == 1 and not a0 & ABILITY:
        return 'likely', '魔法防御类型的敌对单体直接伤害，客户端未标记排除条件'
    return 'unknown', '防御类型或能力标志不足以支持常规反射推断'


def static_interrupt(a0, a1, a7, cast_ms, prevention, interrupts):
    if a0 is not None and a0 & PASSIVE:
        return 'passive', 'inapplicable', '客户端标为被动'
    if a1 is None:
        return 'unknown', 'unknown', '缺少施法属性'
    style = 'channel' if a1 & CHANNEL else 'cast' if cast_ms and cast_ms > 0 else 'instant' if cast_ms == 0 else 'unknown'
    if style == 'instant':
        return style, 'inapplicable', '无施法时间且无引导属性'
    if style == 'unknown':
        return style, 'unknown', '缺少基础施法时间或引导依据'
    if a7 is not None and a7 & ALWAYS_INTERRUPT:
        return style, 'likely', '适用读条或引导，命中 Attributes_7 的 0x2000 特殊打断位'
    if prevention is not None and prevention & SILENCE:
        return style, 'likely', '适用读条或引导，PreventionType 命中沉默位'
    flags = number(interrupts, 'InterruptFlags')
    channel_flags = number(interrupts, 'ChannelInterruptFlags_0')
    if prevention is None or a7 is None or flags is None:
        return style, 'unknown', '缺少防止施法条件、特殊位或打断表记录'
    if style == 'channel' and channel_flags is None:
        return style, 'unknown', '缺少引导中断字段'
    # 参考 CanBeInterrupted 的非玩家分支。触发取消不能证明玩家主动打断成功。
    if flags & DAMAGE_CANCELS:
        return style, 'unknown', '受伤可取消施法，主动打断能力待核'
    if style == 'channel' and channel_flags & (CHANNEL_DAMAGE | CHANNEL_ENTERING_COMBAT):
        return style, 'unknown', '引导有受伤或进入战斗中断条件，主动打断能力待核'
    return style, 'unlikely', '适用读条或引导，未命中沉默门槛或特殊打断位'


def classify_spell(build, misc, category, interrupts, limits, effects, cast_ms):
    a0, a1, a7 = (number(misc, k) for k in ('Attributes_0', 'Attributes_1', 'Attributes_7'))
    defense, prevention = (number(category, k) for k in ('DefenseType', 'PreventionType'))
    target = target_type(effects, limits)
    reflect, reflect_reason = static_reflection(a0, a1, a7, defense, target, effects)
    style, interrupt, interrupt_reason = static_interrupt(a0, a1, a7, cast_ms, prevention, interrupts)
    return dict(build=build, difficulty=DIFFICULTY, cast_style=style, target=target,
                controls=inflicted_controls(effects, category),
                effects=[{key: number(row, key) for key in (
                    'ID', 'DifficultyID', 'EffectIndex', 'Effect', 'EffectAura', 'EffectMechanic',
                    'ImplicitTarget_0', 'ImplicitTarget_1', 'EffectChainTargets',
                )} for row in effects],
                reflection=dict(state=reflect, reason=reflect_reason),
                interrupt=dict(state=interrupt, reason=interrupt_reason),
                sources={
                    name: {'id': number(row, 'ID'), 'difficulty': number(row, 'DifficultyID'),
                           **{field: number(row, field) for field in fields}}
                    for name, row, fields in (
                        ('SpellMisc', misc, ('Attributes_0', 'Attributes_1', 'Attributes_7', 'CastingTimeIndex')),
                        ('SpellCategories', category, ('DefenseType', 'PreventionType', 'Mechanic')),
                        ('SpellInterrupts', interrupts, ('InterruptFlags', 'ChannelInterruptFlags_0', 'ChannelInterruptFlags_1')),
                        ('SpellTargetRestrictions', limits, ('MaxTargets',)),
                    ) if row
                })

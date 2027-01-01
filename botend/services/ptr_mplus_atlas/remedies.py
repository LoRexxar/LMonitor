"""将怪物光环的驱散类型、机制和效果分别归类。角色技能只按对应字段匹配。"""

from botend.services.journal_skill_art import section_icon_urls

from .mechanics import AURA_EFFECTS, PERIODIC_DAMAGE
from .player_dispels import ICON_FILES, SPECS, TOOLS, VERSION

# SpellMechanic 与 SpellAura 是两个独立的编号空间。
MECHANICS = {
    1: '魅惑', 2: '迷惑', 3: '缴械', 5: '恐惧', 7: '定身', 9: '沉默', 10: '睡眠',
    11: '诱捕', 12: '昏迷', 13: '冻结', 14: '瘫痪', 15: '流血', 17: '变形', 18: '放逐',
    24: '惊骇', 27: '眩晕', 30: '闷棍',
}
AURAS = {
    5: '迷惑', 6: '魅惑', 7: '恐惧', 12: '昏迷', 26: '定身', 27: '沉默', 33: '移动减缓',
    60: '沉默', 67: '缴械', 297: '定身', 298: '昏迷', 301: '治疗吸收', 407: '恐惧', 455: '定身',
    **dict.fromkeys(PERIODIC_DAMAGE, '持续伤害'),
}
MOVEMENT = ('定身', '诱捕', '移动减缓')
CONTROL = ('魅惑', '迷惑', '缴械', '恐惧', '沉默', '睡眠', '昏迷', '冻结', '瘫痪', '变形', '放逐', '惊骇', '闷棍')
GROUPS = ('移动限制', '诱捕', '移动减缓', '定身', '眩晕', '控制效果', *CONTROL, '持续伤害', '流血', '治疗吸收')

# 老投影未保存 Attributes_4。只补足已核对版本和行号的魔法增益，不将缺失值视为可偷取。
LEGACY_ATTR4 = {
    636287: 64, 802875: 0, 808283: 0, 818330: 0, 821195: 65,
    867804: 129, 868614: 64, 873011: 64, 873330: 0, 873758: 4225,
}
DEBUFF, NO_IMMUNITIES, NO_STEAL = 0x04000000, 0x20000000, 0x40
# 这些解控来自获得机制免疫时清除已有光环，不能绕过 No Immunities。
PURGE_ON_IMMUNITY = {1044, 190784, 47585, 48792, 49039, 1953}
ACTIONS = [dict(row, player=player) for player, rows in TOOLS.items() for row in rows]
CATALOG = dict(version=VERSION, players={k: v.split() for k, v in SPECS.items()}, groups=GROUPS, actions=ACTIONS)


def school_purge(evidence, misc, schools):
    # 仅对照 SpellAura 39 学派掩码与 Attributes_1 的 0x8000 位。只做单独查询。
    # 旧版八本逐行核对过，带 No School Immunities 的行也都带 No Immunities。
    flags = misc.get('Attributes_0')
    flags2 = misc.get('Attributes_2')
    if not schools or flags is None or flags & NO_IMMUNITIES:
        return set()
    if flags2 is None and evidence.get('build') != '12.2.0.71509':
        return set()
    if (flags2 or 0) & 0x04000000:
        return set()
    kinds = {'全部学派'}
    if schools == ['物理']:
        kinds.add('物理学派')
    elif '物理' not in schools:
        kinds.add('非物理学派')
    return kinds


def classify(spell, actions=ACTIONS):
    evidence = spell.get('assessment') or {}
    sources = evidence.get('sources', {})
    misc = sources.get('SpellMisc', {})
    attrs = misc.get('Attributes_0')
    rows = [e for e in evidence.get('effects', ()) if e.get('Effect') in AURA_EFFECTS]
    mechanics = {sources.get('SpellCategories', {}).get('Mechanic')}
    mechanics.update(e.get('EffectMechanic') for e in rows)
    kinds = {MECHANICS[k] for k in mechanics if k in MECHANICS}
    kinds.update(AURAS[e['EffectAura']] for e in rows if e.get('EffectAura') in AURAS)
    dispel = spell.get('dispel')
    if dispel == '流血':
        kinds.add('流血')
    if kinds.intersection(MOVEMENT):
        kinds.add('移动限制')
    if kinds.intersection(CONTROL):
        kinds.add('控制效果')

    # 光环机制为流血并不等于驱散类型 11。属性中的法术学派也不是驱散类型。
    keys = kinds - {'流血'}
    if dispel:
        keys.add(dispel)
    attr4 = misc.get('Attributes_4')
    if attr4 is None and evidence.get('build') in ('12.2.0.71509', VERSION):
        attr4 = LEGACY_ATTR4.get(misc.get('id'))
    schools = school_purge(evidence, misc, spell.get('school')) if rows else set()
    matches = []
    for index, action in enumerate(actions):
        if action['target'] == '敌方':
            if dispel not in action['kinds']:
                continue
            if action['id'] == 30449 and (attr4 is None or attr4 & NO_STEAL):
                continue
        elif action['target'] == '免疫':
            if schools.isdisjoint(action['kinds']):
                continue
        elif keys.isdisjoint(action['kinds']):
            continue
        elif action['id'] in PURGE_ON_IMMUNITY and (attrs is None or attrs & NO_IMMUNITIES):
            continue
        matches.append(index)
    return dict(tags=[g for g in GROUPS if g in kinds], actions=matches,
                debuff=bool(rows and attrs is not None and attrs & DEBUFF),
                no_steal=bool(attr4 is not None and attr4 & NO_STEAL))


def annotate_atlas(projection, catalog=None):
    # 不改动持久化快照。具体 NPC、场次及波次的光环方向由当前范围的记录决定。
    if catalog is None:
        catalog = dict(CATALOG, icons=ICON_FILES)
    icons = catalog['icons']
    images = section_icon_urls({'icon': fid} for fid in icons.values())
    projection['remedies'] = dict(CATALOG, version=catalog['version'], actions=catalog['actions'],
                                  icons={sid: images[fid] for sid, fid in icons.items() if fid in images})
    for spell in projection.get('spells', {}).values():
        spell['remedy'] = classify(spell, catalog['actions'])

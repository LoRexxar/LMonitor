"""客户端效果只描述指定构建的字段。战士法反实证另按公开场次限定。"""

from .decisions import DIFFICULTY, NO_REFLECTION, field_evidence

PERIODIC_DAMAGE = {3, 53, 89}
AURA_EFFECTS = {6, 27, 35, 65, 119, 128, 129, 143}
TRIGGER_EFFECTS = {32, 64, 140, 141, 142, 148, 151, 160}


def effects_for(journal, effects, difficulty=8):
    grouped = {}
    for row in effects:
        grouped.setdefault(row['EffectIndex'], []).append(row)
    return [row for key in sorted(grouped, key=int) for row in journal.select(grouped[key], difficulty)]


def effect_kind(effect, aura):
    if effect in AURA_EFFECTS:
        if aura in PERIODIC_DAMAGE:
            return 'dot' if effect == 6 else 'area_periodic'
        return 'hot' if aura == 8 else 'aura'
    return {2: 'direct_damage', 10: 'heal', 28: 'summon', 38: 'remove_aura',
            68: 'interrupt_cast', 98: 'knockback'}.get(effect)


def spell_mechanics(selected, misc, duration):
    result = []
    for row in selected:
        effect = int(row['Effect'])
        aura = int(row.get('EffectAura') or 0)
        trigger = int(row.get('EffectTriggerSpell') or 0)
        kind = effect_kind(effect, aura)
        if not kind and not trigger:
            continue
        targets = {int(row.get(f'ImplicitTarget_{slot}') or 0) for slot in (0, 1)}
        result.append(dict(
            kind=kind or 'trigger', effect=effect, aura=aura,
            tick=int(row.get('EffectAuraPeriod') or 0) or None,
            duration=duration if effect in AURA_EFFECTS and duration else None,
            targets=sorted(targets - {0}),
            trigger=trigger if effect in TRIGGER_EFFECTS or aura in {23, 227} else None,
        ))
    return dict(effects=result, no_reflection=bool(int(misc.get('Attributes_1') or 0) & NO_REFLECTION),
                spell_misc_id=int(misc['ID']) if misc.get('ID') else None)


def refresh_evidence(spell):
    """基于已保存的 DB2 行重新读取事实，旧判断与旧标签均不参与。"""
    old = spell.get('assessment') or {}
    evidence = field_evidence(old.get('build'), old.get('difficulty', DIFFICULTY),
                              old.get('sources', {}), old.get('effects', []), spell.get('cast'))
    if 'SpellMisc' not in evidence['sources'] and spell.get('no_reflection'):
        evidence['reflection'].append('blocked')
    spell['assessment'] = evidence
    for effect in spell.get('effects', []):
        effect.pop('target', None)
        kind = effect_kind(effect.get('effect'), effect.get('aura'))
        if kind:
            effect['kind'] = kind

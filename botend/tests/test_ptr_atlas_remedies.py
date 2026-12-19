"""怪物光环的分类口径与职业技能目录。"""

from unittest import TestCase

from botend.services.ptr_mplus_atlas.decisions import classify_spell
from botend.services.ptr_mplus_atlas.remedies import ACTIONS, GROUPS, SPECS, TOOLS, VERSION, annotate_atlas, classify


def aura(mechanic=0, effect_mechanic=0, aura_id=4, dispel='', school='物理', **attrs):
    misc = dict(dict(Attributes_0=0, Attributes_2=0, Attributes_4=0), **attrs)
    evidence = classify_spell(VERSION, misc, dict(Mechanic=mechanic), {}, {},
                              [dict(Effect=6, EffectAura=aura_id, EffectMechanic=effect_mechanic)], 0)
    return dict(assessment=evidence, school=[school], dispel=dispel)


def ids(spell, target):
    return {ACTIONS[index]['id'] for index in classify(spell)['actions'] if ACTIONS[index]['target'] == target}


class AtlasRemediesTests(TestCase):
    def test_player_skill_icons(self):
        data = {}
        annotate_atlas(data)
        icons = data['remedies']['icons']
        self.assertEqual(set(icons), {action['id'] for action in ACTIONS})
        self.assertTrue(all(url.startswith('https://oss.wowdaily.cn/') for url in icons.values()))
        self.assertNotEqual(icons[116841], icons[374251])

    def test_speed_loss_is_not_a_snare(self):
        slow = aura(aura_id=33)
        self.assertEqual(classify(slow)['tags'], ['移动限制', '移动减缓'])
        self.assertNotIn(116841, ids(slow, '队友'))
        self.assertIn(48020, ids(slow, '自身'))
        for snare in (aura(mechanic=11), aura(effect_mechanic=11)):
            self.assertEqual(classify(snare)['tags'], ['移动限制', '诱捕'])
            self.assertIn(116841, ids(snare, '队友'))
            self.assertIn(198793, ids(snare, '自身'))
        root = aura(aura_id=26)
        self.assertIn(116841, ids(root, '队友'))
        self.assertNotIn(198793, ids(root, '自身'))

    def test_no_deduction_from_descriptions_school_or_triggers(self):
        spell = aura(school='暗影')
        spell.update(description='施放诅咒，降低移动速度并造成流血', bleed=True, effects=[dict(trigger=2)])
        data = dict(spells={'1': spell, '2': aura(11, dispel='魔法')})
        annotate_atlas(data)
        self.assertEqual(spell['remedy']['tags'], [])
        self.assertFalse(ids(spell, '队友'))
        self.assertFalse(classify({})['actions'])
        self.assertNotIn(374251, ids(aura(mechanic=15), '队友'))
        self.assertIn(374251, ids(aura(dispel='流血'), '队友'))
        self.assertNotIn(527, ids(spell, '队友'))

    def test_immunity_and_steal_exclusions(self):
        self.assertIn(1022, ids(aura(), '免疫'))
        self.assertNotIn(1022, ids(aura(school='自然', dispel='流血'), '免疫'))
        self.assertFalse(ids(aura(Attributes_2=0x04000000), '免疫'))
        blocked = aura(mechanic=7, Attributes_0=0x20000000)
        self.assertFalse(ids(blocked, '免疫'))
        self.assertNotIn(1044, ids(blocked, '队友'))
        effect = aura(dispel='魔法', Attributes_4=64)
        self.assertIn(19801, ids(effect, '敌方'))
        self.assertNotIn(30449, ids(effect, '敌方'))
        misc = effect['assessment']['sources']['SpellMisc']
        del misc['Attributes_4']
        misc['id'] = 873330
        self.assertIn(30449, ids(effect, '敌方'))
        effect['assessment']['build'] = '其他版本'
        self.assertNotIn(30449, ids(effect, '敌方'))

    def test_specializations_and_upgrades(self):
        self.assertEqual(set(TOOLS), set(SPECS))
        self.assertEqual((len(TOOLS), sum(len(v.split()) for v in SPECS.values())), (13, 40))
        for player, rows in TOOLS.items():
            for spec in SPECS[player].split():
                self.assertTrue(any(not a['specs'] or spec in a['specs'] for a in rows))
            for a in rows:
                self.assertLessEqual(set(a['specs']), set(SPECS[player].split()))
                self.assertLessEqual(set(a['kinds']), set(GROUPS) | {
                    '魔法', '疾病', '诅咒', '中毒', '激怒', '全部学派', '非物理学派', '物理学派'})
        priest = {a['kinds'][0]: a for a in TOOLS['牧师'] if a['id'] == 527}
        self.assertEqual(priest['魔法']['talents'], [])
        self.assertEqual(priest['疾病']['talents'][0]['id'], 390632)
        self.assertNotIn('暗影', priest['疾病']['specs'])
        self.assertIn(8143, ids(aura(effect_mechanic=5), '队友'))
        self.assertNotIn(8143, ids(aura(mechanic=24), '队友'))

    def test_independent_aura_evidence(self):
        self.assertTrue(classify(aura(Attributes_0=0x04000000))['debuff'])
        self.assertFalse(classify(aura(dispel='魔法'))['debuff'])
        self.assertIn('治疗吸收', classify(aura(aura_id=301))['tags'])
        self.assertIn('持续伤害', classify(aura(aura_id=3))['tags'])

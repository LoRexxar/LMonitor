"""赛季与职业来源独立验证，禁止外部请求。"""
from unittest.mock import Mock, patch

from django.test import TestCase

from botend.services.ptr_mplus_atlas.player_sources import derive_catalog, signatures_for
from botend.services.ptr_mplus_atlas.rotation import discover_rotation, match_season


class AtlasSourceTests(TestCase):
    def test_rotation_outside_zone_list_with_extra_encounters(self):
        encounters = [dict(id=9, name='A'), dict(id=7, name='extra')]
        zone = dict(id=64, name='Mythic+ Season 3 (PTR)', encounters=encounters)
        tables = dict(
            DisplaySeason=[dict(ID=40, ExpansionID=11, Field_9_2_0_41827_001=3),
                           dict(ID=90, ExpansionID=11, Field_9_2_0_41827_001=4)],
            MythicPlusSeasonTrackedMap=[dict(DisplaySeasonID=40, MapChallengeModeID=12),
                                        dict(DisplaySeasonID=90, MapChallengeModeID=13)],
            MapChallengeMode=[dict(ID=12, Name_lang='A', MapID=1, CriteriaCount_0=1800),
                              dict(ID=13, Name_lang='B', MapID=2, CriteriaCount_0=1900)])
        client = Mock()
        api = client._wcl_graphql
        retail = dict(id=91, name='Mythic+ Season 4', encounters=[dict(id=19, name='B')])
        nxt = dict(retail, id=79, name='Mythic+ Season 4 (PTR)')
        api.side_effect = [dict(worldData=dict(zone=zone, zones=[retail])),
                           dict(worldData=dict(zone=zone, zones=[retail, nxt])),
                           dict(worldData=dict(zone=nxt))]
        with patch('botend.services.ptr_mplus_atlas.player_sources.read_table',
                   side_effect=lambda v, name, *a, **kw: tables[name]):
            first = discover_rotation(client, '13.0.0.1', None)
            self.assertEqual(first['display'], 40)
            self.assertEqual(discover_rotation(client, '13.0.0.1', None)['maps'][0]['encounter'], 19)
        self.assertEqual([c.args[1]['id'] for c in api.call_args_list], [64, 64, 79])
        current = Mock(pk='13.0.0.1', sources={'rotation': first})
        changed = dict(zone, encounters=[dict(id=100, name='A')])
        api.side_effect = [dict(worldData=dict(zone=zone)), dict(worldData=dict(zone=changed))]
        with patch('botend.services.ptr_mplus_atlas.player_sources.read_table',
                   side_effect=lambda v, name, *a, **kw: tables[name]):
            self.assertEqual(discover_rotation(client, '13.0.0.2', current), first)
            with self.assertRaisesRegex(ValueError, '同区'):
                discover_rotation(client, current.pk, current)
        for bad in [retail, dict(zone, encounters=[]), dict(zone, encounters=encounters + [dict(id=20, name='A')])]:
            self.assertIsNone(match_season(bad, tables['MythicPlusSeasonTrackedMap'],
                                           tables['MapChallengeMode'], tables['DisplaySeason']))

    def test_talent_visibility_effects_and_nonmechanical_changes(self):
        sid = 370
        effect = dict(SpellID=sid, ID=5, EffectIndex=0, Effect=38, EffectMiscValue_0=1, EffectBasePointsF=1,
                      ImplicitTarget_0=6, DifficultyID=0, EffectAura=0, EffectMechanic=0,
                      EffectMiscValue_1=0, ImplicitTarget_1=0, EffectTriggerSpell=0, EffectAttributes=0,
                      **{f'EffectSpellClassMask_{i}': 0 for i in range(4)})
        spell = dict(ID=sid, Description_lang='移除1个魔法效果。')
        tables = dict(Spell=[spell], SpellName=[dict(ID=sid, Name_lang='净化术')], SpellEffect=[effect],
                      SpellMisc=[dict(SpellID=sid, DifficultyID=0, SpellIconFileDataID=1)],
                      TraitDefinition=[dict(ID=8, SpellID=sid)], TraitNodeEntry=[dict(ID=19, TraitDefinitionID=8)],
                      TraitNodeXTraitNodeEntry=[dict(TraitNodeID=13, TraitNodeEntryID=19)],
                      SkillLine=[], SkillLineAbility=[], SpecializationSpells=[], ChrSpecialization=[])
        nodes = [dict(class_name='Shaman', spec_name='Enhancement', node_id=19, talent_id=13)]
        grants = dict(hidden_spec_nodes={'263': []})

        def actions():
            return derive_catalog('13.0.0.1', tables, nodes, grants)['actions']

        reference = signatures_for({sid: '净化术'}, {sid: spell}, {sid: [effect]}, {sid: {}})
        with patch('botend.services.ptr_mplus_atlas.player_sources.REVIEWED', reference):
            initial = actions()
            self.assertEqual(initial[0]['specs'], ['增强'])
            spell.update(Description_lang='移除2个魔法效果！')
            effect.update(ID=82, EffectBasePointsF=2)
            self.assertEqual(actions(), initial)
            effect.update(EffectMiscValue_0=2)
            self.assertEqual(actions(), [])
            effect.update(EffectMiscValue_0=1)
            grants['hidden_spec_nodes']['263'] = [13]
            self.assertEqual(actions(), [])
            grants['hidden_spec_nodes']['263'] = []
            tables['TraitNodeXTraitNodeEntry'] = []
            self.assertEqual(actions(), [])

"""Exact-build icon identity for talent entries, not physical slots."""
import csv
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from botend.models import WowSpellSnapshot, WowTalentNodeMetadata, WowTalentVersion
from botend.portal.talent_simulator import _decorate_render_model
from botend.services.site_image_assets import source_url
from botend.wow.talents.icon_source import ptr_talent_entry_icon, resolve_talent_entry_icon
from botend.wow.talents.metadata import TalentMetadataProvider
from botend.wow.talents.view_model import build_talent_view_model


class TalentEntryIconSourceTests(SimpleTestCase):
    def test_standard_spell_icon_wins_over_active_state_icon(self):
        entries = {112112: 117117}
        definitions = {117117: {'OverrideIcon': '0', 'VisibleSpellID': '386164', 'SpellID': '386164'}}
        spells = {386164: {'SpellIconFileDataID': '132349', 'ActiveIconFileDataID': '136116'}}
        icons = {132349: 'ability_warrior_offensivestance', 136116: 'spell_nature_wispsplode'}
        self.assertEqual(resolve_talent_entry_icon(112112, entries, definitions, spells, icons),
                         (132349, 'ability_warrior_offensivestance'))

    def test_choice_entries_use_their_own_definition_override(self):
        entries = {117528: 1, 123405: 2}
        definitions = {
            1: {'OverrideIcon': '0', 'VisibleSpellID': '111', 'SpellID': '111'},
            2: {'OverrideIcon': '1526594', 'VisibleSpellID': '222', 'SpellID': '222'},
        }
        spells = {111: {'SpellIconFileDataID': '132349', 'ActiveIconFileDataID': '0'}}
        icons = {132349: 'ability_warrior_offensivestance', 1526594: 'inv_misc_scales_basilliskorange'}
        self.assertEqual(resolve_talent_entry_icon(117528, entries, definitions, spells, icons),
                         (132349, 'ability_warrior_offensivestance'))
        self.assertEqual(resolve_talent_entry_icon(123405, entries, definitions, spells, icons),
                         (1526594, 'inv_misc_scales_basilliskorange'))

    def test_unresolved_standard_file_id_never_substitutes_active_icon(self):
        entries = {112112: 117117}
        definitions = {117117: {'OverrideIcon': '0', 'SpellID': '386164'}}
        spells = {386164: {'SpellIconFileDataID': '132349', 'ActiveIconFileDataID': '136116'}}
        self.assertEqual(resolve_talent_entry_icon(112112, entries, definitions, spells,
                                                    {136116: 'spell_nature_wispsplode'}),
                         (132349, ''))


class TalentIconReconciliationTests(TestCase):
    def test_ptr_exact_entry_icons_and_zero_definition_use_published_identity(self):
        version, _ = WowTalentVersion.objects.update_or_create(key='ptr', defaults={
            'branch': 'ptr', 'current_build': '12.2.0.71269', 'status': 'active', 'is_active': True,
        })
        for entry, spell, real_spell, name, icon in (
            (124871, 197900, 197900, '缭绕之雾', 'ability_monk_pathofmists'),
            (124870, 124870, None, '放置一桶烟花', 'unrelated_firework'),
        ):
            WowTalentNodeMetadata.objects.create(talent_version=version, class_name='Monk', spec_name='Mistweaver',
                node_id=entry, talent_id=101093, spell_id=spell, display_spell_id=real_spell, name=name, icon=icon,
                tree_type='spec', source='db2_backfill', row=1800, column=8000)
            WowSpellSnapshot.objects.create(branch='wowxptr', locale='zhCN', spell_id=spell,
                                             name_zh=name, icon='unrelated_spell_icon')
        WowTalentNodeMetadata.objects.create(talent_version=version, class_name='Druid', spec_name='Feral',
            node_id=103299, talent_id=82221, spell_id=22570, display_spell_id=22570, name='割碎',
            icon='ability_druid_mangle.tga', tree_type='class', source='db2_backfill', row=2100, column=3000)
        WowTalentNodeMetadata.objects.create(talent_version=version, class_name='Druid', spec_name='Balance',
            node_id=117194, talent_id=94597, spell_id=1321775, display_spell_id=1321775, name='荒野不容侵犯',
            icon='inv_ability_keeperofthegrovedruid_dreamsurge_hostile', tree_type='hero', source='db2_backfill',
            db2_subtree_id=23, row=2100, column=3000)
        WowTalentNodeMetadata.objects.create(talent_version=version, class_name='Warlock', spec_name='Affliction',
            node_id=141733, talent_id=113988, spell_id=1329239, display_spell_id=1329239, name='暗影掌握',
            icon='spell_shadow_shadetruesight', tree_type='spec', source='db2_backfill', row=2100, column=9000)

        prefix = 'https://oss.wowdaily.cn/site-images/v1/'
        tga = 'https://render.worldofwarcraft.com/us/icons/56/ability_druid_mangle.tga.jpg'
        normal = 'https://wow.zamimg.com/images/wow/icons/small/ability_monk_pathofmists.jpg'
        large = 'https://wow.zamimg.com/images/wow/icons/large/inv_ability_keeperofthegrovedruid_dreamsurge_hostile.jpg'
        blizzard = 'https://render.worldofwarcraft.com/us/icons/56/spell_shadow_shadetruesight.jpg'
        number = 'https://assets-ng.maxroll.gg/wow/icons/8026695.webp'
        self.assertEqual(source_url(tga), tga)
        self.assertIsNone(source_url(tga + '?build=12.2'))
        with patch('botend.services.site_image_assets._published', return_value={}):
            self.assertEqual(ptr_talent_entry_icon(8026695, 'inv121_ability_monk_strikeofthewindlord'),
                             'inv121_ability_monk_strikeofthewindlord')
        api = '/portal/api/talents/simulator/'
        with patch('botend.services.site_image_assets._published', return_value={
            tga: prefix + 'druid.jpg', normal: prefix + 'monk.jpg', number: prefix + 'monk-number.webp',
            large: prefix + 'druid-large.jpg', blizzard: prefix + 'warlock.jpg',
            'https://assets-ng.maxroll.gg/wow/icons/136195.webp': prefix + 'warlock-alternative.webp',
        }):
            self.assertEqual(ptr_talent_entry_icon(8026695, 'inv121_ability_monk_strikeofthewindlord'), number)
            self.assertEqual(ptr_talent_entry_icon(136195, 'spell_shadow_shadetruesight'), 'spell_shadow_shadetruesight')
            for cls, spec, entry, hero, expected in (('Druid', 'Feral', 103299, 0, prefix + 'druid.jpg'),
                    ('Monk', 'Mistweaver', 124871, 0, prefix + 'monk.jpg'),
                    ('Druid', 'Balance', 117194, 23, prefix + 'druid-large.jpg'),
                    ('Warlock', 'Affliction', 141733, 0, prefix + 'warlock.jpg')):
                response = self.client.get(api, {'class': cls, 'spec': spec, 'version': version.key, 'hero': hero})
                self.assertEqual(response.status_code, 200)
                nodes = [n for t in response.json()['render_model']['trees'] for n in t['nodes']]
                candidates = {o['node_id']: o for n in nodes for o in (n['choice_options'] or [n])}
                self.assertEqual(candidates[entry]['icon_url'], expected)
                if cls == 'Monk':
                    unresolved = candidates[124870]
                    self.assertTrue(unresolved['is_unresolved'])
                    self.assertEqual((unresolved['icon_url'], unresolved['display_name']), ('', '来源缺失（不可选）'))
        decoder = TalentMetadataProvider(talent_version=version).get_decoder_node_list('Monk')
        self.assertEqual({o['node_id'] for o in decoder[0]['choice_options']}, {124870, 124871})

    def test_unsourced_choice_entry_keeps_code_slot_without_fake_questionmark_icon(self):
        version = WowTalentVersion.objects.create(
            key='icon-choice-test', current_build='12.1.0.test', branch='retail',
        )
        for entry, spell, name, icon in (
            (124883, 124883, '', ''),
            (124884, 1271431, 'Amplified Rush', 'ability_monk_rushingjadewind'),
        ):
            WowTalentNodeMetadata.objects.create(
                talent_version=version, class_name='Monk', spec_name='Mistweaver',
                tree_type='spec', source='db2_backfill', node_id=entry,
                talent_id=101103, spell_id=spell, name=name, icon=icon,
                row=1200, column=3600,
            )
        nodes = TalentMetadataProvider(talent_version=version).get_full_tree_nodes('Monk', 'Mistweaver')
        model = _decorate_render_model(build_talent_view_model(
            nodes, class_name='Monk', spec_name='Mistweaver')['render_model'])
        option_map = {o['node_id']: o for t in model['trees'] for n in t['nodes']
                      for o in n.get('choice_options') or []}
        self.assertEqual(set(option_map), {124883, 124884})
        self.assertTrue(option_map[124883]['is_unresolved'])
        self.assertEqual(option_map[124883]['icon_url'], '')
        self.assertFalse(option_map[124884]['is_unresolved'])
        self.assertEqual(option_map[124884]['icon'], 'ability_monk_rushingjadewind')

    def test_dry_run_then_apply_corrects_each_choice_entry_only_at_matching_build(self):
        version = WowTalentVersion.objects.create(
            key='icon-test', current_build='12.1.0.test', branch='retail',
        )
        for entry, spell in ((117528, 111), (123405, 222)):
            WowTalentNodeMetadata.objects.create(
                talent_version=version, class_name='Warrior', spec_name='Protection',
                tree_type='class', source='db2_backfill', node_id=entry,
                talent_id=94931, spell_id=spell, icon='spell_nature_wispsplode',
            )
        tables = {
            'TraitNodeEntry': [
                {'ID': '117528', 'TraitDefinitionID': '1'},
                {'ID': '123405', 'TraitDefinitionID': '2'},
            ],
            'TraitNodeXTraitNodeEntry': [
                {'TraitNodeEntryID': '117528', 'TraitNodeID': '94931'},
                {'TraitNodeEntryID': '123405', 'TraitNodeID': '94931'},
            ],
            'TraitDefinition_enUS': [
                {'ID': '1', 'OverrideIcon': '0', 'VisibleSpellID': '111', 'SpellID': '111'},
                {'ID': '2', 'OverrideIcon': '1526594', 'VisibleSpellID': '222', 'SpellID': '222'},
            ],
            'SpellMisc': [
                {'SpellID': '111', 'SpellIconFileDataID': '132349',
                 'ActiveIconFileDataID': '136116'},
            ],
            'file_data_icon_cache': [
                {'FileDataID': '132349', 'IconName': 'ability_warrior_offensivestance'},
                {'FileDataID': '1526594', 'IconName': 'inv_misc_scales_basilliskorange'},
            ],
        }
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / version.current_build
            root.mkdir()
            for name, rows in tables.items():
                with (root / f'{name}.csv').open('w', newline='') as stream:
                    writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
                    writer.writeheader()
                    writer.writerows(rows)
            args = dict(version_key=version.key, build=version.current_build, dump_dir=str(root))
            call_command('reconcile_talent_icons', **args)
            self.assertEqual(set(WowTalentNodeMetadata.objects.filter(
                talent_version=version).values_list('icon', flat=True)), {'spell_nature_wispsplode'})
            with self.assertRaises(CommandError):
                call_command('reconcile_talent_icons', **{**args, 'build': 'wrong'}, apply=True)
            call_command('reconcile_talent_icons', **args, apply=True)
            self.assertEqual(dict(WowTalentNodeMetadata.objects.filter(
                talent_version=version).values_list('node_id', 'icon')),
                {117528: 'ability_warrior_offensivestance',
                 123405: 'inv_misc_scales_basilliskorange'})

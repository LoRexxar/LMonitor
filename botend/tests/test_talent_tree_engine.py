# -*- coding: utf-8 -*-

from types import SimpleNamespace
from unittest.mock import patch, MagicMock
import hashlib
import json
import tarfile
import tempfile
from pathlib import Path

from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TestCase

from botend.services.spec_stats_service import (
    SpecStatsService,
    _compute_enchant_popularity,
    _compute_equipment_statistics,
    _compute_talent_build_popularity,
    _compute_talent_popularity,
    _compute_talent_popularity_tree,
)
from botend.management.commands.backfill_talent_spell_names import Command as BackfillTalentSpellNamesCommand
from botend.management.commands.init_talent_metadata import Command as InitTalentMetadataCommand
from botend.management.commands.normalize_talent_metadata import Command as NormalizeTalentMetadataCommand
from botend.management.commands.fetch_talent_icons import (
    Command as FetchTalentIconsCommand,
    build_node_definition_map,
)
from botend.management.commands.repair_ptr_talent_metadata import (
    Command as RepairPtrTalentMetadataCommand,
    _validate_dump_contract,
)
from botend.wow.spell_text import SpellTextResolver
from botend.wow.talents.adapters import build_tree_set_from_talents
from botend.wow.talents.layout import build_talent_tree_layout
from botend.wow.talents.metadata import TalentMetadataProvider, order_talent_choice_nodes
from botend.wow.talents.versioning import TalentVersionResolver
from botend.wow.talents.models import (
    TalentBuildStateModel,
    TalentNodeModel,
    TalentTreeModel,
    TalentTreeSetModel,
)
from botend.wow.talents.render import build_talent_render_model
from botend.wow.talents.service import TalentBuildCodeService
from botend.wow.talents.build_code import (
    TalentBuildCodeDecoder,
    TalentBuildCodeEncoder,
    _ImportBitStream,
    _ImportBitWriter,
    _resolve_choice_selection,
)
from botend.portal.talent_simulator import (
    PortalTalentSimulatorAPIView,
    PortalTalentSimulatorView,
    _map_decoded_states_to_full_nodes,
    _merge_nodes_for_simulator,
    _resolve_simulator_spec,
)
from botend.wow.talents.view_model import build_talent_view_model
from botend.controller.plugins.portal.SpecDetailPlayerMonitor import SpecDetailPlayerMonitor


class TalentIconMappingTests(SimpleTestCase):
    def test_db2_icon_mapping_requires_node_entry_relation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'TraitNodeEntry.csv').write_text(
                'ID,TraitDefinitionID\n10,100\n20,200\n', encoding='utf-8'
            )
            (root / 'TraitNodeXTraitNodeEntry.csv').write_text(
                'TraitNodeID,TraitNodeEntryID\n1,20\n', encoding='utf-8'
            )
            self.assertEqual(build_node_definition_map(str(root)), {1: [200]})


class PtrTalentDescriptionRepairTests(SimpleTestCase):
    def test_skip_wowhead_does_not_consume_existing_description_cache(self):
        command = RepairPtrTalentMetadataCommand()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'wowhead_spell_icon_cache_ptr-12.1.0.json').write_text(
                '{"1": {"icon": "cached_icon"}}', encoding='utf-8'
            )
            (root / 'wowhead_spell_desc_cache_ptr-12.1.0.json').write_text(
                '{"1": {"description_zh": "cached pollution"}}', encoding='utf-8'
            )

            icon_cache, desc_cache = command._load_wowhead_caches(
                root, 'ptr-12.1.0', skip_wowhead=True
            )

        self.assertEqual(icon_cache, {})
        self.assertEqual(desc_cache, {})

    @patch('botend.management.commands.repair_ptr_talent_metadata.WowSpellSnapshot')
    def test_ptr_spell_snapshot_write_uses_ptr_branch_and_rejects_pollution(self, snapshot_model):
        command = RepairPtrTalentMetadataCommand()
        command._write_spell_snapshots(
            {
                '102401': {'name_zh': '野性冲锋', 'description_zh': '[一 法术 from World of Warcraft.]'},
                '444773': {'name_zh': '凶悍追击', 'description_zh': '使下一次攻击的伤害提高20%。'},
            },
            '12.1.0.68914',
            None,
            branch='ptr',
        )

        snapshot_model.objects.update_or_create.assert_called_once()
        self.assertEqual(
            snapshot_model.objects.update_or_create.call_args.kwargs['branch'],
            'ptr',
        )

    def test_linked_spell_text_uses_exact_dump_instead_of_latest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'SpellName_zhCN.csv').write_text(
                'ID,Name_lang\n123,精确版本名称\n', encoding='utf-8'
            )
            (root / 'Spell_zhCN.csv').write_text(
                'ID,Description_lang,AuraDescription_lang\n123,精确版本描述,\n', encoding='utf-8'
            )
            resolver = SpellTextResolver(locale='zhCN', branch='ptr', dump_dir=root)

            self.assertEqual(resolver.resolve('$@spellname123：$@spelldesc123', 1), '精确版本名称：精确版本描述')

    def test_enus_linked_spell_name_does_not_prefer_chinese_snapshot_name(self):
        resolver = SpellTextResolver(locale='enUS')
        with patch.object(
            resolver,
            '_spell_snapshot',
            return_value={'name': 'Mortal Strike', 'name_zh': '致死打击'},
        ):
            self.assertEqual(resolver.resolve('$@spellname123', 1), 'Mortal Strike')

    def test_enus_unresolved_fallbacks_do_not_emit_chinese(self):
        resolver = SpellTextResolver(locale='enUS')

        result = resolver.resolve(
            'Call down energy within $A1 yards for $d and gain $i stacks.',
            999999,
        )

        self.assertNotRegex(result, r'[\u4e00-\u9fff]')

    def test_exact_dump_indexes_are_shared_by_path_and_isolated_by_locale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'SpellMisc.csv').write_text(
                'SpellID,DurationIndex,RangeIndex\n1,2,3\n', encoding='utf-8'
            )
            (root / 'Spell_enUS.csv').write_text(
                'ID,Description_lang,AuraDescription_lang\n1,English,\n', encoding='utf-8'
            )
            (root / 'Spell_zhCN.csv').write_text(
                'ID,Description_lang,AuraDescription_lang\n1,中文,\n', encoding='utf-8'
            )
            (root / 'spell_effect_index.csv').write_text(
                'SpellID,EffectIndex,EffectBasePointsF\n1,0,5\n', encoding='utf-8'
            )
            en_first = SpellTextResolver(locale='enUS', dump_dir=root)
            en_second = SpellTextResolver(locale='enUS', dump_dir=root)
            zh = SpellTextResolver(locale='zhCN', dump_dir=root)

            self.assertIs(en_first._load_misc_index(), en_second._load_misc_index())
            self.assertIs(en_first._load_misc_index(), zh._load_misc_index())
            self.assertIs(en_first._load_dump_effect_index(), en_second._load_dump_effect_index())
            self.assertIs(en_first._load_dump_effect_index(), zh._load_dump_effect_index())
            self.assertIs(en_first._load_dump_spell_text('description'), en_second._load_dump_spell_text('description'))
            self.assertIsNot(en_first._load_dump_spell_text('description'), zh._load_dump_spell_text('description'))
            self.assertEqual(en_first._load_dump_spell_text('description')[1], 'English')
            self.assertEqual(zh._load_dump_spell_text('description')[1], '中文')

    def test_plain_text_cleanup_removes_controls_and_repairs_empty_percent(self):
        resolver = SpellTextResolver(locale='zhCN')

        self.assertEqual(
            resolver.resolve('|CFFffffff伤害提高%，并有%的几率触发。|R', 1),
            '伤害会有所提高，并有一定几率触发。',
        )

    def test_accepts_db2_placeholder_descriptions_for_render_time_resolution(self):
        command = RepairPtrTalentMetadataCommand()

        self.assertTrue(command._is_usable_db2_description(
            '自动攻击有一定几率产生${$221322s1/10}点符文能量。'
        ))
        self.assertFalse(command._is_usable_db2_description(''))
        self.assertFalse(command._is_usable_db2_description('<script>bad</script>'))

    def test_db2_cleanup_gate_preserves_templates_but_rejects_html(self):
        command = RepairPtrTalentMetadataCommand()
        # Exact-build source examples: Entries 96302 and 96303.
        templates = (
            '每一层白骨之盾都会使你的最大生命值提高$<increase>%。',
            'Each charge of Bone Shield increases your maximum health by $<increase>%.',
            '猛击目标，造成$s2点物理伤害，并获得$s3层白骨之盾。 '
            '$@spellicon195181 $@spellname195181 $@spelldesc195181',
            '$?c1[$<increase>][$s1] ${$221322s1/10} $<_bonus2>',
            '$<increase>',
            '有$@switch<$s1>[几率][更高几率]召唤砮皂。',
            'Your next $@switch<$s1>[attack][$s1 attacks] deals increased damage.',
        )
        for template in templates:
            for color, reset in (('', ''), ('|cFFFFFFFF', '|r'), ('|Cffffffff', '|R'), ('|cFf00aAbB', '|R')):
                with self.subTest(template=template, color=color):
                    cleaned = command._clean_db2_description(f'{color}{template}{reset}')
                    self.assertEqual(cleaned, template)
                    self.assertTrue(command._is_usable_db2_description(cleaned))

        for raw in (
            '',
            '<script>alert(1)</script>',
            '<b>damage</b>',
            '$<increase><script>alert(1)</script>',
            '$<script>alert(1)</script>',
            '$<img src=x onerror=alert(1)>',
            '$@switch<img src=x>[yes][no]',
            '$@switch<$s1>[<script>bad</script>][no]',
            '&lt;script&gt;alert(1)&lt;/script&gt;',
            '$<increase',
            '$<>',
            '|cFFFFFF damage',
            '|CZZZZZZZZ damage',
        ):
            with self.subTest(rejected=raw):
                cleaned = command._clean_db2_description(raw)
                self.assertFalse(command._is_usable_db2_description(cleaned))

    def test_preserves_contextual_db2_condition_structure_before_resolution(self):
        command = RepairPtrTalentMetadataCommand()
        raw = '$?c1[致死打击][嗜血]的爆击使你的下一个$?c1[致死打击][嗜血]的伤害提高。'

        self.assertEqual(command._clean_db2_description(raw), raw)

    def test_marks_existing_english_cjk_pollution_for_exact_dump_refresh(self):
        command = RepairPtrTalentMetadataCommand()
        row = SimpleNamespace(
            node_id=100,
            talent_id=200,
            display_spell_id=300,
            spell_id=300,
            name='Talent',
            name_zh='天赋',
            icon='icon',
            row=1,
            column=1,
            max_points=1,
            description='Deals damage and grants 一段时间.',
            description_zh='造成伤害。',
            db2_tree_id=1,
        )
        db2 = {
            'entry_to_node': {100: 200},
            'trait_nodes': {200: {}},
            'entries': {100: {'TraitDefinitionID': '400'}},
            'defs_zh': {400: {'OverrideDescription_lang': '造成伤害。'}},
            'defs_en': {400: {'OverrideDescription_lang': 'Deals damage.'}},
            'spell_names_zh': {},
            'spell_names_en': {},
            'spells_zh': {},
            'spells_en': {},
            'fdid_to_icon': {},
            'spell_to_icon': {},
            'edges': {},
            'node_entries': {},
        }

        result = command._expected_for_row(row, db2)

        self.assertTrue(result['_force_description'])
        self.assertEqual(result['description'], 'Deals damage.')

    def test_replaces_stale_rendered_description_with_authoritative_runtime_source(self):
        command = RepairPtrTalentMetadataCommand()
        row = SimpleNamespace(
            node_id=100, talent_id=200, display_spell_id=300, spell_id=300,
            name='Talent', name_zh='天赋', icon='icon', row=1, column=1,
            max_points=1, description='Leap forward.', description_zh='向前跳跃。',
            db2_tree_id=1,
        )
        db2 = {
            'entry_to_node': {100: 200}, 'trait_nodes': {200: {}},
            'entries': {100: {'TraitDefinitionID': '400'}},
            'defs_zh': {400: {'OverrideDescription_lang': '向前跳跃$102417s2码。'}},
            'defs_en': {400: {'OverrideDescription_lang': 'Leap forward $102417s2 yds.'}},
            'spell_names_zh': {}, 'spell_names_en': {}, 'spells_zh': {},
            'spells_en': {}, 'fdid_to_icon': {}, 'spell_to_icon': {},
            'edges': {}, 'node_entries': {},
        }

        result = command._expected_for_row(row, db2)

        self.assertTrue(result['_force_description'])
        self.assertTrue(result['_force_description_zh'])
        self.assertEqual(result['description'], 'Leap forward $102417s2 yds.')
        self.assertEqual(result['description_zh'], '向前跳跃$102417s2码。')

    def test_clears_existing_english_cjk_pollution_when_exact_dump_has_no_description(self):
        command = RepairPtrTalentMetadataCommand()
        row = SimpleNamespace(
            node_id=100,
            talent_id=200,
            display_spell_id=300,
            spell_id=300,
            name='Talent',
            name_zh='天赋',
            icon='icon',
            row=1,
            column=1,
            max_points=1,
            description='[A list of all 技能 in World of Warcraft.]',
            description_zh='',
            db2_tree_id=1,
        )
        db2 = {
            'entry_to_node': {100: 200},
            'trait_nodes': {200: {}},
            'entries': {100: {'TraitDefinitionID': '400'}},
            'defs_zh': {400: {}},
            'defs_en': {400: {}},
            'spell_names_zh': {},
            'spell_names_en': {},
            'spells_zh': {},
            'spells_en': {},
            'fdid_to_icon': {},
            'spell_to_icon': {},
            'edges': {},
            'node_entries': {},
        }

        result = command._expected_for_row(row, db2)

        self.assertTrue(result['_force_description'])
        self.assertEqual(result['description'], '')

    def test_bundled_retail_db2_asset_manifest_is_valid(self):
        asset = Path('botend/data/retail_talent_db2_12.1.0.69283.tar.gz')
        self.assertTrue(asset.is_file())
        self.assertFalse(Path('botend/data/ptr_talent_db2_12.1.0.69283.tar.gz').exists())
        with tarfile.open(asset, 'r:gz') as archive:
            manifest_member = archive.extractfile('manifest.json')
            self.assertIsNotNone(manifest_member)
            assert manifest_member is not None
            manifest = json.loads(manifest_member.read().decode('utf-8'))
            self.assertEqual(manifest['build'], '12.1.0.69283')
            self.assertEqual(manifest['version_key'], 'retail')
            self.assertIn('spell_effect_index.csv', manifest['files'])
            for relative_path, expected in manifest['files'].items():
                member = archive.extractfile(relative_path)
                self.assertIsNotNone(member)
                assert member is not None
                payload = member.read()
                self.assertEqual(len(payload), expected['bytes'], relative_path)
                self.assertEqual(
                    hashlib.sha256(payload).hexdigest(),
                    expected['sha256'],
                    relative_path,
                )
            with tempfile.TemporaryDirectory() as tmp_dir:
                archive.extractall(tmp_dir)
                self.assertEqual(
                    _validate_dump_contract(Path(tmp_dir), 'retail'),
                    manifest,
                )

    def test_normalizes_listfile_whitespace_in_icon_keys(self):
        command = RepairPtrTalentMetadataCommand()
        with tempfile.TemporaryDirectory() as tmp_dir:
            Path(tmp_dir, 'file_data_icon_cache.csv').write_text(
                'FileDataID,IconName\n'
                '413583,achievement_guildperk_havegroup willtravel\n'
                '7636527,inv12_apextalent_demonhunter _untetheredrage\n',
                encoding='utf-8',
            )
            icons = command._load_icon_cache(Path(tmp_dir))
        self.assertEqual(
            icons,
            {
                413583: 'achievement_guildperk_havegroupwilltravel',
                7636527: 'inv12_apextalent_demonhunter_untetheredrage',
            },
        )

    def test_normalizes_existing_and_remotely_resolved_icon_keys(self):
        repair_command = RepairPtrTalentMetadataCommand()
        fetch_command = FetchTalentIconsCommand()

        self.assertEqual(
            repair_command._normalize_icon_name(' Spell_Frost_Ring Of Frost '),
            'spell_frost_ringoffrost',
        )
        self.assertEqual(
            fetch_command._icon_name_from_path(
                'Interface/Icons/Spell_Frost_Ring Of Frost.blp'
            ),
            'spell_frost_ringoffrost',
        )

    def test_builds_spell_icon_map_from_exact_spell_misc_rows(self):
        command = RepairPtrTalentMetadataCommand()
        rows = [
            {
                'SpellID': '1267028',
                'SpellIconFileDataID': '538561',
                'ActiveIconFileDataID': '7514181',
            },
            {
                'SpellID': '1271925',
                'SpellIconFileDataID': '132344',
                'ActiveIconFileDataID': '0',
            },
        ]

        result = command._build_spell_icon_map(
            rows,
            {538561: 'passive_icon', 7514181: 'active_icon', 132344: 'new_ptr_icon'},
        )

        self.assertEqual(result[1267028], 'passive_icon')
        self.assertEqual(result[1271925], 'new_ptr_icon')
        self.assertNotIn(
            1267028,
            command._build_spell_icon_map(rows, {7514181: 'active_icon', 132344: 'new_ptr_icon'}),
        )

    def test_resolves_duration_from_exact_spell_misc_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'SpellMisc.csv').write_text(
                'SpellID,DurationIndex,RangeIndex\n441172,29,6\n',
                encoding='utf-8',
            )
            (root / 'SpellDuration.csv').write_text(
                'ID,Duration,MaxDuration,DurationPerResource\n29,12000,12000,0\n',
                encoding='utf-8',
            )
            resolver = SpellTextResolver(dump_dir=root)

            self.assertEqual(resolver.resolve('持续$441172d。', 433871), '持续12秒。')

    def test_resolves_max_stacks_from_exact_spell_aura_options_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'SpellAuraOptions.csv').write_text(
                'SpellID,CumulativeAura\n456120,2\n',
                encoding='utf-8',
            )
            resolver = SpellTextResolver(dump_dir=root)

            self.assertEqual(resolver.resolve('最多叠加$456120u层。', 444774), '最多叠加2层。')

    def test_keeps_unresolved_periodic_damage_grammar_readable(self):
        with tempfile.TemporaryDirectory() as tmp:
            resolver = SpellTextResolver(locale='zhCN', dump_dir=tmp)
            self.assertEqual(
                resolver.resolve('在$441172d内造成$441172o1点熔火伤害。', 433871),
                '在一段时间内造成熔火伤害。',
            )
        self.assertEqual(resolver._cleanup_unresolved('在12内造成点熔火伤害。'), '在12秒内造成熔火伤害。')

    def test_resolves_spec_condition_for_shared_slayer_spells(self):
        resolver = SpellTextResolver(locale='zhCN')
        raw = '$?c1[致死打击][嗜血]的爆击使你的下一个$?c1[致死打击][嗜血]的伤害提高。'

        self.assertEqual(
            resolver.resolve(raw, 444773, spec_index=1),
            '致死打击的爆击使你的下一个致死打击的伤害提高。',
        )
        self.assertEqual(
            resolver.resolve(raw, 444773, spec_index=2),
            '嗜血的爆击使你的下一个嗜血的伤害提高。',
        )

    def test_resolves_known_spell_condition_for_scalecommander(self):
        resolver = SpellTextResolver(locale='zhCN')
        raw = '$?s403631[亘古吐息][深呼吸]现在可以控制方向。'

        self.assertEqual(
            resolver.resolve(raw, 433871, known_spell_ids={403631}),
            '亘古吐息现在可以控制方向。',
        )
        self.assertEqual(
            resolver.resolve(raw, 433871, known_spell_ids=set()),
            '深呼吸现在可以控制方向。',
        )

    def test_resolves_parenthesized_aura_condition_without_leaking_tokens(self):
        resolver = SpellTextResolver(locale='zhCN')
        raw = (
            '第二把镰刀造成$441426s1点暗影冰霜伤害'
            '$?(a441894&a137008)[并施加血之疫病]'
            '?(a441894&$a137006)[并施加冰霜疫病][]。'
        )

        blood = resolver.resolve(
            raw,
            441378,
            known_spell_ids={441894},
            active_aura_ids={441894, 137008},
        )
        frost = resolver.resolve(
            raw,
            441378,
            known_spell_ids={441894},
            active_aura_ids={441894, 137006},
        )

        self.assertEqual(blood, '第二把镰刀造成暗影冰霜伤害并施加血之疫病。')
        self.assertEqual(frost, '第二把镰刀造成暗影冰霜伤害并施加冰霜疫病。')
        for rendered in (blood, frost):
            self.assertNotIn('?(', rendered)
            self.assertNotIn('一定)', rendered)
            self.assertNotIn('0点', rendered)

    def test_aura_condition_does_not_use_known_spell_universe(self):
        resolver = SpellTextResolver(locale='zhCN')

        self.assertEqual(
            resolver.resolve(
                '$?a123[光环激活][光环未激活]',
                known_spell_ids={123},
                active_aura_ids=set(),
            ),
            '光环未激活',
        )
        # $?sSpellID deliberately retains the specialization's known-spell
        # universe for shared-ID descriptions.
        self.assertEqual(
            resolver.resolve(
                '$?s123[法术已知][法术未知]',
                known_spell_ids={123},
                active_aura_ids=set(),
            ),
            '法术已知',
        )

    def test_unresolved_expression_is_omitted_instead_of_fabricating_zero_or_x(self):
        resolver = SpellTextResolver()

        rendered = resolver.resolve('造成${$999999s1/10}点伤害。', spell_id=1)

        self.assertEqual(rendered, '造成伤害。')
        self.assertNotIn('0点', rendered)
        self.assertNotIn('x', rendered.lower())

    def test_expression_decimal_format_suffix_does_not_leak_into_text(self):
        resolver = SpellTextResolver()
        resolver._effect_cache[123] = {0: {'base_points': '5', 'coefficient': '0', 'pvp_multiplier': '1'}}

        self.assertEqual(resolver.resolve('${$s1/10}.1秒', 123), '0.5秒')
        self.assertEqual(resolver.resolve('${$s1/10}.2秒', 123), '0.5秒')

    def test_expression_uses_signed_db2_value_before_arithmetic(self):
        resolver = SpellTextResolver()
        resolver._effect_cache[1247534] = {
            0: {'base_points': '-15', 'coefficient': '0'},
            1: {'base_points': '-25', 'coefficient': '0'},
        }
        resolver._effect_cache[424742] = {
            1: {'base_points': '-15000', 'coefficient': '0'},
        }

        self.assertEqual(
            resolver.resolve('流失速度加快${-$s2}%。', 1247534),
            '流失速度加快25%。',
        )
        self.assertEqual(
            resolver.resolve('冷却时间减少${$s2/-1000}秒。', 424742),
            '冷却时间减少15秒。',
        )
        # A standalone scalar remains a positive display magnitude.
        self.assertEqual(resolver.resolve('减少$s1个。', 1247534), '减少15个。')

    def test_devourer_active_aura_selects_runtime_void_ray_branch(self):
        from botend.constants.wow import SPEC_ACTIVE_AURA_IDS

        raw = '$?a1217607[][需要$c点恶魔之怒]\n释放虚空射线。$?a1217607[引导时降低消耗。][效果结束。]'
        self.assertIn(1217607, SPEC_ACTIVE_AURA_IDS[('DemonHunter', 'Devourer')])
        self.assertEqual(
            SpellTextResolver().resolve(
                raw,
                473728,
                active_aura_ids=SPEC_ACTIVE_AURA_IDS[('DemonHunter', 'Devourer')],
            ),
            '释放虚空射线。引导时降低消耗。',
        )

    def test_cleanup_naturally_drops_missing_distance_and_percent_units(self):
        en = SpellTextResolver(locale='enUS')
        zh = SpellTextResolver(locale='zhCN')

        self.assertEqual(
            en._cleanup_unresolved('Travel Form Leap forward yds. Another leap travels 20 yds. Aquatic Form Increases swim speed by an additional % for 5.'),
            'Travel Form Leap forward. Another leap travels 20 yds. Aquatic Form Increases swim speed further for 5 sec.',
        )
        self.assertEqual(
            zh._cleanup_unresolved('旅行形态 向前跳跃码。水栖形态 游泳速度提高额外的%，持续5。使目标眩晕3。'),
            '旅行形态 向前跳跃。水栖形态 游泳速度进一步提高，持续5秒。使目标眩晕3秒。',
        )

    def test_nested_spell_heading_and_requirement_keep_readable_boundaries(self):
        resolver = SpellTextResolver(locale='enUS')
        with patch.object(resolver, '_spell_name', return_value='Void Metamorphosis'), patch.object(
            resolver,
            '_spell_desc',
            return_value='|CFFffffffRequires 50 Soul Fragments|R\n\nYou ascend to a higher state.',
        ):
            rendered = resolver.resolve(
                'Collecting fragments grants access.\n\n$@spellname1217605 $@spelldesc1217605',
                471306,
            )

        self.assertEqual(
            rendered,
            'Collecting fragments grants access. Void Metamorphosis: You ascend to a higher state.',
        )

    def test_adjacent_embedded_spell_heading_gets_sentence_boundary(self):
        resolver = SpellTextResolver(locale='enUS')
        with patch.object(resolver, '_spell_name', return_value='Berserker Shout'):
            rendered = resolver.resolve(
                'Piercing Howl: Radius increased by 100% $@spellicon384100 $@spellname384100: Radius increased by 100%.',
                424742,
            )
        self.assertEqual(
            rendered,
            'Piercing Howl: Radius increased by 100%. Berserker Shout: Radius increased by 100%.',
        )

    def test_points_per_resource_placeholder_uses_exact_spell_effect_field(self):
        resolver = SpellTextResolver()
        resolver._effect_cache[14161] = {
            0: {
                'base_points': '0',
                'coefficient': '0',
                'pvp_multiplier': '1',
                'points_per_resource': '20',
            },
        }

        self.assertEqual(
            resolver.resolve('每消耗一个连击点数，便有$b1%几率触发。', 14161),
            '每消耗一个连击点数，便有20%几率触发。',
        )

    def test_localization_plural_switch_is_not_parsed_as_effect_variable(self):
        resolver = SpellTextResolver()
        resolver._effect_cache[470945] = {
            0: {'base_points': '35', 'coefficient': '0', 'pvp_multiplier': '1'},
            1: {'base_points': '1', 'coefficient': '0', 'pvp_multiplier': '1'},
        }

        self.assertEqual(
            resolver.resolve('额外命中$s2个$L目标:目标;，造成$s1%的伤害。', 470945),
            '额外命中1个目标，造成35%的伤害。',
        )
        self.assertEqual(
            resolver.resolve('额外命中2个$ltarget;targets。', 470945),
            '额外命中2个targets。',
        )
        self.assertEqual(
            resolver.resolve('产生1层精华$L迸发。', 470945),
            '产生1层精华迸发。',
        )

    def test_chained_condition_selects_only_the_first_matching_branch(self):
        resolver = SpellTextResolver()
        raw = '$?s204019[祝福之锤]?s53595[正义之锤][十字军打击]造成伤害。'

        self.assertEqual(
            resolver.resolve(raw, known_spell_ids={204019}),
            '祝福之锤造成伤害。',
        )
        self.assertEqual(
            resolver.resolve(raw, known_spell_ids={53595}),
            '正义之锤造成伤害。',
        )
        self.assertEqual(
            resolver.resolve(raw, known_spell_ids=set()),
            '十字军打击造成伤害。',
        )

    def test_unclosed_false_branch_is_not_appended_to_selected_true_branch(self):
        resolver = SpellTextResolver()
        raw = '$?c3[10%。][$999s1%，持续$999d。$?c1[额外文本][]'

        self.assertEqual(
            resolver.resolve(raw, spec_index=3),
            '10%。',
        )

    def test_missing_scalar_uses_readable_mechanic_instead_of_empty_percent(self):
        resolver = SpellTextResolver()

        rendered = resolver.resolve('伤害提高$999999s1%，并有$999999s2%的几率触发。', spell_id=1)

        self.assertEqual(rendered, '伤害会有所提高，并有一定几率触发。')
        self.assertEqual(
            resolver._cleanup_unresolved('每秒恢复个连击点数。1点：0.5秒内点伤害。'),
            '每秒恢复连击点数。1点：0.5秒内造成伤害。',
        )
        self.assertEqual(
            resolver._cleanup_unresolved('打击一定码内的随机敌人。'),
            '打击一定范围内的随机敌人。',
        )
        self.assertEqual(
            resolver._cleanup_unresolved('需要点恶魔之怒，产生点恶魔之怒，在3后结束，恶魔之怒达到点时停止。'),
            '需要恶魔之怒，产生恶魔之怒，在3秒后结束，恶魔之怒达到上限时停止。',
        )

        self.assertEqual(
            resolver._cleanup_unresolved('在8秒内造成最多点星界伤害。'),
            '在8秒内造成星界伤害。',
        )

    def test_condition_false_branch_can_follow_whitespace(self):
        resolver = SpellTextResolver()
        raw = '$?a137010[平衡分支]\n\n[其他专精分支]'

        self.assertEqual(
            resolver.resolve(raw, active_aura_ids={137010}),
            '平衡分支',
        )
        self.assertEqual(
            resolver.resolve(raw, active_aura_ids=set()),
            '其他专精分支',
        )

    def test_condition_parser_supports_grouped_or_and_negation(self):
        resolver = SpellTextResolver()
        raw = '$?s193531|((s394320|s394321)&!s999999)[额外一行][]'

        self.assertEqual(
            resolver.resolve(raw, known_spell_ids={394321}),
            '额外一行',
        )
        self.assertEqual(
            resolver.resolve(raw, known_spell_ids={999999}),
            '',
        )

    def test_repair_detects_existing_readability_failures_for_forced_refresh(self):
        command = RepairPtrTalentMetadataCommand()

        for value in (
            '持续15。',
            '在接下来的8内造成伤害。',
            '伤害提高%。',
            '有%的几率触发。',
            '需要点恶魔之怒，并恢复点生命值。',
            '在3后结束。',
            '额外获得1充能:充能;。',
            '剩余?449382[错误分支][]。',
            '残留[错误分支]。',
        ):
            with self.subTest(value=value):
                self.assertTrue(command._has_misrendered_values(value))


class FakeRankingQuerySet:
    def __init__(self, records, first_row=None):
        self._records = [dict(record, id=record.get('id', index))
                         for index, record in enumerate(records, 1)]
        self._first_row = first_row or SimpleNamespace()

    def filter(self, *, id__in):
        return FakeRankingQuerySet(
            [row for row in self._records if row['id'] in id__in], self._first_row,
        )

    def exists(self):
        return bool(self._records)

    def aggregate(self, **kwargs):
        dps_values = [item.get('dps') for item in self._records if item.get('dps') is not None]
        avg = sum(dps_values) / len(dps_values) if dps_values else None
        return {
            'avg': avg,
            'max': max(dps_values) if dps_values else None,
            'min': min(dps_values) if dps_values else None,
            'stddev': 0,
        }

    def values_list(self, field_name, flat=False):
        return [item.get(field_name) for item in self._records]

    def values(self, *field_names):
        return [{field_name: item.get(field_name) for field_name in field_names} for item in self._records]

    def first(self):
        return self._first_row




class TalentVersionResolverTests(TestCase):
    def test_serialize_returns_stable_payload_for_version_object(self):
        version = SimpleNamespace(
            key='retail-12.0.7',
            label='正式服 12.0.7',
            branch='retail',
            major_version='12.0.7',
            current_build='12.0.7.68367',
            status='active',
            is_active=True,
        )

        payload = TalentVersionResolver.serialize(version)

        self.assertEqual(payload['key'], 'retail-12.0.7')
        self.assertEqual(payload['label'], '正式服 12.0.7')
        self.assertEqual(payload['branch'], 'retail')
        self.assertEqual(payload['major_version'], '12.0.7')
        self.assertEqual(payload['current_build'], '12.0.7.68367')
        self.assertEqual(payload['status'], 'active')
        self.assertTrue(payload['is_active'])

    def test_get_default_uses_current_retail_for_every_usage(self):
        from botend.models import WowTalentVersion
        retail, _ = WowTalentVersion.objects.update_or_create(key='retail', defaults={
            'branch': 'retail', 'status': 'active', 'is_active': True})
        WowTalentVersion.objects.update_or_create(key='ptr', defaults={
            'branch': 'ptr', 'status': 'active', 'is_active': True,
            'is_default_stats': True, 'is_default_simulator': True})
        for usage in (TalentVersionResolver.USAGE_STATS, TalentVersionResolver.USAGE_SIMULATOR,
                      TalentVersionResolver.USAGE_PLAYER_TREE):
            with self.subTest(usage=usage):
                self.assertEqual(TalentVersionResolver.get_default(usage), retail)

class TalentTreeModelTests(SimpleTestCase):
    def test_talent_node_model_from_legacy_dict_normalizes_fields(self):
        node = TalentNodeModel.from_raw({
            'treeType': 'hero',
            'talentID': '101',
            'spellID': '202',
            'name': '',
            'points': '1',
            'tier': '3',
            'column': '2',
            'icon': 'spell_icon',
        })

        self.assertEqual(node.tree_type, 'hero')
        self.assertEqual(node.node_id, 101)
        self.assertEqual(node.talent_id, 101)
        self.assertEqual(node.spell_id, 202)
        self.assertEqual(node.points, 1)
        self.assertEqual(node.row, 3)
        self.assertEqual(node.column, 2)
        self.assertEqual(node.name, '技能ID 202')
        self.assertTrue(node.selected)
        self.assertEqual(node.key, 101)

    def test_talent_tree_model_builds_defaults_and_serializes_nodes(self):
        tree = TalentTreeModel(
            tree_type='build_code',
            nodes=['BwQAAAAAAAAAAAAAAAAAAAAA'],
        )

        self.assertEqual(tree.title, '导入代码')
        self.assertEqual(tree.grid_columns, 1)
        self.assertEqual(tree.grid_rows, 1)
        self.assertTrue(tree.synthetic_layout)
        self.assertEqual(len(tree.nodes), 1)
        self.assertIsInstance(tree.nodes[0], TalentNodeModel)
        self.assertEqual(tree.nodes[0].tree_type, 'build_code')
        self.assertEqual(tree.nodes[0].talent_code, 'BwQAAAAAAAAAAAAAAAAAAAAA')

        payload = tree.to_dict()
        self.assertEqual(payload['title'], '导入代码')
        self.assertEqual(payload['nodes'][0]['talent_code'], 'BwQAAAAAAAAAAAAAAAAAAAAA')
        self.assertTrue(payload['nodes'][0]['selected'])

    def test_talent_node_model_preserves_imported_choice_selection(self):
        node = TalentNodeModel.from_raw({
            'tree_type': 'class',
            'node_id': 96193,
            'talent_id': 76064,
            'points': 1,
            'is_choice_node': True,
            'choice_selection': 1,
        })

        self.assertEqual(node.to_dict()['choice_selection'], 1)

        camel_case_node = TalentNodeModel.from_raw({
            'nodeID': 96193,
            'talentID': 76064,
            'points': 1,
            'choiceSelection': 0,
        })
        self.assertEqual(camel_case_node.to_dict()['choice_selection'], 0)


class TalentTreeAdapterTests(SimpleTestCase):
    def test_adapter_groups_nodes_into_three_tree_types_and_build_state(self):
        class Provider:
            def merge_into_node(self, node, class_name='', spec_name=''):
                return dict(node)

        payload = [
            {
                'spell_id': 101,
                'talent_id': 101,
                'name': '职业节点',
                'tree_type': 'class',
                'row': 1,
                'column': 1,
            },
            {
                'spell_id': 202,
                'talent_id': 202,
                'name': '专精节点',
                'tree_type': 'spec',
                'row': 2,
                'column': 4,
                'points': 1,
            },
            {
                'spell_id': 303,
                'talent_id': 303,
                'name': '英雄节点',
                'tree_type': 'hero',
                'row': 1,
                'column': 2,
            },
        ]

        tree_set, build_state = build_tree_set_from_talents(
            payload,
            class_name='Monk',
            spec_name='Windwalker',
            metadata_provider=Provider(),
        )

        self.assertIsInstance(tree_set, TalentTreeSetModel)
        self.assertIsInstance(build_state, TalentBuildStateModel)
        self.assertEqual([tree.tree_type for tree in tree_set.trees], ['class', 'hero', 'spec'])
        self.assertEqual(tree_set.set_key, 'Monk:Windwalker')
        self.assertEqual(tree_set.layout_mode, 'three-column')
        self.assertEqual(tree_set.trees[0].title, '职业天赋')
        spec_tree = next(t for t in tree_set.trees if t.tree_type == 'spec')
        self.assertFalse(spec_tree.synthetic_layout)
        self.assertIsInstance(spec_tree.nodes[0], TalentNodeModel)
        self.assertIn('spec:202', build_state.selected_nodes)
        self.assertEqual(build_state.node_ranks['spec:202'], 1)
        self.assertEqual(build_state.source_id, 'Monk:Windwalker')

    def test_adapter_keeps_build_code_in_meta_and_build_state(self):
        class Provider:
            def merge_into_node(self, node, class_name='', spec_name=''):
                return dict(node)

        tree_set, build_state = build_tree_set_from_talents(
            [
                'BwQAAAAAAAAAAAAAAAAAAAAA',
                {
                    'spell_id': 101,
                    'talent_id': 101,
                    'name': '职业节点',
                    'tree_type': 'class',
                    'row': 1,
                    'column': 1,
                    'points': 2,
                },
            ],
            class_name='Monk',
            spec_name='Windwalker',
            metadata_provider=Provider(),
        )

        self.assertEqual(len(tree_set.trees), 1)
        self.assertIsInstance(tree_set.trees[0], TalentTreeModel)
        self.assertEqual(tree_set.meta['build_code'], 'BwQAAAAAAAAAAAAAAAAAAAAA')
        self.assertEqual(build_state.build_code, 'BwQAAAAAAAAAAAAAAAAAAAAA')
        self.assertEqual(build_state.node_ranks['class:101'], 2)

    def test_adapter_compresses_raw_metadata_coordinates_into_dense_layout_grid(self):
        class Provider:
            def merge_into_node(self, node, class_name='', spec_name=''):
                return dict(node)

        tree_set, _ = build_tree_set_from_talents(
            [
                {
                    'spell_id': 101,
                    'talent_id': 101,
                    'name': '节点一',
                    'tree_type': 'spec',
                    'row': 1500,
                    'column': 4200,
                },
                {
                    'spell_id': 102,
                    'talent_id': 102,
                    'name': '节点二',
                    'tree_type': 'spec',
                    'row': 2400,
                    'column': 6000,
                },
                {
                    'spell_id': 103,
                    'talent_id': 103,
                    'name': '节点三',
                    'tree_type': 'spec',
                    'row': 2400,
                    'column': 8700,
                },
            ],
            class_name='Monk',
            spec_name='Windwalker',
            metadata_provider=Provider(),
        )

        tree = tree_set.trees[0]
        # Raw DB2 coords are now used directly as layout values
        self.assertEqual(tree.grid_rows, 2400)
        self.assertEqual(tree.grid_columns, 8700)
        self.assertEqual(
            [(node.row, node.column, node.layout_row, node.layout_column) for node in tree.nodes],
            [
                (1500, 4200, 1500, 4200),
                (2400, 6000, 2400, 6000),
                (2400, 8700, 2400, 8700),
            ],
        )

    def test_adapter_always_merges_metadata_for_structural_fields_when_ids_exist(self):
        class Provider:
            def merge_into_node(self, node, class_name='', spec_name=''):
                merged = dict(node)
                merged.update({
                    'row': 5100,
                    'column': 10800,
                    'parents': [9001],
                    'tree_type': 'hero',
                })
                return merged

        tree_set, _ = build_tree_set_from_talents(
            [
                {
                    'spell_id': 101,
                    'talent_id': 101,
                    'name': '运行态节点',
                    'tree_type': 'spec',
                    'row': 2,
                    'column': 4,
                },
            ],
            class_name='Monk',
            spec_name='Windwalker',
            metadata_provider=Provider(),
        )

        node = tree_set.trees[0].nodes[0]
        self.assertEqual(tree_set.trees[0].tree_type, 'hero')
        self.assertEqual(node.row, 5100)
        self.assertEqual(node.column, 10800)
        self.assertEqual(node.parents, [9001])
        # Raw DB2 coords are now used directly as layout values
        self.assertEqual(node.layout_row, 5100)
        self.assertEqual(node.layout_column, 10800)

    def test_adapter_does_not_remerge_complete_authoritative_db2_nodes(self):
        class Provider:
            def merge_into_node(self, node, class_name='', spec_name=''):
                raise AssertionError('authoritative DB2 metadata should not be merged again')

        for source in ('db2_backfill', 'db2+wowhead_live'):
            with self.subTest(source=source):
                tree_set, _ = build_tree_set_from_talents(
                    [
                        {
                            'node_id': 10101,
                            'spell_id': 101,
                            'talent_id': 101,
                            'name': 'DB2 节点',
                            'tree_type': 'spec',
                            'row': 1500,
                            'column': 4200,
                            'parents': [10001],
                            'db2_subtree_id': 123,
                            'description': 'original desc',
                            'description_zh': '原始描述',
                            'source': source,
                        },
                    ],
                    class_name='Monk',
                    spec_name='Windwalker',
                    metadata_provider=Provider(),
                )

                node = tree_set.trees[0].nodes[0]
                self.assertEqual(node.name, 'DB2 节点')
                self.assertEqual(node.layout_row, 1500)
                self.assertEqual(node.layout_column, 4200)
                self.assertEqual(node.parents, [10001])
                self.assertEqual(node.db2_subtree_id, 123)
                self.assertEqual(node.description, 'original desc')
                self.assertEqual(node.description_zh, '原始描述')

    def test_adapter_keeps_authoritative_empty_fields_without_cross_version_enrichment(self):
        class Provider:
            def merge_into_node(self, node, class_name='', spec_name=''):
                raise AssertionError('empty exact-build fields must not be filled from another version')

        tree_set, _ = build_tree_set_from_talents(
            [
                {
                    'node_id': 124883,
                    'spell_id': 124883,
                    'talent_id': 101103,
                    'name': '',
                    'tree_type': 'spec',
                    'row': 5700,
                    'column': 10800,
                    'parents': [124877, 124880],
                    'description': '',
                    'description_zh': '',
                    'source': 'db2_backfill',
                },
            ],
            class_name='Monk',
            spec_name='Mistweaver',
            metadata_provider=Provider(),
        )

        node = tree_set.trees[0].nodes[0]
        self.assertEqual(node.name, '技能ID 124883')
        self.assertEqual(node.description, '')
        self.assertEqual(node.description_zh, '')


class TalentMetadataProviderTests(TestCase):
    def test_ptr_simulator_encodes_native_header_and_same_build_defaults(self):
        from botend.models import WowTalentNodeMetadata, WowTalentVersion

        source_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (source_dir / 'TraitNodeXTraitNodeEntry.csv').write_text(
            'TraitNodeID,TraitNodeEntryID,_Index\n10,1002,0\n10,1001,1\n', encoding='utf-8',
        )
        (source_dir / 'TraitNodeEntry.csv').write_text(
            'ID,TraitSubTreeID\n1001,39\n1002,40\n', encoding='utf-8',
        )
        version, _ = WowTalentVersion.objects.update_or_create(key='ptr', defaults=dict(
            branch='ptr', status='active', is_active=True, source_dir=str(source_dir),
            current_build='12.2.0.71269',
            granted_entries_json={'build': '12.2.0.71269', 'specs': {'62': [1003], '63': [1004]}},
        ))
        rows = [
            ('hero_anchor', 1001, 10, 0), ('hero_anchor', 1002, 10, 0),
            ('class', 1003, 20, 0), ('class', 1004, 21, 0),
            ('hero', 1005, 30, 39), ('spec', 1006, 40, 0),
        ]
        for tree, entry, node, subtree in rows:
            WowTalentNodeMetadata.objects.create(
                talent_version=version, class_name='Mage', spec_name='Arcane', source='db2',
                tree_type=tree, node_id=entry, talent_id=node, spell_id=entry,
                db2_subtree_id=subtree, max_points=1, name=f'节点 {entry}',
            )
        decoder = TalentMetadataProvider(talent_version=version).get_decoder_node_list('Mage')
        payload = dict(branch='ptr', class_name='Mage', spec_name='Arcane', selected_nodes=[
            dict(tree_type='hero', node_id=1005, points=1),
            dict(tree_type='spec', node_id=1006, points=1),
        ])
        url = '/portal/api/talents/simulator/encode/'
        with patch.object(TalentBuildCodeService, '_find_reference_build_code',
                          side_effect=AssertionError('测试服查询了正式服榜单参考串')):
            response = self.client.post(url, payload, content_type='application/json')
            alternate = self.client.post(url, dict(payload, hero_subtree=40, selected_nodes=payload['selected_nodes'][1:]),
                                         content_type='application/json')

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body['success'], body)
        code = body['build_code']
        header = _ImportBitStream(code)
        self.assertEqual((header.extract(8), header.extract(16)), (2, 62))
        self.assertEqual([header.extract(8) for _ in range(16)], [0] * 16)
        states = TalentBuildCodeDecoder.decode_node_states(code, decoder)
        self.assertEqual(set(states), {'hero_anchor:1002', 'class:1003', 'hero:1005', 'spec:1006'})
        self.assertEqual(states['hero_anchor:1002'], dict(
            selected=True, purchased=True, points=1, is_choice_node=True, choice_selection=1,
        ))
        self.assertEqual((states['class:1003']['points'], states['class:1003']['purchased']), (1, False))
        enriched = TalentBuildCodeService._with_selector_subtrees(decoder, source_dir)
        self.assertEqual(TalentBuildCodeEncoder.encode_node_states(
            code, enriched, [dict(state, tree_type=key.split(':')[0], node_id=int(key.split(':')[1]))
                            for key, state in states.items()],
        ), code)
        blank = TalentBuildCodeEncoder.encode_for_spec(62, decoder, [])
        referenced = self.client.post(url, dict(payload, reference_build_code=blank), content_type='application/json')
        self.assertEqual(referenced.status_code, 200)
        decoded = TalentBuildCodeDecoder.decode_node_states(referenced.json()['build_code'], decoder)
        self.assertEqual(decoded['hero_anchor:1002']['choice_selection'], 1)
        self.assertTrue(alternate.json()['success'], alternate.json())
        chosen = TalentBuildCodeDecoder.decode_node_states(alternate.json()['build_code'], decoder)
        self.assertEqual(chosen['hero_anchor:1002']['choice_selection'], 0)
        self.assertEqual(self.client.post(url, dict(payload, selected_nodes=[]), content_type='application/json').status_code, 400)

    def test_spell_resolvers_keep_english_and_chinese_dump_locales_separate(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'SpellName_enUS.csv').write_text('ID,Name_lang\n6673,Battle Shout\n')
            Path(tmp, 'SpellName_zhCN.csv').write_text('ID,Name_lang\n6673,战斗怒吼\n')
            provider = TalentMetadataProvider(talent_version=SimpleNamespace(
                id=9,
                key='ptr-12.1.0',
                branch='ptr',
                current_build='12.1.0.68914',
                source_dir=tmp,
            ))

            self.assertEqual(
                provider._spell_resolver('enUS').resolve('$@spellname6673'),
                'Battle Shout',
            )
            self.assertEqual(
                provider._spell_resolver('zhCN').resolve('$@spellname6673'),
                '战斗怒吼',
            )
            self.assertEqual(
                provider._spell_resolver('zhCN').snapshot_build,
                '',  # mutable central facts are branch-current, not build-keyed
            )

    def test_snapshot_fallback_uses_current_branch_compiled_display(self):
        from botend.models import WowSpellSnapshot, WowTalentVersion
        from botend.services.wow_spell_display import sync_spell_display
        from botend.wow.branches import spell_branch
        version, _ = WowTalentVersion.objects.update_or_create(key='ptr', defaults={
            'branch': 'ptr', 'current_build': '12.1.0.68914', 'is_active': True, 'status': 'active'})
        WowSpellSnapshot.objects.create(spell_id=6673, branch=spell_branch('retail'), locale='zhCN',
            name='错误分支', name_zh='错误分支')
        row = WowSpellSnapshot.objects.create(spell_id=6673, branch=spell_branch('ptr'), locale='zhCN',
            snapshot_build='12.1.0.68915', name='当前中文', name_zh='当前中文', description='当前描述')
        sync_spell_display(branch='ptr', apply=True, spell_ids=[6673])
        row.refresh_from_db()
        self.assertTrue(row.display_data)
        provider = TalentMetadataProvider(talent_version=version)
        self.assertEqual(provider._lookup_spell_snapshot(6673)['name'], '当前中文')
        self.assertEqual(provider._lookup_spell_snapshot(6673)['description_zh'], '当前描述')

    def test_authoritative_empty_description_clears_external_scrape_pollution(self):
        provider = TalentMetadataProvider()
        provider.get_node_metadata = lambda **kwargs: {
            'source': 'db2_backfill',
            'description': '',
            'description_zh': '',
        }

        merged = provider.merge_into_node(
            {
                'tree_type': 'spec',
                'description': '[A complete searchable and filterable list of all spells in World of Warcraft.]',
                'description_zh': '',
            },
            class_name='Monk',
            spec_name='Mistweaver',
        )

        self.assertEqual(merged['description'], '')

    def test_merge_into_node_uses_metadata_as_authoritative_for_structural_fields(self):
        provider = TalentMetadataProvider()
        provider.get_node_metadata = lambda **kwargs: {
            'tree_type': 'hero',
            'row': 5100,
            'column': 10800,
            'max_points': 2,
            'parents': [9001, 9002],
            'name': '静态元数据名称',
        }

        merged = provider.merge_into_node(
            {
                'tree_type': 'spec',
                'row': 2,
                'column': 4,
                'max_points': 1,
                'parents': [100],
                'name': '运行态名称',
            },
            class_name='Monk',
            spec_name='Windwalker',
        )

        self.assertEqual(merged['tree_type'], 'hero')
        self.assertEqual(merged['row'], 5100)
        self.assertEqual(merged['column'], 10800)
        self.assertEqual(merged['max_points'], 2)
        self.assertEqual(merged['parents'], [9001, 9002])
        # Central metadata owns displayed names as well as structure.
        self.assertEqual(merged['name'], '静态元数据名称')

    @patch('botend.wow.talents.metadata.TalentVersionResolver')
    @patch('botend.wow.talents.metadata.WowTalentNodeMetadata')
    def test_full_tree_nodes_filters_by_resolved_talent_version(self, metadata_model, resolver):
        version = SimpleNamespace(id=7, key='retail-12.0.7')
        resolver.resolve.return_value = version
        query = MagicMock()
        query.exclude.return_value.order_by.return_value.iterator.return_value = []
        metadata_model.objects.filter.return_value = query

        provider = TalentMetadataProvider(version_key='retail-12.0.7')
        provider.get_full_tree_nodes('DeathKnight', 'Blood')

        resolver.resolve.assert_called_with(
            version_key='retail-12.0.7',
            usage=TalentVersionResolver.USAGE_SIMULATOR,
        )
        metadata_model.objects.filter.assert_called_with(
            class_name='DeathKnight',
            spec_name='Blood',
            source__in={
                'db2_backfill',
                'db2_repair',
                'db2',
                'db2+wowhead_live',
            },
            talent_version=version,
        )

    @patch('botend.wow.talents.service.TalentMetadataProvider')
    def test_build_code_service_passes_version_to_provider(self, provider_cls):
        provider = provider_cls.return_value
        provider.get_full_tree_nodes.return_value = []

        TalentBuildCodeService.build_full_payload(
            class_name='DeathKnight',
            spec_name='Blood',
            talent_build_code='',
            version_key='ptr-12.1.0',
            usage=TalentVersionResolver.USAGE_PLAYER_TREE,
        )

        provider_cls.assert_called_with(
            talent_version=None,
            version_key='ptr-12.1.0',
            usage=TalentVersionResolver.USAGE_PLAYER_TREE,
        )



class TalentMetadataBackfillTests(SimpleTestCase):
    def test_resolve_metadata_row_keeps_layout_coordinates_when_spell_name_resolves(self):
        command = BackfillTalentSpellNamesCommand()
        command._resolve_trait_layout = lambda monitor, build, raw_id: {
            'row': 2100,
            'column': 12000,
            'tree_type': 'spec',
        }
        command._resolve_trait_parents = lambda monitor, build, raw_id: [124865]
        command._resolve_spell_name = lambda monitor, build, spell_id: '活血酒'
        command._resolve_spell_icon = lambda monitor, build, spell_id, definition: 'inv_misc_beer_06'

        class Monitor:
            def _fetch_db2_row_by_id_requests(self, table, build, raw_id, locale_override=None):
                if table == 'TraitNodeEntry':
                    return {'TraitDefinitionID': 1, 'MaxRanks': 1, 'TraitSubTreeID': 0}
                if table == 'TraitDefinition':
                    return {'VisibleSpellID': 119582}
                return {}

        row = SimpleNamespace(
            node_id=124838,
            talent_id=124838,
            spell_id=124838,
            display_spell_id=None,
            row=None,
            column=None,
            max_points=1,
            tree_type='spec',
            name='',
            name_zh='',
            icon='',
        )

        resolved = command._resolve_metadata_row(Monitor(), '12.0.5.67823', row)

        self.assertEqual(resolved['row'], 2100)
        self.assertEqual(resolved['column'], 12000)
        self.assertEqual(resolved['parents_json'], [124865])
        self.assertEqual(resolved['name_zh'], '活血酒')
        self.assertEqual(resolved['icon'], 'inv_misc_beer_06')

    def test_backfill_parents_should_merge_with_existing_parents_instead_of_overwriting(self):
        command = BackfillTalentSpellNamesCommand()
        existing = [124865, 124866]
        resolved = [124866, 124867]

        merged = sorted(
            {
                command._coerce_int(parent_id, 0) or 0
                for parent_id in list(existing or []) + list(resolved or [])
                if command._coerce_int(parent_id, 0)
            }
        )

        self.assertEqual(merged, [124865, 124866, 124867])


class TalentMetadataInitCommandTests(SimpleTestCase):
    def test_build_targets_supports_class_and_spec_filters(self):
        command = InitTalentMetadataCommand()

        monk_targets = command._build_targets('Monk', '')
        self.assertIn(('Monk', 'Brewmaster'), monk_targets)
        self.assertIn(('Monk', 'Mistweaver'), monk_targets)
        self.assertIn(('Monk', 'Windwalker'), monk_targets)

        single_target = command._build_targets('Monk', 'Windwalker')
        self.assertEqual(single_target, [('Monk', 'Windwalker')])



class TalentTreeLayoutTests(SimpleTestCase):
    def test_build_talent_tree_layout_positions_panels_and_nodes(self):
        tree_set = TalentTreeSetModel(
            set_key='Monk:Windwalker',
            class_name='Monk',
            spec_name='Windwalker',
            trees=[
                TalentTreeModel(
                    tree_type='class',
                    grid_columns=8,
                    grid_rows=2,
                    nodes=[
                        TalentNodeModel(
                            tree_type='class',
                            node_id=101,
                            talent_id=101,
                            spell_id=1101,
                            name='职业节点',
                            layout_row=1,
                            layout_column=1,
                        )
                    ],
                ),
                TalentTreeModel(
                    tree_type='spec',
                    grid_columns=8,
                    grid_rows=4,
                    nodes=[
                        TalentNodeModel(
                            tree_type='spec',
                            node_id=202,
                            talent_id=202,
                            spell_id=2202,
                            name='专精节点',
                            layout_row=2,
                            layout_column=3,
                        )
                    ],
                ),
                TalentTreeModel(
                    tree_type='hero',
                    grid_columns=4,
                    grid_rows=3,
                    nodes=[
                        TalentNodeModel(
                            tree_type='hero',
                            node_id=303,
                            talent_id=303,
                            spell_id=3303,
                            name='英雄节点',
                            layout_row=1,
                            layout_column=2,
                        )
                    ],
                ),
            ],
        )
        build_state = TalentBuildStateModel(selected_nodes={'spec:202'})

        layout = build_talent_tree_layout(tree_set, build_state)

        self.assertEqual(layout.layout_mode, 'three-column')
        self.assertEqual(layout.width, 2048)
        self.assertEqual(layout.height, 472)
        self.assertEqual([(panel.tree_type, panel.x, panel.y) for panel in layout.panels], [
            ('class', 0, 0),
            ('spec', 816, 0),
            ('hero', 1632, 0),
        ])

        spec_panel = layout.panels[1]
        self.assertEqual((spec_panel.width, spec_panel.height), (800, 472))
        self.assertEqual(len(spec_panel.nodes), 1)
        self.assertEqual(
            (
                spec_panel.nodes[0].layout_row,
                spec_panel.nodes[0].layout_column,
                spec_panel.nodes[0].x,
                spec_panel.nodes[0].y,
                spec_panel.nodes[0].center_x,
                spec_panel.nodes[0].center_y,
                spec_panel.nodes[0].selected,
            ),
            (2, 3, 1036, 180, 1072, 216, True),
        )

    def test_build_talent_tree_layout_generates_minimal_svg_paths_from_parents(self):
        tree_set = TalentTreeSetModel(
            set_key='Monk:Windwalker',
            class_name='Monk',
            spec_name='Windwalker',
            trees=[
                TalentTreeModel(
                    tree_type='spec',
                    grid_columns=8,
                    grid_rows=4,
                    nodes=[
                        TalentNodeModel(
                            tree_type='spec',
                            node_id=10,
                            talent_id=10,
                            spell_id=1010,
                            name='起点',
                            layout_row=1,
                            layout_column=2,
                        ),
                        TalentNodeModel(
                            tree_type='spec',
                            node_id=20,
                            talent_id=20,
                            spell_id=2020,
                            name='垂直后继',
                            layout_row=3,
                            layout_column=2,
                            parents=[10],
                        ),
                        TalentNodeModel(
                            tree_type='spec',
                            node_id=30,
                            talent_id=30,
                            spell_id=3030,
                            name='横向后继',
                            layout_row=4,
                            layout_column=4,
                            parents=[20],
                        ),
                    ],
                )
            ],
        )

        layout = build_talent_tree_layout(tree_set)
        paths = layout.panels[0].paths

        self.assertEqual(len(paths), 2)
        self.assertEqual(
            [(path.parent_key, path.child_key, path.svg_path) for path in paths],
            [
                ('spec:10', 'spec:20', 'M 160 156 L 160 276'),
                ('spec:20', 'spec:30', 'M 160 348 L 352 372'),
            ],
        )


class TalentTreeRenderTests(SimpleTestCase):
    @patch('botend.wow.talents.adapters.TalentMetadataProvider')
    def test_build_talent_render_model_outputs_unified_render_payload(self, mock_provider_cls):
        mock_provider_cls.return_value.merge_into_node.side_effect = (
            lambda node, class_name='', spec_name='': node
        )
        render_model = build_talent_render_model(
            [
                'BwQAAAAAAAAAAAAAAAAAAAAA',
                {
                    'spell_id': 101,
                    'talent_id': 101,
                    'name': '职业节点',
                    'tree_type': 'class',
                    'row': 1,
                    'column': 1,
                },
                {
                    'spell_id': 202,
                    'talent_id': 202,
                    'name': '专精节点',
                    'tree_type': 'spec',
                    'row': 2,
                    'column': 4,
                    'points': 1,
                    'parents': [101],
                },
                {
                    'spell_id': 303,
                    'talent_id': 303,
                    'name': '英雄节点',
                    'tree_type': 'hero',
                    'row': 1,
                    'column': 2,
                },
            ],
            class_name='Monk',
            spec_name='Windwalker',
        )

        payload = render_model.to_dict()
        self.assertEqual(payload['set_key'], 'Monk:Windwalker')
        self.assertEqual(payload['layout_mode'], 'three-column')
        self.assertEqual(payload['build_code'], 'BwQAAAAAAAAAAAAAAAAAAAAA')
        self.assertEqual([tree['tree_type'] for tree in payload['trees']], ['class', 'hero', 'spec', 'build_code'])
        self.assertEqual(
            [node['tree_type'] for node in payload['nodes']],
            ['class', 'hero', 'spec', 'build_code'],
        )

        spec_tree = next(t for t in payload['trees'] if t['tree_type'] == 'spec')
        self.assertEqual(spec_tree['panel']['tree_type'], 'spec')
        self.assertEqual(len(spec_tree['nodes']), 1)
        self.assertEqual(
            {
                'layout_row': spec_tree['nodes'][0]['layout_row'],
                'layout_column': spec_tree['nodes'][0]['layout_column'],
                'selected': spec_tree['nodes'][0]['selected'],
                'node_key': spec_tree['nodes'][0]['node_key'],
            },
            {
                'layout_row': 2,
                'layout_column': 4,
                'selected': True,
                'node_key': 'spec:202',
            },
        )
        self.assertEqual(payload['build_state']['selected_nodes'], ['spec:202'])
        self.assertEqual(payload['tree_set']['trees'][0]['tree_type'], 'class')
        self.assertEqual(payload['layout']['panels'][1]['tree_type'], 'hero')
        build_code_tree = next(t for t in payload['trees'] if t['tree_type'] == 'build_code')
        self.assertEqual(build_code_tree['nodes'][0]['talent_code'], 'BwQAAAAAAAAAAAAAAAAAAAAA')

    @patch('botend.wow.talents.adapters.TalentMetadataProvider')
    def test_build_talent_view_model_reuses_render_model_output(self, mock_provider_cls):
        mock_provider_cls.return_value.merge_into_node.side_effect = (
            lambda node, class_name='', spec_name='': node
        )
        view_model = build_talent_view_model(
            [
                {
                    'spell_id': 1001,
                    'talent_id': 1001,
                    'name': '职业节点',
                    'tree_type': 'class',
                    'row': 1,
                    'column': 2,
                },
                {
                    'spell_id': 2002,
                    'talent_id': 2002,
                    'name': '专精节点',
                    'tree_type': 'spec',
                    'row': 3,
                    'column': 3,
                    'points': 2,
                },
            ],
            class_name='Mage',
            spec_name='Frost',
        )

        self.assertEqual(view_model['build_code'], view_model['render_model']['build_code'])
        self.assertEqual(view_model['nodes'], view_model['render_model']['nodes'])
        self.assertEqual(view_model['trees'], view_model['render_model']['trees'])
        self.assertEqual([tree['tree_type'] for tree in view_model['trees']], ['class', 'spec'])
        self.assertEqual(view_model['render_model']['class_name'], 'Mage')
        self.assertEqual(view_model['render_model']['spec_name'], 'Frost')
        self.assertEqual(view_model['nodes'][1]['node_key'], 'spec:2002')
        self.assertEqual(view_model['trees'][1]['nodes'][0]['selected'], True)


class TalentSimulatorBuildCodeTests(SimpleTestCase):
    ARMS_REFERENCE_CODE = 'CcEAjLzRlq54bI5v+r8Sr9Xw4jZmZmFzYmZGAAAghphZGmZzMzMzYmxMDAAAAgxyMDsFGLLDsAGwMMBmBbgZGGGMbzsNAzMAYM8AA'
    DEATH_KNIGHT_REFERENCE_CODE = 'CoPAAAAAAAAAAAAAAAAAAAAAAAAAAAAMAAAAAAAAAAAAAAA'

    @patch('botend.portal.talent_simulator.TalentVersionResolver.get_default')
    @patch('botend.portal.talent_simulator.TalentVersionResolver.list_active')
    @patch('botend.portal.talent_simulator._build_specs_payload')
    def test_mini_parameter_renders_reusable_talent_tree_thumbnail(
        self,
        build_specs_payload,
        list_active_versions,
        get_default_version,
    ):
        build_specs_payload.return_value = []
        list_active_versions.return_value = []
        get_default_version.return_value = SimpleNamespace(
            key='retail', label='正式服', branch='retail',
            current_build='', status='active',
        )
        request = RequestFactory().get('/portal/talents/', {
            'code': self.ARMS_REFERENCE_CODE,
            'mini': '1',
            'width': '150',
            'bgcolor': '160f0b',
        })

        response = PortalTalentSimulatorView.as_view()(request)
        html = response.content.decode('utf-8')
        renderer_source = (
            Path(__file__).resolve().parents[2]
            / 'static/portal/js/talent_tree_thumbnail.js'
        ).read_text(encoding='utf-8')

        self.assertEqual(response.status_code, 200)
        self.assertIn('data-talent-thumbnail-auto', html)
        self.assertIn('talent_tree_thumbnail.js', html)
        self.assertNotIn('talent-sim-toolbar', html)
        self.assertNotIn('talent-stage-container', html)
        self.assertIn('class TalentTreeThumbnail', renderer_source)
        for method in ('async load(', 'render(', 'destroy(', 'static async mount('):
            self.assertIn(method, renderer_source)
        self.assertIn('window.TalentTreeThumbnail = TalentTreeThumbnail', renderer_source)

    def test_choice_entry_order_accepts_zero_based_db2_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'TraitNodeXTraitNodeEntry.csv').write_text(
                'TraitNodeID,TraitNodeEntryID,_Index\n90351,112215,0\n90351,112214,100\n',
                encoding='utf-8',
            )
            provider = TalentMetadataProvider(
                talent_version=SimpleNamespace(key='test-choice-index', source_dir=str(root)),
            )

            self.assertEqual(provider._choice_entry_order(), {112215: 0, 112214: 100})
            self.assertEqual(
                [option['node_id'] for option in provider._order_choice_nodes([
                    {'node_id': 112214}, {'node_id': 112215},
                ])],
                [112215, 112214],
            )

    def test_ptr_tactical_edge_choice_uses_db2_entry_index_not_entry_id(self):
        # PTR 12.1 Warrior/Arms TraitNode 109683. The numeric entry IDs are
        # reverse of Blizzard's TraitNodeXTraitNodeEntry._Index ordering.
        options = [
            {'node_id': 135938, 'spell_id': 1261056, 'name': 'Crushing Combo'},
            {'node_id': 135939, 'spell_id': 1261051, 'name': 'Tactical Edge'},
        ]
        ordered = order_talent_choice_nodes(options, {135939: 100, 135938: 200})
        decoded = _merge_nodes_for_simulator(
            [{
                'tree_type': 'spec',
                'node_id': 135938,
                'talent_id': 109683,
                'spell_id': 1261056,
                'max_points': 1,
                'choice_options': ordered,
                'is_choice_node': True,
            }],
            decoded_states={'spec:135938': {
                'selected': True,
                'purchased': True,
                'points': 1,
                'is_choice_node': True,
                'choice_selection': 0,
            }},
        )

        self.assertEqual([option['name'] for option in ordered], ['Tactical Edge', 'Crushing Combo'])
        self.assertEqual(decoded[0]['choice_selection'], 0)
        self.assertEqual(decoded[0]['choice_options'][decoded[0]['choice_selection']]['name'], 'Tactical Edge')

    FULL_NODES = [
        {'tree_type': 'class', 'node_id': 96200, 'talent_id': 96200, 'spell_id': 100200, 'max_points': 1},
        {'tree_type': 'class', 'node_id': 96196, 'talent_id': 96196, 'spell_id': 100196, 'max_points': 1},
        {
            'tree_type': 'class',
            'node_id': 96203,
            'talent_id': 96203,
            'spell_id': 391546,
            'display_spell_id': 391546,
            'max_points': 1,
            'choice_options': [
                {'talent_id': 76074, 'spell_id': 391546, 'display_spell_id': 391546, 'name': '黑暗行军'},
                {'talent_id': 76074, 'spell_id': 212552, 'display_spell_id': 212552, 'name': '幻影步'},
            ],
        },
    ]

    def test_decoder_reads_specialization_id_from_import_header(self):
        self.assertEqual(TalentBuildCodeDecoder.extract_spec_id(self.ARMS_REFERENCE_CODE), 71)

    def test_simulator_resolves_class_and_spec_from_code_without_explicit_parameters(self):
        self.assertEqual(
            _resolve_simulator_spec('', '', self.ARMS_REFERENCE_CODE),
            ('Warrior', 'Arms'),
        )

    def test_simulator_code_identity_overrides_mismatched_explicit_parameters(self):
        self.assertEqual(
            _resolve_simulator_spec('DeathKnight', 'Blood', self.ARMS_REFERENCE_CODE),
            ('Warrior', 'Arms'),
        )

    @patch('botend.portal.talent_simulator.build_simulator_payload')
    def test_simulator_api_accepts_code_as_its_only_parameter(self, build_payload):
        build_payload.return_value = {
            'class_name': 'Warrior',
            'spec_name': 'Arms',
            'build_code': self.ARMS_REFERENCE_CODE,
        }
        request = RequestFactory().get('/portal/api/talents/simulator/', {
            'code': self.ARMS_REFERENCE_CODE,
        })

        response = PortalTalentSimulatorAPIView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        build_payload.assert_called_once_with(
            'Warrior',
            'Arms',
            build_code=self.ARMS_REFERENCE_CODE,
            hero_subtree='',
            version_key='',
            profile_id='',
        )

    @patch('botend.portal.talent_simulator.build_simulator_payload')
    def test_simulator_thumbnail_response_only_contains_topology_fields(self, build_payload):
        build_payload.return_value = {
            'class_name': 'Warrior',
            'spec_name': 'Arms',
            'class_cn': '战士',
            'spec_cn': '武器',
            'spec_icon': 'unused-icon',
            'talent_version': {'key': 'retail'},
            'render_model': {
                'trees': [{
                    'tree_type': 'spec',
                    'title': 'unused title',
                    'nodes': [{
                        'node_key': 'spec:1', 'tree_type': 'spec', 'node_id': 1,
                        'x': 10, 'y': 20, 'width': 36, 'height': 36,
                        'points': 1, 'selected': True, 'display_name': '致死打击',
                        'icon_url': 'unused-icon-url', 'description': 'unused-description',
                    }],
                    'paths': [{
                        'parent_key': 'spec:1', 'child_key': 'spec:2',
                        'svg_path': 'M 1 2 L 3 4', 'unused': 'drop-me',
                    }],
                }],
            },
            'build_code': self.ARMS_REFERENCE_CODE,
            'parse_status': 'success',
        }
        request = RequestFactory().get('/portal/api/talents/simulator/', {
            'code': self.ARMS_REFERENCE_CODE,
            'thumbnail': '1',
        })

        response = PortalTalentSimulatorAPIView.as_view()(request)
        payload = json.loads(response.content)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(payload), {'success', 'class_name', 'spec_name', 'class_cn', 'spec_cn', 'render_model'})
        node = payload['render_model']['trees'][0]['nodes'][0]
        path = payload['render_model']['trees'][0]['paths'][0]
        self.assertTrue(node['selected'])
        self.assertNotIn('icon_url', node)
        self.assertNotIn('description', node)
        self.assertNotIn('unused', path)

    @patch('botend.wow.talents.service.TalentMetadataProvider')
    def test_encoder_preserves_choice_selection_for_choice_node(self, mock_provider_cls):
        mock_provider_cls.return_value.get_decoder_node_list.return_value = list(self.FULL_NODES)
        selected_nodes = [
            {'tree_type': 'class', 'node_id': 96200, 'talent_id': 96200, 'points': 1},
            {'tree_type': 'class', 'node_id': 96196, 'talent_id': 96196, 'points': 1},
            {'tree_type': 'class', 'node_id': 96203, 'talent_id': 96203, 'points': 1, 'choice_selection': 1},
        ]

        build_code = TalentBuildCodeService.encode_build_code_from_nodes(
            selected_nodes,
            class_name='DeathKnight',
            spec_name='Blood',
            reference_build_code=self.DEATH_KNIGHT_REFERENCE_CODE,
        )
        decoded = TalentBuildCodeDecoder.decode_node_states(build_code, self.FULL_NODES)

        self.assertTrue(build_code)
        self.assertEqual(decoded['class:96203']['choice_selection'], 1)
        self.assertEqual(decoded['class:96203']['points'], 1)

    @patch('botend.wow.talents.service.TalentMetadataProvider')
    def test_retail_falls_back_to_native_encoding_without_a_matching_ranked_code(self, provider):
        provider.return_value.resolved_version = SimpleNamespace(branch='retail')
        provider.return_value.get_decoder_node_list.return_value = list(self.FULL_NODES)
        selected = [{'tree_type': 'class', 'node_id': 96200, 'points': 1}]
        wrong_spec = TalentBuildCodeEncoder.encode_for_spec(62, self.FULL_NODES, [])
        for reference in ('', wrong_spec):
            with self.subTest(has_reference=bool(reference)), patch.object(
                TalentBuildCodeService, '_find_reference_build_code', return_value=reference,
            ) as ranked:
                code = TalentBuildCodeService.encode_build_code_from_nodes(selected, 'DeathKnight', 'Blood')
                self.assertTrue(TalentBuildCodeDecoder.matches_spec(code, 'DeathKnight', 'Blood'))
                header = _ImportBitStream(code)
                self.assertEqual(header.extract(8), 2)
                self.assertEqual(set(TalentBuildCodeDecoder.decode_node_states(code, self.FULL_NODES)), {'class:96200'})
                ranked.assert_called_once_with('DeathKnight', 'Blood')

    def test_decoder_treats_selected_unpurchased_node_as_granted_display_point(self):
        decoder_nodes = [
            {
                'tree_type': 'class',
                'node_id': 112182,
                'talent_id': 90325,
                'spell_id': 123000,
                'max_points': 1,
            }
        ]
        writer = _ImportBitWriter()
        writer.write(0, TalentBuildCodeDecoder.HEADER_VERSION_BITS)
        writer.write(0, TalentBuildCodeDecoder.SPEC_ID_BITS)
        for _ in range(16):
            writer.write(0, 8)
        writer.write(1, 1)  # selected/granted by default
        writer.write(0, 1)  # not purchased: active default node, no point cost
        build_code = writer.to_string()

        decoded = TalentBuildCodeDecoder.decode_node_states(build_code, decoder_nodes)

        self.assertEqual(decoded['class:112182']['points'], 1)
        self.assertTrue(decoded['class:112182']['selected'])
        self.assertFalse(decoded['class:112182']['purchased'])

    def test_simulator_activates_first_node_when_hero_subtree_is_selected(self):
        merged = _merge_nodes_for_simulator(
            [
                {
                    'tree_type': 'hero',
                    'node_id': 117415,
                    'talent_id': 94818,
                    'spell_id': 436358,
                    'db2_subtree_id': 62,
                    'max_points': 1,
                    'parents': [],
                    'points': 0,
                    'selected': False,
                },
                {
                    'tree_type': 'hero',
                    'node_id': 117409,
                    'talent_id': 94812,
                    'spell_id': 429638,
                    'db2_subtree_id': 62,
                    'max_points': 1,
                    'parents': [117415],
                    'points': 0,
                    'selected': False,
                },
            ],
            decoded_states={},
            active_hero_subtree=62,
        )

        self.assertEqual(merged[0]['points'], 1)
        self.assertTrue(merged[0]['selected'])
        self.assertFalse(merged[0]['purchased'])
        self.assertEqual(merged[1]['points'], 0)

    def test_simulator_activates_missing_hero_root_when_import_has_other_decoded_states(self):
        merged = _merge_nodes_for_simulator(
            [
                {
                    'tree_type': 'hero',
                    'node_id': 117411,
                    'talent_id': 94814,
                    'spell_id': 444767,
                    'db2_subtree_id': 60,
                    'max_points': 1,
                    'parents': [],
                    'points': 0,
                    'selected': False,
                },
                {
                    'tree_type': 'hero',
                    'node_id': 117385,
                    'talent_id': 94788,
                    'spell_id': 444769,
                    'db2_subtree_id': 60,
                    'max_points': 1,
                    'parents': [117411],
                    'points': 0,
                    'selected': False,
                },
            ],
            decoded_states={
                'hero:117385': {
                    'points': 1,
                    'selected': True,
                    'purchased': True,
                },
            },
            active_hero_subtree=60,
        )

        self.assertEqual(merged[0]['points'], 1)
        self.assertTrue(merged[0]['selected'])
        self.assertFalse(merged[0]['purchased'])
        self.assertEqual(merged[1]['points'], 1)
        self.assertTrue(merged[1]['selected'])
        self.assertTrue(merged[1]['purchased'])

    def test_blank_reference_activates_hero_selector(self):
        nodes = [
            dict(tree_type='hero_anchor', node_id=123390, talent_id=99853, max_points=1,
                 is_choice_node=True, choice_options=[
                     dict(node_id=123390, talent_id=99853, db2_subtree_id=60),
                     dict(node_id=123393, talent_id=99853, db2_subtree_id=62)]),
            dict(tree_type='hero', node_id=117381, talent_id=94784, max_points=1, db2_subtree_id=62),
        ]
        protection = dict(tree_type='hero_anchor', node_id=123380, talent_id=99851, max_points=1,
                          is_choice_node=True, choice_options=[
                              dict(node_id=123380, talent_id=99851, db2_subtree_id=62),
                              dict(node_id=123381, talent_id=99851, db2_subtree_id=61)])
        nodes.append(protection)
        blank = TalentBuildCodeEncoder.encode_for_spec(71, nodes, [])
        self.assertTrue(blank)
        self.assertNotIn('hero_anchor:123390', TalentBuildCodeDecoder.decode_node_states(blank, nodes))
        picked = [dict(nodes[1], points=1)]
        for code in (
            TalentBuildCodeEncoder.encode_for_spec(71, nodes, picked),
            TalentBuildCodeEncoder.encode_node_states(blank, nodes, picked),
            TalentBuildCodeEncoder.encode_node_states(blank, nodes, picked, active_hero_subtree=62),
            TalentBuildCodeEncoder.encode_node_states(blank, nodes, picked + [
                dict(protection, points=1, choice_selection=0)]),
        ):
            states = TalentBuildCodeDecoder.decode_node_states(code, nodes)
            self.assertNotIn('hero_anchor:123380', states)
            self.assertEqual(states['hero_anchor:123390']['choice_selection'], 1)
            self.assertEqual(TalentBuildCodeEncoder.selected_hero_subtree(nodes, states, {60, 62}), 62)

    def test_encoder_preserves_hidden_hero_anchor_state_from_reference(self):
        decoder_nodes = [
            {
                'tree_type': 'hero_anchor',
                'node_id': 123390,
                'talent_id': 99853,
                'max_points': 1,
                'is_choice_node': True,
                'choice_options': [
                    {'node_id': 123390, 'talent_id': 99853, 'db2_subtree_id': 31},
                    {'node_id': 123393, 'talent_id': 99853, 'db2_subtree_id': 33},
                ],
            },
            {
                'tree_type': 'hero',
                'node_id': 117381,
                'talent_id': 94784,
                'max_points': 1,
            },
        ]
        reference_code = TalentBuildCodeEncoder.encode_node_states(
            self.DEATH_KNIGHT_REFERENCE_CODE,
            decoder_nodes,
            [
                {
                    'tree_type': 'hero_anchor',
                    'node_id': 123390,
                    'talent_id': 99853,
                    'points': 1,
                    'choice_selection': 1,
                },
                {
                    'tree_type': 'hero',
                    'node_id': 117381,
                    'talent_id': 94784,
                    'points': 1,
                },
            ],
        )

        encoded = TalentBuildCodeEncoder.encode_node_states(
            reference_code,
            decoder_nodes,
            [{
                'tree_type': 'hero',
                'node_id': 117381,
                'talent_id': 94784,
                'points': 1,
            }],
        )
        decoded = TalentBuildCodeDecoder.decode_node_states(encoded, decoder_nodes)

        self.assertEqual(decoded['hero_anchor:123390']['choice_selection'], 1)
        self.assertEqual(decoded['hero:117381']['points'], 1)

    def test_explicit_hero_anchor_apex_does_not_suppress_hidden_selector_inheritance(self):
        decoder_nodes = [
            {
                'tree_type': 'hero_anchor',
                'node_id': 123390,
                'talent_id': 99853,
                'max_points': 1,
                'is_choice_node': True,
                'choice_options': [
                    {'node_id': 123390, 'talent_id': 99853, 'db2_subtree_id': 31},
                    {'node_id': 123393, 'talent_id': 99853, 'db2_subtree_id': 33},
                ],
            },
            {
                'tree_type': 'hero_anchor',
                'node_id': 136987,
                'talent_id': 110407,
                'max_points': 4,
                'is_choice_node': False,
                'is_apex_talent': True,
                'apex_entries': [
                    {'node_id': 136987, 'talent_id': 110407, 'max_points': 1},
                    {'node_id': 136988, 'talent_id': 110407, 'max_points': 2},
                    {'node_id': 136989, 'talent_id': 110407, 'max_points': 1},
                ],
            },
            {
                'tree_type': 'hero',
                'node_id': 117381,
                'talent_id': 94784,
                'max_points': 1,
            },
        ]
        reference_code = TalentBuildCodeEncoder.encode_node_states(
            self.DEATH_KNIGHT_REFERENCE_CODE,
            decoder_nodes,
            [
                {
                    'tree_type': 'hero_anchor',
                    'node_id': 123390,
                    'talent_id': 99853,
                    'points': 1,
                    'choice_selection': 1,
                },
                {
                    'tree_type': 'hero_anchor',
                    'node_id': 136987,
                    'talent_id': 110407,
                    'points': 1,
                },
                {
                    'tree_type': 'hero',
                    'node_id': 117381,
                    'talent_id': 94784,
                    'points': 1,
                },
            ],
        )

        encoded = TalentBuildCodeEncoder.encode_node_states(
            reference_code,
            decoder_nodes,
            [
                {
                    'tree_type': 'hero_anchor',
                    'node_id': 136987,
                    'talent_id': 110407,
                    'points': 2,
                },
                {
                    'tree_type': 'hero',
                    'node_id': 117381,
                    'talent_id': 94784,
                    'points': 1,
                },
            ],
        )
        decoded = TalentBuildCodeDecoder.decode_node_states(encoded, decoder_nodes)

        self.assertEqual(decoded['hero_anchor:123390']['choice_selection'], 1)
        self.assertEqual(decoded['hero_anchor:136987']['points'], 2)
        self.assertFalse(decoded['hero_anchor:136987']['is_choice_node'])

    def test_encoder_preserves_selected_unpurchased_default_node(self):
        decoder_nodes = [
            {
                'tree_type': 'hero',
                'node_id': 117415,
                'talent_id': 94818,
                'spell_id': 436358,
                'max_points': 1,
            }
        ]
        build_code = TalentBuildCodeEncoder.encode_node_states(
            self.DEATH_KNIGHT_REFERENCE_CODE,
            decoder_nodes,
            [{
                'tree_type': 'hero',
                'node_id': 117415,
                'talent_id': 94818,
                'points': 1,
                'selected': True,
                'purchased': False,
            }],
        )

        decoded = TalentBuildCodeDecoder.decode_node_states(build_code, decoder_nodes)

        self.assertEqual(decoded['hero:117415']['points'], 1)
        self.assertTrue(decoded['hero:117415']['selected'])
        self.assertFalse(decoded['hero:117415']['purchased'])

    def test_decoder_does_not_sum_regular_choice_option_points(self):
        decoder_nodes = [
            {
                'tree_type': 'hero',
                'node_id': 117414,
                'talent_id': 94817,
                'spell_id': 123001,
                'max_points': 1,
                'is_choice_node': True,
                'choice_options': [
                    {'node_id': 117414, 'talent_id': 94817, 'spell_id': 123001, 'max_points': 1},
                    {'node_id': 117415, 'talent_id': 94817, 'spell_id': 123002, 'max_points': 1},
                ],
            }
        ]
        writer = _ImportBitWriter()
        writer.write(0, TalentBuildCodeDecoder.HEADER_VERSION_BITS)
        writer.write(0, TalentBuildCodeDecoder.SPEC_ID_BITS)
        for _ in range(16):
            writer.write(0, 8)
        writer.write(1, 1)  # selected
        writer.write(1, 1)  # purchased
        writer.write(0, 1)  # full rank, should mean max_points of the base node
        writer.write(1, 1)  # choice node
        writer.write(1, 2)  # second option
        build_code = writer.to_string()

        decoded = TalentBuildCodeDecoder.decode_node_states(build_code, decoder_nodes)

        self.assertEqual(decoded['hero:117414']['points'], 1)
        self.assertEqual(decoded['hero:117414']['choice_selection'], 1)

    def test_decoder_sums_apex_entry_point_pool(self):
        decoder_nodes = [
            {
                'tree_type': 'spec',
                'node_id': 137002,
                'talent_id': 110412,
                'spell_id': 1269310,
                'max_points': 1,
                'is_apex_talent': True,
                'choice_options': [
                    {'node_id': 137004, 'talent_id': 110412, 'spell_id': 1269308, 'max_points': 1},
                    {'node_id': 137003, 'talent_id': 110412, 'spell_id': 1269309, 'max_points': 2},
                    {'node_id': 137002, 'talent_id': 110412, 'spell_id': 1269310, 'max_points': 1},
                ],
            }
        ]
        build_code = TalentBuildCodeEncoder.encode_node_states(
            self.DEATH_KNIGHT_REFERENCE_CODE,
            decoder_nodes,
            [{'tree_type': 'spec', 'node_id': 137002, 'talent_id': 110412, 'points': 4}],
        )

        decoded = TalentBuildCodeDecoder.decode_node_states(build_code, decoder_nodes)

        self.assertEqual(decoded['spec:137002']['points'], 4)

    def test_encoder_does_not_treat_hero_selector_options_as_rank_pool(self):
        decoder_nodes = [{
            'tree_type': 'hero_anchor',
            'node_id': 170001,
            'talent_id': 120001,
            'max_points': 1,
            'is_choice_node': True,
            'choice_options': [
                {'node_id': 170001, 'talent_id': 120001, 'db2_subtree_id': 31, 'max_points': 1},
                {'node_id': 170002, 'talent_id': 120001, 'db2_subtree_id': 33, 'max_points': 1},
            ],
        }]

        build_code = TalentBuildCodeEncoder.encode_node_states(
            self.DEATH_KNIGHT_REFERENCE_CODE,
            decoder_nodes,
            [{
                'tree_type': 'hero_anchor',
                'talent_id': 120001,
                'points': 1,
                'choice_selection': 1,
            }],
        )

        self.assertTrue(build_code)
        stream = _ImportBitStream(build_code)
        stream.extract(TalentBuildCodeDecoder.HEADER_VERSION_BITS)
        stream.extract(TalentBuildCodeDecoder.SPEC_ID_BITS)
        for _ in range(16):
            stream.extract(8)
        self.assertEqual(stream.extract(1), 1)  # selected
        self.assertEqual(stream.extract(1), 1)  # purchased
        self.assertEqual(stream.extract(1), 0)  # full rank, not a 1/2 rank pool
        self.assertEqual(stream.extract(1), 1)  # choice marker
        self.assertEqual(stream.extract(2), 1)  # second hero subtree
        decoded = TalentBuildCodeDecoder.decode_node_states(build_code, decoder_nodes)
        self.assertEqual(decoded['hero_anchor:170001']['points'], 1)
        self.assertEqual(decoded['hero_anchor:170001']['choice_selection'], 1)

    def test_metadata_recognizes_apex_pool_even_when_ui_alias_is_hero_anchor(self):
        base_node = {
            'tree_type': 'hero_anchor',
            'talent_id': 110407,
            'node_id': 136987,
            'max_points': 1,
        }
        entries = [
            {'tree_type': 'hero_anchor', 'talent_id': 110407, 'node_id': 136987, 'max_points': 1},
            {'tree_type': 'hero_anchor', 'talent_id': 110407, 'node_id': 136988, 'max_points': 2},
            {'tree_type': 'hero_anchor', 'talent_id': 110407, 'node_id': 136989, 'max_points': 1},
        ]

        self.assertTrue(TalentMetadataProvider._is_apex_entry_group(base_node, entries))

    def test_decoder_sums_hero_anchor_apex_choice_options(self):
        decoder_nodes = [
            {
                'tree_type': 'hero_anchor',
                'node_id': 137002,
                'talent_id': 110412,
                'spell_id': 1269310,
                'max_points': 1,
                'db2_subtree_id': 61,
                'is_apex_talent': True,
                'choice_options': [
                    {'node_id': 137004, 'talent_id': 110412, 'spell_id': 1269308, 'max_points': 1},
                    {'node_id': 137003, 'talent_id': 110412, 'spell_id': 1269309, 'max_points': 2},
                    {'node_id': 137002, 'talent_id': 110412, 'spell_id': 1269310, 'max_points': 1},
                ],
            }
        ]
        build_code = TalentBuildCodeEncoder.encode_node_states(
            self.DEATH_KNIGHT_REFERENCE_CODE,
            decoder_nodes,
            [{'tree_type': 'hero_anchor', 'node_id': 137002, 'talent_id': 110412, 'points': 4}],
        )

        decoded = TalentBuildCodeDecoder.decode_node_states(build_code, decoder_nodes)

        self.assertEqual(decoded['hero_anchor:137002']['points'], 4)

    def test_encoder_preserves_partial_rank_for_hero_anchor_pool(self):
        decoder_nodes = [{
            'tree_type': 'hero_anchor',
            'node_id': 137002,
            'talent_id': 110412,
            'spell_id': 1269310,
            'max_points': 1,
            'is_apex_talent': True,
            'choice_options': [
                {'node_id': 137004, 'talent_id': 110412, 'spell_id': 1269308, 'max_points': 1},
                {'node_id': 137003, 'talent_id': 110412, 'spell_id': 1269309, 'max_points': 2},
                {'node_id': 137002, 'talent_id': 110412, 'spell_id': 1269310, 'max_points': 1},
            ],
        }]

        build_code = TalentBuildCodeEncoder.encode_node_states(
            self.DEATH_KNIGHT_REFERENCE_CODE,
            decoder_nodes,
            [{'tree_type': 'hero_anchor', 'talent_id': 110412, 'points': 1}],
        )

        self.assertTrue(build_code)
        decoded = TalentBuildCodeDecoder.decode_node_states(build_code, decoder_nodes)
        self.assertEqual(decoded['hero_anchor:137002']['points'], 1)

    def test_simulator_maps_decoder_apex_state_to_visible_spec_node_by_alias(self):
        full_nodes = [{
            'tree_type': 'spec',
            'node_id': 136987,
            'talent_id': 110407,
            'spell_id': 1269307,
            'max_points': 4,
            'is_apex_talent': True,
        }]
        decoder_nodes = [{
            'tree_type': 'hero_anchor',
            'node_id': 136987,
            'talent_id': 110407,
            'spell_id': 1269307,
            'max_points': 4,
            'is_apex_talent': True,
        }]
        decoded_states = {
            'hero_anchor:136987': {'selected': True, 'purchased': True, 'points': 4},
        }

        mapped = _map_decoded_states_to_full_nodes(full_nodes, decoder_nodes, decoded_states)

        self.assertEqual(mapped['spec:136987']['points'], 4)

    def test_encoder_round_trip_preserves_visible_spec_apex_choice_and_hidden_granted_node(self):
        decoder_nodes = [
            {
                'tree_type': 'class',
                'node_id': 1001,
                'talent_id': 1001,
                'spell_id': 2001,
                'max_points': 1,
                'is_choice_node': True,
                'choice_options': [
                    {'talent_id': 1001, 'spell_id': 2001},
                    {'talent_id': 1001, 'spell_id': 2002},
                ],
            },
            {
                'tree_type': 'hero',
                'node_id': 3001,
                'talent_id': 3001,
                'spell_id': 4001,
                'max_points': 1,
            },
            {
                'tree_type': 'hero_anchor',
                'node_id': 136915,
                'talent_id': 110353,
                'spell_id': 1264351,
                'max_points': 1,
                'is_apex_talent': True,
                'apex_entries': [
                    {'node_id': 136915, 'talent_id': 110353, 'spell_id': 1264351, 'max_points': 1},
                    {'node_id': 136916, 'talent_id': 110353, 'spell_id': 1264405, 'max_points': 2},
                    {'node_id': 136917, 'talent_id': 110353, 'spell_id': 1264506, 'max_points': 1},
                ],
            },
        ]
        original_code = TalentBuildCodeEncoder.encode_node_states(
            self.DEATH_KNIGHT_REFERENCE_CODE,
            decoder_nodes,
            [
                {'tree_type': 'class', 'node_id': 1001, 'talent_id': 1001, 'points': 1, 'choice_selection': 1},
                {'tree_type': 'hero', 'node_id': 3001, 'talent_id': 3001, 'points': 1, 'purchased': False},
                {'tree_type': 'hero_anchor', 'node_id': 136915, 'talent_id': 110353, 'points': 4},
            ],
        )
        visible_nodes = [
            {'tree_type': 'class', 'node_id': 1001, 'talent_id': 1001, 'points': 1, 'choice_selection': 1},
            # The simulator renders this canonical TraitNode in the spec tree.
            {'tree_type': 'spec', 'node_id': 136915, 'talent_id': 110353, 'points': 4},
        ]

        exported_code = TalentBuildCodeEncoder.encode_node_states(
            original_code,
            decoder_nodes,
            visible_nodes,
        )

        self.assertTrue(exported_code)
        self.assertEqual(exported_code, original_code)
        self.assertEqual(
            TalentBuildCodeDecoder.decode_node_states(exported_code, decoder_nodes),
            TalentBuildCodeDecoder.decode_node_states(original_code, decoder_nodes),
        )

    def test_encoder_does_not_cross_map_colliding_ids_between_tree_buckets(self):
        decoder_nodes = [
            {
                'tree_type': 'hero_anchor',
                'node_id': 136915,
                'talent_id': 110353,
                'max_points': 4,
                'is_apex_talent': True,
            },
            {
                'tree_type': 'hero_anchor',
                'node_id': 136916,
                'talent_id': 110354,
                'max_points': 1,
                'is_apex_talent': True,
            },
        ]

        # node_id and talent_id point at different canonical candidates. The
        # old unconstrained identity aliases silently chose the first match.
        lookup = TalentBuildCodeEncoder._build_selected_lookup(
            [{'tree_type': 'spec', 'node_id': 136915, 'talent_id': 110354, 'points': 1}],
            decoder_nodes,
        )

        self.assertEqual(lookup, {})

    def test_explicit_zero_points_prevents_unpurchased_reference_backfill(self):
        decoder_nodes = [{
            'tree_type': 'hero',
            'node_id': 117415,
            'talent_id': 94818,
            'max_points': 1,
        }]
        reference_code = TalentBuildCodeEncoder.encode_node_states(
            self.DEATH_KNIGHT_REFERENCE_CODE,
            decoder_nodes,
            [{
                'tree_type': 'hero',
                'node_id': 117415,
                'talent_id': 94818,
                'points': 1,
                'purchased': False,
            }],
        )

        encoded = TalentBuildCodeEncoder.encode_node_states(
            reference_code,
            decoder_nodes,
            [{'tree_type': 'hero', 'node_id': 117415, 'talent_id': 94818, 'points': 0}],
        )

        self.assertTrue(encoded)
        self.assertNotIn(
            'hero:117415',
            TalentBuildCodeDecoder.decode_node_states(encoded, decoder_nodes),
        )

    def test_decoder_node_list_keeps_every_trait_node_even_when_entry_name_is_content_noise(self):
        # Import strings allocate one bit position for every TraitNode in the
        # canonical tree. A misleading TraitNodeEntry name must not remove the
        # TraitNode itself, otherwise all later nodes shift during decoding.
        self.assertTrue(TalentMetadataProvider._include_in_decoder_node_list({
            'tree_type': 'hero_anchor',
            'talent_id': 99851,
            'node_id': 123388,
            'name': 'Plant Scallions',
            'db2_subtree_id': 0,
        }))
        self.assertTrue(TalentMetadataProvider._include_in_decoder_node_list({
            'tree_type': 'hero_anchor',
            'talent_id': 101235,
            'node_id': 125051,
            'name': '天神御师',
            'db2_subtree_id': 64,
        }))
        self.assertTrue(TalentMetadataProvider._include_in_decoder_node_list({
            'tree_type': 'spec',
            'talent_id': 110412,
            'node_id': 137002,
            'name': '怒火狂战',
            'db2_subtree_id': 0,
        }))

    def test_decoder_node_list_restores_zero_rank_trait_node_from_exact_dump(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'TraitNode.csv').write_text(
                'ID,TraitTreeID,PosX,PosY,Type,Flags,TraitSubTreeID\n'
                '100,872,0,0,0,0,0\n'
                '150,872,0,0,0,0,0\n'
                '200,872,0,0,0,0,0\n'
                '999,999,0,0,0,0,0\n',
                encoding='utf-8',
            )
            nodes = [
                {'talent_id': 100, 'node_id': 1100, 'db2_tree_id': 872, 'tree_type': 'class'},
                {'talent_id': 200, 'node_id': 1200, 'db2_tree_id': 872, 'tree_type': 'spec'},
            ]

            augmented = TalentMetadataProvider._augment_decoder_nodes_from_dump(nodes, str(root))

            self.assertEqual([node['talent_id'] for node in augmented], [100, 150, 200])
            placeholder = augmented[1]
            self.assertTrue(placeholder['decoder_placeholder'])
            self.assertEqual(placeholder['db2_tree_id'], 872)
            self.assertEqual(placeholder['max_points'], 1)

    def test_choice_encoding_preserves_imported_bit_shape_across_db2_changes(self):
        old_choice_state = {
            'is_choice_node': True,
            'choice_selection': 1,
        }
        current_single_entry_node = {
            'is_choice_node': False,
            'choice_options': [],
        }
        self.assertEqual(
            _resolve_choice_selection(current_single_entry_node, old_choice_state),
            1,
        )

        old_single_entry_state = {
            'is_choice_node': False,
            'choice_selection': 0,
        }
        current_choice_node = {
            'is_choice_node': True,
            'choice_options': [{'spell_id': 1}, {'spell_id': 2}],
        }
        self.assertIsNone(
            _resolve_choice_selection(current_choice_node, old_single_entry_state),
        )

    def test_unselected_choice_option_click_selects_the_option_immediately(self):
        script = (
            Path(__file__).resolve().parents[2]
            / 'static/portal/js/talent_simulator.js'
        ).read_text(encoding='utf-8')
        start = script.index('    function chooseOption(node, index) {')
        end = script.index('\n    function treeLabel(', start)
        choose_option = script[start:end]

        self.assertIn(
            "if (!wasSelected) {\n            selectNode(node, 1);\n            return;\n        }",
            choose_option,
        )
        self.assertNotIn('左键点亮后才计入 build', choose_option)

    def test_talent_build_code_output_has_stable_dimensions_while_reencoding(self):
        stylesheet = (
            Path(__file__).resolve().parents[2]
            / 'static/portal/css/talent_simulator.css'
        ).read_text(encoding='utf-8')
        start = stylesheet.index('.talent-code-output code {')
        end = stylesheet.index('}', start)
        code_output_rule = stylesheet[start:end]

        self.assertIn('inline-size: 100%;', code_output_rule)
        self.assertIn('height: 72px;', code_output_rule)
        self.assertNotIn('min-height:', code_output_rule)
        self.assertIn('overflow: auto;', code_output_rule)

    def test_frontend_trusts_backend_granted_state_instead_of_guessing_all_root_nodes(self):
        script = (
            Path(__file__).resolve().parents[2]
            / 'static/portal/js/talent_simulator.js'
        ).read_text(encoding='utf-8')

        self.assertNotIn("flags === 8 && parents.length === 0", script)
        self.assertIn("if (node.purchased === undefined) node.purchased = true", script)
        self.assertIn("is_choice_node: node.is_choice_node === true", script)


    def test_simulator_merge_preserves_imported_choice_shape_for_render_payload(self):
        full_nodes = [
            {
                'tree_type': 'spec',
                'node_id': 100,
                'talent_id': 100,
                'points': 0,
                'is_choice_node': True,
                'choice_options': [{'spell_id': 1}, {'spell_id': 2}],
            },
            {
                'tree_type': 'spec',
                'node_id': 200,
                'talent_id': 200,
                'points': 0,
                'is_choice_node': False,
                'choice_options': [],
            },
        ]
        decoded_states = {
            'spec:100': {
                'selected': True,
                'purchased': True,
                'points': 1,
                'is_choice_node': False,
                'choice_selection': 0,
            },
            'spec:200': {
                'selected': True,
                'purchased': True,
                'points': 1,
                'is_choice_node': True,
                'choice_selection': 1,
            },
        }

        merged = _merge_nodes_for_simulator(full_nodes, decoded_states=decoded_states)

        self.assertIs(merged[0]['is_choice_node'], False)
        self.assertEqual(merged[0]['choice_selection'], 0)
        self.assertIs(merged[1]['is_choice_node'], True)
        self.assertEqual(merged[1]['choice_selection'], 1)

    def test_simulator_merge_applies_imported_choice_option_display(self):
        merged = _merge_nodes_for_simulator(
            self.FULL_NODES,
            decoded_states={'class:96203': {'selected': True, 'points': 1, 'choice_selection': 1}},
        )
        choice_node = next(node for node in merged if node.get('node_id') == 96203)

        self.assertEqual(choice_node['choice_selection'], 1)
        self.assertEqual(choice_node['name'], '幻影步')
        self.assertEqual(choice_node['display_spell_id'], 212552)
        self.assertEqual(choice_node['points'], 1)

    def test_simulator_merge_hides_hero_nodes_until_subtree_selected(self):
        full_nodes = [
            {'tree_type': 'class', 'node_id': 1001, 'talent_id': 1001, 'spell_id': 2001},
            {'tree_type': 'hero', 'node_id': 3001, 'talent_id': 3001, 'spell_id': 4001, 'db2_subtree_id': 11},
            {'tree_type': 'hero', 'node_id': 3002, 'talent_id': 3002, 'spell_id': 4002, 'db2_subtree_id': 22},
            {'tree_type': 'spec', 'node_id': 5001, 'talent_id': 5001, 'spell_id': 6001},
        ]

        merged_without_choice = _merge_nodes_for_simulator(full_nodes, active_hero_subtree=0)
        merged_with_choice = _merge_nodes_for_simulator(full_nodes, active_hero_subtree=22)

        self.assertEqual([node['tree_type'] for node in merged_without_choice], ['class', 'spec'])
        self.assertEqual(
            [(node['tree_type'], node['node_id']) for node in merged_with_choice],
            [('class', 1001), ('hero', 3002), ('spec', 5001)],
        )

    def test_structured_entry_preserves_db2_order_and_isolates_same_slot_alias(self):
        first = dict(node_id=80, talent_id=10, spell_id=123, name='第一项', icon='first')
        second = dict(node_id=70, talent_id=10, spell_id=456, display_spell_id=456, name='第二项', icon='second')
        choice = dict(first, tree_type='class', row=3, column=4, parents=[5],
                      is_choice_node=True, choice_options=[first, second])
        alias = dict(choice, node_id=60, talent_id=9, parents=[4], choice_options=[],
                     is_choice_node=False, node_aliases=[60, 70, 80])
        decoded = [alias, choice]
        selected = [dict(second, tree_type='class', points=1)]
        code = TalentBuildCodeEncoder.encode_for_spec(72, decoded, selected)
        states = TalentBuildCodeDecoder.decode_node_states(code, decoded, strict=True)
        self.assertEqual(states['class:80']['choice_selection'], 1)
        self.assertEqual(TalentBuildCodeDecoder.decode_node_states(code + 'A', decoded, strict=True), {})
        merged = TalentBuildCodeService._merge_full_tree_nodes(
            [alias, dict(choice, choice_options=[second, first])], [dict(alias, points=1)],
            decoded_states=states, has_build_code=True, decoder_nodes=decoded,
        )
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]['node_aliases'], [60, 70, 80])
        self.assertEqual(merged[0]['parents'], [4, 5])
        self.assertEqual((merged[0]['name'], merged[0]['icon'], merged[0]['display_spell_id']),
                         ('第二项', 'second', 456))
        self.assertEqual(TalentBuildCodeEncoder.encode_node_states(code, decoded, merged), code)
        self.assertEqual(choice['name'], '第一项')

    def test_multiple_options_use_exact_entry_without_guessing_by_shared_trait_or_name(self):
        options = [dict(node_id=entry, talent_id=10, spell_id=entry + 100, name='同名')
                   for entry in (80, 70, 60)]
        node = dict(tree_type='spec', node_id=80, talent_id=10, is_choice_node=True,
                    choice_options=options, points=1, name='同名')
        self.assertIsNone(_resolve_choice_selection(node, {'talent_id': 10}))
        self.assertIsNone(_merge_nodes_for_simulator([node])[0]['choice_selection'])
        code = TalentBuildCodeEncoder.encode_for_spec(72, [node], [dict(options[2], tree_type='spec', points=1)])
        states = TalentBuildCodeDecoder.decode_node_states(code, [node], strict=True)
        self.assertEqual(states['spec:80']['choice_selection'], 2)
        self.assertEqual(_merge_nodes_for_simulator([node], states)[0]['spell_id'], 160)

    def test_complete_profile_code_takes_priority_over_different_structured_loadout(self):
        nodes = [dict(tree_type='class', node_id=i, talent_id=i + 10, spell_id=i + 20)
                 for i in range(1, 11)]
        code = TalentBuildCodeEncoder.encode_for_spec(72, nodes, [dict(n, points=1) for n in nodes[:5]])
        states = TalentBuildCodeDecoder.decode_node_states(code, nodes)
        old = [dict(n, points=1) for n in nodes[5:]]
        choose = TalentBuildCodeService._prefer_structured_nodes_when_build_code_looks_stale
        self.assertEqual(choose(states, old, nodes, 'Warrior', 'Fury', code), states)
        self.assertIn('class:10', choose(states, old, nodes, 'Warrior', 'Fury', code + 'A'))

    def test_hidden_selector_controls_multi_tree_import_and_switch(self):
        selector = dict(tree_type='hero_anchor', node_id=10, talent_id=11, is_choice_node=True,
                        choice_options=[dict(node_id=10, db2_subtree_id=62), dict(node_id=12, db2_subtree_id=60)])
        left = dict(tree_type='hero', node_id=13, talent_id=14, db2_subtree_id=62, points=1)
        right = dict(tree_type='hero', node_id=15, talent_id=16, db2_subtree_id=60, points=1)
        nodes = [selector, left, right]
        code = TalentBuildCodeEncoder.encode_node_states(self.ARMS_REFERENCE_CODE, nodes, [
            dict(selector, choice_selection=1, points=1), left, right,
        ])
        states = TalentBuildCodeDecoder.decode_node_states(code, nodes)
        self.assertEqual(TalentBuildCodeEncoder.selected_hero_subtree(nodes, states, [62, 60]), 60)
        self.assertEqual(TalentBuildCodeEncoder.encode_node_states(
            code, nodes, [right], active_hero_subtree=60), code)
        switched = TalentBuildCodeEncoder.encode_node_states(code, nodes, [left], active_hero_subtree=62)
        states = TalentBuildCodeDecoder.decode_node_states(switched, nodes)
        self.assertEqual(states['hero_anchor:10']['choice_selection'], 0)
        self.assertNotIn('hero:15', states)

    def test_encoder_maps_entry_and_spell_aliases_to_decoder_nodes(self):
        decoder_nodes = [
            {'tree_type': 'spec', 'node_id': 76042, 'talent_id': 76042, 'spell_id': 108199, 'max_points': 1,
             'is_choice_node': True, 'choice_options': [
                 {'talent_id': 76042, 'spell_id': 108199, 'display_spell_id': 108199},
                 {'talent_id': 136213, 'spell_id': 1263569, 'display_spell_id': 1263569},
             ]},
        ]
        selected_nodes = [
            {'tree_type': 'spec', 'node_id': 136213, 'talent_id': 136213, 'spell_id': 1263569, 'points': 1},
        ]

        lookup = TalentBuildCodeEncoder._build_selected_lookup(selected_nodes, decoder_nodes)

        self.assertIn('spec:76042', lookup)
        self.assertEqual(lookup['spec:76042']['points'], 1)
        self.assertEqual(lookup['spec:76042']['choice_selection'], 1)

    def test_build_full_payload_falls_back_to_structured_talents_when_build_code_loses_hero(self):
        decoder_nodes = [
            {'tree_type': 'class', 'node_id': 1001, 'talent_id': 1001, 'spell_id': 2001, 'max_points': 1},
            {'tree_type': 'hero', 'node_id': 3001, 'talent_id': 3001, 'spell_id': 4001, 'db2_subtree_id': 11, 'max_points': 1},
            {'tree_type': 'spec', 'node_id': 5001, 'talent_id': 5001, 'spell_id': 6001, 'max_points': 1},
        ]
        selected_nodes = [
            {'tree_type': 'class', 'node_id': 1001, 'talent_id': 1001, 'points': 1},
            {'tree_type': 'hero', 'node_id': 3001, 'talent_id': 3001, 'points': 1},
            {'tree_type': 'spec', 'node_id': 5001, 'talent_id': 5001, 'points': 1},
        ]
        stale_decoded = {'class:1001': {'selected': True, 'points': 1}}

        merged_states = TalentBuildCodeService._prefer_structured_nodes_when_build_code_looks_stale(
            stale_decoded,
            selected_nodes,
            decoder_nodes,
            class_name='DeathKnight',
            spec_name='Blood',
        )

        self.assertEqual(merged_states['class:1001']['points'], 1)
        self.assertEqual(merged_states['hero:3001']['points'], 1)
        self.assertEqual(merged_states['spec:5001']['points'], 1)

    def test_render_model_marks_bottom_multi_entry_node_as_apex_pool(self):
        render_model = build_talent_render_model(
            [
                {'tree_type': 'spec', 'node_id': 5001, 'talent_id': 5001, 'spell_id': 6001, 'name': '普通专精', 'row': 6000, 'column': 10200, 'max_points': 1, 'points': 1},
                {
                    'tree_type': 'spec', 'node_id': 5101, 'talent_id': 9001, 'spell_id': 6101,
                    'name': '顶峰节点', 'row': 7800, 'column': 12600, 'max_points': 1, 'points': 0,
                    'choice_options': [
                        {'tree_type': 'spec', 'node_id': 5101, 'talent_id': 9001, 'spell_id': 6101, 'name': '顶峰一', 'row': 7800, 'column': 12600, 'max_points': 1, 'points': 0},
                        {'tree_type': 'spec', 'node_id': 5102, 'talent_id': 9001, 'spell_id': 6102, 'name': '顶峰二', 'row': 7800, 'column': 12600, 'max_points': 2, 'points': 0},
                        {'tree_type': 'spec', 'node_id': 5103, 'talent_id': 9001, 'spell_id': 6103, 'name': '顶峰三', 'row': 7800, 'column': 12600, 'max_points': 1, 'points': 0},
                    ],
                },
            ],
            class_name='DeathKnight',
            spec_name='Blood',
            metadata_provider=type('Provider', (), {'merge_into_node': lambda self, node, class_name='', spec_name='': dict(node)})(),
        ).to_dict()

        spec_tree = next(tree for tree in render_model['trees'] if tree['tree_type'] == 'spec')
        apex_nodes = [node for node in spec_tree['nodes'] if node.get('is_apex_talent')]
        normal_nodes = [node for node in spec_tree['nodes'] if not node.get('is_apex_talent')]

        self.assertEqual([node['node_id'] for node in apex_nodes], [5101])
        self.assertEqual(apex_nodes[0]['point_pool'], 'apex')
        self.assertEqual(normal_nodes[0]['point_pool'], 'spec')
        self.assertEqual(spec_tree['point_pools']['apex']['max_points'], 4)
        self.assertEqual(spec_tree['point_pools']['apex']['points'], 0)
        self.assertEqual(spec_tree['point_pools']['spec']['points'], 1)

    def test_raiderio_loadout_preserves_apex_rank_when_build_code_omits_it(self):
        loadout = {
            'loadout_text': 'CgEAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgGDDjZ2WmZmZmxMmZMjZmZWmZGjxsMmZGAAIMwGssZ0YGQmNMjFAzgxAgZGADzMzMMYA',
            'loadout': [
                {
                    'node': {
                        'id': 110412,
                        'type': 1,
                        'entries': [
                            {'id': 137004, 'type': 13, 'maxRanks': 1, 'spell': {'id': 1269308, 'name': 'Rampaging Berserker', 'icon': 'inv12_apextalent_warrior_rampagingberserker2'}},
                            {'id': 137003, 'type': 13, 'maxRanks': 2, 'spell': {'id': 1269309, 'name': 'Rampaging Berserker', 'icon': 'inv12_apextalent_warrior_rampagingberserker2'}},
                            {'id': 137002, 'type': 13, 'maxRanks': 1, 'spell': {'id': 1269310, 'name': 'Rampaging Berserker', 'icon': 'inv12_apextalent_warrior_rampagingberserker2'}},
                        ],
                        'posX': 12000,
                        'posY': 7050,
                        'row': 0,
                        'col': 14,
                    },
                    'entryIndex': 2,
                    'rank': 4,
                },
            ],
        }

        parsed = SpecDetailPlayerMonitor._parse_rio_talent_loadout_nodes(loadout['loadout'])
        self.assertEqual(parsed[0]['node_id'], 137002)
        self.assertEqual(parsed[0]['talent_id'], 110412)
        self.assertEqual(parsed[0]['points'], 4)
        self.assertEqual(parsed[0]['max_points'], 4)

        decoder_nodes = [
            {
                'tree_type': 'spec',
                'node_id': 137002,
                'talent_id': 110412,
                'spell_id': 1269310,
                'display_spell_id': 1269310,
                'name': 'Rampaging Berserker',
                'row': 7050,
                'column': 12000,
                'max_points': 4,
                'choice_options': [
                    {'node_id': 137004, 'talent_id': 110412, 'spell_id': 1269308, 'max_points': 1},
                    {'node_id': 137003, 'talent_id': 110412, 'spell_id': 1269309, 'max_points': 2},
                    {'node_id': 137002, 'talent_id': 110412, 'spell_id': 1269310, 'max_points': 1},
                ],
            },
        ]
        decoded_states = {}
        merged_states = TalentBuildCodeService._prefer_structured_nodes_when_build_code_looks_stale(
            decoded_states,
            parsed,
            decoder_nodes,
            class_name='Warrior',
            spec_name='Fury',
        )
        merged_nodes = TalentBuildCodeService._merge_full_tree_nodes(
            decoder_nodes,
            parsed,
            decoded_states=merged_states,
            has_build_code=True,
        )
        render_model = build_talent_render_model(
            merged_nodes,
            class_name='Warrior',
            spec_name='Fury',
            metadata_provider=type('Provider', (), {'merge_into_node': lambda self, node, class_name='', spec_name='': dict(node)})(),
        ).to_dict()
        spec_tree = next(tree for tree in render_model['trees'] if tree['tree_type'] == 'spec')
        apex_node = next(node for node in spec_tree['nodes'] if node.get('talent_id') == 110412)

        self.assertTrue(apex_node['selected'])
        self.assertEqual(apex_node['points'], 4)
        self.assertEqual(apex_node['max_points'], 4)
        self.assertEqual(spec_tree['point_pools']['apex']['points'], 4)
        self.assertEqual(spec_tree['point_pools']['apex']['max_points'], 4)

    @patch('botend.wow.talents.service.TalentMetadataProvider')
    def test_build_api_view_keeps_profile_build_code_when_structured_nodes_lack_apex(self, mock_provider_cls):
        stale_structured_nodes = [
            {'tree_type': 'class', 'node_id': 112182, 'talent_id': 112182, 'spell_id': 386196, 'name': '狂暴姿态', 'points': 1, 'max_points': 1},
            {'tree_type': 'spec', 'node_id': 112292, 'talent_id': 112292, 'spell_id': 383295, 'name': '熟能生巧', 'points': 2, 'max_points': 2},
        ]

        apex_render_node = {
            'tree_type': 'spec',
            'node_id': 137002,
            'talent_id': 110412,
            'spell_id': 1269310,
            'display_spell_id': 1269310,
            'name': 'Rampaging Berserker',
            'row': 10000,
            'column': 12000,
            'max_points': 4,
            'is_apex_talent': True,
            'point_pool': 'apex',
            'apex_entries': [
                {'node_id': 137004, 'talent_id': 110412, 'spell_id': 1269308, 'max_points': 1},
                {'node_id': 137003, 'talent_id': 110412, 'spell_id': 1269309, 'max_points': 2},
                {'node_id': 137002, 'talent_id': 110412, 'spell_id': 1269310, 'max_points': 1},
            ],
        }
        apex_decoder_node = dict(apex_render_node, tree_type='hero_anchor', max_points=1)
        apex_decoder_node['choice_options'] = list(apex_render_node['apex_entries'])
        build_code = TalentBuildCodeEncoder.encode_node_states(
            self.DEATH_KNIGHT_REFERENCE_CODE,
            [apex_decoder_node],
            [{'tree_type': 'hero_anchor', 'node_id': 137002, 'talent_id': 110412, 'points': 4}],
        )
        mock_provider_cls.return_value.get_full_tree_nodes.return_value = [apex_render_node]
        mock_provider_cls.return_value.get_decoder_node_list.return_value = [apex_decoder_node]
        mock_provider_cls.return_value.merge_into_node.side_effect = (
            lambda node, class_name='', spec_name='': dict(node)
        )

        payload = TalentBuildCodeService.build_full_payload(
            class_name='Warrior',
            spec_name='Fury',
            talent_build_code=build_code,
            talents_json=stale_structured_nodes,
        )

        self.assertEqual(payload[0]['talent_code'], build_code)
        apex_node = next(node for node in payload if node.get('talent_id') == 110412)
        self.assertTrue(apex_node['selected'])
        self.assertEqual(apex_node['points'], 4)
        self.assertEqual(apex_node['max_points'], 4)

    def test_prefers_structured_nodes_when_build_code_decodes_wrong_nodes_with_similar_total(self):
        decoder_nodes = [
            {'tree_type': 'class', 'node_id': 1001, 'talent_id': 1001, 'spell_id': 2001, 'max_points': 1},
            {'tree_type': 'class', 'node_id': 1002, 'talent_id': 1002, 'spell_id': 2002, 'max_points': 1},
            {'tree_type': 'spec', 'node_id': 5001, 'talent_id': 5001, 'spell_id': 6001, 'max_points': 1},
            {'tree_type': 'spec', 'node_id': 5002, 'talent_id': 5002, 'spell_id': 6002, 'max_points': 1},
            {'tree_type': 'spec', 'node_id': 5003, 'talent_id': 5003, 'spell_id': 6003, 'max_points': 1},
            {'tree_type': 'spec', 'node_id': 5004, 'talent_id': 5004, 'spell_id': 6004, 'max_points': 1},
            {'tree_type': 'spec', 'node_id': 5005, 'talent_id': 5005, 'spell_id': 6005, 'max_points': 1},
            {'tree_type': 'spec', 'node_id': 5006, 'talent_id': 5006, 'spell_id': 6006, 'max_points': 1},
            {'tree_type': 'spec', 'node_id': 5007, 'talent_id': 5007, 'spell_id': 6007, 'max_points': 1},
            {'tree_type': 'spec', 'node_id': 5008, 'talent_id': 5008, 'spell_id': 6008, 'max_points': 1},
        ]
        structured_nodes = [
            {'tree_type': 'class', 'node_id': 1001, 'talent_id': 1001, 'spell_id': 2001, 'points': 1},
            {'tree_type': 'class', 'node_id': 1002, 'talent_id': 1002, 'spell_id': 2002, 'points': 1},
            {'tree_type': 'spec', 'node_id': 5001, 'talent_id': 5001, 'spell_id': 6001, 'points': 1},
            {'tree_type': 'spec', 'node_id': 5002, 'talent_id': 5002, 'spell_id': 6002, 'points': 1},
            {'tree_type': 'spec', 'node_id': 5003, 'talent_id': 5003, 'spell_id': 6003, 'points': 1},
            {'tree_type': 'spec', 'node_id': 5004, 'talent_id': 5004, 'spell_id': 6004, 'points': 1},
            {'tree_type': 'spec', 'node_id': 5005, 'talent_id': 5005, 'spell_id': 6005, 'points': 1},
            {'tree_type': 'spec', 'node_id': 5006, 'talent_id': 5006, 'spell_id': 6006, 'points': 1},
            {'tree_type': 'spec', 'node_id': 5007, 'talent_id': 5007, 'spell_id': 6007, 'points': 1},
            {'tree_type': 'spec', 'node_id': 5008, 'talent_id': 5008, 'spell_id': 6008, 'points': 1},
        ]
        misaligned_decoded_states = {
            'class:1001': {'selected': True, 'points': 1},
            'class:1002': {'selected': True, 'points': 1},
            'spec:5001': {'selected': True, 'points': 1},
            'spec:5002': {'selected': True, 'points': 1},
            'spec:5003': {'selected': True, 'points': 1},
            # Same total as the structured payload, but the remaining points are
            # shifted into nodes not present in the structured/current render tree.
            'spec:9001': {'selected': True, 'points': 1},
            'spec:9002': {'selected': True, 'points': 1},
            'spec:9003': {'selected': True, 'points': 1},
            'spec:9004': {'selected': True, 'points': 1},
            'spec:9005': {'selected': True, 'points': 1},
        }

        merged_states = TalentBuildCodeService._prefer_structured_nodes_when_build_code_looks_stale(
            misaligned_decoded_states,
            structured_nodes,
            decoder_nodes,
            class_name='Warrior',
            spec_name='Fury',
        )

        self.assertEqual(sum(state['points'] for state in merged_states.values()), 10)
        self.assertIn('spec:5008', merged_states)
        self.assertNotIn('spec:9005', merged_states)

    def test_merge_preserves_imported_choice_bit_shape_over_current_db2_shape(self):
        full_nodes = [
            {'tree_type': 'spec', 'node_id': 100, 'talent_id': 100, 'points': 0, 'is_choice_node': True},
            {'tree_type': 'spec', 'node_id': 200, 'talent_id': 200, 'points': 0, 'is_choice_node': False},
        ]
        decoded_states = {
            'spec:100': {
                'selected': True,
                'purchased': True,
                'points': 1,
                'is_choice_node': False,
                'choice_selection': 0,
            },
            'spec:200': {
                'selected': True,
                'purchased': True,
                'points': 1,
                'is_choice_node': True,
                'choice_selection': 1,
            },
        }

        merged = TalentBuildCodeService._merge_full_tree_nodes(
            full_nodes,
            [],
            decoded_states=decoded_states,
            has_build_code=True,
            decoder_nodes=full_nodes,
        )

        self.assertIs(merged[0]['is_choice_node'], False)
        self.assertEqual(merged[0]['choice_selection'], 0)
        self.assertIs(merged[1]['is_choice_node'], True)
        self.assertEqual(merged[1]['choice_selection'], 1)

    def test_merge_maps_structured_choice_option_state_to_render_choice_node(self):
        full_nodes = [
            {
                'tree_type': 'spec',
                'node_id': 112284,
                'talent_id': 90415,
                'spell_id': 227847,
                'display_spell_id': 227847,
                'name': '剑刃风暴',
                'max_points': 1,
                'choice_options': [
                    {'node_id': 112284, 'talent_id': 90415, 'spell_id': 227847, 'display_spell_id': 227847, 'name': '剑刃风暴'},
                    {'node_id': 112285, 'talent_id': 90415, 'spell_id': 107574, 'display_spell_id': 107574, 'name': '天神下凡'},
                ],
            },
        ]
        structured_nodes = [
            {
                'tree_type': 'spec',
                'node_id': 112285,
                'talent_id': 112285,
                'spell_id': 107574,
                'display_spell_id': 107574,
                'name': '天神下凡',
                'points': 1,
                'max_points': 1,
            },
        ]
        structured_states = {
            'spec:112285': {
                'selected': True,
                'points': 1,
                'is_choice_node': False,
                'choice_selection': 0,
            },
        }

        merged = TalentBuildCodeService._merge_full_tree_nodes(
            full_nodes,
            structured_nodes,
            decoded_states=structured_states,
            has_build_code=True,
            decoder_nodes=full_nodes,
        )

        self.assertEqual(merged[0]['points'], 1)
        self.assertTrue(merged[0]['selected'])
        self.assertEqual(merged[0]['name'], '天神下凡')
        self.assertEqual(merged[0]['spell_id'], 107574)

    def test_prefer_structured_when_build_code_loses_some_hero_points(self):
        structured_nodes = [
            {'tree_type': 'hero', 'node_id': 117400, 'talent_id': 117400, 'spell_id': 434969, 'name': '闪电打击', 'points': 1},
            {'tree_type': 'hero', 'node_id': 136070, 'talent_id': 136070, 'spell_id': 275336, 'name': '狂雷奔涌', 'points': 1},
            {'tree_type': 'hero', 'node_id': 136069, 'talent_id': 136069, 'spell_id': 1270723, 'name': '导电', 'points': 1},
            {'tree_type': 'hero', 'node_id': 136068, 'talent_id': 136068, 'spell_id': 1270724, 'name': '电容', 'points': 1},
        ]
        decoder_nodes = [
            {'tree_type': 'hero', 'node_id': 117400, 'talent_id': 94803, 'spell_id': 434969, 'name': '闪电打击'},
            {'tree_type': 'hero', 'node_id': 136070, 'talent_id': 109811, 'spell_id': 275336, 'name': '狂雷奔涌'},
            {'tree_type': 'hero', 'node_id': 136069, 'talent_id': 109810, 'spell_id': 1270723, 'name': '导电'},
            {'tree_type': 'hero', 'node_id': 136068, 'talent_id': 109809, 'spell_id': 1270724, 'name': '电容'},
            {'tree_type': 'hero_anchor', 'node_id': 137002, 'talent_id': 110412, 'spell_id': 1269310, 'name': '怒火狂战', 'is_apex_talent': True},
        ]
        decoded_states = {
            'hero:117400': {'selected': True, 'points': 0},
            'hero:136070': {'selected': True, 'points': 1},
            'hero:136069': {'selected': True, 'points': 1},
            'hero:136068': {'selected': True, 'points': 1},
            'hero_anchor:137002': {'selected': True, 'points': 4},
        }

        merged_states = TalentBuildCodeService._prefer_structured_nodes_when_build_code_looks_stale(
            decoded_states,
            structured_nodes,
            decoder_nodes,
            class_name='Warrior',
            spec_name='Fury',
        )

        self.assertEqual(sum(int(state.get('points') or 0) for key, state in merged_states.items() if key.startswith('hero:')), 4)
        self.assertEqual(sum(int(state.get('points') or 0) for state in merged_states.values()), 8)
        self.assertEqual(merged_states['hero:117400']['points'], 1)
        self.assertEqual(merged_states['hero_anchor:137002']['points'], 4)

    def test_prefer_structured_keeps_single_rank_hero_nodes_when_apex_is_also_missing(self):
        structured_nodes = [
            {'tree_type': 'hero', 'node_id': 135993, 'talent_id': 135993, 'spell_id': 1265859, 'name': '冷冽决心', 'points': 1},
            {'tree_type': 'hero', 'node_id': 135992, 'talent_id': 135992, 'spell_id': 1265932, 'name': '致命打击', 'points': 1},
            {'tree_type': 'hero', 'node_id': 135991, 'talent_id': 135991, 'spell_id': 1265855, 'name': '回响狂怒', 'points': 1},
            {'tree_type': 'spec', 'node_id': 136916, 'talent_id': 136916, 'spell_id': 1264405, 'name': '午夜舞步', 'points': 2},
        ]
        decoder_nodes = [
            {'tree_type': 'hero', 'node_id': 135993, 'talent_id': 109735, 'spell_id': 1265859, 'name': '冷冽决心'},
            {'tree_type': 'hero', 'node_id': 135992, 'talent_id': 109734, 'spell_id': 1265932, 'name': '致命打击'},
            {'tree_type': 'hero', 'node_id': 135991, 'talent_id': 109733, 'spell_id': 1265855, 'name': '回响狂怒'},
            {'tree_type': 'spec', 'node_id': 136916, 'talent_id': 110353, 'spell_id': 1264405, 'name': '午夜舞步', 'max_points': 2},
        ]
        stale_decoded = {
            'spec:136916': {'selected': True, 'points': 2},
        }

        merged_states = TalentBuildCodeService._prefer_structured_nodes_when_build_code_looks_stale(
            stale_decoded,
            structured_nodes,
            decoder_nodes,
            class_name='DeathKnight',
            spec_name='Blood',
        )
        merged_nodes = TalentBuildCodeService._merge_full_tree_nodes(
            decoder_nodes,
            structured_nodes,
            decoded_states=merged_states,
            has_build_code=True,
            decoder_nodes=decoder_nodes,
        )

        selected_by_name = {node['name']: node for node in merged_nodes}
        self.assertEqual(selected_by_name['冷冽决心']['points'], 1)
        self.assertEqual(selected_by_name['致命打击']['points'], 1)
        self.assertEqual(selected_by_name['回响狂怒']['points'], 1)
        self.assertEqual(selected_by_name['午夜舞步']['points'], 2)

    def test_canonical_build_code_reencodes_merged_structured_fallback_state(self):
        payload = [
            {'tree_type': 'build_code', 'talent_code': 'RAW_STALE_CODE', 'points': 0},
            {'tree_type': 'hero', 'node_id': 135993, 'talent_id': 109735, 'spell_id': 1265859, 'name': '冷冽决心', 'points': 1},
            {'tree_type': 'hero', 'node_id': 135992, 'talent_id': 109734, 'spell_id': 1265932, 'name': '致命打击', 'points': 1},
            {'tree_type': 'hero', 'node_id': 135991, 'talent_id': 109733, 'spell_id': 1265855, 'name': '回响狂怒', 'points': 1},
        ]

        with patch.object(TalentBuildCodeService, 'encode_build_code_from_nodes', return_value='CANONICAL_CODE') as encode:
            code = TalentBuildCodeService._canonicalize_build_code_from_payload(
                payload,
                class_name='DeathKnight',
                spec_name='Blood',
                reference_build_code='RAW_STALE_CODE',
                version_key='retail-12.0.7',
            )

        self.assertEqual(code, 'CANONICAL_CODE')
        selected_nodes = encode.call_args.args[0]
        self.assertEqual([node['name'] for node in selected_nodes], ['冷冽决心', '致命打击', '回响狂怒'])
        self.assertEqual(encode.call_args.kwargs['reference_build_code'], 'RAW_STALE_CODE')

    def test_simulator_merge_preserves_decoded_choice_option_state(self):
        full_nodes = [
            {
                'tree_type': 'class',
                'node_id': 112210,
                'talent_id': 90348,
                'spell_id': 1271925,
                'display_spell_id': 1271925,
                'name': '无所畏惧',
                'max_points': 1,
                'choice_options': [
                    {'node_id': 112210, 'talent_id': 90348, 'spell_id': 1271925, 'display_spell_id': 1271925, 'name': '无所畏惧'},
                    {'node_id': 112211, 'talent_id': 90348, 'spell_id': 384100, 'display_spell_id': 384100, 'name': '狂暴之吼'},
                ],
            },
            {
                'tree_type': 'spec',
                'node_id': 112284,
                'talent_id': 90415,
                'spell_id': 227847,
                'display_spell_id': 227847,
                'name': '剑刃风暴',
                'max_points': 1,
                'choice_options': [
                    {'node_id': 112284, 'talent_id': 90415, 'spell_id': 227847, 'display_spell_id': 227847, 'name': '剑刃风暴'},
                    {'node_id': 112285, 'talent_id': 90415, 'spell_id': 107574, 'display_spell_id': 107574, 'name': '天神下凡'},
                ],
            },
        ]
        decoded_states = {
            'class:112210': {
                'selected': True,
                'points': 1,
                'is_choice_node': True,
                'choice_selection': 1,
            },
            'spec:112284': {
                'selected': True,
                'points': 1,
                'is_choice_node': True,
                'choice_selection': 1,
            },
        }

        merged = _merge_nodes_for_simulator(full_nodes, decoded_states=decoded_states)

        class_choice = merged[0]
        spec_choice = merged[1]
        self.assertEqual(class_choice['choice_selection'], 1)
        self.assertEqual(class_choice['name'], '狂暴之吼')
        self.assertEqual(class_choice['spell_id'], 384100)
        self.assertEqual(spec_choice['choice_selection'], 1)
        self.assertEqual(spec_choice['name'], '天神下凡')
        self.assertEqual(spec_choice['spell_id'], 107574)


class SpecStatsTalentRenderTests(TestCase):
    ARMS_REFERENCE_CODE = 'CcEAjLzRlq54bI5v+r8Sr9Xw4jZmZmFzYmZGAAAghphZGmZzMzMzYmxMDAAAAgxyMDsFGLLDsAGwMMBmBbgZGGGMbzsNAzMAYM8AA'
    FURY_REFERENCE_CODE = 'CgEAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgGDDjZ2WmZmZmxMmZMjZmZWmZGjxsMmZGAAIMwGssZ0YGQmNMjFAzgxAgZGADzMzMMYA'

    def setUp(self):
        super().setUp()
        # These short tokens test grouping semantics, not header parsing. The
        # real-code identity boundary is exercised by separate regressions.
        semantic_fixtures = {
            'CODE_A', 'CODE_B', 'ENCODED_A', 'ENCODED_B',
            'HILL_BASE', 'HILL_VARIANT', 'SLAYER_BASE',
            'LEFT_CHOICE', 'RIGHT_CHOICE', 'TWO_POINTS', 'ONE_POINT',
            'LEGACY_TEST_CODE', 'build-a', 'build-b',
        }
        actual_matches = TalentBuildCodeDecoder.matches_spec
        matcher = patch.object(
            TalentBuildCodeDecoder, 'matches_spec',
            side_effect=lambda code, class_name, spec_name: (
                True if code in semantic_fixtures else actual_matches(code, class_name, spec_name)
            ),
        )
        matcher.start()
        self.addCleanup(matcher.stop)

    def test_cached_fury_detail_with_arms_build_is_stale(self):
        from botend.portal.spec_detail_views import _talent_build_popularity_has_builds

        detail = {
            'talent_build_popularity': {
                'builds': [{'code': self.ARMS_REFERENCE_CODE, 'top_players': []}],
            },
        }

        self.assertFalse(_talent_build_popularity_has_builds(detail, 'Warrior', 'Fury'))

    def test_cached_talent_build_grouping_without_semantic_version_is_stale(self):
        from botend.portal.spec_detail_views import _talent_build_popularity_has_builds

        old_detail = {
            'talent_build_popularity': {
                'builds': [{'code': 'CODE_A', 'top_players': []}],
            },
        }
        new_detail = {
            'talent_build_popularity': {
                'semantic_state_version': 2,
                'builds': [{'code': self.FURY_REFERENCE_CODE, 'top_players': []}],
            },
        }

        self.assertFalse(_talent_build_popularity_has_builds(old_detail, 'Warrior', 'Fury'))
        self.assertTrue(_talent_build_popularity_has_builds(new_detail, 'Warrior', 'Fury'))

    def test_cached_talent_usage_without_point_statistics_is_stale(self):
        from botend.portal.spec_detail_views import _talent_usage_has_point_statistics

        old_detail = {
            'talent_popularity_tree': {
                'usage': [{'node_key': 'spec:200', 'count': 4, 'usage_pct': 100.0}],
            },
        }
        new_detail = {
            'talent_popularity_tree': {
                'point_statistics_version': 2,
                'usage': [{
                    'node_key': 'spec:200',
                    'count': 4,
                    'selection_pct': 100.0,
                    'point_distribution': [
                        {'points': 1, 'count': 2, 'pct': 50.0},
                        {'points': 2, 'count': 2, 'pct': 50.0},
                    ],
                }],
            },
        }

        self.assertFalse(_talent_usage_has_point_statistics(old_detail))
        self.assertTrue(_talent_usage_has_point_statistics(new_detail))

    def test_fury_profile_ignores_active_arms_code_without_erasing_verified_fury_code(self):
        monitor = SpecDetailPlayerMonitor(MagicMock(), MagicMock())
        monitor._fetch_profile_with_activity = MagicMock(return_value={
            'talentLoadout': {'loadout_text': self.ARMS_REFERENCE_CODE},
        })
        from botend.models import PlayerSpecTopPlayer, SeasonMeta
        SeasonMeta.objects.create(pk=987, season_key='天赋维护范围', season_name='测试',
            mplus_zone_id=1, raid_zone_id=2, is_active=True)
        profile = PlayerSpecTopPlayer.objects.create(
            season_id=987, region='us', realm='realm', character_name='Player',
            class_name='Warrior', spec_name='Fury', rank=1,
            talent_build_code=self.FURY_REFERENCE_CODE,
            talents_json=[{'node_id': 1}], gear_json=[], item_level=0,
            achievement_points=0, profile_url='', avatar_url='', race='', faction='',
        )

        self.assertTrue(monitor._enrich_profile_model_from_raiderio(profile))
        self.assertEqual(profile.talent_build_code, self.FURY_REFERENCE_CODE)
        self.assertEqual(profile.talents_json, [{'node_id': 1}])
        self.assertIsNone(TalentBuildCodeDecoder.resolve_spec_identity('AgEA'))

    def test_fury_ranking_discards_raiderio_arms_talent_code(self):
        ranking = {
            'character': {
                'name': 'WrongActiveSpec',
                'realm': {'name': 'Test Realm'},
                'region': {'short_name': 'cn'},
                'talentLoadout': {'loadout_text': self.ARMS_REFERENCE_CODE},
            },
        }

        player = SpecDetailPlayerMonitor(MagicMock(), MagicMock())._build_player_from_ranking(
            'Warrior', 'Fury', ranking,
        )

        self.assertEqual(player['talent_build_code'], '')
        self.assertEqual(player['talents'], [])

    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    def test_fury_talent_build_popularity_discards_recognized_arms_code(self, mock_provider_cls):
        mock_provider_cls.return_value.merge_into_node.side_effect = (
            lambda node, class_name='', spec_name='': node
        )

        result = _compute_talent_build_popularity(
            [
                {'talent_build_code': self.ARMS_REFERENCE_CODE, 'talents_json': [
                    {'node_id': 1, 'spell_id': 101, 'name': '错误专精天赋', 'tree_type': 'spec', 'points': 1},
                ]},
                {'talent_build_code': 'LEGACY_TEST_CODE', 'talents_json': [
                    {'node_id': 2, 'spell_id': 102, 'name': '历史测试天赋', 'tree_type': 'spec', 'points': 1},
                ]},
            ],
            'Warrior', 'Fury',
        )

        self.assertEqual(result['total'], 1)
        self.assertEqual([build['code'] for build in result['builds']], ['LEGACY_TEST_CODE'])

    def test_enchant_popularity_groups_by_slot_and_formats_display_label(self):
        records = [
            {
                'gear_json': [
                    {'slot': 'head', 'enchants_detail': [{'id': 1001, 'name': 'Enchant Helm - Blessing of Speed', 'icon': 'spell_speed'}]},
                    {'slot': 'finger1', 'enchants_detail': [{'id': 2001, 'name': 'Enchant Ring - Eyes of the Eagle', 'icon': 'spell_eagle'}]},
                ],
            },
            {
                'gear_json': [
                    {'slot': 'HEAD', 'enchants_detail': [{'id': 1001, 'name': 'Enchant Helm - Blessing of Speed', 'icon': 'spell_speed'}]},
                    {'slot': 'finger2', 'enchants_detail': [{'id': 2001, 'name': 'Enchant Ring - Eyes of the Eagle', 'icon': 'spell_eagle'}]},
                    {'slot': 'hands', 'enchants_detail': [{'id': 2001, 'name': 'Enchant Ring - Eyes of the Eagle', 'icon': 'spell_eagle'}]},
                ],
            },
        ]

        result = _compute_enchant_popularity(records, top_n=10)

        self.assertEqual([group['slot_label'] for group in result], ['头盔', '手套', '戒指'])
        by_slot = {group['slot_label']: group['enchants'] for group in result}
        self.assertEqual(by_slot['头盔'][0]['display_label'], '头盔：附魔头盔：速度祝福')
        self.assertEqual(by_slot['头盔'][0]['count'], 2)
        self.assertEqual(by_slot['戒指'][0]['display_label'], '戒指：附魔戒指：鹰眼')
        self.assertEqual(by_slot['戒指'][0]['count'], 2)
        self.assertEqual(by_slot['手套'][0]['display_label'], '手套：附魔戒指：鹰眼')
        self.assertEqual(by_slot['手套'][0]['count'], 1)
        self.assertEqual(by_slot['戒指'][0]['slot_label'], '戒指')

    def test_gear_popularity_merges_ring_trinket_slots_and_filters_cosmetic_slots(self):
        records = [
            {
                'gear_json': [
                    {'slot': 'finger1', 'id': 101, 'name': '急速戒指', 'icon': 'inv_ring_01'},
                    {'slot': 'finger2', 'id': 102, 'name': '精通戒指', 'icon': 'inv_ring_02'},
                    {'slot': 'trinket1', 'id': 201, 'name': '主动饰品', 'icon': 'inv_trinket_01'},
                    {'slot': 'trinket2', 'id': 202, 'name': '被动饰品', 'icon': 'inv_trinket_02'},
                    {'slot': 'shirt', 'id': 301, 'name': '衬衫', 'icon': 'inv_shirt_01'},
                    {'slot': 'tabard', 'id': 302, 'name': '战袍', 'icon': 'inv_tabard_01'},
                ],
            },
            {
                'gear_json': [
                    {'slot': 'FINGER_1', 'id': 101, 'name': '急速戒指', 'icon': 'inv_ring_01'},
                    {'slot': 'TRINKET_2', 'id': 201, 'name': '主动饰品', 'icon': 'inv_trinket_01'},
                ],
            },
        ]

        # 此处验证槽位合并；中央装备本地化由独立数据库测试覆盖。
        with patch('botend.services.wow_item_display.WowItemSnapshot.objects.filter') as items:
            items.return_value.values_list.return_value = []
            stats = _compute_equipment_statistics(records, top_n=10)
            result = stats['gear_popularity']

        self.assertIn('戒指', result)
        self.assertNotIn('戒指1', result)
        self.assertNotIn('戒指2', result)
        self.assertEqual(
            [(item['itemID'], item['count']) for item in result['戒指']],
            [(101, 2), (102, 1)],
        )
        self.assertNotIn('饰品', result)
        self.assertNotIn('饰品1', result)
        self.assertNotIn('饰品2', result)
        self.assertEqual(
            [(item['itemID'], item['count']) for item in stats['trinket_popularity']['singles']],
            [(201, 2), (202, 1)],
        )
        self.assertNotIn('衬衫', result)
        self.assertNotIn('战袍', result)

    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    def test_talent_build_popularity_uses_most_common_code_as_template(self, mock_provider_cls):
        mock_provider_cls.return_value.merge_into_node.side_effect = (
            lambda node, class_name='', spec_name='': node
        )
        records = [
            {
                'talent_build_code': 'CODE_A',
                'character_name': 'TemplateOne',
                'realm': 'RealmA',
                'region': 'cn',
                'dps': 1000,
                'talents_json': [
                    {'node_id': 1, 'spell_id': 101, 'name': '通用天赋', 'tree_type': 'class', 'points': 1},
                    {'node_id': 2, 'spell_id': 102, 'name': '模板天赋', 'tree_type': 'spec', 'points': 1},
                ],
            },
            {
                'talent_build_code': 'CODE_A',
                'character_name': 'TemplateTwo',
                'realm': 'RealmA',
                'region': 'cn',
                'dps': 2000,
                'talents_json': [
                    {'node_id': 1, 'spell_id': 101, 'name': '通用天赋', 'tree_type': 'class', 'points': 1},
                    {'node_id': 2, 'spell_id': 102, 'name': '模板天赋', 'tree_type': 'spec', 'points': 1},
                ],
            },
            {
                'talent_build_code': 'CODE_B',
                'character_name': 'VariantOne',
                'realm': 'RealmB',
                'region': 'cn',
                'dps': 3000,
                'talents_json': [
                    {'node_id': 1, 'spell_id': 101, 'name': '通用天赋', 'tree_type': 'class', 'points': 1},
                    {'node_id': 3, 'spell_id': 103, 'name': '变体天赋', 'tree_type': 'spec', 'points': 1},
                ],
            },
        ]

        result = _compute_talent_build_popularity(records, 'Monk', 'Windwalker', top_n=10)

        self.assertEqual(result['total'], 3)
        self.assertEqual(result['template_code'], 'CODE_A')
        self.assertEqual([item['code'] for item in result['builds']], ['CODE_A', 'CODE_B'])
        self.assertTrue(result['builds'][0]['is_template'])
        self.assertEqual(result['builds'][0]['diff_count'], 0)
        self.assertEqual(
            [player['name'] for player in result['builds'][0]['top_players']],
            ['TemplateTwo', 'TemplateOne'],
        )
        self.assertEqual(result['builds'][1]['count'], 1)
        self.assertEqual(result['builds'][1]['pct'], 33.3)
        self.assertEqual(
            [player['name'] for player in result['builds'][1]['top_players']],
            ['VariantOne'],
        )
        self.assertEqual([node['name'] for node in result['builds'][1]['added_talents']], ['变体天赋'])
        self.assertEqual([node['name'] for node in result['builds'][1]['missing_talents']], ['模板天赋'])
        self.assertEqual(result['builds'][1]['added_talents'][0]['top_players'][0]['name'], 'VariantOne')
        self.assertEqual(
            [player['name'] for player in result['builds'][1]['missing_talents'][0]['top_players']],
            ['TemplateTwo', 'TemplateOne'],
        )

    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    def test_talent_build_popularity_merges_different_codes_with_same_semantic_state(self, mock_provider_cls):
        provider = mock_provider_cls.return_value
        provider.merge_into_node.side_effect = lambda node, class_name='', spec_name='': node
        provider.get_decoder_node_list.return_value = []
        records = [
            {
                'talent_build_code': code,
                'character_name': name,
                'talents_json': [
                    {'node_id': 1, 'spell_id': 101, 'name': '同一天赋', 'tree_type': 'spec', 'points': 1},
                ],
            }
            for code, name in (('CODE_A', '玩家甲'), ('CODE_B', '玩家乙'))
        ]

        result = _compute_talent_build_popularity(records, 'Warrior', 'Fury', top_n=10)

        self.assertEqual(result['semantic_state_version'], 2)
        self.assertEqual(result['total'], 2)
        self.assertEqual(len(result['builds']), 1)
        self.assertEqual(result['builds'][0]['code'], 'CODE_A')
        self.assertEqual(result['builds'][0]['count'], 2)
        self.assertEqual(result['builds'][0]['merged_code_count'], 2)

    @patch('botend.services.spec_stats_service.TalentBuildCodeDecoder.decode_node_states')
    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    def test_talent_build_popularity_merges_codes_with_same_decoded_state(self, mock_provider_cls, mock_decode):
        provider = mock_provider_cls.return_value
        provider.merge_into_node.side_effect = lambda node, class_name='', spec_name='': node
        provider.get_decoder_node_list.return_value = [{
            'node_id': 100,
            'spell_id': 101,
            'name': '规范节点',
            'tree_type': 'spec',
            'max_points': 2,
        }]
        mock_decode.return_value = {
            'spec:100': {
                'selected': True,
                'points': 2,
                'is_choice_node': False,
                'choice_selection': 0,
            },
        }
        records = [
            {
                'talent_build_code': code,
                'talents_json': [
                    {'spell_id': 101, 'name': '规范节点', 'tree_type': 'spec', 'points': 2, 'max_points': 2},
                ],
            }
            for code in ('ENCODED_A', 'ENCODED_B')
        ]

        result = _compute_talent_build_popularity(records, 'Warrior', 'Fury', top_n=10)

        self.assertEqual(len(result['builds']), 1)
        self.assertEqual(result['builds'][0]['count'], 2)
        self.assertEqual(result['builds'][0]['merged_code_count'], 2)
        self.assertEqual(result['builds'][0]['code'], 'ENCODED_A')

    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    def test_talent_build_popularity_keeps_rank_changes_as_distinct_builds(self, mock_provider_cls):
        provider = mock_provider_cls.return_value
        provider.merge_into_node.side_effect = lambda node, class_name='', spec_name='': node
        provider.get_decoder_node_list.return_value = []
        records = [
            {
                'talent_build_code': 'TWO_POINTS',
                'character_name': f'两点玩家{index}',
                'talents_json': [
                    {
                        'node_id': 1,
                        'spell_id': 101,
                        'name': '两级天赋',
                        'tree_type': 'spec',
                        'points': 2,
                        'max_points': 2,
                    },
                ],
            }
            for index in range(2)
        ] + [{
            'talent_build_code': 'ONE_POINT',
            'character_name': '一点玩家',
            'talents_json': [
                {
                    'node_id': 1,
                    'spell_id': 101,
                    'name': '两级天赋',
                    'tree_type': 'spec',
                    'points': 1,
                    'max_points': 2,
                },
            ],
        }]

        result = _compute_talent_build_popularity(records, 'Warrior', 'Fury', top_n=10)

        self.assertEqual([build['code'] for build in result['builds']], ['TWO_POINTS', 'ONE_POINT'])
        variant = result['builds'][1]
        self.assertEqual(variant['diff_count'], 1)
        self.assertEqual(variant['added_talents'], [])
        self.assertEqual(variant['missing_talents'], [])
        self.assertEqual(len(variant['changed_talents']), 1)
        self.assertEqual(variant['changed_talents'][0]['name'], '两级天赋')
        self.assertEqual(variant['changed_talents'][0]['template_points'], 2)
        self.assertEqual(variant['changed_talents'][0]['points'], 1)

    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    def test_talent_build_popularity_keeps_choice_changes_as_distinct_builds(self, mock_provider_cls):
        provider = mock_provider_cls.return_value
        provider.merge_into_node.side_effect = lambda node, class_name='', spec_name='': node
        provider.get_decoder_node_list.return_value = []
        choice_options = [
            {'spell_id': 101, 'name': '左侧选项'},
            {'spell_id': 102, 'name': '右侧选项'},
        ]
        records = [
            {
                'talent_build_code': 'LEFT_CHOICE',
                'talents_json': [{
                    'node_id': 1,
                    'name': '二选一天赋',
                    'tree_type': 'spec',
                    'points': 1,
                    'is_choice_node': True,
                    'choice_selection': 0,
                    'choice_options': choice_options,
                }],
            },
            {
                'talent_build_code': 'LEFT_CHOICE',
                'talents_json': [{
                    'node_id': 1,
                    'name': '二选一天赋',
                    'tree_type': 'spec',
                    'points': 1,
                    'is_choice_node': True,
                    'choice_selection': 0,
                    'choice_options': choice_options,
                }],
            },
            {
                'talent_build_code': 'RIGHT_CHOICE',
                'talents_json': [{
                    'node_id': 1,
                    'name': '二选一天赋',
                    'tree_type': 'spec',
                    'points': 1,
                    'is_choice_node': True,
                    'choice_selection': 1,
                    'choice_options': choice_options,
                }],
            },
        ]

        result = _compute_talent_build_popularity(records, 'Warrior', 'Fury', top_n=10)

        self.assertEqual([build['code'] for build in result['builds']], ['LEFT_CHOICE', 'RIGHT_CHOICE'])
        changed = result['builds'][1]['changed_talents'][0]
        self.assertEqual(changed['template_choice_name'], '左侧选项')
        self.assertEqual(changed['choice_name'], '右侧选项')

    def test_talent_build_popularity_does_not_treat_structured_nodes_as_an_import_string(self):
        result = _compute_talent_build_popularity(
            [{
                'talent_build_code': '',
                'talents_json': [{'build_code': 'PARTIAL_OR_DERIVED_CODE', 'points': 1}],
            }],
            'Monk',
            'Windwalker',
        )

        self.assertEqual(result['total'], 0)
        self.assertEqual(result['builds'], [])

    @patch('botend.services.spec_stats_service.WowTalentNodeMetadata.objects.filter')
    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    def test_talent_build_popularity_uses_a_separate_template_for_each_hero_tree(self, mock_provider_cls, mock_anchor_filter):
        mock_provider_cls.return_value.merge_into_node.side_effect = (
            lambda node, class_name='', spec_name='': node
        )
        mock_anchor_filter.return_value.exclude.return_value.values.return_value = [
            {'db2_subtree_id': 61, 'name': 'Mountain Thane', 'name_zh': '山丘领主'},
            {'db2_subtree_id': 60, 'name': 'Slayer', 'name_zh': '屠戮者'},
        ]
        records = [
            {'talent_build_code': 'HILL_BASE', 'talents_json': [
                {'node_id': 1, 'spell_id': 101, 'name': '共同天赋', 'tree_type': 'spec', 'points': 1},
                {'node_id': 11, 'spell_id': 201, 'name': '山丘英雄天赋', 'tree_type': 'hero', 'db2_subtree_id': 61, 'points': 1},
            ]},
            {'talent_build_code': 'HILL_BASE', 'talents_json': [
                {'node_id': 1, 'spell_id': 101, 'name': '共同天赋', 'tree_type': 'spec', 'points': 1},
                {'node_id': 11, 'spell_id': 201, 'name': '山丘英雄天赋', 'tree_type': 'hero', 'db2_subtree_id': 61, 'points': 1},
            ]},
            {'talent_build_code': 'HILL_VARIANT', 'talents_json': [
                {'node_id': 2, 'spell_id': 102, 'name': '山丘变体', 'tree_type': 'spec', 'points': 1},
                {'node_id': 11, 'spell_id': 201, 'name': '山丘英雄天赋', 'tree_type': 'hero', 'db2_subtree_id': 61, 'points': 1},
            ]},
            {'talent_build_code': 'SLAYER_BASE', 'talents_json': [
                {'node_id': 3, 'spell_id': 103, 'name': '屠戮基准', 'tree_type': 'spec', 'points': 1},
                {'node_id': 12, 'spell_id': 202, 'name': '屠戮英雄天赋', 'tree_type': 'hero', 'db2_subtree_id': 60, 'points': 1},
            ]},
        ]

        result = _compute_talent_build_popularity(records, 'Warrior', 'Fury', top_n=10)

        groups = {group['hero_talent_name']: group for group in result['hero_groups']}
        self.assertEqual(groups['山丘领主']['total'], 3)
        self.assertEqual(groups['山丘领主']['template_code'], 'HILL_BASE')
        self.assertEqual([build['code'] for build in groups['山丘领主']['builds']], ['HILL_BASE', 'HILL_VARIANT'])
        self.assertEqual(groups['山丘领主']['builds'][1]['pct'], 33.3)
        self.assertEqual(groups['山丘领主']['builds'][1]['diff_count'], 2)
        self.assertEqual(groups['屠戮者']['total'], 1)
        self.assertEqual(groups['屠戮者']['template_code'], 'SLAYER_BASE')
        self.assertEqual(groups['屠戮者']['builds'][0]['diff_count'], 0)

    @patch('botend.services.spec_stats_service.WowTalentNodeMetadata.objects.filter')
    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    def test_talent_build_popularity_summarizes_hero_choice_without_diff(self, mock_provider_cls, mock_anchor_filter):
        mock_provider_cls.return_value.merge_into_node.side_effect = (
            lambda node, class_name='', spec_name='': node
        )
        mock_anchor_filter.return_value.exclude.return_value.values.return_value = [
            {'db2_subtree_id': 33, 'name': 'Deathbringer', 'name_zh': ''},
            {'db2_subtree_id': 31, 'name': "San'layn", 'name_zh': ''},
        ]
        records = [
            {
                'talent_build_code': 'CODE_A',
                'talents_json': [
                    {'node_id': 1, 'spell_id': 101, 'name': '通用天赋', 'tree_type': 'class', 'points': 1},
                    {'node_id': 2, 'spell_id': 102, 'name': '专精天赋', 'tree_type': 'spec', 'points': 1},
                    {'node_id': 11, 'spell_id': 201, 'name': '英雄A', 'tree_type': 'hero', 'db2_subtree_id': 33, 'points': 1},
                ],
            },
            {
                'talent_build_code': 'CODE_B',
                'talents_json': [
                    {'node_id': 1, 'spell_id': 101, 'name': '通用天赋', 'tree_type': 'class', 'points': 1},
                    {'node_id': 2, 'spell_id': 102, 'name': '专精天赋', 'tree_type': 'spec', 'points': 1},
                    {'node_id': 12, 'spell_id': 202, 'name': '英雄B', 'tree_type': 'hero', 'db2_subtree_id': 31, 'points': 1},
                ],
            },
        ]

        result = _compute_talent_build_popularity(records, 'DeathKnight', 'Blood', top_n=10)

        self.assertEqual([item['diff_count'] for item in result['builds']], [0, 0])
        self.assertEqual(result['builds'][0]['hero_talent_summary'][0]['name'], '死亡使者')
        self.assertEqual(result['builds'][1]['hero_talent_summary'][0]['name'], '萨莱因')

    @patch('botend.wow.talents.metadata.TalentMetadataProvider.get_decoder_node_list')
    @patch('botend.wow.talents.metadata.TalentMetadataProvider.get_full_tree_nodes')
    @patch('botend.wow.talents.adapters.TalentMetadataProvider')
    @patch('botend.services.spec_stats_service.PlayerSpecTopPlayer.objects.filter')
    def test_get_player_detail_returns_render_model_and_keeps_legacy_fields(self, mock_filter, mock_provider_cls, mock_full_tree_nodes, mock_decoder_nodes):
        mock_provider_cls.return_value.merge_into_node.side_effect = (
            lambda node, class_name='', spec_name='': node
        )
        mock_decoder_nodes.return_value = []
        mock_full_tree_nodes.return_value = [
            {
                'spell_id': 101,
                'talent_id': 101,
                'name': '职业节点',
                'tree_type': 'class',
                'row': 1,
                'column': 1,
                'points': 0,
                'selected': False,
            },
            {
                'spell_id': 201,
                'talent_id': 201,
                'name': '专精前置节点',
                'tree_type': 'spec',
                'row': 1,
                'column': 4,
                'points': 0,
                'selected': False,
            },
            {
                'spell_id': 202,
                'talent_id': 202,
                'name': '专精节点',
                'tree_type': 'spec',
                'row': 2,
                'column': 4,
                'points': 0,
                'selected': False,
                'parents': [201],
            },
        ]
        player = SimpleNamespace(
            id=7,
            rank=1,
            character_name='Zenwalker',
            realm='Stormrage',
            region='us',
            score=4123.45,
            faction='Alliance',
            race='Pandaren',
            gender='female',
            guild_name='Brew Squad',
            realm_rank=1,
            avatar_url='',
            profile_url='https://raider.io/characters/us/stormrage/Zenwalker',
            season_id=None,
            achievement_points=12345,
            item_level=684.2,
            gear_json=[{
                'slot': 'head',
                'id': 190001,
                'name': '测试头盔',
                'icon': 'inv_helmet_01',
                'itemLevel': 684,
            }],
            talent_build_code='BwQAAAAAAAAAAAAAAAAAAAAA',
            talents_json=[
                {
                    'spell_id': 101,
                    'talent_id': 101,
                    'name': '职业节点',
                    'tree_type': 'class',
                    'row': 1,
                    'column': 1,
                },
                {
                    'spell_id': 201,
                    'talent_id': 201,
                    'name': '专精前置节点',
                    'tree_type': 'spec',
                    'row': 1,
                    'column': 4,
                },
                {
                    'spell_id': 202,
                    'talent_id': 202,
                    'name': '专精节点',
                    'tree_type': 'spec',
                    'row': 2,
                    'column': 4,
                    'points': 1,
                    'parents': [201],
                },
            ],
            stats_json={'crit': {'pct': 25.5}},
            stats_crawl_status=1,
            class_name='Monk',
            spec_name='Windwalker',
            last_updated=None,
        )
        mock_filter.return_value.first.return_value = player

        # 天赋渲染测试仅使用角色样本；装备、观察报告和外链有独立回归。
        with patch('botend.services.wow_item_display.WowItemSnapshot.objects.filter') as items, \
                patch.object(TalentVersionResolver, 'resolve', return_value=None), \
                patch('botend.services.player_observation.project_player_observation', return_value={}), \
                patch('botend.services.spec_stats_service.build_player_external_links', return_value={}), \
                patch('botend.services.spec_stats_service.project_player_activity', return_value={}):
            items.return_value.values_list.return_value = []
            detail = SpecStatsService.get_player_detail(player.id)

        self.assertEqual(detail['talent_render_model']['build_code'], 'BwQAAAAAAAAAAAAAAAAAAAAA')
        self.assertEqual(detail['talent_render_model']['nodes'], detail['talents'])
        self.assertEqual(detail['talent_render_model']['trees'], detail['talent_groups'])
        self.assertEqual(detail['talent_code'], detail['talent_render_model']['build_code'])
        self.assertEqual(detail['talent_build_code'], 'BwQAAAAAAAAAAAAAAAAAAAAA')
        self.assertTrue(detail['has_talent_build_code'])
        self.assertEqual(detail['talent_parse_status'], 'success')
        self.assertEqual(detail['talent_render_model']['layout']['panels'][1]['tree_type'], 'spec')
        self.assertEqual(detail['talent_render_model']['trees'][1]['nodes'][0]['node_key'], 'spec:201')
        self.assertTrue(any(not node['selected'] for tree in detail['talent_render_model']['trees'] for node in tree['nodes']))

    def test_player_detail_template_renders_dom_svg_talent_tree_from_render_model(self):
        render_model = build_talent_render_model(
            tree_set=TalentTreeSetModel(
                set_key='Monk:Windwalker',
                class_name='Monk',
                spec_name='Windwalker',
                trees=[
                    TalentTreeModel(
                        tree_type='spec',
                        grid_columns=8,
                        grid_rows=3,
                        nodes=[
                            TalentNodeModel(
                                tree_type='spec',
                                node_id=10,
                                talent_id=10,
                                spell_id=1010,
                                name='起点',
                                layout_row=1,
                                layout_column=2,
                            ),
                            TalentNodeModel(
                                tree_type='spec',
                                node_id=20,
                                talent_id=20,
                                spell_id=2020,
                                name='垂直后继',
                                layout_row=3,
                                layout_column=2,
                                points=1,
                                parents=[10],
                            ),
                        ],
                    ),
                ],
            ),
            build_state=TalentBuildStateModel(
                selected_nodes={'spec:20'},
                node_ranks={'spec:20': 1},
                build_code='BwQAAAAAAAAAAAAAAAAAAAAA',
            ),
        ).to_dict()
        player_detail = {
            'id': 7,
            'rank': 1,
            'character_name': 'Zenwalker',
            'realm': 'Stormrage',
            'region': 'us',
            'score': 4123.45,
            'faction': 'Alliance',
            'race': 'Pandaren',
            'gender': 'female',
            'guild_name': 'Brew Squad',
            'realm_rank': 1,
            'avatar_url': '',
            'profile_url': 'https://raider.io/characters/us/stormrage/Zenwalker',
            'achievement_points': 12345,
            'item_level': 684.2,
            'gear': [],
            'gear_source': '人物榜 Monitor 落库',
            'talents': render_model['nodes'],
            'talent_groups': render_model['trees'],
            'talent_code': render_model['build_code'],
            'talent_build_code': render_model['build_code'],
            'has_talent_build_code': True,
            'talent_parse_status': 'success',
            'talent_render_model': render_model,
            'stats': {},
            'stats_source': 'Battle.net 属性 Monitor 已采集',
            'last_updated': None,
        }

        html = render_to_string(
            'portal/spec_detail/player_detail.html',
            {
                'class_name': 'Monk',
                'spec_name': 'Windwalker',
                'nav': {
                    'class_name': 'Monk',
                    'spec_name': 'Windwalker',
                    'class_cn': '武僧',
                    'spec_cn': '踏风',
                    'spec_icon': 'ability_monk_flyingdragonkick',
                    'role': 'dps',
                },
                'player_detail': player_detail,
            },
        )

        self.assertIn('class="talent-render-stage"', html)
        self.assertIn('data-layout-mode="three-column"', html)
        self.assertIn('data-parent-key="spec:10"', html)
        self.assertIn('data-node-key="spec:20"', html)
        self.assertIn('data-child-key="spec:20"', html)
        self.assertIn('M 160 156 L 160 276', html)
        self.assertIn('https://www.wowhead.com/spell=2020', html)
        self.assertIn('BwQAAAAAAAAAAAAAAAAAAAAA', html)
        self.assertIn('talent-copy-btn', html)
        self.assertIn(
            '/portal/talents/?class=Monk&spec=Windwalker&profile_id=7&code=BwQAAAAAAAAAAAAAAAAAAAAA',
            html,
        )
        self.assertIn('已复制', html)

    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    @patch('botend.services.spec_stats_service.PlayerSpecTopPlayer.objects.filter')
    @patch('botend.services.spec_stats_service.SpecDungeonRanking.objects.filter')
    def test_get_dungeon_detail_returns_popularity_talent_tree_render_model(self, mock_filter, mock_player_filter, mock_provider_cls):
        mock_provider_cls.return_value.merge_into_node.side_effect = (
            lambda node, class_name='', spec_name='': node
        )
        mock_player_filter.return_value.values.return_value = []
        mock_provider_cls.return_value.get_full_tree_nodes.return_value = [
            {
                'spell_id': 1010,
                'talent_id': 10,
                'name': '起点',
                'tree_type': 'spec',
                'row': 1,
                'column': 2,
            },
            {
                'spell_id': 2020,
                'talent_id': 20,
                'name': '热门节点',
                'tree_type': 'spec',
                'row': 3,
                'column': 2,
                'parents': [10],
            },
        ]
        records = [
            {
                'dps': 1500000,
                'keystone_level': 18,
                'clear_time': 1800000,
                'talents_json': [
                    {
                        'spell_id': 1010,
                        'talent_id': 10,
                        'name': '起点',
                        'tree_type': 'spec',
                        'row': 1,
                        'column': 2,
                    },
                    {
                        'spell_id': 2020,
                        'talent_id': 20,
                        'name': '热门节点',
                        'tree_type': 'spec',
                        'row': 3,
                        'column': 2,
                        'points': 1,
                        'parents': [10],
                    },
                ],
                'gear_json': [],
                'faction': 'Alliance',
            },
            {
                'dps': 1490000,
                'keystone_level': 17,
                'clear_time': 1815000,
                'talents_json': [
                    {
                        'spell_id': 1010,
                        'talent_id': 10,
                        'name': '起点',
                        'tree_type': 'spec',
                        'row': 1,
                        'column': 2,
                    },
                    {
                        'spell_id': 2020,
                        'talent_id': 20,
                        'name': '热门节点',
                        'tree_type': 'spec',
                        'row': 3,
                        'column': 2,
                        'points': 1,
                        'parents': [10],
                    },
                ],
                'gear_json': [],
                'faction': 'Alliance',
            },
        ]
        # 使用真实且带日志引用的榜单，覆盖纯日志筛选接口，避免旧假查询集脱节。
        from botend.models import SpecDungeonRanking
        rows = SpecDungeonRanking.objects.bulk_create([
            SpecDungeonRanking(**{**record, 'faction': 0}, season_id=1, dungeon_id=42,
                dungeon_name='Ara-Kara, City of Echoes', class_name='Monk', spec_name='Windwalker',
                report_code=f'渲染日志{index}', fight_id=1, character_name=f'样本{index}', realm='test', region='eu')
            for index, record in enumerate(records)
        ])
        mock_filter.return_value = SpecDungeonRanking.objects.all().filter(pk__in=[row.pk for row in rows])

        # 此夹具只验证连线渲染；日志完整性与条目解析由独立回归覆盖。
        with patch('botend.services.log_talent_analysis.prepare_log_talents',
                   side_effect=lambda rows, *_args, **_kwargs: rows):
            detail = SpecStatsService.get_dungeon_detail(42, 'Monk', 'Windwalker', season_id=1)

        self.assertIsNotNone(detail['talent_popularity_tree'])
        render_model = detail['talent_popularity_tree']['render_model']
        self.assertEqual(render_model['layout_mode'], 'three-column')
        self.assertEqual(render_model['trees'][0]['paths'][0]['parent_key'], 'spec:10')
        self.assertEqual(render_model['trees'][0]['paths'][0]['child_key'], 'spec:20')
        self.assertEqual(render_model['trees'][0]['nodes'][1]['usage_pct'], 100.0)
        self.assertEqual(detail['talent_popularity_tree']['preserved_parent_edges'], 1)

    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    def test_popularity_tree_reports_each_multi_rank_choice_separately(self, mock_provider_cls):
        provider = mock_provider_cls.return_value
        provider.merge_into_node.side_effect = lambda node, class_name='', spec_name='': node
        provider.get_decoder_node_list.return_value = []
        provider.get_full_tree_nodes.return_value = [{
            'node_id': 200,
            'talent_id': 20,
            'spell_id': 2020,
            'name': '两级天赋',
            'tree_type': 'spec',
            'row': 3,
            'column': 2,
            'max_points': 2,
        }]
        records = [
            {
                'character_name': f'玩家{index}',
                'talents_json': [{
                    'node_id': 200,
                    'talent_id': 20,
                    'spell_id': 2020,
                    'name': '两级天赋',
                    'tree_type': 'spec',
                    'row': 3,
                    'column': 2,
                    'points': points,
                    'max_points': 2,
                }],
            }
            for index, points in enumerate((1, 1, 2, 2), start=1)
        ]

        talent_tree = _compute_talent_popularity_tree(
            records=records,
            class_name='Warrior',
            spec_name='Fury',
            top_n=10,
        )

        node = talent_tree['render_model']['trees'][0]['nodes'][0]
        self.assertEqual(node['usage_pct'], 100.0)
        self.assertEqual(node['selection_pct'], 100.0)
        self.assertEqual(node['count'], 4)
        self.assertEqual(node['point_distribution'], [
            {'points': 1, 'count': 2, 'pct': 50.0},
            {'points': 2, 'count': 2, 'pct': 50.0},
        ])
        popularity = _compute_talent_popularity(records, top_n=10)['2020']
        self.assertEqual(popularity['pct'], 100.0)
        self.assertEqual(popularity['selection_pct'], 100.0)
        self.assertEqual(popularity['max_points'], 2)
        self.assertEqual(popularity['point_distribution'], [
            {'points': 1, 'count': 2, 'pct': 50.0},
            {'points': 2, 'count': 2, 'pct': 50.0},
        ])

    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    def test_popularity_tree_merges_same_position_nodes_into_choice_options(self, mock_provider_cls):
        mock_provider_cls.return_value.merge_into_node.side_effect = (
            lambda node, class_name='', spec_name='': node
        )
        mock_provider_cls.return_value.get_full_tree_nodes.return_value = [
            {
                'node_id': 90,
                'talent_id': 90,
                'spell_id': 900,
                'name': '共同父节点',
                'icon': 'parent_icon',
                'tree_type': 'spec',
                'row': 3,
                'column': 5,
                'db2_subtree_id': 0,
            },
            {
                'node_id': 100,
                'talent_id': 100,
                'spell_id': 1000,
                'name': '二选一A',
                'icon': 'a_icon',
                'tree_type': 'spec',
                'row': 4,
                'column': 5,
                'db2_subtree_id': 0,
                'parents': [90],
            },
            {
                'node_id': 101,
                'talent_id': 101,
                'spell_id': 1001,
                'name': '二选一B',
                'icon': 'b_icon',
                'tree_type': 'spec',
                'row': 4,
                'column': 5,
                'db2_subtree_id': 0,
                'parents': [90],
            },
            {
                'node_id': 200,
                'talent_id': 200,
                'spell_id': 2000,
                'name': '普通节点',
                'icon': 'normal_icon',
                'tree_type': 'spec',
                'row': 5,
                'column': 5,
                'db2_subtree_id': 0,
            },
        ]

        talent_tree = _compute_talent_popularity_tree(
            records=[
                {
                    'talents_json': [
                        {'node_id': 100, 'talent_id': 100, 'spell_id': 1000, 'name': '二选一A', 'tree_type': 'spec', 'row': 4, 'column': 5, 'points': 1},
                        {'node_id': 200, 'talent_id': 200, 'spell_id': 2000, 'name': '普通节点', 'tree_type': 'spec', 'row': 5, 'column': 5, 'points': 1},
                    ],
                    'gear_json': [],
                    'faction': 'Alliance',
                },
                {
                    'talents_json': [
                        {'node_id': 101, 'talent_id': 101, 'spell_id': 1001, 'name': '二选一B', 'tree_type': 'spec', 'row': 4, 'column': 5, 'points': 1},
                        {'node_id': 200, 'talent_id': 200, 'spell_id': 2000, 'name': '普通节点', 'tree_type': 'spec', 'row': 5, 'column': 5, 'points': 1},
                    ],
                    'gear_json': [],
                    'faction': 'Alliance',
                },
            ],
            class_name='Monk',
            spec_name='Windwalker',
            top_n=10,
        )

        nodes = talent_tree['render_model']['nodes']
        positions = [(n.get('tree_type'), n.get('db2_subtree_id'), n.get('row'), n.get('column')) for n in nodes]
        self.assertEqual(len(positions), len(set(positions)))
        choice_node = next(n for n in nodes if n.get('row') == 4 and n.get('column') == 5)
        self.assertTrue(choice_node['is_choice_node'])
        self.assertEqual(len(choice_node['choice_options']), 2)
        self.assertTrue(all('description' in option for option in choice_node['choice_options']))
        self.assertTrue(all('description_zh' in option for option in choice_node['choice_options']))
        self.assertEqual(choice_node['name'], '二选一A')
        self.assertEqual(choice_node['usage_pct'], 50.0)
        self.assertEqual(
            [option['usage_pct'] for option in choice_node['choice_options']],
            [50.0, 50.0],
        )
        rendered_choice_node = next(
            node
            for tree in talent_tree['render_model']['trees']
            for node in tree['nodes']
            if node.get('row') == 4 and node.get('column') == 5
        )
        self.assertEqual(rendered_choice_node['usage_pct'], 50.0)
        self.assertEqual(
            [option['usage_pct'] for option in rendered_choice_node['choice_options']],
            [50.0, 50.0],
        )

    @patch('botend.services.spec_stats_service.TalentBuildCodeDecoder.decode_node_states')
    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    def test_popularity_tree_decodes_embedded_choice_options_from_build_code(self, mock_provider_cls, mock_decode):
        choice_node = {
            'node_id': 100,
            'talent_id': 10,
            'spell_id': 1000,
            'name': '二选一天赋',
            'tree_type': 'class',
            'row': 4,
            'column': 5,
            'is_choice_node': True,
            'choice_options': [
                {'node_id': 101, 'talent_id': 11, 'spell_id': 1001, 'name': '选项 A'},
                {'node_id': 102, 'talent_id': 12, 'spell_id': 1002, 'name': '选项 B'},
            ],
        }
        provider = mock_provider_cls.return_value
        provider.merge_into_node.side_effect = lambda node, class_name='', spec_name='': node
        provider.get_full_tree_nodes.return_value = [choice_node]
        provider.get_decoder_node_list.return_value = [choice_node]
        mock_decode.side_effect = lambda build_code, decoder_nodes: {
            'class:100': {
                'selected': True,
                'is_choice_node': True,
                'choice_selection': 0 if build_code == 'build-a' else 1,
                'points': 1,
            },
        }

        tree = _compute_talent_popularity_tree(
            records=[
                {
                    'talent_build_code': 'build-a',
                    'talents_json': [{'node_id': 100, 'talent_id': 100, 'spell_id': 100, 'tree_type': 'class', 'points': 1}],
                },
                {
                    'talent_build_code': 'build-b',
                    'talents_json': [{'node_id': 100, 'talent_id': 100, 'spell_id': 100, 'tree_type': 'class', 'points': 1}],
                },
                {
                    'talent_build_code': 'build-b',
                    'talents_json': [{'node_id': 100, 'talent_id': 100, 'spell_id': 100, 'tree_type': 'class', 'points': 1}],
                },
            ],
            class_name='Warrior', spec_name='Fury', top_n=10,
        )

        rendered_choice = tree['render_model']['trees'][0]['nodes'][0]
        self.assertEqual(rendered_choice['name'], '选项 B')
        self.assertEqual(rendered_choice['spell_id'], 1002)
        self.assertEqual(rendered_choice['count'], 2)
        self.assertEqual(rendered_choice['usage_pct'], 66.7)
        self.assertEqual(rendered_choice['pct'], 66.7)
        self.assertEqual(
            [(option['name'], option['count'], option['usage_pct']) for option in rendered_choice['choice_options']],
            [('选项 B', 2, 66.7), ('选项 A', 1, 33.3)],
        )

    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    def test_popularity_tree_does_not_mark_duplicate_source_rows_as_choice(self, mock_provider_cls):
        mock_provider_cls.return_value.merge_into_node.side_effect = (
            lambda node, class_name='', spec_name='': node
        )
        mock_provider_cls.return_value.get_full_tree_nodes.return_value = [
            {
                'node_id': 90,
                'talent_id': 90,
                'spell_id': 900,
                'name': '父节点',
                'icon': 'parent_icon',
                'tree_type': 'spec',
                'row': 3600,
                'column': 11400,
                'db2_subtree_id': 0,
                'source': 'db2_backfill',
            },
            {
                'node_id': 96170,
                'talent_id': 96170,
                'spell_id': 96170,
                'display_spell_id': 108199,
                'name': '血魔之握-旧源',
                'icon': 'old_icon',
                'tree_type': 'spec',
                'row': 4200,
                'column': 11400,
                'db2_subtree_id': 0,
                'parents': [90],
                'source': 'dungeon_ranking',
            },
            {
                'node_id': 96170,
                'talent_id': 76042,
                'spell_id': 108199,
                'display_spell_id': 108199,
                'name': '血魔之握',
                'icon': 'db2_icon',
                'tree_type': 'spec',
                'row': 4200,
                'column': 11400,
                'db2_subtree_id': 0,
                'parents': [90],
                'source': 'db2_backfill',
            },
            {
                'node_id': 136213,
                'talent_id': 76042,
                'spell_id': 1263569,
                'display_spell_id': 1263569,
                'name': '憎恶附肢',
                'icon': 'choice_icon',
                'tree_type': 'spec',
                'row': 4200,
                'column': 11400,
                'db2_subtree_id': 0,
                'parents': [90],
                'source': 'db2_backfill',
            },
            {
                'node_id': 200,
                'talent_id': 200,
                'spell_id': 2000,
                'name': '普通节点',
                'icon': 'normal_icon',
                'tree_type': 'spec',
                'row': 4800,
                'column': 11400,
                'db2_subtree_id': 0,
            },
        ]

        talent_tree = _compute_talent_popularity_tree(
            records=[{
                'talents_json': [
                    {'node_id': 96170, 'spell_id': 108199, 'tree_type': 'spec', 'points': 1},
                    {'node_id': 200, 'spell_id': 2000, 'tree_type': 'spec', 'points': 1},
                ],
                'gear_json': [],
                'faction': 'Alliance',
            }],
            class_name='DeathKnight',
            spec_name='Blood',
            top_n=10,
        )

        nodes = talent_tree['render_model']['nodes']
        blood_grip = next(n for n in nodes if n.get('row') == 4200 and n.get('column') == 11400)
        self.assertTrue(blood_grip['is_choice_node'])
        self.assertEqual(len(blood_grip['choice_options']), 2)
        self.assertEqual(
            sorted(option['spell_id'] for option in blood_grip['choice_options']),
            [108199, 1263569],
        )
        self.assertNotIn(96170, [option['spell_id'] for option in blood_grip['choice_options']])

    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    def test_popularity_tree_filters_other_spec_components_before_position_merge(self, mock_provider_cls):
        mock_provider_cls.return_value.merge_into_node.side_effect = (
            lambda node, class_name='', spec_name='': node
        )
        mock_provider_cls.return_value.get_full_tree_nodes.return_value = [
            {
                'node_id': 10,
                'talent_id': 100,
                'spell_id': 1000,
                'name': 'Frost Strike',
                'icon': 'frost_icon',
                'tree_type': 'spec',
                'row': 1200,
                'column': 12600,
                'db2_subtree_id': 0,
                'parents': [],
            },
            {
                'node_id': 20,
                'talent_id': 200,
                'spell_id': 2000,
                'name': 'Heart Strike',
                'icon': 'blood_icon',
                'tree_type': 'spec',
                'row': 1200,
                'column': 12600,
                'db2_subtree_id': 0,
                'parents': [],
            },
            {
                'node_id': 21,
                'talent_id': 201,
                'spell_id': 2001,
                'name': 'Marrowrend',
                'icon': 'blood_child_icon',
                'tree_type': 'spec',
                'row': 1800,
                'column': 12000,
                'db2_subtree_id': 0,
                'parents': [20],
            },
            {
                'node_id': 30,
                'talent_id': 300,
                'spell_id': 3000,
                'name': 'Outbreak',
                'icon': 'unholy_icon',
                'tree_type': 'spec',
                'row': 1200,
                'column': 12600,
                'db2_subtree_id': 0,
                'parents': [],
            },
        ]

        talent_tree = _compute_talent_popularity_tree(
            records=[{
                'talents_json': [
                    {'node_id': 20, 'talent_id': 200, 'spell_id': 2000, 'name': 'Heart Strike', 'tree_type': 'spec', 'row': 1200, 'column': 12600, 'points': 1},
                    {'node_id': 21, 'talent_id': 201, 'spell_id': 2001, 'name': 'Marrowrend', 'tree_type': 'spec', 'row': 1800, 'column': 12000, 'points': 1},
                ],
                'gear_json': [],
                'faction': 'Alliance',
            }],
            class_name='DeathKnight',
            spec_name='Blood',
            top_n=10,
        )

        nodes = talent_tree['render_model']['nodes']
        first_node = next(n for n in nodes if n.get('row') == 1200 and n.get('column') == 12600)
        self.assertEqual(first_node['name'], 'Heart Strike')
        self.assertFalse(first_node['is_choice_node'])
        self.assertEqual(first_node['choice_options'], [])
        self.assertEqual(
            sorted(n.get('name') for n in nodes if n.get('tree_type') == 'spec'),
            ['Heart Strike', 'Marrowrend'],
        )

    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    def test_popularity_tree_preserves_apex_points_from_metadata_bottom_node(self, mock_provider_cls):
        mock_provider_cls.return_value.merge_into_node.side_effect = (
            lambda node, class_name='', spec_name='': node
        )
        mock_provider_cls.return_value.get_full_tree_nodes.return_value = [
            {
                'node_id': 137002,
                'talent_id': 110412,
                'spell_id': 1269310,
                'name': '怒火狂战',
                'icon': 'inv12_apextalent_warrior_rampagingberserker2',
                'tree_type': 'spec',
                'row': 10000,
                'column': 12000,
                'max_points': 4,
                'is_apex_talent': True,
                'apex_entries': [
                    {'node_id': 137004, 'talent_id': 110412, 'spell_id': 1269308, 'max_points': 1},
                    {'node_id': 137003, 'talent_id': 110412, 'spell_id': 1269309, 'max_points': 2},
                    {'node_id': 137002, 'talent_id': 110412, 'spell_id': 1269310, 'max_points': 1},
                ],
            },
        ]

        talent_tree = _compute_talent_popularity_tree(
            records=[{
                'talents_json': [
                    {
                        'node_id': 137002,
                        'talent_id': 110412,
                        'spell_id': 1269310,
                        'name': '怒火狂战',
                        'tree_type': 'spec',
                        'row': 10000,
                        'column': 12000,
                        'points': 1,
                        'max_points': 1,
                    },
                ],
                'gear_json': [],
                'faction': 'Alliance',
            }],
            class_name='Warrior',
            spec_name='Fury',
            top_n=10,
        )

        spec_tree = next(tree for tree in talent_tree['render_model']['trees'] if tree['tree_type'] == 'spec')
        apex_node = next(node for node in spec_tree['nodes'] if node.get('talent_id') == 110412)
        self.assertTrue(apex_node['is_apex_talent'])
        self.assertEqual(apex_node['points'], 4)
        self.assertEqual(apex_node['max_points'], 4)
        self.assertEqual(spec_tree['point_pools']['apex']['points'], 4)
        self.assertEqual(spec_tree['point_pools']['apex']['max_points'], 4)

    @patch('botend.services.spec_stats_service.WowTalentNodeMetadata')
    @patch('botend.services.spec_stats_service.connection')
    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    def test_popularity_tree_renders_two_hero_subtrees_stacked(self, mock_provider_cls, mock_connection, mock_metadata):
        mock_metadata.objects.filter.return_value.exclude.return_value.values_list.return_value = []
        mock_cursor = mock_connection.cursor.return_value.__enter__.return_value
        mock_cursor.fetchall.side_effect = [
            [(None, 'Deathbringer')],
            [(None, 'Rider of the Apocalypse')],
        ]
        mock_provider_cls.return_value.merge_into_node.side_effect = (
            lambda node, class_name='', spec_name='': node
        )
        mock_provider_cls.return_value.get_full_tree_nodes.return_value = [
            {'spell_id': 1001, 'talent_id': 1001, 'name': '职业', 'tree_type': 'class', 'row': 1000, 'column': 1000},
            {'spell_id': 2001, 'talent_id': 2001, 'name': '英雄一', 'tree_type': 'hero', 'db2_subtree_id': 33, 'row': 1000, 'column': 5000},
            {'spell_id': 2002, 'talent_id': 2002, 'name': '英雄二', 'tree_type': 'hero', 'db2_subtree_id': 31, 'row': 1000, 'column': 9000},
            {'spell_id': 3001, 'talent_id': 3001, 'name': '专精', 'tree_type': 'spec', 'row': 1000, 'column': 13000},
        ]

        talent_tree = _compute_talent_popularity_tree(
            records=[{
                'talents_json': [
                    {'spell_id': 1001, 'talent_id': 1001, 'name': '职业', 'tree_type': 'class', 'row': 1000, 'column': 1000},
                    {'spell_id': 2001, 'talent_id': 2001, 'name': '英雄一', 'tree_type': 'hero', 'db2_subtree_id': 33, 'row': 1000, 'column': 5000},
                    {'spell_id': 2002, 'talent_id': 2002, 'name': '英雄二', 'tree_type': 'hero', 'db2_subtree_id': 31, 'row': 1000, 'column': 9000},
                    {'spell_id': 3001, 'talent_id': 3001, 'name': '专精', 'tree_type': 'spec', 'row': 1000, 'column': 13000},
                ],
            }],
            class_name='DeathKnight',
            spec_name='Blood',
            top_n=10,
        )

        trees = talent_tree['render_model']['trees']
        self.assertEqual([tree['tree_type'] for tree in trees], ['class', 'hero', 'hero', 'spec'])
        self.assertEqual([tree['title'] for tree in trees], ['职业天赋', '死亡使者', '萨莱因', '专精天赋'])
        hero_panels = [tree['panel'] for tree in trees if tree['tree_type'] == 'hero']
        self.assertEqual(hero_panels[0]['x'], hero_panels[1]['x'])
        self.assertLess(hero_panels[0]['y'], hero_panels[1]['y'])

    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    def test_dungeon_stats_template_renders_popularity_talent_tree(self, mock_provider_cls):
        mock_provider_cls.return_value.merge_into_node.side_effect = (
            lambda node, class_name='', spec_name='': node
        )
        mock_provider_cls.return_value.get_full_tree_nodes.return_value = [
            {
                'spell_id': 1010,
                'talent_id': 10,
                'name': '起点',
                'tree_type': 'spec',
                'row': 1,
                'column': 2,
            },
            {
                'spell_id': 2020,
                'talent_id': 20,
                'name': '热门节点',
                'tree_type': 'spec',
                'row': 3,
                'column': 2,
                'max_points': 2,
                'parents': [10],
            },
        ]
        talent_tree = _compute_talent_popularity_tree(
            records=[
                {
                    'talents_json': [
                        {
                            'spell_id': 1010,
                            'talent_id': 10,
                            'name': '起点',
                            'tree_type': 'spec',
                            'row': 1,
                            'column': 2,
                        },
                        {
                            'spell_id': 2020,
                            'talent_id': 20,
                            'name': '热门节点',
                            'tree_type': 'spec',
                            'row': 3,
                            'column': 2,
                            'points': 1,
                            'max_points': 2,
                            'parents': [10],
                        },
                    ],
                    'gear_json': [],
                    'faction': 'Alliance',
                },
            ],
            class_name='Monk',
            spec_name='Windwalker',
            top_n=10,
        )

        html = render_to_string(
            'portal/spec_detail/dungeon_stats.html',
            {
                'class_name': 'Monk',
                'spec_name': 'Windwalker',
                'nav': {
                    'class_name': 'Monk',
                    'spec_name': 'Windwalker',
                    'class_cn': '武僧',
                    'spec_cn': '踏风',
                    'spec_icon': 'ability_monk_flyingdragonkick',
                    'role': 'dps',
                },
                'dungeon_detail': {
                    'dungeon_name': '回响之城',
                    'sample_size': 1,
                    'talent_popularity_tree': talent_tree,
                    'talent_usage': [],
                },
            },
        )

        self.assertIn('热门天赋树', html)
        self.assertIn('class="talent-render-stage"', html)
        self.assertIn('data-parent-key="spec:10"', html)
        self.assertIn('data-child-key="spec:20"', html)
        self.assertIn('热门节点', html)
        self.assertIn('多级天赋分别显示投入 1 点、2 点等各档位的真实选择率', html)
        self.assertIn('<span>1点 100.0%</span><span>2点 0.0%</span>', html)
        self.assertIn('选过 100.0%（1 人）', html)
        self.assertIn('1 点：100.0%（1 人）', html)
        self.assertIn('2 点：0.0%（0 人）', html)

    @patch('botend.services.spec_stats_service.WowTalentNodeMetadata')
    @patch('botend.services.spec_stats_service.TalentMetadataProvider')
    def test_raid_stats_template_renders_popularity_talent_tree(self, mock_provider_cls, mock_metadata_model):
        mock_provider_cls.return_value.merge_into_node.side_effect = (
            lambda node, class_name='', spec_name='': node
        )
        mock_provider_cls.return_value.get_full_tree_nodes.return_value = [
            {
                'spell_id': 3030,
                'talent_id': 30,
                'name': '团本前置',
                'tree_type': 'hero',
                'db2_subtree_id': 64,
                'row': 1,
                'column': 2,
            },
            {
                'spell_id': 4040,
                'talent_id': 40,
                'name': '团本热门节点',
                'tree_type': 'hero',
                'db2_subtree_id': 64,
                'row': 2,
                'column': 2,
                'parents': [30],
            },
        ]
        talent_tree = _compute_talent_popularity_tree(
            records=[
                {
                    'talents_json': [
                        {
                            'spell_id': 3030,
                            'talent_id': 30,
                            'name': '团本前置',
                            'tree_type': 'hero',
                            'row': 1,
                            'column': 2,
                        },
                        {
                            'spell_id': 4040,
                            'talent_id': 40,
                            'name': '团本热门节点',
                            'tree_type': 'hero',
                            'row': 2,
                            'column': 2,
                            'points': 1,
                            'parents': [30],
                        },
                    ],
                    'gear_json': [],
                    'faction': 'Alliance',
                },
            ],
            class_name='Monk',
            spec_name='Windwalker',
            top_n=10,
        )

        html = render_to_string(
            'portal/spec_detail/raid_stats.html',
            {
                'class_name': 'Monk',
                'spec_name': 'Windwalker',
                'nav': {
                    'class_name': 'Monk',
                    'spec_name': 'Windwalker',
                    'class_cn': '武僧',
                    'spec_cn': '踏风',
                    'spec_icon': 'ability_monk_flyingdragonkick',
                    'role': 'dps',
                },
                'boss_detail': {
                    'boss_name': '测试首领',
                    'sample_size': 1,
                    'talent_popularity_tree': talent_tree,
                    'talent_usage': [],
                },
            },
        )

        self.assertIn('热门天赋树', html)
        self.assertIn('class="talent-render-stage"', html)
        self.assertIn('data-parent-key="hero:30"', html)
        self.assertIn('data-child-key="hero:40"', html)
        self.assertIn('团本热门节点', html)
        self.assertIn('100.0%', html)

class SpecStatsTalentBuildDiffTooltipTemplateTests(SimpleTestCase):
    def test_stats_templates_require_rebuilt_log_talent_analysis(self):
        """旧快照的角色字符串不能冒充战斗日志模板。"""
        for template_name, detail_key in [
            ('portal/spec_detail/dungeon_stats.html', 'dungeon_detail'),
            ('portal/spec_detail/raid_stats.html', 'boss_detail'),
        ]:
            html = render_to_string(template_name, {
                'class_name': 'Monk', 'spec_name': 'Windwalker',
                'selected_dungeon_id': '1',
                detail_key: {
                    'sample_size': 3,
                    'talent_build_popularity': {
                        'total': 3, 'template_code': 'OLD_PROFILE_CODE',
                        'hero_groups': [{'builds': [{'code': 'OLD_PROFILE_CODE'}]}],
                    },
                },
            })
            self.assertIn('日志天赋模板等待后台重新聚合', html)
            self.assertNotIn('OLD_PROFILE_CODE', html)

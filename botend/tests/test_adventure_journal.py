"""冒险手册难度、职责、同步原子性及公开页面回归。"""
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from html import escape
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import requests
from django.core.management import call_command
from django.test import TestCase, SimpleTestCase
from django.utils import timezone

from botend.journal_models import JournalEncounter, JournalInstance, JournalRelease, JournalState
from botend.models import WowItemSnapshot
from botend.services.journal_service import allowed_difficulties, compile_journal, section_tree, sync_journal
from botend.services.journal_source import TABLES, WagoJournalSource, latest_retail_build
from botend.services.journal_text import JournalText, difficulty_text
from botend.services.journal_items import supplement_items
from botend.tests.journal_snapshot_fixtures import isolate_journal_snapshots, warm_journal


def fixture():
    tables = {name: [] for name in TABLES}
    tables.update({
        'JournalInstance': [{'ID': '10', 'Name_lang': '测试副本', 'Description_lang': '副本背景', 'MapID': '20'}],
        'JournalEncounter': [{'ID': '30', 'JournalInstanceID': '10', 'Name_lang': '测试首领',
                              'Description_lang': '首领背景', 'OrderIndex': '1', 'FirstSectionID': '40', 'Flags': '0'}],
        'JournalEncounterSection': [
            {'ID': '40', 'JournalEncounterID': '30', 'Title_lang': '坦克', 'BodyText_lang': '交替承受重击',
             'FirstChildSectionID': '0', 'NextSiblingSectionID': '41', 'Type': '3', 'IconFlags': '1', 'Flags': '0', 'SpellID': '0'},
            {'ID': '41', 'JournalEncounterID': '30', 'Title_lang': '第一阶段', 'BodyText_lang': '躲避地面伤害',
             'FirstChildSectionID': '42', 'NextSiblingSectionID': '43', 'Type': '0', 'IconFlags': '0', 'Flags': '0', 'SpellID': '0'},
            {'ID': '42', 'JournalEncounterID': '30', 'Title_lang': '英雄技能', 'BodyText_lang': '英雄特有机制',
             'FirstChildSectionID': '0', 'NextSiblingSectionID': '0', 'Type': '2', 'IconFlags': '4', 'Flags': '2', 'SpellID': '100'},
            {'ID': '43', 'JournalEncounterID': '30', 'Title_lang': '治疗者', 'BodyText_lang': '及时抬血',
             'FirstChildSectionID': '0', 'NextSiblingSectionID': '0', 'Type': '3', 'IconFlags': '4', 'Flags': '0', 'SpellID': '0'},
        ],
        'JournalEncounterItem': [
            {'ID': '50', 'JournalEncounterID': '30', 'ItemID': '60', 'Flags': '2', 'DifficultyMask': '1', 'FactionMask': '-1'},
            {'ID': '51', 'JournalEncounterID': '30', 'ItemID': '61', 'Flags': '2', 'DifficultyMask': '2', 'FactionMask': '-2'},
            {'ID': '52', 'JournalEncounterID': '30', 'ItemID': '62', 'Flags': '1', 'FactionMask': '-1'},
        ],
        'JournalSectionXDifficulty': [{'ID': '1', 'JournalEncounterSectionID': '42', 'DifficultyID': '2'}],
        'JournalItemXDifficulty': [{'ID': '1', 'JournalEncounterItemID': '51', 'DifficultyID': '2'}],
        'JournalTier': [{'ID': '70', 'Name_lang': '资料片', 'Expansion': '1200'}],
        'JournalTierXInstance': [{'ID': '1', 'JournalInstanceID': '10', 'JournalTierID': '70'}],
        'Map': [{'ID': '20', 'InstanceType': '1'}],
        'MapDifficulty': [{'ID': '1', 'MapID': '20', 'DifficultyID': '1'}, {'ID': '2', 'MapID': '20', 'DifficultyID': '2'}],
        'Difficulty': [{'ID': '1', 'Name_lang': '普通', 'OldEnumValue': '0', 'OrderIndex': '1', 'ItemContext': '1'},
                       {'ID': '2', 'Name_lang': '英雄', 'OldEnumValue': '1', 'OrderIndex': '2', 'ItemContext': '2', 'FallbackDifficultyID': '1'}],
        'Item': [{'ID': '60', 'ClassID': '4', 'InventoryType': '12'}, {'ID': '61', 'ClassID': '4', 'InventoryType': '1'}],
        'ItemSparse': [{'ID': '60', 'Display_lang': '普通饰品', 'InventoryType': '12', 'OverallQualityID': '3', 'AllowableClass': '-1'},
                       {'ID': '61', 'Display_lang': '英雄头盔', 'InventoryType': '1', 'OverallQualityID': '4', 'AllowableClass': '1'}],
    })
    return tables


class JournalCompilationTests(SimpleTestCase):
    def test_unlisted_instance_is_not_published(self):
        tables = fixture()
        tables['JournalInstance'].append({**tables['JournalInstance'][0], 'ID': '999'})
        rows, _, report = compile_journal(tables)
        self.assertEqual([r['id'] for r in rows], [10])
        self.assertEqual(report['excluded_unlisted_instances'], [999])

    def test_world_group_uses_normal_loot_context_without_borrowed_raid_difficulties(self):
        tables = fixture()
        tables['JournalInstance'][0]['Flags'] = '2'
        tables['Difficulty'].append({'ID': '14', 'Name_lang': '普通', 'OrderIndex': '3', 'OldEnumValue': '-1'})
        tables['JournalEncounterItem'][0]['Flags'] = '0'
        rows, _, _ = compile_journal(tables)
        self.assertEqual(rows[0]['kind'], 'world')
        self.assertEqual(rows[0]['difficulty_ids'], [14])
        self.assertEqual(rows[0]['encounters'][0]['loot'][0]['difficulty_ids'], [14])

    def test_hidden_picker_with_per_boss_difficulty_limits_is_not_world_group(self):
        tables = fixture()
        tables['JournalInstance'][0]['Flags'] = '2'
        tables['JournalEncounter'][0].update(Flags='2', DifficultyMask='1')
        rows, _, _ = compile_journal(tables)
        self.assertEqual(rows[0]['kind'], 'dungeon')
        self.assertEqual(rows[0]['difficulty_ids'], [1])

    def test_complete_tree_roles_loot_and_difficulty(self):
        rows, _, report = compile_journal(fixture())
        boss = rows[0]['encounters'][0]
        self.assertEqual(report['sections'], 4)
        self.assertEqual(report['loot'], 2)
        self.assertEqual(boss['sections'][2]['parent'], 41)
        self.assertEqual(boss['sections'][2]['difficulty_ids'], [2])
        self.assertEqual(boss['sections'][0]['roles'], ['tank'])
        self.assertEqual(boss['loot'][0]['difficulty_ids'], [1])
        self.assertEqual(boss['loot'][1]['difficulty_ids'], [2])

    def test_explicit_difficulty_relation_overrides_legacy_mask(self):
        row = {'ID': '1', 'Flags': '2', 'DifficultyMask': '1'}
        self.assertEqual(allowed_difficulties(row, {1: [{'DifficultyID': 2}]}, [1, 2], {}), [2])

    def test_encounter_difficulty_limits_its_skills_and_drops(self):
        tables = fixture()
        tables['JournalEncounter'][0].update(Flags='2', DifficultyMask='1')
        tables['JournalEncounterXDifficulty'] = [{'ID': '1', 'JournalEncounterID': '30', 'DifficultyID': '2'}]
        rows, _, _ = compile_journal(tables)
        boss = rows[0]['encounters'][0]
        self.assertEqual(boss['difficulty_ids'], [2])
        self.assertEqual(boss['sections'][0]['difficulty_ids'], [2])
        self.assertEqual(boss['loot'][0]['difficulty_ids'], [])

    def test_parent_exclusion_propagates_to_child(self):
        tables = fixture()
        tables['JournalEncounterSection'][1]['Flags'] = '2'
        tables['JournalEncounterSection'][1]['DifficultyMask'] = '1'
        rows, _, _ = compile_journal(tables)
        self.assertEqual(rows[0]['encounters'][0]['sections'][2]['difficulty_ids'], [])

    def test_cycle_rejected(self):
        with self.assertRaises(ValueError):
            section_tree([{'ID': 1, 'NextSiblingSectionID': 1}], 1)

    def test_missing_tree_node_rejected(self):
        with self.assertRaises(ValueError):
            section_tree([{'ID': 1, 'FirstChildSectionID': 2}], 1)

    def test_missing_item_report_is_exhaustive(self):
        tables = fixture()
        tables['ItemSparse'] = []
        _, _, report = compile_journal(tables)
        self.assertEqual(report['missing_item_ids'], [60, 61])

    def test_difficulty_specific_inline_text(self):
        self.assertEqual(difficulty_text('基础$[!16史诗$]机制', 1), '基础机制')
        self.assertEqual(difficulty_text('基础$[!16史诗$]机制', 16), '基础史诗机制')
        self.assertEqual(difficulty_text('$[!15英雄尾段', 1), '')

    def test_difficulty_conditions_preserve_bracketed_links_and_nested_blocks(self):
        text = '前$[!16[技能]$[!16强化$]尾$]后$[!15英雄$]'
        self.assertEqual(difficulty_text(text, 16), '前[技能]强化尾后')
        self.assertEqual(difficulty_text(text, 15), '前后英雄')
        self.assertEqual(difficulty_text('$[!2, 8共同机制$]', 8), '共同机制')

    def test_difficulty_choices_preserve_mechanics_and_nested_links(self):
        text = '发射$?DIFF15|DIFF16[两枚[飞弹]][一枚飞弹]。$?DIFF16[至少5人][]'
        self.assertEqual(difficulty_text(text, 16), '发射两枚[飞弹]。至少5人')
        self.assertEqual(difficulty_text(text, 14), '发射一枚飞弹。')
        self.assertEqual(difficulty_text('$?diff16[史诗]?diff15[英雄][普通]', 15), '英雄')

    def test_spell_description_and_journal_addendum_are_both_included(self):
        tables = fixture()
        tables['Spell'] = [{'ID': '100', 'Description_lang': '技能主说明。'}]
        rows, _, _ = compile_journal(tables)
        text = rows[0]['encounters'][0]['sections'][2]['descriptions']['2']
        self.assertEqual(text, '技能主说明。\n\n英雄特有机制')

    def test_spell_name_replaces_internal_section_placeholder_title(self):
        tables = fixture()
        tables['JournalEncounterSection'][2]['Title_lang'] = '第14部分'
        tables['SpellName'] = [{'ID': '100', 'Name_lang': '正式技能名称'}]
        rows, _, _ = compile_journal(tables)
        self.assertEqual(rows[0]['encounters'][0]['sections'][2]['title'], '正式技能名称')

    def test_role_bullets_are_plain_readable_text(self):
        text, unresolved = JournalText(fixture()).resolve('$bullet;打断技能\n$bullet;离开火焰', 0, 1)
        self.assertEqual(text, '• 打断技能\n• 离开火焰')
        self.assertEqual(unresolved, [])

    def test_spell_values_follow_exact_difficulty_and_fallback(self):
        tables = fixture()
        tables['SpellEffect'] = [
            {'ID': 1, 'SpellID': 100, 'EffectIndex': 0, 'DifficultyID': 1, 'EffectBasePointsF': 20},
            {'ID': 2, 'SpellID': 100, 'EffectIndex': 0, 'DifficultyID': 2, 'EffectBasePointsF': 40},
        ]
        resolver = JournalText(tables)
        self.assertEqual(resolver.resolve('造成$s1点伤害', 100, 2), ('造成40点伤害', []))
        self.assertEqual(resolver.resolve('造成$s1点伤害', 100, 1), ('造成20点伤害', []))

    def test_unknown_scaling_never_becomes_zero_damage(self):
        tables = fixture()
        tables['SpellEffect'] = [{'ID': 1, 'SpellID': 100, 'EffectIndex': 0, 'DifficultyID': 0,
                                  'EffectBasePointsF': 0, 'Coefficient': 1.5}]
        text, unresolved = JournalText(tables).resolve('造成$s1点伤害', 100, 2)
        self.assertNotIn('0点', text)
        self.assertEqual(unresolved, ['$s1'])

    def test_fixed_slow_and_radius_are_resolved_without_runtime_damage_scaling(self):
        tables = fixture()
        tables['SpellEffect'] = [
            {'ID': 1, 'SpellID': 100, 'EffectIndex': 0, 'DifficultyID': 0, 'Effect': 2,
             'EffectBasePointsF': 1.5, 'GroupSizeBasePointsCoefficient': 1, 'EffectRadiusIndex_0': 0, 'EffectRadiusIndex_1': 8},
            {'ID': 2, 'SpellID': 100, 'EffectIndex': 1, 'DifficultyID': 0, 'Effect': 6, 'EffectAura': 33,
             'EffectBasePointsF': -40, 'GroupSizeBasePointsCoefficient': 1}]
        tables['SpellRadius'] = [{'ID': 8, 'Radius': 5}]
        resolver = JournalText(tables)
        self.assertEqual(resolver.resolve('范围$A1码，减速$s2%', 100, 2), ('范围5码，减速40%', []))
        self.assertEqual(resolver.resolve('范围$a1码', 100, 2), ('范围5码', []))
        self.assertIn('动态', resolver.resolve('伤害$s1', 100, 2)[0])

    def test_signed_values_are_preserved_inside_expressions(self):
        tables = fixture()
        tables['SpellEffect'] = [{'ID': 1, 'SpellID': 100, 'EffectIndex': 0, 'DifficultyID': 0,
                                  'EffectBasePointsF': -25}]
        resolver = JournalText(tables)
        self.assertEqual(resolver.resolve('降低$s1%，数值${-$s1}', 100, 1), ('降低25%，数值25', []))

    def test_text_links_and_markup_are_not_executable(self):
        text, _ = JournalText(fixture()).resolve('|cFF2959D3|Hspell:100|h[技能]|h|r<script>alert(1)</script>', 0, 1)
        self.assertNotIn('<script>', text)
        self.assertIn('[技能]', text)


class JournalInitialItemDisplayTests(TestCase):
    """首屏基础身份直接读取中央事实，不依赖完整 tooltip 或外源补取。"""

    def setUp(self):
        isolate_journal_snapshots(self)
        warm_journal(complete_profile=True)

    def source_response(self):
        """Render the real source projection, not a pretend published snapshot.

        Incomplete identities/tooltips remain testable before the strict gate.
        """
        from django.template.loader import render_to_string
        from botend.portal.adventure_journal import build_loot_projection, instance_source
        instance = self.encounter.instance
        release = instance.release
        projection = build_loot_projection(release, 10, list(instance.encounters.all()),
                                           1, instance_source(release, 10))
        for row in projection['loot']:
            row['visible'] = True
        context = {**projection, 'loot_catalog': projection['loot'], 'tab': 'loot',
                   'instance': instance.payload, 'difficulty': 1, 'source': instance_source(release, 10)}
        from django.http import HttpResponse
        response = HttpResponse(render_to_string('portal/adventure_journal_detail.html', context))
        response.context = context
        return response

    @classmethod
    def setUpTestData(cls):
        rows, catalog, _report = compile_journal(fixture())
        instance_payload = deepcopy(rows[0])
        encounter_payload = instance_payload.pop('encounters')[0]
        encounter_payload['loot'][0].update(
            name='Original Trinket', source='wago-enUS', icon=123456,
        )
        release = JournalRelease.objects.create(
            build='12.1.0.69587', status='completed', manifest={'catalog': catalog},
        )
        JournalState.objects.create(active_release=release)
        instance = JournalInstance.objects.create(
            release=release, journal_id=10, name=instance_payload['name'],
            kind=instance_payload['kind'], payload=instance_payload,
        )
        cls.encounter = JournalEncounter.objects.create(
            instance=instance, journal_id=30, name=encounter_payload['name'],
            payload=encounter_payload,
        )
        cls.item = WowItemSnapshot.objects.create(
            item_id=60, name='Central Trinket', name_zh='中央中文饰品',
            icon='inv_trinket_test', catalog_type='equipment', inventory_type=12,
        )

    @patch('botend.services.published_wow_icons._index', return_value={'inv_trinket_test': 2})
    def test_initial_display_uses_central_identity_for_all_tooltip_states(self, _):
        from bs4 import BeautifulSoup
        from botend.models import SeasonMeta, WowItemVariantSnapshot

        original_payload = deepcopy(self.encounter.payload)
        icon_url = 'https://oss.wowdaily.cn/wow_icons_oss/small/inv_trinket_test.jpg'
        season = SeasonMeta.objects.create(
            season_key='journal-display-test', season_name='测试赛季',
            is_active=True, gear_batch_key='journal-display-test', mplus_zone_id=0, raid_zone_id=0,
        )
        for state, catalog_type in (
            ('complete', 'equipment'), ('basic', 'equipment'), ('not_equipment', 'misc'),
        ):
            with self.subTest(state=state):
                WowItemVariantSnapshot.objects.all().delete()
                if state == 'complete':
                    WowItemVariantSnapshot.objects.create(
                        item=self.item, season=season, batch_key=season.gear_batch_key,
                        variant_key='test-drop', variant_type='drop_equipment',
                        data_branch='retail', effects_json=['装备：测试特效。'],
                        game_build='', item_level=100, stats_json={'stamina': 12}, bonus_ids=[101],
                        metadata={'difficulty_drop': {
                            'schema': 1, 'difficulty_id': 1, 'item_context': 1, 'instance_id': 10,
                            'rule_build': '12.1.0.69587', 'quality': 3, 'provider': 'wago', 'bonus_ids': [101],
                        }, 'tooltip_source': {'provider': 'wowhead',
                            'url': 'https://nether.wowhead.com/tooltip/item/60?bonus=101'}},

                    )
                original_variants = list(WowItemVariantSnapshot.objects.values())
                WowItemSnapshot.objects.filter(pk=self.item.pk).update(catalog_type=catalog_type)
                # Fail closed if rendering ever starts fetching external metadata.
                with patch('requests.sessions.Session.request', side_effect=AssertionError('unexpected network')):
                    if state == 'basic':
                        from django.core.management.base import CommandError
                        with self.assertLogs('botend.services.journal_loot_snapshot', level='ERROR'), self.assertRaises(CommandError):
                            warm_journal()
                    response = self.source_response()
                self.assertEqual(response.status_code, 200)
                row = response.context['loot'][0]
                if state == 'complete':
                    self.assertTrue(row['details']['complete'])
                    self.assertEqual(row['details']['stats'], ['+12 耐力'])
                elif state == 'basic':
                    self.assertEqual(row['details']['status'], 'unresolved')
                    self.assertFalse(row['details']['complete'])
                    self.assertEqual(row['details']['stats'], [])
                    self.assertEqual(row['details']['effects'], [])
                    self.assertIsNone(row['details']['item_level'])
                else:
                    self.assertEqual(row['details']['status'], 'not_equipment')
                    self.assertFalse(row['details']['complete'])
                    self.assertEqual(row['details']['stats'], [])
                with self.subTest(projection='name'):
                    self.assertEqual(row['name'], '中央中文饰品')
                    self.assertIs(row['name_localized'], True)
                with self.subTest(projection='icon'):
                    self.assertEqual(row.get('icon_url'), icon_url)
                dom = BeautifulSoup(response.content, 'html.parser').select_one('[data-loot-id="60"]')
                with self.subTest(projection='html_name'):
                    self.assertEqual(dom.select_one('.journal-loot-link strong').text, '中央中文饰品')
                    self.assertNotIn('暂无中文名称', dom.text)
                with self.subTest(projection='html_icon'):
                    self.assertEqual(dom.select_one('.journal-loot-symbol img')['src'], icon_url)
                self.encounter.refresh_from_db()
                self.assertEqual(self.encounter.payload, original_payload)
                self.assertEqual(list(WowItemVariantSnapshot.objects.values()), original_variants)

    def test_search_matches_projected_chinese_original_english_and_id(self):
        for query in ('中央中文', 'oRiGiNaL tRiNkEt', '60'):
            with self.subTest(query=query):
                response = self.client.get('/portal/api/adventure-journal/10/', {'loot_q': query})
                self.assertEqual(response.status_code, 200)
                rows = response.json()['loot']
                self.assertEqual([row['item_id'] for row in rows], [60])
                self.assertEqual(rows[0]['name'], '中央中文饰品')
        self.assertEqual(self.client.get(
            '/portal/api/adventure-journal/10/', {'loot_q': '不存在的装备'},
        ).json()['loot'], [])

    def test_central_english_does_not_replace_journal_chinese(self):
        self.encounter.payload['loot'][0].update(name='手册中文饰品', source='wago')
        self.encounter.save(update_fields=['payload'])
        WowItemSnapshot.objects.filter(pk=self.item.pk).update(name_zh='')
        response = self.source_response()
        self.assertEqual(response.context['loot'][0]['name'], '手册中文饰品')
        self.assertNotContains(response, '暂无中文名称')

    def test_missing_central_icon_keeps_original_fdid_and_missing_name_label(self):
        from bs4 import BeautifulSoup

        # Both an English-only snapshot and a wholly absent catalog row keep the fallback.
        for missing_snapshot in (False, True):
            with self.subTest(missing_snapshot=missing_snapshot):
                if missing_snapshot:
                    self.item.delete()
                else:
                    WowItemSnapshot.objects.filter(pk=self.item.pk).update(name_zh='', icon='')
                response = self.source_response()
                dom = BeautifulSoup(response.content, 'html.parser').select_one('[data-loot-id="60"]')
                self.assertEqual(dom.select_one('.journal-loot-link strong').text, 'Original Trinket')
                self.assertIsNone(dom.select_one('img[src]'))
                self.assertEqual(response.context['loot'][0]['icon'], 123456)
                self.assertIn('暂无中文名称', dom.text)


class JournalPublicationTests(TestCase):
    def test_complete_profile_preserves_business_season_and_current_retail_branch(self):
        from botend.models import SeasonMeta, WowItemVariantSnapshot
        from botend.portal.adventure_journal import instance_source, build_loot_projection
        season = SeasonMeta.objects.create(season_key='business-season', season_name='本赛季',
            is_active=True, gear_batch_key='business-batch', gear_synced_at=timezone.now(),
            mplus_zone_id=1, raid_zone_id=2)
        variant = WowItemVariantSnapshot.objects.get(item__item_id=60)
        variant.pk = None
        variant.season = season
        variant.batch_key = season.gear_batch_key
        variant.save()
        self.release.manifest['display_overrides'] = {'10': {
            'season_key': season.season_key, 'localization_build': '12.1.0.69587'}}
        self.release.save(update_fields=['manifest'])
        before = list(SeasonMeta.objects.order_by('pk').values('pk', 'is_active', 'gear_batch_key'))
        warm_journal(complete_profile=True)
        self.assertEqual(list(SeasonMeta.objects.order_by('pk').values('pk', 'is_active', 'gear_batch_key')), before)
        source = instance_source(self.release, 10)
        self.assertEqual((source['key'], source['data_branch']), ('current', 'retail'))
        instance = self.release.instances.get(journal_id=10)
        projected = build_loot_projection(self.release, 10, list(instance.encounters.all()), 1, source)
        self.assertTrue(projected['loot'][0]['details']['complete'])
        self.assertEqual(set(WowItemVariantSnapshot.objects.filter(season=season).values_list('data_branch', flat=True)), {'retail'})

    def publish(self, tables=None):
        tables = tables or fixture()
        with patch('botend.services.journal_service.WagoJournalSource') as source, \
                patch('botend.services.journal_items.supplement_items', return_value={}):
            source.return_value.load.side_effect = lambda names=TABLES: {
                name: tables[name] for name in names
            }
            source.return_value.select.side_effect = lambda table, values, field='ID', locale=None: [
                row for row in tables[table] if str(row.get(field)) in {str(value) for value in values}
            ]
            source.return_value.manifest = {}
            release = sync_journal(build='12.1.0.69587')
        warm_journal(complete_profile=True)
        return release

    def setUp(self):
        isolate_journal_snapshots(self)
        self.release = self.publish()

    def test_sync_supplements_missing_base_item_facts_into_central_catalog(self):
        item = WowItemSnapshot.objects.get(item_id=60)
        self.assertEqual(item.name_zh, '普通饰品')
        self.assertEqual(item.inventory_type, 12)
        self.assertEqual(item.item_class_id, 4)
        self.assertEqual(item.catalog_type, 'equipment')
        self.assertEqual(item.metadata['journal_builds'], ['12.1.0.69587'])

    def test_backfill_command_reconciles_current_release_without_external_fetch(self):
        WowItemSnapshot.objects.filter(item_id=60).delete()
        output = StringIO()
        call_command('backfill_journal_item_catalog', stdout=output)
        self.assertTrue(WowItemSnapshot.objects.filter(item_id=60, name_zh='普通饰品').exists())
        self.assertIn('中央物品目录回填完成', output.getvalue())

    def test_sync_supplements_items_before_loading_large_spell_tables(self):
        tables = fixture()
        events = []

        def load(names=TABLES):
            names = tuple(names)
            events.append(('load', names))
            return {name: tables[name] for name in names}

        def select(table, values, field='ID', locale=None):
            values = frozenset(values)
            events.append(('select', table, values, field, locale))
            return [row for row in tables[table] if str(row.get(field)) in {str(value) for value in values}]

        def supplement(loaded, source, *, enabled=True):
            events.append(('supplement', tuple(loaded)))
            return {}

        with patch('botend.services.journal_service.WagoJournalSource') as source, \
                patch('botend.services.journal_items.supplement_items', side_effect=supplement):
            source.return_value.load.side_effect = load
            source.return_value.select.side_effect = select
            source.return_value.manifest = {}
            sync_journal(build='12.1.0.69587')

        self.assertEqual(events[0], ('load', ('JournalEncounterItem',)))
        self.assertEqual(events[1][1:4], ('ItemSparse', frozenset({60, 61}), 'ID'))
        self.assertEqual(events[2], ('supplement', ('JournalEncounterItem', 'ItemSparse')))
        self.assertNotIn('SpellEffect', events[2][1])

    def test_sync_projects_item_and_spell_tables_to_referenced_ids(self):
        tables = fixture()
        tables['Spell'] = [
            {'ID': '100', 'Description_lang': '参见$@spelldesc200'},
            {'ID': '200', 'Description_lang': '造成$s1点伤害'},
            {'ID': '999', 'Description_lang': '无关技能'},
        ]
        tables['SpellName'] = [
            {'ID': '100', 'Name_lang': '入口技能'},
            {'ID': '200', 'Name_lang': '引用技能'},
            {'ID': '999', 'Name_lang': '无关技能'},
        ]
        tables['SpellEffect'] = [
            {'ID': '1', 'SpellID': '200', 'EffectIndex': '0', 'EffectBasePointsF': '25'},
            {'ID': '2', 'SpellID': '999', 'EffectIndex': '0', 'EffectBasePointsF': '999'},
        ]
        selected = []

        def load(names=TABLES):
            self.assertNotIn('Item', names)
            self.assertNotIn('ItemSparse', names)
            self.assertFalse(set(names) & {'Spell', 'SpellName', 'SpellEffect', 'SpellMisc'})
            return {name: tables[name] for name in names}

        def select(table, values, field='ID', locale=None):
            values = frozenset(values)
            selected.append((table, values, field, locale))
            return [row for row in tables[table] if str(row.get(field)) in {str(value) for value in values}]

        with patch('botend.services.journal_service.WagoJournalSource') as source, \
                patch('botend.services.journal_items.supplement_items', return_value={}):
            source.return_value.load.side_effect = load
            source.return_value.select.side_effect = select
            source.return_value.manifest = {}
            release = sync_journal(build='12.1.0.69587')

        self.assertIn(('ItemSparse', frozenset({60, 61}), 'ID', None), selected)
        self.assertIn(('Item', frozenset({60, 61}), 'ID', None), selected)
        self.assertIn(('Spell', frozenset({100}), 'ID', None), selected)
        self.assertIn(('Spell', frozenset({200}), 'ID', None), selected)
        self.assertIn(('SpellEffect', frozenset({100, 200}), 'SpellID', None), selected)
        section = JournalEncounter.objects.get(instance__release=release).payload['sections'][2]
        self.assertEqual(section['descriptions']['2'], '参见造成25点伤害\n\n英雄特有机制')

    def test_published_catalog_and_navigation(self):
        response = self.client.get('/portal/adventure-journal/')
        self.assertContains(response, '测试副本')
        self.assertContains(response, '1 位首领')
        response = self.client.get('/portal/api/navigation/')
        self.assertContains(response, '/portal/adventure-journal/')

    def test_search_matches_boss_name(self):
        response = self.client.get('/portal/api/adventure-journal/', {'q': '测试首领'})
        self.assertEqual(len(response.json()['instances']), 1)
        response = self.client.get('/portal/api/adventure-journal/', {'q': '不存在'})
        self.assertEqual(response.json()['instances'], [])

    def test_catalog_defaults_to_current_season_but_all_is_explicit(self):
        tables = fixture()
        tables['JournalTier'].append({'ID': '505', 'Name_lang': '本赛季', 'Expansion': '9000'})
        tables['JournalInstance'].append({**tables['JournalInstance'][0], 'ID': '11', 'Name_lang': '历史副本'})
        tables['JournalTierXInstance'].extend([
            {'ID': '2', 'JournalInstanceID': '10', 'JournalTierID': '505'},
            {'ID': '3', 'JournalInstanceID': '11', 'JournalTierID': '70'},
        ])
        self.publish(tables)
        current = self.client.get('/portal/api/adventure-journal/').json()
        self.assertEqual(current['tier'], 505)
        self.assertEqual([row['id'] for row in current['instances']], [10])
        all_tiers = self.client.get('/portal/api/adventure-journal/', {'tier': ''}).json()
        self.assertEqual(len(all_tiers['instances']), 2)

    def test_switch_boss_and_difficulty_keep_loot_filters(self):
        from urllib.parse import parse_qs, urlsplit
        response = self.client.get('/portal/adventure-journal/10/', {
            'difficulty': 2, 'role': 'healer', 'class': 1, 'slot': 1,
            'spec': 71,
            'loot_boss': 30, 'loot_q': '英雄', 'tab': 'loot',
        })
        params = parse_qs(urlsplit(response.context['bosses'][0]['url']).query)
        self.assertEqual(params['tab'], ['skills'])
        self.assertEqual(params['slot'], ['1'])
        self.assertEqual(params['class'], ['1'])
        self.assertEqual(params['spec'], ['71'])
        self.assertEqual(params['loot_q'], ['英雄'])
        from bs4 import BeautifulSoup
        form = BeautifulSoup(response.content, 'html.parser').select_one('#panel-loot form')
        for name, value in {'difficulty': '2', 'loot_boss': '30', 'slot': '1',
                            'class': '1', 'spec': '71'}.items():
            with self.subTest(name=name):
                self.assertEqual([opt['value'] for opt in form.select(
                    f'select[name="{name}"] option[selected]')], [value])
                self.assertEqual(len(form.select(f'[name="{name}"]')), 1)
        self.assertEqual(form.select_one('[name="role"]')['value'], 'healer')
        self.assertEqual(form.select_one('[name="loot_q"]')['value'], '英雄')
        self.assertIsNotNone(form.select_one('noscript button[type="submit"]'))

    def test_ptr_dungeon_defaults_to_mythic_but_honors_explicit_difficulty(self):
        from botend.portal import adventure_journal

        path = '/portal/adventure-journal/1221197/'
        difficulties = [1, 2, 23, 24]
        source = {'key': 'ptr', 'label': '12.2 PTR', 'build': '12.2.0.71269'}
        instance = {'id': 1221197, 'kind': 'dungeon', 'name': '奥达曼', 'difficulty_ids': difficulties, 'source': source}
        index = {'release': {'id': 12}, 'difficulties': [{'id': d, 'name': str(d)} for d in difficulties]}
        data = {'instance': instance, 'bosses': [{'id': 30, 'name': '测试首领', 'difficulty_ids': difficulties}],
                'loot_versions': {str(d): f'loot-{d}' for d in difficulties}}
        with patch.object(adventure_journal.journal_files, 'read_index', return_value=index), \
                patch.object(adventure_journal.journal_files, 'read_instance', return_value=data), \
                patch.object(adventure_journal.journal_files, 'read_skills', return_value={
                    'boss': data['bosses'][0], 'sections': [], 'roles': []}), \
                patch('botend.services.journal_loot_snapshot.read_loot_projection', return_value={
                    'snapshot': {'state': 'ready'}}) as projection:
            for query, expected in (({}, 23), ({'difficulty': '无效'}, 23), ({'difficulty': '0'}, 23),
                                    ({'difficulty': '1'}, 1), ({'difficulty': '2'}, 2), ({'difficulty': '24'}, 24)):
                with self.subTest(query=query):
                    response = self.client.get(path, query)
                    self.assertEqual(response.context['difficulty'], expected)
                    projection.assert_called_with(12, 1221197, expected, source, journal_version=f'loot-{expected}')
            self.assertEqual(self.client.get(path, {'difficulty': 99}).status_code, 404)
            for kind, origin, available in (('raid', source, difficulties),
                    ('dungeon', {**source, 'key': 'retail'}, difficulties), ('dungeon', source, [1, 2])):
                with self.subTest(kind=kind, origin=origin, available=available):
                    instance.update(kind=kind, source=origin, difficulty_ids=available)
                    self.assertEqual(self.client.get(path).context['difficulty'], 1)

    def test_equipment_details_are_inline_when_cached(self):
        from botend.models import WowItemVariantSnapshot
        WowItemVariantSnapshot.objects.filter(item__item_id=60).update(
            item_level=289, stats_json={'agiint': 118},
            effects_json=['使用：急速提高800，持续15秒。'])
        warm_journal()
        response = self.client.get('/portal/adventure-journal/10/', {'tab': 'loot'})
        self.assertContains(response, 'role="table"')
        self.assertContains(response, '装等 289')
        self.assertContains(response, '使用：急速提高800，持续15秒。')
        self.assertNotContains(response, '正在加载特效')

    def test_loot_spec_uses_current_item_whitelist_instead_of_whole_class(self):
        WowItemSnapshot.objects.filter(item_id=60).update(eligible_specs=['Paladin:Holy'])
        warm_journal()
        url = '/portal/api/adventure-journal/10/'
        holy = self.client.get(url, {'class': 2, 'spec': 65}).json()
        self.assertEqual([row['item_id'] for row in holy['loot']], [60])
        self.assertEqual(self.client.get(url, {'class': 2, 'spec': 70}).json()['loot'], [])
        self.assertEqual(len(self.client.get(url, {'class': 2}).json()['loot']), 1)
        self.assertEqual(self.client.get(url, {'class': 1}).json()['loot'], [])

    def test_db2_spec_override_is_compiled_and_filtered_without_catalog_specs(self):
        tables = fixture()
        tables['ItemSpecOverride'] = [{'ID': '1', 'ItemID': '60', 'SpecID': '65'}]
        self.publish(tables)
        self.assertEqual(self.client.get('/portal/api/adventure-journal/10/',
            {'class': 2, 'spec': 70}).json()['loot'], [])
        holy = self.client.get('/portal/api/adventure-journal/10/', {'class': 2, 'spec': 65}).json()
        self.assertEqual(holy['loot'][0]['loot_spec_ids'], [65])

    def test_loot_spec_rejects_cross_class_and_unknown_selection(self):
        for value in ('65', 'invalid', '99999'):
            data = self.client.get('/portal/api/adventure-journal/10/', {'class': 1, 'spec': value}).json()
            self.assertEqual(data['spec_id'], 0)
            self.assertEqual({row['id'] for row in data['specs']}, {71, 72, 73})

    def test_loot_page_has_no_data_collection_notes(self):
        response = self.client.get('/portal/adventure-journal/10/', {'class': 2, 'spec': 65, 'tab': 'loot'})
        self.assertNotContains(response, '尚缺明确的拾取专精资料')
        self.assertNotContains(response, '拾取专精待确认')

    def test_ptr_specialization_list_does_not_replace_retail(self):
        from botend.services.journal_loot import enrich_loot_specializations
        item = WowItemSnapshot.objects.get(item_id=60)
        item.eligible_specs = ['Paladin:Holy']
        item.metadata['branch_display'] = {'ptr': {'eligible_specs': ['Paladin:Retribution']}}
        item.save()
        row = {'item_id': 60}
        self.assertEqual(enrich_loot_specializations([dict(row)], 'retail')[0]['eligible_specs'], ['Paladin:Holy'])
        self.assertEqual(enrich_loot_specializations([dict(row)], 'ptr')[0]['eligible_specs'], ['Paladin:Retribution'])

    def test_difficulty_role_and_loot_filters_do_not_leak(self):
        url = '/portal/api/adventure-journal/10/'
        normal = self.client.get(url, {'difficulty': 1, 'role': 'tank'}).json()['boss']
        self.assertEqual([r['name'] for r in normal['loot']], ['普通饰品'])
        self.assertEqual([r['title'] for r in normal['roles']], ['坦克'])
        self.assertEqual(normal['skills'][0]['children'], [])
        heroic = self.client.get(url, {'difficulty': 2, 'role': 'healer', 'class': 1}).json()['boss']
        self.assertEqual(heroic['loot'][0]['name'], '英雄头盔')
        self.assertEqual(heroic['skills'][0]['children'][0]['title'], '英雄技能')
        self.assertEqual(len(self.client.get(url, {'difficulty': 2, 'faction': 'horde'}).json()['boss']['loot']), 1)
        self.assertEqual(self.client.get(url, {'difficulty': 2, 'class': 8}).json()['boss']['loot'], [])

    def test_slot_search_and_hostile_class_id(self):
        url = '/portal/api/adventure-journal/10/'
        self.assertEqual(self.client.get(url, {'slot': 1}).json()['boss']['loot'], [])
        self.assertEqual(len(self.client.get(url, {'loot_q': '60'}).json()['boss']['loot']), 1)
        self.assertEqual(self.client.get(url, {'class': '999999999999'}).status_code, 200)

    def test_detail_template_renders_loot_tab(self):
        response = self.client.get('/portal/adventure-journal/10/', {'difficulty': 2, 'tab': 'loot'})
        self.assertContains(response, '英雄头盔')
        self.assertContains(response, '副本掉落')
        self.assertNotContains(response, 'role="tab"')
        self.assertNotContains(response, 'name="faction"')
        self.assertNotContains(response, '无额外装备特效')

    def test_instance_loot_aggregates_sources_and_filters_type_independently_of_guide(self):
        from urllib.parse import parse_qs, urlsplit
        from bs4 import BeautifulSoup

        tables = fixture()
        tables['JournalEncounter'].append({**tables['JournalEncounter'][0], 'ID': '31', 'Name_lang': '第二首领', 'FirstSectionID': '0'})
        tables['Item'].append({'ID': '63', 'ClassID': '4', 'SubclassID': '4', 'InventoryType': '5'})
        tables['ItemSparse'].append({'ID': '63', 'Display_lang': '板甲胸甲', 'OverallQualityID': '4', 'InventoryType': '5', 'AllowableClass': '-1'})
        tables['JournalEncounterItem'].extend([
            {'ID': '53', 'JournalEncounterID': '31', 'ItemID': '63', 'Flags': '0', 'FactionMask': '-1'},
            {'ID': '54', 'JournalEncounterID': '31', 'ItemID': '60', 'Flags': '0', 'FactionMask': '-1'},
        ])
        self.publish(tables)
        url = '/portal/api/adventure-journal/10/'
        data = self.client.get(url).json()
        self.assertEqual(data['tab'], 'skills')
        self.assertEqual(data['loot_total'], 2)
        self.assertEqual({r['item_id'] for r in data['loot']}, {60, 63})
        shared = next(r for r in data['loot'] if r['item_id'] == 60)
        self.assertEqual([s['id'] for s in shared['sources']], [30, 31])
        data = self.client.get(url, {'boss': 30, 'tab': 'loot', 'item_type': 'armor:4'}).json()
        self.assertEqual([r['item_id'] for r in data['loot']], [63])
        self.assertEqual(data['loot'][0]['type_name'], '板甲')
        first = self.client.get(url, {'loot_boss': 30}).json()
        self.assertEqual([r['item_id'] for r in first['loot']], [60])
        second = self.client.get(url, {'loot_boss': 31}).json()
        self.assertEqual({r['item_id'] for r in second['loot']}, {60, 63})
        self.assertEqual([(b['id'], b['loot_count']) for b in second['bosses']], [(30, 1), (31, 2)])
        with patch('botend.services.journal_tooltip.tooltip', return_value={'name': '板甲胸甲', 'lines': []}):
            self.assertEqual(self.client.get('/portal/api/adventure-journal/10/tooltip/item/63/').status_code, 200)
        path = '/portal/adventure-journal/10/'
        guide = self.client.get(path, {'boss': 31, 'tab': 'skills', 'difficulty': 1, 'role': 'tank', 'loot_q': '胸甲'})
        self.assertContains(guide, '战斗指南')
        self.assertNotContains(guide, 'class="journal-loot-table"')
        tabs = BeautifulSoup(guide.content, 'html.parser').select_one('.journal-tabs')
        self.assertEqual(tabs.select_one('[aria-current="page"]').get_text(' ', strip=True), '战斗指南 0')
        boss_loot = next(a['href'] for a in tabs.select('a') if '本首领掉落' in a.get_text())
        params = parse_qs(urlsplit(boss_loot).query)
        self.assertEqual(params, {'tab': ['loot'], 'loot_boss': ['31'], 'difficulty': ['1'],
                                  'role': ['tank'], 'loot_q': ['胸甲']})
        loot = self.client.get(path + boss_loot)
        dom = BeautifulSoup(loot.content, 'html.parser')
        self.assertEqual(dom.select_one('[data-loot-heading]').get_text(strip=True), '第二首领 · 首领掉落')
        self.assertEqual([row['data-loot-id'] for row in dom.select('[data-loot-id]:not([hidden])')], ['63'])
        self.assertEqual(dom.select_one('.journal-sidebar [aria-current]')['data-loot-boss-trigger'], '31')
        back = parse_qs(urlsplit(dom.select_one('[data-journal-skills-tab]')['href']).query)
        self.assertEqual(back, {'tab': ['skills'], 'boss': ['31'], 'difficulty': ['1'], 'role': ['tank'], 'loot_q': ['胸甲']})
        all_link = dom.select_one('.journal-loot-nav')['href']
        self.assertNotIn('loot_boss', parse_qs(urlsplit(all_link).query))

    def test_central_catalog_fallback_marks_equipment_as_basic(self):
        WowItemSnapshot.objects.filter(item_id=60).update(
            name_zh='中央目录饰品',
            icon='inv_trinket_test',
        )
        with patch('botend.services.journal_loot_snapshot.read_loot_projection', return_value={'snapshot': {'state': 'building'}}), \
                patch('botend.services.journal_tooltip.tooltip', side_effect=ValueError('unavailable')):
            data = self.client.get(
                '/portal/api/adventure-journal/10/tooltip/item/60/', {'difficulty': 1}
            ).json()
        self.assertEqual(data['name'], '中央目录饰品')
        self.assertEqual(data['status'], 'basic')
        self.assertFalse(data['complete'])
        self.assertEqual(data['stats'], [])
        self.assertEqual(data['effects'], [])
        self.assertEqual(
            data['icon'], '',  # A catalog name is not a publication receipt.
        )

    def test_central_catalog_fallback_marks_recipe_as_not_equipment(self):
        tables = fixture()
        tables['Item'].append({'ID': '64', 'ClassID': '9', 'SubclassID': '1', 'InventoryType': '0'})
        tables['ItemSparse'].append({
            'ID': '64', 'Display_lang': '测试图样', 'InventoryType': '0',
            'OverallQualityID': '3', 'AllowableClass': '-1',
        })
        tables['JournalEncounterItem'].append({
            'ID': '53', 'JournalEncounterID': '30', 'ItemID': '64',
            'Flags': '2', 'DifficultyMask': '1', 'FactionMask': '-1',
        })
        self.publish(tables)
        with patch('botend.services.journal_tooltip.tooltip', side_effect=ValueError('unavailable')):
            data = self.client.get(
                '/portal/api/adventure-journal/10/tooltip/item/64/', {'difficulty': 1}
            ).json()
        self.assertEqual(data['status'], 'not_equipment')
        self.assertFalse(data['complete'])
        self.assertEqual(data['stats'], [])
        self.assertEqual(data['effects'], [])

    def test_equipment_type_distinguishes_material_weapon_and_accessory(self):
        from botend.services.journal_loot import equipment_type
        self.assertEqual(equipment_type({'class_id': 4, 'subclass_id': 1, 'slot': 5}), ('armor:1', '布甲'))
        self.assertEqual(equipment_type({'class_id': 2, 'subclass_id': 10, 'slot': 17}), ('weapon:10', '法杖'))
        self.assertEqual(equipment_type({'class_id': 4, 'subclass_id': 0, 'slot': 12}), ('slot:12', '饰品'))

    def test_invalid_instance_boss_or_difficulty_is_404(self):
        for url in ['/portal/adventure-journal/999/', '/portal/adventure-journal/10/?boss=999',
                    '/portal/adventure-journal/10/?difficulty=999']:
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_switch_difficulty_selects_the_matching_variant_and_filters_boss_list(self):
        tables = fixture()
        tables['JournalEncounter'][0].update(Flags='2', DifficultyMask='1')
        tables['JournalEncounter'].append({**tables['JournalEncounter'][0], 'ID': '31', 'DifficultyMask': '2', 'FirstSectionID': '0'})
        self.publish(tables)
        data = self.client.get('/portal/api/adventure-journal/10/', {'boss': 30, 'difficulty': 2}).json()
        self.assertEqual(data['boss']['id'], 31)
        self.assertEqual([b['id'] for b in data['bosses']], [31])

    def test_failed_fetch_preserves_active_release_and_unlocks(self):
        with patch('botend.services.journal_service.WagoJournalSource') as source:
            source.return_value.load.side_effect = ValueError('模拟下载截断')
            with self.assertRaises(ValueError):
                sync_journal(build='12.1.0.69587')
        state = JournalState.objects.get(pk='wow-zhCN')
        self.assertEqual(state.active_release_id, self.release.id)
        self.assertEqual(state.sync_token, '')
        self.assertEqual(JournalRelease.objects.first().status, 'failed')

    def test_missing_item_prevents_publication(self):
        tables = fixture()
        tables['ItemSparse'] = []
        with self.assertRaises(ValueError):
            self.publish(tables)
        self.assertEqual(JournalState.objects.get(pk='wow-zhCN').active_release_id, self.release.id)

    def test_repeat_sync_replaces_snapshot_without_duplicate_bosses(self):
        second = self.publish()
        self.assertNotEqual(second.id, self.release.id)
        self.assertEqual(JournalInstance.objects.filter(release=second).count(), 1)
        self.assertEqual(len(self.client.get('/portal/api/adventure-journal/10/').json()['bosses']), 1)

    def test_full_sync_preserves_legacy_ptr_overlay_catalog(self):
        ptr_catalog = {
            'art_ids': [7955915],
            'tiers': [{'id': 516, 'name': '至暗之夜', 'order': 1200}],
            'difficulties': [{'id': 14, 'name': '普通', 'context': 3}],
        }
        manifest = deepcopy(self.release.manifest)
        manifest['ptr_overlays'] = {
            '1324': {
                'source_build': '12.1.5.69594',
                'artifact_sha256': 'ptr-artifact',
            },
        }
        manifest['catalog']['art_ids'].extend(ptr_catalog['art_ids'])
        manifest['catalog']['tiers'].extend(ptr_catalog['tiers'])
        manifest['catalog']['difficulties'].extend(ptr_catalog['difficulties'])
        self.release.manifest = manifest
        self.release.report = {**self.release.report, 'instances': 2, 'encounters': 2, 'ptr_overlays': [1324]}
        self.release.build = '12.1.0.69587+ptr-12.1.5.69594'
        self.release.save()
        instance = JournalInstance.objects.create(
            release=self.release,
            journal_id=1324,
            name="Kith'ix Unbound",
            kind='raid',
            expansion=1200,
            payload={'id': 1324, 'name': "Kith'ix Unbound", 'kind': 'raid', 'expansion': 1200,
                     'tier_ids': [516], 'difficulty_ids': [14], 'image': 7955915},
        )
        JournalEncounter.objects.create(
            instance=instance,
            journal_id=2700,
            name='Kithix',
            order=1,
            payload={'id': 2700, 'name': 'Kithix', 'order': 1, 'difficulty_ids': [14],
                     'sections': [], 'loot': []},
        )

        second = self.publish()

        self.assertEqual(
            set(JournalInstance.objects.filter(release=second).values_list('journal_id', flat=True)),
            {10, 1324},
        )
        self.assertEqual(second.manifest['ptr_overlays']['1324']['artifact_sha256'], 'ptr-artifact')
        self.assertIn(7955915, second.manifest['catalog']['art_ids'])
        self.assertEqual(second.report['ptr_overlays'], [1324])
        self.assertEqual(second.build, '12.1.0.69587+ptr-12.1.5.69594')

    def test_full_sync_preserves_release_published_after_fetch_started(self):
        concurrent = JournalRelease.objects.create(
            build='12.1.0.69587+ptr-12.1.5.69594',
            status='completed',
            manifest={'catalog': self.release.manifest['catalog'], 'ptr_overlays': {}},
            report=self.release.report,
            completed_at=timezone.now(),
        )
        real_compile = compile_journal

        def compile_after_concurrent_publish(*args, **kwargs):
            result = real_compile(*args, **kwargs)
            JournalState.objects.filter(pk='wow-zhCN').update(
                active_release=concurrent,
                sync_until=timezone.now() - timedelta(seconds=1),
            )
            return result

        captured = []

        def capture_active_release(active_release, rows, catalog, report, retail_build):
            captured.append(active_release.pk)
            return rows, catalog, report, {}, retail_build

        with patch('botend.services.journal_service.compile_journal', side_effect=compile_after_concurrent_publish), \
                patch('botend.services.ptr_journal_gear_overlay.preserve_active_ptr_journal_overlay',
                      side_effect=capture_active_release):
            self.publish()

        self.assertEqual(captured, [concurrent.pk])

    def test_retail_instance_replaces_overlay_with_same_id(self):
        manifest = deepcopy(self.release.manifest)
        manifest['ptr_overlays'] = {
            '10': {
                'source_build': '12.1.5.69594',
                'artifact_sha256': 'old-ptr-artifact',
                'catalog': {},
            },
        }
        self.release.manifest = manifest
        self.release.build = '12.1.0.69587+ptr-12.1.5.69594'
        self.release.save(update_fields=['manifest', 'build'])

        second = self.publish()

        self.assertEqual(second.build, '12.1.0.69587')
        self.assertEqual(second.manifest['ptr_overlays'], {})
        self.assertEqual(second.report.get('ptr_overlays') or [], [])
        self.assertEqual(JournalInstance.objects.get(release=second, journal_id=10).name, '测试副本')

    def test_parallel_sync_is_rejected(self):
        JournalState.objects.filter(pk='wow-zhCN').update(sync_token='其他运行', sync_until=timezone.now() + timedelta(hours=1))
        with self.assertRaisesRegex(ValueError, '已有同步'):
            self.publish()

    def test_cross_snapshot_art_is_not_an_open_proxy(self):
        self.assertEqual(self.client.get('/portal/adventure-journal/art/999999/').status_code, 404)

    def test_tooltip_only_fetches_referenced_items_in_selected_difficulty(self):
        with patch('botend.services.journal_tooltip.tooltip', return_value={'name': '普通饰品', 'lines': ['属性']}) as fetch:
            url = '/portal/api/adventure-journal/10/tooltip/item/60/'
            self.assertEqual(self.client.get(url, {'difficulty': 1}).json()['name'], '普通饰品')
            self.assertEqual(self.client.get(url, {'difficulty': 2}).status_code, 404)
            fetch.assert_not_called()  # Referenced item came from its published shard.

    def test_tooltip_failure_is_recoverable(self):
        with patch('botend.services.journal_loot_snapshot.read_loot_projection', return_value={'snapshot': {'state': 'building'}}), \
                patch('botend.services.journal_tooltip.tooltip', side_effect=ValueError('来源失败')):
            response = self.client.get('/portal/api/adventure-journal/10/tooltip/item/60/')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['source'], 'LMonitor 中央物品目录')
            self.assertEqual(response.json()['name'], '普通饰品')
            self.assertIn('中央物品目录', response.json()['note'])

    def test_spell_tooltip_uses_the_selected_published_description(self):
        response = self.client.get('/portal/api/adventure-journal/10/tooltip/spell/100/', {'difficulty': 2})
        self.assertEqual(response.json()['source'], 'Wago')
        self.assertEqual(response.json()['lines'], ['英雄特有机制'])

    def test_monitor_is_appended_but_never_refreshes_manual_journal_data(self):
        from LMonitor.config import Monitor_Type_BaseObject_List
        from botend.controller.plugins.wow.AdventureJournalMonitor import AdventureJournalMonitor
        self.assertEqual(Monitor_Type_BaseObject_List[34].__name__, 'MaxrollClassGuideMonitor')
        self.assertEqual(Monitor_Type_BaseObject_List[35].__name__, 'AdventureJournalMonitor')
        self.assertFalse(AdventureJournalMonitor.default_is_active)
        task = SimpleNamespace(flag='')
        monitor = AdventureJournalMonitor.__new__(AdventureJournalMonitor)
        monitor.task = task
        monitor.last_error_detail = ''
        with patch(
            'botend.services.journal_service.sync_journal',
        ) as sync:
            self.assertTrue(monitor.scan(''))
        sync.assert_not_called()
        self.assertIn('仅手动刷新', task.flag)


class JournalSourceTests(SimpleTestCase):
    @staticmethod
    def spell_response(url, status, content):
        response = requests.Response()
        response.status_code = status
        response.url = url
        response._content = content.encode('utf-8')
        return response

    def test_spell_names_are_derived_from_verified_spell_and_reused_without_network(self):
        from botend.services.news_journal_glossary import _proof, _read

        build = '12.2.0.71269'
        data = 'ID,Name_lang,NameSubtext_lang,Description_lang,AuraDescription_lang\n20,"二,号",,描述,\n10,一号,,,\n'

        def get(url, *, timeout, params=None):
            if '/SpellName/csv?' in url:
                self.assertTrue(url.endswith(f'build={build}&locale=zhCN'))
                return self.spell_response(url, 400, '{"errors":"Table not found."}')
            if '/Spell/csv?' in url:
                self.assertTrue(url.endswith(f'build={build}&locale=zhCN'))
                self.assertEqual(timeout, (15, 180))
                return self.spell_response(url, 200, data)
            self.assertTrue(url.endswith('/Spell'))
            self.assertEqual(params, {'build': build, 'locale': 'zhCN'})
            props = {'props': {'currentVersion': build, 'data': {'total': 2}}}
            return self.spell_response(url, 200, f'<div data-page="{escape(json.dumps(props))}"></div>')

        with TemporaryDirectory() as directory, patch('botend.services.download_checkpoint.fsync_directory'), \
                patch('botend.services.journal_source.http_session') as session:
            client = session.return_value.__enter__.return_value
            client.get.side_effect = get
            source = WagoJournalSource(build, directory, branch='ptr')
            rows = source.table('SpellName', 'zhCN', required_fields=('Name_lang',))
            self.assertEqual(rows, [{'ID': '20', 'Name_lang': '二,号'}, {'ID': '10', 'Name_lang': '一号'}])
            path = source.directory / 'SpellName.csv'
            metadata = json.loads(path.with_suffix('.csv.manifest.json').read_bytes())
            self.assertEqual(metadata, {
                'rows': 2, 'headers': ['ID', 'Name_lang'], 'url': '', 'derived_from': 'Spell',
                'identity': source.identity('SpellName', 'zhCN'), 'sha256': sha256(path.read_bytes()).hexdigest(),
                'source_sha256': sha256(data.encode('utf-8')).hexdigest(),
            })
            self.assertEqual(metadata['source_sha256'], source.manifest['Spell']['sha256'])
            self.assertEqual(_proof(metadata, 'SpellName', build, 'zhCN', branch='ptr'), metadata['sha256'])
            self.assertEqual(_read(path, metadata, 'SpellName', build, 'zhCN', ('Name_lang',), branch='ptr',
                                   selected={10}), {10: {'Name_lang': '一号'}})
            self.assertEqual(client.get.call_count, 3)
            client.reset_mock()
            cached = WagoJournalSource(build, directory, branch='ptr')
            self.assertEqual(cached.select('SpellName', {10}), [rows[1]])
            self.assertEqual(cached.manifest['SpellName'], {**metadata, 'selected_rows': 1})
            client.get.assert_not_called()

    def test_spell_name_fallback_rejects_http_errors_and_unverified_spell(self):
        build = '12.2.0.71269'
        for status, error, data, reported_build, total, problem in (
            (500, 'Table not found.', None, build, 1, requests.HTTPError),
            (400, 'Invalid build.', None, build, 1, requests.HTTPError),
            (404, 'Table not found.', 'ID,Description_lang\n1,说明\n', build, 1, ValueError),
            (400, 'Table not found.', 'ID,Name_lang\n1,名称\n', '12.1.7.71240', 1, ValueError),
            (400, 'Table not found.', 'ID,Name_lang\n1,名称\n', build, 2, ValueError),
        ):
            with self.subTest(status=status, error=error, data=data, build=reported_build, total=total), \
                    TemporaryDirectory() as directory, patch('botend.services.journal_source.http_session') as session:
                client = session.return_value.__enter__.return_value
                props = {'props': {'currentVersion': reported_build, 'data': {'total': total}}}
                client.get.side_effect = [
                    self.spell_response('https://wago.tools/db2/SpellName/csv', status, error),
                    self.spell_response('https://wago.tools/db2/Spell/csv', 200, data or ''),
                    self.spell_response('https://wago.tools/db2/Spell', 200,
                                        f'<div data-page="{escape(json.dumps(props))}"></div>'),
                ]
                source = WagoJournalSource(build, directory, branch='ptr')
                with self.assertRaises(problem) as raised:
                    source.table('SpellName', 'enUS')
                if 'Description_lang' in (data or ''):
                    self.assertIn('Name_lang', str(raised.exception))
                self.assertEqual(client.get.call_count, 1 if data is None else 2 if 'Description_lang' in data else 3)
                self.assertFalse((source.directory / 'SpellName.enUS.csv').exists())
                self.assertNotIn('SpellName.enUS', source.manifest)

    def test_native_spell_name_still_uses_its_own_csv_and_count(self):
        build = '12.1.7.71240'
        url = 'https://wago.tools/db2/SpellName'
        props = {'props': {'currentVersion': build, 'data': {'total': 1}}}
        with TemporaryDirectory() as directory, patch('botend.services.download_checkpoint.fsync_directory'), \
                patch('botend.services.journal_source.http_session') as session:
            client = session.return_value.__enter__.return_value
            csv_url = f'{url}/csv?build={build}&locale=enUS'
            client.get.side_effect = [
                self.spell_response(csv_url, 200, 'ID,Name_lang\n1,Spell One\n'),
                self.spell_response(url, 200, f'<div data-page="{escape(json.dumps(props))}"></div>'),
            ]
            source = WagoJournalSource(build, directory, branch='retail')
            self.assertEqual(source.table('SpellName', 'enUS'), [{'ID': '1', 'Name_lang': 'Spell One'}])
            self.assertEqual([call.args[0] for call in client.get.call_args_list], [csv_url, url])
            self.assertEqual(source.manifest['SpellName.enUS']['url'], csv_url)
            self.assertNotIn('derived_from', source.manifest['SpellName.enUS'])

    def test_basic_item_icon_is_inserted_before_incomplete_details_exit(self):
        script = (
            Path(__file__).resolve().parents[2]
            / 'static' / 'portal' / 'js' / 'adventure-journal.js'
        ).read_text(encoding='utf-8')
        self.assertLess(
            script.index("if (data.icon && !row.querySelector('.journal-loot-symbol img'))"),
            script.index('if (!data.complete)'),
        )

    def test_class_filter_checks_armor_weapon_and_primary_stats(self):
        from botend.services.journal_loot import class_matches
        cloth = {'class_id': 4, 'subclass_id': 1, 'slot': 1, 'class_mask': -1, 'stat_types': [5]}
        self.assertTrue(class_matches(cloth, 8))
        self.assertFalse(class_matches(cloth, 1))
        sword = {'class_id': 2, 'subclass_id': 8, 'slot': 17, 'class_mask': -1, 'stat_types': [4]}
        self.assertTrue(class_matches(sword, 1))
        self.assertFalse(class_matches(sword, 8))
        trinket = {'class_id': 4, 'subclass_id': 0, 'slot': 12, 'class_mask': -1, 'stat_types': [73]}
        self.assertTrue(class_matches(trinket, 8))
        self.assertTrue(class_matches(trinket, 4))
        self.assertFalse(class_matches(trinket, 1))
        self.assertTrue(class_matches(trinket, 0))

    def test_missing_item_variant_falls_back_to_wowhead(self):
        """中央目录缺失的装备应回退到 Wowhead tooltip API 获取。"""
        from botend.services.journal_tooltip import tooltip
        with patch('botend.services.journal_tooltip.cached_tooltip', return_value=None), \
                patch('botend.services.journal_tooltip.requests.Session') as mock_session:
            mock_response = mock_session.return_value.__enter__.return_value.get.return_value
            mock_response.status_code = 200
            mock_response.json.return_value = {
                'name': '测试物品',
                'tooltip': '<table><tr><td>史诗<br>物品等级：289<br>+361 智力<br>+884 耐力</td></tr></table>',
                'icon': 'inv_mace_1h_raidmidnight_d_02',
            }
            mock_response.raise_for_status = lambda: None
            result = tooltip('item', 250144, 1, '12.1.0.69587')
        self.assertEqual(result['name'], '测试物品')
        self.assertIn('Wowhead', result['source'])
        mock_session.assert_called_once()

    def test_localized_names_do_not_overwrite_current_item_properties(self):
        tables = fixture()
        tables['ItemSparse'] = []
        english = [{'ID': '60', 'Display_lang': 'Trinket', 'OverallQualityID': '3'},
                   {'ID': '61', 'Display_lang': 'Helm', 'OverallQualityID': '4'}]
        source = SimpleNamespace(
            directory=Path('未使用的缓存') / '版本' / 'zhCN',
            offline=True,
            refresh=False,
            progress=lambda _: None,
            select=Mock(side_effect=lambda table, values, field='ID', locale=None: [
                row for row in english if str(row.get(field)) in {str(value) for value in values}
            ]),
            manifest={},
        )
        with patch('pathlib.Path.exists', return_value=False), patch('botend.services.journal_items.WagoJournalSource') as legacy:
            legacy.return_value.select.return_value = [{'ID': '60', 'Display_lang': '历史中文名称', 'OverallQualityID': '5'}]
            legacy.return_value.manifest = {'ItemSparse': {}}
            supplements = supplement_items(tables, source)
        self.assertEqual(supplements[60]['name'], '历史中文名称')
        self.assertEqual(supplements[61]['source'], 'wago-enUS')
        rows, _, report = compile_journal(tables, item_fallback=supplements)
        self.assertEqual(rows[0]['encounters'][0]['loot'][0]['quality'], 3)
        self.assertEqual(report['unlocalized_item_ids'], [61])
        self.assertEqual(report['missing_item_ids'], [])

    def test_retired_item_name_does_not_invent_quality(self):
        tables = fixture()
        tables['ItemSparse'] = []
        rows, _, _ = compile_journal(tables, item_fallback={60: {'name': '历史兑换物'}, 61: {'name': '历史兑换物'}})
        self.assertIsNone(rows[0]['encounters'][0]['loot'][0]['quality'])

    def segmented_response(self, lines):
        response = MagicMock()
        response.__enter__.return_value = response
        response.json.return_value = {'total': 2, 'per_page': 25, 'data': [{'ID': 10}]}
        response.iter_lines.return_value = [line.encode('utf-8') for line in lines]
        return response

    def test_segmented_csv_preserves_quoted_multiline_fields_and_id_boundary(self):
        from tempfile import TemporaryDirectory
        response = self.segmented_response(['ID,Display_lang', '10,"跨行', '名称"', '20,第二件'])
        with TemporaryDirectory() as directory, patch('botend.services.journal_source.http_session') as session:
            client = session.return_value.__enter__.return_value
            client.get.return_value = response
            content = WagoJournalSource('12.1.0.69587', directory).segmented_table('ItemSparse', 'zhCN')
            self.assertIn('跨行\n名称', content.decode('utf-8'))
            self.assertEqual(client.get.call_args.kwargs['params']['filter[ID]'], '>9')

    def test_segmented_csv_rejects_short_or_wrong_boundary_response(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        for lines in (['ID,Display_lang', '10,只有一件'], ['ID,Display_lang', '11,错误起点', '20,第二件']):
            response = self.segmented_response(lines)
            with TemporaryDirectory() as directory, patch('botend.services.journal_source.http_session') as session:
                session.return_value.__enter__.return_value.get.return_value = response
                with self.assertRaisesRegex(ValueError, '不完整数据'):
                    WagoJournalSource('12.1.0.69587', directory).segmented_table('ItemSparse', 'zhCN')
                self.assertEqual(list(Path(directory).rglob('0-*.json')), [])

    def test_explicit_build_required(self):
        with self.assertRaises(ValueError):
            WagoJournalSource('../../', '.')

    def test_offline_empty_and_duplicate_tables_rejected(self):
        with patch('pathlib.Path.exists', return_value=True), patch('pathlib.Path.read_bytes') as read:
            source = WagoJournalSource('12.1.0.69587', '未使用的离线路径', offline=True)
            for content in ('ID,Name_lang\n', 'ID,Name_lang\n1,一\n1,二\n'):
                read.return_value = content.encode('utf-8')
                with self.assertRaises(ValueError):
                    source.table('JournalInstance')

    def test_table_filter_validates_full_source_but_retains_only_selected_rows(self):
        content = 'ID,Name_lang\n1,一\n2,二\n3,三\n'.encode('utf-8')
        with patch('pathlib.Path.exists', return_value=True), \
                patch('pathlib.Path.read_bytes', return_value=content):
            source = WagoJournalSource('12.1.0.69587', '未使用的离线路径', offline=True)
            rows = source.table('JournalInstance', row_filter=lambda row: row['ID'] == '2')
        self.assertEqual(rows, [{'ID': '2', 'Name_lang': '二'}])
        self.assertEqual(source.manifest['JournalInstance']['rows'], 3)
        self.assertEqual(source.manifest['JournalInstance']['selected_rows'], 1)

    def test_select_rejects_missing_projection_field_and_accumulates_manifest_count(self):
        content = 'ID,SpellID\n1,100\n2,200\n3,300\n'.encode('utf-8')
        with patch('pathlib.Path.exists', return_value=True), \
                patch('pathlib.Path.read_bytes', return_value=content):
            source = WagoJournalSource('12.1.0.69587', '未使用的离线路径', offline=True)
            source.select('SpellEffect', {100}, field='SpellID')
            source.select('SpellEffect', {200}, field='SpellID')
            self.assertEqual(source.manifest['SpellEffect.enUS']['selected_rows'], 2)
            with self.assertRaises(ValueError):
                source.select('SpellEffect', {100}, field='MissingField')

    @patch('botend.services.journal_source.http_session')
    @patch('botend.services.journal_source.inertia')
    def test_retail_selection_excludes_ptr(self, props, session):
        props.return_value = {'builds': {'data': [{'product': 'wowxptr', 'version': '12.9.0.99999'},
                                                  {'product': 'wow', 'version': '12.1.0.69587'}]}}
        self.assertEqual(latest_retail_build(), '12.1.0.69587')

"""统计页请求不得因缺文件、旧字段或错误文件而回退到数据库聚合。"""
import json
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode

from bs4 import BeautifulSoup
from django.core.exceptions import ValidationError
from django.template.loader import render_to_string
from django.test import TestCase, RequestFactory, override_settings
from botend.models import SeasonMeta, WowItemSnapshot, WowItemVariantSnapshot
from botend.portal import spec_detail_views as views
from botend.controller.plugins.portal.SpecDetailAggregationMonitor import SpecDetailAggregationMonitor, publish_stats


RETAIL_CHEST_ICON = 'https://wow.zamimg.com/images/wow/icons/medium/inv_chest_mail_raidhunterworldsoul_d_01.jpg'


def _historical_ptr_identity():
    """Wago 12.1.5.70077 的 Item/ItemSparse 精确查询，保留身份校验所需字段。"""
    build, item_id = '12.1.5.70077', 281236
    name = 'Chestwrap of Palpable Terror'
    item = {'ID': item_id, 'InventoryType': 5, 'ClassID': 4, 'SubclassID': 2}
    sparse = {'ID': item_id, 'InventoryType': 5, 'AllowableClass': -1,
              'OverallQualityID': 4, 'Display_lang': name,
              **{f'StatModifier_bonusStat_{i}': stat for i, stat in
                 enumerate((73, 7, 36, 32, -1, -1, -1, -1, -1, -1))}}
    query = urlencode({'build': build, 'locale': 'enUS', 'filter[ID]': f'exact:{item_id}'})
    evidence = [{'table': table, 'game_build': build, 'locale': 'enUS', 'rows': [row],
                 'url': f'https://wago.tools/db2/{table}?{query}',
                 'filters': {'build': build, 'locale': 'enUS', 'filter': {'ID': f'exact:{item_id}'}},
                 'pagination': dict.fromkeys(('current_page', 'last_page', 'total', 'from', 'to'), 1)
                 | {'next_page_url': None}}
                for table, row in [('Item', item), ('ItemSparse', sparse)]]
    return {'schema_version': 1, 'item_id': item_id, 'game_build': build, 'name': name,
            'inventory_type': 5, 'slot_key': 'chest', 'item_class_id': 4,
            'item_subclass_id': 2, 'allowable_class_mask': -1,
            'source': {'provider': 'wago_db2', 'evidence': evidence}}


class PublicStatsSnapshotTests(TestCase):
    def setUp(self):
        from botend.tests.aggregation_cache_helpers import isolate_work_cache
        isolate_work_cache(self)
        self.root = Path(tempfile.mkdtemp(prefix='public-stats-'))
        self.settings_override = override_settings(MEDIA_ROOT=self.root)
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        self.directory = self.root / 'aggregated/1/Warrior/Arms'
        self.directory.mkdir(parents=True)

    def test_missing_corrupt_legacy_and_complete_files_never_compute(self):
        season = SimpleNamespace(id=1, mplus_encounters=[{'id': 2, 'name': '副本'}], raid_encounters=[{'id': 3}])
        factory = RequestFactory()
        with patch.object(views, '_base_context', side_effect=lambda *args: {'season': season}), \
                patch.object(views, 'render', side_effect=lambda request, template, ctx, **kwargs: ctx), \
                patch.object(views.SpecStatsService, 'get_dungeon_summary', side_effect=AssertionError('请求内重算')), \
                patch.object(views.SpecStatsService, 'get_dungeon_detail', side_effect=AssertionError('请求内重算')), \
                patch.object(views.SpecStatsService, 'get_raid_detail', side_effect=AssertionError('请求内重算')), \
                patch.object(views.SpecStatsService, 'get_raid_overview', side_effect=AssertionError('请求内重算')):
            for content in (None, '{', '{}', json.dumps({'summary': {'sample_size': 7},
                    'dungeons': [{'dungeon_id': 2, 'sample_size': 3}],
                    'zone_groups': [{'bosses': [{'boss_id': 3, 'sample_size': 8}]}]})):
                if content is not None:
                    for filename in ('dungeon.json', 'raid.json'):
                        (self.directory / filename).write_text(content, encoding='utf-8')
                for url, view in (('/', views.SpecDetailDungeonView), ('/?dungeon_id=2', views.SpecDetailDungeonView),
                                  ('/', views.SpecDetailRaidView), ('/?boss_id=3', views.SpecDetailRaidView)):
                    result = view().get(factory.get(url), 'Warrior', 'Arms')
                if content and 'sample_size' in content:
                    self.assertTrue(result['stats_refresh_required'])

    def test_legacy_dungeon_profile_fields_are_hidden_until_wcl_rebuild(self):
        season = SimpleNamespace(id=1, mplus_encounters=[{'id': 2, 'name': '副本'}])
        legacy = {'sample_size': 800, 'dps': {'avg': 123},
                  'secondary_stats': [{'rating': {'median': 916}}],
                  'gear_popularity': {'head': [{'id': 999}]},
                  'race_distribution': [{'race': 'Orc'}],
                  'field_sources': {'gear': 'Raider.IO', 'performance': 'Warcraft Logs'}}
        (self.directory / 'dungeon.json').write_text(json.dumps({'summary': legacy}), encoding='utf-8')
        with patch.object(views, '_base_context', return_value={'season': season}), \
                patch.object(views, 'render', side_effect=lambda request, template, ctx, **kwargs: ctx):
            result = views.SpecDetailDungeonView().get(RequestFactory().get('/'), 'Warrior', 'Arms')
        self.assertTrue(result['stats_refresh_required'])
        self.assertNotIn('dungeon_detail', result)

    def test_generation_owns_display_refresh_and_both_raid_difficulties(self):
        season = SimpleNamespace(id=1, mplus_encounters=[{'id': 2, 'name': '副本'}],
                                 raid_encounters=[{'id': 3, 'name': '首领'}], raid_zones=[])
        with patch('botend.services.wow_item_display.refresh_aggregate_equipment', side_effect=lambda data, **kw: data) as equipment, \
                patch('botend.services.wow_talent_display.refresh_aggregate_talents', side_effect=lambda data, **kw: data) as talents, \
                patch.object(views.SpecStatsService, '_compute_raid_records', side_effect=lambda *a, **kw: {'boss_id': 3}) as raid:
            # This contract targets the shared publication boundary, not the
            # dungeon selector/aggregator (covered with real ORM elsewhere).
            publish_stats(self.directory / 'dungeon.json', {
                '_data_contract': 'wcl-log-v2',
                'dungeons': [{'dungeon_id': 2}],
                'summary': {'sample_size': 17, 'avg': Decimal('12.5')},
            }, 'Warrior', 'Arms')
            SpecDetailAggregationMonitor._aggregate_raid(season, 'Warrior', 'Arms', self.directory)
            self.assertEqual(equipment.call_count, 2)
            self.assertEqual(talents.call_count, 2)
            for refresh in (equipment, talents):
                self.assertEqual([call.kwargs for call in refresh.call_args_list],
                                 [{'class_name': 'Warrior', 'spec_name': 'Arms'}] * 2)
            self.assertEqual(raid.call_count, 2)
        with patch('botend.services.wow_item_display.refresh_aggregate_equipment', side_effect=AssertionError('请求刷新')), \
                patch('botend.services.wow_talent_display.refresh_aggregate_talents', side_effect=AssertionError('请求刷新')):
            data = views._load_json(1, 'Warrior', 'Arms', 'dungeon.json', 'dungeon-all')
            self.assertEqual(data['summary']['sample_size'], 17)
            self.assertEqual(data['summary']['avg'], 12.5)
            raid_data = views._load_json(1, 'Warrior', 'Arms', 'raid.json')
            self.assertEqual([group['difficulty'] for group in raid_data['difficulties']], [5, 4])
            for difficulty in (5, 4):
                detail = views._load_json(1, 'Warrior', 'Arms', 'raid.json', f'raid-{difficulty}-3')
                group = next(item for item in detail['difficulties'] if item['difficulty'] == difficulty)
                self.assertEqual(group['zone_groups'][0]['bosses'][0],
                                 {'boss_id': 3})
        before = (self.directory / 'dungeon.json').read_bytes()
        with patch('botend.services.wow_item_display.refresh_aggregate_equipment', side_effect=RuntimeError('生成失败')):
            with self.assertRaises(RuntimeError):
                publish_stats(self.directory / 'dungeon.json', {}, 'Warrior', 'Arms')
        self.assertEqual((self.directory / 'dungeon.json').read_bytes(), before)

    def _historical_raid_catalog(self):
        from botend.services.wow_item_identity import META_KEY, identity_reference

        season = SeasonMeta.objects.create(id=1, season_key='historic-raid', season_name='历史赛季',
            mplus_zone_id=1, raid_zone_id=2, is_active=True, gear_batch_key='current',
            raid_encounters=[{'id': 3429, 'name': '测试首领'}])
        known_ptr = _historical_ptr_identity()
        self.assertEqual(identity_reference(known_ptr, is_ptr=True)['item_id'], 281236)
        item = WowItemSnapshot.objects.create(item_id=281236, name=known_ptr['name'], name_zh='目录基础名',
            catalog_type='equipment', slot_key='chest', quality=4, icon='inv_chest_cloth_01',
            description_zh='来自旧基础资料的虚构数值 +9999 智力',
            metadata={META_KEY: {'current_by_branch': {'ptr': known_ptr}},
                      'branch_display': {'retail': {'name': known_ptr['name'], 'name_zh': '正式服胸甲',
                                                    'icon': RETAIL_CHEST_ICON}}})
        other = WowItemSnapshot.objects.create(item_id=281237, name_zh='同分支正常装备', catalog_type='equipment')
        for snapshot, branch, amount in [(item, 'retail', 281), (item, 'ptr', 282), (other, 'retail', 283)]:
            WowItemVariantSnapshot.objects.create(item=snapshot, season=season, batch_key='current',
                variant_key=f'{branch}-{snapshot.item_id}', variant_type='drop_equipment',
                item_level=334, data_branch=branch, game_build='12.2.0.71269' if branch == 'ptr' else '12.1.7.71263',
                metadata={'data_branch': branch}, stats_json={'intellect': amount},
                effects_json=[{'description_zh': f'装备：提高 {amount} 点暴击。'}])
        return season, item, known_ptr

    def test_ordinary_raid_gear_preserves_exact_variant_and_neutral_labels(self):
        from botend.services.spec_stats_service import SpecStatsService

        season, _, _ = self._historical_raid_catalog()
        WowItemSnapshot.objects.create(item_id=281238, name_zh='共用胸甲', icon='inv_chest_cloth_01')
        rows = [{'report_code': f'ABCDE{i:011d}', 'fight_id': 1, 'dps': 1000 + i,
                 'gear_json': [{'id': item_id, 'slot': 'chest', 'itemLevel': 334}]}
                for i, item_id in enumerate((281236, 281238))]
        result = SpecStatsService._compute_raid_records(
            rows, season.pk, 3429, '测试首领', 'Druid', 'Restoration', full=True, prepared_log_records=rows)
        exact, neutral = result['gear_popularity']['胸甲']
        self.assertEqual((exact['itemID'], exact['itemLevel'], exact['count'], exact['pct']), (281236, 334, 1, 50.0))
        self.assertEqual(exact['display_name'], '正式服胸甲')
        self.assertIn('+281 智力', exact['display_description'])
        self.assertNotIn('+282 智力', exact['display_description'])
        self.assertFalse(exact.get('item_identity'))
        self.assertEqual((neutral['display_name'], neutral['icon']), ('共用胸甲', 'inv_chest_cloth_01'))

    def test_historical_raid_gear_publishes_observed_level_with_unresolved_tooltip(self):
        from botend.services.site_image_assets import published_image_url
        from botend.services.spec_stats_service import SpecStatsService
        from botend.services.spec_stats_snapshot import publish_projection
        from botend.services.simc_benchmark_result_snapshot import _write
        from botend.services.wow_item_display import load_item_tooltip_metadata, refresh_aggregate_equipment
        from botend.services.wow_item_identity import META_KEY

        season, item, known_ptr = self._historical_raid_catalog()
        rows = [{'report_code': f'ABCDE{i:011d}', 'fight_id': 1, 'dps': 1000 + i,
                 'gear_json': [{'id': 281236, 'slot': 'chest', 'itemLevel': 285 if i < 60 else 334}]
                 if i < 90 else [{'id': 281237, 'slot': 'chest', 'itemLevel': 334}]}
                for i in range(100)]
        result = SpecStatsService._compute_raid_records(
            rows, season.pk, 3429, '测试首领', 'Druid', 'Restoration', full=True,
            prepared_log_records=rows)
        self.assertEqual(result['sample_size'], 100)
        missing, exact = result['gear_popularity']['胸甲']
        self.assertEqual((missing['itemID'], missing['itemLevel'], missing['count'], missing['pct']),
                         (281236, 285, 90, 90.0))
        self.assertEqual((missing['data_branch'], missing['variant_status']), ('retail', 'unresolved'))
        self.assertIn('未解析', missing['display_description'])
        self.assertEqual(missing['display_name'], '正式服胸甲')
        self.assertTrue(missing['icon_url'])
        self.assertEqual(missing['icon_url'], published_image_url(RETAIL_CHEST_ICON))
        self.assertIn('+283 智力', exact['display_description'])
        self.assertEqual((exact['itemLevel'], exact['count'], exact['pct']), (334, 10, 10.0))

        stale = dict(missing, name_zh='旧 PTR 名', catalog_type='equipment', quality=4, item_class_id=4,
                     item_identity=known_ptr, stats={'intellect': 9999}, variant_id=3,
                     effects=['旧 PTR 特效'], reference_variant=True, reference_item_level=334)
        peer = dict(stale, itemLevel=334, data_branch='ptr', count=1, pct=1.0)
        retail = dict(stale, itemLevel=334, count=2, pct=2.0)
        nodes = {'gear_popularity': {'胸甲': [stale, peer, retail]}}
        refresh_aggregate_equipment(nodes, class_name='Druid', spec_name='Restoration')
        self.assertEqual((stale['itemLevel'], stale['count'], stale['pct']), (285, 90, 90.0))
        self.assertEqual(stale['variant_status'], 'unresolved')
        self.assertEqual((stale['stats'], stale['effects'], stale['catalog_type']), ({}, [], ''))
        for key in ('item_identity', 'variant_id', 'quality', 'item_class_id'):
            self.assertIsNone(stale[key])
        self.assertNotIn('reference_item_level', stale)
        self.assertNotIn('旧 PTR', str(stale))
        self.assertEqual(peer['itemLevel'], 334)
        self.assertIn('+282 智力', peer['display_description'])
        self.assertNotIn('+281 智力', peer['display_description'])
        self.assertEqual((retail['data_branch'], retail['variant_status'], retail['item_identity']),
                         ('retail', 'exact', None))
        self.assertIn('+281 智力', retail['display_description'])
        self.assertIn('提高 281 点暴击', retail['display_description'])
        self.assertNotIn('+282 智力', retail['display_description'])
        self.assertNotIn('9999', retail['display_description'])

        branch_display = item.metadata.pop('branch_display')
        item.save(update_fields=['metadata'])
        unlabeled = {'data_branch': 'retail', 'gear_popularity': {'胸甲': [
            {'itemID': 281236, 'itemLevel': level, 'count': 9, 'pct': 90.0} for level in (285, 334)
        ]}}
        refresh_aggregate_equipment(unlabeled)
        for no_label in unlabeled['gear_popularity']['胸甲']:
            self.assertEqual((no_label['data_branch'], no_label['display_name'], no_label['icon'], no_label['stats']),
                             ('retail', '#281236', '', {}))
        item.metadata['branch_display'] = branch_display
        item.save(update_fields=['metadata'])

        path = self.root / 'aggregated/1/Druid/Restoration/raid.json'
        payload = {'_data_contract': 'wcl-log-v2',
                   'difficulties': [{'difficulty': 4, 'zone_groups': [{'zone_id': 2, 'bosses': [result]}]}]}
        # 已发布的旧制品在 GET 仍按原文件读取，后台重投影才会修正陈旧展示数据。
        old = deepcopy(payload)
        old['difficulties'][0]['zone_groups'][0]['bosses'][0]['gear_popularity']['胸甲'][0]['display_description'] = '旧制品展示'
        publish_projection(path, old, _write)
        with patch.object(views, 'AGGREGATED_DIR', str(self.root / 'aggregated')), self.assertNumQueries(0):
            historic = views._load_json(1, 'Druid', 'Restoration', 'raid.json', 'raid-4-3429')
        self.assertIn('旧制品展示', str(historic))

        publish_stats(path, payload, 'Druid', 'Restoration')
        with patch.object(views, 'AGGREGATED_DIR', str(self.root / 'aggregated')), self.assertNumQueries(0):
            fresh = views._load_json(1, 'Druid', 'Restoration', 'raid.json', 'raid-4-3429')
        boss = fresh['difficulties'][0]['zone_groups'][0]['bosses'][0]
        html = BeautifulSoup(render_to_string('portal/spec_detail/raid_stats.html',
                             {'boss_detail': boss, 'class_name': 'Druid', 'spec_name': 'Restoration'}), 'html.parser')
        cards = html.select('.gear-pop-card')
        self.assertIn('装等 285', cards[0].get_text(' ', strip=True))
        self.assertIn('未解析', cards[0].select_one('.popularity-tooltip').get_text(' ', strip=True))
        self.assertNotIn('9999', cards[0].get_text())
        self.assertIn('+283 智力', cards[1].get_text())

        with self.assertRaisesMessage(ValidationError, '缺少同分支精确构建装备身份'):
            load_item_tooltip_metadata([{'item_id': 281236, 'item_level': 285, 'data_branch': 'retail'}])
        bad = deepcopy(known_ptr)
        bad['item_id'] = 1
        item.metadata[META_KEY]['current_by_branch']['ptr'] = bad
        item.save(update_fields=['metadata'])
        with self.assertRaisesMessage(ValidationError, '来源身份不一致或不完整'):
            refresh_aggregate_equipment(nodes)
        item.metadata[META_KEY]['current_by_branch']['ptr'] = known_ptr
        item.metadata[META_KEY]['current_by_branch']['retail'] = bad
        item.save(update_fields=['metadata'])
        with self.assertRaisesMessage(ValidationError, '来源身份不一致或不完整'):
            refresh_aggregate_equipment(nodes)

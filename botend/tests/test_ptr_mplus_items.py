import csv
import json
from contextlib import nullcontext
from datetime import datetime, timezone
from io import StringIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

import requests
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from botend.models import MonitorTask, PtrMplusFight, PtrMplusSample, WowItemSnapshot
from botend.services.ptr_mplus_collector import sync_ptr_mplus
from botend.services.ptr_mplus_items import (
    WAGO_SOURCE, WOWHEAD_SOURCE, collect_ptr_mplus_enchant_ids, collect_ptr_mplus_item_ids,
    fetch_wago_ptr_item_icons, fetch_wago_ptr_item_sparse, fetch_wowhead_ptr2_tooltip,
    find_missing_ptr_item_ids, sync_ptr_mplus_enchants, sync_ptr_mplus_items, upsert_ptr_item_display,
)
from botend.services.ptr_mplus_dps_rankings import ptr_mplus_snapshot_dir
from botend.services.ptr_mplus_selection import get_ptr_mplus_config
from botend.services.ptr_mplus_spec_stats import load_ptr_spec_summary
from botend.services.wcl_combatant_store import persist_events
from botend.services.wow_item_display import item_display_metadata, load_enchantment_catalog, refresh_localized_equipment


NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
HELM = 281847
GEM = 288773
HEADER = 'ID,Display_lang,Description_lang,OverallQualityID'


class Response:
    def __init__(self, *, lines=(), payload=None, status=200):
        self.lines = lines
        self.payload = payload
        self.status_code = status
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def iter_lines(self):
        for line in self.lines:
            yield line.encode('utf-8')

    def json(self):
        return self.payload


class PtrSources:
    def __init__(self, *, unavailable=()):
        self.unavailable = unavailable
        self.calls = []
        self.headers = {}

    def get(self, url, *, timeout, params=None, stream=False):
        self.calls.append((url, params))
        if params:
            if not stream:
                raise AssertionError('Wago CSV 请求必须流式读取')
            if '/ItemSparse/' not in url:
                return Response()
            item_id = params['filter[ID]']
            if item_id in self.unavailable:
                raise requests.Timeout()
            return Response(lines=(
                HEADER, f'{item_id},测试服物品{item_id},不同难度的说明,4',
            ))
        item_id = int(url.split('/item/')[1].split('?')[0])
        if item_id in self.unavailable:
            raise requests.Timeout()
        return Response(payload={'name': f'PTR Item {item_id}', 'icon': '8063298', 'quality': 4, 'tooltip': (
            f'<b>PTR Item {item_id}</b><br>Binds when picked up<br><span>Use: Grants 123 Haste.</span>'
        )})


class PtrItemTransportTests(SimpleTestCase):
    def test_wago_single_ids_enforce_identity_and_continue_after_error(self):
        with patch('botend.services.ptr_mplus_items.requests.get') as get:
            self.assertEqual(fetch_wago_ptr_item_sparse([]), {})
            get.assert_not_called()
            response = Response(lines=(HEADER, '2,无关物品,无关,3', '3,稀有头盔,One line,4'))
            get.side_effect = [requests.Timeout(), response]
            self.assertEqual(fetch_wago_ptr_item_sparse([3, 1]), {
                3: {'name_zh': '稀有头盔', 'description': 'One line', 'quality': 4},
            })
        for call, item_id in zip(get.call_args_list, (1, 3)):
            self.assertEqual(call.kwargs['params'], {'product': 'wowxptr', 'locale': 'zhCN', 'filter[ID]': item_id})
        self.assertTrue(response.closed)

    def test_wago_bulk_reads_one_stream_and_stops_at_last_match(self):
        def lines():
            yield HEADER
            yield '90,无关,无关,1'
            yield '1,硬化护甲,"说明，含逗号'
            yield '另起一行",4'
            for item_id in range(2, 17):
                yield f'{item_id},PTR Item {item_id},Plain description,3'
            self.fail('已收齐目标 ID 后仍在读取响应')

        response = Response(lines=lines())
        with patch('botend.services.ptr_mplus_items.requests.get', return_value=response) as get:
            result = fetch_wago_ptr_item_sparse(range(1, 17))
        self.assertEqual(list(result), list(range(1, 17)))
        self.assertEqual(result[1], {'name_zh': '硬化护甲', 'flavor_zh': '说明，含逗号\n另起一行', 'quality': 4})
        self.assertEqual(result[16]['name'], 'PTR Item 16')
        get.assert_called_once_with('https://wago.tools/db2/ItemSparse/csv',
                                    params={'product': 'wowxptr', 'locale': 'zhCN'}, stream=True, timeout=20)
        self.assertTrue(response.closed)

    def test_wago_sparse_stats_inventory_set_and_description_kinds(self):
        header = HEADER + ',ItemLevel,InventoryType,ItemSet,StatModifier_bonusStat_0,StatPercentEditor_0,StatModifier_bonusStat_1,StatPercentEditor_1'
        session = WagoSources({'ItemSparse': (
            header, f'{HELM},样本头盔,旧风味说明,4,219,1,2127,36,65,32,35',
            f'{GEM},样本宝石,使用：提高急速。,4,1,0,0,32,40,-1,0',
        )})
        results = fetch_wago_ptr_item_sparse([HELM, GEM], session=session)
        gear, gem = results[HELM], results[GEM]
        self.assertEqual(gear['stat_types'], [{'key': 'haste', 'weight': 65}, {'key': 'crit', 'weight': 35}])
        self.assertEqual((gear['item_set_id'], gear['inventory_type'], gear['db2_item_level']), (2127, 1, 219))
        self.assertEqual(gear['flavor_zh'], '旧风味说明')
        self.assertNotIn('description_zh', gear)
        self.assertEqual(gem['description_zh'], '使用：提高急速。')
        self.assertNotIn('flavor_zh', gem)

    def test_wago_icon_chain_uses_direct_then_appearance_and_manifest(self):
        session = WagoSources({
            'Item': ('ID,IconFileDataID', '10,132759', '11,0', '12,0'),
            'ItemModifiedAppearance': ('ID,ItemID,ItemAppearanceID,OrderIndex', '5,11,0,0', '6,11,140226,1',
                                       '7,11,140246,2', '8,12,0,0'),
            'ItemAppearance': ('ID,DefaultIconFileDataID', '140226,8063298', '140246,999'),
            'ManifestInterfaceData': ('ID,FileName', '132759,INV_Chest_Samurai.blp'),
        })
        self.assertEqual(fetch_wago_ptr_item_icons([10, 11, 12], session=session),
                         {10: 'inv_chest_samurai', 11: '8063298'})
        self.assertIn(('ItemModifiedAppearance', {'product': 'wowxptr', 'locale': 'zhCN', 'filter[ItemID]': 11}),
                      session.calls)
        self.assertNotIn(('ItemAppearance', {'product': 'wowxptr', 'locale': 'zhCN', 'filter[ID]': 140246}),
                         session.calls)

    def test_wowhead_reads_ptr2_cleaned_tooltip_and_drops_placeholder_icon(self):
        response = Response(payload={
            'name': '  Sample Trinket ', 'quality': 'epic', 'icon': 'icons/INV_Misc_QuestionMark.png',
            'tooltip': '<b>Sample Trinket</b><br><!--pts-->Binds when picked up<br><span>Use: Gain 20 Haste.</span>',
        })
        with patch('botend.services.ptr_mplus_items.requests.get', return_value=response) as get:
            self.assertEqual(fetch_wowhead_ptr2_tooltip(HELM), {
                'name': 'Sample Trinket', 'quality': 4, 'description': 'Use: Gain 20 Haste.',
            })
        get.assert_called_once_with(f'https://nether.wowhead.com/ptr-2/tooltip/item/{HELM}?locale=enus', timeout=15)
        self.assertTrue(response.closed)


class WagoSources:
    def __init__(self, tables, *, blocked=False):
        self.tables = tables
        self.blocked = blocked
        self.calls = []
        self.wowhead_calls = []

    def get(self, url, *, timeout, params=None, stream=False):
        if not params:
            self.wowhead_calls.append(url)
            return Response(status=403 if self.blocked else 404)
        table = url.rsplit('/', 2)[1]
        self.calls.append((table, params))
        lines = self.tables.get(table)
        if lines is None:
            return Response(status=404)
        columns, *rows = list(csv.reader(lines))
        for key, ident in params.items():
            if key.startswith('filter['):
                index = columns.index(key.removeprefix('filter[').removesuffix(']'))
                rows = [row for row in rows if row[index] == str(ident)]
        output = StringIO()
        csv.writer(output).writerows([columns, *rows])
        return Response(lines=output.getvalue().splitlines())


class PtrItemSyncTests(TestCase):
    def setUp(self):
        self.config = get_ptr_mplus_config()

    def fact(self, code, gear, *, zone_id=64, is_timed=True, status='fetched', actor_id=1):
        if actor_id == 1:
            fight = PtrMplusFight.objects.create(report_code=code, fight_id=1, zone_id=zone_id, encounter_id=161195,
                                                fight_started_at=NOW, keystone_level=16, is_timed=is_timed,
                                                fetch_status=status)
            PtrMplusSample.objects.create(fight=fight, actor_id=1, class_name='Mage', spec_name='Fire',
                                         role='dps', character_name='Sample', realm='Broxigar', dps=100)
        persist_events(code, {1: [dict(fight=1, sourceID=actor_id, specID=63, gear=gear,
                                       source={'id': actor_id, 'name': 'Sample', 'server': 'Broxigar'})]}, fetched_at=NOW)

    def test_collects_only_fetched_timed_ptr_sample_gear_and_gems(self):
        self.fact('ptr', [{'id': HELM, 'slot': 0, 'gems': [{'id': str(GEM)}, {'id': 0}]},
                          {'id': HELM, 'slot': 1}, {'id': -5}, {'id': True}])
        self.fact('ptr', [{'id': 91}], actor_id=2)
        self.fact('retail', [{'id': 92}], zone_id=60)
        self.fact('pending', [{'id': 93}], status='pending')
        self.fact('untimed', [{'id': 94}], is_timed=False)
        self.assertEqual(collect_ptr_mplus_item_ids(self.config), [HELM, GEM])

    def test_missing_and_upsert_keep_retail_root_and_prefer_authority(self):
        existing = WowItemSnapshot.objects.create(
            item_id=HELM, name='Retail', name_zh='正式服中文', description='Retail detail',
            description_zh='正式服说明', icon='retail_icon', quality=3, source='wowhead',
            metadata={'branch_display': {'retail': {'name': 'Live'}, 'ptr': {
                'name_zh': '旧测试服官中', 'icon': 'named_ptr_icon', 'source': WAGO_SOURCE,
            }}, 'other': ['keep']},
        )
        complete = WowItemSnapshot.objects.create(
            item_id=700, metadata={'branch_display': {'ptr': {
                'name': 'PTR only', 'icon': 'valid_ptr_icon', 'source': WOWHEAD_SOURCE, 'wago_enriched': True,
            }}},
        )
        before = WowItemSnapshot.objects.values().get(pk=existing.pk)
        self.assertEqual(find_missing_ptr_item_ids([HELM, GEM, complete.item_id]), [HELM, GEM])
        self.assertEqual(find_missing_ptr_item_ids([HELM, GEM, complete.item_id], force=True), [700, HELM, GEM])
        facts = dict(name='PTR item', name_zh='English', description_zh='官方说明', icon='8063298',
                     quality=4, source=WOWHEAD_SOURCE)
        self.assertEqual(upsert_ptr_item_display(HELM, facts), 'updated')
        after = WowItemSnapshot.objects.values().get(pk=existing.pk)
        self.assertEqual({k: v for k, v in before.items() if k not in ('metadata', 'updated_at')},
                         {k: v for k, v in after.items() if k not in ('metadata', 'updated_at')})
        self.assertEqual(after['metadata']['branch_display']['retail'], {'name': 'Live'})
        self.assertEqual(after['metadata']['other'], ['keep'])
        ptr = after['metadata']['branch_display']['ptr']
        self.assertEqual((ptr['name_zh'], ptr['description_zh'], ptr['icon'], ptr['quality']),
                         ('旧测试服官中', '官方说明', 'named_ptr_icon', 4))
        self.assertNotIn('tooltip_icon', ptr)
        self.assertEqual(upsert_ptr_item_display(HELM, facts), 'skipped')
        self.assertEqual(WowItemSnapshot.objects.values().get(pk=existing.pk), after)
        self.assertEqual(upsert_ptr_item_display(GEM, {'quality': 4}), 'skipped')
        self.assertEqual(upsert_ptr_item_display(GEM, {'name_zh': '测试宝石', 'source': WAGO_SOURCE}), 'created')
        item = WowItemSnapshot.objects.get(item_id=GEM)
        self.assertEqual((item.name, item.name_zh, item.icon, item.quality, item.source), ('', '', '', 0, WAGO_SOURCE))
        self.assertEqual(item_display_metadata(HELM, existing)['wowhead_url'], f'https://www.wowhead.com/cn/item={HELM}')

    def test_regular_sync_honors_limit_and_zero_network_when_complete(self):
        self.fact('ptr', [{'id': HELM, 'gems': [{'id': GEM}]}])
        sources = PtrSources(unavailable=(HELM,))
        result = sync_ptr_mplus_items(self.config, limit=1, sleep_seconds=0, session=sources)
        self.assertEqual(result, dict(scanned=2, missing=2, attempted=1, created=0, updated=0, skipped=0, failed=1))
        result = sync_ptr_mplus_items(self.config, sleep_seconds=0, session=sources)
        self.assertEqual((result['failed'], result['created']), (1, 1))
        self.assertTrue(WowItemSnapshot.objects.filter(item_id=GEM).exists())

        command = 'botend.services.ptr_mplus_items.requests.Session'
        available = PtrSources()
        with patch(command, return_value=nullcontext(available)) as session:
            for override in ({'dry_run': True}, {'sync_items': False}):
                summary = sync_ptr_mplus(client=object(), skip_discover=True, skip_details=True, now=NOW, **override)
                self.assertNotIn('items', summary)
            session.assert_not_called()
            summary = sync_ptr_mplus(client=object(), skip_discover=True, skip_details=True, now=NOW)
            self.assertEqual(summary['items']['created'], 1)
            summary = sync_ptr_mplus(client=object(), skip_discover=True, skip_details=True, now=NOW)
            self.assertEqual(summary['items']['attempted'], 0)
            session.assert_called_once()

    def test_cli_enriches_recomputes_and_projects_ptr_names_links_and_icon(self):
        self.fact('ptr', [{'id': HELM, 'slot': 0, 'itemLevel': 380, 'gems': [{'id': GEM}]}])
        MonitorTask.objects.create(name='PtrMplusMonitor', target='')
        command = 'botend.management.commands.sync_ptr_mplus_stats'
        available = PtrSources()
        stdout = StringIO()
        source_icon = 'https://wow.zamimg.com/images/wow/icons/medium/8063298.jpg'
        published_icon = 'https://cdn.example.test/verified.jpg'
        with TemporaryDirectory() as media, self.settings(MEDIA_ROOT=media), patch(
            f'{command}.monitor_task_execution', return_value=nullcontext(),
        ) as lease, patch(f'{command}.sync_ptr_mplus') as wcl, patch(
            'botend.services.ptr_mplus_items.requests.Session', return_value=nullcontext(available),
        ), patch('botend.services.site_image_assets.exact_receipt_url',
                 side_effect=lambda url: published_icon if url == source_icon else ''), patch(
            'botend.services.ptr_mplus_spec_stats.timezone.now', return_value=NOW,
        ):
            call_command('sync_ptr_mplus_stats', '--sync-items', '--max-items', '1', stdout=stdout)
            summary = json.loads(stdout.getvalue())
            self.assertNotIn('publish', summary)
            self.assertEqual(summary['items']['created'], 1)
            stdout = StringIO()
            call_command('sync_ptr_mplus_stats', '--recompute-only', '--sync-items', stdout=stdout)
            summary = json.loads(stdout.getvalue())
            self.assertEqual((summary['items']['created'], summary['publish']['total_samples']), (1, 1))
            stats = load_ptr_spec_summary('Mage', 'Fire')
            for item, item_id in ((stats['gear_popularity']['头盔'][0], HELM), (stats['gem_popularity'][0], GEM)):
                self.assertEqual(item['display_name'], f'测试服物品{item_id}')
                self.assertEqual(item['wowhead_url'], f'https://www.wowhead.com/ptr-2/item={item_id}')
                self.assertEqual(item['icon_url'], published_icon)
                self.assertEqual(item['quality'], 4)
                self.assertIn('不同难度的说明', item['tooltip'])
            self.assertEqual(lease.call_count, 2)
            wcl.assert_not_called()
            with self.assertRaises(CommandError):
                call_command('sync_ptr_mplus_stats', '--sync-items', '--max-items', '-1')
        with patch('botend.services.site_image_assets.exact_receipt_url', return_value=''), patch(
                'botend.services.published_wow_icons.indexed_icon_url', return_value=''):
            row = refresh_localized_equipment([{'id': HELM}], data_branch='ptr')[0]
        self.assertFalse(row.get('icon_url'))
        self.assertEqual(row['icon'], '8063298')

    def test_wago_403_fallback_enriches_all_items_and_preserves_named_icon(self):
        self.fact('ptr', [{'id': iid} for iid in range(101, 106)])
        def old_ptr(iid, **facts):
            WowItemSnapshot.objects.create(item_id=iid, metadata={'branch_display': {'ptr': facts}})

        old_ptr(101, name_zh='样本 101', description_zh='旧风味说明', icon='old_named_icon', source=WAGO_SOURCE)
        header = HEADER + ',InventoryType,ItemSet,StatModifier_bonusStat_0,StatPercentEditor_0'
        placeholder = ','.join(f'Field_12_2_0_71269_{ix:03}_lang' for ix in range(4))
        sources = WagoSources({
            'ItemSparse': (header, *(f'{iid},样本 {iid},旧风味说明,4,1,2127,36,60' for iid in range(101, 106))),
            'Item': ('ID,IconFileDataID', *(f'{iid},{8063298 + iid - 101}' for iid in range(101, 106))),
            'ItemSet': ('ID,Name_lang', '2127,测试套装'),
            'ItemSetSpell': ('ID,ItemSetID,SpellID,ChrSpecID,Threshold', '1,2127,901,0,2', '2,2127,902,63,4',
                             '3,2127,903,0,3', '4,2127,904,63,4'),
            'Spell': ('ID,' + placeholder, '901,二件,,急速提高。,', '902,四件,,火焰伤害提高。,'),
        }, blocked=True)
        summary = sync_ptr_mplus_items(self.config, session=sources, sleep_seconds=0)
        self.assertEqual((summary['created'], summary['updated'], summary['failed']), (4, 1, 0))
        self.assertEqual(len(sources.wowhead_calls), 3)
        self.assertEqual(find_missing_ptr_item_ids(range(101, 106)), [])
        facts = {item.item_id: item.metadata['branch_display']['ptr'] for item in WowItemSnapshot.objects.all()
                 if 101 <= item.item_id <= 105}
        self.assertEqual(facts[101]['icon'], 'old_named_icon')
        self.assertEqual(facts[105]['icon'], '8063302')
        self.assertEqual(facts[105]['stat_types'], [{'key': 'haste', 'weight': 60}])
        self.assertNotIn('description_zh', facts[101])
        self.assertEqual(facts[101]['flavor_zh'], '旧风味说明')
        self.assertEqual(facts[105]['set_name'], '测试套装')
        self.assertEqual(facts[105]['set_bonuses'], [
            {'threshold': 2, 'spec_id': 0, 'text': '急速提高。'},
            {'threshold': 4, 'spec_id': 63, 'text': '火焰伤害提高。'},
        ])

    def test_enchant_sync_localizes_scrolls_and_unlinked_runes_only_in_ptr(self):
        scrolls = {eid: 244000 + eid - 8000 for eid in range(8100, 8140)}
        runes = {3368: '堕落十字军符文', 3370: '冰锋符文', 3847: '岩肤石像鬼符文', 6241: '鲜红符文', 6245: '天启符文'}
        permanent = sorted(scrolls.keys() | runes.keys())
        self.fact('enchants', [{'id': HELM, 'permanentEnchant': eid, 'temporaryEnchant': 8052} for eid in permanent])
        self.assertEqual(collect_ptr_mplus_enchant_ids(self.config), permanent)
        WowItemSnapshot.objects.bulk_create([
            WowItemSnapshot(item_id=iid, enchantment_id=eid, name_zh='正式服卷轴', icon='retail_icon', quality=3,
                            metadata={'branch_display': {'ptr': {'name': 'Old'}, 'retail': {'name': 'Live'}}}
                            if eid != 8100 else {})
            for eid, iid in scrolls.items()
        ])
        before = list(WowItemSnapshot.objects.filter(enchantment_id__in=scrolls).order_by('pk').values(
            'pk', 'enchantment_id', 'name', 'name_zh', 'icon', 'quality', 'description_zh', 'source'))
        sources = WagoSources({
            'ItemSparse': (HEADER, *(f'{iid},测试服附魔 {eid},,4' for eid, iid in scrolls.items())),
            'Item': ('ID,IconFileDataID', *(f'{iid},132759' for iid in scrolls.values())),
            'ManifestInterfaceData': ('ID,FileName', '132759,INV_Chest_Samurai.blp'),
            'SpellItemEnchantment': ('ID,Name_lang', *(f'{eid},|A:Icon:14:14|a{zh}|TIcon:14:14|t' for eid, zh in runes.items())),
        })
        with TemporaryDirectory() as media, self.settings(MEDIA_ROOT=media):
            sync = sync_ptr_mplus_items(self.config, session=sources, sleep_seconds=0)
            self.assertEqual(sync['enchants'], dict(scanned=45, scrolls=40, runes=5, unresolved=0))
            path = ptr_mplus_snapshot_dir() / 'enchantments.json'
            data = json.loads(path.read_text(encoding='utf-8'))
            self.assertEqual(data['enchantments']['3368'], dict(enchantment_id=3368, name_zh=runes[3368]))
            localized = load_enchantment_catalog(permanent, data_branch='ptr')
            self.assertEqual(len(localized), 45)
            self.assertEqual(localized[8100]['icon'], 'inv_chest_samurai')
            self.assertEqual(localized[8100]['name_zh'], '测试服附魔 8100')
            self.assertEqual(localized[3370]['name_zh'], '冰锋符文')
            self.assertEqual(load_enchantment_catalog([8100])[8100]['name_zh'], '正式服卷轴')
            self.assertNotIn(3368, load_enchantment_catalog([3368]))
            requests_before = len(sources.calls)
            self.assertEqual(sync_ptr_mplus_enchants(self.config, session=sources),
                             dict(scanned=45, scrolls=0, runes=0, unresolved=0))
            self.assertEqual(len(sources.calls), requests_before)
        after = list(WowItemSnapshot.objects.filter(enchantment_id__in=scrolls).order_by('pk').values(
            'pk', 'enchantment_id', 'name', 'name_zh', 'icon', 'quality', 'description_zh', 'source'))
        self.assertEqual(after, before)

    def test_pending_icon_cli_only_prints_unpublished_ptr_urls(self):
        self.fact('ptr', [{'id': HELM, 'gems': [{'id': GEM}]}])
        for item_id, icon in ((HELM, '8989901'), (GEM, '8063298'), (17, '8989902')):
            upsert_ptr_item_display(item_id, {'icon': icon, 'source': WAGO_SOURCE})
        stdout = StringIO()
        base = 'https://wow.zamimg.com/images/wow/icons/medium/'
        with patch('botend.services.site_image_assets.exact_receipt_url',
                   side_effect=lambda url: 'https://example.test/icon.jpg' if url == base + '8063298.jpg' else ''), patch(
            'botend.services.published_wow_icons.indexed_icon_url', return_value='',
        ), patch('botend.management.commands.sync_ptr_mplus_stats.monitor_task_execution') as lease, patch(
            'botend.services.ptr_mplus_items.requests.get',
        ) as network:
            call_command('sync_ptr_mplus_stats', '--list-pending-icons', stdout=stdout)
            self.assertEqual(stdout.getvalue().splitlines(), [base + '8989901.jpg'])
            lease.assert_not_called()
            network.assert_not_called()
            with self.assertRaises(CommandError):
                call_command('sync_ptr_mplus_stats', '--list-pending-icons', '--sync-items')

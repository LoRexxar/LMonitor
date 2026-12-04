import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase

from botend.journal_models import JournalEncounter, JournalInstance, JournalRelease, JournalState
from botend.models import SeasonMeta, WowDataUpdateState, WowItemSnapshot, WowItemVariantSnapshot, WowTalentVersion
from botend.services.ptr_journal_gear_overlay import (
    _load_artifact,
    import_ptr_journal_gear_overlay,
)


class PtrJournalGearOverlayTests(TestCase):
    def test_ptr12_catalog_keeps_combat_effect_trinket_and_excludes_cosmetic(self):
        from botend.services.ptr_12_2_preview import collect_gear

        rows = [{'id': 1327, 'kind': 'raid', 'name': '世界之核', 'encounters': [{
            'id': 4000, 'name': '预览首领', 'order': 1, 'loot': [{'item_id': 292506}, {'item_id': 281643}],
        }]}]
        items = [{'ID': str(i), 'ClassID': '4', 'SubclassID': '0'} for i in (292506, 281643)]
        english = {292506: {'ID': '292506', 'InventoryType': '1', 'Display_lang': 'Test Glasses'},
                   281643: {'ID': '281643', 'InventoryType': '12', 'Display_lang': 'Test Trinket'}}
        payloads = {
            292506: {'name': 'Test Glasses', 'tooltip': '<span class="whtt-transmogrified-to">Cosmetic</span>'
                     '<br>Item Level <!--ilvl-->1<br>Use: Add this appearance to your Warband collection.'},
            281643: {'name': 'Test Trinket', 'tooltip': 'Item Level <!--ilvl-->380<br>'
                     'Upgrade Level: Myth <!--uindex-->6/6<br>'
                     'Equip: Your attacks may summon a helper.'},
        }
        with TemporaryDirectory() as directory:
            for item_id, payload in payloads.items():
                (Path(directory) / f'{item_id}.json').write_text(json.dumps(payload), encoding='utf-8')
            variants, missing, cosmetics = collect_gear(
                rows, {'Item': items, 'ItemSparse': list(english.values())}, english, '12.2.0.71269',
                lambda text: None, cache_dir=directory,
            )
        self.assertEqual(cosmetics, {292506})
        self.assertFalse(missing)
        self.assertEqual(set(variants), {281643})
        trinket = variants[281643]
        self.assertEqual((trinket['upgrade_track'], trinket['track_rank'], trinket['item_level']), ('myth', 6, 380))
        self.assertFalse(trinket['stats_json'])
        self.assertTrue(trinket['effects_json'])

    def test_ptr12_candidate_is_reused_without_network_and_preserves_retail(self):
        from botend.services.gear_builder_branch import PTR_SEASON
        from botend.services.ptr_12_2_preview import PTR_TIER, sync_ptr_12_2_preview

        build = '12.2.0.71269'
        WowDataUpdateState.objects.create(branch='ptr', published_build=build)
        WowTalentVersion.objects.create(key='ptr12-test', branch='ptr', is_active=True, current_build=build)
        state = JournalState.objects.select_related('active_release').get(pk='wow-zhCN')
        previous = state.active_release
        previous.manifest['catalog'] = {
            'art_ids': [], 'tiers': [{'id': 70, 'name': '正式服', 'order': 11}],
            'difficulties': [{'id': 14, 'name': '普通', 'context': 3}],
        }
        previous.save(update_fields=['manifest'])
        item = WowItemSnapshot.objects.get(gear_variants__season=self.season)
        before = item.name_zh
        item.icon, item.source = '8593518', 'wago-db2'
        item.save(update_fields=['icon', 'source'])
        source_icon = 'https://wow.zamimg.com/images/wow/icons/medium/8593518.jpg'
        published_icon = 'https://oss.wowdaily.cn/wow_icons_oss/medium/8593518.jpg'
        receipts = {}
        drop = {'id': 1, 'item_id': item.item_id, 'name': '测试服掉落', 'quality': 4, 'slot': 1,
                'class_id': 4, 'subclass_id': 4, 'icon': 900002, 'description': '', 'faction': 'both',
                'condition_id': 0, 'display_season_id': 0, 'difficulty_ids': [14],
                'url': f'https://www.wowhead.com/ptr-2/item={item.item_id}'}
        rows = [{
            'id': 1327, 'name': '世界之核', 'kind': 'raid', 'expansion': 11, 'tier_ids': [-122],
            'difficulty_ids': [14], 'boss_counts': {'14': 1},
            'encounters': [{'id': 4000, 'name': '预览首领', 'order': 1, 'difficulty_ids': [14],
                            'sections': [], 'loot': [drop], 'description': '', 'creatures': []}],
        }]
        catalog = {'art_ids': [], 'tiers': [PTR_TIER], 'difficulties': [{'id': 14, 'name': 'PTR', 'context': 9}]}
        report = {'encounters_without_sections': [4000], 'encounters_without_loot': [4000]}
        variants = {item.item_id: {'variant_key': 'ptr2-tooltip:380', 'variant_type': 'drop_equipment',
                                  'item_level': 380, 'stats_json': {'intellect': 111}, 'compatible_slots': ['head'],
                                  'metadata': {'variant_scope': 'ptr-2-default',
                                               'tooltip_evidence': {'sha256': 'a' * 64, 'url':
                                                   f'https://nether.wowhead.com/ptr-2/tooltip/item/{item.item_id}?locale=enus'},
                                               'ptr_item': {'name_zh': '测试服同 ID 装备', 'icon': '8593518',
                                                            'source': 'wowhead_ptr_2', 'slot_key': 'head', 'inventory_type': 1}}}}
        with TemporaryDirectory() as directory, patch('botend.services.download_checkpoint.fsync_directory'), \
                patch('botend.services.site_image_assets._published', return_value=receipts), \
                patch('botend.services.published_wow_icons._index', return_value={}), \
                patch('botend.services.ptr_12_2_preview._source_build') as discover, \
                patch('botend.services.ptr_12_2_preview.collect_journal', return_value=(rows, catalog, report, {}, {})), \
                patch('botend.services.ptr_12_2_preview.collect_gear', return_value=(variants, {}, set())) as collect:
            candidate = sync_ptr_12_2_preview(build, directory)
            self.assertEqual(candidate['image_plan']['gear_icons'], [source_icon])
            self.assertFalse(SeasonMeta.objects.filter(season_key=PTR_SEASON).exists())
            options = dict(apply=True, candidate=candidate['candidate'], confirm_sha256=candidate['sha256'])
            result = sync_ptr_12_2_preview(build, directory, **options)
            self.assertFalse(result['unchanged'])
            self.assertTrue(sync_ptr_12_2_preview(build, directory, **options)['unchanged'])
            discover.assert_called_once()
            collect.assert_called_once()
            state.refresh_from_db()
            season = SeasonMeta.objects.get(season_key=PTR_SEASON)
            self.assertFalse(season.is_active)
            self.assertEqual(state.active_release.manifest['catalog']['difficulties'][0]['context'], 3)
            self.assertEqual(set(state.active_release.instances.values_list('journal_id', flat=True)), {10, 1327})
            call_command('refresh_journal_snapshot')
            call_command('refresh_journal_loot_snapshots', instance=1327)
            listing = self.client.get('/portal/api/adventure-journal/?tier=-122').json()
            self.assertEqual([row['id'] for row in listing['instances']], [1327])
            path = '/portal/api/adventure-journal/1327/'
            loot = self.client.get(path + '?tab=loot').json()['loot'][0]
            self.assertEqual((loot['item_id'], loot['name']), (item.item_id, '测试服掉落'))
            self.assertEqual(loot['details']['status'], 'unresolved')
            self.assertIsNone(loot['details']['item_level'])
            self.assertIn('PTR-2 默认变体为装等 380', loot['details']['note'])
            tooltip_path = path + f'tooltip/item/{item.item_id}/'
            tooltip = self.client.get(tooltip_path).json()
            self.assertEqual(tooltip['source'], '12.2 PTR')
            self.assertEqual(tooltip['url'], drop['url'])
            self.assertEqual((loot['icon_url'], loot['icon'], tooltip['icon']), ('', 0, ''))
            gear_url = '/portal/api/gear-builder/catalog/?class=Mage&spec=Frost&slot='
            self.assertEqual(self.client.get(gear_url + 'head&branch=ptr').json()['items'][0]['icon_url'], '')

            # 发布图标后，先前缓存的掉落列表也会读到新凭据。
            receipts[source_icon] = published_icon
            self.assertEqual(self.client.get(gear_url + 'head&branch=ptr').json()['items'][0]['icon_url'], published_icon)
            self.assertEqual(self.client.get(gear_url + 'chest').json()['items'][0]['icon_url'], '')
            loot = self.client.get(path + '?tab=loot').json()['loot'][0]
            self.assertEqual((loot['icon_url'], loot['details']['icon']), (published_icon, published_icon))
            self.assertEqual(self.client.get(tooltip_path).json()['icon'], published_icon)

            ptr_variant = WowItemVariantSnapshot.objects.get(season=season)
            ptr_variant.metadata['tooltip_evidence']['url'] = 'https://nether.wowhead.com/ptr-2/tooltip/item/1?locale=enus'
            ptr_variant.save(update_fields=['metadata'])
            self.assertEqual(self.client.get(gear_url + 'head&branch=ptr').json()['items'][0]['icon_url'], '')
            item.refresh_from_db()
            self.assertEqual(item.name_zh, before)
            collect.return_value = ({}, {item.item_id: 'PTR-2 缺少原有变体'}, set())
            incomplete = sync_ptr_12_2_preview(build, directory)
            with self.assertRaisesRegex(ValueError, '保留原发布'):
                sync_ptr_12_2_preview(build, directory, apply=True,
                                      candidate=incomplete['candidate'], confirm_sha256=incomplete['sha256'])
            season.refresh_from_db()
            self.assertEqual(season.gear_batch_key, result['batch'])

    def setUp(self):
        from botend.tests.journal_snapshot_fixtures import isolate_journal_snapshots
        isolate_journal_snapshots(self)
        release = JournalRelease.objects.create(
            build='12.1.0.69299',
            status='completed',
            manifest={'tables': {'JournalInstance': {'source_build': '12.1.0.69299'}}},
            report={'instances': 1, 'encounters': 1, 'sections': 1, 'loot': 1},
        )
        instance = JournalInstance.objects.create(
            release=release,
            journal_id=10,
            name='正式服测试团本',
            kind='raid',
            expansion=1200,
            payload={
                'id': 10,
                'name': '正式服测试团本',
                'kind': 'raid',
                'expansion': 1200,
                'tier_ids': [70],
                'difficulty_ids': [14],
                'boss_counts': {'14': 1},
            },
        )
        JournalEncounter.objects.create(
            instance=instance,
            journal_id=30,
            name='正式服测试首领',
            order=1,
            payload={'id': 30, 'name': '正式服测试首领', 'order': 1, 'sections': [], 'loot': [],
                     'description': '', 'creatures': [], 'difficulty_ids': [14]},
        )
        JournalState.objects.create(key='wow-zhCN', active_release=release)
        self.season = SeasonMeta.objects.create(
            season_key='ptr-overlay-test',
            season_name='PTR Overlay Test',
            is_active=True,
            mplus_zone_id=1,
            raid_zone_id=2,
            game_build='12.1.0.69299',
            gear_batch_key='active-live-batch',
            gear_sync_status='ready',
        )
        live_item = WowItemSnapshot.objects.create(
            item_id=190001,
            name='Existing Live Item',
            quality=4,
            catalog_type='equipment',
            inventory_type=5,
            slot_key='chest',
            item_class_id=4,
            item_subclass_id=1,
            armor_type='布甲',
            allowable_class_mask=-1,
        )
        WowItemVariantSnapshot.objects.create(
            season=self.season,
            batch_key='active-live-batch',
            game_build='12.1.0.69299',
            item=live_item,
            variant_key='live-existing',
            variant_type='drop_equipment',
            item_level=300,
            compatible_slots=['chest'],
            stats_json={'intellect': 100},
            source_json=[{'type': 'raid'}],
        )

    def test_artifact_rejects_empty_exact_build_variant(self):
        artifact = Path(settings.BASE_DIR) / 'botend' / 'data' / 'ptr_kithix_unbound_12_1_5.json'
        payload = json.loads(artifact.read_text(encoding='utf-8'))
        payload['gear']['items'][0]['variants'][0]['stats'] = {}
        with TemporaryDirectory() as temp_dir:
            broken = Path(temp_dir) / 'broken.json'
            broken.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '缺少同构建 SimC 属性或特效'):
                _load_artifact(broken)

    def test_overlay_preserves_live_journal_and_appends_preview_gear_to_active_catalog(self):
        artifact = Path(settings.BASE_DIR) / 'botend' / 'data' / 'ptr_kithix_unbound_12_1_5.json'

        plan = import_ptr_journal_gear_overlay(artifact, apply=False)

        self.assertFalse(plan['applied'])
        self.assertEqual(JournalState.objects.get(pk='wow-zhCN').active_release.build, '12.1.0.69299')
        self.assertFalse(WowItemSnapshot.objects.filter(item_id=281235).exists())

        report = import_ptr_journal_gear_overlay(artifact, apply=True)

        active_release = JournalState.objects.get(pk='wow-zhCN').active_release
        self.assertNotEqual(active_release.build, '12.1.0.69299')
        self.assertEqual(
            set(active_release.instances.values_list('journal_id', flat=True)),
            {10, 1324},
        )
        self.assertTrue(
            JournalEncounter.objects.filter(
                instance__release=active_release,
                instance__journal_id=10,
                journal_id=30,
            ).exists()
        )
        self.assertTrue(
            JournalEncounter.objects.filter(
                instance__release=active_release,
                instance__journal_id=1324,
                journal_id=2896,
            ).exists()
        )
        self.assertEqual(report['journal']['added'], 1)
        self.assertEqual(report['gear']['items'], 10)
        self.assertEqual(report['gear']['variants'], 180)
        self.assertIn(7807659, active_release.manifest['catalog']['art_ids'])

        item = WowItemSnapshot.objects.get(item_id=281235)
        self.assertTrue(item.metadata['ptr_preview'])
        variants = WowItemVariantSnapshot.objects.filter(
            item=item,
            season=self.season,
            batch_key='active-live-batch',
        )
        self.assertEqual(variants.count(), 18)
        self.assertTrue(all(v.metadata['stats_status'] == 'exact_build_simc' for v in variants))
        self.assertTrue(all(v.metadata['effects_status'] == 'exact_build_db2_simc' for v in variants))
        self.assertTrue(all(bool(v.stats_json) for v in variants))
        self.assertTrue(all(bool(v.effects_json) for v in variants))

        response = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Mage',
            'spec': 'Fire',
            'slot': 'chest',
            'source': 'raid',
        })
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(281235, {row['item_id'] for row in response.json()['items']})

        release_count = JournalRelease.objects.count()
        repeated = import_ptr_journal_gear_overlay(artifact, apply=True)
        repeated_release = JournalState.objects.get(pk='wow-zhCN').active_release
        self.assertTrue(repeated['already_applied'])
        self.assertEqual(JournalRelease.objects.count(), release_count)
        self.assertEqual(repeated['journal']['added'], 0)
        self.assertEqual(repeated['journal']['replaced'], 1)
        self.assertEqual(repeated_release.build, '12.1.0.69299+ptr-12.1.5.69594')
        self.assertEqual(repeated_release.instances.filter(journal_id=1324).count(), 1)
        self.assertEqual(WowItemSnapshot.objects.filter(item_id__in=[
            280617, 280799, 280835, 281029, 281056,
            281215, 281235, 281236, 281238, 281239,
        ]).count(), 10)
        self.assertEqual(WowItemVariantSnapshot.objects.filter(
            season=self.season,
            batch_key='active-live-batch',
            item__metadata__ptr_preview=True,
        ).count(), 180)
        self.assertTrue(WowItemVariantSnapshot.objects.filter(
            season=self.season,
            batch_key='active-live-batch',
            item__item_id=190001,
            variant_key='live-existing',
        ).exists())

        from botend.tests.journal_snapshot_fixtures import warm_journal
        warm_journal(complete_profile=True)
        ptr_catalog = self.client.get('/portal/api/adventure-journal/', {'tier': ''}).json()
        ptr_instance = next(row for row in ptr_catalog['instances'] if row['id'] == 1324)
        live_instance = next(row for row in ptr_catalog['instances'] if row['id'] == 10)
        self.assertEqual(ptr_instance['source'], {
            'key': 'ptr', 'label': 'PTR 12.1.5', 'build': '12.1.5.69594',
        })
        self.assertEqual(live_instance['source'], {
            'key': 'retail', 'label': '正式服 12.1.0', 'build': '12.1.0.69299',
        })
        detail = self.client.get('/portal/adventure-journal/1324/')
        self.assertContains(detail, 'PTR 12.1.5')
        self.assertNotContains(detail, '正式服 12.1.0.69299+ptr-12.1.5.69594')

    def test_overlay_refuses_to_replace_an_empty_live_catalog(self):
        WowItemVariantSnapshot.objects.all().delete()
        artifact = Path(settings.BASE_DIR) / 'botend' / 'data' / 'ptr_kithix_unbound_12_1_5.json'

        with self.assertRaisesMessage(ValueError, '活动装备批次没有现存正式服装备'):
            import_ptr_journal_gear_overlay(artifact, apply=False)

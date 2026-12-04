import json
import re
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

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
    def test_ptr12_localization_reuses_names_and_cache_without_changing_batch(self):
        from botend.services.article_translation_service import build_translation_service
        from botend.services.ptr_12_2_preview import PTR_TIER, sync_ptr_12_2_preview
        from botend.services.ptr_preview_localization import apply_localization, prepare_localization
        from botend.services.ptr_preview_translation import SINGLE_RETRY_PROMPT

        build = '12.2.0.71269'
        WowDataUpdateState.objects.create(branch='ptr', published_build=build)
        WowTalentVersion.objects.create(key='ptr12-localization-test', branch='ptr', is_active=True, current_build=build)
        baseline = JournalState.objects.get(pk='wow-zhCN').active_release
        catalog = {'art_ids': [], 'tiers': [PTR_TIER], 'difficulties': [{'id': 14, 'name': '普通', 'context': 3}]}
        baseline.manifest['catalog'] = catalog
        baseline.save(update_fields=['manifest'])
        item = WowItemSnapshot.objects.get(gear_variants__season=self.season)
        drop = {'id': 1, 'item_id': item.item_id, 'name': 'Owner Bucket', 'quality': 4, 'slot': 5,
                'class_id': 4, 'subclass_id': 1, 'icon': 0, 'description': '', 'faction': 'both',
                'condition_id': 0, 'display_season_id': 0, 'difficulty_ids': [14]}
        text = 'Noctinaxx casts |Hspell:1234|h[Shadow Glyph]|h for $s1 damage at 40%.'
        section = {'id': 5000, 'title': 'Shadow Glyph', 'source_text': text, 'spell_id': 1234, 'type': 2, 'roles': [],
                   'parent': 0, 'descriptions': {'14': text}, 'dynamic': {'14': ['$s1']}, 'difficulty_ids': [14]}
        creatures = [{'name': '小怪', 'image': 0}, {'name': '艾泽巨兽', 'image': 1}]
        bosses = [{'id': 4000, 'name': 'Azhemoth', 'order': 1, 'difficulty_ids': [14],
                   'sections': [], 'loot': [], 'description': '', 'creatures': creatures},
                  {'id': 4001, 'name': 'Noctinaxx', 'order': 2, 'difficulty_ids': [14],
                   'sections': [section], 'loot': [drop], 'description': 'Noctinaxx appears.',
                   'creatures': [{'name': 'Noctinaxx', 'image': 2}]}]
        raw_rows = [{'id': 1327, 'map_id': 3051, 'name': 'Worldcore', 'description': '', 'kind': 'raid', 'expansion': 11,
                     'tier_ids': [-122], 'difficulty_ids': [14], 'boss_counts': {'14': 2}, 'encounters': bosses}]
        native = deepcopy(raw_rows)
        native[0]['name'] = '世界之核'
        english = deepcopy(raw_rows)
        english[0]['encounters'][0]['creatures'] = [{'name': 'Add', 'image': 0}, {'name': 'Azhemoth', 'image': 1}]
        effect = 'Use: Heal for 56587 and redirect 40% for 20 sec. (20 Sec Cooldown)'
        variations = {item.item_id: {'variant_key': 'ptr2-tooltip:380', 'variant_type': 'drop_equipment',
                                     'item_level': 380, 'stats_json': {'intellect': 111}, 'compatible_slots': ['chest'],
                                     'metadata': {'variant_scope': 'ptr-2-default', 'tooltip_evidence': {
                                         'sha256': 'a' * 64, 'url': f'https://nether.wowhead.com/ptr-2/tooltip/item/{item.item_id}?locale=enus'},
                                         'ptr_item': {'source': 'wowhead_ptr_2', 'quality': 4,
                                                      'name': 'Owner Bucket', 'name_zh': '', 'description': '',
                                                              'description_zh': '', 'icon': ''}},
                                     'source_json': [{'instance_id': 1327, 'encounter_id': 4001, 'type': 'raid'}],
                                     'effects_json': [{'description': effect}]}}
        inputs = (native, english, {item.item_id: {'Display_lang': ''}},
                  {item.item_id: {'Display_lang': 'Owner Bucket'}}, {(str(item.item_id), effect): (321,)},
                  {321: {'Description_lang': '恢复$s1点并转移$s2%伤害，持续$d。'}},
                  {321: {'Description_lang': 'Heal for $s1 and redirect $s2% for $d.'}}, [('Azhemoth', '艾泽巨兽')])
        engine = Mock()
        name_map = {'Noctinaxx': '夜鳞龙', 'Shadow Glyph': '影之符文', 'Owner Bucket': '主人的桶'}
        prompts = []
        single_retries = []
        block_name = True

        def answer(prompt, **kwargs):
            batch = json.loads(prompt.split('输入JSON：\n')[1])
            prompts.extend(batch)
            retry = prompt.startswith(SINGLE_RETRY_PROMPT)
            if retry:
                self.assertEqual(len(batch), 1)
                single_retries.extend(batch)
            translations = []
            for value in batch:
                if value == 'Noctinaxx' and (block_name or not retry):
                    translations.append(value)
                elif value in name_map:
                    translations.append(name_map[value])
                else:
                    tokens = re.findall(r'⟦WOWTERM_\d+⟧', value)
                    if ' casts ' in value and not retry:
                        tokens.reverse()
                    translations.append('出现并施放' + ' '.join(tokens))
            return json.dumps(translations, ensure_ascii=False)

        engine.send_message.side_effect = answer
        service = build_translation_service(engine=engine)
        report = {'encounters_without_sections': [], 'encounters_without_loot': []}
        with TemporaryDirectory() as directory, patch('botend.services.download_checkpoint.fsync_directory'), \
                patch('botend.services.ptr_12_2_preview._source_build'), \
                patch('botend.services.ptr_12_2_preview.TARGETS', {1327: (3051, 'raid')}), \
                patch('botend.services.ptr_12_2_preview.active_ptr_build', return_value=build), \
                patch('botend.services.ptr_12_2_preview.collect_journal', return_value=(raw_rows, catalog, report, {}, {})), \
                patch('botend.services.ptr_12_2_preview.collect_gear', return_value=(variations, {}, set())), \
                patch('botend.services.ptr_preview_localization._language_inputs', return_value=inputs):
            raw = sync_ptr_12_2_preview(build, directory)
            original = sync_ptr_12_2_preview(build, directory, apply=True, candidate=raw['candidate'], confirm_sha256=raw['sha256'])
            variant = WowItemVariantSnapshot.objects.get(batch_key=original['batch'])
            waiting = prepare_localization(raw['candidate'], directory)
            self.assertFalse(waiting['publishable'])
            with self.assertRaisesRegex(ValueError, '未完成译文'):
                apply_localization(waiting['plan'], waiting['sha256'])

            incomplete = prepare_localization(raw['candidate'], directory, service)
            self.assertFalse(incomplete['publishable'])
            self.assertIn('Noctinaxx', json.loads(Path(incomplete['plan']).read_bytes())['unresolved'])
            self.assertEqual(single_retries, ['Noctinaxx'])
            self.assertEqual(engine.send_message.call_count, 2)
            with self.assertRaisesRegex(ValueError, '未完成译文'):
                apply_localization(incomplete['plan'], incomplete['sha256'])
            self.assertEqual(JournalState.objects.get(pk='wow-zhCN').active_release_id, original['release'])

            block_name = False
            stage = prepare_localization(raw['candidate'], directory, service)
            self.assertTrue(stage['publishable'], stage)
            self.assertEqual(single_retries[:2], ['Noctinaxx', 'Noctinaxx'])
            self.assertEqual(len(single_retries), 3)
            self.assertIn(' casts ', single_retries[2])
            self.assertNotIn('Noctinaxx', single_retries[2])
            self.assertEqual(prompts.count('Shadow Glyph'), 1)
            self.assertEqual(prompts.count('Owner Bucket'), 1)
            self.assertEqual(sum(' appears.' in text for text in prompts), 1)
            self.assertEqual(engine.send_message.call_count, 6)
            localized = apply_localization(stage['plan'], stage['sha256'])
            variant.refresh_from_db()
            self.assertEqual((variant.batch_key, variant.stats_json, variant.effects_json, variant.metadata['ptr_item']['name']),
                             (original['batch'], {'intellect': 111}, [{'description': effect}], 'Owner Bucket'))
            self.assertEqual(variant.metadata['ptr_localization']['effects'][0]['ptr_text_sources']['description_zh'], 'official')
            prepared_again = prepare_localization(raw['candidate'], directory, service)
            self.assertEqual(prepared_again['sha256'], stage['sha256'])
            self.assertTrue(apply_localization(stage['plan'], stage['sha256'])['unchanged'])
            update = sync_ptr_12_2_preview(build, directory, translator=service)
            self.assertEqual(update['localization']['unresolved'], 0)
            self.assertTrue(sync_ptr_12_2_preview(build, directory, apply=True, candidate=update['candidate'],
                                                 confirm_sha256=update['sha256'])['unchanged'])
            self.assertEqual(engine.send_message.call_count, 6)

            state = JournalState.objects.select_related('active_release').get(pk='wow-zhCN')
            self.assertEqual(state.active_release_id, localized['release'])
            self.assertTrue(state.active_release.instances.filter(journal_id=10, name='正式服测试团本').exists())
            call_command('refresh_journal_snapshot')
            call_command('refresh_journal_loot_snapshots', instance=1327)
            portal = '/portal/api/adventure-journal/'
            self.assertEqual(self.client.get(portal + '?q=Noctinaxx&tier=-122').json()['instances'][0]['name'], '世界之核')
            skill = self.client.get(portal + '1327/tooltip/spell/1234/?boss=4001').json()
            self.assertEqual(skill['name'], '影之符文')
            for value in ('夜鳞龙', '影之符文', '|Hspell:1234|h[', ']|h', '$s1', '40%'):
                self.assertIn(value, skill['lines'][0])
            self.assertIn('机器译文', skill['note'])
            loot = self.client.get(portal + '1327/?tab=loot&loot_q=Owner+Bucket').json()['loot'][0]
            self.assertEqual(loot['name'], '主人的桶')
            gear = self.client.get('/portal/api/gear-builder/catalog/?branch=ptr&class=Mage&spec=Frost&slot=chest&q=主人的桶')
            row = gear.json()['items'][0]
            self.assertEqual((row['name'], row['name_en']), ('主人的桶', 'Owner Bucket'))
            self.assertEqual(row['variants'][0]['sources'][0]['encounter_zh'], '夜鳞龙')
            for value in ('56587', '40%', '20秒'):
                self.assertIn(value, row['variants'][0]['tooltip'])
            self.assertEqual(engine.send_message.call_count, 6)

            native[0]['encounters'][1]['name'] = '官方夜鳞'
            inputs[-1].append(('Noctinaxx', '官方夜鳞'))
            late = prepare_localization(raw['candidate'], directory, service, refresh=True)
            self.assertTrue(late['publishable'], late)
            apply_localization(late['plan'], late['sha256'])
            variant.refresh_from_db()
            self.assertEqual(variant.metadata['ptr_localization']['sources'][0]['encounter_zh'], '官方夜鳞')
            boss = JournalState.objects.get(pk='wow-zhCN').active_release.instances.get(journal_id=1327).encounters.get(journal_id=4001)
            self.assertEqual((boss.name, boss.payload['ptr_text_sources']['name']), ('官方夜鳞', 'official'))
            self.assertIn('官方夜鳞', boss.payload['sections'][0]['descriptions']['14'])
            self.assertEqual(boss.payload['ptr_original_text']['description'], 'Noctinaxx appears.')
            self.assertEqual(boss.payload['sections'][0]['ptr_original_text']['descriptions']['14'], text)

    def test_ptr12_linked_and_meaningful_official_spell_names_precede_placeholders(self):
        from botend.services.ptr_preview_localization import _official_section_titles

        def rows(names):
            return [{'encounters': [{'sections': [
                {'id': ident, 'spell_id': sid, 'title': title}
                for ident, sid, title in zip((35874, 35898, 35899), (1308551, 1307463, 1308392), names, strict=True)
            ]}]}]

        original = ['Crystalline Sling', 'Voidclaw Slam', 'Omega Beam']
        cn = rows(original)
        en = rows(original)
        tables_cn = {'JournalEncounterSection': [
            {'ID': '35874', 'Title_lang': '第7部分', 'BodyText_lang': ''},
            {'ID': '35898', 'Title_lang': '虚爪猛击', 'BodyText_lang': '施放|Hspell:1308551|h[晶体投掷]|h。'},
            {'ID': '35899', 'Title_lang': '欧米伽光束', 'BodyText_lang': ''},
        ]}
        tables_en = {'JournalEncounterSection': [
            {'ID': '35874', 'Title_lang': 'Section 7'}, {'ID': '35898', 'Title_lang': 'Voidclaw Slam'},
            {'ID': '35899', 'Title_lang': 'Omega Beam'},
        ]}
        names = ['晶体投掷', '虚爪猛击', '欧米伽光束']
        self.assertEqual(_official_section_titles(cn, en, tables_cn, tables_en, {}), list(zip(original, names)))
        self.assertEqual([s['title'] for s in cn[0]['encounters'][0]['sections']], names)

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
            'id': 1327, 'map_id': 3051, 'name': '世界之核', 'kind': 'raid', 'expansion': 11, 'tier_ids': [-122],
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
                patch('botend.services.ptr_12_2_preview.TARGETS', {1327: (3051, 'raid')}), \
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
            self.assertEqual(loot['details']['status'], 'reference')
            self.assertEqual(loot['details']['item_level'], 380)
            self.assertEqual(loot['details']['stats'], ['+111 智力'])
            self.assertIn('非所选难度', loot['details']['note'])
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

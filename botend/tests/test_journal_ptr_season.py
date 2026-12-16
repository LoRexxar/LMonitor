"""The PTR season indexes new and returning instances without replacing retail."""
from copy import deepcopy
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import call_command
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase

from botend.journal_models import JournalRelease, JournalState, JournalInstance
from botend.models import WowDataUpdateState, WowTalentVersion
from botend.services.download_checkpoint import encoded
from botend.services.journal_ptr_season import PTR_TIER, TARGETS, preview_id
from botend.services.ptr_12_2_preview import sync_ptr_12_2_preview
from botend.services.ptr_journal_gear_overlay import preserve_active_ptr_journal_overlay
from botend.tests.journal_snapshot_fixtures import isolate_journal_snapshots


class JournalSourceLinkTests(SimpleTestCase):
    def test_returning_ptr_source_links_and_retail_control(self):
        from botend.services.journal_ptr_season import published_row

        rows = [(published_row({'id': iid}), iid, '12.2.0.71269')
                for iid in (67, 558, 1022, 1189, 1197, 1300, 1315)]
        rows.append(({'id': 1300}, 1300, '12.1.0.69587'))
        for instance, source_id, build in rows:
            with self.subTest(public_id=instance['id']):
                html = render_to_string('portal/adventure_journal_detail.html',
                                        {'instance': instance, 'source': {'build': build}})
                self.assertIn(f'href="https://wago.tools/journal/{source_id}?build={build}"', html)
                self.assertIn(f'data-journal-instance="{instance["id"]}"', html)


class SeasonJournalTests(TestCase):
    def test_keystone_only_without_retail_changes(self):
        from botend.services.journal_service import compile_journal
        from botend.tests.test_adventure_journal import fixture
        tables = fixture()
        tables['Difficulty'].append(dict(ID='8', Flags='0', Name_lang='史诗钥石', OldEnumValue='0', OrderIndex='3'))
        tables['JournalEncounter'].append(dict(tables['JournalEncounter'][0], ID='2475', Flags='2'))
        tables['JournalEncounterXDifficulty'] = [dict(JournalEncounterID='2475', DifficultyID='1')]
        tables['JournalEncounterSection'][0]['IconFlags'] = '16383'
        tables['JournalItemXDifficulty'].extend([
            dict(JournalEncounterItemID='50', DifficultyID='23'),
            dict(JournalEncounterItemID='51', DifficultyID='8')])
        tables['JournalEncounterItem'].append(dict(tables['JournalEncounterItem'][0], ID='55', JournalEncounterID='2475'))
        tables['JournalItemXDifficulty'].append(dict(JournalEncounterItemID='55', DifficultyID='23'))
        rows, _, _ = compile_journal(tables, keystone_ids={10})
        self.assertEqual([(r['id'], r['difficulty_ids']) for r in rows[0]['encounters'][0]['loot']], [(50, [8])])
        self.assertEqual(rows[0]['difficulty_ids'], [8])
        self.assertEqual([r['id'] for r in rows[0]['encounters']], [30])
        sections = rows[0]['encounters'][0]['sections']
        self.assertNotIn(42, [r['id'] for r in sections])
        self.assertTrue({'英雄难度', '史诗难度', '流血', '法术效果'} <= set(sections[0]['tags']))
        tables['JournalEncounter'].pop()
        self.assertEqual(compile_journal(tables)[0][0]['difficulty_ids'], [1, 2])

    def test_keystone_published_reader(self):
        from unittest.mock import patch
        from django.test import RequestFactory
        from botend.models import SeasonMeta, WowItemSnapshot, WowItemVariantSnapshot, WowInstanceSpellText
        from botend.portal.adventure_journal import detail_data
        from botend.services.journal_service import compile_journal
        from botend.services.journal_ptr_season import KEYSTONE_IDS
        from botend.tests.test_adventure_journal import fixture
        from botend.tests.journal_snapshot_fixtures import warm_journal

        isolate_journal_snapshots(self)
        tables = fixture()
        tables['Difficulty'].extend(dict(ID=str(i), Name_lang=label, OrderIndex=str(i))
                                    for i, label in [(8, '史诗钥石'), (23, '史诗')])
        tables['JournalItemXDifficulty'].append(dict(JournalEncounterItemID='50', DifficultyID='23'))
        rows, catalog, _ = compile_journal(tables, keystone_ids={10})
        catalog['tiers'].append(PTR_TIER)
        baseline = JournalRelease.objects.create(build='12.1.0.69587', status='completed', manifest={'catalog': catalog})
        JournalState.objects.create(active_release=baseline)
        season = SeasonMeta.objects.create(season_key='midnight-ptr-12-2', game_build='12.2.0.71269',
            gear_sync_status='ready', gear_batch_key='ptr-preview', mplus_zone_id=1, raid_zone_id=2, is_active=False)
        version = '12.2.0.71509'
        WowInstanceSpellText.objects.create(branch='wowxptr', build=version, spell_id=1335986,
            translations={'name': dict(source='Charged Echo', zh='充能回响')})
        row = rows[0]
        row.update(id=1329, name='斯雷加坚守之地', description='What was once a stronghold.')
        boss = row['encounters'][0]
        boss.update(id=2913, name='深痕工头', description='The foreman guards the gates.')
        section = boss['sections'][1]
        section.update(title='第11部分', spell_id=1335986, descriptions={'8': 'Deals （动态数值） damage every 8秒.'})
        boss['sections'][0].update(title='Tank alert', descriptions={'8': 'Avoid the impact.'})
        drop = boss['loot'].pop()
        for n, ident in enumerate([281643, 281658, *range(100, 119)]):
            name = ['工头的锃亮水桶', '艾泽里特护符'][n] if n < 2 else f'测试装备 {n}'
            boss['loot'].append(dict(drop, item_id=ident, name=name, id=1000+n))
            item = WowItemSnapshot.objects.create(item_id=ident, name_zh=name,
                metadata={'branch_display': {'ptr': {'icon': 'inv_misc_bucket_01'}}})
            WowItemVariantSnapshot.objects.create(item=item, season=season, batch_key=season.gear_batch_key,
                variant_key=f'ptr2-drop:12:1329:23:{n}', variant_type='drop_equipment', data_branch='ptr',
                game_build='', item_level=337, stats_json={'versatility': 145},
                effects_json=[{'description': 'Use', 'description_zh': '使用：造成52801点伤害。' if not n else '装备：吸收71636点伤害。'}],
                metadata={'primary_stat_values': {}, 'difficulty_drop': dict(item_id=ident, difficulty_id=23,
                    native_instance_id=1329, encounter_id=2913, drop_id=1000+n, quality=4, item_context=23,
                    reward_scope='initial')})
        boss['loot'].extend([dict(drop, id=93, item_id=284601, name='苏尔克没收的礼帽', subclass_id=5),
                             dict(drop, id=94, item_id=286418, name='Large Azerite Shard', class_id=20, slot=0)])
        others = [dict(row, id=i, encounters=[dict(boss, loot=[])]) for i in KEYSTONE_IDS - {1329}]
        answers = {'What was once a stronghold.': '这里曾经是一座要塞。', 'The foreman guards the gates.': '工头守卫着大门。',
                   'Deals [[DIFF_0]] damage every [[DIFF_1]]秒.': '每[[DIFF_1]]秒造成[[DIFF_0]]点伤害。',
                   'Large Azerite Shard': '硕大艾泽里特碎片', 'Tank alert': '坦克预警', 'Avoid the impact.': '躲开冲击。'}
        def collect(*args):
            return deepcopy([row, *others]), catalog, {}, {}, {}
        with TemporaryDirectory() as directory, patch(
                'botend.management.commands.sync_ptr_keystone_journal.collect_journal', side_effect=collect), patch(
                'botend.management.commands.sync_instance_change_descriptions._translate_batch',
                side_effect=lambda texts: [answers[v] for v in texts]) as ai:
            args = ['sync_ptr_keystone_journal', '--build', version, '--directory', directory, '--translate']
            call_command(*args, '--dry-run')
            ai.assert_not_called()
            for _ in range(2):
                call_command(*args, '--apply')
            ai.assert_called_once()
        self.assertEqual(JournalRelease.objects.count(), 2)
        def published(url):
            return 'https://oss.wowdaily.cn/site-images/v1/inv_misc_bucket_01.webp' if 'inv_misc_bucket_01' in url else ''
        with patch('botend.portal.adventure_journal.display_image_url', side_effect=published):
            warm_journal(instance=1329)
            factory = RequestFactory()
            with self.assertNumQueries(0):
                guide = detail_data(factory.get('/'), 1329, for_html=True)
                loot = detail_data(factory.get('/', {'tab': 'loot'}), 1329, for_html=True)
        self.assertEqual(guide['tab'], 'skills')
        html = render_to_string('portal/adventure_journal_detail.html', guide)
        for source in ('Charged Echo', 'The foreman guards the gates.', 'Tank alert', 'Avoid the impact.',
                       'Deals （动态数值） damage every 8秒.'):
            self.assertIn('title="原英文：' + source + '"', html)
            self.assertIn('aria-description="原英文：' + source + '"', html)
        self.assertIn('每8秒造成（动态数值）点伤害。', html)
        self.assertNotIn('第11部分', html)
        loot_html = render_to_string('portal/adventure_journal_detail.html', loot)
        self.assertIn('这里曾经是一座要塞。', loot_html)
        self.assertIn('参考装等不代表钥石结算奖励', loot_html)
        self.assertIn('原英文：Large Azerite Shard', loot_html)
        by_id = {r['item_id']: r for r in loot['loot']}
        self.assertEqual(len(by_id), 23)
        self.assertTrue(by_id[284601]['ptr_cosmetic'])
        self.assertEqual(by_id[286418]['name'], '硕大艾泽里特碎片')
        for ident in (284601, 286418):
            self.assertEqual(by_id.pop(ident)['details']['status'], 'not_equipment')
        for gear in by_id.values():
            self.assertIn('inv_misc_bucket_01', gear['icon_url'])
            self.assertEqual(gear['details']['item_level'], 337)
            self.assertEqual(gear['details']['stats'], ['+145 全能'])
            self.assertIn('52801' if gear['item_id'] == 281643 else '71636', gear['details']['effects'][0])

    def test_publish_keystone_only_and_idempotent(self):
        from unittest.mock import patch
        from botend.services.journal_ptr_season import KEYSTONE_IDS
        isolate_journal_snapshots(self)
        catalog = {'tiers': [PTR_TIER], 'difficulties': [{'id': 8, 'name': '史诗钥石', 'context': 0}], 'art_ids': []}
        release = JournalRelease.objects.create(build='12.1.0.69587+ptr-12.2.0.71269', status='completed',
            manifest={'catalog': catalog, 'ptr_overlays': {'1327': {'source_build': '12.2.0.71269'}}})
        state = JournalState.objects.create(key='wow-zhCN', active_release=release)
        for iid, kind in [(1197, 'dungeon'), (1327, 'raid')]:
            JournalInstance.objects.create(release=release, journal_id=iid, name='原资料', kind=kind, expansion=1,
                payload={'difficulty_ids': [14], 'tier_ids': [70]})
        rows = [dict(id=iid, name=f'副本{iid}', difficulty_ids=[8], tier_ids=[-122], expansion=1, kind='dungeon',
                     encounters=[dict(id=10, name='首领', order=1, difficulty_ids=[8], loot=[], sections=[])])
                for iid in KEYSTONE_IDS]
        with TemporaryDirectory() as directory, patch(
                'botend.management.commands.sync_ptr_keystone_journal.collect_journal',
                return_value=(rows, catalog, {}, {}, {})):
            args = ['sync_ptr_keystone_journal', '--build', '12.2.0.71509', '--directory', directory]
            call_command(*args, '--dry-run')
            self.assertEqual(JournalRelease.objects.count(), 1)
            call_command(*args, '--apply')
            call_command(*args, '--apply')
        self.assertEqual(JournalRelease.objects.count(), 2)
        state.refresh_from_db()
        latest = state.active_release.instances
        self.assertEqual(latest.get(journal_id=1221197).payload['difficulty_ids'], [8])
        self.assertEqual(latest.get(journal_id=1327).payload['difficulty_ids'], [14])
        self.assertEqual(latest.get(journal_id=1197).payload['difficulty_ids'], [14])

    def test_exact_inventory_branch_detail_and_refresh(self):
        isolate_journal_snapshots(self)
        build = '12.2.0.71269'
        WowDataUpdateState.objects.create(branch='ptr', published_build=build)
        WowTalentVersion.objects.create(key='season-ptr', branch='ptr', current_build=build, is_active=True)
        retail_catalog = {'tiers': [{'id': 70, 'order': 11, 'name': '资料片'}, {'id': 505, 'order': 9000, 'name': '本赛季'}], 'art_ids': [],
                          'difficulties': [{'id': 23, 'name': '史诗', 'context': 0}]}
        rel = JournalRelease.objects.create(build='12.1.0.69587', status='completed', manifest={'catalog': retail_catalog})
        state = JournalState.objects.create(key='wow-zhCN', active_release=rel)
        # Same-name TBC version and same-ID Midnight version remain on their original URLs.
        for iid in (249, 1300):
            JournalInstance.objects.create(release=rel, journal_id=iid, kind='dungeon', name='魔导师平台', expansion=1,
                payload={'id': iid, 'kind': 'dungeon', 'name': '魔导师平台', 'difficulty_ids': [23], 'tier_ids': [70, 505]})
        rows = [{'id': iid, 'kind': kind, 'map_id': mid, 'tier_ids': [505, -122], 'expansion': 1,
                 'difficulty_ids': [23], 'name': f'PTR {iid}', 'encounters': [
                     {'id': iid, 'order': 1, 'name': f'Boss {iid}', 'difficulty_ids': [23], 'sections': [],
                      'loot': [{'item_id': 1, 'difficulty_ids': [23]}]}]} for iid, (mid, kind) in TARGETS.items()]
        pkg = {'rows': rows, 'catalog': {**retail_catalog, 'tiers': [PTR_TIER]}, 'base_release': rel.pk,
               'build': build, 'variants': {}, 'report': {}, 'missing': {}, 'source': {}}
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'candidate.json'

            def activate(members):
                raw = encoded({**pkg, 'rows': members}); path.write_bytes(raw)
                return sync_ptr_12_2_preview(build, directory, apply=True, candidate=path,
                                             confirm_sha256=hashlib.sha256(raw).hexdigest())

            for invalid in ([r for r in rows if r['id'] >= 1327], rows + [rows[0]],
                            [{**r, 'map_id': 585} if r['id'] == 1300 else r for r in rows]):
                with self.assertRaises(ValueError):
                    activate(invalid)
                state.refresh_from_db(); self.assertEqual(state.active_release_id, rel.pk)
            activate(rows)
        call_command('refresh_journal_snapshot')
        listing = self.client.get('/portal/api/adventure-journal/', {'tier': -122}).json()
        self.assertEqual(listing['season_label'], PTR_TIER['name'])
        self.assertEqual({r['source_journal_id'] for r in listing['instances'] if r['kind'] == 'dungeon'},
                         {67, 558, 1022, 1189, 1197, 1300, 1315, 1329})
        self.assertEqual({r['id'] for r in listing['instances'] if r['kind'] == 'raid'}, {1327, 1328})
        self.assertTrue(all(r['source']['build'] == build and r['tier_ids'] == [-122]
                            and not r['is_current_season'] for r in listing['instances']))
        retail = self.client.get('/portal/api/adventure-journal/', {'tier': 70}).json()['instances']
        self.assertEqual({r['id'] for r in retail}, {249, 1300})
        self.assertTrue(all(r['source']['key'] == 'retail' for r in retail))
        state.refresh_from_db()
        official = [{**i.payload, 'encounters': []} for i in rel.instances.all()]
        rebuilt, _, _, overlays, _ = preserve_active_ptr_journal_overlay(
            state.active_release, official[:], deepcopy(retail_catalog), {}, rel.build)
        self.assertEqual(rebuilt[:2], official)
        self.assertEqual(set(map(int, overlays)), {preview_id(r['id']) for r in rows})

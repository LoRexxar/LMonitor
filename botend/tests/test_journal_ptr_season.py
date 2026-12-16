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
        rows, _, _ = compile_journal(tables, keystone_ids={10})
        self.assertEqual(rows[0]['difficulty_ids'], [8])
        self.assertEqual([r['id'] for r in rows[0]['encounters']], [30])
        sections = rows[0]['encounters'][0]['sections']
        self.assertNotIn(42, [r['id'] for r in sections])
        self.assertTrue({'英雄难度', '史诗难度', '流血', '法术效果'} <= set(sections[0]['tags']))
        tables['JournalEncounter'].pop()
        self.assertEqual(compile_journal(tables)[0][0]['difficulty_ids'], [1, 2])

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

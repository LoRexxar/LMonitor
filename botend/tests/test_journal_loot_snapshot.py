"""手册掉落的真实数据库、文件发布及浏览器筛选一致性验证。"""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
from unittest.mock import patch
from django.db import connection
from django.test import TestCase, RequestFactory
from django.test.utils import CaptureQueriesContext
from botend.journal_models import JournalRelease, JournalState, JournalInstance, JournalEncounter
from botend.models import WowItemSnapshot
from botend.portal.adventure_journal import detail_data, instance_source, build_loot_projection, loot_matches
from botend.services.journal_service import compile_journal
from botend.services import journal_loot_snapshot as snapshots
from botend.services.gear_catalog_snapshot import invalidate_catalog_snapshots
from botend.tests.test_adventure_journal import fixture
from botend.tests.journal_snapshot_fixtures import isolate_journal_snapshots, warm_journal, seed_snapshot_difficulty_facts


class JournalLootSnapshotTests(TestCase):
    def setUp(self):
        self.root = isolate_journal_snapshots(self)
        rows, catalog, _ = compile_journal(fixture())
        payload = deepcopy(rows[0])
        bosses = payload.pop('encounters')
        self.release = JournalRelease.objects.create(build='12.1.0.69587', status='completed', manifest={'catalog': catalog})
        self.state = JournalState.objects.create(active_release=self.release)
        self.instance = JournalInstance.objects.create(release=self.release, journal_id=10, name=payload['name'], kind=payload['kind'], payload=payload)
        for boss in bosses:
            JournalEncounter.objects.create(instance=self.instance, journal_id=boss['id'], name=boss['name'], payload=boss)
        seed_snapshot_difficulty_facts(self.release)
        self.source = instance_source(self.release, 10)
        from botend.services.journal_snapshot import refresh_journal_snapshot
        refresh_journal_snapshot()

    def read(self, difficulty=1):
        from botend.services.journal_snapshot import read_index, read_instance
        data = read_instance(read_index(), 10)
        return snapshots.read_loot_projection(self.release.id, 10, difficulty, self.source,
                                             journal_version=data['loot_versions'][str(difficulty)])

    def test_ptr_raid_reuses_only_verified_loot_with_new_journal(self):
        from botend.services.ptr_journal_difficulty import RAID_CATALOGS, RELEASE, OVERLAY, shard_index

        build = '12.2.0.71601'
        overlay = dict(source_build=build, artifact_sha256=RAID_CATALOGS[build],
                       source_journal_id=1327, base_release_id=RELEASE, localization_sha256='b' * 64)
        release = JournalRelease(pk=RELEASE + 5, build=build, manifest={'ptr_overlays': {'1327': overlay}})
        source = instance_source(release, 1327)
        self.assertEqual((source['build'], source['drop_catalog']), (build, OVERLAY))
        key = snapshots.coordinate(release.pk, 1327, 14, source)
        self.assertEqual(key['ptr_difficulty_sha256'], shard_index()['1327:14'])
        for patch in ({'source_build': '12.2.0.71602'}, {'source_journal_id': 1328},
                      {'base_release_id': RELEASE + 1}, {'artifact_sha256': '0' * 64},
                      {'localization_sha256': ''}):
            release.manifest['ptr_overlays']['1327'] = {**overlay, **patch}
            source = instance_source(release, 1327)
            self.assertNotIn('drop_catalog', source)
            self.assertNotIn('ptr_difficulty_sha256', snapshots.coordinate(release.pk, 1327, 14, source))

    def test_localized_ptr_snapshot_uses_new_release_and_same_verified_seals(self):
        from botend.services.ptr_journal_difficulty import BUILD, OVERLAY, RELEASE

        iid = 1221022
        overlay = {'source_build': BUILD, 'artifact_sha256': OVERLAY, 'source_journal_id': 1022}
        original = JournalRelease(pk=RELEASE, build=BUILD, manifest={'ptr_overlays': {str(iid): overlay}})
        derived = JournalRelease(pk=RELEASE + 1, build=BUILD, manifest={'ptr_overlays': {
            str(iid): {**overlay, 'base_release_id': RELEASE, 'localization_sha256': 'a' * 64},
        }})
        before = snapshots.coordinate(original.pk, iid, 2, instance_source(original, iid))
        source = instance_source(derived, iid)
        self.assertEqual(source['base_release_id'], RELEASE)
        with self.assertNumQueries(0):
            queued = snapshots.read_loot_projection(derived.pk, iid, 2, source)
        self.assertEqual(queued['snapshot']['state'], 'building')
        after, = (json.loads(path.read_bytes()) for path in snapshots.snapshot_root().glob('*/request.json'))
        self.assertEqual(after['release_id'], derived.pk)
        for seal in ('ptr_difficulty_sha256', 'ptr_residual_sha256'):
            self.assertTrue(before[seal])
            self.assertEqual(after[seal], before[seal])
        for changed in ({'localization_sha256': ''}, {'base_release_id': '12'}, {'base_release_id': 12.0}):
            derived.manifest['ptr_overlays'][str(iid)] = {
                **overlay, 'base_release_id': RELEASE, 'localization_sha256': 'a' * 64, **changed,
            }
            source = instance_source(derived, iid)
            self.assertNotIn('base_release_id', source)
            key = snapshots.coordinate(derived.pk, iid, 2, source)
            self.assertNotIn('ptr_difficulty_sha256', key)
            self.assertNotIn('ptr_residual_sha256', key)

    def test_scoped_command_builds_only_requested_instance(self):
        from django.core.management import call_command
        from botend.services.journal_snapshot import loot_version
        target = JournalInstance.objects.create(release=self.release, journal_id=11,
            name=self.instance.name, kind=self.instance.kind, payload=deepcopy(self.instance.payload))
        for boss in self.instance.encounters.all():
            JournalEncounter.objects.create(instance=target, journal_id=boss.journal_id,
                                           name=boss.name, payload=deepcopy(boss.payload))
        seed_snapshot_difficulty_facts(self.release)
        self.read(1)
        self.read(2)
        source = instance_source(self.release, 11)
        for difficulty in target.payload['difficulty_ids']:
            snapshots.read_loot_projection(self.release.id, 11, difficulty, source,
                journal_version=loot_version(list(target.encounters.all()), difficulty))
        # Make unrelated entries provably first in the global retry queue.
        for path in snapshots.snapshot_root().glob('*/request.json'):
            key = snapshots._load(path)
            snapshots._write(path.parent / 'attempt.json', {'at': 100 if key['instance_id'] == 11 else 0})
        call_command('refresh_journal_loot_snapshots', instance=11, force=True)
        self.assertEqual(self.read()['snapshot']['state'], 'building')
        for difficulty in target.payload['difficulty_ids']:
            data = snapshots.read_loot_projection(self.release.id, 11, difficulty, source,
                journal_version=loot_version(list(target.encounters.all()), difficulty))
            self.assertEqual(data['snapshot']['state'], 'ready')
            self.assertEqual(data['coordinate']['instance_id'], 11)
        self.assertEqual(len(snapshots.refresh_journal_loot_snapshots(poll=True)), 2)

    def test_command_rejects_busy_lock_and_failed_force_with_old_projection(self):
        from django.core.management import call_command
        from django.core.management.base import CommandError
        with snapshots._lock(snapshots.snapshot_root() / 'worker.lock'):
            with self.assertRaises(CommandError):
                call_command('refresh_journal_loot_snapshots', instance=10, force=True)
        self.assertEqual(self.read()['snapshot']['state'], 'building')
        warm_journal(10)
        previous = self.read()
        with self.assertLogs(snapshots.logger, level='ERROR'), patch(
                'botend.portal.adventure_journal.build_loot_projection', side_effect=RuntimeError('测试生成失败')):
            with self.assertRaises(CommandError):
                call_command('refresh_journal_loot_snapshots', instance=10, force=True)
        self.assertEqual(self.read(), previous)

    def test_item_endpoint_keeps_published_values_until_shard_rebuilt(self):
        from botend.models import WowItemVariantSnapshot
        from django.core.management import call_command
        self.read(2)
        call_command('refresh_journal_loot_snapshots', instance=10, difficulty=1, force=True)
        self.assertEqual(self.read(2)['snapshot']['state'], 'building')
        row = next(r for r in self.read()['loot'] if r['details']['complete'])
        WowItemVariantSnapshot.objects.filter(item__item_id=row['item_id']).update(item_level=888)
        response = self.client.get(f"/portal/api/adventure-journal/10/tooltip/item/{row['item_id']}/?difficulty=1")
        self.assertEqual(response.status_code, 200)
        for field in ('status', 'item_level', 'quality', 'stats', 'effects', 'lines'):
            self.assertEqual(response.json()[field], row['details'][field], field)

    def test_command_rejects_unknown_instance(self):
        from django.core.management import call_command
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command('refresh_journal_loot_snapshots', instance=999999)

    def test_command_reads_back_files_instead_of_trusting_build_count(self):
        from django.core.management import call_command
        from django.core.management.base import CommandError
        write = snapshots._write

        def corrupt_after_publish(path, payload):
            write(path, payload)
            if path.name == 'data.json':
                path.write_text('{', encoding='utf-8')

        with patch.object(snapshots, '_write', side_effect=corrupt_after_publish):
            with self.assertRaises(CommandError):
                call_command('refresh_journal_loot_snapshots', instance=10)

    def test_cold_and_warm_read_are_zero_queries_and_idle_poll_is_zero_queries(self):
        with self.assertNumQueries(0):
            self.assertEqual(self.read()['snapshot']['state'], 'building')
        self.assertEqual(len(snapshots.refresh_journal_loot_snapshots()), 1)
        with self.assertNumQueries(0):
            self.assertEqual(self.read()['loot'][0]['item_id'], 60)
            self.assertEqual(snapshots.refresh_journal_loot_snapshots(poll=True), [])
        with patch('botend.portal.adventure_journal.build_loot_projection', side_effect=AssertionError('请求内聚合')), \
                patch('botend.portal.adventure_journal.cached_tooltip', side_effect=AssertionError('请求补全')):
            with CaptureQueriesContext(connection) as queries:
                result = detail_data(RequestFactory().get('/', {'loot_q': '60'}), 10)
            self.assertEqual([row['item_id'] for row in result['loot']], [60])
            self.assertFalse(any('wowitemsnapshot' in q['sql'].lower() or 'wowitemvariantsnapshot' in q['sql'].lower() for q in queries))
            print(f'冒险手册：页面 {len(queries)} 次目录/赛季查询，掉落文件读取 0 次查询。')

    def _fail_coverage(self):
        self.assertEqual(self.read()['snapshot']['state'], 'building')

        def incomplete(*args):
            payload = build_loot_projection(*args)
            payload['loot'][0]['details']['complete'] = False
            return payload

        with self.assertLogs(snapshots.logger, 'WARNING') as logs, patch(
                'botend.portal.adventure_journal.build_loot_projection', side_effect=incomplete):
            self.assertEqual(snapshots.refresh_journal_loot_snapshots(poll=True), [])
        self.assertEqual([record.levelname for record in logs.records], ['WARNING'])
        self.assertIsNone(logs.records[0].exc_info)
        attempt = snapshots._load(next(snapshots.snapshot_root().glob('*/attempt.json')))
        self.assertEqual(attempt['kind'], 'coverage')
        self.assertEqual(attempt['error'], '装备缺少完整难度事实：60')
        self.assertEqual(attempt['source_version'], snapshots._load(snapshots.snapshot_root() / 'source-check.json')['version'])
        return attempt

    def test_coverage_cooldown_expires_after_six_hours(self):
        attempt = self._fail_coverage()
        with patch.object(snapshots, 'time') as clock:
            clock.time.return_value = attempt['at'] + 6 * 3600 - 1
            with patch('botend.portal.adventure_journal.build_loot_projection') as build:
                self.assertEqual(snapshots.refresh_journal_loot_snapshots(poll=True), [])
                build.assert_not_called()
            clock.time.return_value += 1
            self.assertEqual(len(snapshots.refresh_journal_loot_snapshots(poll=True)), 1)
        self.assertEqual(self.read()['snapshot']['state'], 'ready')

    def test_source_change_retries_coverage_immediately(self):
        attempt = self._fail_coverage()
        with self.captureOnCommitCallbacks(execute=True):
            invalidate_catalog_snapshots()
        self.assertEqual(len(snapshots.refresh_journal_loot_snapshots(poll=True)), 1)
        self.assertNotEqual(self.read()['source_version'], attempt['source_version'])

    def test_strict_and_force_bypass_coverage_cooldown(self):
        self._fail_coverage()
        with patch.object(snapshots, '_expected_scope', side_effect=ValueError('范围无效')), \
                self.assertLogs(snapshots.logger, 'WARNING'), self.assertRaisesRegex(RuntimeError, '预热未完成'):
            snapshots.refresh_journal_loot_snapshots(poll=True, strict=True)
        self.assertEqual(len(snapshots.refresh_journal_loot_snapshots(poll=True, force=True)), 1)
        self.assertEqual(self.read()['snapshot']['state'], 'ready')

    def test_runtime_error_keeps_traceback_and_short_retry(self):
        self.read()
        with self.assertLogs(snapshots.logger, 'ERROR') as logs, patch(
                'botend.portal.adventure_journal.build_loot_projection', side_effect=RuntimeError('临时失败')):
            self.assertEqual(snapshots.refresh_journal_loot_snapshots(poll=True), [])
        self.assertIs(logs.records[0].exc_info[0], RuntimeError)
        attempt = snapshots._load(next(snapshots.snapshot_root().glob('*/attempt.json')))
        self.assertEqual(set(attempt), {'at'})
        with patch.object(snapshots, 'time') as clock:
            clock.time.return_value = attempt['at'] + 59
            self.assertEqual(snapshots.refresh_journal_loot_snapshots(poll=True), [])
            clock.time.return_value += 1
            self.assertEqual(len(snapshots.refresh_journal_loot_snapshots(poll=True)), 1)

    def test_failure_and_source_race_keep_previous_then_update_names_and_spec_rules(self):
        warm_journal()
        before = self.read()
        WowItemSnapshot.objects.filter(item_id=60).update(name='Original', name_zh='新名称', eligible_specs=['Paladin:Holy'])
        with patch('botend.portal.adventure_journal.build_loot_projection', side_effect=RuntimeError('生成失败')):
            self.assertEqual(snapshots.refresh_journal_loot_snapshots(force=True), [])
        self.assertEqual(self.read(), before)
        from botend.services.gear_catalog_snapshot import _source
        facts = _source()
        with patch('botend.services.gear_catalog_snapshot._source', side_effect=[facts, (facts[0], facts[1], 'changed')]):
            self.assertEqual(snapshots.refresh_journal_loot_snapshots(force=True), [])
        self.assertEqual(self.read(), before)
        warm_journal()
        row = self.read()['loot'][0]
        self.assertEqual(row['name'], '新名称')
        self.assertIn(65, row['filter_specs'])
        self.assertNotIn(70, row['filter_specs'])

    def test_difficulty_source_release_isolation_and_corrupt_recovery(self):
        warm_journal()
        self.assertEqual([row['item_id'] for row in self.read(1)['loot']], [60])
        self.assertEqual([row['item_id'] for row in self.read(2)['loot']], [61])
        with self.assertNumQueries(0):
            self.assertEqual(snapshots.read_loot_projection(self.release.id + 1, 10, 1, self.source)['snapshot']['state'], 'building')
            self.assertEqual(snapshots.read_loot_projection(self.release.id, 10, 1, {**self.source, 'key': 'ptr'})['snapshot']['state'], 'building')
        key = self.read()['coordinate']
        (snapshots._directory(key) / 'data.json').write_text('{', encoding='utf-8')
        self.assertEqual(self.read()['snapshot']['state'], 'building')
        snapshots.refresh_journal_loot_snapshots()
        self.assertEqual(self.read()['snapshot']['state'], 'ready')

    def test_revision_wakes_worker_and_status_is_small(self):
        warm_journal()
        with self.captureOnCommitCallbacks(execute=True):
            invalidate_catalog_snapshots()
        self.assertTrue(snapshots.refresh_journal_loot_snapshots(poll=True))
        response = self.client.get('/portal/api/adventure-journal/10/?snapshot_status=1&difficulty=1')
        self.assertEqual(set(response.json()), {'snapshot'})
        self.assertEqual(response['Cache-Control'], 'no-store')

    def test_javascript_matches_server_filters_and_background_rules(self):
        warm_journal()
        rows = self.read()['loot'] + self.read(2)['loot']
        filters = [dict(slot='', item_type='', loot_boss='', loot_q='', **{'class': '', 'spec': ''})]
        for changes in ({'class': '1'}, {'class': '8'}, {'class': '2', 'spec': '65'}, {'slot': '1'},
                        {'item_type': 'slot:12'}, {'loot_boss': '30'}, {'loot_boss': '99'},
                        {'loot_q': '饰品'}, {'loot_q': '61'}, {'loot_q': '不存在'}):
            filters.append({**filters[0], **changes})
        expected = []
        for selected in filters:
            context = {**selected, 'class_id': int(selected['class'] or 0), 'spec_id': int(selected['spec'] or 0), 'loot_boss': int(selected['loot_boss'] or 0)}
            expected.append([row['item_id'] for row in rows if loot_matches(row, context)])
        completed = subprocess.run(['node', 'botend/tests/js/journal-loot-filter-oracle.mjs'], input=json.dumps({'rows': rows, 'filters': filters}), text=True, capture_output=True, check=True, encoding='utf-8')
        self.assertEqual(json.loads(completed.stdout), expected)
        with patch('requests.sessions.Session.request', side_effect=AssertionError('后台不得补取外源')):
            direct = build_loot_projection(self.release, 10, list(self.instance.encounters.all()), 1, self.source)
        self.assertEqual(direct['loot'], self.read()['loot'])

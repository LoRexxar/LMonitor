"""File-backed Benchmark read model: real serializer, IO and database contracts."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings

from botend.models import SimcBenchmarkPanel


class SnapshotFilePrimitiveTests(SimpleTestCase):
    def test_nonblocking_lock_excludes_other_process_and_releases_after_exception(self):
        from botend.services import simc_benchmark_result_snapshot as snapshots
        probe = (
            'import sys\n'
            'from pathlib import Path\n'
            'from botend.services.simc_benchmark_result_snapshot import _lock\n'
            'with _lock(Path(sys.argv[1]), blocking=False) as acquired:\n'
            '    print(int(acquired))\n'
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / '竞争测试.lock'

            def acquired_in_child():
                result = subprocess.run(
                    [sys.executable, '-c', probe, str(path)],
                    capture_output=True, text=True, check=True, timeout=15,
                )
                return result.stdout.strip() == '1'

            with self.assertRaisesRegex(RuntimeError, '模拟中断'):
                with snapshots._lock(path) as acquired:
                    self.assertTrue(acquired)
                    self.assertFalse(acquired_in_child())
                    raise RuntimeError('模拟中断')
            self.assertTrue(acquired_in_child())

    def test_atomic_replacement_failure_preserves_previous_file(self):
        from botend.services import simc_benchmark_result_snapshot as snapshots
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / '快照.json'
            snapshots._write(path, {'结果': '原始值'})
            with patch.object(snapshots.os, 'replace', side_effect=OSError('模拟替换失败')):
                with self.assertRaises(OSError):
                    snapshots._write(path, {'结果': '新值'})
            self.assertEqual(snapshots._load(path), {'结果': '原始值'})


class BenchmarkResultSnapshotTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings_override = override_settings(
            SIMC_BENCHMARK_RESULT_SNAPSHOT_ROOT=self.tmp.name,
            ALLOWED_HOSTS=['testserver'],
        )
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        # Reuse only the real DB fixture, not its simulation/validation mocks.
        from botend.tests.test_simc_benchmark_execution import SimcBenchmarkExecutionTests
        fixture = SimcBenchmarkExecutionTests()
        fixture.setUp()
        self.panel = fixture.panel

    def test_cold_read_queues_without_planning_or_scanning_history(self):
        from botend.services import simc_benchmark_result_snapshot as snapshots
        with patch('botend.services.simc_benchmark_execution.build_execution_plan',
                   side_effect=AssertionError('read must not build a plan')):
            with self.assertNumQueries(0):
                result = snapshots.read_panel_result_snapshot(self.panel, coordinate_filter={})
        self.assertEqual(result['coordinates'], [])
        self.assertEqual(result['snapshot']['state'], 'building')
        self.assertTrue((Path(self.tmp.name) / str(self.panel.pk) / 'pending.json').exists())

    def test_generated_file_matches_real_projection_and_hot_read_is_sql_free(self):
        from botend.services import simc_benchmark_result_snapshot as snapshots
        from botend.services.simc_benchmark_execution import serialize_incremental_panel_results
        expected = serialize_incremental_panel_results(
            self.panel, coordinate_filter={}, include_coordinate_options=True, include_details=False,
        )
        snapshots.request_snapshot_refresh(self.panel.pk)
        self.assertTrue(snapshots.rebuild_panel_result_snapshot(self.panel.pk))
        with patch('botend.services.simc_benchmark_execution.build_execution_plan',
                   side_effect=AssertionError('hot read must not plan')):
            with self.assertNumQueries(0):
                actual = snapshots.read_panel_result_snapshot(self.panel, coordinate_filter={})
        self.assertEqual(actual.pop('snapshot')['state'], 'ready')
        self.assertEqual(actual, json.loads(json.dumps(expected)))
        self.assertFalse(snapshots.snapshot_refresh_pending(self.panel.pk))
        response = self.client.get(
            f'/portal/api/simc-benchmarks/panels/{self.panel.pk}/', {'selected': '1'},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['results']['coordinates'], expected['coordinates'])
        self.assertEqual(response.json()['results']['snapshot']['state'], 'ready')

    def test_dirty_snapshot_stays_readable_and_failed_rebuild_keeps_old_file(self):
        from botend.services import simc_benchmark_result_snapshot as snapshots
        snapshots.request_snapshot_refresh(self.panel.pk)
        snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        previous = snapshots.read_panel_result_snapshot(self.panel, coordinate_filter={})
        snapshots.request_snapshot_refresh(self.panel.pk)
        with patch('botend.services.simc_benchmark_execution.serialize_incremental_panel_results',
                   side_effect=RuntimeError('interrupted build')):
            with self.assertRaises(RuntimeError):
                snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        current = snapshots.read_panel_result_snapshot(self.panel, coordinate_filter={})
        self.assertEqual(current['coordinates'], previous['coordinates'])
        self.assertEqual(current['snapshot']['generation'], previous['snapshot']['generation'])
        self.assertEqual(current['snapshot']['state'], 'updating')
        self.assertTrue(snapshots.snapshot_refresh_pending(self.panel.pk))

    def test_invalid_panel_does_not_consume_next_batch_or_hide_direct_errors(self):
        from botend.services import simc_benchmark_result_snapshot as snapshots
        invalid = SimcBenchmarkPanel.objects.create(name='失效', slug='invalid', created_by_id=1)
        snapshots.request_snapshot_refresh(invalid.pk)
        directory = snapshots._panel_dir(invalid.pk)
        pending = directory / 'pending.json'
        os.utime(pending, (1000, 1000))
        with patch('botend.services.simc_benchmark_execution.build_execution_plan',
                   side_effect=ValidationError('天赋未公开')) as plan:
            with self.assertLogs(snapshots.logger, 'WARNING') as logs:
                self.assertEqual(snapshots.refresh_pending_result_snapshots(), [])
            self.assertEqual(len(logs.records), 1)
            self.assertEqual(logs.records[0].levelname, 'WARNING')
            self.assertIsNone(logs.records[0].exc_info)
            failed = snapshots._load(directory / 'failed.json')
            self.assertIn('天赋未公开', failed['error'])
            self.assertEqual(failed['publication_revision'], snapshots._publication_revision(invalid.pk))
            self.assertEqual(failed['pending'], snapshots._load(pending))
            self.assertTrue(snapshots.snapshot_refresh_pending(invalid.pk))
            with self.assertRaises(ValidationError):
                snapshots.rebuild_panel_result_snapshot(invalid.pk)
            self.assertEqual(plan.call_count, 2)
        with patch.object(snapshots, 'rebuild_panel_result_snapshot',
                          wraps=snapshots.rebuild_panel_result_snapshot) as rebuild:
            self.assertEqual(snapshots.refresh_pending_result_snapshots(batch_size=1), [self.panel.pk])
            rebuild.assert_called_once_with(self.panel.pk)

    def test_validation_cooldown_ends_on_new_event_revision_or_expiry(self):
        from botend.models import SimcBenchmarkExecution
        from django.utils import timezone
        from botend.services import simc_benchmark_result_snapshot as snapshots
        panel_id = self.panel.pk
        failure = snapshots._panel_dir(panel_id) / 'failed.json'
        for trigger in ('event', 'revision', 'expiry'):
            with self.subTest(trigger=trigger):
                snapshots.request_snapshot_refresh(panel_id)
                with patch('botend.services.simc_benchmark_execution.build_execution_plan',
                           side_effect=ValidationError('配置无效')), self.assertLogs(snapshots.logger, 'WARNING'):
                    self.assertEqual(snapshots.refresh_pending_result_snapshots(), [])
                self.assertTrue(failure.exists())
                self.assertEqual(snapshots.refresh_pending_result_snapshots(), [])
                if trigger == 'event':
                    snapshots.request_snapshot_refresh(panel_id)
                elif trigger == 'revision':
                    execution = SimcBenchmarkExecution.objects.create(panel=self.panel, config_hash='test-only')
                    SimcBenchmarkExecution.objects.filter(pk=execution.pk).update(
                        completed_at=timezone.now(), status='success')
                else:
                    failed = snapshots._load(failure)
                    failed['at'] -= snapshots.VALIDATION_FAILURE_COOLDOWN_SECONDS
                    snapshots._write(failure, failed)
                self.assertEqual(snapshots.refresh_pending_result_snapshots(), [panel_id])
                self.assertFalse(failure.exists())
                self.assertFalse(snapshots.snapshot_refresh_pending(panel_id))

    def test_runtime_error_keeps_traceback_and_retries_without_cooldown(self):
        from botend.services import simc_benchmark_result_snapshot as snapshots
        snapshots.request_snapshot_refresh(self.panel.pk)
        directory = snapshots._panel_dir(self.panel.pk)
        pending = directory / 'pending.json'
        os.utime(pending, (1000, 1000))
        with patch('botend.services.simc_benchmark_execution.build_execution_plan',
                   side_effect=RuntimeError('临时异常')), self.assertLogs(snapshots.logger, 'ERROR') as logs:
            self.assertEqual(snapshots.refresh_pending_result_snapshots(), [])
        self.assertIs(logs.records[0].exc_info[0], RuntimeError)
        self.assertGreater(pending.stat().st_mtime, 1000)
        self.assertFalse((directory / 'failed.json').exists())
        self.assertEqual(snapshots.refresh_pending_result_snapshots(), [self.panel.pk])

    def test_new_event_during_build_is_not_lost(self):
        from botend.services import simc_benchmark_result_snapshot as snapshots
        from botend.services.simc_benchmark_execution import serialize_incremental_panel_results
        snapshots.request_snapshot_refresh(self.panel.pk)
        def racing_projection(*args, **kwargs):
            snapshots.request_snapshot_refresh(self.panel.pk)
            return serialize_incremental_panel_results(*args, **kwargs)
        with patch('botend.services.simc_benchmark_execution.serialize_incremental_panel_results',
                   side_effect=racing_projection):
            snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        self.assertTrue(snapshots.snapshot_refresh_pending(self.panel.pk))
        snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        self.assertFalse(snapshots.snapshot_refresh_pending(self.panel.pk))

    def test_invalidation_happens_after_commit_not_rollback(self):
        from botend.services import simc_benchmark_result_snapshot as snapshots
        with self.captureOnCommitCallbacks(execute=True):
            self.panel.name = 'Updated panel'
            self.panel.save(update_fields=['name', 'updated_at'])
            self.assertFalse(snapshots.snapshot_refresh_pending(self.panel.pk))
        self.assertTrue(snapshots.snapshot_refresh_pending(self.panel.pk))

    def test_coordinate_refresh_reuses_other_files_and_builds_plan_once(self):
        from botend.models import SimcBenchmarkScenario
        from botend.services import simc_benchmark_result_snapshot as snapshots
        from botend.services.simc_benchmark_execution import build_execution_plan
        SimcBenchmarkScenario.objects.create(
            panel=self.panel, key='aoe', name='AoE', simulation_params={'iterations': 1000},
        )
        snapshots.request_snapshot_refresh(self.panel.pk)
        snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        previous = snapshots._index(self.panel.pk)
        coordinate = previous['coordinate_options'][0]
        snapshots.request_snapshot_refresh(self.panel.pk, [coordinate])
        with patch('botend.services.simc_benchmark_execution.build_execution_plan',
                   wraps=build_execution_plan) as planner:
            snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        self.assertEqual(planner.call_count, 1)
        current = snapshots._index(self.panel.pk)
        key = snapshots._coordinate_key(coordinate)
        for item in previous['files']:
            if item == key:
                self.assertNotEqual(previous['files'][item], current['files'][item])
            else:
                self.assertEqual(previous['files'][item], current['files'][item])
        chosen = snapshots.read_panel_result_snapshot(
            self.panel, coordinate_filter={'spec_key': '../../etc', 'scenario_key': 'aoe'},
        )
        self.assertEqual(chosen['coordinates'][0]['scenario_key'], 'aoe')

    def test_rolled_back_save_does_not_invalidate(self):
        from django.db import transaction
        from botend.services import simc_benchmark_result_snapshot as snapshots
        with self.captureOnCommitCallbacks(execute=True):
            try:
                with transaction.atomic():
                    self.panel.name = 'Not committed'
                    self.panel.save(update_fields=['name'])
                    raise RuntimeError('rollback')
            except RuntimeError:
                pass
        self.assertFalse(snapshots.snapshot_refresh_pending(self.panel.pk))

    def test_missing_coordinate_file_queues_repair_without_live_fallback(self):
        from botend.services import simc_benchmark_result_snapshot as snapshots
        snapshots.request_snapshot_refresh(self.panel.pk)
        snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        directory = Path(self.tmp.name) / str(self.panel.pk)
        index = snapshots._index(self.panel.pk)
        (directory / 'coordinates' / next(iter(index['files'].values()))).unlink()
        with self.assertNumQueries(0):
            result = snapshots.read_panel_result_snapshot(self.panel, coordinate_filter={})
        self.assertEqual(result['snapshot']['state'], 'building')
        snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        self.assertEqual(snapshots.read_panel_result_snapshot(
            self.panel, coordinate_filter={},
        )['snapshot']['state'], 'ready')

    def test_empty_projection_cannot_replace_previous_complete_index(self):
        from botend.services import simc_benchmark_result_snapshot as snapshots
        snapshots.request_snapshot_refresh(self.panel.pk)
        snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        previous = snapshots._index(self.panel.pk)
        snapshots.request_snapshot_refresh(self.panel.pk)
        with patch('botend.services.simc_benchmark_execution.serialize_incremental_panel_results',
                   return_value={'coordinates': []}):
            with self.assertRaises(ValueError):
                snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        self.assertEqual(previous, snapshots._index(self.panel.pk))

    def test_resource_and_terminal_execution_changes_enqueue_after_commit(self):
        from botend.models import SimcBenchmarkExecution
        from django.utils import timezone
        from botend.services import simc_benchmark_result_snapshot as snapshots
        profile = self.panel.specs.get().profiles.get().profile
        with self.captureOnCommitCallbacks(execute=True):
            profile.name = 'Renamed profile'
            profile.save(update_fields=['name'])
        self.assertTrue(snapshots.snapshot_refresh_pending(self.panel.pk))
        snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        with self.captureOnCommitCallbacks(execute=True):
            SimcBenchmarkExecution.objects.create(
                panel=self.panel, status='failed', completed_at=timezone.now(),
                config_hash='test-only',
            )
        self.assertTrue(snapshots.snapshot_refresh_pending(self.panel.pk))

    def test_config_change_during_build_keeps_previous_generation(self):
        from botend.services import simc_benchmark_result_snapshot as snapshots
        from botend.services.simc_benchmark_execution import serialize_incremental_panel_results
        snapshots.request_snapshot_refresh(self.panel.pk)
        snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        previous = snapshots._index(self.panel.pk)
        snapshots.request_snapshot_refresh(self.panel.pk)
        def change_config(*args, **kwargs):
            snapshots.request_snapshot_refresh(self.panel.pk)
            return serialize_incremental_panel_results(*args, **kwargs)
        with patch('botend.services.simc_benchmark_execution.serialize_incremental_panel_results',
                   side_effect=change_config):
            snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        self.assertEqual(snapshots._index(self.panel.pk), previous)
        self.assertTrue(snapshots.snapshot_refresh_pending(self.panel.pk))

    def test_terminal_commit_without_callback_cannot_publish_mixed_generation(self):
        from botend.models import SimcBenchmarkExecution, SimcBenchmarkScenario
        from django.utils import timezone
        from botend.services import simc_benchmark_result_snapshot as snapshots
        from botend.services.simc_benchmark_execution import serialize_incremental_panel_results
        SimcBenchmarkScenario.objects.create(
            panel=self.panel, key='aoe', name='AoE', simulation_params={'iterations': 1000},
        )
        execution = SimcBenchmarkExecution.objects.create(panel=self.panel, config_hash='test-only')
        snapshots.request_snapshot_refresh(self.panel.pk)
        snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        previous = snapshots._index(self.panel.pk)
        snapshots.request_snapshot_refresh(self.panel.pk)
        count = 0
        def terminal_between_coordinates(*args, **kwargs):
            nonlocal count
            result = serialize_incremental_panel_results(*args, **kwargs)
            count += 1
            if count == 1:
                # Deliberately bypass callbacks: models the DB-commit -> enqueue gap.
                SimcBenchmarkExecution.objects.filter(pk=execution.pk).update(
                    completed_at=timezone.now(), status='success',
                )
            return result
        with patch('botend.services.simc_benchmark_execution.serialize_incremental_panel_results',
                   side_effect=terminal_between_coordinates):
            snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        self.assertEqual(snapshots._index(self.panel.pk), previous)
        snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        self.assertNotEqual(snapshots._index(self.panel.pk)['generation'], previous['generation'])

    def test_missed_terminal_notification_forces_full_rebuild(self):
        from botend.models import SimcBenchmarkExecution, SimcBenchmarkScenario
        from django.utils import timezone
        from botend.services import simc_benchmark_result_snapshot as snapshots
        SimcBenchmarkScenario.objects.create(
            panel=self.panel, key='aoe', name='AoE', simulation_params={'iterations': 1000},
        )
        execution = SimcBenchmarkExecution.objects.create(panel=self.panel, config_hash='test-only')
        snapshots.request_snapshot_refresh(self.panel.pk)
        snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        previous = snapshots._index(self.panel.pk)
        SimcBenchmarkExecution.objects.filter(pk=execution.pk).update(
            completed_at=timezone.now(), status='success',
        )
        self.assertFalse(snapshots.snapshot_refresh_pending(self.panel.pk))
        # A stale single-coordinate event must not limit this terminal publication.
        snapshots.request_snapshot_refresh(self.panel.pk, [previous['coordinate_options'][0]])
        self.assertEqual(snapshots.refresh_pending_result_snapshots(), [self.panel.pk])
        current = snapshots._index(self.panel.pk)
        self.assertNotEqual(current['generation'], previous['generation'])
        self.assertEqual(len(current['files']), 2)
        for key in previous['files']:
            self.assertNotEqual(current['files'][key], previous['files'][key])

    def test_selected_api_cold_and_hot_never_calls_heavy_reader(self):
        from botend.services import simc_benchmark_result_snapshot as snapshots
        for hot in (False, True):
            if hot:
                snapshots.rebuild_panel_result_snapshot(self.panel.pk)
            with patch('botend.services.simc_benchmark_execution.build_execution_plan',
                       side_effect=AssertionError('planner forbidden on read')), patch(
                'botend.portal.simc_benchmark_api.serialize_incremental_panel_results',
                side_effect=AssertionError('live serializer forbidden on read'),
            ), patch.object(snapshots, '_publication_revision',
                            side_effect=AssertionError('revision SQL forbidden on read')):
                response = self.client.get(
                    f'/portal/api/simc-benchmarks/panels/{self.panel.pk}/', {'selected': '1'},
                )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['results']['snapshot']['state'],
                             'ready' if hot else 'building')

    def test_disabled_panel_never_exposes_existing_snapshot(self):
        from botend.services import simc_benchmark_result_snapshot as snapshots
        snapshots.request_snapshot_refresh(self.panel.pk)
        snapshots.rebuild_panel_result_snapshot(self.panel.pk)
        SimcBenchmarkPanel.objects.filter(pk=self.panel.pk).update(is_active=False)
        response = self.client.get(
            f'/portal/api/simc-benchmarks/panels/{self.panel.pk}/', {'selected': '1'},
        )
        self.assertEqual(response.json()['status'], 'not_ready')
        self.assertEqual(response.json()['results']['coordinates'], [])

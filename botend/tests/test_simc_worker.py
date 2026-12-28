import json
from datetime import datetime, timedelta
from io import StringIO
from unittest.mock import MagicMock, patch

from django.core.management import CommandError, call_command
from django.db import connection
from django.db.models import QuerySet
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from botend.controller.plugins.simc.SimcMonitor import SimcMonitor
from botend.models import (
    SimcAgent, SimcBackendBinary, SimcBenchmarkCase, SimcBenchmarkExecution,
    SimcBenchmarkPanel, SimcTask, SimulationRun,
)


class SimcWorkerTests(TestCase):
    def test_candidate_simc_options_are_composed_and_arbitrary_options_rejected(self):
        monitor = SimcMonitor(None, None)
        option = 'midnight.crucible_of_erratic_energies_predation=1'
        request = monitor.apply_candidate_overrides({}, {
            'candidate_type': 'base', 'simc_options': [option],
        })
        self.assertEqual(request['_candidate_simc_options'], [option])
        from botend.services.simc_composer import SimcComposer
        slot = SimcComposer(None)._resolve_simulation_options(request)
        self.assertIsNotNone(slot.value)
        self.assertIn(option, (slot.value.content if slot.value else '').splitlines())
        with self.assertRaises(ValueError):
            monitor.apply_candidate_overrides({}, {
                'candidate_type': 'base', 'simc_options': ['iterations=1'],
            })

    def test_ptr_gear_candidate_enables_ptr_only_for_that_execution(self):
        monitor = SimcMonitor(None, None)
        request = monitor.apply_candidate_overrides(
            {
                'use_ptr': False,
                'player_equipment': 'trinket1=id=270160,ilevel=321',
            },
            {
                'candidate_type': 'gear_swap',
                'gear_swap': {
                    'slot': 'trinket1',
                    'raw_value': ',id=281215,ilevel=321',
                    'is_ptr': True,
                },
            },
        )

        self.assertIs(request['use_ptr'], True)
        from botend.services.simc_composer import SimcComposer
        options = SimcComposer(None)._resolve_simulation_options(request)
        self.assertIn('ptr=1', (options.value.content if options.value else '').splitlines())

        live_request = monitor.apply_candidate_overrides(
            {
                'use_ptr': False,
                'player_equipment': 'trinket1=id=270160,ilevel=321',
            },
            {
                'candidate_type': 'gear_swap',
                'gear_swap': {
                    'slot': 'trinket1',
                    'raw_value': ',id=270160,ilevel=321',
                    'is_ptr': False,
                },
            },
        )

        self.assertIs(live_request['use_ptr'], False)

    def setUp(self):
        self.backend, _ = SimcBackendBinary.objects.update_or_create(
            identifier='production',
            defaults={
                'name': '正式服', 'platform': 'linux64',
                'simc_path': '/tmp/simc', 'current_version': 'a' * 40,
                'is_active': True,
            },
        )

    def make_task(self, *, name='worker task', status=0, started_at=None):
        return SimcTask.objects.create(
            user_id=9001,
            name=name,
            simc_profile_id=0,
            task_type=1,
            current_status=status,
            started_at=started_at,
            is_active=True,
            backend=self.backend,
        )

    def test_daily_backend_maintenance_runs_once_inside_configured_window(self):
        from botend.services.simc_worker import SimcWorker

        self.backend.auto_update = True
        self.backend.maintenance_enabled = True
        self.backend.maintenance_daily_time = '03:00'
        self.backend.maintenance_window_minutes = 60
        self.backend.last_checked_at = None
        self.backend.save(update_fields=[
            'auto_update', 'maintenance_enabled', 'maintenance_daily_time',
            'maintenance_window_minutes', 'last_checked_at',
        ])
        now = timezone.make_aware(datetime(2026, 8, 13, 3, 15))
        worker = SimcWorker(monitor=MagicMock(), poll_interval=0)

        def mark_checked(*_args, **_kwargs):
            SimcBackendBinary.objects.filter(pk=self.backend.pk).update(last_checked_at=now)

        with patch('botend.services.simc_worker.timezone.now', return_value=now), \
             patch(
                 'botend.services.simc_worker.call_command',
                 side_effect=mark_checked,
             ) as command:
            with patch('botend.services.simc_5ed.in_flight', return_value=True):
                self.assertFalse(worker.run_scheduled_backend_maintenance())
                command.assert_not_called()
            worker.run_scheduled_backend_maintenance()
            worker.run_scheduled_backend_maintenance()

        command.assert_called_once_with('update_simc_binary')

    def test_process_simc_task_claims_pending_task_once_and_records_start_time(self):
        task = self.make_task()
        stale_copy = SimcTask.objects.get(pk=task.pk)
        monitor = SimcMonitor(None, None)

        with patch('botend.controller.plugins.simc.SimcMonitor.os.path.isfile', return_value=True), \
             patch.object(monitor, '_validate_local_simc_binary', return_value=(True, '')), \
             patch.object(monitor, 'is_reference_task', return_value=True), \
             patch.object(monitor, 'process_reference_task', return_value=True) as process:
            self.assertTrue(monitor.process_simc_task(task))
            self.assertFalse(monitor.process_simc_task(stale_copy))

        task.refresh_from_db()
        self.assertEqual(task.current_status, 1)
        self.assertIsNotNone(task.started_at)
        process.assert_called_once()

    def test_consume_once_keeps_regular_simulation_above_high_priority_benchmark(self):
        from botend.services.simc_worker import SimcWorker

        regular = self.make_task(name='regular')
        benchmark = self.make_task(name='benchmark')
        SimcTask.objects.filter(pk=benchmark.pk).update(
            queue_priority=SimcTask.QUEUE_PRIORITY_BENCHMARK_HIGH,
            is_benchmark_task=True,
        )
        panel = SimcBenchmarkPanel.objects.create(
            name='Priority', slug='worker-priority-regular-first', created_by_id=1,
            queue_priority=SimcTask.QUEUE_PRIORITY_BENCHMARK_HIGH,
        )
        execution = SimcBenchmarkExecution.objects.create(panel=panel, config_hash='w' * 64)
        SimcBenchmarkCase.objects.create(
            execution=execution, task=benchmark, spec_key='warrior_fury',
            scenario_key='patchwerk', profile_key='default', spec_label='Fury',
            scenario_label='Patchwerk', profile_label='Default', coordinate_hash='x' * 64,
        )
        monitor = MagicMock()
        monitor.process_simc_task.return_value = True

        self.assertTrue(SimcWorker(monitor=monitor, poll_interval=0).consume_once())

        self.assertEqual(monitor.process_simc_task.call_args.args[0].pk, regular.pk)

    def test_consume_once_skips_cancelled_and_failed_tasks(self):
        from botend.services.simc_worker import SimcWorker

        cancelled = self.make_task(name='cancelled', status=5)
        failed = self.make_task(name='failed', status=3)
        pending = self.make_task(name='pending')
        monitor = MagicMock()
        monitor.process_simc_task.return_value = True
        worker = SimcWorker(monitor=monitor, poll_interval=0)

        self.assertTrue(worker.consume_once())

        cancelled.refresh_from_db()
        failed.refresh_from_db()
        pending.refresh_from_db()
        self.assertEqual(cancelled.current_status, 5)
        self.assertEqual(failed.current_status, 3)
        self.assertEqual(pending.current_status, 2)
        monitor.process_simc_task.assert_called_once()
        self.assertEqual(monitor.process_simc_task.call_args.args[0].id, pending.id)

    def test_active_agent_does_not_toctou_preempt_local_claim(self):
        from botend.services.simc_worker import SimcWorker

        SimcAgent.objects.create(
            backend=self.backend, host_identifier='remote-agent',
            platform='linux64', is_active=True,
        )
        agent_task = self.make_task(name='agent')
        local_backend = SimcBackendBinary.objects.create(
            identifier='local', name='Local',
        )
        local_task = SimcTask.objects.create(
            user_id=9001, name='local', simc_profile_id=0, task_type=1,
            backend=local_backend,
        )
        monitor = MagicMock()
        monitor.process_simc_task.return_value = True

        self.assertTrue(SimcWorker(monitor=monitor, poll_interval=0).consume_once())

        agent_task.refresh_from_db()
        local_task.refresh_from_db()
        self.assertEqual(agent_task.current_status, 2)
        self.assertEqual(agent_task.execution_owner, SimcTask.EXECUTION_OWNER_LOCAL)
        self.assertEqual(local_task.current_status, 0)
        self.assertEqual(monitor.process_simc_task.call_args.args[0].pk, agent_task.pk)

    def test_attribute_search_waits_thirty_seconds_before_local_fallback(self):
        from botend.services.simc_worker import SimcWorker

        task = self.make_task(name='attribute search')
        task.mode = 'attribute_sweep'
        task.save(update_fields=['mode'])
        monitor = MagicMock()
        monitor.process_simc_task.return_value = True
        worker = SimcWorker(monitor=monitor, poll_interval=0)

        self.assertFalse(worker.consume_once())
        task.refresh_from_db()
        self.assertEqual(task.current_status, 0)
        monitor.process_simc_task.assert_not_called()

        SimcTask.objects.filter(pk=task.pk).update(
            create_time=timezone.now() - timedelta(seconds=31),
        )
        self.assertTrue(worker.consume_once())
        task.refresh_from_db()
        self.assertEqual(task.current_status, 2)
        self.assertEqual(task.execution_owner, SimcTask.EXECUTION_OWNER_LOCAL)
        monitor.process_simc_task.assert_called_once()

    def test_consume_once_never_claims_agent_owned_task(self):
        from botend.services.simc_worker import SimcWorker

        agent_task = self.make_task(name='agent-owned')
        agent_task.execution_owner = SimcTask.EXECUTION_OWNER_AGENT
        agent_task.save(update_fields=['execution_owner'])
        local_task = self.make_task(name='local')
        monitor = MagicMock()
        monitor.process_simc_task.return_value = True

        self.assertTrue(SimcWorker(monitor=monitor, poll_interval=0).consume_once())
        agent_task.refresh_from_db()
        local_task.refresh_from_db()
        self.assertEqual(agent_task.current_status, 0)
        self.assertEqual(local_task.current_status, 2)
        self.assertEqual(local_task.execution_owner, SimcTask.EXECUTION_OWNER_LOCAL)

    def test_consume_once_does_not_claim_when_local_worker_is_disabled(self):
        from botend.services.simc_worker import SimcWorker

        task = self.make_task()
        SimcBackendBinary.objects.filter(pk=self.backend.pk).update(local_worker_enabled=False)
        monitor = MagicMock()

        with self.assertNumQueries(1), patch.object(SimcBackendBinary.objects, 'select_for_update') as lock:
            self.assertFalse(SimcWorker(monitor=monitor, poll_interval=0).consume_once())

        lock.assert_not_called()
        task.refresh_from_db()
        self.assertEqual(task.current_status, 0)
        self.assertEqual(task.execution_owner, SimcTask.EXECUTION_OWNER_UNASSIGNED)
        monitor.process_simc_task.assert_not_called()

    def test_selection_outage_waits_and_recovers(self):
        from botend.services import simc_worker as module

        worker = module.SimcWorker(monitor=MagicMock(), poll_interval=1)
        delays = []

        def wait(delay):
            delays.append(delay)
            if len(delays) == 9:
                worker.request_stop()

        disabled = MagicMock()
        disabled.exists.return_value = True
        with patch.object(worker, '_perform_maintenance'), patch.object(module, 'process_next_purge'), \
                patch.object(module.random, 'uniform', return_value=1), patch.object(worker._stop, 'wait', wait), \
                patch.object(module.logger, 'exception'), patch.object(
                    SimcBackendBinary.objects, 'filter', side_effect=[RuntimeError()] * 7 + [disabled, RuntimeError()]):
            worker.run()
        self.assertEqual(delays, [1, 2, 4, 8, 16, 30, 30, 1, 1])

    def test_consume_once_prioritizes_regular_task_over_older_benchmark_backlog(self):
        from botend.services.simc_worker import SimcWorker

        benchmark = self.make_task(name='older benchmark')
        benchmark.mode = 'comparison'
        benchmark.save(update_fields=['mode'])
        panel = SimcBenchmarkPanel.objects.create(
            name='bulk benchmark', slug='bulk-benchmark', created_by_id=benchmark.user_id,
        )
        execution = SimcBenchmarkExecution.objects.create(
            panel=panel, config_hash='0' * 64,
        )
        SimcBenchmarkCase.objects.create(
            execution=execution, task=benchmark,
            spec_key='spec', scenario_key='scenario', profile_key='profile',
            spec_label='spec', scenario_label='scenario', profile_label='profile',
            coordinate_hash='1' * 64,
        )
        regular = self.make_task(name='newer regular')
        monitor = MagicMock()
        monitor.process_simc_task.return_value = True
        worker = SimcWorker(monitor=monitor, poll_interval=0)

        self.assertTrue(worker.consume_once())

        benchmark.refresh_from_db()
        regular.refresh_from_db()
        self.assertEqual(benchmark.current_status, 0)
        self.assertEqual(regular.current_status, 2)
        self.assertEqual(monitor.process_simc_task.call_args.args[0].id, regular.id)

    def test_consume_once_isolates_unexpected_task_failure_and_next_cycle_continues(self):
        from botend.services.simc_worker import SimcWorker

        first = self.make_task(name='first')
        second = self.make_task(name='second')
        monitor = MagicMock()
        monitor.process_simc_task.side_effect = [
            RuntimeError('/srv/private/input.simc token=secret-value broken candidate'), True,
        ]
        worker = SimcWorker(monitor=monitor, poll_interval=0)

        self.assertFalse(worker.consume_once())
        first.refresh_from_db()
        self.assertEqual(first.current_status, 3)
        self.assertEqual(first.error_detail, 'Unexpected worker error.')
        self.assertNotIn('broken candidate', first.error_detail)
        self.assertNotIn('/srv/private', first.error_detail)
        self.assertNotIn('secret-value', first.error_detail)

        self.assertTrue(worker.consume_once())
        second.refresh_from_db()
        self.assertEqual(second.current_status, 2)
        self.assertEqual(monitor.process_simc_task.call_count, 2)

    def test_consume_once_does_not_complete_a_claim_recovered_as_stale(self):
        from botend.services.simc_worker import SimcWorker

        task = self.make_task()
        monitor = MagicMock()

        def recover_claim(*_args, **_kwargs):
            SimcTask.objects.filter(pk=task.pk).update(
                current_status=3,
                error_detail='Worker 心跳超时，执行已中断',
                completed_at=timezone.now(),
            )
            return True

        monitor.process_simc_task.side_effect = recover_claim
        worker = SimcWorker(monitor=monitor, poll_interval=0)

        self.assertTrue(worker.consume_once())
        task.refresh_from_db()
        self.assertEqual(task.current_status, 3)
        self.assertIn('心跳超时', task.error_detail)

    @override_settings(SIMC_WORKER_STALE_SECONDS=60, SIMC_WORKER_MAX_ATTEMPTS=2)
    def test_recover_stale_running_fails_source_and_copies_pending_task_without_runs(self):
        from botend.services.simc_worker import SimcWorker

        stale_at = timezone.now() - timedelta(minutes=5)
        task = self.make_task(status=1, started_at=stale_at)
        old_run = SimulationRun.objects.create(
            task=task,
            sequence=1,
            status='running',
            started_at=stale_at,
            lease_token_hash='old', lease_instance_id='worker', lease_heartbeat_at=stale_at,
        )
        pending = SimulationRun.objects.create(task=task, sequence=2, error_detail='既有错误')
        completed = SimulationRun.objects.create(task=task, sequence=3, status='completed',
                                                 result_summary={'equipment_effect_validation': {'ok': True}})
        original = SimulationRun.objects.values().get(pk=completed.pk)
        SimcTask.objects.filter(pk=task.pk).update(modified_time=stale_at)
        worker = SimcWorker(monitor=MagicMock(), poll_interval=0)

        retry = self.make_task(name='retry', status=0)
        retry.source_task = task
        retry.save(update_fields=['source_task'])
        with patch('botend.services.simc_worker.create_rerun', return_value=retry) as rerun:
            self.assertEqual(worker.recover_stale_tasks(), 1)
        task.refresh_from_db()
        old_run.refresh_from_db()
        self.assertEqual(task.current_status, 3)
        self.assertIn('Worker', task.error_detail)
        self.assertEqual((old_run.status, old_run.completed_at, old_run.error_detail),
                         ('failed', task.completed_at, task.error_detail))
        self.assertEqual((old_run.lease_token_hash, old_run.lease_instance_id, old_run.lease_heartbeat_at),
                         ('', '', None))
        pending.refresh_from_db()
        self.assertEqual((pending.status, pending.error_detail), ('failed', '既有错误'))
        self.assertEqual(SimulationRun.objects.values().get(pk=completed.pk), original)
        rerun.assert_called_once_with(task.id, task.user_id)
        self.assertEqual(retry.current_status, 0)
        self.assertEqual(retry.simulation_runs.count(), 0)
        self.assertEqual(retry.backend_id, task.backend_id)

    @override_settings(SIMC_WORKER_STALE_SECONDS=60, SIMC_WORKER_MAX_ATTEMPTS=2)
    def test_recover_stale_running_stops_after_task_copy_attempt_limit(self):
        from botend.services.simc_worker import SimcWorker

        stale_at = timezone.now() - timedelta(minutes=5)
        task = self.make_task(status=1, started_at=stale_at)
        original = self.make_task(name='original', status=3)
        task.source_task = original
        task.save(update_fields=['source_task'])
        active_run = SimulationRun.objects.create(
            task=task, sequence=1, candidate_key='same-candidate', status='running',
            started_at=stale_at,
        )
        SimcTask.objects.filter(pk=task.pk).update(modified_time=stale_at)
        monitor = MagicMock()
        worker = SimcWorker(monitor=monitor, poll_interval=0)

        self.assertEqual(worker.recover_stale_tasks(), 1)
        task.refresh_from_db()
        active_run.refresh_from_db()
        self.assertEqual(task.current_status, 3)
        self.assertIn('重试次数上限', task.error_detail)
        self.assertEqual(active_run.status, 'failed')
        self.assertEqual(active_run.completed_at, task.completed_at)
        self.assertEqual(active_run.error_detail, task.error_detail)
        self.assertEqual(task.simulation_runs.count(), 1)

    @override_settings(SIMC_WORKER_STALE_SECONDS=60)
    def test_recover_stale_running_uses_lease_heartbeat_not_original_start_time(self):
        from botend.services.simc_worker import SimcWorker

        stale_at = timezone.now() - timedelta(minutes=5)
        task = self.make_task(status=1, started_at=stale_at)
        SimulationRun.objects.create(
            task=task, sequence=1, status='running', started_at=stale_at,
        )
        SimcTask.objects.filter(pk=task.pk).update(modified_time=timezone.now())

        worker = SimcWorker(monitor=MagicMock(), poll_interval=0)

        self.assertEqual(worker.recover_stale_tasks(), 0)
        task.refresh_from_db()
        self.assertEqual(task.current_status, 1)
        self.assertEqual(task.simulation_runs.get().status, 'running')

    @override_settings(SIMC_WORKER_STALE_SECONDS=900, SIMC_WORKER_MAX_ATTEMPTS=3)
    def test_expired_agent_lease_fails_all_running_runs_and_copies_task_once(self):
        from botend.services.simc_worker import SimcWorker

        agent_a = SimcAgent.objects.create(
            backend=self.backend, host_identifier='agent-a', platform='linux64',
            status=SimcAgent.STATUS_BUSY, last_seen_at=timezone.now(),
        )
        agent_b = SimcAgent.objects.create(
            backend=self.backend, host_identifier='agent-b', platform='linux64',
            status=SimcAgent.STATUS_BUSY, last_seen_at=timezone.now(),
        )
        task = self.make_task(status=1, started_at=timezone.now())
        expired = SimulationRun.objects.create(
            task=task, sequence=1, status='running', lease_token_hash='sha256$old',
            lease_agent=agent_a,
            lease_expires_at=timezone.now() - timedelta(seconds=1),
        )
        sibling = SimulationRun.objects.create(
            task=task, sequence=2, status='running', lease_token_hash='sha256$new',
            lease_agent=agent_b,
            lease_expires_at=timezone.now() + timedelta(minutes=1),
        )
        retry = self.make_task(name='retry')
        retry.source_task = task
        retry.save(update_fields=['source_task'])

        with patch('botend.services.simc_worker.create_rerun', return_value=retry) as rerun:
            self.assertEqual(SimcWorker(monitor=MagicMock()).recover_stale_tasks(), 1)

        task.refresh_from_db()
        retry.refresh_from_db()
        expired.refresh_from_db()
        sibling.refresh_from_db()
        self.assertEqual(task.current_status, 3)
        self.assertEqual(retry.source_task_id, task.pk)
        self.assertEqual(retry.backend_id, self.backend.pk)
        self.assertEqual([expired.status, sibling.status], ['failed', 'failed'])
        self.assertEqual(expired.error_detail, 'Agent 租约过期')
        self.assertIsNotNone(expired.completed_at)
        self.assertIsNone(expired.lease_expires_at)
        self.assertEqual(expired.lease_token_hash, '')
        self.assertEqual(expired.lease_instance_id, '')
        self.assertIsNone(expired.lease_agent_id)
        self.assertIsNone(sibling.lease_agent_id)
        agent_a.refresh_from_db()
        agent_b.refresh_from_db()
        self.assertEqual(agent_a.status, SimcAgent.STATUS_ONLINE)
        self.assertEqual(agent_b.status, SimcAgent.STATUS_ONLINE)
        rerun.assert_called_once_with(task.pk, task.user_id)

    @override_settings(SIMC_WORKER_STALE_SECONDS=900)
    def test_agent_unexpired_lease_and_local_empty_lease_are_not_recovered_early(self):
        from botend.services.simc_worker import SimcWorker

        agent = SimcAgent.objects.create(
            backend=self.backend, host_identifier='healthy-agent', platform='linux64',
        )
        agent_task = self.make_task(status=1, started_at=timezone.now())
        SimulationRun.objects.create(
            task=agent_task, sequence=1, status='running', lease_token_hash='sha256$x',
            lease_agent=agent,
            lease_expires_at=timezone.now() + timedelta(minutes=1),
        )
        local_backend = SimcBackendBinary.objects.create(identifier='local-stale', name='Local')
        local_task = SimcTask.objects.create(
            user_id=1, name='local', simc_profile_id=0, backend=local_backend,
            current_status=1, started_at=timezone.now(),
        )
        SimulationRun.objects.create(task=local_task, sequence=1, status='running')

        self.assertEqual(SimcWorker(monitor=MagicMock()).recover_stale_tasks(), 0)
        self.assertEqual(SimcTask.objects.get(pk=agent_task.pk).current_status, 1)
        self.assertEqual(SimcTask.objects.get(pk=local_task.pk).current_status, 1)

    def test_run_stops_claiming_after_stop_request(self):
        from botend.services.simc_worker import SimcWorker

        worker = SimcWorker(monitor=MagicMock(), poll_interval=0)
        worker.request_stop()
        with patch.object(worker, 'consume_once') as consume:
            worker.run()
        consume.assert_not_called()

    def test_long_loop_maintenance_failures_are_isolated_from_sweep_and_consume(self):
        from botend.services.simc_worker import SimcWorker

        worker = SimcWorker(monitor=MagicMock(), poll_interval=0, maintenance_interval=30)
        with patch.object(worker, 'recover_stale_tasks') as recover, patch.object(
            worker, 'consume_once', side_effect=lambda: worker.request_stop() or False,
        ) as consume, patch(
            'botend.services.simc_worker.simc_benchmark_scheduler.schedule_due_panels',
            side_effect=RuntimeError('scheduler down'),
        ) as schedule, patch(
            'botend.services.simc_worker.simc_benchmark_scheduler.reconcile_pending_executions',
        ) as sweep:
            worker.run()
        recover.assert_called_once_with()
        schedule.assert_called_once_with()
        sweep.assert_called_once_with()
        consume.assert_called_once_with()

    def test_heartbeat_cycle_runs_maintenance_while_task_is_still_claimed(self):
        from botend.services.simc_worker import SimcWorker

        task = self.make_task(status=1, started_at=timezone.now())
        worker = SimcWorker(monitor=MagicMock(), poll_interval=0)
        with patch.object(worker, '_perform_maintenance') as maintenance:
            worker._heartbeat_cycle(task.id, task.started_at)

        maintenance.assert_called_once_with()

    def test_fast_consume_loop_throttles_all_maintenance_including_stale_recovery(self):
        from botend.services.simc_worker import SimcWorker

        worker = SimcWorker(monitor=MagicMock(), poll_interval=0, maintenance_interval=30)
        cycles = iter([True, True, False])

        def consume():
            found = next(cycles)
            if not found:
                worker.request_stop()
            return found

        # Hold the clock within one maintenance interval, independent of the
        # number of reads made by the separately throttled purge loop.
        with patch.object(worker, 'run_scheduled_backend_maintenance') as backend_maintenance, patch('botend.services.simc_worker.process_next_purge') as purge, patch('botend.services.simc_worker.time.monotonic', return_value=0), patch.object(
            worker, 'recover_stale_tasks', side_effect=RuntimeError('recovery failed'),
        ) as recover, patch.object(worker, 'consume_once', side_effect=consume) as consume_mock, patch(
            'botend.services.simc_worker.simc_benchmark_scheduler.schedule_due_panels',
            side_effect=RuntimeError('scheduler failed'),
        ) as schedule, patch(
            'botend.services.simc_worker.simc_benchmark_scheduler.reconcile_pending_executions',
            side_effect=RuntimeError('sweep failed'),
        ) as sweep:
            worker.run()
        recover.assert_called_once_with()
        schedule.assert_called_once_with()
        sweep.assert_called_once_with()
        self.assertEqual(consume_mock.call_count, 3)
        backend_maintenance.assert_called_once_with()
        purge.assert_called_once_with()

    def test_consume_terminal_task_targets_reconcile_without_changing_result_on_failure(self):
        from botend.services.simc_worker import SimcWorker

        task = self.make_task()
        monitor = MagicMock()
        monitor.process_simc_task.return_value = True
        worker = SimcWorker(monitor=monitor, poll_interval=0)
        with patch(
            'botend.services.simc_worker.simc_benchmark_scheduler.reconcile_execution_for_task',
            side_effect=RuntimeError('projection failed'),
        ) as reconcile:
            self.assertTrue(worker.consume_once())
        task.refresh_from_db()
        self.assertEqual(task.current_status, 2)
        reconcile.assert_called_once_with(task.id)

    @override_settings(SIMC_WORKER_STALE_SECONDS=60, SIMC_WORKER_MAX_ATTEMPTS=2)
    def test_benchmark_stale_retry_atomically_rebinds_case_authority(self):
        from botend.services.simc_worker import SimcWorker

        stale_at = timezone.now() - timedelta(minutes=5)
        old = self.make_task(status=1, started_at=stale_at)
        old.mode = 'comparison'
        old.mode_params = {'initial_candidates': [{
            'candidate_key': 'baseline', 'candidate_label': 'Baseline',
            'candidate_params': {'candidate_type': 'base', 'is_base': True},
        }]}
        old.save(update_fields=['mode', 'mode_params'])
        SimcTask.objects.filter(pk=old.pk).update(modified_time=stale_at)
        panel = SimcBenchmarkPanel.objects.create(
            name='stale', slug='stale', created_by_id=old.user_id,
        )
        execution = SimcBenchmarkExecution.objects.create(
            panel=panel, config_hash='0' * 64,
        )
        case = SimcBenchmarkCase.objects.create(
            execution=execution, task=old,
            spec_key='s', scenario_key='c', profile_key='p',
            spec_label='s', scenario_label='c', profile_label='p',
            coordinate_hash='1' * 64,
        )
        retry = self.make_task(name='retry')
        retry.mode = 'comparison'
        retry.source_task = old
        retry.save(update_fields=['mode', 'source_task'])

        worker = SimcWorker(monitor=MagicMock(), poll_interval=0)
        with patch('botend.services.simc_worker.create_rerun', return_value=retry):
            self.assertEqual(worker.recover_stale_tasks(), 1)
        old.refresh_from_db()
        case.refresh_from_db()
        self.assertEqual(old.current_status, 3)
        self.assertEqual(case.task_id, retry.id)
        self.assertEqual(retry.source_task_id, old.id)
        self.assertEqual(list(retry.simulation_runs.values_list(
            'candidate_key', 'status',
        )), [('baseline', 'pending')])

    def test_worker_and_monitor_fail_only_the_current_claim(self):
        from botend.services.simc_worker import SimcWorker

        now = timezone.now()
        for worker, stale in ((True, True), (False, True), (True, False), (False, False)):
            with self.subTest(worker=worker, stale=stale):
                task = self.make_task(status=1, started_at=now)
                run = SimulationRun.objects.create(task=task, status='running')
                claim = now - timedelta(seconds=1) if stale else now
                if worker:
                    SimcWorker(monitor=MagicMock())._mark_unexpected_failure(task, RuntimeError(), claim)
                else:
                    monitor = SimcMonitor(None, None)
                    monitor._active_claim_task_id = task.pk
                    monitor._active_claim_started_at = claim
                    monitor.mark_task_failed(task, '执行错误')
                task.refresh_from_db()
                run.refresh_from_db()
                self.assertEqual((task.current_status, run.status), (1, 'running') if stale else (3, 'failed'))
                self.assertEqual(run.completed_at, task.completed_at)

    def test_invalid_sweep_closes_appended_candidate(self):
        task = self.make_task()
        task.mode = 'attribute_sweep'
        task.save(update_fields=['mode'])
        SimulationRun.objects.create(task=task, status='completed')

        def invalid(*args, **kwargs):
            SimulationRun.objects.create(task=task, sequence=2)
            raise ValueError('轮次异常')

        with patch('botend.controller.plugins.simc.SimcMonitor.advance_attribute_search', side_effect=invalid):
            self.assertFalse(SimcMonitor(None, None).process_reference_task(task))
        task.refresh_from_db()
        self.assertEqual(task.current_status, 3)
        self.assertEqual(list(task.simulation_runs.order_by('sequence').values_list('status', flat=True)),
                         ['completed', 'failed'])

    def repair(self, *args):
        output = StringIO()
        call_command('repair_simc_zombie_runs', '--json', *args, stdout=output)
        return json.loads(output.getvalue())

    def test_zombie_repair_is_bounded_and_preserves_evidence_and_live_leases(self):
        now = timezone.now()
        old = now - timedelta(days=5)
        failed, cancelled = self.make_task(status=3), self.make_task(status=5)
        SimcTask.objects.filter(pk=failed.pk).update(completed_at=old, mode_params={'frozen': 42})
        agents = [SimcAgent.objects.create(backend=self.backend, host_identifier=f'node-{i}', platform='linux64',
                                          status=SimcAgent.STATUS_BUSY, last_seen_at=now) for i in range(2)]
        first = SimulationRun.objects.create(
            task=failed, status='running', lease_agent=agents[0], lease_instance_id='instance',
            lease_token_hash='old', lease_expires_at=old, lease_heartbeat_at=old, candidate_params={'a': 1},
            resource_manifest={'b': 2}, result_summary={'equipment_effect_validation': {'value': 3}})
        second = SimulationRun.objects.create(task=cancelled, lease_agent=agents[1])
        third = SimulationRun.objects.create(task=failed, sequence=2, error_detail='原错误', completed_at=old)
        SimulationRun.objects.create(task=failed, sequence=3, status='running', lease_agent=agents[1],
                                     lease_expires_at=now + timedelta(hours=1))
        for status in (0, 1, 2, 4):
            SimulationRun.objects.create(task=self.make_task(status=status), status='running')
        all_tasks = list(SimcTask.objects.order_by('id').values())
        protected = SimulationRun.objects.exclude(pk__in=[first.pk, second.pk, third.pk]).order_by('pk')
        before = list(protected.values())
        with CaptureQueriesContext(connection) as queries:
            preview = self.repair('--batch-size', '1', '--max-batches', '2')
        self.assertTrue(all(q['sql'].startswith('SELECT') for q in queries))
        self.assertEqual((preview['scanned'], preview['repaired'], preview['has_more'], preview['next_cursor']),
                         (2, 0, True, second.pk))
        self.assertEqual(preview['by_task_status'], {'3': 1, '5': 1})
        self.assertEqual(preview['by_run_status'], {'pending': 1, 'running': 1})
        done = self.repair('--apply', '--batch-size', '1', '--max-batches', '2')
        self.assertEqual(done['repaired'], 2)
        self.assertEqual(self.repair('--apply', '--after', str(done['next_cursor']))['repaired'], 1)
        self.assertEqual(self.repair('--apply')['repaired'], 0)
        self.assertEqual(self.repair()['scanned'], 0)
        for obj in (first, second, third, *agents):
            obj.refresh_from_db()
        self.assertEqual((first.status, first.completed_at, first.error_detail),
                         ('failed', old, '父任务已失败（僵尸 Run 修复）'))
        self.assertEqual((first.lease_agent_id, first.lease_instance_id, first.lease_token_hash,
                          first.lease_expires_at, first.lease_heartbeat_at), (None, '', '', None, None))
        self.assertEqual((first.candidate_params, first.resource_manifest, first.result_summary),
                         ({'a': 1}, {'b': 2}, {'equipment_effect_validation': {'value': 3}}))
        self.assertEqual((second.status, second.error_detail), ('cancelled', '父任务已取消（僵尸 Run 修复）'))
        self.assertEqual((third.completed_at, third.error_detail), (old, '原错误'))
        self.assertEqual([a.status for a in agents], [SimcAgent.STATUS_ONLINE, SimcAgent.STATUS_BUSY])
        self.assertEqual(list(protected.values()), before)
        self.assertEqual(list(SimcTask.objects.order_by('id').values()), all_tasks)

    def test_zombie_repair_rechecks_under_locks_and_rejects_invalid_bounds(self):
        tasks = [self.make_task(status=3) for _ in range(3)]
        runs = [SimulationRun.objects.create(task=task) for task in tasks]
        lock = QuerySet.select_for_update
        order = []

        def concurrent(query, **kwargs):
            order.append(query.model)
            if query.model is SimcTask:
                SimcTask.objects.filter(pk=tasks[0].pk).update(current_status=1)
                SimulationRun.objects.filter(pk=runs[1].pk).update(status='completed')
                SimulationRun.objects.filter(pk=runs[2].pk).update(lease_expires_at=timezone.now() + timedelta(hours=1))
            return lock(query, **kwargs)

        with patch.object(QuerySet, 'select_for_update', concurrent):
            result = self.repair('--apply')
        self.assertEqual(order, [SimcTask, SimulationRun])
        self.assertEqual((result['skipped'], result['repaired']), (3, 0))
        for arg, value in (('--after', '-1'), ('--batch-size', '0'), ('--batch-size', '2001'),
                           ('--max-batches', '0'), ('--max-batches', '5001')):
            with self.assertRaises(CommandError):
                self.repair(arg, value)

    def test_management_command_runs_worker_once(self):
        worker = MagicMock()
        stdout = StringIO()
        with patch('botend.management.commands.simc_worker.SimcWorker', return_value=worker):
            call_command('simc_worker', '--once', stdout=stdout)
        worker.recover_stale_tasks.assert_called_once_with()
        worker.consume_once.assert_called_once_with()
        worker.run.assert_not_called()

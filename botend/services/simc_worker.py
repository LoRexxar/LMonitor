import signal
import threading
import random
import time
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.management import call_command
from django.db import close_old_connections, transaction
from django.db.models import Case, IntegerField, Q, Value, When
from django.utils import timezone

from botend.controller.plugins.simc.SimcMonitor import SimcMonitor
from botend.models import (
    SimcAgent, SimcBackendBinary, SimcBenchmarkCase, SimcBenchmarkExecution,
    SimcBenchmarkPanel, SimcBenchmarkResult, SimcTask, SimulationRun,
)
from botend.services import simc_benchmark_scheduler
from botend.services.simc_task_service import terminalize_runs_for_failed_task
from botend.services.simc_benchmark_execution import (
    _copy_failed_runs_for_retry, _expected_candidate_keys,
)
from botend.services.simc_benchmark_purge import process_next_purge
from botend.services.task_rerun import create_rerun, TaskRerunError
from utils.log import logger


class SimcWorker:
    """持久化 SimC 队列的单进程消费者。"""

    def __init__(self, monitor=None, poll_interval=None, maintenance_interval=None):
        self.monitor = monitor or SimcMonitor(None, None)
        self.poll_interval = float(
            poll_interval if poll_interval is not None
            else getattr(settings, 'SIMC_WORKER_POLL_INTERVAL', 5)
        )
        self.stale_seconds = int(getattr(settings, 'SIMC_WORKER_STALE_SECONDS', 900) or 900)
        self.max_attempts = int(getattr(settings, 'SIMC_WORKER_MAX_ATTEMPTS', 3) or 3)
        self.attribute_search_agent_grace_seconds = max(0.0, float(getattr(
            settings, 'SIMC_ATTRIBUTE_SEARCH_AGENT_GRACE_SECONDS', 30,
        )))
        self.maintenance_interval = float(
            maintenance_interval if maintenance_interval is not None
            else getattr(settings, 'SIMC_WORKER_MAINTENANCE_INTERVAL', 30)
        )
        self._stop = threading.Event()
        self._consume_failed = False

    def request_stop(self, *_args):
        self._stop.set()

    def recover_stale_tasks(self):
        """Fail stale Tasks and retry by copying the frozen Task request."""
        now = timezone.now()
        threshold = now - timedelta(seconds=self.stale_seconds)
        # 专用进程在投递与领取之间失联时，普通 Worker 仅收尾，不接管执行。
        from .simc_sequence import ready
        if not ready():
            SimcTask.objects.filter(
                is_active=True, current_status=0, execution_owner=SimcTask.EXECUTION_OWNER_LOCAL,
                modified_time__lt=threshold, mode_params__has_key='sequence_sha',
            ).update(current_status=3, completed_at=now, modified_time=now,
                     error_detail='专用引擎未及时领取，请确认已就绪后重试')
        recovered = 0
        task_ids = list(SimcTask.objects.filter(
            is_active=True, current_status=1,
        ).filter(
            Q(modified_time__lt=threshold) | Q(
                simulation_runs__status='running',
                simulation_runs__lease_agent__isnull=False,
                simulation_runs__lease_expires_at__lte=now,
            )
        ).values_list('id', flat=True).distinct())
        for task_id in task_ids:
            is_benchmark = False
            try:
                with transaction.atomic():
                    # Share the projection/cancellation fence BEFORE taking Task
                    # locks. Otherwise a stale Task snapshot can be published after
                    # rebind, or Case -> Task cancellation can deadlock with recovery.
                    authority = SimcBenchmarkCase.objects.filter(task_id=task_id).values(
                        'pk', 'execution_id', 'execution__panel_id',
                    ).first()
                    benchmark_case = None
                    is_benchmark = authority is not None
                    if authority is not None:
                        SimcBenchmarkPanel.objects.select_for_update().get(
                            pk=authority['execution__panel_id'],
                        )
                        execution = SimcBenchmarkExecution.objects.select_for_update().defer(
                            'config_snapshot',
                        ).get(
                            pk=authority['execution_id'],
                        )
                        benchmark_case = SimcBenchmarkCase.objects.select_for_update().filter(
                            pk=authority['pk'], task_id=task_id,
                            execution_id=execution.pk,
                        ).first()
                        if benchmark_case is None or execution.completed_at is not None:
                            continue
                    task = SimcTask.objects.select_for_update().select_related('backend').filter(
                        id=task_id, is_active=True, current_status=1,
                    ).first()
                    if task is None:
                        continue
                    # Global control-plane lock order is Task -> Run -> Agent.
                    # Fence every sibling lease. Benchmark retries own only
                    # unfinished work; ordinary Tasks still replay the full request.
                    task_runs = list(SimulationRun.objects.select_for_update().filter(
                        task=task,
                    ).order_by('id'))
                    expired_agent_lease = any(
                        run.status == 'running' and run.lease_agent_id is not None
                        and run.lease_expires_at is not None and run.lease_expires_at <= now
                        for run in task_runs
                    )
                    if task.modified_time >= threshold and not expired_agent_lease:
                        continue

                    if benchmark_case is not None:
                        expected = _expected_candidate_keys(task)
                        ordered_runs = sorted(task_runs, key=lambda run: (run.sequence, run.pk))
                        if (expected and [run.candidate_key for run in ordered_runs] == expected
                                and all(run.status == 'completed' for run in ordered_runs)):
                            # No executable retry work. Let the normal reconciler
                            # validate DPS/pairs and publish the actual terminal Case;
                            # completed alone is not a publication seal.
                            task.current_status = 2
                            task.completed_at = now
                            task.error_detail = ''
                            task.save(update_fields=[
                                'current_status', 'completed_at', 'error_detail', 'modified_time',
                            ])
                            recovered += 1
                            continue

                    attempts = 1
                    ancestor_id = task.source_task_id
                    seen = {task.id}
                    while ancestor_id and attempts < self.max_attempts:
                        if ancestor_id in seen:
                            # Corrupt ancestry must not grant a fresh retry budget.
                            attempts = self.max_attempts
                            break
                        seen.add(ancestor_id)
                        ancestor = SimcTask.objects.filter(id=ancestor_id).values_list(
                            'current_status', 'source_task_id',
                        ).first()
                        # Benchmark supplements also link successful Tasks for
                        # result provenance. Success ends the previous attempt
                        # series; neither it nor older history consumes retries.
                        if ancestor is None or ancestor[0] == 2:
                            break
                        attempts += 1
                        ancestor_id = ancestor[1]

                    task.current_status = 3
                    task.completed_at = now
                    if attempts >= self.max_attempts:
                        task.error_detail = f'Worker 重试次数上限（{self.max_attempts}）'
                    elif expired_agent_lease:
                        task.error_detail = 'Agent 租约过期，执行已中断；已复制 Task 重试'
                    else:
                        task.error_detail = 'Worker 心跳超时，执行已中断；已复制 Task 重试'
                    task.save(update_fields=[
                        'current_status', 'error_detail', 'completed_at', 'modified_time',
                    ])

                    if expired_agent_lease:
                        affected_agent_ids = sorted({
                            run.lease_agent_id for run in task_runs if run.lease_agent_id
                        })
                        agents = list(SimcAgent.objects.select_for_update().filter(
                            pk__in=affected_agent_ids,
                        ).order_by('pk'))
                        SimulationRun.objects.filter(task=task, status='running').update(
                            status='failed', completed_at=now,
                            error_detail='Agent 租约过期', lease_token_hash='',
                            lease_expires_at=None, lease_heartbeat_at=None,
                            lease_instance_id='', lease_agent=None,
                        )
                        SimulationRun.objects.filter(task=task, status='pending').update(
                            status='failed', completed_at=now,
                            error_detail='Agent 同级租约已失效',
                        )
                        # Recovery fences every prior holder, including a sibling
                        # that may already be terminal, before publishing the retry.
                        SimulationRun.objects.filter(task=task).update(
                            lease_token_hash='', lease_expires_at=None,
                            lease_heartbeat_at=None, lease_instance_id='', lease_agent=None,
                        )
                        online_cutoff = now - timedelta(seconds=max(
                            1, int(getattr(settings, 'SIMC_AGENT_ONLINE_TIMEOUT_SECONDS', 90)),
                        ))
                        for agent in agents:
                            has_other_lease = SimulationRun.objects.filter(
                                lease_agent=agent, status='running', lease_expires_at__gt=now,
                            ).exists()
                            if not has_other_lease and agent.status == agent.STATUS_BUSY:
                                agent.status = (agent.STATUS_ONLINE if agent.last_seen_at
                                                and agent.last_seen_at >= online_cutoff
                                                else agent.STATUS_DEGRADED)
                                agent.save(update_fields=['status', 'updated_at'])
                    else:
                        terminalize_runs_for_failed_task(task.pk, reason=task.error_detail, completed_at=now)

                    if attempts < self.max_attempts:
                        try:
                            new_task = create_rerun(task.id, task.user_id)
                            if benchmark_case is not None:
                                _copy_failed_runs_for_retry(task, new_task)
                                retry_keys = _expected_candidate_keys(new_task)
                                rebound = SimcBenchmarkCase.objects.filter(
                                    pk=benchmark_case.pk, task_id=task.id,
                                ).update(
                                    task_id=new_task.id,
                                    status=SimcBenchmarkExecution.STATUS_PENDING,
                                    error_detail='',
                                )
                                if rebound != 1:
                                    raise RuntimeError(
                                        'benchmark Case authority changed during stale retry'
                                    )
                                # Invalidate only newly owned keys. Unretried
                                # successful projections remain visible atomically;
                                # source Task/Run/Artifact history stays immutable.
                                SimcBenchmarkResult.objects.filter(
                                    case_id=benchmark_case.pk, candidate_key__in=retry_keys,
                                ).delete()
                                from botend.services.simc_benchmark_result_snapshot import invalidate_result_snapshot
                                invalidate_result_snapshot(benchmark_case.execution.panel_id, [{
                                    'spec_key': benchmark_case.spec_key,
                                    'profile_key': benchmark_case.profile_key,
                                    'scenario_key': benchmark_case.scenario_key,
                                }])
                        except TaskRerunError as exc:
                            task.error_detail = f'Worker 心跳超时，Task 重试复制失败: {exc}'
                            task.save(update_fields=['error_detail', 'modified_time'])
                    recovered += 1
            except Exception:
                # A failed benchmark rebind rolls back stale marking and Task creation,
                # so no retry can be orphaned from its Execution. Preserve historical
                # propagation for unrelated Tasks.
                if not is_benchmark:
                    raise
                logger.exception('[SimC Worker] stale task %s recovery failed', task_id)
        return recovered

    @transaction.atomic
    def _mark_unexpected_failure(self, task, exc, claimed_at):
        now = timezone.now()
        reason = 'Unexpected worker error.'
        updated = SimcTask.objects.filter(
            pk=task.pk,
            current_status=1,
            started_at=claimed_at,
        ).update(
            current_status=3,
            error_detail=reason,
            completed_at=now,
            modified_time=now,
        )
        if updated == 1:
            terminalize_runs_for_failed_task(task.pk, reason=reason, completed_at=now)

    def _perform_maintenance(self):
        """Run isolated queue maintenance from idle and long-running task paths."""
        try:
            self.run_scheduled_backend_maintenance()
        except Exception:
            logger.exception('[SimC Worker] scheduled backend maintenance failed')
        try:
            self.recover_stale_tasks()
        except Exception:
            logger.exception('[SimC Worker] stale task recovery failed')
        try:
            simc_benchmark_scheduler.schedule_due_panels()
        except Exception:
            logger.exception('[SimC Worker] benchmark scheduler failed')
        try:
            simc_benchmark_scheduler.reconcile_pending_executions()
        except Exception:
            logger.exception('[SimC Worker] benchmark reconcile sweep failed')
        try:
            from botend.services.simc_reference_simulations import maintain_simulations
            maintain_simulations()
        except Exception:
            logger.exception('[SimC Worker] 公开配置模拟维护失败')
        try:
            from botend.services.simc_benchmark_result_snapshot import start_result_snapshot_refresh
            start_result_snapshot_refresh()
        except Exception:
            logger.exception('[SimC Worker] benchmark snapshot dispatch failed')

    def run_scheduled_backend_maintenance(self):
        """Run the local backend updater once per Shanghai maintenance window."""
        now = timezone.now()
        local_now = now.astimezone(ZoneInfo('Asia/Shanghai'))
        with transaction.atomic():
            backend = SimcBackendBinary.objects.select_for_update().filter(
                identifier='production', is_active=True,
                auto_update=True, maintenance_enabled=True,
                is_updating=False,
            ).first()
            if backend is None:
                return False
            try:
                hour, minute = map(int, str(backend.maintenance_daily_time).split(':', 1))
            except (TypeError, ValueError):
                logger.error('[SimC Worker] invalid backend maintenance time: %r', backend.maintenance_daily_time)
                return False
            window_start = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if local_now < window_start:
                window_start -= timedelta(days=1)
            window_end = window_start + timedelta(minutes=int(backend.maintenance_window_minutes or 0))
            if not window_start <= local_now < window_end:
                return False
            if backend.last_checked_at and backend.last_checked_at.astimezone(
                ZoneInfo('Asia/Shanghai')
            ) >= window_start:
                return False
            if SimcTask.objects.filter(
                current_status=1,
                execution_owner=SimcTask.EXECUTION_OWNER_LOCAL,
            ).exists():
                return False
            from .simc_5ed import in_flight
            if in_flight(backend):
                return False
            backend.update_status = '定时维护已触发'
            backend.save(update_fields=['update_status'])

        call_command('update_simc_binary')
        return True

    def _heartbeat_cycle(self, task_id, claimed_at):
        """Refresh the active lease and keep maintenance alive while SimC blocks."""
        SimcTask.objects.filter(
            pk=task_id,
            current_status=1,
            started_at=claimed_at,
        ).update(modified_time=timezone.now())
        self._perform_maintenance()

    heartbeat_ceiling = 30.0

    def _start_heartbeat(self, task_id, claimed_at):
        """Refresh the task lease while one long SimC subprocess is blocking."""
        stopped = threading.Event()
        interval = max(1.0, min(float(self.stale_seconds) / 3.0, self.heartbeat_ceiling))

        def beat():
            while not stopped.wait(interval):
                close_old_connections()
                try:
                    self._heartbeat_cycle(task_id, claimed_at)
                except Exception:
                    logger.exception('[SimC Worker] task %s heartbeat failed', task_id)
                finally:
                    close_old_connections()

        thread = threading.Thread(target=beat, name=f'simc-heartbeat-{task_id}', daemon=True)
        thread.start()
        return stopped, thread

    def consume_once(self):
        """只领取一个 pending Task；返回是否发现任务。"""
        close_old_connections()
        claimed_at = None
        task = None
        claimed = 0
        self._consume_failed = False
        try:
            if SimcBackendBinary.objects.filter(identifier='production', local_worker_enabled=False).exists():
                return False
            with transaction.atomic():
                # The Worker process may be running independently of SimcMonitor.scan().
                # Recheck the persisted admission switch inside the same claim transaction
                # so a disabled local Worker cannot claim newly pending/retried Tasks.
                local_backend = SimcBackendBinary.objects.select_for_update().filter(
                    identifier='production',
                ).only('local_worker_enabled').first()
                if local_backend is not None and not local_backend.local_worker_enabled:
                    return False
                attribute_search_local_cutoff = timezone.now() - timedelta(
                    seconds=self.attribute_search_agent_grace_seconds,
                )
                task = SimcTask.objects.select_for_update().filter(
                    is_active=True, current_status=0,
                    execution_owner__in=(SimcTask.EXECUTION_OWNER_UNASSIGNED,
                                         SimcTask.EXECUTION_OWNER_LOCAL),
                ).exclude(mode_params__has_key='sequence_sha').filter(
                    ~Q(mode='attribute_sweep')
                    | Q(create_time__lte=attribute_search_local_cutoff),
                ).annotate(
                    is_benchmark=Case(
                        When(benchmark_case__isnull=True, then=Value(0)),
                        default=Value(1), output_field=IntegerField(),
                    ),
                ).order_by('-queue_priority', 'is_benchmark', 'create_time', 'id').first()
                if task is None:
                    return False
                claimed_at = timezone.now()
                task.current_status = 1
                task.execution_owner = SimcTask.EXECUTION_OWNER_LOCAL
                task.started_at = claimed_at
                task.completed_at = None
                task.modified_time = claimed_at
                task.save(update_fields=[
                    'current_status', 'execution_owner', 'started_at',
                    'completed_at', 'modified_time',
                ])
                claimed = 1
            heartbeat_stop, heartbeat_thread = self._start_heartbeat(task.id, claimed_at)
            try:
                result = self.monitor.process_simc_task(task, already_claimed=True)
            finally:
                heartbeat_stop.set()
                heartbeat_thread.join(timeout=2)
            # 测试替身或旧实现若只返回成功，不应让队列永久停在 running。
            if result:
                SimcTask.objects.filter(
                    pk=task.pk,
                    current_status=1,
                    started_at=claimed_at,
                ).update(
                    current_status=2,
                    completed_at=timezone.now(),
                    modified_time=timezone.now(),
                )
        except Exception as exc:
            self._consume_failed = True
            logger.exception('[SimC Worker] task %s failed', task.id if task else 'selection')
            if task is not None:
                self._mark_unexpected_failure(task, exc, claimed_at)
        if claimed == 1:
            try:
                simc_benchmark_scheduler.reconcile_execution_for_task(task.id)
            except Exception:
                # Reconciliation is projection/metadata maintenance and can never
                # alter the already committed Task result.
                logger.exception('[SimC Worker] task %s benchmark reconcile failed', task.id)
        return bool(claimed) and not self._consume_failed

    def run(self):
        failures = 0
        next_maintenance = time.monotonic()
        next_purge = time.monotonic()
        while not self._stop.is_set():
            current = time.monotonic()
            if current >= next_maintenance:
                self._perform_maintenance()
                next_maintenance = current + max(self.maintenance_interval, 0)
            if current >= next_purge:
                try:
                    process_next_purge()
                except Exception:
                    logger.exception('[SimC Worker] benchmark panel purge failed')
                next_purge = time.monotonic() + max(self.maintenance_interval, 1)
            try:
                consumed = self.consume_once()
            except Exception:
                logger.exception('[SimC Worker] consume loop error')
                self._consume_failed = True
                consumed = False
            if self._consume_failed:
                delay = max(1, self.poll_interval) * 2 ** failures
                failures = min(failures + 1, 6)
                self._stop.wait(min(30, delay * random.uniform(1, 1.2)))
            else:
                failures = 0
                if not consumed:
                    self._stop.wait(max(0.1, self.poll_interval))

#!/usr/bin/env python
# encoding: utf-8


import os
import json
from datetime import datetime, timezone as datetime_timezone
import threading
import time
import traceback
from contextlib import nullcontext
from uuid import uuid4
from django.core.exceptions import ImproperlyConfigured
from django.db.utils import OperationalError
from django.db import close_old_connections, connections
from django.conf import settings as django_settings
from utils.LReq import LReq
from utils.log import logger
from core.threadingpool import ThreadPool

from botend.alerting import upsert_system_alert
from botend.backend_lifecycle import BackendLifecycle
from botend.models import MonitorTask, MonitorWebhook
from botend.monitor_env import filter_runnable_tasks
from botend.plugin_sync import (
    MONITOR_WORKER_COUNT,
    NIGHT_LANE_TASKS,
    MONITOR_TASK_LEASE_SECONDS,
    claim_next_monitor_task,
    complete_monitor_task_lease,
    release_monitor_task_lease,
    renew_monitor_task_lease,
    sync_monitortasks_from_plugin_list,
)
from LMonitor.config import Monitor_Type_BaseObject_List

THREAD_LIMIT_NUM = int(getattr(django_settings, 'THREAD_LIMIT_NUM', 10))
MONITOR_TASK_LEASE_HEARTBEAT_SECONDS = int(
    getattr(django_settings, 'MONITOR_TASK_LEASE_HEARTBEAT_SECONDS', 60)
)
if not 0 < MONITOR_TASK_LEASE_HEARTBEAT_SECONDS < MONITOR_TASK_LEASE_SECONDS:
    raise ImproperlyConfigured(
        'monitor task lease settings require '
        'MONITOR_TASK_LEASE_SECONDS > MONITOR_TASK_LEASE_HEARTBEAT_SECONDS > 0'
    )


class _MonitorTaskLeaseHeartbeat:
    """Renew one execution lease without sharing the scan thread's DB connection."""

    def __init__(self, task_id, lease_owner):
        self.task_id = int(task_id)
        self.lease_owner = str(lease_owner)
        self._stop_event = threading.Event()
        self.lease_lost = threading.Event()
        self._started = False
        self._thread = threading.Thread(
            target=self._run,
            name='monitor-lease-{}'.format(self.task_id),
            daemon=True,
        )

    def start(self):
        self._thread.start()
        self._started = True

    def stop(self):
        self._stop_event.set()
        if self._started:
            self._thread.join(timeout=5)
            if self._thread.is_alive():
                self.lease_lost.set()
                logger.error(
                    '[MonitorTask Lease] heartbeat thread did not stop task_id={}'.format(
                        self.task_id,
                    )
                )

    def _run(self):
        close_old_connections()
        last_successful_renewal = time.monotonic()
        try:
            while not self._stop_event.wait(MONITOR_TASK_LEASE_HEARTBEAT_SECONDS):
                try:
                    renewed = renew_monitor_task_lease(
                        self.task_id,
                        self.lease_owner,
                    )
                except Exception:
                    logger.warning(
                        '[MonitorTask Lease] heartbeat error task_id={}, {}'.format(
                            self.task_id,
                            traceback.format_exc(),
                        )
                    )
                    close_old_connections()
                    if time.monotonic() - last_successful_renewal >= MONITOR_TASK_LEASE_SECONDS:
                        self.lease_lost.set()
                        logger.error(
                            '[MonitorTask Lease] heartbeat unavailable past TTL '
                            'task_id={}, owner={}'.format(self.task_id, self.lease_owner)
                        )
                        return
                    continue

                if not renewed:
                    self.lease_lost.set()
                    logger.error(
                        '[MonitorTask Lease] ownership lost task_id={}, owner={}'.format(
                            self.task_id,
                            self.lease_owner,
                        )
                    )
                    return
                last_successful_renewal = time.monotonic()
        finally:
            connections.close_all()


def _truncate_text(value, limit=20000):
    text = str(value or '')
    if len(text) <= limit:
        return text
    return text[:limit] + '\n...(truncated)'


def _record_monitor_task_alert(task, exc=None, error_message=''):
    try:
        if exc is not None:
            error_type = exc.__class__.__name__
            message = str(exc)
            detail = traceback.format_exc()
        else:
            error_type = 'MonitorFailed'
            message = error_message or 'scan returned False'
            detail = ''

        content = '\n'.join([
            'task_name: {}'.format(getattr(task, 'name', '')),
            'task_type: {}'.format(getattr(task, 'type', '')),
            'target: {}'.format(getattr(task, 'target', '') or ''),
            'flag: {}'.format(getattr(task, 'flag', '') or ''),
            'error_type: {}'.format(error_type),
            'error_message: {}'.format(message),
            'traceback:',
            detail,
        ])
        upsert_system_alert(
            category='MONITOR_TASK_FAILED',
            subject=getattr(task, 'name', '') or str(getattr(task, 'id', '')),
            level=3,
            title='Monitor 执行失败：{}'.format(getattr(task, 'name', '')),
            content=_truncate_text(content, 20000),
        )
    except Exception:
        logger.warning('[Scan] failed to record monitor task alert, {}'.format(traceback.format_exc()))


def _release_monitor_task_lease_safely(task_id, lease_owner, *, log_rejection=True):
    try:
        released = release_monitor_task_lease(task_id, lease_owner)
        if not released and log_rejection:
            logger.error(
                '[MonitorTask Lease] release rejected task_id={}, owner={}'.format(
                    task_id,
                    lease_owner,
                )
            )
        return released
    except Exception:
        logger.warning(
            '[MonitorTask Lease] release error task_id={}, {}'.format(
                task_id,
                traceback.format_exc(),
            )
        )
        close_old_connections()
        return False


class LMonitorCoreBackend:
    """
    monitor 守护线程
    """
    def __init__(self, *, lifecycle=None):
        self.lifecycle = lifecycle or BackendLifecycle()
        self._workers = []
        self.threadpool = ThreadPool()
        # All MonitorTask execution uses these same three workers.
        self.threadpool.max_thread_num = MONITOR_WORKER_COUNT
        try:
            self._run()
        finally:
            # Join isolated daemons and maintenance too, after lease cleanup.
            self.lifecycle.drain_threads(self._workers + self.threadpool.alive_thread_list)

    def _run(self):
        if getattr(django_settings, 'MONITOR_TASK_AUTO_SYNC_PLUGINS', True):
            try:
                sync_monitortasks_from_plugin_list(
                    Monitor_Type_BaseObject_List,
                    default_is_active=False,
                    default_target="",
                    skip_indexes={0},
                )
            except Exception:
                logger.warning('[MonitorTask Sync] error, {}'.format(traceback.format_exc()))

        MonitorTasks = filter_runnable_tasks(MonitorTask.objects.filter(is_active=1)).count()
        left_tasks = MonitorTasks

        logger.info("[LMonitor Main] Monitor Backend Start...now {} targets in monitor.".format(left_tasks))

        # No plugin-specific MonitorTask workers; maintenance below is separate.
        from botend.services.gear_catalog_snapshot import start_catalog_snapshot_worker
        self._workers.append(start_catalog_snapshot_worker(lifecycle=self.lifecycle))
        from botend.services.gear_assistant_jobs import start_worker as start_gear_assistant_worker
        self._workers.append(start_gear_assistant_worker(lifecycle=self.lifecycle))
        from botend.services.journal_loot_snapshot import start_journal_loot_snapshot_worker
        self._workers.append(start_journal_loot_snapshot_worker(lifecycle=self.lifecycle))
        from botend.services.news_snapshot import start_news_snapshot_worker
        self._workers.append(start_news_snapshot_worker(lifecycle=self.lifecycle))
        from botend.services.article_presentation import start_article_presentation_worker
        self._workers.append(start_article_presentation_worker(lifecycle=self.lifecycle))
        from botend.services.class_guide_snapshot import start_guide_snapshot_worker
        self._workers.append(start_guide_snapshot_worker(lifecycle=self.lifecycle))
        from botend.services.journal_snapshot import start_journal_snapshot_worker
        self._workers.append(start_journal_snapshot_worker(lifecycle=self.lifecycle))
        from botend.services.snapshot_cache_maintenance import start_snapshot_cache_maintenance_worker
        maintenance = start_snapshot_cache_maintenance_worker(lifecycle=self.lifecycle)
        if maintenance is not None:
            self._workers.append(maintenance)

        # 获取线程池然后分发信息对象
        # 当有空闲线程时才继续
        i = 0

        while not self.lifecycle.retiring:
            while not self.lifecycle.retiring and self.threadpool.get_free_num():

                if i > THREAD_LIMIT_NUM:
                    if not self.threadpool.alive_thread_list:
                        logger.error("[LMonitor Core] 线程创建次数超限且无存活采集线程，请求轮换")
                        self.lifecycle.request_retirement()
                        return
                    logger.warning("[LMonitor Core] More than {} thread init. stop new Thread.".format(THREAD_LIMIT_NUM))
                    self.lifecycle.wait(10)
                    break

                else:
                    i += 1
                    botcore = LMonitorCore(self.lifecycle)
                    logger.info("[LMonitor Core] New Thread {} for LMonitor Core.".format(i))

                    self.threadpool.new(botcore.scan)
                    self.lifecycle.wait(2)

            # self.threadpool.wait_all_thread()
            self.lifecycle.wait(10)


class LMonitorCore:
    """
    bot 主线程
    """

    def __init__(self, lifecycle=None):
        self.lifecycle = lifecycle

    def _wait(self, seconds):
        if self.lifecycle is not None:
            self.lifecycle.wait(seconds)
        else:
            time.sleep(seconds)

    def _execute_claimed_task(self, now_task, lease_owner):
        # Return values describe scan(), not completeness of the business data.
        started_at = datetime.now(datetime_timezone.utc).isoformat()
        started_clock = time.monotonic()
        scan_outcome = 'setup_failure'
        scan_error_type = None
        error_type = None
        lease_outcome = 'not_attempted'
        cleanup_errors = []
        release_result = None

        def log_execution(event, **fields):
            # Observability must never change task results or mask an exception.
            try:
                logger.info('[MonitorTask Execution] ' + json.dumps({
                    'event': event, 'task_id': now_task.id,
                    'task_name': now_task.name, 'started_at': started_at,
                    **fields,
                }, ensure_ascii=False))
            except Exception:
                pass

        log_execution('started')
        try:
            Lreq = None
            task_runner_ready = False
            original_flag = now_task.flag
            heartbeat = _MonitorTaskLeaseHeartbeat(now_task.id, lease_owner)
            try:
                heartbeat.start()
                try:
                    logger.info("[Main] New Task {} start...".format(now_task.name))
                except Exception:
                    pass
                task_type = now_task.type
                task_url = now_task.target
                task_class = Monitor_Type_BaseObject_List[task_type]

                Lreq = LReq(is_chrome=bool(getattr(task_class, 'requires_browser', True)))
                try:
                    Lreq.set_current_task(now_task)
                except Exception:
                    pass
                task_runner = task_class(Lreq, now_task)
                task_runner_ready = True
                scan_outcome = 'exception'
                try:
                    scan_result = task_runner.scan(task_url)
                except Exception as scan_exc:
                    scan_error_type = type(scan_exc).__name__
                    logger.warning('[Scan] task error, {}'.format(traceback.format_exc()))
                    _record_monitor_task_alert(now_task, exc=scan_exc)
                else:
                    scan_outcome = ('returned_true' if scan_result is True else
                                    'returned_false' if scan_result is False else
                                    'returned_none' if scan_result is None else 'returned_other')
                    if scan_result is False:
                        detail = getattr(task_runner, 'last_error_detail', '') or 'scan returned False'
                        _record_monitor_task_alert(now_task, error_message=detail)
            finally:
                lease_outcome = 'exception'
                if Lreq is not None:
                    try:
                        Lreq.set_current_task(None)
                    except Exception as cleanup_exc:
                        cleanup_errors.append(type(cleanup_exc).__name__)
                    try:
                        Lreq.close_driver()
                    except Exception as cleanup_exc:
                        cleanup_errors.append(type(cleanup_exc).__name__)
                heartbeat.stop()

                if not task_runner_ready:
                    release_result = _release_monitor_task_lease_safely(now_task.id, lease_owner)
                    lease_outcome = 'release_attempted'
                else:
                    task_updates = {}
                    if now_task.flag != original_flag:
                        task_updates['flag'] = now_task.flag
                    try:
                        completed = complete_monitor_task_lease(
                            now_task.id,
                            lease_owner,
                            task_updates=task_updates,
                        )
                    except Exception:
                        logger.warning(
                            '[MonitorTask Lease] completion error task_id={}, {}'.format(
                                now_task.id,
                                traceback.format_exc(),
                            )
                        )
                        release_result = _release_monitor_task_lease_safely(now_task.id, lease_owner)
                        raise
                    lease_outcome = 'completed' if completed else 'ownership_lost'
                    if not completed:
                        logger.error(
                            '[MonitorTask Lease] completion rejected after ownership loss '
                            'task_id={}, owner={}'.format(now_task.id, lease_owner)
                        )
                        release_result = _release_monitor_task_lease_safely(
                            now_task.id,
                            lease_owner,
                            log_rejection=False,
                        )
        except BaseException as exc:
            error_type = type(exc).__name__
            raise
        finally:
            if getattr(now_task, '_monitor_task_is_long', False) or now_task.name in NIGHT_LANE_TASKS:
                try:
                    from botend.services.wow_data_update import _release_process_memory
                    _release_process_memory()
                except Exception as cleanup_exc:
                    cleanup_errors.append(type(cleanup_exc).__name__)
            close_old_connections()
            log_execution(
                'finished', finished_at=datetime.now(datetime_timezone.utc).isoformat(),
                elapsed_seconds=time.monotonic() - started_clock,
                scan_outcome=scan_outcome, scan_error_type=scan_error_type,
                error_type=error_type, lease_outcome=lease_outcome,
                cleanup_errors=cleanup_errors, release_result=release_result,
            )

    def scan(self):
        os.environ.setdefault('DJANGO_ALLOW_ASYNC_UNSAFE', '1')
        retry_delay = 10
        while self.lifecycle is None or not self.lifecycle.retiring:
            try:
                admission = (self.lifecycle.monitor_admission()
                             if self.lifecycle is not None else nullcontext(None))
                with admission as permit:
                    if self.lifecycle is not None and permit is None:
                        return
                    close_old_connections()
                    lease_owner = uuid4().hex
                    now_task = claim_next_monitor_task(lease_owner=lease_owner,
                        allow_long_tasks=permit.allow_long_tasks if permit is not None else True)
                    if permit is not None:
                        permit.classify(is_long=bool(now_task and getattr(now_task, '_monitor_task_is_long',
                                                                         now_task.name in NIGHT_LANE_TASKS)))
                    if now_task:
                        # Admission covers the DB claim and its execution as
                        # one operation. A claim that finishes during retirement
                        # must still run: it has already advanced last_scan_time
                        # and may have fenced a source cycle. Dropping it here
                        # would silently consume a daily task without doing it.
                        self._execute_claimed_task(now_task, lease_owner)
                retry_delay = 10
                self._wait(10)

            except KeyboardInterrupt:
                logger.error("[Scan] Stop Scaning.")
                exit(0)

            except OperationalError:
                close_old_connections()
                logger.error("[Scan] 数据库连接异常，%s 秒后重试", retry_delay, exc_info=True)
                self._wait(retry_delay)
                retry_delay = min(60, retry_delay * 2)
                continue

            except:
                logger.warning('[Scan] something error, {}'.format(traceback.format_exc()))
                self._wait(5)
                continue

from collections import defaultdict
import csv
import fcntl
import html
import io
import json
import math
import os
import re
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
from datetime import timedelta
from email.utils import parsedate_to_datetime
from itertools import chain
from pathlib import Path
from threading import Lock
from urllib.parse import urlencode, urlsplit

import requests
from django.conf import settings
from django.db import DatabaseError, close_old_connections, connection, transaction
from django.db.models import Q
from django.utils import timezone

from botend.controller.BaseScan import BaseScan
from botend.models import WowSkillDiffReport, WowHotfixReport, WowSpellEffectSnapshot, WowSpellSnapshot, WowSpellSnapshotState, WowSpecSpellMapSnapshot, WowWagoBuildEvent, WowWagoHotfixEvent, WowWagoMonitorState
from utils.log import logger
from botend.controller.plugins.wow.wago_regions import XPTR_REGION_ID, verified_xptr_hotfix_cursor, wago_region_id, wago_region_name
from botend.services.wago_db2.client import WagoDB2Client
from botend.services.wago_db2.graph import WagoDB2GraphService
from botend.services.download_checkpoint import atomic_bytes
from botend.services.download_retention import download_lock, safe_path
from botend.services.wow_skill_report_metadata import (
    database_spell_metadata, snapshot_build_icons, wowhead_spell_url as report_spell_url,
)
from botend.services.wago_hotfix_source import (
    DEFAULT_PUSH_MAX_QUERIES, HotfixHistoryTargetUnverified, HotfixSourceIncomplete, collect_hotfix_build_rows,
    collect_hotfix_push_rows, collect_hotfix_record_history, source_ids_sha256,
)
from botend.services.wago_hotfix_facts import build_hotfix_facts, previous_hotfix_row, project_class_spell_changes, hotfix_record_identity
from botend.services.wago_hotfix_reader_fields import FIELDS as HOTFIX_READER_FIELDS, display_hotfix_value, project_hotfix_columns, spell_misc_permission_brief
from botend.services import wago_build_hotfix, wago_skill_diff_presenter as build_diff

try:
    from core.glm import GLMClient
except Exception:
    GLMClient = None


class WagoDiffUnavailable(RuntimeError):
    """Raised when Wago has exposed a build before diff pages are ready."""


class WagoDB2TableNotFound(WagoDiffUnavailable):
    """Wago 明确确认当前构建缺少此表。"""


class WagoHotfixRateLimited(WagoDiffUnavailable):
    pass


def _positive_setting(name, default):
    try:
        value = int(getattr(settings, name))
    except (AttributeError, TypeError, ValueError, OverflowError):
        return default
    return value if value > 0 else default


class WagoSkillDiffMonitor(BaseScan):
    # 热修页面按需创建独立浏览器，无需调度器另配。
    requires_browser = False

    FAILURE_RETRY_DELAY = timedelta(minutes=30)
    HOTFIX_AUTO_SEGMENT = 'hotfix_auto_segment'
    HOTFIX_AUTO_OBSERVED_TIP = 'hotfix_auto_observed_tip'
    RETRYABLE_FAILURES = frozenset({
        'diff_unavailable', 'generate_failed', 'save_report_failed', 'publish_failed',
        'rerun_failed', 'generate_failed_fallback_report', 'no_data_fallback_report',
        'source_unavailable_preserved', 'complete_report_preserved',
    })

    def _event_retry_deferred(self, event, *, now=None):
        """失败从结束时退避；轮询和手动重试仍保留原入口，不新增状态字段。"""
        if (getattr(self.task, '_monitor_task_is_manual', False)
                or event.status not in self.RETRYABLE_FAILURES):
            return False
        finished = event.updated_at
        retry_at = finished + self.FAILURE_RETRY_DELAY
        if (now or timezone.now()) >= retry_at:
            return False
        logger.info('[WagoSkillDiffMonitor] phase=retry_wait event=%s:%s status=%s retry_at=%s',
                    type(event).__name__, event.pk, event.status, retry_at.isoformat())
        if event.error_message:
            from botend.services.wago_diagnostics import error_details, event_context
            logger.warning('[WagoSkillDiff Error] %s', json.dumps({
                **event_context(event), 'phase': 'retry_wait', 'status': event.status,
                'retry_at': retry_at.isoformat(), **error_details(event.error_message),
            }, ensure_ascii=False))
        return True

    def __init__(self, req, task):
        super().__init__(req, task)
        self.task = task
        self.default_branch = 'wow'
        self.locale = str(getattr(settings, 'WAGO_SKILL_DIFF_LOCALE', 'enUS') or 'enUS')
        self.name_locale = 'zhCN'
        self.http_timeout = int(getattr(settings, 'WAGO_SKILL_DIFF_TIMEOUT', 30) or 30)
        self._build_versions_cache = {'ts': 0, 'versions': []}
        self._chr_classes_cache = {}
        self._skilllineability_cache = {}
        self._chr_specialization_cache = {}
        self._chr_specialization_meta_cache = {}
        self._specialization_spells_cache = {}
        self._spell_class_options_cache = {}
        self._spellclassset_to_class_cache = {}
        self._spelleffect_by_spell_cache = {}
        self._spellmisc_by_spell_cache = {}
        self._spell_aura_options_cache = {}
        self._build_spell_text_cache = {}
        self._build_duration_cache = {}
        self._spellradius_cache = {}
        self._spellpower_by_spell_cache = {}
        self._http_session = requests.Session()
        self._http_session.headers.update({
            'User-Agent': 'Mozilla/5.0',
        })
        self._http_metrics_lock = Lock()
        self._http_attempts = 0
        self._http_failed_attempts = 0
        self._http_seconds = 0.0
        self._hotfix_history_cache = {}
        self.core_tables = {
            'spell',
            'spelleffect',
            'spellname',
            'spellmisc', 'spellactivationoverlay', 'spellclassoptions',
            'spellauraoptions',
            'spellpower',
            'spellcooldowns',
            'spellcasttimes',
            'spellduration',
            'spellrange',
            'spelltargetrestrictions',
            'spellcategories',
            'spellscaling',
            'spellequippeditems',
            'spellinterrupts',
            'specializationspells',
            'chrspecialization',
            'traitnodeentry',
            'traitdefinition',
            'traitnode',
            'traittree',
        }

    @staticmethod
    def _repair_utf8_mojibake_text(value):
        """Repair UTF-8 text that was decoded as cp1252/latin1 before rendering reports."""
        if not isinstance(value, str) or not value:
            return value
        # Keep normal English/Chinese text untouched.  These characters are common in
        # UTF-8 mojibake produced from Chinese names (e.g. çŸ¥è¯†å¤æ -> 知识宝典).
        if not re.search(r'[\x80-\x9fÃÂâäåçèéêëìíîïðñòóôõöùúûüýÿŸœŽŠš€™“”]', value):
            return value
        candidates = []
        for enc in ('cp1252', 'latin1'):
            try:
                repaired = value.encode(enc).decode('utf-8')
            except Exception:
                continue
            candidates.append(repaired)
        if not candidates:
            for enc in ('cp1252', 'latin1'):
                try:
                    repaired = value.encode(enc, errors='ignore').decode('utf-8', errors='ignore')
                except Exception:
                    continue
                if repaired:
                    candidates.append(repaired)
        if not candidates:
            return value

        def score(text):
            cjk = sum(1 for ch in text if '\u4e00' <= ch <= '\u9fff')
            mojibake = len(re.findall(r'[\x80-\x9fÃÂâäåçèéêëìíîïðñòóôõöùúûüýÿŸœŽŠš€™“”]', text))
            return (cjk * 8) - (mojibake * 3) + len(text)

        best = max(candidates, key=score)
        return best if score(best) > score(value) else value

    @classmethod
    def _repair_utf8_mojibake_obj(cls, value):
        if isinstance(value, str):
            return cls._repair_utf8_mojibake_text(value)
        if isinstance(value, list):
            return [cls._repair_utf8_mojibake_obj(v) for v in value]
        if isinstance(value, tuple):
            return tuple(cls._repair_utf8_mojibake_obj(v) for v in value)
        if isinstance(value, dict):
            return {k: cls._repair_utf8_mojibake_obj(v) for k, v in value.items()}
        return value

    @classmethod
    def _clean_external_text(cls, value):
        """Normalize external DB2/Wago text before trimming.

        UTF-8 mojibake for some Chinese characters ends with NBSP-like bytes.  If
        callers strip first, strings such as ``元素`` become unrecoverable
        fragments like ``å…ƒç´``.  Repair first, then trim display whitespace.
        """
        repaired = cls._repair_utf8_mojibake_text('' if value is None else str(value))
        return str(repaired or '').strip()

    def _mark_event(self, event, **fields):
        if not event:
            return
        for key, value in fields.items():
            if key == 'error_message' and value:
                value = str(value)[:4000]
            setattr(event, key, value)
        update_fields = list(fields.keys()) + ['updated_at']
        event.save(update_fields=update_fields)
        if 'status' in fields:
            logger.info('[WagoSkillDiff] phase=event_result kind=%s event=%s status=%s has_error=%s',
                        type(event).__name__, event.pk, event.status,
                        bool(getattr(event, 'error_message', '')))
            if fields.get('error_message'):
                from botend.services.wago_diagnostics import error_details, event_context
                logger.warning('[WagoSkillDiff Error] %s', json.dumps({
                    **event_context(event), 'status': event.status,
                    **error_details(fields['error_message']),
                }, ensure_ascii=False))

    def _http_metrics(self):
        with self._http_metrics_lock:
            return self._http_attempts, self._http_failed_attempts, self._http_seconds

    def _run_stage(self, phase, operation, *, event=None, **scope):
        from botend.services.wago_diagnostics import run_stage
        try:
            return run_stage(self, phase, operation, event=event, **scope)
        finally:
            # 单次获取 DB2 或生成正文可能超过数据库空闲时限。
            if phase.startswith('build_') and not connection.in_atomic_block:
                close_old_connections()

    def _bulk_upsert_snapshots(self, model, objs, unique_fields, update_fields, batch_size=None):
        from botend.services.wow_snapshot_store import upsert_changed_snapshots
        return upsert_changed_snapshots(model, objs, unique_fields, update_fields, batch_size)

    def _sync_spell_display_for_branches(self, branches):
        from botend.services.wow_spell_display import sync_spell_display
        from botend.wow.branches import data_branch
        normalized = set()
        for branch in branches or ():
            try:
                normalized.add(data_branch(branch))
            except ValueError:
                continue
        for branch in sorted(normalized & {'retail', 'ptr'}):
            sync_spell_display(branch=branch, apply=True)

    def _publish_instance_changes(self, states, *, channels=('build', 'hotfix')):
        from botend.services.wow_instance_publication import process_recent
        for branch in dict.fromkeys((st.branch or '').strip() or self.default_branch for st in states):
            try:
                process_recent(self, branch, self.locale, hotfix_locale='enUS', channels=channels)
            except (DatabaseError, OSError, ValueError, WagoDiffUnavailable):
                logger.exception('[WagoSkillDiffMonitor] 副本报告调度失败 branch=%s channels=%s', branch, channels)

    def scan(self, url):
        if (url or '').startswith('instance-report:'):
            from botend.services.wow_instance_publication import publish_pending
            return publish_pending(url.split(':', 1)[1])
        return self._scan_sources(url)

    def scan_builds(self, url=''):
        """仅执行全分支 build 检测与差分，不触发任何分支的 hotfix 采集。"""
        return self._scan_sources(url, include_hotfix=False)

    def _scan_sources(self, url, *, include_hotfix=True):
        states = list(WowWagoMonitorState.objects.filter(locale=self.locale, is_active=True).order_by('branch', 'id'))
        if not states:
            result = self._scan_legacy(url)
            if result:
                self._sync_spell_display_for_branches([(url or '').strip() or self.default_branch])
            return result

        # 第一阶段：全部分支先完成 build 检测、积压分析与新构建分析，避免任意分支热修阻塞新版本挖掘。
        build_results = []
        build_ok = True
        build_updated_branches = []
        for st in states:
            before_build = (st.build or '').strip()
            st_ok, current_build = self._scan_state_builds(st)
            build_results.append((st, st_ok, current_build))
            build_ok = st_ok and build_ok
            after_build = (st.build or '').strip()
            if st_ok and current_build and after_build != before_build:
                build_updated_branches.append((st.branch or '').strip() or self.default_branch)

        self._publish_instance_changes(states, channels=('build',))
        if build_updated_branches or not include_hotfix:
            sync_branches = (
                build_updated_branches
                if build_updated_branches
                else [(st.branch or '').strip() or self.default_branch for st, st_ok, cb in build_results if st_ok and cb]
            )
            self._sync_spell_display_for_branches(sync_branches)

        if not include_hotfix:
            return build_ok

        # 第二阶段：全部分支再依次执行 hotfix 采集与发布。
        hotfix_ok = True
        hotfix_ok_branches = []
        for st, _st_ok, current_build in build_results:
            if not current_build:
                continue
            st_hf_ok = self._scan_state_hotfix(st, current_build)
            if st_hf_ok:
                hotfix_ok_branches.append((st.branch or '').strip() or self.default_branch)
            hotfix_ok = st_hf_ok and hotfix_ok

        self._publish_instance_changes(states, channels=('hotfix',))
        if hotfix_ok_branches:
            self._sync_spell_display_for_branches(hotfix_ok_branches)
        return build_ok and hotfix_ok

    def _scan_legacy(self, url):
        raw_branch = (url or '').strip() or (getattr(self.task, 'target', '') or '').strip()
        if raw_branch in {'-', 'auto', 'default'}:
            raw_branch = ''
        branch = raw_branch or self.default_branch
        current_build = self._fetch_current_build(branch)
        if not current_build:
            return True

        last_build = (getattr(self.task, 'flag', '') or '').strip()
        if last_build in {'0', '-', 'none', 'null'}:
            last_build = ''
        if not last_build:
            self.task.flag = current_build
            self.task.save(update_fields=['flag'])
            return True

        if last_build == current_build:
            return True

        report = None
        try:
            report = self._generate_report(branch, last_build, current_build)
        except Exception as e:
            logger.error(f"[WagoSkillDiffMonitor] generate report failed: {e}")

        self.task.flag = current_build
        self.task.save(update_fields=['flag'])

        if report:
            try:
                WowSkillDiffReport.objects.update_or_create(
                    branch=branch,
                    locale=self.locale,
                    to_build=current_build,
                    defaults={
                        'from_build': last_build,
                        'display_from_build': report.get('display_from_build') or '',
                        'display_to_build': report.get('display_to_build') or '',
                        'content_md': report.get('content_md') or '',
                        'content_html_path': report.get('content_html_path') or '',
                        'changed_tables_json': report.get('changed_tables_json') or '',
                        'spell_count': int(report.get('spell_count') or 0),
                        'class_count': int(report.get('class_count') or 0),
                    }
                )
            except Exception as e:
                logger.warning(f"[WagoSkillDiffMonitor] save WowSkillDiffReport failed: {e}")
        return True

    def _fetch_prev_build(self, branch, current_build):
        versions = []
        cache = getattr(self, '_build_versions_cache', None) or {}
        ts = float(cache.get('ts') or 0)
        now_ts = float(timezone.now().timestamp())
        cached_versions = cache.get('versions') or []
        if isinstance(cached_versions, list) and cached_versions and (now_ts - ts) < 3600:
            versions = cached_versions
        else:
            text = self._http_get_text("https://wago.tools/builds-diff")
            props = self._extract_inertia_props(text or '') if text else {}
            versions = props.get('versions') or []
            if isinstance(versions, list) and versions:
                self._build_versions_cache = {'ts': now_ts, 'versions': versions}

        if not isinstance(versions, list) or not versions:
            return ''
        current_build = (current_build or '').strip()
        if not current_build:
            return ''
        if current_build in versions:
            i = versions.index(current_build)
            if i + 1 < len(versions):
                return versions[i + 1]
        return ''

    def _repair_state_if_needed(self, st, current_build):
        url = (getattr(st, 'wago_diff_url', '') or '').strip()
        if not url:
            return
        if f"to={current_build}&from={current_build}" not in url:
            return
        ext_raw = (getattr(st, 'ext', '') or '').strip()
        try:
            ext = json.loads(ext_raw) if ext_raw else {}
        except Exception:
            ext = {}
        if not isinstance(ext, dict):
            return
        fb = (ext.get('from_build') or '').strip()
        tb = (ext.get('to_build') or '').strip()
        if fb != current_build or tb != current_build:
            return
        prev_build = self._fetch_prev_build((getattr(st, 'branch', '') or '').strip(), current_build)
        if not prev_build or prev_build == current_build:
            return
        ext['from_build'] = prev_build
        st.wago_diff_url = f"https://wago.tools/builds-diff?to={current_build}&from={prev_build}"
        st.ext = json.dumps(ext, ensure_ascii=False)
        st.save(update_fields=['wago_diff_url', 'ext'])

    def _scan_state_builds(self, st):
        now = timezone.now()
        branch = (st.branch or '').strip() or self.default_branch

        current_build = self._fetch_current_build(branch)
        if not current_build:
            st.last_run_at = now
            st.last_run_status = 'failed'
            st.ext = (st.ext or '')
            if len(st.ext) > 5000:
                st.ext = st.ext[:5000]
            st.save(update_fields=['last_run_at', 'last_run_status', 'ext'])
            return False, ''

        st.last_run_at = now
        st.last_run_status = 'success'
        st.save(update_fields=['last_run_at', 'last_run_status'])

        pending_ok = self._process_pending_build_events(st, limit=1)

        last_build = (st.build or '').strip()
        discovered_build = self._latest_discovered_build(st) or last_build
        if not last_build and not discovered_build:
            prev_build = self._fetch_prev_build(branch, current_build)
            from_build = prev_build or current_build
            event = self._record_build_event(st, from_build, current_build, is_init=True)
            if pending_ok and event and getattr(event, 'status', '') == 'detected':
                pending_ok = self._process_build_event(st, event, is_init=True) and pending_ok
            return pending_ok, current_build

        if discovered_build and discovered_build != current_build:
            is_init = not bool(last_build)
            event = self._record_build_event(st, discovered_build, current_build, is_init=is_init)
            # 若没有更早的未推进构建挡路，新发现的构建当轮立即分析，不必空等下一小时。
            if (pending_ok and event and getattr(event, 'status', '') == 'detected'
                    and (not last_build or discovered_build == last_build)):
                pending_ok = self._process_build_event(st, event, is_init=is_init) and pending_ok
            return pending_ok, current_build

        return pending_ok, current_build

    def _scan_state_hotfix(self, st, current_build):
        branch = (st.branch or '').strip() or self.default_branch
        last_build = (st.build or '').strip()
        if current_build and last_build == current_build:
            self._repair_state_if_needed(st, current_build)
            return self._scan_hotfix_if_needed(st, branch, current_build)
        return True

    def _scan_state(self, st):
        build_ok, current_build = self._scan_state_builds(st)
        if not current_build:
            return False
        hotfix_ok = self._scan_state_hotfix(st, current_build)
        return hotfix_ok and build_ok

    def _latest_discovered_build(self, st):
        branch = (st.branch or '').strip() or self.default_branch
        event = WowWagoBuildEvent.objects.filter(
            branch=branch,
            locale=self.locale,
        ).order_by('-detected_at', '-id').first()
        return (event.to_build or '').strip() if event else ''

    def _record_build_event(self, st, from_build, to_build, is_init=False):
        now = timezone.now()
        branch = (st.branch or '').strip() or self.default_branch
        from_build = (from_build or '').strip()
        to_build = (to_build or '').strip()
        if not from_build or not to_build:
            return None

        wago_diff_url = f"https://wago.tools/builds-diff?to={to_build}&from={from_build}"
        event, created = WowWagoBuildEvent.objects.get_or_create(
            branch=branch,
            locale=self.locale,
            from_build=from_build,
            to_build=to_build,
            defaults={
                'status': 'detected',
                'wago_diff_url': wago_diff_url,
                'error_message': '',
            },
        )
        if not created and event.wago_diff_url != wago_diff_url:
            event.wago_diff_url = wago_diff_url
            event.save(update_fields=['wago_diff_url', 'updated_at'])

        st.last_event_at = now
        st.last_event_status = 'init_build_detected' if is_init else 'build_detected'
        st.wago_diff_url = wago_diff_url
        st.ext = json.dumps({
            'branch': branch,
            'from_build': from_build,
            'to_build': to_build,
            'status': event.status or 'detected',
            'event_id': event.id,
            'processing': 'queued',
        }, ensure_ascii=False)
        st.save(update_fields=['last_event_at', 'last_event_status', 'wago_diff_url', 'ext'])
        return event

    def _process_pending_build_events(self, st, limit=1):
        branch = (st.branch or '').strip() or self.default_branch
        retryable = ['detected', 'diff_unavailable', 'generate_failed', 'save_report_failed', 'rerun_failed']
        qs = WowWagoBuildEvent.objects.filter(
            branch=branch,
            locale=self.locale,
            status__in=retryable,
        ).order_by('detected_at', 'id')
        last_build = (st.build or '').strip()
        if last_build:
            qs = qs.filter(from_build=last_build)
        ok = True
        count = 0
        for event in qs[:max(1, int(limit or 1))]:
            if self._event_retry_deferred(event):
                ok = False
                count += 1
                continue
            ok = self._process_build_event(st, event) and ok
            count += 1
        return ok if count else True

    def _scan_hotfix_if_needed(self, st, branch, current_build, *, backfill_interval=None,
                               expected_source_count=None, expected_source_sha256=None,
                               xptr_bootstrap_cursor=None, xptr_build_only=False):
        branch = (branch or '').strip().lower()
        if branch not in ('wow', 'wowxptr'):
            return True
        # Serialize both scheduled scans and explicit backfills for the same
        # region across worker processes, including file publication and DB
        # completion. A second run must not demote the first published row.
        bootstrap = branch == 'wowxptr' and xptr_bootstrap_cursor is not None
        build_only = bootstrap or xptr_build_only
        if build_only and (branch != 'wowxptr' or not self._extract_build_number(current_build)
                           or not backfill_interval or backfill_interval[1] != backfill_interval[0] + 1
                           or not expected_source_count or not expected_source_sha256):
            raise ValueError('XPTR 单构建回填必须指定单个已核验推送')
        if bootstrap and (not isinstance(st, WowWagoMonitorState) or st.branch != branch or st.locale != 'enUS'):
            raise ValueError('XPTR 初始覆盖必须使用同分支状态和单个已核验推送')
        region_id = XPTR_REGION_ID if bootstrap else self._to_int(getattr(st, 'hotfix_region_id', 0) or 0)
        if branch == 'wowxptr' and region_id != XPTR_REGION_ID:
            return True
        lock_dir = os.path.join(str(settings.BASE_DIR), 'tmp')
        os.makedirs(lock_dir, exist_ok=True)
        lock_path = os.path.join(lock_dir, f'wago-hotfix-scan-r{region_id}.lock')
        with open(lock_path, 'a+') as lock_file:
            try:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                logger.warning('[WagoSkillDiffMonitor] region %s Hotfix scan already running', region_id)
                return False
            try:
                if (backfill_interval is None or bootstrap) and isinstance(st, WowWagoMonitorState) and st.pk:
                    # The scheduler read its state before acquiring the region lock.
                    st.refresh_from_db(fields=['build', 'hotfix_push_id', 'hotfix_region_id'])
                    if st.build != current_build or (not bootstrap and st.hotfix_region_id != region_id):
                        return False
                    if bootstrap:
                        if st.hotfix_push_id != xptr_bootstrap_cursor or verified_xptr_hotfix_cursor(st):
                            return False
                    elif branch == 'wowxptr' and not verified_xptr_hotfix_cursor(st):
                        st.hotfix_last_run_status = 'no_data'
                        st.hotfix_last_event_status = 'hotfix_cursor_unverified'
                        st.hotfix_last_run_at = timezone.now()
                        st.save(update_fields=['hotfix_last_run_status', 'hotfix_last_event_status', 'hotfix_last_run_at'])
                        return True
                return self._scan_hotfix_locked(
                    st, branch, current_build, backfill_interval=backfill_interval,
                    expected_source_count=expected_source_count,
                    expected_source_sha256=expected_source_sha256,
                    xptr_bootstrap=bootstrap,
                    xptr_build_only=build_only,
                )
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)

    def _hotfix_discovery_target(self, branch, locale, region_id, current_build, last_push):
        # One durable witness per region, protected by the same lock as the
        # cursor. Do not rediscover until the previously observed push is covered.
        path = Path(settings.BASE_DIR) / 'var' / f'wago-hotfix-target-r{region_id}'
        try:
            with path.open('rb') as stream:
                encoded = stream.read(20)
            if len(encoded) > 19 or not encoded.isdigit() or not 0 < int(encoded) < 2**63:
                raise WagoDiffUnavailable(f'Hotfix discovery target invalid for region={region_id}')
            pinned = int(encoded)
            if pinned > last_push:
                return pinned
        except FileNotFoundError:
            pass
        observed = self._run_stage('hotfix_discovery', lambda: self._fetch_latest_hotfix_push_id(
            locale=locale, region_id=region_id, current_build=current_build, after_push=last_push,
        ), branch=branch, locale=locale, region_id=region_id, from_push=last_push)
        if observed > last_push:
            path.parent.mkdir(parents=True, exist_ok=True)
            pending = path.with_suffix('.pending')
            with pending.open('w', encoding='ascii') as stream:
                stream.write(str(observed))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(pending, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        return observed

    def _scan_hotfix_locked(self, st, branch, current_build, *, backfill_interval=None,
                            expected_source_count=None, expected_source_sha256=None, xptr_bootstrap=False,
                            xptr_build_only=False):
        now = timezone.now()
        hotfix_locale = 'enUS'
        region_id = XPTR_REGION_ID if xptr_bootstrap else self._to_int(getattr(st, 'hotfix_region_id', 0) or 0)
        previous_cursor = self._to_int(getattr(st, 'hotfix_push_id', 0) or 0)
        last_push = backfill_interval[0] if xptr_bootstrap else previous_cursor
        if region_id <= 0:
            logger.warning(
                '[WagoSkillDiffMonitor] Hotfix region is unverified; preserve legacy cursor %s',
                last_push,
            )
            st.hotfix_last_run_at = now
            st.hotfix_last_run_status = 'failed'
            st.hotfix_last_event_status = 'hotfix_region_unverified'
            st.save(update_fields=['hotfix_last_run_at', 'hotfix_last_run_status', 'hotfix_last_event_status'])
            return False
        try:
            self._check_hotfix_cooldown()
        except WagoHotfixRateLimited as exc:
            logger.info('[WagoSkillDiffMonitor] %s', exc)
            return False
        if backfill_interval is not None:
            try:
                requested_from, latest_push = map(int, backfill_interval)
            except (TypeError, ValueError):
                raise ValueError('Hotfix backfill requires an exact (from_push, to_push) interval')
            if requested_from != last_push or latest_push <= last_push:
                raise ValueError('Hotfix backfill interval must start at the supplied state cursor')
        else:
            try:
                latest_push = self._hotfix_discovery_target(branch, hotfix_locale, region_id, current_build, last_push)
            except WagoHotfixRateLimited as exc:
                logger.info('[WagoSkillDiffMonitor] %s', exc)
                return False
            except (HotfixSourceIncomplete, WagoDiffUnavailable, OSError) as exc:
                logger.warning('[WagoSkillDiffMonitor] Hotfix discovery incomplete: %s', exc)
                st.hotfix_last_run_at = now
                st.hotfix_last_run_status = 'failed'
                st.hotfix_last_event_status = 'source_incomplete'
                st.save(update_fields=['hotfix_last_run_at', 'hotfix_last_run_status', 'hotfix_last_event_status'])
                return False
        observed_push = latest_push
        is_init = last_push <= 0 or xptr_bootstrap
        event_scope = {'branch': branch, 'locale': hotfix_locale, 'region_id': region_id}
        attempt_kind = ''
        if backfill_interval is None and latest_push > last_push:
            events = WowWagoHotfixEvent.objects.filter(**event_scope)
            if not is_init:
                span = min(self._hotfix_max_push_span(), _positive_setting('WAGO_HOTFIX_AUTO_PUSH_SPAN', 64))
                bound = min(observed_push, last_push + span)
                occupied = set(WowHotfixReport.objects.filter(
                    **event_scope, collection_complete=True, to_push__gt=last_push, to_push__lte=bound,
                ).values_list('to_push', flat=True))
                # Preserve retry/checkpoint coordinates if the endpoint is
                # still available. Never reuse a complete report's endpoint.
                pending = events.filter(
                    from_push=last_push, to_push__gt=last_push, to_push__lte=bound,
                    ext__in=(self.HOTFIX_AUTO_SEGMENT, self.HOTFIX_AUTO_OBSERVED_TIP),
                    status__in=self.RETRYABLE_FAILURES | {'detected', 'report_generated'},
                ).exclude(to_push__in=occupied).order_by('to_push').first()
                latest_push = pending.to_push if pending else bound
                while latest_push in occupied:
                    latest_push -= 1
                if latest_push <= last_push:
                    logger.warning('[WagoSkillDiffMonitor] no free endpoint in (%s, %s]; '
                                   'region=%s observed_tip=%s', last_push, bound, region_id, observed_push)
                    st.hotfix_last_run_at = now
                    st.hotfix_last_run_status = 'failed'
                    st.hotfix_last_event_status = 'complete_report_preserved'
                    st.save(update_fields=['hotfix_last_run_at', 'hotfix_last_run_status', 'hotfix_last_event_status'])
                    return False
            attempt_kind = (self.HOTFIX_AUTO_OBSERVED_TIP if latest_push == observed_push
                            else self.HOTFIX_AUTO_SEGMENT)
            previous = events.filter(to_push=latest_push).first()
            if (previous and (is_init or previous.from_push == last_push)
                    and self._event_retry_deferred(previous, now=now)):
                return False
        st.hotfix_last_run_at = now
        st.hotfix_last_run_status = ('running' if latest_push > last_push else 'success') if latest_push > 0 else 'no_data'
        st.save(update_fields=['hotfix_last_run_at', 'hotfix_last_run_status'])
        if latest_push <= 0:
            return True
        if last_push > latest_push:
            logger.warning(
                "[WagoSkillDiffMonitor] Wago hotfix candidate is behind committed cursor; "
                "keep cursor/report and retry later: branch=%s locale=%s last_push=%s latest_push=%s",
                branch,
                hotfix_locale,
                last_push,
                latest_push,
            )
            st.hotfix_last_run_status = 'failed'
            st.hotfix_last_event_status = 'hotfix_source_behind_cursor'
            st.save(update_fields=['hotfix_last_run_status', 'hotfix_last_event_status'])
            return True
        if latest_push <= last_push:
            return True

        try:
            return self._execute_hotfix_interval(
                st, branch, current_build, now=now, hotfix_locale=hotfix_locale,
                region_id=region_id, previous_cursor=previous_cursor, last_push=last_push,
                latest_push=latest_push, observed_push=observed_push, is_init=is_init,
                event_scope=event_scope, attempt_kind=attempt_kind,
                backfill_interval=backfill_interval,
                expected_source_count=expected_source_count,
                expected_source_sha256=expected_source_sha256,
                xptr_bootstrap=xptr_bootstrap, xptr_build_only=xptr_build_only,
            )
        finally:
            if getattr(st, 'hotfix_last_run_status', '') == 'running':
                try:
                    if not connection.in_atomic_block:
                        close_old_connections()
                    st.hotfix_last_run_status = 'failed'
                    st.save(update_fields=['hotfix_last_run_status'])
                except Exception:
                    logger.warning('[WagoSkillDiffMonitor] failed to clear stale running status for branch=%s', branch, exc_info=True)

    def _execute_hotfix_interval(
        self, st, branch, current_build, *, now, hotfix_locale, region_id,
        previous_cursor, last_push, latest_push, observed_push, is_init,
        event_scope, attempt_kind, backfill_interval=None,
        expected_source_count=None, expected_source_sha256=None,
        xptr_bootstrap=False, xptr_build_only=False,
    ):

        report = None
        class_report = None
        from_push = last_push
        if is_init:
            # XPTR 首次发布只覆盖已观察并可单独核验的 push。
            prev_push = (self._fetch_prev_hotfix_push_id(latest_push, locale=hotfix_locale, region_id=region_id)
                         if branch == 'wow' else 0)
            from_push = prev_push if prev_push > 0 else max(0, latest_push - 1)

        hotfix_wago_url = self._hotfix_url(push_id=latest_push, locale=hotfix_locale)
        if xptr_bootstrap:
            attempt_kind = 'xptr_verified_start'
        elif xptr_build_only:
            attempt_kind = 'xptr_single_build'
        # The DB/report filenames are unique by endpoint, not interval. Never
        # repurpose a complete report (even after a prior cursor-write crash).
        if backfill_interval is None and WowHotfixReport.objects.filter(
            **event_scope, to_push=latest_push, collection_complete=True,
        ).exists():
            st.hotfix_last_run_at = now
            st.hotfix_last_run_status = 'failed'
            st.hotfix_last_event_status = 'complete_report_preserved'
            st.save(update_fields=['hotfix_last_run_at', 'hotfix_last_run_status', 'hotfix_last_event_status'])
            return False
        hotfix_event, _ = WowWagoHotfixEvent.objects.update_or_create(
            branch=branch,
            locale=hotfix_locale,
            region_id=region_id,
            to_push=latest_push,
            defaults={
                'from_push': from_push,
                'push_id': latest_push,
                'status': 'detected',
                'wago_url': hotfix_wago_url,
                'error_message': '',
                'last_attempt_at': now,
                'ext': attempt_kind,
            },
        )
        fallback_status = ''
        fallback_error = ''
        verified_empty = False
        try:
            exact_build = (
                {'build_number': self._extract_build_number(current_build)}
                if xptr_build_only or (is_init and branch == 'wowxptr') else {}
            )
            hotfix_rows = self._run_stage('hotfix_collect', lambda: self._collect_hotfix_interval_rows(
                from_push, latest_push, region_id=region_id, locale=hotfix_locale, **exact_build,
            ), event=hotfix_event)
            if xptr_build_only and any(
                str(row.get('build')) != exact_build['build_number'] or int(row.get('push_id') or 0) != latest_push
                or int(row.get('region_id') or 0) != XPTR_REGION_ID or row.get('locale') != hotfix_locale
                for row in hotfix_rows
            ):
                raise WagoDiffUnavailable('XPTR 来源包含请求构建、推送或地区以外记录')
            if attempt_kind == self.HOTFIX_AUTO_OBSERVED_TIP and not any(
                self._to_int(row.get('push_id')) == observed_push for row in hotfix_rows
            ):
                raise WagoDiffUnavailable(f'Hotfix interval missing verified rows for observed push {observed_push}')
            if not hotfix_rows and attempt_kind != self.HOTFIX_AUTO_SEGMENT:
                raise WagoDiffUnavailable('Hotfix interval has no verified rows for selected region')
            if backfill_interval is not None and expected_source_count is not None:
                ids = [int(row['id']) for row in hotfix_rows]
                digest = source_ids_sha256(hotfix_rows)
                if len(ids) != int(expected_source_count) or digest != expected_source_sha256:
                    raise WagoDiffUnavailable(
                        f'Hotfix interval source identity mismatch: count={len(ids)} sha256={digest}'
                    )
            if not hotfix_rows:
                close_old_connections()
                verified_empty = True
            else:
                report_scope = {'build_only': True} if xptr_build_only else {}
                facts = self._run_stage('hotfix_resolve', lambda: self._resolve_hotfix_facts(
                    hotfix_rows, db2_build=current_build,
                    # 无论正式服还是 XPTR，区间内优先复用同区间前态，仅为真实技能表按窄条件回查历史，
                    # 避免任务/外观/脚本等大量无关表触发数百次宽历史查询拖死整轮调度。
                    interval_only=True,
                    recover_spell_history=True,
                    prefer_narrow_history=backfill_interval is None,
                ), event=hotfix_event, source_rows=len(hotfix_rows))
                close_old_connections()
                class_report = self._run_stage('hotfix_class_report', lambda: self._generate_hotfix_class_report(
                    branch, current_build, from_push, latest_push,
                    region_id=region_id, facts=facts, locale=hotfix_locale,
                    stage_for_publication=True, **report_scope,
                ), event=hotfix_event)
                report = self._run_stage('hotfix_full_report', lambda: self._generate_hotfix_full_report(
                    branch, current_build, from_push, latest_push, locale=hotfix_locale,
                    region_id=region_id, hotfix_rows=hotfix_rows, facts=facts,
                    stage_for_publication=True, class_report=class_report, **report_scope,
                ), event=hotfix_event)
                if (not report or not report.get('content_html_path')
                        or int(report.get('entry_count') or 0) != len(hotfix_rows)):
                    raise WagoDiffUnavailable('Hotfix full report incomplete after verified collection')
                report.update({
                    'class_content_html_path': class_report['content_html_path'],
                    'class_spell_count': class_report['spell_count'],
                    'class_class_count': class_report['class_count'],
                    'class_unresolved_count': class_report['unresolved_count'],
                })
        except Exception as e:
            close_old_connections()
            self._discard_hotfix_staging(report, class_report)
            st.hotfix_last_run_status = 'failed'
            st.save(update_fields=['hotfix_last_run_status'])
            if isinstance(e, (WagoHotfixRateLimited, HotfixHistoryTargetUnverified)) or backfill_interval is not None:
                # Retry the verified collection without publishing a placeholder.
                self._mark_event(hotfix_event, status='generate_failed', error_message=e)
                return False
            fallback_status = 'generate_failed_fallback_report'
            fallback_error = str(e)
            report = self._build_hotfix_fallback_report(
                branch=branch,
                current_build=current_build,
                from_push=from_push,
                to_push=latest_push,
                locale=hotfix_locale,
                region_id=region_id,
                reason=f'Hotfix 明细报告生成失败，已生成 fallback 报告：{e}',
            )

        if verified_empty:
            return self._commit_verified_empty_hotfix(st, hotfix_event, now, last_push)

        # An exception fallback intentionally has zero entries; keep its
        # original diagnostic instead of replacing it with a no-data report.
        if not fallback_status and (not report or int(report.get('entry_count') or 0) <= 0):
            if backfill_interval is not None:
                self._mark_event(hotfix_event, status='no_data', error_message='Verified interval has no reportable rows')
                return False
            fallback_status = fallback_status or 'no_data_fallback_report'
            report = self._build_hotfix_fallback_report(
                branch=branch,
                current_build=current_build,
                from_push=from_push,
                to_push=latest_push,
                locale=hotfix_locale,
                region_id=region_id,
                reason='Wago 已检测到新的 hotfix push，但明细接口暂未返回可汇总数据，已生成 fallback 报告。',
                source_report=report,
            )

        if fallback_status and WowHotfixReport.objects.filter(
            branch=branch, locale=hotfix_locale, region_id=region_id,
            to_push=latest_push, collection_complete=True,
        ).first():
            # A failed retry must never downgrade an already verified report.
            st.hotfix_last_run_status = 'failed'
            st.hotfix_last_event_status = 'source_unavailable_preserved'
            st.save(update_fields=['hotfix_last_run_status', 'hotfix_last_event_status'])
            self._mark_event(hotfix_event, status='source_unavailable_preserved', error_message=fallback_error)
            return False

        if not fallback_status and WowHotfixReport.objects.filter(
            branch=branch, locale=hotfix_locale, region_id=region_id,
            to_push=latest_push, collection_complete=True,
        ).first():
            # A committed report might predate a state-write failure. Never
            # replace its frozen facts or publish over its existing HTML.
            self._discard_hotfix_staging(report, class_report)
            st.hotfix_last_run_status = 'failed'
            st.hotfix_last_event_status = 'complete_report_preserved'
            st.save(update_fields=['hotfix_last_run_status', 'hotfix_last_event_status'])
            self._mark_event(hotfix_event, status='complete_report_preserved')
            return False

        row = None
        try:
            row, _ = self._run_stage('hotfix_save_report', lambda: WowHotfixReport.objects.update_or_create(
                branch=branch,
                locale=hotfix_locale,
                region_id=region_id,
                to_push=latest_push,
                defaults={
                    'from_push': from_push,
                    'build_num': report.get('build_num') or '',
                    'build_str': report.get('build_str') or '',
                    'summary_title': (report.get('summary_title') or '')[:255],
                    'content_md': report.get('content_md') or '',
                    'content_html_path': report.get('content_html_path') or '',
                    'report_url': report.get('report_url') or '',
                    'wago_url': report.get('wago_url') or '',
                    'changed_tables_json': report.get('changed_tables_json') or '',
                    'table_count': int(report.get('table_count') or 0),
                    'entry_count': int(report.get('entry_count') or 0),
                    'source_facts_json': report.get('source_facts_json') or '',
                    # Do not expose a complete row before both staged HTML
                    # files have been published.
                    'collection_complete': False,
                    'class_content_html_path': report.get('class_content_html_path') or '',
                    'class_spell_count': int(report.get('class_spell_count') or 0),
                    'class_class_count': int(report.get('class_class_count') or 0),
                    'class_unresolved_count': int(report.get('class_unresolved_count') or 0),
                }
            ), event=hotfix_event)
        except Exception as e:
            self._discard_hotfix_staging(report, class_report)
            self._mark_event(hotfix_event, status='save_report_failed', report=None, error_message=e)
            st.hotfix_last_run_status = 'failed'
            st.hotfix_last_event_at = now
            st.hotfix_last_event_status = 'failed'
            st.save(
                update_fields=[
                    'hotfix_last_run_status',
                    'hotfix_last_event_at',
                    'hotfix_last_event_status',
                ]
            )
            return False

        if fallback_status:
            self._finalize_hotfix_event(st, hotfix_event, row, report, now, is_init, advance_cursor=False,
                                        fallback_status=fallback_status, fallback_error=fallback_error)
            return False

        published = []
        body_finished = False
        try:
            published = self._run_stage('hotfix_publish', lambda: self._publish_staged_hotfix_reports(
                report, class_report), event=hotfix_event) or []
            # The public files are ready, but a complete report and the
            # cursor must become authoritative in the same DB commit.
            with transaction.atomic():
                row.collection_complete = True
                row.save(update_fields=['collection_complete'])
                self._finalize_hotfix_event(st, hotfix_event, row, report, now, is_init,
                                            advance_cursor=backfill_interval is None or xptr_bootstrap)
                body_finished = True
        except Exception as e:
            # A body error cannot commit. An exit/commit error can, so only
            # that case needs authoritative readback before removing files.
            if body_finished:
                try:
                    row.refresh_from_db(fields=['collection_complete'])
                except Exception:
                    logger.exception('[WagoSkillDiffMonitor] Hotfix commit unconfirmed for event=%s; preserve files',
                                     hotfix_event.pk)
                    return False
                if row.collection_complete:
                    return True
            for path in published:
                try:
                    os.unlink(path)
                except OSError:
                    logger.exception('[WagoSkillDiffMonitor] failed to remove unpublished Hotfix file %s', path)
            self._discard_hotfix_staging(report, class_report)
            return self._record_hotfix_publish_failure(st, hotfix_event, previous_cursor, e)
        return True

    def _record_hotfix_publish_failure(self, st, event, last_push, error):
        st.hotfix_push_id = last_push
        self._mark_event(event, status='publish_failed', report=None, error_message=error)
        st.hotfix_last_run_status = 'failed'
        st.hotfix_last_event_status = 'publish_failed'
        st.save(update_fields=['hotfix_last_run_status', 'hotfix_last_event_status'])
        return False

    def _commit_verified_empty_hotfix(self, st, event, now, last_push):
        body_finished = False
        try:
            with transaction.atomic():
                self._mark_event(event, status='verified_empty', report=None, table_count=0,
                                 entry_count=0, changed_tables_json='', summary_title='',
                                 build_str='', build_num='', error_message='')
                st.hotfix_push_id = event.to_push
                st.hotfix_last_run_status = 'success'
                st.hotfix_last_event_at = now
                st.hotfix_last_event_status = 'verified_empty'
                st.save(update_fields=['hotfix_push_id', 'hotfix_last_run_status',
                                       'hotfix_last_event_at', 'hotfix_last_event_status'])
                body_finished = True
        except Exception as e:
            if body_finished:
                try:
                    st.refresh_from_db(fields=['hotfix_push_id', 'hotfix_last_event_status'])
                    event.refresh_from_db(fields=['status', 'report'])
                except Exception:
                    logger.exception('[WagoSkillDiffMonitor] verified-empty Hotfix commit unconfirmed for event=%s',
                                     event.pk)
                    return False
                if (st.hotfix_push_id == event.to_push and st.hotfix_last_event_status == 'verified_empty'
                        and event.status == 'verified_empty' and event.report_id is None):
                    return True
                if st.hotfix_push_id != last_push or event.status != 'detected':
                    logger.error('[WagoSkillDiffMonitor] inconsistent verified-empty Hotfix readback for event=%s',
                                 event.pk)
                    return False
            return self._record_hotfix_publish_failure(st, event, last_push, e)
        return True

    def _finalize_hotfix_event(self, st, hotfix_event, row, report, now, is_init, *, advance_cursor,
                               fallback_status='', fallback_error=''):
        self._mark_event(
            hotfix_event,
            status=fallback_status or 'report_generated',
            report=row,
            build_num=report.get('build_num') or '',
            build_str=report.get('build_str') or '',
            table_count=int(report.get('table_count') or 0),
            entry_count=int(report.get('entry_count') or 0),
            changed_tables_json=report.get('changed_tables_json') or '',
            summary_title=(report.get('summary_title') or '')[:255],
            error_message=fallback_error,
        )

        # Only verified complete source facts may advance this region's cursor.
        state_update_fields = [
            'hotfix_last_event_at',
            'hotfix_last_event_status',
        ]
        if advance_cursor:
            st.hotfix_push_id = hotfix_event.to_push
            st.hotfix_region_id = hotfix_event.region_id
            state_update_fields[:0] = ['hotfix_push_id', 'hotfix_region_id']
        st.hotfix_last_run_status = 'failed' if fallback_status else 'success'
        state_update_fields.append('hotfix_last_run_status')
        st.hotfix_last_event_at = now
        st.hotfix_last_event_status = (
            ('init_has_update_fallback' if is_init else 'has_update_fallback')
            if fallback_status else
            ('has_class_change' if int(report.get('class_spell_count') or 0) > 0 else
             ('init_has_update' if is_init else 'has_update'))
        )
        if not fallback_status:
            st.hotfix_report_url = report.get('report_url') or ''
            st.hotfix_wago_url = hotfix_event.wago_url
            st.hotfix_spell_count = int(report.get('class_spell_count') or 0)
            st.hotfix_class_count = int(report.get('class_class_count') or 0)
            st.hotfix_summary_title = (report.get('summary_title') or '')[:255]
            state_update_fields += ['hotfix_report_url', 'hotfix_wago_url', 'hotfix_spell_count',
                                    'hotfix_class_count', 'hotfix_summary_title']
        st.save(update_fields=state_update_fields)

    def _hotfix_day_key(self, dt):
        try:
            d = timezone.localtime(dt).date()
        except Exception:
            d = (dt or timezone.now()).date()
        return d.strftime('%Y%m%d')

    def _reset_hotfix_daily_state(self, branch, day_key):
        p = self._hotfix_daily_state_fullpath(branch, day_key)
        if not p:
            return False
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception:
            return False
        return True

    def _hotfix_daily_state_fullpath(self, branch, day_key):
        rel_path = f"portal/reports/wow_hotfix_state_{branch}_{self.locale}_{day_key}.json"
        base_dir = str(getattr(settings, 'BASE_DIR', '') or '')
        static_dir = os.path.join(base_dir, 'static') if base_dir else os.path.join(os.getcwd(), 'static')
        full_path = os.path.join(static_dir, rel_path)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        return full_path

    def _hotfix_url(self, build_num='', push_id=0, locale=''):
        locale = (locale or '').strip()
        build_num = str(build_num or '').strip()
        search = f'{locale} {int(push_id)}'.strip() if push_id else build_num or locale
        return f'https://wago.tools/hotfixes?{urlencode({"search": search})}' if search else 'https://wago.tools/hotfixes'

    def _build_hotfix_fallback_report(
        self,
        *,
        branch,
        current_build,
        from_push,
        to_push,
        locale='',
        region_id=0,
        reason='',
        source_report=None,
    ):
        """
        Wago 已确认出现新 push，但明细抓取/汇总暂时不可用时，仍生成一份可追溯报告。

        这样 Dashboard 不会只看到状态变化却没有报告链接；报告里明确标记这是 fallback，
        并保留 Wago 原始筛选链接，后续可人工复核或由下一轮监控重新生成更完整内容。
        """
        locale = (locale or '').strip() or self.locale
        from_push = int(from_push or 0)
        to_push = int(to_push or 0)
        current_build = str(current_build or '').strip()
        source_report = source_report if isinstance(source_report, dict) else {}
        wago_url = self._hotfix_url(push_id=to_push, locale=locale)
        region_title = f'{wago_region_name(region_id)} · ' if region_id else ''
        summary_title = f"{region_title}Hotfix 更新已检测：push {from_push}→{to_push}（fallback 报告）"
        reason = str(reason or '').strip() or 'Wago 已检测到新的 hotfix push，但暂时无法生成完整明细报告。'
        now_text = timezone.localtime(timezone.now()).strftime('%Y-%m-%d %H:%M:%S %Z')
        table_count = int(source_report.get('table_count') or 0)
        entry_count = int(source_report.get('entry_count') or 0)
        changed_tables_json = source_report.get('changed_tables_json') or '[]'

        md_lines = [
            f"# {summary_title}",
            "",
            f"- 分支：{branch}",
            f"- 区域/语言：{locale}",
            f"- Build：{current_build}",
            f"- Push：{from_push} → {to_push}",
            f"- 生成时间：{now_text}",
            f"- Wago：{wago_url}",
            "",
            "## 状态说明",
            "",
            reason,
            "",
            "这说明监控已经确认 hotfix push 有更新；若当前报告缺少表级明细，优先以 Wago 链接作为原始数据源复核。",
        ]
        content_md = "\n".join(md_lines).strip() + "\n"

        region_part = f'_r{int(region_id)}' if region_id else ''
        rel_path = f"portal/reports/wow_hotfix_fallback_{branch}_{locale}{region_part}_{to_push}.html"
        base_dir = str(getattr(settings, 'BASE_DIR', '') or '')
        static_dir = os.path.join(base_dir, 'static') if base_dir else os.path.join(os.getcwd(), 'static')
        full_path = os.path.join(static_dir, rel_path)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)

        def esc(v):
            return html.escape(str(v or ''))

        html_text = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{esc(summary_title)}</title>
  <style>
    body {{ margin:0; padding:16px; font-family:ui-sans-serif,system-ui,-apple-system,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif; color:#172033; background:#f1f3f7; line-height:1.6; }}
    * {{ box-sizing:border-box; }} a {{ color:#5145b7; }}
    .hotfix-report {{ --line:#dfe3ea; --soft:#f7f8fa; max-width:1000px; margin:0 auto; background:#fff; border:1px solid var(--line); border-radius:16px; padding:24px; }}
    .hero {{ display:flex; justify-content:space-between; gap:18px; align-items:flex-start; padding-bottom:16px; border-bottom:1px solid var(--line); }}
    .kicker {{ display:block; color:#5b4fc4; font-size:12px; font-weight:800; }} h1 {{ margin:3px 0 0; font-size:28px; line-height:1.24; }}
    .meta {{ color:#667085; font-size:12px; margin-top:8px; display:flex; flex-wrap:wrap; gap:7px 13px; }} .source-link {{ min-height:40px; display:inline-flex; align-items:center; white-space:nowrap; border:1px solid var(--line); border-radius:10px; padding:7px 11px; font-weight:750; text-decoration:none; }}
    .summary {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; margin:14px 0; }} .metric {{ border:1px solid var(--line); background:var(--soft); border-radius:12px; padding:10px 12px; }} .metric span {{ display:block; color:#667085; font-size:11px; }} .metric strong {{ display:block; font-size:20px; }}
    .impact-overview {{ border:1px solid var(--line); border-radius:14px; background:var(--soft); padding:14px; margin:14px 0; }} .impact-overview h2 {{ margin:2px 0 5px; font-size:20px; }} .impact-overview p {{ margin:0; color:#667085; font-size:13px; }}
    .box {{ border:1px solid #e6c85e; background:#fff7dc; color:#5f4500; border-radius:10px; padding:12px 14px; margin:14px 0; }} .box h2 {{ margin:0 0 6px; font-size:17px; }} .box p {{ margin:5px 0; }}
    code {{ background:#f1f3f7; padding:1px 6px; border-radius:4px; }}
    @media(max-width:640px) {{ body{{padding:8px}} .hotfix-report{{padding:14px;border-radius:12px}} .hero{{display:block}} .source-link{{margin-top:10px;min-height:44px}} }}
    @media(prefers-color-scheme:dark) {{ body{{background:#211e1b;color:#f4f1ed}} .hotfix-report{{--line:rgba(154,141,128,.42);--soft:#27231f;background:#302b26;box-shadow:none}} .meta,.impact-overview p,.metric span{{color:#b8afa6}} .box{{background:rgba(154,103,0,.24);color:#f4cc72}} code{{background:#27231f}} }}
  </style>
</head>
<body>
  <main class="hotfix-report hotfix-report-fallback">
    <header class="hero"><div><span class="kicker">Wago Hotfix 影响报告 · 数据待补全</span><h1>{esc(summary_title)}</h1><div class="meta"><span>分支：{esc(branch)}</span><span>区域/语言：{esc(locale)}</span><span>Build：{esc(current_build)}</span><span>Push：{from_push} → {to_push}</span><span>生成时间：{esc(now_text)}</span></div></div><a class="source-link" href="{esc(wago_url)}" target="_blank" rel="noreferrer">核对 Wago 原始列表</a></header>
    <div class="summary"><div class="metric"><span>当前已知 DB2 表</span><strong>{table_count}</strong></div><div class="metric"><span>当前已知记录</span><strong>{entry_count}</strong></div></div>
    <section class="impact-overview"><span class="kicker">先看状态，再核对来源</span><h2>影响范围暂时无法可靠还原</h2><p>系统已确认新的 Hotfix push，但表级明细或当前 build 数据还不完整，因此不会猜测受影响对象，也不会给出增强或削弱结论。</p></section>
    <div class="box"><h2>Fallback 状态说明</h2><p>{esc(reason)}</p><p>本次事件已经记录。明细补全前，请通过上方 Wago 原始列表复核；下一轮监控仍可重新生成完整的影响报告。</p></div>
  </main>
</body>
</html>
"""
        try:
            with open(full_path, 'w', encoding='utf-8') as f:
                f.write(html_text)
            content_html_path = rel_path
            report_url = f"/portal/reports/{rel_path[len('portal/reports/'):] if rel_path.startswith('portal/reports/') else rel_path}"
        except Exception:
            content_html_path = ''
            report_url = ''

        return {
            'branch': branch,
            'locale': locale,
            'build_num': current_build,
            'build_str': current_build,
            'from_push': from_push,
            'to_push': to_push,
            'summary_title': summary_title,
            'content_md': content_md,
            'content_html_path': content_html_path,
            'report_url': report_url,
            'wago_url': wago_url,
            'changed_tables_json': changed_tables_json,
            'table_count': table_count,
            'entry_count': entry_count,
            'region_id': int(region_id or 0),
            'collection_complete': False,
            'source_facts_json': '',
            'class_content_html_path': '',
            'class_spell_count': 0,
            'class_class_count': 0,
            'class_unresolved_count': 0,
        }

    def _extract_build_number(self, build_str):
        build_str = str(build_str or '').strip()
        if not build_str:
            return ''
        parts = [x.strip() for x in build_str.split('.') if x.strip()]
        if not parts:
            return ''
        last = parts[-1]
        return last if last.isdigit() else ''

    def _to_int(self, v, default=0):
        try:
            return int(str(v).strip() or str(default))
        except Exception:
            return int(default or 0)

    def _load_state_ext(self, st):
        raw = getattr(st, 'ext', '') or ''
        if not raw:
            return {}
        try:
            obj = json.loads(raw)
        except Exception:
            return {}
        return obj if isinstance(obj, dict) else {}

    def _fetch_latest_hotfix_push_id(self, *, locale='', region_id=0, current_build='', after_push=0):
        if current_build:
            build_num = self._extract_build_number(current_build)
            if not build_num:
                raise WagoDiffUnavailable(f'Hotfix discovery requires exact current build: {current_build}')
            # Wago's created_at sort is not unique: its wide search cannot be
            # completely paginated. These pages only supply an observed upper
            # candidate; every intervening push is collected separately below.
            max_pages = max(1, min(200, int(getattr(settings, 'WAGO_HOTFIX_DISCOVERY_MAX_PAGES', 8) or 8)))
            search = f'{locale} % {build_num}' if locale else build_num
            candidate = 0
            expected_total = None
            source_ids = {}
            exhausted = False
            for page in range(1, max_pages + 1):
                url = 'https://wago.tools/hotfixes?' + urlencode({'search': search, 'page': page})
                props = self._extract_inertia_props(self._http_get_text(url, timeout=max(60, self.http_timeout)))
                payload = props.get('hotfixes') if isinstance(props, dict) else None
                try:
                    total = int(payload['total'])
                    current = int(payload['current_page'])
                    last = int(payload['last_page'])
                    per_page = int(payload['per_page'])
                    data = payload['data']
                except (KeyError, ValueError, TypeError):
                    raise WagoDiffUnavailable(f'Hotfix candidate page {page} missing metadata')
                if (not isinstance(data, list) or current != page or last < page or per_page < 1
                        or len(data) > per_page or (expected_total is not None and expected_total != total)):
                    raise WagoDiffUnavailable(f'Hotfix candidate page {page} inconsistent')
                expected_total = total
                for row in data:
                    if not isinstance(row, dict) or self._to_int(row.get('id')) <= 0:
                        raise WagoDiffUnavailable(f'Hotfix candidate page {page} invalid source ID')
                    rid = int(row['id'])
                    if rid in source_ids and source_ids[rid] != row:
                        raise WagoDiffUnavailable(f'Hotfix candidate duplicate source ID={rid}')
                    source_ids[rid] = row
                    if (self._to_int(row.get('region_id')) == int(region_id)
                            and str(row.get('locale') or '') == locale
                            and str(row.get('build') or '') == build_num):
                        candidate = max(candidate, self._to_int(row.get('push_id')))
                # This is an observed candidate, not a complete/latest watermark.
                # Once it advances the cursor, exact per-push collection supplies
                # completeness. Do not let unrelated unstable history block it.
                if candidate > after_push:
                    return candidate
                if page == last:
                    exhausted = True
                    break
            if candidate <= 0:
                if exhausted:
                    if len(source_ids) != expected_total:
                        raise WagoDiffUnavailable(f'Hotfix candidate pages incomplete: {build_num} region={region_id}')
                    return max(after_push, 0)
                raise WagoDiffUnavailable(f'Hotfix candidate not observed in bounded build search: {build_num} region={region_id}')
            return candidate
        max_pages = int(getattr(settings, 'WAGO_HOTFIX_MAX_PAGES', 8) or 8)
        locale = (locale or '').strip()
        region_id = self._to_int(region_id or 0)
        latest = 0
        for page in range(1, max_pages + 1):
            raw = self._fetch_hotfix_page_data(page=page, search=locale) or []
            if not raw:
                break
            for row in raw:
                if region_id and self._to_int((row or {}).get('region_id') or 0) != region_id:
                    continue
                if locale and str((row or {}).get('locale') or '') != locale:
                    continue
                latest = max(latest, self._to_int((row or {}).get('push_id') or 0))
        return latest

    def _fetch_prev_hotfix_push_id(self, latest_push, *, locale='', region_id=0):
        latest_push = self._to_int(latest_push or 0)
        if latest_push <= 0:
            return 0
        max_pages = int(getattr(settings, 'WAGO_HOTFIX_MAX_PAGES', 8) or 8)
        locale = (locale or '').strip()
        region_id = self._to_int(region_id or 0)
        seen = set()
        found = []
        for page in range(1, max_pages + 1):
            raw = self._fetch_hotfix_page_data(page=page, search=locale) or []
            if not raw:
                break
            for r in raw:
                if region_id and self._to_int((r or {}).get('region_id') or 0) != region_id:
                    continue
                if locale and str((r or {}).get('locale') or '') != locale:
                    continue
                pid = self._to_int((r or {}).get('push_id') or 0)
                if pid <= 0 or pid in seen:
                    continue
                seen.add(pid)
                found.append(pid)
        for pid in sorted(found, reverse=True):
            if pid < latest_push:
                return pid
        return 0

    _chrome_driver = None

    def _get_chrome_driver(self):
        if self.__class__._chrome_driver is not None:
            return self.__class__._chrome_driver
        try:
            from core.chromeheadless import ChromeDriver
            self.__class__._chrome_driver = ChromeDriver()
        except Exception as e:
            logger.warning(f"[WagoSkillDiff] ChromeDriver init failed: {e}")
            self.__class__._chrome_driver = False
        return self.__class__._chrome_driver

    def _fetch_hotfix_page_data_via_browser(self, search='', page=1):
        try:
            page = int(page or 1)
        except Exception:
            page = 1
        page = max(1, page)
        search = (search or '').strip()

        driver_obj = self._get_chrome_driver()
        if not driver_obj:
            return []

        params = []
        if search:
            params.append(f"search={search}")
        if page > 1:
            params.append(f"page={page}")
        qs = '&'.join(params)
        url = f"https://wago.tools/hotfixes?{qs}" if qs else "https://wago.tools/hotfixes"

        try:
            rows = self._browser_fetch_with_stability(driver_obj, url, search)
            return rows
        except Exception as e:
            logger.warning(f"[WagoSkillDiff] browser fetch failed: {e}")
            try:
                driver_obj.close_driver()
            except Exception:
                pass
            self.__class__._chrome_driver = None
            try:
                driver_obj2 = self._get_chrome_driver()
                if not driver_obj2:
                    return []
                return self._browser_fetch_with_stability(driver_obj2, url, search)
            except Exception as e2:
                logger.warning(f"[WagoSkillDiff] browser retry also failed: {e2}")
                return []

    def _browser_fetch_with_stability(self, driver_obj, url, search=''):
        import time as _t
        driver_obj.driver.get(url)
        driver_obj.driver.wait.load_start()
        try:
            driver_obj.driver.wait.eles_loaded('css:td', timeout=15)
        except Exception:
            pass

        prev_count = -1
        stable = 0
        deadline = _t.time() + 15
        while _t.time() < deadline:
            try:
                trs = driver_obj.driver.eles('css:tbody tr', timeout=1)
                count = len(trs) if trs else 0
                locale_ok = True
                if search and count > 0:
                    try:
                        first_locale = trs[0].eles('css:td')[6].text if len(trs[0].eles('css:td')) > 6 else ''
                        locale_ok = (first_locale or '').strip().lower() == search.lower()
                    except Exception:
                        locale_ok = False
                if count > 0 and count == prev_count and locale_ok:
                    stable += 1
                    if stable >= 2:
                        break
                else:
                    stable = 0
                prev_count = count
            except Exception:
                stable = 0
            _t.sleep(0.5)

        rows = []
        trs = driver_obj.driver.eles('css:tbody tr', timeout=5)
        for tr in (trs or []):
            tds = tr.eles('css:td')
            if len(tds) < 8:
                continue
            push_id = self._to_int(tds[0].text.strip() if tds[0].text else 0)
            table_name = (tds[1].text or '').strip()
            record_id = self._to_int(tds[2].text.strip() if tds[2].text else 0)
            build = (tds[3].text or '').strip()
            status = (tds[4].text or '').strip()
            region_raw = (tds[5].text or '').strip()
            locale = (tds[6].text or '').strip()
            first_seen_at = (tds[7].text or '').strip()

            row_region_id = 0
            region_name = ''
            if region_raw.isdigit():
                row_region_id = int(region_raw)
            elif region_raw:
                region_name = region_raw
                try:
                    row_region_id = wago_region_id(region_raw)
                except Exception:
                    row_region_id = 0

            rows.append({
                'push_id': push_id,
                'table_name': table_name,
                'record_id': record_id,
                'build': build,
                'status': status,
                'region_id': row_region_id,
                'region': region_name or (str(row_region_id) if row_region_id > 0 else ''),
                'locale': locale,
                'first_seen_at': first_seen_at,
            })
        return rows

    def _fetch_hotfix_page_data(self, build_num='', page=1, *, search=''):
        search = (search or '').strip()
        if search:
            # 优先走浏览器（对部分反爬更稳）；但如果 Chrome 不可用/抓取失败，要有 HTTP 兜底，
            # 否则 hotfix 流程会出现 “latest_push=0” 从而导致状态异常。
            rows = self._fetch_hotfix_page_data_via_browser(search=search, page=page) or []
            if rows:
                return rows
        build_num = str(build_num or '').strip()
        try:
            page = int(page or 1)
        except Exception:
            page = 1
        page = max(1, page)
        # OpenAI / Inertia props 页面解析（无需 Chrome）
        if build_num and search:
            url = f"https://wago.tools/hotfixes?filter%5Bbuild%5D={build_num}&filter%5Blocale%5D={search}&page={page}"
        elif build_num:
            url = f"https://wago.tools/hotfixes?filter%5Bbuild%5D={build_num}&page={page}"
        elif search:
            url = f"https://wago.tools/hotfixes?filter%5Blocale%5D={search}&page={page}"
        else:
            url = f"https://wago.tools/hotfixes?page={page}"
        text = self._http_get_text(url, timeout=max(60, self.http_timeout))
        if not text:
            return []
        props = self._extract_inertia_props(text)
        payload = props.get('hotfixes') or {}
        data = []
        if isinstance(payload, dict):
            data = payload.get('data') or []
        return data if isinstance(data, list) else []

    def _fetch_hotfix_rows(self, build_num='', page=1, push_id=0, *, locale=''):
        locale = (locale or '').strip()
        push_id = self._to_int(push_id or 0)
        search = locale
        raw = self._fetch_hotfix_page_data(build_num, page=page, search=search) or []
        if not raw:
            return []
        out = []
        for r in raw:
            if push_id > 0 and self._to_int((r or {}).get('push_id') or 0) != push_id:
                continue
            out.append(r)
        return out

    def _fetch_hotfix_push_rows(self, push_id, *, region_id, locale, build_number=None):
        checkpoints = getattr(self, '_hotfix_push_checkpoints', None)
        proof = {}
        try:
            rows = collect_hotfix_push_rows(
                self._http_get_text, self._extract_inertia_props, push_id,
                region_id=region_id, locale=locale, build_number=build_number,
                max_pages=int(getattr(settings, 'WAGO_HOTFIX_PUSH_MAX_PAGES', 40) or 40),
                timeout=max(60, self.http_timeout),
                checkpoint=checkpoints.load(push_id) if checkpoints is not None else None,
                proof=proof,
                max_queries=_positive_setting('WAGO_HOTFIX_MAX_PREFIX_QUERIES', DEFAULT_PUSH_MAX_QUERIES),
            )
            if checkpoints is not None:
                checkpoints.save(push_id, proof)
                logger.info('[WagoSkillDiffMonitor] verified push=%s checkpoint_reused=%s source_total=%s',
                            push_id, proof.get('reused', False), proof.get('total'))
            return rows
        except HotfixSourceIncomplete as exc:
            raise WagoDiffUnavailable(str(exc)) from exc

    def _full_hotfix_source_build(self, source, current_build):
        short = str((source or {}).get('build') or '').strip()
        if not short.isdigit():
            return ''
        if short == self._extract_build_number(current_build):
            return current_build
        cache = getattr(self, '_build_versions_cache', None) or {}
        versions = cache.get('versions') or []
        if not versions:
            text = self._http_get_text('https://wago.tools/builds-diff', timeout=max(60, self.http_timeout))
            versions = (self._extract_inertia_props(text or '') or {}).get('versions') or []
            if isinstance(versions, list) and versions:
                self._build_versions_cache = {'ts': timezone.now().timestamp(), 'versions': versions}
        matches = {str(version) for version in versions if self._extract_build_number(version) == short}
        return next(iter(matches)) if len(matches) == 1 else ''

    @classmethod
    def _needs_spell_history_recovery(cls, table_name):
        name = str(table_name or '').strip().lower()
        if not name.startswith('spell'):
            return False
        if name in ('spellscript', 'spellscripttext') or name.startswith('spellvisual'):
            return False
        return True

    def _resolve_hotfix_facts(self, rows, *, db2_build, interval_only=False, recover_spell_history=False,
                              prefer_narrow_history=False):
        schema_cache = {}
        # Share complete raw searches (and exhausted failures) only in this
        # resolution; the next resolution may retry a transient failure.
        history_search_cache = {}
        interval_history = {}
        if interval_only:
            for row in rows:
                key = hotfix_record_identity(row)
                interval_history.setdefault(key, []).append(row)

        def schema_for(source):
            version = self._full_hotfix_source_build(source, db2_build)
            if not version:
                return None
            key = (source['table_name'].lower(), version)
            if key not in schema_cache:
                candidate = self._fetch_db2_row_by_id(
                    source['table_name'], version, int(source['record_id']),
                )
                if not candidate and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', source['table_name']):
                    url = f"https://wago.tools/db2/{source['table_name']}?" + urlencode({
                        'build': version, 'locale': source['locale'],
                    })
                    props = self._extract_inertia_props(self._http_get_text(url, timeout=max(60, self.http_timeout)))
                    filters = props.get('filters') or {} if isinstance(props, dict) else {}
                    payload = props.get('data') or props.get('entries') or {} if isinstance(props, dict) else {}
                    records = payload.get('data') if isinstance(payload, dict) else payload
                    if (isinstance(records, list) and records and isinstance(records[0], dict)
                            and str(filters.get('build') or '') == version
                            and str(filters.get('locale') or '') == source['locale']):
                        candidate = records[0]
                schema_cache[key] = candidate if isinstance(candidate, dict) and 'ID' in candidate else None
            return schema_cache[key]

        def previous_for(source):
            key = hotfix_record_identity(source)
            if interval_only:
                # 补报告优先使用完整区间内的前态；仅为技能表按需向前查找，
                # 避免为道具、地图等无关记录启动大量历史请求。
                previous = previous_hotfix_row(interval_history.get(key, []), source)
                if previous is not None or not (recover_spell_history and self._needs_spell_history_recovery(key[2])):
                    return previous
            if prefer_narrow_history or key not in self._hotfix_history_cache:
                try:
                    history = collect_hotfix_record_history(
                        self._http_get_text, self._extract_inertia_props, key[3],
                        table_name=key[2], region_id=key[0], locale=key[1],
                        build_number=int(key[4]),
                        max_pages=int(getattr(settings, 'WAGO_HOTFIX_HISTORY_MAX_PAGES', 40) or 40),
                        timeout=max(60, self.http_timeout),
                        search_cache=history_search_cache,
                        prefer_narrow=prefer_narrow_history,
                        target=source if prefer_narrow_history else None,
                    )
                except (HotfixSourceIncomplete, WagoHotfixRateLimited, OSError, requests.RequestException) as exc:
                    if prefer_narrow_history:
                        raise HotfixHistoryTargetUnverified(str(exc)) from exc
                    logger.warning('[WagoSkillDiffMonitor] Hotfix predecessor unresolved: %s', exc)
                    return None
                if prefer_narrow_history:
                    return previous_hotfix_row(history, source)
                self._hotfix_history_cache[key] = history
            return previous_hotfix_row(self._hotfix_history_cache[key], source)

        facts = build_hotfix_facts(rows, schema_for=schema_for, previous_for=previous_for)
        for fact in facts:
            if fact['after_verified']:
                version = self._full_hotfix_source_build(fact['source'], db2_build)
                if not version:
                    raise WagoDiffUnavailable('Hotfix decoded source build lost its verified identity')
                fact['source_build'] = version
                if fact.get('before_source'):
                    fact['before_source_build'] = self._full_hotfix_source_build(fact['before_source'], db2_build)
        return facts

    def _load_hotfix_set_specs(self, build):
        result = {}
        for row in self._iter_db2_csv_rows('ItemSetSpell', build):
            spell_id, spec_id, set_id, threshold = (
                self._to_int(row.get(field)) for field in ('SpellID', 'ChrSpecID', 'ItemSetID', 'Threshold')
            )
            if spell_id > 0 and spec_id > 0 and set_id > 0 and threshold > 0:
                result.setdefault(spell_id, set()).add(spec_id)
        return result

    @staticmethod
    def _hotfix_max_push_span():
        return max(1, int(getattr(settings, 'WAGO_HOTFIX_MAX_PUSH_SPAN', 512) or 512))

    def _collect_hotfix_interval_rows(self, from_push, to_push, *, region_id, locale, build_number=None):
        from_push, to_push = int(from_push), int(to_push)
        if to_push <= from_push:
            return []
        max_span = self._hotfix_max_push_span()
        if to_push - from_push > max_span:
            raise WagoDiffUnavailable(f'Hotfix push span limit: {from_push}→{to_push} > {max_span}')
        max_entries = max(1, int(getattr(settings, 'WAGO_HOTFIX_MAX_ENTRIES', 4000) or 4000))
        rows = []
        from botend.services.wago_push_checkpoint import PushCheckpoints
        previous = getattr(self, '_hotfix_push_checkpoints', None)
        self._hotfix_push_checkpoints = PushCheckpoints(
            from_push=from_push, to_push=to_push, region_id=region_id, locale=locale,
            build_number=build_number,
            max_pages=int(getattr(settings, 'WAGO_HOTFIX_PUSH_MAX_PAGES', 40) or 40),
        )
        try:
            for push_id in range(from_push + 1, to_push + 1):
                # The shared push cursor covers all builds; dropping old-build
                # rows here would permanently skip facts when that cursor advances.
                scope = {'build_number': build_number} if build_number is not None else {}
                rows.extend(self._fetch_hotfix_push_rows(push_id, region_id=region_id, locale=locale, **scope))
                if len(rows) > max_entries:
                    raise WagoDiffUnavailable(f'Hotfix entry limit: {len(rows)} > {max_entries}')
        finally:
            self._hotfix_push_checkpoints = previous
        return sorted(rows, key=lambda row: (int(row['push_id']), int(row['id'])))

    def _load_hotfix_daily_state(self, branch, day_key):
        p = self._hotfix_daily_state_fullpath(branch, day_key)
        if not p or not os.path.exists(p):
            return {}
        try:
            with open(p, 'r', encoding='utf-8') as f:
                obj = json.loads(f.read() or '{}')
        except Exception:
            return {}
        return obj if isinstance(obj, dict) else {}

    def _save_hotfix_daily_state(self, branch, day_key, state):
        p = self._hotfix_daily_state_fullpath(branch, day_key)
        if not p:
            return False
        try:
            with open(p, 'w', encoding='utf-8') as f:
                f.write(json.dumps(state or {}, ensure_ascii=False))
        except Exception:
            return False
        return True

    def _generate_hotfix_daily_report(self, branch, current_build, build_num, day_key, base_from_push, delta_from_push, delta_to_push):
        state = self._load_hotfix_daily_state(branch, day_key)
        delta = self._generate_hotfix_delta(
            branch=branch,
            current_build=current_build,
            build_num=build_num,
            from_push=delta_from_push,
            to_push=delta_to_push,
        )
        if not delta:
            return None

        merged = self._merge_hotfix_daily_state(
            state=state,
            branch=branch,
            current_build=current_build,
            day_key=day_key,
            base_from_push=base_from_push,
            to_push=delta_to_push,
            delta=delta,
        )
        self._save_hotfix_daily_state(branch, day_key, merged)

        spell_changes = self._build_spell_changes_from_hotfix_state(merged)
        if not spell_changes:
            return None

        class_names = self._load_chr_classes(current_build)
        spec_meta = self._load_chr_specialization_meta(current_build)
        spec_to_class = {sid: meta.get('class_id') for sid, meta in (spec_meta or {}).items() if meta.get('class_id')}
        spell_to_specs = self._load_specialization_spells(current_build)
        if not spec_to_class or not spell_to_specs:
            return None

        snap_spells = {}
        spell_ids = sorted(set(int(x) for x in spell_changes.keys()))
        for r in WowSpellSnapshot.objects.filter(branch=branch, locale=self.locale, spell_id__in=spell_ids).values('spell_id', 'name', 'description', 'aura_description'):
            sid = int(r.get('spell_id') or 0)
            if sid <= 0:
                continue
            snap_spells[sid] = {
                'name': r.get('name') or '',
                'description': r.get('description') or '',
                'aura_description': r.get('aura_description') or '',
            }

        server_title = self._branch_title(branch)
        class_spell_counts = {}
        for sid in spell_changes.keys():
            specs = spell_to_specs.get(sid) or []
            cids = set()
            for spid in specs:
                cid = spec_to_class.get(spid)
                if cid:
                    cids.add(cid)
            for cid in cids:
                class_spell_counts[cid] = int(class_spell_counts.get(cid) or 0) + 1

        changed_tables = set((merged or {}).get('changed_tables') or [])
        summary_title = ''
        if len(spell_changes) > 0:
            zh_name_lookup = self._ensure_spell_names_zh(branch, current_build, list(spell_changes.keys()))
            samples = self._extract_summary_samples(spell_changes, snap_spells, max_samples=10, name_lookup=zh_name_lookup)
            summary_title = self._glm_summary_title(class_spell_counts, len(spell_changes), changed_tables, samples=samples) or self._heuristic_summary_title(class_spell_counts, len(spell_changes), changed_tables, samples=samples)

        from_push_id = int((merged or {}).get('from_push_id') or base_from_push or 0)
        to_push_id = int((merged or {}).get('to_push_id') or delta_to_push or 0)
        display_from = f"{current_build} Hotfix({day_key})#{from_push_id}"
        display_to = f"{current_build} Hotfix({day_key})#{to_push_id}"
        from_build_key = f"{current_build}-hfd{day_key}-from{from_push_id}"
        to_build_key = f"{current_build}-hfd{day_key}"

        content_md = f"# {summary_title or (server_title + ' 职业技能变更报告')}\n\n- 版本：{display_from} → {display_to}\n- 技能数：{len(spell_changes)}\n"
        html_meta = self._write_html_report(
            branch=branch,
            server_title=server_title,
            from_build=from_build_key,
            to_build=to_build_key,
            display_from_build=display_from,
            display_to_build=display_to,
            class_names=class_names,
            spec_meta=spec_meta,
            spell_to_specs=spell_to_specs,
            spec_to_class=spec_to_class,
            spell_changes=spell_changes,
            data_build=current_build,
        )
        content_html_path = (html_meta or {}).get('path') or ''
        class_count = int((html_meta or {}).get('class_count') or 0)
        return {
            'summary_title': summary_title or '',
            'from_build': from_build_key,
            'to_build': to_build_key,
            'display_from_build': display_from,
            'display_to_build': display_to,
            'content_md': content_md,
            'content_html_path': content_html_path or '',
            'changed_tables_json': json.dumps(sorted(changed_tables), ensure_ascii=False),
            'spell_count': len(spell_changes),
            'class_count': class_count,
            'from_push_id': from_push_id,
            'to_push_id': to_push_id,
        }

    def _merge_hotfix_daily_state(self, state, branch, current_build, day_key, base_from_push, to_push, delta):
        out = state if isinstance(state, dict) else {}
        out['branch'] = branch
        out['locale'] = self.locale
        out['day_key'] = day_key
        out['current_build'] = current_build
        out['from_push_id'] = int(out.get('from_push_id') or base_from_push or 0)
        out['to_push_id'] = int(to_push or 0)
        out['changed_tables'] = sorted(set((out.get('changed_tables') or []) + (delta.get('changed_tables') or [])))
        spells = out.get('spells') or {}
        if not isinstance(spells, dict):
            spells = {}
        delta_spells = delta.get('spells') or {}
        if not isinstance(delta_spells, dict):
            delta_spells = {}
        for sid, entry in delta_spells.items():
            sid = str(sid).strip()
            if not sid:
                continue
            se = spells.get(sid) or {}
            if not isinstance(se, dict):
                se = {}
            sdiffs = se.get('diffs') or {}
            if not isinstance(sdiffs, dict):
                sdiffs = {}
            ediffs = (entry or {}).get('diffs') or {}
            if not isinstance(ediffs, dict):
                ediffs = {}
            for tkey, recs in ediffs.items():
                tkey = (tkey or '').strip().lower()
                if not tkey:
                    continue
                trecs = sdiffs.get(tkey) or {}
                if not isinstance(trecs, dict):
                    trecs = {}
                if not isinstance(recs, dict):
                    recs = {}
                for rid, payload in recs.items():
                    rid = str(rid).strip()
                    if not rid:
                        continue
                    pr = trecs.get(rid) or {}
                    if not isinstance(pr, dict):
                        pr = {}
                    pr['action'] = (payload or {}).get('action') or pr.get('action') or ''
                    if (payload or {}).get('meta') is not None:
                        pr['meta'] = (payload or {}).get('meta')
                    fields = pr.get('fields') or {}
                    if not isinstance(fields, dict):
                        fields = {}
                    pfields = (payload or {}).get('fields') or {}
                    if not isinstance(pfields, dict):
                        pfields = {}
                    for fname, fv in pfields.items():
                        fname = str(fname).strip()
                        if not fname:
                            continue
                        cur = fields.get(fname) or {}
                        if not isinstance(cur, dict):
                            cur = {}
                        if 'before' not in cur:
                            cur['before'] = (fv or {}).get('before') or ''
                        cur['after'] = (fv or {}).get('after') or ''
                        fields[fname] = cur
                    pr['fields'] = fields
                    trecs[rid] = pr
                sdiffs[tkey] = trecs
            se['diffs'] = sdiffs
            spells[sid] = se
        out['spells'] = spells
        return out

    def _build_spell_changes_from_hotfix_state(self, state):
        spells = (state or {}).get('spells') or {}
        if not isinstance(spells, dict):
            return {}
        out = {}
        for sid, se in spells.items():
            try:
                spell_id = int(str(sid).strip() or '0')
            except Exception:
                spell_id = 0
            if spell_id <= 0 or not isinstance(se, dict):
                continue
            diffs_by_table = {}
            tables = set()
            sdiffs = se.get('diffs') or {}
            if not isinstance(sdiffs, dict):
                continue
            for tkey, trecs in sdiffs.items():
                tkey = (tkey or '').strip().lower()
                if not tkey or not isinstance(trecs, dict):
                    continue
                payloads = []
                for rid, pr in trecs.items():
                    if not isinstance(pr, dict):
                        continue
                    try:
                        pid = int(str(rid).strip() or '0')
                    except Exception:
                        pid = 0
                    fields = pr.get('fields') or {}
                    if not isinstance(fields, dict):
                        continue
                    flist = []
                    for fname, fv in fields.items():
                        if not isinstance(fv, dict):
                            continue
                        b = str(fv.get('before') or '')
                        a = str(fv.get('after') or '')
                        if b == a:
                            continue
                        flist.append({'field': fname, 'before': b, 'after': a})
                    flist = self._filter_diff_fields(tkey, flist)
                    if not flist:
                        continue
                    payload = {'id': pid, 'action': (pr.get('action') or '').strip(), 'fields': flist}
                    meta = pr.get('meta')
                    if meta is not None:
                        payload['meta'] = meta
                    payloads.append(payload)
                if payloads:
                    diffs_by_table[tkey] = payloads
                    tables.add(tkey)
            if diffs_by_table:
                out[spell_id] = {'tables': tables, 'diffs': diffs_by_table}
        return out

    def _generate_hotfix_delta(self, branch, current_build, from_push, to_push, *, locale=''):
        max_pages = int(getattr(settings, 'WAGO_HOTFIX_MAX_PAGES', 8) or 8)
        max_pushes = int(getattr(settings, 'WAGO_HOTFIX_MAX_PUSHES', 20) or 20)
        max_entries = int(getattr(settings, 'WAGO_HOTFIX_MAX_ENTRIES', 2000) or 2000)

        hotfix_rows = []
        push_ids = set()
        locale = (locale or '').strip()
        search = locale
        page = 1
        while page <= max_pages and len(hotfix_rows) < max_entries:
            raw = self._fetch_hotfix_page_data(page=page, search=search) or []
            if not raw:
                break
            min_pid = 0
            for r in raw:
                pid = self._to_int((r or {}).get('push_id') or 0)
                if pid <= 0:
                    continue
                if min_pid <= 0 or pid < min_pid:
                    min_pid = pid
                if locale and (str((r or {}).get('locale') or '').strip() or '') != locale:
                    continue
                if pid <= int(from_push or 0):
                    continue
                if int(to_push or 0) > 0 and pid > int(to_push or 0):
                    continue
                hotfix_rows.append(r)
                push_ids.add(pid)
                if len(hotfix_rows) >= max_entries:
                    break
            if min_pid > 0 and min_pid <= int(from_push or 0):
                break
            page += 1

        if not hotfix_rows:
            return None

        push_sorted = sorted(push_ids)
        if max_pushes > 0 and len(push_sorted) > max_pushes:
            keep = set(push_sorted[-max_pushes:])
            hotfix_rows = [r for r in hotfix_rows if self._to_int((r or {}).get('push_id') or 0) in keep]

        spec_meta = self._load_chr_specialization_meta(current_build)
        spec_to_class = {sid: meta.get('class_id') for sid, meta in (spec_meta or {}).items() if meta.get('class_id')}
        spell_to_specs = self._load_specialization_spells(current_build)
        if not spec_to_class or not spell_to_specs:
            return None

        spell_ids = set()
        effect_records = []
        changed_tables = set()
        for r in hotfix_rows:
            tkey = (str((r or {}).get('table_name') or '').strip() or '').lower()
            rid = self._to_int((r or {}).get('record_id') or 0)
            if not tkey or rid <= 0:
                continue
            if tkey not in self.core_tables:
                continue
            if tkey == 'spelleffect':
                row = self._fetch_db2_row_by_id('SpellEffect', current_build, rid)
                sid = self._extract_spell_id('spelleffect', row)
                if sid <= 0:
                    continue
                try:
                    eff_idx = int(str((row or {}).get('EffectIndex') or '0').strip() or '0')
                except Exception:
                    eff_idx = 0
                effect_records.append({'id': rid, 'spell_id': sid, 'effect_index': eff_idx})
                spell_ids.add(sid)
            else:
                spell_ids.add(rid)
            changed_tables.add(tkey)

        spell_ids = sorted(set(int(x) for x in spell_ids if int(x) > 0))
        if not spell_ids:
            return None

        filtered_spell_ids = []
        for sid in spell_ids:
            if self._spell_has_class(sid, spell_to_specs, spec_to_class, current_build):
                filtered_spell_ids.append(sid)
        spell_ids = filtered_spell_ids
        if not spell_ids:
            return None

        snap_spells = {}
        for sid in spell_ids:
            snap_spells[sid] = {}

        existing_spell_rows = {
            int(r.spell_id): r
            for r in WowSpellSnapshot.objects.filter(branch=branch, locale=self.locale, spell_id__in=spell_ids)
        }
        existing_eff_rows = {
            (int(r.spell_id), int(r.effect_index)): r
            for r in WowSpellEffectSnapshot.objects.filter(branch=branch, locale=self.locale, spell_id__in=spell_ids)
        }

        for sid in spell_ids:
            row = self._fetch_db2_row_by_id('SpellName', current_build, sid)
            n = (row.get('Name_lang') if isinstance(row, dict) else None)
            if n is not None:
                snap_spells.setdefault(sid, {})
                snap_spells[sid]['name'] = str(n)
            row = self._fetch_db2_row_by_id('SpellDescription', current_build, sid)
            if isinstance(row, dict):
                d = row.get('Description_lang')
                a = row.get('AuraDescription_lang')
                if d is not None:
                    snap_spells.setdefault(sid, {})
                    snap_spells[sid]['description'] = str(d)
                if a is not None:
                    snap_spells.setdefault(sid, {})
                    snap_spells[sid]['aura_description'] = str(a)

        snap_effects = {}
        for rec in effect_records:
            sid = int(rec.get('spell_id') or 0)
            if sid <= 0 or sid not in set(spell_ids):
                continue
            rid = int(rec.get('id') or 0)
            if rid <= 0:
                continue
            row = self._fetch_db2_row_by_id('SpellEffect', current_build, rid)
            if not isinstance(row, dict):
                continue
            try:
                eff_idx = int(str((row or {}).get('EffectIndex') or '0').strip() or '0')
            except Exception:
                eff_idx = int(rec.get('effect_index') or 0)
            key = (sid, int(eff_idx or 0))
            e = {}
            for k, nk in (('Effect', 'effect'), ('EffectAura', 'effect_aura'), ('EffectMiscValue_0', 'misc_value')):
                try:
                    e[nk] = int(str((row or {}).get(k) or '').strip() or '0')
                except Exception:
                    e[nk] = None
            bp = (row or {}).get('EffectBasePointsF')
            if bp is None or bp == '':
                bp = (row or {}).get('EffectBasePoints')
            coef = (row or {}).get('EffectBonusCoefficient')
            if coef is None or coef == '':
                coef = (row or {}).get('BonusCoefficientFromAP')
            if coef is None or coef == '':
                coef = (row or {}).get('Coefficient')
            pvp = (row or {}).get('PvpMultiplier')
            e['base_points'] = str(bp if bp is not None else '')
            e['coefficient'] = str(coef if coef is not None else '')
            e['pvp_multiplier'] = str(pvp if pvp is not None else '')
            snap_effects[key] = e

        spells = {}
        now = timezone.now()
        for sid in spell_ids:
            before = existing_spell_rows.get(sid)
            after = snap_spells.get(sid) or {}
            diffs = {}
            if 'name' in after:
                b = (before.name if before else '') or ''
                a = after.get('name') or ''
                flist = self._filter_diff_fields('spellname', [{'field': 'Name_lang', 'before': str(b), 'after': str(a)}])
                if flist:
                    diffs.setdefault('spellname', {}).setdefault(str(sid), {'action': 'changed', 'fields': {}})
                    for f in flist:
                        diffs['spellname'][str(sid)]['fields'][f.get('field')] = {'before': f.get('before') or '', 'after': f.get('after') or ''}
            for fk, label in (('description', 'Description_lang'), ('aura_description', 'AuraDescription_lang')):
                if fk in after:
                    b = (getattr(before, fk) if before else '') or ''
                    a = after.get(fk) or ''
                    flist = self._filter_diff_fields('spelldescription', [{'field': label, 'before': str(b), 'after': str(a)}])
                    if flist:
                        diffs.setdefault('spelldescription', {}).setdefault(str(sid), {'action': 'changed', 'fields': {}})
                        for f in flist:
                            diffs['spelldescription'][str(sid)]['fields'][f.get('field')] = {'before': f.get('before') or '', 'after': f.get('after') or ''}

            for (esid, eff_idx), patch in snap_effects.items():
                if esid != sid:
                    continue
                before_eff = existing_eff_rows.get((sid, eff_idx))
                fields = [
                    {'field': 'Effect', 'before': str(before_eff.effect) if before_eff and before_eff.effect is not None else '', 'after': str(patch.get('effect') if patch.get('effect') is not None else '')},
                    {'field': 'EffectAura', 'before': str(before_eff.effect_aura) if before_eff and before_eff.effect_aura is not None else '', 'after': str(patch.get('effect_aura') if patch.get('effect_aura') is not None else '')},
                    {'field': 'EffectBasePointsF', 'before': str((before_eff.base_points if before_eff else '') or ''), 'after': str(patch.get('base_points') or '')},
                    {'field': 'EffectBonusCoefficient', 'before': str((before_eff.coefficient if before_eff else '') or ''), 'after': str(patch.get('coefficient') or '')},
                    {'field': 'PvpMultiplier', 'before': str((before_eff.pvp_multiplier if before_eff else '') or ''), 'after': str(patch.get('pvp_multiplier') or '')},
                ]
                flist = self._filter_diff_fields('spelleffect', fields)
                if flist:
                    diffs.setdefault('spelleffect', {}).setdefault(str(eff_idx), {'action': 'changed', 'meta': {'EffectIndex': eff_idx}, 'fields': {}})
                    for f in flist:
                        diffs['spelleffect'][str(eff_idx)]['fields'][f.get('field')] = {'before': f.get('before') or '', 'after': f.get('after') or ''}

            if diffs:
                spells[str(sid)] = {'diffs': diffs}

        spell_objs = []
        for sid, patch in snap_spells.items():
            spell_objs.append(
                WowSpellSnapshot(
                    branch=branch,
                    locale=self.locale,
                    spell_id=sid,
                    name=(patch.get('name') or '')[:255],
                    description=patch.get('description') or '',
                    aura_description=patch.get('aura_description') or '',
                    snapshot_build=current_build,
                    updated_at=now,
                )
            )
        if spell_objs:
            self._bulk_upsert_snapshots(
                WowSpellSnapshot,
                spell_objs,
                unique_fields=['branch', 'locale', 'spell_id'],
                update_fields=['name', 'description', 'aura_description', 'snapshot_build', 'updated_at'],
            )

        if snap_effects:
            eff_objs = []
            for (sid, eff_idx), patch in snap_effects.items():
                eff_objs.append(
                    WowSpellEffectSnapshot(
                        branch=branch,
                        locale=self.locale,
                        spell_id=sid,
                        effect_index=eff_idx,
                        effect=patch.get('effect'),
                        effect_aura=patch.get('effect_aura'), misc_value=patch.get('misc_value'),
                        base_points=patch.get('base_points') or '',
                        coefficient=patch.get('coefficient') or '',
                        pvp_multiplier=patch.get('pvp_multiplier') or '',
                        snapshot_build=current_build,
                        updated_at=now,
                    )
                )
            self._bulk_upsert_snapshots(
                WowSpellEffectSnapshot,
                eff_objs,
                unique_fields=['branch', 'locale', 'spell_id', 'effect_index'],
                update_fields=['effect', 'effect_aura', 'misc_value', 'base_points', 'coefficient', 'pvp_multiplier', 'snapshot_build', 'updated_at'],
            )

        WowSpellSnapshotState.objects.update_or_create(
            branch=branch,
            locale=self.locale,
            defaults={'snapshot_build': current_build},
        )

        if not spells:
            return None

        return {
            'spells': spells,
            'changed_tables': sorted(changed_tables),
        }

    def _handle_build_change(self, st, from_build, to_build, is_init=False):
        """Backward-compatible wrapper: record a build event, then process it once."""
        event = self._record_build_event(st, from_build, to_build, is_init=is_init)
        if not event:
            return False
        return self._process_build_event(st, event, is_init=is_init)

    def _process_build_event(self, st, event, is_init=False):
        now = timezone.now()
        branch = (event.branch or getattr(st, 'branch', '') or '').strip() or self.default_branch
        from_build = (event.from_build or '').strip()
        to_build = (event.to_build or '').strip()
        wago_diff_url = (event.wago_diff_url or '').strip() or f"https://wago.tools/builds-diff?to={to_build}&from={from_build}"

        # Keep the last failure visible until the retry reaches a terminal outcome.
        self._mark_event(event, last_attempt_at=now)

        report = None
        try:
            report = self._run_stage('build_generate', lambda: self._generate_report(
                branch, from_build, to_build), event=event)
        except Exception as e:
            self._mark_event(event, status='generate_failed', report=None, error_message=e)
            st.last_event_at = now
            st.last_event_status = 'failed'
            st.wago_diff_url = wago_diff_url
            st.ext = f"generate_failed: {e}"
            st.save(update_fields=['last_event_at', 'last_event_status', 'wago_diff_url', 'ext'])
            return False

        if not report or int(report.get('spell_count') or 0) <= 0:
            if report and report.get('diff_unavailable'):
                err = report.get('error') or 'Wago build diff is not available yet; keep cursor for retry.'
                self._mark_event(
                    event,
                    status='diff_unavailable',
                    report=None,
                    spell_count=0,
                    class_count=0,
                    changed_tables_json=report.get('changed_tables_json') or '',
                    summary_title='',
                    error_message=err,
                )
                st.last_event_at = now
                st.last_event_status = 'diff_unavailable'
                st.wago_diff_url = wago_diff_url
                st.ext = json.dumps({
                    'branch': branch,
                    'from_build': from_build,
                    'to_build': to_build,
                    'status': 'diff_unavailable',
                    'event_id': event.id,
                    'error': err,
                }, ensure_ascii=False)
                st.save(update_fields=['last_event_at', 'last_event_status', 'wago_diff_url', 'ext'])
                return False

            self._mark_event(
                event,
                status='no_class_change',
                report=None,
                spell_count=int((report or {}).get('spell_count') or 0),
                class_count=int((report or {}).get('class_count') or 0),
                changed_tables_json=(report or {}).get('changed_tables_json') or '',
                summary_title=((report or {}).get('summary_title') or '')[:255],
                error_message='',
            )
            st.build = to_build
            st.last_event_at = now
            st.last_event_status = 'init_no_class_change' if is_init else 'build_changed_no_class_change'
            st.report_url = ''
            st.wago_diff_url = wago_diff_url
            st.ext = json.dumps({
                'branch': branch,
                'from_build': from_build,
                'to_build': to_build,
                'event_id': event.id,
                'spell_count': int((report or {}).get('spell_count') or 0),
                'class_count': int((report or {}).get('class_count') or 0),
                'summary_title': (report or {}).get('summary_title') or '',
            }, ensure_ascii=False)
            st.save(update_fields=['build', 'last_event_at', 'last_event_status', 'report_url', 'wago_diff_url', 'ext'])
            return True

        row = None
        try:
            row, _ = self._run_stage('build_save_report', lambda: WowSkillDiffReport.objects.update_or_create(
                branch=branch,
                locale=self.locale,
                to_build=to_build,
                defaults={
                    'from_build': from_build,
                    'display_from_build': report.get('display_from_build') or '',
                    'display_to_build': report.get('display_to_build') or '',
                    'content_md': report.get('content_md') or '',
                    'content_html_path': report.get('content_html_path') or '',
                    'changed_tables_json': report.get('changed_tables_json') or '',
                    'spell_count': int(report.get('spell_count') or 0),
                    'class_count': int(report.get('class_count') or 0),
                }
            ), event=event)
        except Exception as e:
            self._mark_event(event, status='save_report_failed', report=None, error_message=e)
            st.last_event_at = now
            st.last_event_status = 'failed'
            st.wago_diff_url = wago_diff_url
            st.ext = f"save_report_failed: {e}"
            st.save(update_fields=['last_event_at', 'last_event_status', 'wago_diff_url', 'ext'])
            return False

        self._mark_event(
            event,
            status='report_generated',
            report=row,
            spell_count=int(report.get('spell_count') or 0),
            class_count=int(report.get('class_count') or 0),
            changed_tables_json=report.get('changed_tables_json') or '',
            summary_title=(report.get('summary_title') or '')[:255],
            error_message='',
        )

        st.build = to_build
        st.last_event_at = now
        st.last_event_status = 'init_has_class_change' if is_init else 'build_changed_has_class_change'
        st.report_url = f"/portal/wow-skill-diff/{row.id}/" if row else ''
        st.wago_diff_url = wago_diff_url
        st.ext = json.dumps({
            'branch': branch,
            'from_build': from_build,
            'to_build': to_build,
            'event_id': event.id,
            'spell_count': int(report.get('spell_count') or 0),
            'class_count': int(report.get('class_count') or 0),
            'summary_title': report.get('summary_title') or '',
        }, ensure_ascii=False)
        st.save(update_fields=['build', 'last_event_at', 'last_event_status', 'report_url', 'wago_diff_url', 'ext'])
        return True

    def rerun_build_diff(self, branch, from_build, to_build, locale=None):
        """手动按指定 build 区间重跑 Wago 职业技能差异报告。

        只生成/覆盖 WowSkillDiffReport，不推进 WowWagoMonitorState.build，避免影响自动监控游标。
        """
        branch = (branch or '').strip()
        from_build = (from_build or '').strip()
        to_build = (to_build or '').strip()
        target_locale = (locale or '').strip() or self.locale

        if not branch:
            return {'success': False, 'error': '缺少 branch'}
        if not from_build:
            return {'success': False, 'error': '缺少 from_build'}
        if not to_build:
            return {'success': False, 'error': '缺少 to_build'}
        if from_build == to_build:
            return {'success': False, 'error': 'from_build 和 to_build 不能相同'}

        old_locale = self.locale
        try:
            self.locale = target_locale
            report = self._generate_report(branch, from_build, to_build)
            if report and report.get('diff_unavailable'):
                return {
                    'success': False,
                    'status': 'diff_unavailable',
                    'error': report.get('error') or 'Wago build diff is not available yet',
                    'from_build': from_build,
                    'to_build': to_build,
                    'branch': branch,
                    'locale': target_locale,
                }
            if not report:
                server_title = self._branch_title(branch)
                empty_html = self._write_empty_html_report(
                    branch=branch,
                    server_title=server_title,
                    from_build=from_build,
                    to_build=to_build,
                    display_from_build='',
                    display_to_build='',
                    message='指定版本区间未发现可归属到职业/专精的技能变更。',
                )
                report = {
                    'display_from_build': '',
                    'display_to_build': '',
                    'content_md': '',
                    'content_html_path': (empty_html or {}).get('path') or '',
                    'changed_tables_json': '[]',
                    'spell_count': 0,
                    'class_count': 0,
                }

            row, _ = WowSkillDiffReport.objects.update_or_create(
                branch=branch,
                locale=target_locale,
                to_build=to_build,
                defaults={
                    'from_build': from_build,
                    'display_from_build': report.get('display_from_build') or '',
                    'display_to_build': report.get('display_to_build') or '',
                    'content_md': report.get('content_md') or '',
                    'content_html_path': report.get('content_html_path') or '',
                    'changed_tables_json': report.get('changed_tables_json') or '[]',
                    'spell_count': int(report.get('spell_count') or 0),
                    'class_count': int(report.get('class_count') or 0),
                }
            )
            report_url = f'/portal/wow-skill-diff/{row.id}/'
            return {
                'success': True,
                'report_id': row.id,
                'report_url': report_url,
                'spell_count': int(report.get('spell_count') or 0),
                'class_count': int(report.get('class_count') or 0),
                'from_build': from_build,
                'to_build': to_build,
                'branch': branch,
                'locale': target_locale,
                'message': '指定版本报告已生成' if int(report.get('spell_count') or 0) > 0 else '指定版本报告已生成（无职业技能变更）',
            }
        except Exception as e:
            logger.error(f"[WagoSkillDiffMonitor] manual rerun failed: {e}\n", exc_info=True)
            return {'success': False, 'error': str(e)}
        finally:
            self.locale = old_locale

    def rerun_build_event(self, event_id):
        """按 WowWagoBuildEvent 记录重跑 build diff。

        只更新 event 和 WowSkillDiffReport，不推进 WowWagoMonitorState.build。
        """
        try:
            event_id = int(event_id or 0)
        except (TypeError, ValueError):
            return {'success': False, 'error': 'event_id 无效'}
        if event_id <= 0:
            return {'success': False, 'error': '缺少 event_id'}

        try:
            event = WowWagoBuildEvent.objects.get(id=event_id)
        except WowWagoBuildEvent.DoesNotExist:
            return {'success': False, 'error': f'Wago build event 不存在: {event_id}', 'event_id': event_id}

        now = timezone.now()
        self._mark_event(event, last_attempt_at=now, error_message='')

        result = self.rerun_build_diff(
            branch=event.branch,
            from_build=event.from_build,
            to_build=event.to_build,
            locale=event.locale,
        )

        if not result.get('success'):
            self._mark_event(
                event,
                status='rerun_failed',
                error_message=result.get('error') or 'event 重跑失败',
                last_attempt_at=now,
            )
            result.update({'event_id': event.id, 'status': 'rerun_failed'})
            return result

        report_id = result.get('report_id')
        report_row = None
        if report_id:
            report_row = WowSkillDiffReport.objects.filter(id=report_id).first()

        spell_count = int(result.get('spell_count') or 0)
        status = 'report_generated'
        self._mark_event(
            event,
            status=status,
            report=report_row,
            spell_count=spell_count,
            class_count=int(result.get('class_count') or 0),
            changed_tables_json=(report_row.changed_tables_json if report_row else '') or '[]',
            summary_title='',
            error_message='',
            last_attempt_at=now,
        )

        result.update({
            'event_id': event.id,
            'status': status,
            'report_id': report_id,
            'report_url': result.get('report_url') or (f'/portal/wow-skill-diff/{report_id}/' if report_id else ''),
        })
        return result

    def _heuristic_summary_title(self, class_spell_counts, spell_count, changed_tables, samples=None):
        cn = {
            1: '战士',
            2: '圣骑士',
            3: '猎人',
            4: '潜行者',
            5: '牧师',
            6: '死亡骑士',
            7: '萨满',
            8: '法师',
            9: '术士',
            10: '武僧',
            11: '德鲁伊',
            12: '恶魔猎手',
            13: '唤魔师',
        }

        class_part = ''
        class_count = len(class_spell_counts or {})
        if class_count:
            top = sorted(class_spell_counts.items(), key=lambda x: (-int(x[1] or 0), int(x[0] or 0)))
            names = []
            for cid, _ in top[:2]:
                try:
                    cid = int(cid)
                except Exception:
                    continue
                names.append(cn.get(cid, str(cid)))
            if class_count == 1:
                class_part = f"{names[0]}" if names else "职业"
            elif class_count == 2:
                class_part = "、".join(names) if names else "职业"
            else:
                class_part = f"{'、'.join(names)}等{class_count}职业" if names else f"{class_count}职业"

        kind = []
        tables = set([str(x or '').strip() for x in (changed_tables or []) if str(x or '').strip()])
        if tables.intersection({'TraitNode', 'TraitTree', 'TraitDefinition', 'TraitNodeEntry'}):
            kind.append('天赋调整')
        if tables.intersection({'SpellEffect', 'SpellPower', 'SpellMisc', 'SpellAuraOptions', 'SpellCooldowns', 'SpellCastingTimes', 'SpellRange', 'SpellDuration'}):
            kind.append('数值调整')
        if tables.intersection({'Spell', 'SpellDescription'}):
            kind.append('描述调整')
        if tables.intersection({'SpellName'}):
            kind.append('技能更名')
        sample_tags = []
        for line in list(samples or [])[:12]:
            s = str(line or '')
            if '更名' in s:
                sample_tags.append('更名')
            if any(k in s for k in ('冷却', 'cooldown', 'recharge')):
                sample_tags.append('冷却')
            if any(k in s for k in ('伤害', 'damage', 'base', '基础值', '系数')):
                sample_tags.append('伤害')
            if any(k in s for k in ('治疗', 'heal', 'healing')):
                sample_tags.append('治疗')
            if any(k in s for k in ('消耗', 'mana', 'energy', 'rage', 'insanity', 'focus', 'runic')):
                sample_tags.append('资源')
        sample_tags = [x for x in sample_tags if x]
        if sample_tags:
            freq = {}
            for x in sample_tags:
                freq[x] = int(freq.get(x) or 0) + 1
            top_tags = [k for k, _ in sorted(freq.items(), key=lambda x: (-x[1], x[0]))][:2]
            if top_tags:
                kind.insert(0, '、'.join(top_tags) + '调整')
        kind_part = "、".join(kind[:2])
        prefix = class_part or "职业技能"
        if kind_part:
            return f"{prefix}{kind_part}（{spell_count}项）"
        return f"{prefix}更新（{spell_count}项）"

    def _glm_summary_title(self, class_spell_counts, spell_count, changed_tables, samples=None):
        if not GLMClient:
            return ''
        glm = GLMClient()
        if not glm.available:
            return ''
        top = sorted((class_spell_counts or {}).items(), key=lambda x: (-int(x[1] or 0), int(x[0] or 0)))[:5]
        payload = {
            'class_spell_counts_top5': top,
            'class_count': len(class_spell_counts or {}),
            'spell_count': int(spell_count or 0),
            'changed_tables': sorted([str(x or '').strip() for x in (changed_tables or []) if str(x or '').strip()])[:20],
            'samples': list(samples or [])[:12],
        }
        msg = "基于以下JSON生成一个中文摘要标题（16-28字），要像新闻标题一样概括“改了什么”，优先利用 samples 里的代表性改动点，不要包含版本号，不要换行：\n" + json.dumps(payload, ensure_ascii=False)
        out = glm.send_message(msg, max_tokens=120)
        if not out:
            return ''
        out = out.strip().splitlines()[0].strip()
        out = re.sub(r'^[#\s:：\-]+', '', out)
        out = re.sub(r'[\s]+', ' ', out).strip()
        if len(out) > 40:
            out = out[:40].strip()
        return out

    def _extract_summary_samples(self, spell_changes, snap_spells, max_samples=10, name_lookup=None):
        def to_float(x):
            try:
                s = str(x).strip()
                if not s:
                    return None
                s = s.replace('%', '')
                return float(s)
            except Exception:
                return None

        def kw_hint(text):
            t = (text or '').lower()
            hints = []
            if any(k in t for k in ('cooldown', 'recharge')):
                hints.append('冷却')
            if 'damage' in t:
                hints.append('伤害')
            if any(k in t for k in ('healing', 'heal')):
                hints.append('治疗')
            if any(k in t for k in ('mana', 'energy', 'rage', 'insanity', 'focus', 'runic')):
                hints.append('资源')
            if 'range' in t:
                hints.append('射程')
            if 'radius' in t:
                hints.append('半径')
            return '、'.join(hints[:2])

        field_map = {
            'EffectBasePointsF': '基础值',
            'EffectBasePoints': '基础值',
            'EffectBonusCoefficient': '系数',
            'BonusCoefficientFromAP': '系数(AP)',
            'Coefficient': '系数',
            'PvpMultiplier': 'PvP系数',
            'PowerCostPct': '消耗比例',
            'ManaCost': '法力消耗',
            'ManaPerSecond': '每秒法力',
            'PowerPctPerSecond': '每秒消耗比例',
            'Description_lang': '描述',
            'AuraDescription_lang': '光环描述',
            'Name_lang': '名称',
        }

        candidates = []
        for spell_id, entry in (spell_changes or {}).items():
            diffs_by_table = (entry or {}).get('diffs') or {}
            name = ((name_lookup or {}).get(spell_id) or '').strip() or ((snap_spells or {}).get(spell_id) or {}).get('name') or str(spell_id)
            best_score = -1
            best_line = ''
            for tkey, items in diffs_by_table.items():
                for it in items or []:
                    fields = it.get('fields') or []
                    meta = it.get('meta') or {}
                    for f in fields:
                        field = f.get('field') or ''
                        bv = f.get('before')
                        av = f.get('after')
                        score = 0
                        label = field_map.get(field, field)
                        if tkey in ('spelldescription', 'spell'):
                            score = 900
                            hint = kw_hint((bv or '') + ' ' + (av or ''))
                            desc = f"{hint}调整" if hint else "描述调整"
                            line = f"{name}：{desc}"
                        elif tkey == 'spellname':
                            score = 800
                            b = (bv or '').strip()
                            a = (av or '').strip()
                            b = b[:24] + ('…' if len(b) > 24 else '')
                            a = a[:24] + ('…' if len(a) > 24 else '')
                            line = f"{name}：更名 {b}→{a}" if b and a else f"{name}：更名"
                        else:
                            fb = to_float(bv)
                            fa = to_float(av)
                            if fb is None or fa is None:
                                continue
                            delta = abs(fa - fb)
                            score = 200 + min(2000, int(delta * 10))
                            eff_idx = meta.get('EffectIndex')
                            if eff_idx is not None and eff_idx != '':
                                line = f"{name}：效果{eff_idx} {label} {str(bv)[:10]}→{str(av)[:10]}"
                            else:
                                line = f"{name}：{label} {str(bv)[:10]}→{str(av)[:10]}"
                        if score > best_score and line:
                            best_score = score
                            best_line = line
            if best_line:
                candidates.append((best_score, best_line))
        candidates.sort(key=lambda x: -x[0])
        out = []
        seen = set()
        for _, line in candidates:
            k = line.split('：', 1)[0].strip()
            if k in seen:
                continue
            seen.add(k)
            out.append(line)
            if len(out) >= int(max_samples or 10):
                break
        return out

    def _fetch_current_build(self, branch):
        resp = self._http_get_text('https://wago.tools/')
        if resp:
            props = self._extract_inertia_props(resp)
            for row in props.get('versions') or []:
                if (row.get('product') or '').strip() == branch:
                    version = (row.get('version') or '').strip()
                    if version:
                        return version
        try:
            payload = json.loads(self._http_get_text(f'https://wago.tools/api/builds/{branch}/latest'))
        except (TypeError, ValueError):
            return ''
        if not isinstance(payload, dict):
            return ''
        product, version = payload.get('product'), payload.get('version')
        if isinstance(product, str) and product.strip() == branch and isinstance(version, str):
            return version.strip()
        return ''

    def _build_specializations(self, branch, build, mapping, classes, *, hotfix_spells=()):
        from botend.constants.wow import SPEC_IDENTITY_MAP, canonical_class_spec
        from botend.models import WowTalentNodeMetadata
        from botend.services.gear_builder_branch import major_version

        identities = {pair: spec for spec, pair in SPEC_IDENTITY_MAP.items()}
        version_branch = {'wow': 'retail', 'wowt': 'ptr', 'wowxptr': 'ptr', 'wow_beta': 'beta'}.get(branch)
        candidates = defaultdict(set)
        major = major_version(build)
        if version_branch and major:
            nodes = WowTalentNodeMetadata.objects.filter(
                talent_version__branch=version_branch, talent_version__is_active=True,
                talent_version__current_build__startswith=major + '.',
                is_current=True, tree_type='spec').values_list('class_name', 'spec_name', 'spell_id', 'display_spell_id')
            for cls, spec, sid, display in nodes:
                ident = identities.get(canonical_class_spec(cls, spec))
                if ident in classes:
                    for key in (sid, display):
                        if key:
                            candidates[key].add(ident)
        try:
            sets = self._load_hotfix_set_specs(build)
        except WagoDiffUnavailable as exc:
            logger.warning('无法补充职业套装归属 %s', exc)
            sets = {}
        for sid, specs in sets.items():
            candidates[sid].update(specs)
        # 套装归属与热修撤回复用新版 Spell 表的同一次扫描。
        spell_rows = self._fetch_db2_rows_by_ids_requests('Spell', build, sorted(set(sets) | set(hotfix_spells)))
        if sets:
            for sid, row in spell_rows.items():
                if sid not in sets:
                    continue
                for key in ('Description_lang', 'AuraDescription_lang'):
                    for a, b in build_diff.SPELL_REF.findall(row.get(key) or ''):
                        candidates[int(a or b)].update(sets[sid])
        for sid, specs in candidates.items():
            if len(specs) != 1 or mapping.get(sid):
                continue
            cid = classes.get(next(iter(specs)))
            if cid and self._spell_class_ids(sid, mapping, classes, build) in (set(), {cid}):
                mapping[sid] = specs
        return spell_rows

    def _generate_report(self, branch, from_build, to_build, display_from_build='', display_to_build='', wowhead_url='',
                         *, allow_ai_translate=True, update_snapshots=True):
        wowhead_spell_ids = set()
        if wowhead_url:
            wowhead_spell_ids = self._fetch_wowhead_spell_ids(wowhead_url)
        try:
            changed_tables = set(self._run_stage('build_table_discovery',
                lambda: self._fetch_changed_db2_tables(from_build, to_build),
                branch=branch, from_build=from_build, to_build=to_build) or [])
        except WagoDiffUnavailable as e:
            return {
                'diff_unavailable': True,
                'error': str(e),
                'changed_tables_json': '[]',
                'spell_count': 0,
                'class_count': 0,
            }
        relevant_tables = [t for t in sorted(changed_tables) if (t or '').lower() in self.core_tables]
        history = wago_build_hotfix.terminal_rows(branch, from_build, self.core_tables)
        if not relevant_tables and not history:
            return None
        if any(t.lower() == 'spellname' for t in relevant_tables) and self._spellname_merged_into_spell(to_build):
            relevant_tables = [t for t in relevant_tables if t.lower() != 'spellname']
            if not any(t.lower() == 'spell' for t in relevant_tables):
                relevant_tables.insert(0, 'Spell')

        class_names = self._run_stage('build_class_names', lambda: self._load_chr_classes(to_build), build=to_build)
        spec_meta = self._run_stage('build_specializations',
            lambda: self._load_chr_specialization_meta(to_build), build=to_build)
        spec_to_class = {sid: meta.get('class_id') for sid, meta in (spec_meta or {}).items() if meta.get('class_id')}
        current_spell_to_specs = self._run_stage('build_spell_mapping',
            lambda: self._load_specialization_spells(to_build), build=to_build)
        if not spec_to_class or not current_spell_to_specs:
            raise WagoDiffUnavailable(
                f'Wago DB2 class attribution unavailable for {branch} {to_build}: '
                f'specs={len(spec_to_class)} mapped_spells={len(current_spell_to_specs)}'
            )
        old_spec_meta = self._run_stage('build_specializations',
            lambda: self._load_chr_specialization_meta(from_build), build=from_build)
        old_spell_to_specs = self._run_stage('build_spell_mapping',
            lambda: self._load_specialization_spells(from_build), build=from_build)
        if not old_spec_meta or not old_spell_to_specs:
            raise WagoDiffUnavailable(f'Wago DB2 class attribution unavailable for {branch} {from_build}')
        spec_meta = {**old_spec_meta, **spec_meta}
        for sid, meta in old_spec_meta.items():
            if meta.get('class_id'):
                spec_to_class.setdefault(sid, meta['class_id'])
        spell_to_specs = {spell_id: set(spec_ids) for spell_id, spec_ids in current_spell_to_specs.items()}
        for spell_id, spec_ids in old_spell_to_specs.items():
            spell_to_specs.setdefault(spell_id, set()).update(spec_ids)

        target_spells = self._build_specializations(
            branch, to_build, spell_to_specs, spec_to_class,
            hotfix_spells=[rid for table, rid in history if table == 'spell'])
        whitelist = self._field_whitelist()
        spell_changes = {}
        snap_spells = {}
        snap_effects = {}
        snap_map_add = set()
        snap_map_del = set()
        now = timezone.now()

        for t in relevant_tables:
            diff_rows = self._run_stage('build_diff_rows',
                lambda: self._fetch_db2_diff_rows(t, from_build, to_build), table=t)
            if not diff_rows:
                continue
            tkey = t.lower()
            for row in diff_rows:
                spell_id = self._extract_spell_id(tkey, row)
                if not spell_id and row.get('Action') == 'removed' and isinstance(row.get('oldData'), dict):
                    spell_id = self._extract_spell_id(tkey, row['oldData'])
                if not spell_id:
                    continue
                if wowhead_spell_ids and spell_id not in wowhead_spell_ids:
                    continue
                if not self._spell_has_class(spell_id, spell_to_specs, spec_to_class, to_build):
                    continue
                entry = spell_changes.setdefault(spell_id, {'tables': set(), 'diffs': {}})
                entry['tables'].add(tkey)
                record_id = self._extract_record_id(tkey, row, spell_id)
                if record_id is None:
                    continue
                action = (row.get('Action') or '').strip()
                old_data = row.get('oldData')
                if action == 'changed' and isinstance(old_data, dict):
                    before = old_data
                    after = {k: v for k, v in row.items() if k not in ('oldData',)}
                elif action == 'removed' and isinstance(old_data, dict):
                    before = old_data
                    after = {}
                elif action == 'added':
                    before = {}
                    after = {k: v for k, v in row.items() if k not in ('oldData',)}
                else:
                    before = self._fetch_db2_row_by_id(t, from_build, record_id)
                    after = self._fetch_db2_row_by_id(t, to_build, record_id)
                fields = whitelist.get(tkey)
                if not fields:
                    fields = sorted(set((before or {}).keys()) | set((after or {}).keys()))
                    fields = [x for x in fields if x and x not in ('ID', 'Action', 'oldData')]
                diffs = self._diff_fields(fields, before, after)
                if diffs:
                    payload = {'id': record_id, 'action': action, 'fields': diffs}
                    if tkey == 'spelleffect':
                        meta = {}
                        for k in ('EffectIndex', 'Effect', 'EffectAura'):
                            v = (after or {}).get(k)
                            if v is None or v == '':
                                v = (before or {}).get(k)
                            if v is not None and v != '':
                                meta[k] = v
                        payload['meta'] = meta
                    entry['diffs'].setdefault(tkey, []).append(payload)

                if tkey in ('spell', 'spellname', 'spelldescription'):
                    for source, target in (('Name_lang', 'name'), ('Description_lang', 'description'),
                                           ('AuraDescription_lang', 'aura_description')):
                        value = (after or {}).get(source)
                        if value is not None:
                            snap_spells.setdefault(spell_id, {})[target] = str(value)
                elif tkey == 'spelleffect':
                    meta = payload.get('meta') if diffs else {}
                    eff_idx = (meta or {}).get('EffectIndex')
                    if eff_idx is None or eff_idx == '':
                        eff_idx = (after or {}).get('EffectIndex') or (before or {}).get('EffectIndex') or 0
                    try:
                        eff_idx = int(str(eff_idx))
                    except Exception:
                        eff_idx = 0
                    key = (spell_id, eff_idx)
                    e = {}
                    for k, nk in (('Effect', 'effect'), ('EffectAura', 'effect_aura'), ('EffectMiscValue_0', 'misc_value')):
                        v = (meta or {}).get(k)
                        if v is None or v == '':
                            v = (after or {}).get(k)
                        if v is None or v == '':
                            v = (before or {}).get(k)
                        try:
                            e[nk] = int(str(v))
                        except Exception:
                            e[nk] = None
                    bp = (after or {}).get('EffectBasePointsF')
                    if bp is None or bp == '':
                        bp = (after or {}).get('EffectBasePoints')
                    if bp is None or bp == '':
                        bp = (before or {}).get('EffectBasePointsF') or (before or {}).get('EffectBasePoints') or ''
                    coef = (after or {}).get('EffectBonusCoefficient')
                    if coef is None or coef == '':
                        coef = (after or {}).get('BonusCoefficientFromAP')
                    if coef is None or coef == '':
                        coef = (after or {}).get('Coefficient')
                    if coef is None or coef == '':
                        coef = (before or {}).get('EffectBonusCoefficient') or (before or {}).get('BonusCoefficientFromAP') or (before or {}).get('Coefficient') or ''
                    pvp = (after or {}).get('PvpMultiplier')
                    if pvp is None or pvp == '':
                        pvp = (before or {}).get('PvpMultiplier') or ''
                    e['base_points'] = str(bp)
                    e['coefficient'] = str(coef)
                    e['pvp_multiplier'] = str(pvp)
                    snap_effects[key] = e
                elif tkey == 'specializationspells':
                    spec_id = 0
                    spec_row = old_data if action == 'removed' and isinstance(old_data, dict) else row
                    for k in ('SpecID', 'ChrSpecializationID', 'SpecializationID'):
                        v = spec_row.get(k)
                        if v is None:
                            continue
                        try:
                            spec_id = int(str(v).strip() or '0')
                            break
                        except Exception:
                            continue
                    if spec_id > 0:
                        if action == 'removed':
                            snap_map_del.add((spec_id, spell_id))
                        else:
                            snap_map_add.add((spec_id, spell_id))

        if history:
            def lookup(table, build, ids):
                if table.lower() == 'spell' and build == to_build:
                    return target_spells
                return self._fetch_db2_rows_by_ids_requests(table, build, ids)

            wago_build_hotfix.annotate(
                spell_changes, history, builds=(from_build, to_build), locale=self.locale,
                lookup=lookup,
                allowed=lambda sid: (not wowhead_spell_ids or sid in wowhead_spell_ids)
                and self._spell_has_class(sid, spell_to_specs, spec_to_class, to_build))
        spell_changes = {sid: entry for sid, entry in spell_changes.items()
                         if any(build_diff.changes_for(sid, entry))}

        if not spell_changes:
            return None

        for spell_id in spell_changes.keys():
            specs = current_spell_to_specs.get(spell_id) or set()
            for spec_id in specs:
                snap_map_add.add((spec_id, spell_id))
            snap_spells.setdefault(spell_id, {})
        missing_name_ids = []
        existing_name_ids = set(
            WowSpellSnapshot.objects.filter(branch=branch, locale=self.locale, spell_id__in=list(spell_changes.keys()))
            .exclude(name="")
            .values_list('spell_id', flat=True)
        )
        for spell_id in spell_changes.keys():
            if (snap_spells.get(spell_id) or {}).get('name'):
                continue
            if spell_id in existing_name_ids:
                continue
            missing_name_ids.append(spell_id)
        if missing_name_ids:
            fetched = self._fetch_spell_names_concurrent(to_build, missing_name_ids)
            for sid, name in fetched.items():
                snap_spells.setdefault(sid, {})
                snap_spells[sid]['name'] = name

        if update_snapshots:
            try:
                self._run_stage('build_spell_icons', lambda: snapshot_build_icons(
                    branch, to_build, spell_changes, self._iter_db2_csv_rows))
            except (WagoDiffUnavailable, ValueError) as exc:
                logger.warning('无法补充 %s %s 的技能图标，保留已有资料：%s', branch, to_build, exc)
            self._store_build_report_snapshots(branch, to_build, now, snap_map_del, snap_map_add, snap_spells, snap_effects)
            self._ensure_spell_names_zh(branch, to_build, list(spell_changes))

        server_title = self._branch_title(branch)
        html_meta = self._run_stage('build_render', lambda: self._write_html_report(
            branch=branch,
            server_title=server_title,
            from_build=from_build,
            to_build=to_build,
            display_from_build=display_from_build,
            display_to_build=display_to_build,
            class_names=class_names,
            spec_meta=spec_meta,
            spell_to_specs=spell_to_specs,
            spec_to_class=spec_to_class,
            spell_changes=spell_changes,
            wowhead_url=wowhead_url,
            effect_record_ids=False,
            report_mode='build_diff',
            allow_ai_translate=allow_ai_translate,
            source_names_override={sid: values.get('name', '') for sid, values in snap_spells.items()},
        )) or {}
        spell_count = html_meta.get('spell_count', len(spell_changes))
        class_count = html_meta.get('class_count', 0)
        summary_title = self._heuristic_summary_title(html_meta.get('class_spell_counts', {}), spell_count, changed_tables)
        content_md = f'# {summary_title}\n\n- 版本：{from_build} → {to_build}\n- 核心改动：{spell_count} 项\n- 涉及职业：{class_count} 个\n'
        return {
            'summary_title': summary_title,
            'content_md': content_md,
            'content_html_path': html_meta.get('path', ''),
            'display_from_build': display_from_build or '',
            'display_to_build': display_to_build or '',
            'changed_tables_json': json.dumps(sorted(changed_tables), ensure_ascii=False),
            'spell_count': spell_count,
            'class_count': class_count,
            'tier_count': html_meta.get('tier_count', 0),
            'pvp_count': html_meta.get('pvp_count', 0),
            'minor_count': html_meta.get('minor_count', 0),
        }

    def _store_build_report_snapshots(self, branch, to_build, now, snap_map_del, snap_map_add, snap_spells, snap_effects):
        if snap_map_del:
            q = Q()
            for spec_id, spell_id in snap_map_del:
                q |= Q(spec_id=spec_id, spell_id=spell_id)
            WowSpecSpellMapSnapshot.objects.filter(branch=branch, locale=self.locale).filter(q).delete()

        if snap_map_add:
            map_objs = []
            for spec_id, spell_id in snap_map_add:
                map_objs.append(
                    WowSpecSpellMapSnapshot(
                        branch=branch,
                        locale=self.locale,
                        spec_id=spec_id,
                        spell_id=spell_id,
                        snapshot_build=to_build,
                        updated_at=now,
                    )
                )
            self._bulk_upsert_snapshots(
                WowSpecSpellMapSnapshot,
                map_objs,
                unique_fields=['branch', 'locale', 'spec_id', 'spell_id'],
                update_fields=['snapshot_build', 'updated_at'],
            )

        if snap_spells:
            spell_objs = []
            for spell_id, patch in snap_spells.items():
                spell_objs.append(
                    WowSpellSnapshot(
                        branch=branch,
                        locale=self.locale,
                        spell_id=spell_id,
                        name=(patch.get('name') or '')[:255],
                        description=patch.get('description') or '',
                        aura_description=patch.get('aura_description') or '',
                        snapshot_build=to_build,
                        updated_at=now,
                    )
                )
            self._bulk_upsert_snapshots(
                WowSpellSnapshot,
                spell_objs,
                unique_fields=['branch', 'locale', 'spell_id'],
                update_fields=['name', 'description', 'aura_description', 'snapshot_build', 'updated_at'],
            )

        if snap_effects:
            eff_objs = []
            for (spell_id, effect_index), patch in snap_effects.items():
                eff_objs.append(
                    WowSpellEffectSnapshot(
                        branch=branch,
                        locale=self.locale,
                        spell_id=spell_id,
                        effect_index=effect_index,
                        effect=patch.get('effect'),
                        effect_aura=patch.get('effect_aura'), misc_value=patch.get('misc_value'),
                        base_points=patch.get('base_points') or '',
                        coefficient=patch.get('coefficient') or '',
                        pvp_multiplier=patch.get('pvp_multiplier') or '',
                        snapshot_build=to_build,
                        updated_at=now,
                    )
                )
            self._bulk_upsert_snapshots(
                WowSpellEffectSnapshot,
                eff_objs,
                unique_fields=['branch', 'locale', 'spell_id', 'effect_index'],
                update_fields=[
                    'effect',
                    'effect_aura',
                    'misc_value',
                    'base_points',
                    'coefficient',
                    'pvp_multiplier',
                    'snapshot_build',
                    'updated_at',
                ],
            )

        WowSpellSnapshotState.objects.update_or_create(
            branch=branch,
            locale=self.locale,
            defaults={'snapshot_build': to_build},
        )

    def _generate_hotfix_class_report(self, branch, current_build, from_push, to_push, *, region_id, facts, locale='',
                                      stage_for_publication=False, build_only=False, frozen_only=False):
        unresolved_spell_sources = [
            fact.get('source') or {} for fact in facts
            if str((fact.get('source') or {}).get('table_name') or '').lower().startswith('spell')
            and not fact.get('after_verified')
        ]
        invalidations = [source for source in unresolved_spell_sources
                         if source.get('data') is None and self._to_int(source.get('status')) in (2, 3, 4)]
        if len(invalidations) != len(unresolved_spell_sources):
            raise WagoDiffUnavailable(
                f'Hotfix unresolved Spell payloads: {len(unresolved_spell_sources) - len(invalidations)}; '
                'class projection withheld'
            )
        for fact in facts:
            source = fact.get('source') or {}
            if not fact.get('after_verified') or not str(source.get('table_name') or '').lower().startswith('spell'):
                continue
            version = fact.get('source_build') or self._full_hotfix_source_build(source, current_build)
            if not version or self._extract_build_number(version) != str(source.get('build') or ''):
                raise WagoDiffUnavailable(f'Hotfix class source build unresolved: {source.get("build")}')
            fact['source_build'] = version
        class_names = dict(self._load_chr_classes(current_build) or {})
        spec_meta = dict(self._load_chr_specialization_meta(current_build) or {})
        spec_to_class = {sid: meta['class_id'] for sid, meta in spec_meta.items() if meta.get('class_id')}
        spell_to_specs = {}
        source_spec_variants = {}
        source_class_variants = {}
        by_build = {}
        set_specs_by_build = {}

        def source_class_ids(sid, source):
            version = self._full_hotfix_source_build(source, current_build)
            if not version:
                raise WagoDiffUnavailable(f'Hotfix class source build unresolved: {source.get("build")}')
            if version not in by_build:
                names = self._load_chr_classes(version)
                metas = self._load_chr_specialization_meta(version)
                mappings = self._load_specialization_spells(version)
                classes = {key: item['class_id'] for key, item in (metas or {}).items() if item.get('class_id')}
                if not names or not classes or not mappings:
                    raise WagoDiffUnavailable(f'Hotfix class attribution incomplete for {version}')
                by_build[version] = (names, metas, mappings, classes)
                class_names.update({cid: value for cid, value in names.items() if cid not in class_names})
            _names, metas, mappings, classes = by_build[version]
            class_ids = self._spell_class_ids(sid, mappings, classes, version)
            explicit_specs = mappings.get(sid, set())
            if branch == 'wowxptr' and not explicit_specs:
                if version not in set_specs_by_build:
                    set_specs_by_build[version] = self._load_hotfix_set_specs(version)
                set_specs = {spec for spec in set_specs_by_build[version].get(sid, ()) if spec in classes}
                set_classes = {classes[spec] for spec in set_specs}
                if set_classes and (not class_ids or set_classes == class_ids):
                    class_ids, explicit_specs = set_classes, set_specs
            source_specs = set()
            for cid in class_ids:
                matching = {spec for spec in explicit_specs if classes.get(spec) == cid}
                if not matching:
                    # A class-owned spell need not have a SpecializationSpells
                    # row (e.g. Hammer of Light); keep it in its class section.
                    synthetic_spec = -int(cid)
                    matching = {synthetic_spec}
                    spec_meta[synthetic_spec] = {'name': '职业通用', 'class_id': cid}
                    spec_to_class[synthetic_spec] = cid
                for spec in matching:
                    if spec not in spec_meta and spec in metas:
                        spec_meta[spec] = metas[spec]
                    spec_to_class[spec] = cid
                spell_to_specs.setdefault(sid, set()).update(matching)
                source_specs.update(matching)
            if source_specs:
                source_spec_variants.setdefault(sid, set()).add(frozenset(source_specs))
                source_class_variants.setdefault(sid, set()).add(frozenset(class_ids))
            return bool(class_ids)

        # 仅为职业效果中仍缺少前次热修的记录补充同版本基表对照。
        # 对照单独保存，不能改写 before_verified 或伪装成热修前态。
        baseline_left = (0 if frozen_only else
                         max(0, min(32, int(getattr(settings, 'WAGO_HOTFIX_FIELD_BASELINE_LOOKUPS', 32) or 0))))
        for fact in facts:
            source, after = fact.get('source') or {}, fact.get('after') or {}
            if (not baseline_left or fact.get('before_verified') or 'client_baseline' in fact
                    or str(source.get('table_name') or '').lower() != 'spelleffect'
                    or not fact.get('after_verified')):
                continue
            sid = self._to_int(after.get('SpellID'))
            if sid <= 0 or not source_class_ids(sid, source):
                continue
            baseline_left -= 1
            baseline = self._fetch_hotfix_db2_baseline_row(
                'SpellEffect', fact['source_build'], int(source['record_id']), source['locale'],
            )
            if baseline is not None:
                fact['client_baseline'] = baseline
        changes = project_class_spell_changes(facts, is_class_spell=source_class_ids)
        for sid in changes:
            variants = source_spec_variants.get(sid) or set()
            owners = {cid for group in source_class_variants.get(sid, ()) for cid in group}
            if len(owners) != 1:
                raise WagoDiffUnavailable(f'Hotfix cross-build class identity conflicts for SpellID={sid}')
            if len(variants) <= 1:
                continue
            cid = owners.pop()
            common = -int(cid)
            spec_to_class[common] = cid
            spec_meta[common] = {'name': '职业通用（跨版本专精归属不同）', 'class_id': cid}
            spell_to_specs[sid] = {common}
        if not changes:
            return {'spell_count': 0, 'class_count': 0, 'content_html_path': '',
                    'unresolved_count': len(invalidations)}
        source_name_labels = {}
        for fact in sorted(facts, key=lambda item: int((item.get('source') or {}).get('push_id') or 0)):
            source = fact.get('source') or {}
            row = fact.get('after') or {}
            if str(source.get('table_name') or '').lower() != 'spellname' or not isinstance(row, dict):
                continue
            sid = self._to_int(row.get('ID') or 0)
            name = self._clean_external_text(row.get('Name_lang') or row.get('Name') or '')
            if sid > 0 and name:
                source_name_labels[sid] = name
        source_builds = sorted({item['meta']['SourceBuild'] for spell in changes.values()
                                for table_items in spell['diffs'].values() for item in table_items},
                               key=lambda version: tuple(int(part) for part in version.split('.')))
        spell_classes = {sid: {spec_to_class[spec] for spec in spell_to_specs[sid]} for sid in changes}
        title = self._hotfix_report_title(branch, current_build, from_push, to_push, facts, build_only=build_only,
                                          spells=changes, spell_classes=spell_classes)
        html_meta = self._write_html_report(
            branch=branch,
            server_title=title,
            from_build=current_build,
            to_build=current_build,
            display_from_build=f'push {int(from_push)}',
            display_to_build=f'push {int(to_push)}',
            source_build_label=' / '.join(source_builds),
            class_names=class_names,
            spec_meta=spec_meta,
            spell_to_specs=spell_to_specs,
            spec_to_class=spec_to_class,
            spell_changes=changes,
            data_build=current_build,
            effect_record_ids=True,
            report_key=f'hotfix_r{int(region_id)}_p{int(to_push)}',
            assess_tone=False,
            stage_for_publication=stage_for_publication,
            source_names_override=source_name_labels,
            report_mode='hotfix',
            source_uncertainty_note=(
                f'{wago_region_name(region_id) or region_id} · {locale or self.locale} · 来源构建 {" / ".join(source_builds)}。'
                + (f'{len(invalidations)} 条失效或未公开的法术来源归属未核实，职业部分展示已解析技能。'
                   if invalidations else '')
            ),
        )
        if not html_meta or not html_meta.get('path') or not html_meta.get('class_count'):
            raise WagoDiffUnavailable('Hotfix class report rendering incomplete')
        return {
            'spell_count': len(changes),
            'class_count': int(html_meta['class_count']),
            'content_html_path': html_meta['path'],
            'staging_path': html_meta.get('staging_path') or '',
            'unresolved_count': len(invalidations),
            'summary_title': title,
            'fragment': html_meta.get('fragment') or '',
        }

    def _hotfix_report_title(self, branch, current_build, from_push, to_push, facts, *, build_only=False, sources=None,
                            spells=None, spell_classes=None):
        return build_diff.hotfix_report_title(
            self._branch_title(branch), current_build, from_push, to_push,
            sources if sources is not None else [fact['source'] for fact in facts],
            facts, build_only=build_only, spells=spells, spell_classes=spell_classes,
        )

    def _generate_hotfix_full_report(self, branch, current_build, from_push, to_push, *, locale='', region_id=0,
                                     hotfix_rows=None, facts=None, stage_for_publication=False, build_only=False,
                                     class_report=None):
        """
        Hotfix 全量更新报告：覆盖所有表的变更（不仅职业/技能）。

        报告产物：
        - content_md：用于存档/检索
        - content_html_path：源码 static/portal/reports 下的报告相对路径
        - report_url：/portal/reports/... 形式的受限映射入口（避免依赖 collectstatic）
        """
        max_pages = int(getattr(settings, 'WAGO_HOTFIX_MAX_PAGES', 8) or 8)
        max_entries = int(getattr(settings, 'WAGO_HOTFIX_MAX_ENTRIES', 4000) or 4000)
        max_sample_per_table = int(getattr(settings, 'WAGO_HOTFIX_REPORT_SAMPLE_PER_TABLE', 20) or 20)
        max_enrich_setting = getattr(settings, 'WAGO_HOTFIX_REPORT_ENRICH_MAX', 50)
        max_enrich = 50 if max_enrich_setting is None else int(max_enrich_setting)

        locale = (locale or '').strip() or self.locale
        search = locale

        if hotfix_rows is None:
            # Compatibility for isolated legacy callers only. The live scanner
            # supplies a fully verified, region-scoped interval instead.
            hotfix_rows = []
            page = 1
            while page <= max_pages and len(hotfix_rows) < max_entries:
                raw = self._fetch_hotfix_page_data(page=page, search=search) or []
                if not raw:
                    break
                for r in raw:
                    pid = self._to_int((r or {}).get('push_id') or 0)
                    if pid <= int(from_push or 0) or pid > int(to_push or 0):
                        continue
                    if locale and str((r or {}).get('locale') or '').strip() != locale:
                        continue
                    hotfix_rows.append(r)
                    if len(hotfix_rows) >= max_entries:
                        break
                page += 1
        else:
            hotfix_rows = list(hotfix_rows)

        if not hotfix_rows:
            return None

        # build number 取众数（理论上同一次 hotfix 推送应在同一个 build）。
        # 注意：Wago hotfix 列表里的 build 常是短号（如 68275），但 DB2 页面查询
        # 需要完整 build 字符串（如 12.0.7.68367）。报告展示保留短号，DB2 enrich
        # 优先用 current_build，避免查 /db2/...?...build=68275 导致字段展开为空。
        build_counts = {}
        for r in hotfix_rows:
            b = str((r or {}).get('build') or '').strip()
            if not b:
                continue
            build_counts[b] = int(build_counts.get(b) or 0) + 1
        build_num = ' / '.join(sorted(build_counts, key=lambda value: (0, int(value)) if value.isdigit() else (1, value)))
        db2_build = str(current_build or '').strip() or build_num

        # group by table
        by_table = {}
        for r in hotfix_rows:
            t = (str((r or {}).get('table_name') or '').strip() or '')
            rid = self._to_int((r or {}).get('record_id') or 0)
            if not t or rid <= 0:
                continue
            by_table.setdefault(t, []).append(r)

        table_stats = [(t, len(rows)) for t, rows in by_table.items()]
        table_stats.sort(key=lambda x: (-x[1], x[0].lower()))

        entry_count = sum(c for _, c in table_stats)
        table_count = len(table_stats)
        wago_url = self._hotfix_url(push_id=int(to_push or 0), locale=locale)
        class_report = class_report or {}
        summary_title = class_report.get('summary_title') or self._hotfix_report_title(
            branch, current_build, from_push, to_push, facts, build_only=build_only, sources=hotfix_rows,
        )

        # 生成 markdown（用于存档）
        md_lines = [
            f"# {summary_title}",
            "",
            f"- 分支：{branch}",
            f"- 区域/语言：{locale}",
            f"- 来源 Build：{build_num or '未核实'}",
            f"- DB2 基表关系参考 Build：{db2_build}",
            f"- Push：{from_push} → {to_push}",
            f"- Wago：{wago_url}",
            "",
            "## 变更概览（按表汇总）",
            "",
            "| DB2表 | 变更数 |",
            "| --- | ---: |",
        ]
        for t, c in table_stats[:200]:
            md_lines.append(f"| {t} | {c} |")
        if len(table_stats) > 200:
            md_lines.append(f"\n> 仅展示前 200 张表，其余 {len(table_stats) - 200} 张表请查看 HTML 报告。")

        md_lines.append("\n## 变更详情（抽样）\n")

        # enrich：尽量把 record_id 显示成可读信息（有 Name/Description 的优先）
        enrich_left = max_enrich

        def _pretty_row_brief(db2_row: dict) -> str:
            if not isinstance(db2_row, dict):
                return ""
            keys = [
                "Name_lang", "Name", "DisplayName_lang", "Title_lang",
                "Description_lang", "Text_lang", "SpellName", "ID",
            ]
            for k in keys:
                v = db2_row.get(k)
                if isinstance(v, str) and v.strip():
                    return v.strip()
            return ""

        detail_blocks = []
        for t, _ in table_stats:
            rows = by_table.get(t) or []
            # 去重 record_id
            ids = []
            seen = set()
            for r in rows:
                rid = self._to_int((r or {}).get("record_id") or 0)
                if rid <= 0 or rid in seen:
                    continue
                seen.add(rid)
                ids.append(rid)
                if len(ids) >= max_sample_per_table:
                    break

            if not ids:
                continue

            md_lines.append(f"### {t}（{len(rows)}）")
            md_lines.append("")
            for rid in ids:
                brief = ""
                if enrich_left > 0 and build_num:
                    old_locale = getattr(self, 'locale', None)
                    try:
                        if locale and old_locale is not None:
                            self.locale = locale
                        db2_row = self._fetch_db2_row_by_id(t, db2_build, rid)
                        brief = _pretty_row_brief(db2_row)
                        enrich_left -= 1
                    except Exception:
                        brief = ""
                    finally:
                        if old_locale is not None:
                            self.locale = old_locale
                if brief:
                    md_lines.append(f"- `{rid}`：{brief}")
                else:
                    md_lines.append(f"- `{rid}`")
            md_lines.append("")

        content_md = "\n".join(md_lines).strip() + "\n"

        # 输出静态 HTML（Dashboard 打开）
        html_path, html_rel_path = self._write_hotfix_full_html(
            branch=branch,
            locale=locale,
            to_push=int(to_push or 0),
            summary_title=summary_title,
            wago_url=wago_url,
            build_num=build_num or current_build,
            db2_build=db2_build,
            from_push=int(from_push or 0),
            table_stats=table_stats,
            by_table=by_table,
            sample_per_table=max_sample_per_table,
            enrich_max=max_enrich,
            region_id=region_id,
            facts=facts,
            stage_for_publication=stage_for_publication,
            class_fragment=class_report.get('fragment') or '',
        )
        report_url = f"/portal/reports/{html_rel_path[len('portal/reports/'):] if html_rel_path.startswith('portal/reports/') else html_rel_path}" if html_rel_path else ""

        return {
            "branch": branch,
            "locale": locale,
            "build_num": build_num or "",
            "build_str": str(current_build or ""),
            "from_push": int(from_push or 0),
            "to_push": int(to_push or 0),
            "summary_title": summary_title,
            "content_md": content_md,
            "content_html_path": html_rel_path or "",
            "staging_path": html_path if stage_for_publication else '',
            "report_url": report_url,
            "wago_url": wago_url,
            "changed_tables_json": json.dumps([t for t, _ in table_stats], ensure_ascii=False),
            "table_count": table_count,
            "entry_count": entry_count,
            "region_id": int(region_id or 0),
            "source_facts_json": json.dumps(facts, ensure_ascii=False, separators=(',', ':')) if facts is not None else '',
            "collection_complete": hotfix_rows is not None and facts is not None,
        }

    def _discard_hotfix_staging(self, *reports):
        root = os.path.realpath(os.path.join(str(settings.BASE_DIR), 'tmp', 'wago-hotfix-staging'))
        for report in reports:
            source = str((report or {}).get('staging_path') or '')
            if not source:
                continue
            try:
                if os.path.commonpath((root, os.path.realpath(source))) == root:
                    os.unlink(source)
            except (OSError, ValueError):
                pass

    def _publish_staged_hotfix_reports(self, full_report, class_report):
        root = os.path.realpath(os.path.join(str(settings.BASE_DIR), 'tmp', 'wago-hotfix-staging'))
        public_root = os.path.realpath(os.path.join(str(settings.BASE_DIR), 'static', 'portal', 'reports'))
        pending = []
        for report in (full_report, class_report):
            if not report or not report.get('content_html_path'):
                continue
            source = str(report.get('staging_path') or '')
            relative = str(report['content_html_path'])
            destination = os.path.realpath(os.path.join(str(settings.BASE_DIR), 'static', relative))
            if (not source or not os.path.isfile(source)
                    or os.path.commonpath((root, os.path.realpath(source))) != root
                    or not relative.startswith('portal/reports/') or not relative.endswith('.html')
                    or os.path.commonpath((public_root, destination)) != public_root
                    or os.path.exists(destination)):
                raise WagoDiffUnavailable('Hotfix staged report publication path is incomplete or already exists')
            pending.append((source, destination))
        if not pending or (class_report and class_report.get('content_html_path') and len(pending) != 2):
            raise WagoDiffUnavailable('Hotfix staged report files missing')
        os.makedirs(public_root, exist_ok=True)
        published = []
        try:
            for source, destination in pending:
                os.replace(source, destination)
                published.append(destination)
        except OSError:
            for path in published:
                try:
                    os.unlink(path)
                except OSError:
                    pass
            raise
        return published

    def _hotfix_report_private_path(self):
        root = os.path.join(str(settings.BASE_DIR), 'tmp', 'wago-hotfix-staging')
        os.makedirs(root, exist_ok=True)
        fd, path = tempfile.mkstemp(prefix='report-', suffix='.html', dir=root)
        os.close(fd)
        return path

    def _write_hotfix_full_html(
        self,
        *,
        branch: str,
        locale: str,
        to_push: int,
        summary_title: str,
        wago_url: str,
        build_num: str,
        from_push: int,
        table_stats: list,
        by_table: dict,
        sample_per_table: int,
        enrich_max: int,
        db2_build: str = '',
        region_id: int = 0,
        facts: list | None = None,
        stage_for_publication: bool = False,
        class_fragment: str = '',
    ):
        """
        生成 Hotfix 全量静态 HTML 报告（不依赖前端/Portal）。

        Hotfix 本身不像 builds-diff 那样提供完整 before/after payload；这里把 Wago
        返回的 table/record_id 进一步 enrich 成“能读懂的当前记录”：表级影响、类别分组、
        所有表的名称/描述/ID/关联字段/原始字段快照、技能类表的额外技能名摘要和 Wago 原链。
        返回：(full_path, rel_path)
        """
        region_part = f'_r{int(region_id)}' if region_id else ''
        rel_path = f"portal/reports/wow_hotfix_full_{branch}_{locale}{region_part}_{to_push}.html"
        base_dir = str(getattr(settings, 'BASE_DIR', '') or '')
        static_dir = os.path.join(base_dir, 'static') if base_dir else os.path.join(os.getcwd(), 'static')
        full_path = (self._hotfix_report_private_path() if stage_for_publication
                     else os.path.join(static_dir, rel_path))
        os.makedirs(os.path.dirname(full_path), exist_ok=True)

        build_num = str(build_num or '').strip()
        db2_build = str(db2_build or '').strip() or build_num
        table_stats = list(table_stats or [])
        by_table = by_table or {}
        fact_lookup = {
            (int(f['source']['push_id']), hotfix_record_identity(f['source'])): f
            for f in (facts or []) if isinstance(f, dict) and isinstance(f.get('source'), dict)
        }
        if facts is not None:
            sample_per_table = max(int(sample_per_table or 20), *(int(count or 0) for _, count in table_stats), 1)
        entry_count = sum(int(c or 0) for _, c in table_stats)
        table_count = len(table_stats)

        sample_per_table = max(1, int(sample_per_table or 20))
        enrich_left = max(0, int(enrich_max or 0))
        row_cache = {}
        spell_name_cache = {}
        snapshot_metadata_by_build = {}
        if facts is not None:
            # A verified interval already freezes all numeric facts. Names
            # for its cards are labels, not a reason to issue an unbounded
            # one-request-per-spell Wago lookup while rendering 2k+ rows.
            spell_ids = set()
            for fact in facts:
                source = fact.get('source') or {}
                row = fact.get('after') or {}
                table = str(source.get('table_name') or '').lower()
                if not table.startswith('spell') or not isinstance(row, dict):
                    continue
                sid = self._to_int(row.get('SpellID') or (
                    row.get('ID') if table in ('spell', 'spellname', 'spelldescription', 'spellmisc') else 0
                ) or 0)
                if sid > 0:
                    spell_ids.add(sid)
            if spell_ids:
                try:
                    metadata_for_build = database_spell_metadata(
                        spell_ids, branch, db2_build, allow_compatible_name=True,
                    )
                    snapshot_metadata_by_build[db2_build] = metadata_for_build
                    for sid, metadata in metadata_for_build.items():
                        name = self._clean_external_text(metadata.get('name') or '')
                        if name:
                            spell_name_cache[int(sid)] = name
                except Exception as exc:
                    logger.warning('[WagoSkillDiffMonitor] optional Hotfix name labels unavailable: %s', exc)
            for fact in sorted(facts, key=lambda item: int((item.get('source') or {}).get('push_id') or 0)):
                source = fact.get('source') or {}
                row = fact.get('after') or {}
                if str(source.get('table_name') or '').lower() != 'spellname' or not isinstance(row, dict):
                    continue
                sid = self._to_int(row.get('ID') or 0)
                name = self._clean_external_text(row.get('Name_lang') or row.get('Name') or '')
                if sid > 0 and name:
                    spell_name_cache[sid] = name

        category_rules = [
            ('gameobjects', '世界交互物'),
            ('spell', '技能/法术'), ('talent', '天赋'), ('trait', '天赋树'),
            ('item', '物品/装备'), ('journal', '地下城手册'), ('quest', '任务'),
            ('creature', '生物/NPC'), ('map', '地图/区域'), ('area', '区域'),
            ('currency', '货币'), ('achievement', '成就'), ('mount', '坐骑'), ('vehicle', '载具/交互'),
            ('transmog', '幻化'), ('collectable', '收藏'), ('ui', '界面'),
            ('garr', '要塞/追随者'), ('battlepet', '宠物'), ('chr', '角色/职业'),
        ]
        # 这些字段优先放在卡片前面；其余字段仍会继续展示，避免 hotfix 报告只还原技能/天赋。
        readable_fields = [
            'ID', 'Name_lang', 'Name', 'DisplayName_lang', 'Title_lang', 'Description_lang',
            'AuraDescription_lang', 'Text_lang', 'VerifiedBuild', 'SpellID', 'EffectIndex',
            'Effect', 'EffectAura', 'EffectBasePointsF', 'EffectBasePoints',
            'EffectBonusCoefficient', 'BonusCoefficientFromAP', 'Coefficient', 'PvpMultiplier',
            'ClassID', 'SpecID', 'ChrSpecializationID', 'SkillLine', 'SkillLineID',
            'TraitNodeID', 'TraitNodeEntryID', 'TraitDefinitionID', 'ItemID', 'QuestID',
            'CreatureID', 'MapID', 'AreaID', 'CurrencyID', 'AchievementID', 'FileDataID',
            'SourceSpellID', 'CreatureDisplayInfoID', 'SpeciesID', 'SourceTypeEnum', 'IconFileDataID',
            'VehicleID', 'VehicleSeatID', 'Flags', 'FlagsB', 'AttachmentID',
            'CameraEnteringDelay', 'CameraEnteringDuration', 'MaxScalingLevel', 'ScalesFromItemLevel',
            'MinScalingLevel', 'ScalingClass', 'ScalingClassRestricted',
        ]
        field_labels = {
            'ID': '记录 ID', 'Name_lang': '名称', 'Name': '名称', 'DisplayName_lang': '显示名', 'Title_lang': '标题',
            'Display_lang': '显示名', 'Description_lang': '描述', 'AuraDescription_lang': '光环描述',
            'ObjectiveText_lang': '目标文本', 'Text_lang': '文本', 'ItemLevel': '物品等级',
            'InventoryType': '装备栏位类型', 'OrderIndex': '排序', 'CriteriaID': '条件 ID',
            'Parent': '父节点 ID', 'CooldownSetID': '冷却组 ID',
            'VerifiedBuild': '数据 build', 'SpellID': '技能 ID', 'EffectIndex': '效果序号',
            'Effect': '效果类型', 'EffectAura': '光环类型', 'EffectBasePointsF': '基础数值F',
            'EffectBasePoints': '基础数值', 'EffectBonusCoefficient': '法强系数',
            'BonusCoefficientFromAP': '攻强系数', 'Coefficient': '系数', 'PvpMultiplier': 'PvP 系数',
            'ClassID': '职业 ID', 'SpecID': '专精 ID', 'ChrSpecializationID': '专精 ID',
            'SkillLine': '技能线', 'SkillLineID': '技能线', 'TraitNodeID': '天赋节点',
            'TraitNodeEntryID': '天赋节点条目', 'TraitDefinitionID': '天赋定义', 'ItemID': '物品 ID',
            'QuestID': '任务 ID', 'CreatureID': '生物 ID', 'MapID': '地图 ID', 'AreaID': '区域 ID',
            'CurrencyID': '货币 ID', 'AchievementID': '成就 ID', 'FileDataID': '文件 ID',
            'SourceSpellID': '来源技能 ID', 'CreatureDisplayInfoID': '生物外观 ID', 'SpeciesID': '宠物品种 ID',
            'SourceTypeEnum': '来源类型', 'IconFileDataID': '图标文件 ID', 'VehicleID': '载具 ID',
            'VehicleSeatID': '载具座位 ID', 'Flags': '标志位', 'FlagsB': '标志位 B',
            'AttachmentID': '挂点 ID', 'CameraEnteringDelay': '进入相机延迟', 'CameraEnteringDuration': '进入相机时长',
            'MaxScalingLevel': '最高缩放等级', 'MinScalingLevel': '最低缩放等级',
            'ScalesFromItemLevel': '随物品等级缩放', 'ScalingClass': '缩放职业',
            'ScalingClassRestricted': '缩放职业限制',
        }
        table_labels = {
            'spellname': '技能名称', 'spelldescription': '技能描述', 'spelleffect': '技能效果',
            'spellscripttext': '技能脚本文本', 'spellmisc': '技能杂项', 'spellpower': '资源消耗', 'spellcooldowns': '冷却',
            'spellduration': '持续时间', 'spellradius': '半径', 'spellrange': '距离',
            'spellscaling': '技能缩放', 'spellequippeditems': '技能装备限制',
            'chrspecialization': '专精', 'skilllineability': '技能线关联', 'talent': '天赋',
            'traitnode': '天赋节点', 'traitnodeentry': '天赋节点条目', 'traitdefinition': '天赋定义',
            'modifiertree': '条件/规则树', 'item': '物品', 'itemsparse': '物品文本', 'itemeffect': '物品效果',
            'itemxitemeffect': '物品-效果关联', 'gameobjects': '世界交互物',
            'journalencounter': '地下城/团本首领',
            'journalencountersection': '地下城手册文本', 'questv2': '任务', 'questline': '任务线',
            'creature': '生物/NPC', 'creaturedisplayinfo': '生物模型', 'map': '地图', 'areatable': '区域',
            'currencytypes': '货币', 'achievement': '成就', 'mount': '坐骑', 'vehicleseat': '载具座位',
            'battlepetspecies': '战斗宠物品种',
        }
        table_relationships = {
            'spelleffect': 'SpellEffect.SpellID → SpellName.ID；EffectIndex/EffectAura/EffectBasePoints 是技能效果字段',
            'spellname': 'SpellName.ID = SpellID；Name_lang 是技能名称',
            'spelldescription': 'SpellDescription.ID = SpellID；Description_lang 是技能描述',
            'spellscripttext': 'SpellScriptText.ID = record_id；Text_lang 是技能/脚本文本内容',
            'traitnodeentry': 'TraitNodeEntry.TraitDefinitionID → TraitDefinition.ID；通常再关联 SpellID/天赋节点',
            'traitdefinition': 'TraitDefinition.ID；SpellID/OverrideName_lang 指向天赋展示对象',
            'itemeffect': 'ItemEffect.SpellID → SpellName.ID；ItemXItemEffect.ItemEffectID 可反查物品',
            'itemxitemeffect': 'ItemXItemEffect.ItemID → ItemSparse.ID；ItemEffectID → ItemEffect.ID',
            'itemsparse': 'ItemSparse.ID = ItemID；Display_lang/Name_lang 是物品名',
            'questv2clitask': 'QuestV2CliTask.QuestID → QuestV2.ID；ObjectiveText_lang 是任务目标文本',
            'questv2': 'QuestV2.ID = QuestID；Title_lang/Name_lang 是任务名',
            'mount': 'Mount.ID = MountID；Name_lang 是坐骑名；SourceSpellID → SpellName.ID；CreatureDisplayInfoID 是外观',
            'battlepetspecies': 'BattlePetSpecies.ID/SpeciesID；CreatureID 指向生物；SourceTypeEnum 是来源类型',
            'vehicleseat': 'VehicleSeat.ID = 座位记录；VehicleID/AttachmentID/Flags 是载具座位配置字段',
            'modifiertree': 'ModifierTree.ID = 条件节点；Parent/Operator/Amount/Type 字段组成规则树',
        }
        category_impacts = {
            '技能/法术': ('技能表现与战斗机制', '可能涉及伤害、治疗、资源、冷却、持续时间、范围或触发逻辑。'),
            '天赋': ('天赋选择与构筑', '可能改变天赋收益、选择优先级或与其他技能的联动。'),
            '天赋树': ('天赋路径与节点关系', '可能改变节点收益、前置关系或构筑路径。'),
            '物品/装备': ('装备表现与物品效果', '可能涉及属性、特效、使用效果、掉落或装备限制。'),
            '世界交互物': ('地图交互对象', '来源记录涉及世界物件；只有状态或 ID 时不能推断具体玩法影响。'),
            '地下城手册': ('副本机制说明', '可能涉及首领、技能说明、阶段提示或手册展示。'),
            '任务': ('任务流程与目标', '可能涉及接取条件、目标文本、进度或奖励关联。'),
            '生物/NPC': ('NPC 行为与外观', '可能涉及生物配置、交互、模型或关联技能。'),
            '地图/区域': ('地图与区域内容', '可能涉及地图配置、区域归属、场景或内容入口。'),
            '区域': ('区域规则与内容', '可能涉及区域配置、条件或场景表现。'),
            '货币': ('货币获取与消耗', '可能涉及货币名称、上限、来源或用途。'),
            '成就': ('成就条件与展示', '可能涉及达成条件、进度或奖励关联。'),
            '坐骑': ('坐骑获取与展示', '可能涉及来源技能、外观或收藏信息。'),
            '载具/交互': ('载具操作与交互', '可能涉及座位、相机、挂点或交互规则。'),
            '幻化': ('幻化外观与收藏', '可能涉及外观来源、解锁条件或展示。'),
            '收藏': ('收藏获取与展示', '可能涉及收藏来源、状态或展示信息。'),
            '界面': ('界面显示与交互', '可能涉及客户端展示、提示或交互配置。'),
            '要塞/追随者': ('追随者与要塞系统', '可能涉及任务、能力、奖励或系统配置。'),
            '宠物': ('宠物属性与来源', '可能涉及品种、技能、外观或获取方式。'),
            '角色/职业': ('角色与职业规则', '可能涉及职业、专精、种族或角色配置。'),
            '其他 DB2': ('底层系统配置', '当前只能确认底层 DB2 对象发生热修，需要结合字段和游戏内表现复核。'),
        }

        def esc(s):
            return html.escape(str(s or ""))

        def norm_table(t):
            return str(t or '').strip()

        def tkey(t):
            return norm_table(t).lower()

        def bilingual_label(label_map, raw):
            raw_text = str(raw or '').strip()
            zh = label_map.get(raw_text) or label_map.get(raw_text.lower())
            return f"{zh} / {raw_text}" if zh and zh != raw_text else raw_text

        def table_label(t):
            return bilingual_label(table_labels, norm_table(t))

        def field_label(f):
            return bilingual_label(field_labels, str(f or '').strip())

        def table_relationship(t):
            return table_relationships.get(tkey(t)) or f"{table_label(t)}.ID = record_id；字段含义见当前行字段标签"

        def table_system(t):
            return table_category(t)

        def impact_category(value):
            raw = str(value or '').strip()
            if raw in category_impacts:
                return raw
            low = raw.lower()
            for needle, label in category_rules:
                if needle in low:
                    return label
            for label in category_impacts:
                if label and label in raw:
                    return label
            return '其他 DB2'

        def impact_copy(value):
            return category_impacts.get(impact_category(value), category_impacts['其他 DB2'])

        def hotfix_table_url(table_name='', push_id=0):
            # Wago currently ignores filter[push_id]/filter[table_name]; its
            # locale+push search is the smallest proven working source link.
            return self._hotfix_url(push_id=push_id, locale=locale)

        def fetch_row(table_name, record_id):
            nonlocal enrich_left
            key = (norm_table(table_name), int(record_id or 0))
            if key in row_cache:
                return row_cache[key]
            if enrich_left <= 0 or not db2_build or key[1] <= 0:
                row_cache[key] = None
                return None
            old_locale = getattr(self, 'locale', None)
            try:
                if locale and old_locale is not None:
                    self.locale = locale
                row = self._fetch_db2_row_by_id(key[0], db2_build, key[1])
            except Exception:
                row = None
            finally:
                if old_locale is not None:
                    self.locale = old_locale
            enrich_left -= 1
            row_cache[key] = row if isinstance(row, dict) else None
            return row_cache[key]

        def first_text(row):
            if not isinstance(row, dict):
                return ''
            for k in ('Name_lang', 'Name', 'DisplayName_lang', 'Display_lang', 'Title_lang'):
                v = row.get(k)
                if isinstance(v, str) and v.strip():
                    return self._cleanup_unresolved_tooltip_tokens(v.strip())
            for k in ('Description_lang', 'AuraDescription_lang', 'Text_lang'):
                v = row.get(k)
                if isinstance(v, str) and v.strip():
                    if facts is not None:
                        txt = self._cleanup_unresolved_tooltip_tokens(v.strip())
                    else:
                        sid = self._to_int(row.get('SpellID') or row.get('ID') or 0)
                        txt, _removed = self._render_spell_text_plain(db2_build, sid, v.strip())
                    txt = re.sub(r'\s+', ' ', txt.strip())
                    return txt[:220] + ('…' if len(txt) > 220 else '')
            return ''

        def spell_name(spell_id):
            spell_id = self._to_int(spell_id or 0)
            if spell_id <= 0:
                return ''
            if spell_id in spell_name_cache:
                return spell_name_cache[spell_id]
            name = ''
            row = fetch_row('SpellName', spell_id)
            if isinstance(row, dict):
                name = self._clean_external_text(row.get('Name_lang') or row.get('Name') or '')
            if not name and facts is None:
                try:
                    fetched = self._fetch_spell_names_concurrent(db2_build, [spell_id]) if db2_build else {}
                    name = self._clean_external_text((fetched or {}).get(spell_id))
                except Exception:
                    name = ''
            spell_name_cache[spell_id] = name
            return name

        def summarize_row(table_name, record_id, row):
            key = tkey(table_name)
            if not isinstance(row, dict):
                return ''
            if key == 'spelleffect':
                sid = self._extract_spell_id('spelleffect', row)
                sname = spell_name(sid)
                idx = row.get('EffectIndex')
                bits = []
                for k in ('Effect', 'EffectAura', 'EffectBasePointsF', 'EffectBasePoints', 'EffectBonusCoefficient', 'BonusCoefficientFromAP', 'Coefficient', 'PvpMultiplier'):
                    v = row.get(k)
                    if v is not None and str(v) != '':
                        bits.append(f"{field_label(k)}={v}")
                index_label = str(self._to_int(idx) + 1) if idx is not None and str(idx).strip() else '未标明'
                title = f"{sname or ('Spell ' + str(sid))} / 效果#{index_label}" if sid else f"效果记录 {record_id}"
                return title + ("：" + '，'.join(bits[:6]) if bits else '')
            if key in ('spellname', 'spelldescription'):
                sid = record_id
                sname = spell_name(sid)
                brief = first_text(row)
                return f"{sname or ('Spell ' + str(sid))}" + (f"：{brief}" if brief else '')
            if key.startswith('spell'):
                sid = self._extract_spell_id(key, row) or record_id
                sname = spell_name(sid)
                brief = first_text(row)
                return f"{sname or ('Spell ' + str(sid))}" + (f"：{brief}" if brief else '')
            return first_text(row)

        def row_fields_html(table_name, record_id, row, fact=None):
            impact_title, impact_description = impact_copy(table_name)
            semantic_html = (
                "<div class='semantic-fallback'>"
                f"<div class='semantic-line impact-semantic'><span>可能影响</span><strong>{esc(impact_title)}</strong><small>{esc(impact_description)}</small></div>"
                f"<div class='semantic-line'><span>DB2 表</span><strong>{esc(table_label(table_name))}</strong></div>"
                f"<div class='semantic-line'><span>类别</span><strong>{esc(table_system(table_name))}</strong></div>"
                f"<div class='semantic-line'><span>字段关系</span><strong>{esc(table_relationship(table_name))}</strong></div>"
                f"<div class='semantic-line'><span>追踪键</span><strong>{esc(norm_table(table_name))} #{int(record_id or 0)}</strong></div>"
                "</div>"
            )
            if not isinstance(row, dict):
                return semantic_html + "<div class='muted'>未读取到当前行字段；保留 DB2 表、record_id、push 作为追踪键。</div>"

            key = tkey(table_name)
            text_fields = {
                'Name_lang', 'Name', 'DisplayName_lang', 'Title_lang',
                'Description_lang', 'AuraDescription_lang', 'Text_lang', 'ObjectiveText_lang',
                'OverrideName_lang', 'Display_lang',
            }
            id_fields = {
                'SpellID', 'EffectIndex', 'ClassID', 'SpecID', 'ChrSpecializationID',
                'TraitNodeID', 'TraitNodeEntryID', 'TraitDefinitionID', 'ItemID', 'QuestID',
                'CreatureID', 'MapID', 'AreaID', 'CurrencyID', 'AchievementID', 'SourceSpellID',
                'CreatureDisplayInfoID', 'SpeciesID', 'VehicleID', 'VehicleSeatID',
            }
            metadata_noise_fields = {'ID', 'VerifiedBuild'}
            default_one_fields = {'PvpMultiplier', 'GroupSizeBasePointsCoefficient', 'EffectChainAmplitude'}

            def compact_value(v, max_len=260, field_name=''):
                text = str(v).strip()
                if field_name in text_fields and fact is None:
                    text, _removed = self._render_spell_text_plain(db2_build, record_id, text)
                else:
                    text = self._cleanup_unresolved_tooltip_tokens(text)
                text = re.sub(r'\s+', ' ', text)
                return text[:max_len] + ('…' if len(text) > max_len else '')

            def is_zeroish(v):
                s = str(v).strip()
                if s in ('', '0', '0.0', '0.00', '0.000000', '0.0000000', '0.00000000'):
                    return True
                try:
                    return float(s) == 0.0
                except Exception:
                    return False

            def is_default_noise(field, v):
                if v is None or str(v).strip() == '':
                    return True
                if field in metadata_noise_fields:
                    return True
                if is_zeroish(v):
                    return True
                if field in default_one_fields:
                    try:
                        return float(str(v).strip()) == 1.0
                    except Exception:
                        return str(v).strip() == '1'
                # 大量 Flag/坐标/相机字段只有在非零时才有阅读价值；零值进折叠详情。
                low = field.lower()
                if (low.startswith('flags') or 'camera' in low or 'pos_' in low) and is_zeroish(v):
                    return True
                return False

            ordered_field_names = []
            for k in readable_fields:
                if k in row and k not in ordered_field_names:
                    ordered_field_names.append(k)
            for k in row.keys():
                if k not in ordered_field_names:
                    ordered_field_names.append(k)

            primary_names = []
            for k in ordered_field_names:
                if k not in row:
                    continue
                v = row.get(k)
                if v is None or str(v).strip() == '':
                    continue
                if k in text_fields:
                    primary_names.append(k)
                    continue
                if k in id_fields:
                    primary_names.append(k)
                    continue
                if k in readable_fields and not is_default_noise(k, v):
                    primary_names.append(k)
                    continue
                if k not in readable_fields and not is_default_noise(k, v):
                    # 非白名单字段只展示少量真正有值的字段，避免内部字段淹没正文。
                    primary_names.append(k)

            # 去重并限制主卡片字段数量；完整原始字段放到折叠区。
            seen = set()
            primary_names = [k for k in primary_names if not (k in seen or seen.add(k))]
            if key == 'spelleffect':
                priority = ['SpellID', 'EffectIndex', 'Effect', 'EffectAura', 'EffectBasePointsF', 'EffectBasePoints', 'EffectBonusCoefficient', 'BonusCoefficientFromAP', 'Coefficient', 'PvpMultiplier']
            else:
                priority = list(text_fields) + list(id_fields)
            primary_names = sorted(primary_names, key=lambda k: (priority.index(k) if k in priority else 999, ordered_field_names.index(k) if k in ordered_field_names else 9999))[:14]

            chips = []
            for k in primary_names:
                v = row.get(k)
                text = compact_value(v, field_name=k)
                css = 'field primary' if k in readable_fields or k in text_fields or k in id_fields else 'field raw important'
                chips.append(f"<div class='{css}'><span>{esc(field_label(k))}</span><strong>{esc(text)}</strong></div>")

            field_html = "<div class='fields important-fields'>" + ''.join(chips) + "</div>" if chips else "<div class='muted'>当前行没有非默认字段可展示；完整 DB2 原始字段已收起。</div>"

            raw_chips = []
            raw_count = 0
            for k in ordered_field_names:
                if k not in row:
                    continue
                v = row.get(k)
                if v is None or str(v).strip() == '':
                    continue
                raw_count += 1
                text = compact_value(v, max_len=520, field_name=k)
                raw_chips.append(f"<div class='field raw'><span>{esc(field_label(k))}</span><strong>{esc(text)}</strong></div>")
                if raw_count >= 120:
                    break
            if raw_chips:
                if raw_count < sum(1 for _k, _v in row.items() if _v is not None and str(_v).strip() != ''):
                    raw_chips.append("<div class='field raw'><span>更多字段</span><strong>超过 120 个原始字段未展开</strong></div>")
                raw_description = (
                    '查看本次 Hotfix payload 原始字段（最多前 120 个；仅为新值，不代表每个字段都发生变化）'
                    if fact is not None and fact.get('after_verified') else
                    '查看 DB2 基表参考字段（最多前 120 个，含 0 / 默认值 / 内部字段；非热修生效值）'
                )
                raw_html = (
                    f"<details class='raw-fields'><summary>{raw_description}</summary>"
                    "<div class='fields raw-grid'>" + ''.join(raw_chips) + "</div></details>"
                )
            else:
                raw_html = ''
            return semantic_html + field_html + raw_html

        def table_category(t):
            key = tkey(t)
            for needle, label in category_rules:
                if needle in key:
                    return label
            return '其他 DB2'

        def sort_key_table(item):
            t, c = item
            key = tkey(t)
            cat = table_category(t)
            # 全量 hotfix 报告按所有表排序：先按类别稳定聚合，再按变更量和表名；不再把技能/天赋硬塞到最前。
            return (cat, -int(c or 0), key)

        ordered_stats = sorted(table_stats, key=sort_key_table)
        ordered_keys = [tkey(t) for t, _ in ordered_stats]
        table_lookup = {tkey(t): (t, c) for t, c in table_stats}
        category_counts = {}
        for t, c in table_stats:
            cat = table_category(t)
            bucket = category_counts.setdefault(cat, {'tables': 0, 'rows': 0})
            bucket['tables'] += 1
            bucket['rows'] += int(c or 0)

        category_cards = []
        for cat, meta in sorted(category_counts.items(), key=lambda x: (-x[1]['rows'], x[0])):
            impact_title, impact_description = impact_copy(cat)
            category_cards.append(
                f"<button type='button' class='impact-filter' data-hotfix-category='{esc(cat)}' aria-pressed='false' title='{esc(impact_description)}'>"
                f"<span>{esc(cat)}</span><strong>{int(meta['rows'])}</strong><em>{esc(impact_title)} · {int(meta['tables'])} 张表</em></button>"
            )

        stats_rows = []
        for t, c in ordered_stats:
            cat = table_category(t)
            stats_rows.append(
                f"<tr><td class='tbl'><a href='#table-{esc(tkey(t))}'>{esc(table_label(t))}</a><small>{esc(cat)}</small></td><td class='num'>{int(c or 0)}</td></tr>"
            )

        toc_items = []
        current_cat = None
        for key in ordered_keys[:120]:
            t, c = table_lookup.get(key) or (key, 0)
            cat = table_category(t)
            if cat != current_cat:
                toc_items.append(f"<div class='toc-cat'>{esc(cat)}</div>")
                current_cat = cat
            toc_items.append(f"<a href='#table-{esc(key)}'>{esc(table_label(t))}<span>{int(c or 0)}</span></a>")

        relationship_cards = []
        for key in ordered_keys[:120]:
            t, c = table_lookup.get(key) or (key, 0)
            cat = table_category(t)
            relation = table_relationship(t)
            relationship_cards.append(
                f"<article class='system-card' data-category='{esc(cat)}' data-search='{esc((table_system(t)+' '+table_label(t)+' '+relation).lower())}'>"
                f"<div><span>{esc(table_system(t))}</span><strong>{esc(table_label(t))}</strong></div>"
                f"<p><b>字段关系：</b>{esc(relation)}</p>"
                f"<a href='#table-{esc(key)}'>查看 {int(c or 0)} 条 DB2 记录</a>"
                "</article>"
            )
        system_overview = (
            "<section class='systems-overview' id='systems-overview'>"
            "<div class='table-head'><div><span class='section-kicker'>技术解释</span><h2>对象与字段关系</h2>"
            "<p>需要追踪热修来源时，先看对象和字段之间的关联路径，再进入下方 DB2 原始记录。</p></div></div>"
            + ''.join(relationship_cards)
            + "</section>"
        ) if relationship_cards else ''

        detail_sections = []
        hotfix_sample_rows = []
        for table_name, _count in table_stats:
            raw_rows = by_table.get(table_name) or by_table.get(norm_table(table_name)) or []
            seen_rids = set()
            for raw_row in raw_rows:
                rid = self._to_int((raw_row or {}).get('record_id') or 0)
                pid = self._to_int((raw_row or {}).get('push_id') or to_push)
                key = (pid, hotfix_record_identity(raw_row))
                identity = key if facts is not None else rid
                if rid <= 0 or identity in seen_rids:
                    continue
                seen_rids.add(identity)
                fact = fact_lookup.get(key)
                hotfix_sample_rows.append({**raw_row, 'decoded_after': fact.get('after') or {}} if fact is not None else raw_row)
                if len(seen_rids) >= sample_per_table:
                    break

        object_graph = None
        try:
            object_graph = WagoDB2GraphService(
                build=db2_build,
                locale=locale,
                client=WagoDB2Client(build=db2_build, locale=locale, provider=self),
                max_enrich=max(0, int(enrich_max or 0)),
            ).resolve_hotfix_rows(hotfix_sample_rows)
        except Exception:
            object_graph = None

        def clean_report_text(value):
            return self._cleanup_unresolved_tooltip_tokens(str(value or ''))

        def frozen_display_name(row):
            return next((clean_report_text(row[k]) for k in (
                'Name_lang', 'Display_lang', 'Title_lang', 'DisplayName_lang', 'OverrideName_lang', 'Name',
            ) if isinstance(row.get(k), str) and row[k].strip()), '')

        def placeholder_object_title(title, obj_kind, object_id):
            generic = rf'(?:{re.escape(str(obj_kind))}|Item|Quest|Spell|Object|Record|Talent|物品|任务|技能|对象|记录|天赋对象)?\s*#?{re.escape(str(object_id))}'
            return bool(re.fullmatch(generic, str(title or ''), flags=re.I))

        resolved_objects_by_source = {}
        for resolved_obj in list(getattr(object_graph, 'objects', []) or []):
            for source_ref in resolved_obj.source_records or []:
                resolved_objects_by_source[(tkey(source_ref.table), int(source_ref.record_id or 0))] = resolved_obj

        known_build_versions = {}
        for fact in facts or []:
            short = str((fact.get('source') or {}).get('build') or '').strip()
            full = str(fact.get('source_build') or '').strip()
            if short.isdigit() and full and self._extract_build_number(full) == short:
                known_build_versions.setdefault(short, set()).add(full)

        def source_version(fact):
            if not fact:
                return ''
            version = str(fact.get('source_build') or '').strip()
            short = str((fact.get('source') or {}).get('build') or '').strip()
            if version:
                return version if not short.isdigit() or self._extract_build_number(version) == short else ''
            versions = known_build_versions.get(short) or set()
            if len(versions) == 1:
                return next(iter(versions))
            return db2_build if short and short == self._extract_build_number(db2_build) else ''

        # Identity labels are build-scoped, unlike the report-end generic graph
        # title. One database query per source build, not one Wago request per ID.
        source_spell_ids = {}
        frozen_name_history = {'spell': {}, 'item': {}, 'trait': {}}
        for fact in facts or []:
            if not fact.get('after_verified'):
                continue
            source = fact.get('source') or {}
            row = fact.get('after') or {}
            if not isinstance(row, dict):
                continue
            version = source_version(fact)
            if not version:
                continue
            table = tkey(source.get('table_name'))
            rid = self._to_int(source.get('record_id'))
            push = self._to_int(source.get('push_id'))
            sid = self._to_int(row.get('SpellID') or (row.get('ID') if table in (
                'spell', 'spellname', 'spelldescription', 'spellmisc') else 0))
            if sid > 0 and (table.startswith('spell') or table == 'traitdefinition'):
                source_spell_ids.setdefault(version, set()).add(sid)
            if table == 'spellname' and sid > 0:
                name = clean_report_text(row.get('Name_lang') or row.get('Name') or '').strip()
                if name:
                    frozen_name_history['spell'].setdefault((version, sid), []).append((push, name))
            if table == 'itemsparse' and rid > 0:
                name = clean_report_text(row.get('Display_lang') or row.get('Name_lang') or '').strip()
                if name:
                    frozen_name_history['item'].setdefault((version, rid), []).append((push, name))
            if table == 'traitdefinition' and rid > 0:
                name = clean_report_text(row.get('OverrideName_lang') or row.get('Name_lang') or '').strip()
                if name:
                    frozen_name_history['trait'].setdefault((version, rid), []).append((push, name))
        # A few status=1 rows have no decoded Hotfix payload. Resolve only their
        # object label from the exact client DB2 build, never their changed value.
        lookup_limit = max(0, min(6, int(getattr(settings, 'WAGO_HOTFIX_READER_NAME_LOOKUPS', 6) or 0)))
        name_candidates = {}
        if lookup_limit and facts is not None:
            for fact in facts:
                source = fact.get('source') or {}
                table = tkey(source.get('table_name'))
                version = source_version(fact)
                if (table not in ('traitdefinition', 'itemsparse') or not version or
                        fact.get('after_verified') or source.get('data') is None or
                        self._to_int(source.get('status')) != 1):
                    continue
                rid = self._to_int(source.get('record_id'))
                if rid > 0:
                    name_candidates[(('TraitDefinition' if table == 'traitdefinition' else 'ItemSparse'), version, rid)] = None
            for fact in facts:
                source = fact.get('source') or {}
                if tkey(source.get('table_name')) != 'itemspecoverride' or not fact.get('after_verified'):
                    continue
                version = source_version(fact)
                item_id = self._to_int((fact.get('after') or {}).get('ItemID'))
                push = self._to_int(source.get('push_id'))
                existing = frozen_name_history['item'].get((version, item_id)) or []
                if version and item_id > 0 and not any(pid <= push for pid, _name in existing):
                    name_candidates[('ItemSparse', version, item_id)] = None
        db2_identity_names = {}
        for table, version, rid in sorted(name_candidates,
                                         key=lambda key: (0 if key[0] == 'TraitDefinition' else 1,
                                                          key[1], key[2]))[:lookup_limit]:
            row = self._fetch_hotfix_db2_identity_row(table, version, rid, locale)
            key = 'OverrideName_lang' if table == 'TraitDefinition' else 'Display_lang'
            name = clean_report_text((row or {}).get(key) or (row or {}).get('Name_lang') or '').strip()
            if name:
                db2_identity_names[(table, version, rid)] = name
        scoped_spell_names = {}
        for version, ids in source_spell_ids.items():
            try:
                cached = snapshot_metadata_by_build.get(version) or {}
                metadata_for_source = (cached if ids.issubset(cached) else
                                       database_spell_metadata(ids, branch, version, allow_compatible_name=True))
                for sid, metadata in metadata_for_source.items():
                    name = self._clean_external_text((metadata or {}).get('name') or '').strip()
                    if name:
                        scoped_spell_names[(version, self._to_int(sid))] = name
            except Exception as exc:
                logger.warning('[WagoSkillDiffMonitor] Hotfix build-scoped names unavailable: %s', exc)

        def scoped_name(kind, record_id, version, push):
            if not version or not record_id:
                return ''
            history = frozen_name_history[kind].get((version, record_id)) or []
            previous = [(pid, name) for pid, name in history if pid <= push]
            if previous:
                return max(previous, key=lambda pair: pair[0])[1]
            if kind == 'spell':
                return scoped_spell_names.get((version, record_id), '')
            table = 'ItemSparse' if kind == 'item' else 'TraitDefinition'
            return db2_identity_names.get((table, version, record_id), '')

        def reader_identity(table_name, record_id, row, source_build='', source_push=0):
            key = tkey(table_name)
            row = row if isinstance(row, dict) else {}
            category = table_category(table_name)
            resolved_obj = resolved_objects_by_source.get((key, int(record_id or 0)))
            if resolved_obj:
                obj_kind = clean_report_text(resolved_obj.kind) or 'object'
                obj_category = impact_category(clean_report_text(resolved_obj.category) or category)
                obj_title = clean_report_text(resolved_obj.title or resolved_obj.object_id)
                payload_name = frozen_display_name(row) if facts is not None else ''
                object_id = self._to_int(resolved_obj.object_id)
                name = ''
                if facts is not None and obj_kind in ('spell', 'item', 'trait'):
                    if obj_kind == 'spell':
                        name = payload_name if key == 'spellname' else scoped_name('spell', object_id, source_build, source_push)
                    elif obj_kind == 'item':
                        name = (payload_name if key == 'itemsparse' else
                                scoped_name('item', object_id, source_build, source_push))
                    else:
                        definition_id = self._to_int(row.get('TraitDefinitionID') or object_id)
                        name = payload_name or scoped_name('trait', definition_id, source_build, source_push)
                    obj_title = (name or (obj_title if not source_build else '') or
                                 {'spell': f'技能 #{object_id}', 'item': f'物品 #{object_id}',
                                  'trait': f'天赋对象 #{object_id}'}[obj_kind])
                elif payload_name and (not obj_title or placeholder_object_title(obj_title, obj_kind, resolved_obj.object_id)):
                    obj_title = payload_name
                kind_label = clean_report_text(resolved_obj.category) or obj_category
                return f"{obj_kind}:{resolved_obj.object_id}", obj_category, obj_title, kind_label
            if key.startswith('spell'):
                spell_id = self._extract_spell_id(key, row) or (record_id if key in ('spellname', 'spelldescription') else 0)
                name = ((scoped_name('spell', spell_id, source_build, source_push) if facts is not None else spell_name(spell_id))
                        if spell_id else first_text(row))
                return f"spell:{spell_id or record_id}", category, name or f"技能 #{spell_id or record_id}", '技能'
            if 'item' in key:
                object_id = self._to_int(row.get('ItemID') or row.get('ID') or record_id)
                name = first_text(row) if key == 'itemsparse' else scoped_name('item', object_id, source_build, source_push)
                return f"item:{object_id}", category, name or f"物品 #{object_id}", '物品'
            if 'quest' in key:
                object_id = self._to_int(row.get('QuestID') or row.get('ID') or record_id)
                return f"quest:{object_id}", category, first_text(row) or f"任务 #{object_id}", '任务'
            if 'map' in key or 'area' in key:
                object_id = self._to_int(row.get('MapID') or row.get('AreaID') or row.get('ID') or record_id)
                return f"world:{key}:{object_id}", category, first_text(row) or f"{table_label(table_name)} #{object_id}", '地图与区域'
            if 'creature' in key:
                object_id = self._to_int(row.get('CreatureID') or row.get('ID') or record_id)
                return f"creature:{object_id}", category, first_text(row) or f"生物 #{object_id}", '生物/NPC'
            object_id = self._to_int(row.get('ID') or record_id)
            return f"record:{key}:{object_id}", category, first_text(row) or f"{table_label(table_name)} #{object_id}", table_category(table_name)

        def reader_facts(table_name, record_id, row, fact=None):
            if fact is not None:
                if not fact.get('after_verified'):
                    source = fact.get('source') or {}
                    status = self._to_int(source.get('status'))
                    if source.get('data') is None and status in (2, 3, 4):
                        action = {2: '删除', 3: '失效', 4: '未公开'}[status]
                        return [f'Wago 来源状态：{action}（data=null，无可解码新值）；具体字段未核实。']
                    return ['本次 Wago Hotfix 未提供可解码的新字段；具体内容未核实。']
                changes = fact.get('changes') or []
                if fact.get('before_verified') and not changes:
                    return ['同区域前后 payload 已核对，本记录没有可核实的字段值变化。']
                after = fact.get('after') or {}
                text_keys = (
                    'Name_lang', 'Display_lang', 'Title_lang', 'DisplayName_lang', 'Name',
                    'Description_lang', 'AuraDescription_lang', 'ObjectiveText_lang',
                    'Text_lang', 'OverrideName_lang',
                )
                relation_keys = (
                    'SpellID', 'ItemID', 'QuestID', 'CreatureID', 'SourceSpellID',
                    'EffectIndex', 'TraitNodeID', 'TraitNodeEntryID', 'CriteriaID',
                    'Parent', 'CooldownSetID', 'JournalEncounterID', 'ItemDisplayInfoID',
                )
                value_keys = (
                    'EffectBasePointsF', 'EffectBasePoints', 'EffectBonusCoefficient',
                    'BonusCoefficientFromAP', 'Coefficient', 'PvpMultiplier', 'ItemLevel',
                    'MaxTargets', 'InventoryType', 'OrderIndex', 'Amount',
                    'RecoveryTime', 'CategoryRecoveryTime', 'Operator', 'Type', 'Asset',
                )
                if fact.get('before_verified'):
                    # A normal report shows the verified *new* values only; the
                    # dedicated class projection owns before/after comparison.
                    context = ['SpellID', 'EffectIndex'] if tkey(table_name) == 'spelleffect' else []
                    chosen = list(dict.fromkeys(
                        [field for field in context if field in after]
                        + [item['field'] for item in changes if item.get('field') in after]
                    ))
                else:
                    useful = [k for k, v in after.items() if k not in ('ID', 'VerifiedBuild')
                              and v is not None and (str(v).strip() not in ('', '0', '0.0')
                                  or (k == 'EffectIndex' and tkey(table_name) == 'spelleffect'))]
                    priority = text_keys + relation_keys + value_keys
                    semantic = [k for k in priority if k in useful]
                    # Opaque flags and masks are not user-facing interpretations;
                    # show one raw key only when no clearer payload field exists.
                    extra = [k for k in useful if k not in semantic]
                    chosen = semantic + ([] if semantic else extra[:2])
                lines = []
                for field in chosen[:6]:
                    value = after.get(field)
                    if value is None or str(value).strip() == '':
                        continue
                    if field == 'EffectIndex' and tkey(table_name) == 'spelleffect':
                        value = f'{value}（第 {self._to_int(value) + 1} 个效果）'
                    value = re.sub(r'\s+', ' ', clean_report_text(value)).strip()
                    if not value:
                        continue
                    if len(value) > 220:
                        value = value[:220] + '…'
                    lines.append(f'{field_label(field)}：{value}')
                return lines or ['新 payload 已解码；除记录 ID 外没有可读的新值字段，完整内容见技术明细。']
            key = tkey(table_name)
            if not isinstance(row, dict) or not row:
                return [f"已确认 {table_label(table_name)} 记录发生热修，但当前 build 暂未还原出可读字段。"]

            def value(field):
                raw = row.get(field)
                if raw is None or str(raw).strip() == '':
                    return ''
                return clean_report_text(raw).strip()

            facts = []
            if key == 'spelleffect':
                index = self._to_int(row.get('EffectIndex') or 0) + 1
                values = []
                for field, label in (
                    ('EffectBasePointsF', '基础值'), ('EffectBasePoints', '基础值'),
                    ('EffectBonusCoefficient', '法术强度系数'), ('BonusCoefficientFromAP', '攻击强度系数'),
                    ('Coefficient', '通用系数'), ('PvpMultiplier', 'PvP 倍率'),
                ):
                    current = value(field)
                    if current and f"{label} {current}" not in values:
                        values.append(f"{label} {current}")
                if values:
                    facts.append(f"第 {index} 个技能效果的客户端 DB2 基表记录（非热修生效值）：{'，'.join(values)}。")
                else:
                    facts.append(f"第 {index} 个技能效果配置发生热修。")
            elif key == 'spellscaling':
                min_level = value('MinScalingLevel')
                max_level = value('MaxScalingLevel')
                if min_level or max_level:
                    facts.append(f"当前等级缩放范围：{min_level or '未标明'}–{max_level or '未标明'}。")
                if value('ScalesFromItemLevel') not in ('', '0', '0.0'):
                    facts.append('当前设置为随物品等级缩放。')
            elif key in ('spelldescription', 'spellscripttext'):
                text = first_text(row)
                if text:
                    facts.append(f"当前文本：{text}")
            elif key in ('spellcooldowns', 'spellcategory'):
                cooldown = value('RecoveryTime') or value('CategoryRecoveryTime')
                if cooldown:
                    try:
                        seconds = float(cooldown) / 1000
                        cooldown = f"{seconds:g} 秒"
                    except Exception:
                        pass
                    facts.append(f"当前冷却记录：{cooldown}。")
            elif 'item' in key:
                description = value('Description_lang') or value('Text_lang')
                if description:
                    description, _removed = self._render_spell_text_plain(db2_build, record_id, description)
                    facts.append(f"当前物品说明：{clean_report_text(description)}")
                else:
                    facts.append(f"{table_label(table_name)}配置发生热修。")
            elif 'quest' in key:
                objective = value('ObjectiveText_lang') or value('Description_lang')
                facts.append(f"任务“{first_text(row) or record_id}”的{('目标文本' if objective else '配置记录')}发生热修。")
                if objective:
                    facts.append(f"当前目标：{objective}")
            elif 'map' in key or 'area' in key:
                facts.append(f"“{first_text(row) or table_label(table_name)}”的地图或区域配置发生热修。")
            elif 'creature' in key:
                facts.append(f"“{first_text(row) or ('生物 #' + str(record_id))}”的 NPC 配置发生热修。")

            resolved_obj = resolved_objects_by_source.get((key, int(record_id or 0)))
            if resolved_obj:
                for field in resolved_obj.summary_fields or []:
                    label = clean_report_text((field or {}).get('label'))
                    current = clean_report_text((field or {}).get('value'))
                    if not label or not current:
                        continue
                    if any(token in label for token in ('关联', '来源', '目标', '外观', '奖励')):
                        fact = f"{label}：{current}。"
                        if fact not in facts:
                            facts.append(fact)

            if not facts:
                title = first_text(row)
                facts.append(f"{('“' + title + '”的') if title else ''}{table_category(table_name)}配置发生热修。")
            return facts[:3]

        def readable_payload_lines(table_name, row, fact):
            """Short, literal new-value highlights; opaque IDs and enums stay in evidence."""
            if not fact or not fact.get('after_verified') or not isinstance(row, dict):
                return []
            verified_fields = ({item.get('field') for item in fact.get('changes') or []}
                               if fact.get('before_verified') else None)
            table = tkey(table_name)
            text_labels = (
                ('Description_lang', '物品说明' if table == 'itemsparse' else
                 '条件描述' if table == 'criteriatree' else
                 '技能描述' if table.startswith('spell') else '说明'),
                ('AuraDescription_lang', '光环说明'), ('ObjectiveText_lang', '任务目标'),
                ('Text_lang', '文本'), ('Title_lang', '标题'),
                ('Display_lang', '名称'), ('Name_lang', '名称'),
                ('DisplayName_lang', '名称'), ('Name', '名称'),
            )
            number_labels = (
                ('EffectBasePointsF', '基础数值'), ('EffectBasePoints', '基础数值'),
                ('EffectBonusCoefficient', '法强系数'), ('BonusCoefficientFromAP', '攻强系数'),
                ('Coefficient', '系数'), ('PvpMultiplier', 'PvP 系数'),
                ('ItemLevel', '物品等级'), ('MaxTargets', '最大目标数'),
                ('RecoveryTime', '冷却时长（毫秒）'),
                ('CategoryRecoveryTime', '分类冷却（毫秒）'),
            )
            lines = []
            for field, label in text_labels + number_labels:
                if verified_fields is not None and field not in verified_fields:
                    continue
                value = row.get(field)
                if value is None:
                    continue
                text = re.sub(r'\s+', ' ', clean_report_text(value)).strip()
                if (not text or text in ('技能描述', 'x', '[DNT]')
                        or text.startswith('[DNT]')):
                    continue
                if field not in dict(text_labels) and verified_fields is None and text in ('0', '0.0'):
                    continue
                if field == 'PvpMultiplier' and verified_fields is None and text in ('1', '1.0'):
                    continue
                if field == 'ItemLevel' and verified_fields is None and text in ('0', '1'):
                    continue
                if field == 'EffectBasePoints' and any(part.startswith('基础数值 ') for part in lines):
                    continue
                if field in dict(text_labels):
                    text = text[:180] + ('…' if len(text) > 180 else '')
                    lines.append(f'{label}：{text}')
                elif table == 'spellcooldowns' and field in ('RecoveryTime', 'CategoryRecoveryTime'):
                    try:
                        seconds = (Decimal(text) / Decimal(1000)).normalize()
                    except InvalidOperation:
                        lines.append(f'{label} {text}')
                    else:
                        kind = '冷却记录' if field == 'RecoveryTime' else '分类冷却记录'
                        lines.append(f'{kind} {seconds:f} 秒')
                else:
                    lines.append(f'{label} {text}')
                if len(lines) >= 4:
                    break
            if lines and table == 'spelleffect' and row.get('EffectIndex') is not None:
                lines[0] = f"第 {self._to_int(row['EffectIndex']) + 1} 个效果：{lines[0]}"
            return lines

        def object_fields_html(fields):
            chips = []
            for item in fields or []:
                label = clean_report_text((item or {}).get('label'))
                value = clean_report_text((item or {}).get('value'))
                if value is None or str(value) == '':
                    continue
                chips.append(f"<div class='field primary'><span>{esc(label)}</span><strong>{esc(value)}</strong></div>")
            return (
                "<p class='muted'>DB2 基表上下文：仅用于关联游戏对象，不代表热修前态或生效值。</p>"
                + "<div class='fields'>" + ''.join(chips) + "</div>"
            ) if chips else ""

        object_cards = []
        graph_objects = list(getattr(object_graph, 'objects', []) or [])
        for obj in graph_objects[:120]:
            obj_kind = clean_report_text(obj.kind)
            obj_category = clean_report_text(obj.category)
            obj_title = clean_report_text(obj.title or obj.object_id)
            title = f"{obj_category or obj_kind} · {obj_title or obj.object_id}"
            obj_impact_category = impact_category(obj_category or obj_kind)
            obj_impact_title, obj_impact_description = impact_copy(obj_impact_category)
            source_bits = []
            for ref in (obj.source_records or [])[:8]:
                source_bits.append(f"<code>{esc(ref.table)} #{int(ref.record_id or 0)}</code>")
            tags = ''.join(f"<span>{esc(clean_report_text(tag))}</span>" for tag in (obj.tags or [])[:8])
            search_text = ' '.join([
                obj_kind, str(obj.object_id or ''), obj_title, obj_category,
                ' '.join(clean_report_text(tag) for tag in (obj.tags or [])), ' '.join(f"{r.table} {r.record_id}" for r in obj.source_records or []),
                ' '.join(f"{clean_report_text((f or {}).get('label'))} {clean_report_text((f or {}).get('value'))}" for f in obj.summary_fields or []),
            ]).lower()
            object_cards.append(
                f"<article class='object-card record' data-category='{esc(obj_impact_category)}' data-search='{esc(search_text)}'>"
                f"<div class='record-head'><div><span class='object-kind'>{esc(obj_kind)}</span><strong>{esc(title)}</strong><div class='object-tags'>{tags}</div></div><div class='object-sources'>{''.join(source_bits)}</div></div>"
                f"<div class='impact-callout'><span>这条热修可能影响</span><strong>{esc(obj_impact_title)}</strong><p>{esc(obj_impact_description)}</p></div>"
                + object_fields_html(obj.summary_fields)
                + "</article>"
            )
        unresolved_count = len(getattr(object_graph, 'unresolved_records', []) or []) if object_graph else 0
        object_graph_section = ""
        if object_cards:
            object_graph_section = (
                "<section class='object-section table-section' id='object-graph' data-search='具体游戏对象 字段关系'>"
                "<div class='table-head'><div><span class='section-kicker'>还原后的阅读视图</span><h2>具体游戏对象</h2>"
                f"<p>按 DB2 基表关系辅助定位技能、任务、物品等对象；共识别 {len(graph_objects)} 个，展示 {len(object_cards)} 个，未识别 {unresolved_count} 条；此处基表属性并非热修生效值。全部源行见下方 DB2 表明细。</p></div>"
                "<a href='#table-list'>继续看 DB2 表明细</a></div>"
                + ''.join(object_cards)
                + "</section>"
            )

        reader_groups = {}
        for key in ordered_keys:
            t, c = table_lookup.get(key) or (key, 0)
            category = table_category(t)
            impact_title, impact_description = impact_copy(category)
            raw_rows = by_table.get(t) or by_table.get(norm_table(t)) or []
            records = []
            seen = set()
            for r in raw_rows:
                rid = self._to_int((r or {}).get('record_id') or 0)
                pid = self._to_int((r or {}).get('push_id') or to_push)
                identity = (pid, hotfix_record_identity(r)) if facts is not None else rid
                if rid <= 0 or identity in seen:
                    continue
                seen.add(identity)
                fact = fact_lookup.get((pid, hotfix_record_identity(r)))
                row = (fact.get('after') or {}) if fact is not None else fetch_row(t, rid)
                summary = summarize_row(t, rid, row)
                records.append({
                    'record_id': rid,
                    'push_id': pid,
                    'source_build': str((r or {}).get('build') or ''),
                    'summary': summary,
                    'row': row,
                    'fact': fact,
                })
                if len(records) >= sample_per_table:
                    break
            if facts is not None and len(records) != int(c or 0):
                raise WagoDiffUnavailable(
                    f'Hotfix full HTML omitted source records from {t}: rendered={len(records)} expected={c}'
                )
            if not records:
                continue
            cards = []
            for rec in records:
                rid = rec['record_id']
                pid = rec['push_id']
                summary = rec.get('summary') or ''
                row = rec.get('row')
                fact = rec.get('fact')
                reader_key, reader_category, reader_title, reader_kind = reader_identity(
                    t, rid, row, source_version(fact), pid,
                )
                reader_group = reader_groups.setdefault(reader_key, {
                    'identity': reader_key,
                    'title': reader_title,
                    'kind': reader_kind,
                    'items': [],
                })
                if (fact is not None and fact.get('after_verified')
                        and reader_title == frozen_display_name(row)
                        and placeholder_object_title(reader_group['title'], reader_key.split(':', 1)[0], reader_key.rsplit(':', 1)[-1])):
                    reader_group['title'] = reader_title
                record_facts = reader_facts(t, rid, row, fact)
                reader_group['items'].append({
                    'category': category,
                    'table': table_label(t),
                    'record_id': rid,
                    'push_id': pid,
                    'source_build': rec.get('source_build') or '',
                    'facts': record_facts,
                    'human': readable_payload_lines(t, row, fact),
                    'verified_change': bool(fact and fact.get('before_verified') and fact.get('changes')),
                    'readable': bool(fact.get('after_verified')) if fact is not None else True,
                    'url': hotfix_table_url(t, pid),
                })

                identity_name = db2_identity_names.get((norm_table(t), source_version(fact), rid), '')
                row_title = summary or f"record_id {rid}"
                if fact is not None and not fact.get('after_verified') and identity_name:
                    row_title = f'{identity_name}（{table_label(t)} #{rid}；DB2 基表名称）'
                elif (fact is not None and not fact.get('after_verified')
                      and (fact.get('source') or {}).get('data') is None
                      and self._to_int((fact.get('source') or {}).get('status')) == 3):
                    status_table = tkey(t)
                    if status_table in ('creaturedifficulty', 'spellscript'):
                        label = ('生物难度配置' if status_table == 'creaturedifficulty'
                                 else '技能脚本记录')
                        row_title = f'{label} / {norm_table(t)} #{rid}（物理记录 ID）'
                search_text = ' '.join([norm_table(t), table_label(t), str(rid), str(pid),
                                        row_title, first_text(row)]).lower()
                wago_rec_url = hotfix_table_url(t, pid)
                if fact is None:
                    evidence_state = ''
                elif not fact.get('after_verified'):
                    source = fact.get('source') or {}
                    status = self._to_int(source.get('status'))
                    if identity_name:
                        evidence_state = '同 build DB2 基表名称仅识别对象；本次热修字段未解码，具体改动未知'
                    elif source.get('data') is None and status in (2, 3, 4):
                        action = {2: '删除', 3: '失效', 4: '未公开'}[status]
                        evidence_state = f'Wago 来源状态：{action}（data=null）；无可解码新值，旧值与职业归属未核实'
                    else:
                        evidence_state = '无可解码新 payload，具体字段未核实'
                elif not fact.get('before_verified'):
                    evidence_state = '仅新值；旧值未核实，不代表字段变化'
                elif fact.get('changes'):
                    evidence_state = f"已核实其中 {len(fact['changes'])} 个字段的新值（正文仅展示新值）"
                else:
                    evidence_state = '已核实前后值相同；无字段变化'
                cards.append(
                    "<article class='record' data-category='{}' data-search='{}'>".format(esc(category), esc(search_text))
                    + f"<div class='record-head'><div><span class='record-id'>#{rid}</span><strong>{esc(row_title)}</strong>"
                    + (f"<small class='muted'>来源 build {esc(rec['source_build'])}</small>" if rec.get('source_build') else '')
                    + f"</div><a href='{esc(wago_rec_url)}' target='_blank' rel='noreferrer'>Wago push {pid}</a></div>"
                    + (f"<p class='muted evidence-state'>{esc(evidence_state)}</p>" if evidence_state else '')
                    + row_fields_html(t, rid, row, fact)
                    + "</article>"
                )
            more = max(0, int(c or 0) - len(records))
            more_html = f"<div class='muted more'>还有 {more} 条未展开；可用上方 Wago 表链接查看完整列表。</div>" if more else ''
            section_class = 'table-section'
            detail_sections.append(
                f"<section class='{section_class}' id='table-{esc(key)}' data-category='{esc(category)}' data-search='{esc((norm_table(t)+' '+table_label(t)+' '+category).lower())}'>"
                f"<div class='table-head'><div><span class='section-kicker'>{esc(category)} · 可能影响 {esc(impact_title)}</span><h2>{esc(table_label(t))}</h2><p>{esc(impact_description)} 本表共 {int(c or 0)} 项 hotfix 记录，{'逐条列出' if facts is not None else '展开可读样例'} {len(records)} 项。</p></div><a href='{esc(hotfix_table_url(t, to_push))}' target='_blank' rel='noreferrer'>Wago 表筛选</a></div>"
                + ''.join(cards)
                + more_html
                + "</section>"
            )

        readable_cards = []
        raw_cards = []
        for group in reader_groups.values():
            visible_items = [item for item in group['items'] if item['readable']]
            if not visible_items:
                continue
            items = []
            source_count = len(visible_items)
            for item in visible_items:
                facts_html = ''.join(f"<li>{esc(fact)}</li>" for fact in item['facts'])
                items.append(
                    "<div class='reader-evidence'>"
                    f"<div><strong>{esc(item['table'])} #{int(item['record_id'])} · push {int(item['push_id'])}"
                    f"{' · ' + esc(wago_region_name(region_id)) if region_id else ''}"
                    f"{' · build ' + esc(item['source_build']) if item['source_build'] else ''}</strong><ul>{facts_html}</ul></div>"
                    f"<a href='{esc(item['url'])}' target='_blank' rel='noreferrer' aria-label='在 Wago 核对 {esc(item['table'])} 记录 {int(item['record_id'])}'>核对来源</a>"
                    "</div>"
                )
            visible_categories = '|'.join(sorted({item['category'] for item in visible_items}))
            visible_search = ' '.join([group['title'], group['kind']] + [
                f"{item['record_id']} {item['push_id']} {item['table']} {' '.join(item['facts'])}"
                for item in visible_items
            ]).lower()
            human_parts = list(dict.fromkeys(
                line for item in visible_items for line in item['human']
            ))[:3]
            if len(human_parts) > 1:
                human_parts = [part for part in human_parts
                               if part != f"名称：{group['title']}"]
            internal_spell = (group['identity'].startswith('spell:') and
                              group['title'].strip().lower().startswith('[dnt]'))
            has_verified_change = any(item['verified_change'] for item in visible_items)
            card_title = (f"内部技能 #{group['identity'].rsplit(':', 1)[-1]}"
                          if internal_spell else group['title'])
            summary_html = (
                f"<p class='reader-summary'>{esc('；'.join(human_parts))}</p>"
                if human_parts else ''
            )
            card = (
                f"<article class='reader-card' data-category='{esc(visible_categories)}' data-search='{esc(visible_search)}'>"
                f"<header><div><span>{esc(group['kind'])}</span><h3>{esc(card_title)}</h3></div><small>{source_count} 处底层记录</small></header>"
                + summary_html
                + f"<details class='reader-sources'><summary>查看 {source_count} 条 Wago 来源与 DB2 字段</summary>"
                + ''.join(items)
                + "</details></article>"
            )
            if human_parts and (not internal_spell or has_verified_change):
                priority = min((0 if item['category'] == '物品/装备' else
                                1 if item['category'] == '技能/法术' else
                                2 if item['category'] == '地下城手册' else 3)
                               for item in visible_items)
                detail_score = sum(3 if any(token in part for token in ('说明：', '描述：', '目标：', '文本：'))
                                   else 1 if part.startswith('名称：') else 2 for part in human_parts)
                readable_cards.append((detail_score <= 1, priority, -detail_score, card))
            else:
                raw_cards.append(card)
        readable_cards.sort(key=lambda value: (value[0], value[1], value[2]))
        reader_cards = [card for _name_only, _priority, _score, card in readable_cards] + raw_cards
        readable_count = sum(bool(f.get('after_verified')) for f in facts) if facts is not None else 0
        status_only_count = entry_count - readable_count if facts is not None else 0
        verified_change_count = sum(bool(f.get('before_verified') and f.get('changes'))
                                    for f in facts) if facts is not None else 0
        confirmed_groups = {}
        for fact in sorted(facts or [], key=lambda f: int((f.get('source') or {}).get('push_id') or 0), reverse=True):
            if not (fact.get('after_verified') and fact.get('before_verified') and fact.get('changes')):
                continue
            source = fact.get('source') or {}
            table = source.get('table_name') or ''
            rid = self._to_int(source.get('record_id'))
            pid = self._to_int(source.get('push_id'))
            row = fact.get('after') or {}
            identity, category, title, _kind = reader_identity(
                table, rid, row, source_version(fact), pid,
            )
            obj_id = self._to_int(identity.rsplit(':', 1)[-1])
            obj_kind = identity.split(':', 1)[0]
            if obj_id > 0 and obj_kind in ('spell', 'item', 'trait') and not re.search(rf'(?<!\d){obj_id}(?!\d)', title):
                noun = {'spell': '技能', 'item': '物品', 'trait': '天赋定义'}[obj_kind]
                title = f'{title}（{noun} #{obj_id}）'
            if title.strip().lower().startswith('[dnt]'):
                title = f'内部技能 #{self._to_int(row.get("SpellID") or row.get("ID"))}'
            title = title or f'{table_label(table)} #{rid}'
            for change in fact['changes']:
                field = str(change.get('field') or '').strip()
                if not field:
                    continue
                before = clean_report_text(change.get('before'))[:160]
                after = clean_report_text(change.get('after'))[:160]
                # Only identical effects of the same spell/push/build may share
                # a visual line. Every physical record remains in members.
                object_key = identity if tkey(table) == 'spelleffect' else rid
                group_key = (pid, str(source.get('build') or ''), tkey(table), object_key,
                             field, before, after)
                group = confirmed_groups.setdefault(group_key, {
                    'table': table, 'title': title, 'category': table_category(table),
                    'pid': pid, 'field': field, 'before': before, 'after': after,
                    'members': [], 'effect_roles': set(), 'version': source_version(fact),
                })
                group['members'].append((rid, row.get('EffectIndex')))
                if tkey(table) == 'spelleffect':
                    raw_effect = row.get('Effect')
                    role = display_hotfix_value('Effect', raw_effect) if raw_effect is not None else ''
                    group['effect_roles'].add(role if role != str(raw_effect) and role != '虚拟效果' else '')
        confirmed_cards = []
        confirmed_range_cache = {}
        confirmed_range_text = {}
        confirmed_range_limit = max(0, min(8, int(getattr(
            settings, 'WAGO_HOTFIX_READER_CONTEXT_LOOKUPS', 4) or 0)))
        for group in confirmed_groups.values():
            table, pid = group['table'], group['pid']
            effect_table = tkey(table) == 'spelleffect'
            physical_refs = []
            for rid, index in group['members']:
                ref = f'#{rid}'
                if effect_table and index is not None:
                    ref += f'（效果 #{self._to_int(index) + 1}）'
                physical_refs.append(ref)
            role = next(iter(group['effect_roles'])) if len(group['effect_roles']) == 1 else ''
            before_display = display_hotfix_value(group['field'], group['before'])
            after_display = display_hotfix_value(group['field'], group['after'])
            range_marker = ''
            if (tkey(table) == 'spellmisc' and group['field'] == 'RangeIndex'
                    and group['version'] and confirmed_range_limit >= 2):
                refs = []
                for raw_id in (group['before'], group['after']):
                    ref_id = self._to_int(raw_id)
                    if ref_id <= 0:
                        break
                    key = (group['version'], locale, ref_id)
                    if key not in confirmed_range_cache and len(confirmed_range_cache) < confirmed_range_limit:
                        confirmed_range_cache[key] = self._fetch_hotfix_db2_baseline_row(
                            'SpellRange', group['version'], ref_id, locale)
                    context = confirmed_range_cache.get(key)
                    if not isinstance(context, dict) or self._to_int(context.get('ID')) != ref_id:
                        break
                    name = clean_report_text(context.get('DisplayNameShort_lang') or
                                             context.get('DisplayName_lang') or '').strip()[:80]
                    upper = None
                    try:
                        upper = Decimal(str(context['RangeMax_0']))
                        same_limit = upper == Decimal(str(context['RangeMax_1']))
                    except (InvalidOperation, ValueError, KeyError, TypeError):
                        same_limit = False
                    if not name or not same_limit or upper is None or not upper.is_finite() or upper < 0:
                        break
                    refs.append(f'{ref_id}（{name}；记录上限 {upper.normalize():f} 码）')
                if len(refs) == 2:
                    before_display, after_display = refs
                    confirmed_range_text[(group['version'], locale,
                                          group['before'], group['after'])] = tuple(refs)
                    rid = group['members'][0][0]
                    range_key = ':'.join(('spellmisc', group['version'], locale, str(rid),
                                          str(pid), group['before'], group['after']))
                    range_marker = f" data-range-context='{esc(range_key)}'"
            search_value = ' '.join([
                group['title'], table, str(pid), group['category'], group['field'],
                group['before'], group['after'],
                role,
                before_display, after_display,
                *[f'{rid} {index}' for rid, index in group['members']],
            ]).lower()
            confirmed_cards.append(
                f"<article class='reader-confirmed-card' data-category='{esc(group['category'])}' data-search='{esc(search_value)}'{range_marker}>"
                f"<h4>{esc(group['title'])}</h4>"
                + (f"<p class='reader-effect-role'>作用：{esc(role)}</p>" if role else '')
                +
                f"<ul><li><strong>{esc('范围配置 / RangeIndex' if range_marker else field_label(group['field']))}</strong>：{esc(before_display)} → {esc(after_display)}</li></ul>"
                f"<small>{esc(table_label(table))} {' / '.join(esc(ref) for ref in physical_refs)} · push {pid} "
                f"<a href='{esc(hotfix_table_url(table, pid))}' target='_blank' rel='noreferrer'>来源</a></small>"
                "</article>"
            )
        confirmed_section = (
            "<section class='reader-confirmed' id='readerConfirmed'>"
            + (f"<h3>已核实改动 {len(confirmed_cards)} 项 <small>({verified_change_count} 条来源)</small></h3>"
               + ''.join(confirmed_cards) if confirmed_cards else
               "<h3>已核实改动：无</h3>")
            + "</section>"
        ) if facts is not None else ''
        impact_limit = max(0, min(80, int(getattr(settings, 'WAGO_HOTFIX_READER_IMPACT_MAX', 32) or 0)))
        impact_scan_limit = max(impact_limit, min(600, int(getattr(settings, 'WAGO_HOTFIX_READER_SCAN_MAX', 600) or 0)))
        baseline_limit = max(0, min(32, int(getattr(settings, 'WAGO_HOTFIX_FIELD_BASELINE_LOOKUPS', 24) or 0)))
        sibling_limit = max(0, min(8, int(getattr(settings, 'WAGO_HOTFIX_READER_SIBLING_LOOKUPS', 2) or 0)))
        verified_range_siblings = {
            (self._to_int((f.get('source') or {}).get('push_id')),
             source_version(f), self._to_int((f.get('after') or {}).get('SpellID')))
            for f in facts or []
            if tkey((f.get('source') or {}).get('table_name')) == 'spellmisc'
            and f.get('before_verified') and f.get('after_verified')
            and any(change.get('field') == 'RangeIndex' for change in f.get('changes') or [])
        }
        impact_candidates = sorted((f for f in facts or []
                                    if f.get('after_verified')
                                    and not (f.get('before_verified') and f.get('changes'))
                                    and tkey((f.get('source') or {}).get('table_name')) in HOTFIX_READER_FIELDS),
                                   key=lambda f: (self._to_int((f.get('source') or {}).get('push_id')),
                                                  self._to_int((f.get('source') or {}).get('record_id'))),
                                   reverse=True)[:impact_scan_limit if impact_limit else 0]
        comparison_cards = []
        configuration_cards = []
        spell_stories = {}
        context_limit = max(0, min(8, int(getattr(settings, 'WAGO_HOTFIX_READER_CONTEXT_LOOKUPS', 4) or 0)))
        context_cache = {}
        baseline_position = 0
        sibling_lookups = 0
        for fact in impact_candidates:
            source = fact.get('source') or {}
            table = norm_table(source.get('table_name'))
            rid = self._to_int(source.get('record_id'))
            pid = self._to_int(source.get('push_id'))
            version = source_version(fact)
            after = fact.get('after') or {}
            baseline_eligible = tkey(table) != 'spellinterrupts'
            frozen_baseline = fact.get('client_baseline')
            baseline = frozen_baseline if baseline_eligible and isinstance(frozen_baseline, dict) else None
            if baseline is None and baseline_eligible and baseline_position < baseline_limit and version and rid > 0:
                baseline = self._fetch_hotfix_db2_baseline_row(table, version, rid, locale)
            elif (baseline is None and tkey(table) == 'spellmisc' and sibling_lookups < sibling_limit
                  and (pid, version, self._to_int(after.get('SpellID'))) in verified_range_siblings
                  and 'RangeIndex' in after and version and rid > 0):
                sibling_lookups += 1
                baseline = self._fetch_hotfix_db2_baseline_row(table, version, rid, locale)
            if baseline_eligible:
                baseline_position += 1
            fields = project_hotfix_columns(table, after, baseline)
            if tkey(table) == 'spellmisc' and version:
                if isinstance(baseline, dict):
                    labels = confirmed_range_text.get((version, locale,
                        str(baseline.get('RangeIndex')), str(after.get('RangeIndex'))))
                    if labels:
                        for field in fields:
                            if field['field'] == 'RangeIndex' and field['base_changed']:
                                field['label'] = '范围配置 / RangeIndex'
                                field['text'] = ' → '.join(labels)
                for field in fields:
                    context_table = {'RangeIndex': 'SpellRange',
                                     'CastingTimeIndex': 'SpellCastTimes'}.get(field['field'])
                    ref_id = self._to_int(after.get(field['field']))
                    if not context_table or ref_id <= 0:
                        continue
                    context_key = (context_table, version, ref_id)
                    if (context_table == 'SpellRange' and context_key not in context_cache
                            and (version, locale, ref_id) in confirmed_range_cache):
                        context_cache[context_key] = confirmed_range_cache[(version, locale, ref_id)]
                    if context_key not in context_cache and len(context_cache) < context_limit:
                        context_cache[context_key] = self._fetch_hotfix_db2_baseline_row(
                            context_table, version, ref_id, locale)
                    context = context_cache.get(context_key) or {}
                    if context_table == 'SpellRange' and all(
                            str(context.get(k)) in ('0', '0.0') for k in (
                                'RangeMin_0', 'RangeMin_1', 'RangeMax_0', 'RangeMax_1')):
                        field['label'] = '距离 / SpellRange'
                        field['text'] = '0 码'
                    elif context_table == 'SpellCastTimes' and all(
                            str(context.get(k)) in ('0', '0.0') for k in ('Base', 'Minimum')):
                        field['label'] = '施法时间 / SpellCastTimes'
                        field['text'] = '瞬发'
            if not fields:
                continue
            if isinstance(baseline, dict) and baseline and not any(field['base_changed'] for field in fields):
                continue
            sid = self._to_int(after.get('SpellID') or (rid if tkey(table) == 'spellname' else 0))
            if sid > 0 and tkey(table) in ('spellname', 'spelleffect', 'spellmisc', 'spellcooldowns', 'spellinterrupts'):
                story = spell_stories.setdefault((pid, version, sid), {
                    'name': '', 'effect': '', 'target': '', 'changes': [],
                    'cooldown': '', 'range': '', 'cast': '', 'new_effect': False,
                    'interrupts': [], 'sources': [],
                })
                story['sources'].append(f'{table} #{rid}')
                if tkey(table) == 'spellname':
                    story['name'] = clean_report_text(after.get('Name_lang') or '').strip()
                elif tkey(table) == 'spelleffect':
                    effect_label = display_hotfix_value('Effect', after.get('Effect'))
                    if effect_label and not effect_label.isdecimal():
                        story['effect'] = effect_label
                        story['target'] = (display_hotfix_value('ImplicitTarget_0', after.get('ImplicitTarget_0'))
                                           if self._to_int(after.get('ImplicitTarget_0')) else '')
                    story['new_effect'] = story['new_effect'] or baseline == {}
                for field in fields:
                    if field['base_changed']:
                        if field['field'] == 'Attributes':
                            story['changes'].append((1, spell_misc_permission_brief(after, baseline)))
                        elif field['field'] == 'EffectMiscValue_0':
                            label = ((story.get('effect') or '技能') + '效果附加参数')
                            story['changes'].append((1, f"{label}：{field['text']}（具体指向未核实）"))
                        else:
                            story['changes'].append((
                                0 if field['field'] == 'Name_lang' else 2,
                                f"{field['label'].split(' / ', 1)[0]}：{field['text']}",
                            ))
                    elif field['field'] == 'RecoveryTime':
                        story['cooldown'] = field['text']
                    elif field['field'] == 'RangeIndex' and field['text'].endswith('码'):
                        story['range'] = field['text']
                    elif field['field'] == 'CastingTimeIndex' and field['text'] == '瞬发':
                        story['cast'] = field['text']
                    elif field['field'] in ('AuraInterruptFlags_0', 'AuraInterruptFlags_1') and field['text'] != '0':
                        story['interrupts'].append(field['text'])
            identity, category, title, _kind = reader_identity(table, rid, after, version, pid)
            object_id = self._to_int(identity.rsplit(':', 1)[-1])
            object_kind = identity.split(':', 1)[0]
            if title.strip().lower().startswith('[dnt]'):
                title = '内部技能 ' + title
            if object_kind in ('spell', 'item', 'trait') and object_id > 0 and not re.search(rf'(?<!\d){object_id}(?!\d)', title):
                title += f'（#{object_id}）'
            badge = ('基表对照' if isinstance(baseline, dict) and baseline else
                     '基表无该行 · 新配置' if baseline == {} else '本次配置')
            field_html = ''.join(
                f"<li><span>{esc(field['label'])}</span> <strong>{esc(field['text'])}</strong></li>"
                for field in fields
            )
            search_value = (f'{title} {table} {rid} {pid} {category} ' +
                            ' '.join(f"{field['field']} {field['text']}" for field in fields) + ' ' +
                            ' '.join(str(value) for key in ('SellPrice', 'BuyPrice') for value in (
                                after.get(key), (baseline or {}).get(key)) if value is not None)).lower()
            comparison_key = (f'{tkey(table)}:{version}:{locale}:{rid}:{pid}'
                              if isinstance(baseline, dict) and baseline else '')
            card_html = (
                f"<article class='reader-impact-card' data-category='{esc(category)}' data-search='{esc(search_value)}'"
                + (f" data-baseline-key='{esc(comparison_key)}'" if comparison_key else '') + ">"
                f"<header><strong>{esc(title)}</strong><small>{esc(badge)}</small></header>"
                f"<ul>{field_html}</ul>"
                f"<details class='reader-impact-source'><summary>来源</summary><small>"
                f"{esc(table_label(table))} #{rid} · build {esc(version or source.get('build') or '')} · push {pid} · "
                f"<a href='{esc(hotfix_table_url(table, pid))}' target='_blank' rel='noreferrer'>Wago Hotfix</a>"
                + (f"；<a href='https://wago.tools/db2/{esc(table)}?{urlencode({'build': version, 'locale': locale, 'filter[ID]': f'exact:{rid}'})}' target='_blank' rel='noreferrer'>客户端 DB2 基表</a>"
                   if baseline is not None and version else '')
                + "</small></details></article>"
            )
            (comparison_cards if comparison_key else configuration_cards).append(card_html)
        impact_cards = comparison_cards + configuration_cards
        comparison_summaries = []
        configuration_summaries = []
        for (pid, version, sid), values in sorted(
                spell_stories.items(), key=lambda pair: (
                    -pair[0][0], not bool(pair[1]['changes']), -pair[0][2])):
            if not (values['changes'] or (values['effect'] and values['cooldown']) or values['interrupts']):
                continue
            name = values.get('name') or scoped_name('spell', sid, version, pid)
            title = (('内部技能 ' if name.lower().startswith('[dnt]') else '') + name
                     if name else '技能') + f'（#{sid}）'
            purpose = (f"作用：{values['effect']}。" if values['effect'] else
                       '作用：光环打断条件。' if values['interrupts'] else '')
            if values['changes']:
                action = '相对同 build 客户端基表：' + '；'.join(
                    text for _priority, text in sorted(dict.fromkeys(values['changes']))) + '。'
            else:
                parts = []
                if values['new_effect']:
                    parts.append('客户端基表无该效果行')
                if values['target']:
                    parts.append(f"目标{values['target']}")
                if values['cooldown']:
                    parts.append(f"冷却记录 {values['cooldown']}")
                if values['range'] or values['cast']:
                    parts.append('、'.join(part for part in (values['range'], values['cast']) if part))
                if values['interrupts']:
                    parts.append('光环打断：' + '、'.join(dict.fromkeys(values['interrupts'])) + '（旧值未核实）')
                action = '本次记录：' + '；'.join(parts) + '。'
            search_text = ' '.join([title, str(sid), purpose, action, *values['sources']]).lower()
            (comparison_summaries if values['changes'] else configuration_summaries).append(
                f"<p class='reader-impact-summary' data-category='技能/法术' data-search='{esc(search_text)}'>"
                f"<strong>{esc(title)}</strong>：{esc(purpose)}{esc(action)}"
                "</p>"
            )
        impact_section = (
            "<section class='reader-impacts' id='readerImpacts'>"
            + ''.join(comparison_summaries)
            + (f"<h3>同 build 基表→本次值 <small>{len(comparison_cards)} 条 · 非线上前态</small></h3>"
               + ''.join(comparison_cards) if comparison_cards else '')
            + "</section>"
        ) if comparison_summaries or comparison_cards else ''
        config_section = (
            "<section class='reader-configs' id='readerConfigs'>"
            f"<details class='reader-impact-more' id='readerImpactMore'><summary>仅本次配置 · {len(configuration_cards)} 条记录（非改动数） · 展开</summary>"
            + ''.join(configuration_summaries) + ''.join(configuration_cards)
            + "</details></section>"
        ) if configuration_summaries or configuration_cards else ''
        if impact_cards and not confirmed_cards:
            confirmed_section = ''
        db2_context_cards = []
        for fact in facts or []:
            source = fact.get('source') or {}
            table = norm_table(source.get('table_name'))
            if (fact.get('after_verified') or table not in ('TraitDefinition', 'ItemSparse') or
                    self._to_int(source.get('status')) != 1):
                continue
            rid = self._to_int(source.get('record_id'))
            pid = self._to_int(source.get('push_id'))
            version = source_version(fact)
            name = db2_identity_names.get((table, version, rid), '')
            raw = source.get('data')
            source_text = ''
            if (not name and table == 'TraitDefinition' and isinstance(raw, list)
                    and raw and isinstance(raw[0], str)):
                text = clean_report_text(raw[0])
                if text and len(text) <= 160 and not text.isdecimal():
                    source_text = text
            if (not name and not source_text) or rid <= 0 or pid <= 0:
                continue
            category = table_category(table)
            card_class = 'reader-db2-name-card' if name else 'reader-source-text-card'
            card_title = (f'{name}（{table_label(table)} #{rid}）' if name else
                          f'{table_label(table)} #{rid} · 来源文本：{source_text}')
            card_note = ('来源 build ' + version + ' 的 DB2 名称；热修字段未解码，改动未知'
                         if name else '冻结 payload 首列的原始文本；列名未核对，改动未知')
            db2_context_cards.append(
                f"<article class='{card_class}' data-category='{esc(category)}' data-search='{esc(((name or source_text) + ' ' + table + ' ' + str(rid) + ' ' + str(pid)).lower())}'>"
                f"<strong>{esc(card_title)}</strong>"
                f"<span>{esc(card_note)}</span>"
                f" <a href='{esc(hotfix_table_url(table, pid))}' target='_blank' rel='noreferrer'>来源</a>"
                "</article>"
            )
        db2_context_section = (
            "<section class='reader-db2-names' id='readerDB2Names'><h3>仅辨认对象</h3>"
            + ''.join(db2_context_cards) + "</section>"
        ) if db2_context_cards else ''
        world_status_cards = []
        for fact in facts or []:
            source = fact.get('source') or {}
            if (tkey(source.get('table_name')) != 'gameobjects' or fact.get('after_verified')
                    or source.get('data') is not None):
                continue
            status = self._to_int(source.get('status'))
            state = {2: '删除', 3: '失效', 4: '未公开'}.get(status)
            record_id = self._to_int(source.get('record_id'))
            push_id = self._to_int(source.get('push_id'))
            if not state or record_id <= 0 or push_id <= 0:
                continue
            world_status_cards.append(
                f"<article class='reader-world-status' data-category='世界交互物' data-search='gameobjects 世界交互物 {record_id} {push_id} {esc(state)}'>"
                f"<h3>世界交互物 #{record_id}</h3>"
                f"<p>来源状态：{esc(state)}；具体改动未知</p>"
                f"<a href='https://www.wowhead.com/object={record_id}' target='_blank' rel='noreferrer'>物件</a>"
                f" <a href='{esc(hotfix_table_url('GameObjects', push_id))}' target='_blank' rel='noreferrer'>Wago push {push_id}</a>"
                "</article>"
            )
        world_status_section = (
            "<section class='reader-world-statuses' id='readerWorldStatuses'><h3>仅有状态</h3>"
            + ''.join(world_status_cards) + "</section>"
        ) if world_status_cards else ''
        pure_invalidations = bool(facts) and all(
            not fact.get('after_verified')
            and (fact.get('source') or {}).get('data') is None
            and self._to_int((fact.get('source') or {}).get('status')) == 3
            for fact in facts
        )
        status_section = ''
        if pure_invalidations:
            confirmed_section = ''
            status_counts = {}
            status_ids = {}
            status_cards = []
            status_labels = {'creaturedifficulty': '生物难度配置',
                             'spellscript': '技能脚本记录'}
            for fact in sorted(facts, key=lambda f: (
                    0 if tkey((f.get('source') or {}).get('table_name')) == 'creaturedifficulty' else 1,
                    self._to_int((f.get('source') or {}).get('record_id')))):
                source = fact['source']
                table = norm_table(source.get('table_name'))
                key = tkey(table)
                rid = self._to_int(source.get('record_id'))
                pid = self._to_int(source.get('push_id'))
                status_counts[key] = status_counts.get(key, 0) + 1
                status_ids.setdefault(key, []).append(rid)
                label = status_labels.get(key, table_label(table))
                title = f'{label} / {table} #{rid}'
                category = table_category(table)
                search = f'{title} {rid} {pid} {category} invalidate 失效'.lower()
                status_cards.append(
                    f"<article class='reader-status-card' data-category='{esc(category)}' data-search='{esc(search)}'>"
                    f"<strong>{esc(title)}</strong>"
                    f"<span>物理记录 ID · Wago Invalidate · push {pid} · build {esc(source_version(fact) or source.get('build') or '')}</span>"
                    f"<a href='{esc(hotfix_table_url(table, pid))}' target='_blank' rel='noreferrer'>核对来源</a>"
                    "</article>"
                )
            groups = '；'.join(
                f"{status_counts[key]} 条{status_labels.get(key, table_label(key))}"
                for key in sorted(status_counts, key=lambda k: (k != 'creaturedifficulty', k))
            )
            status_overview = ''.join(
                f"<article><strong>{esc(status_labels.get(key, table_label(key)))} · {status_counts[key]} 条</strong>"
                f"<p>物理记录 ID：{esc('、'.join('#' + str(rid) for rid in status_ids[key]))}；"
                f"{esc('CreatureID 未核实' if key == 'creaturedifficulty' else 'SpellID 未核实' if key == 'spellscript' else '对象关系未核实')}</p></article>"
                for key in sorted(status_counts, key=lambda k: (k != 'creaturedifficulty', k))
            )
            status_section = (
                "<section class='reader-statuses' id='readerStatuses'>"
                f"<h3>Wago Invalidate · {len(status_cards)} 条来源</h3>"
                f"<p>{esc(groups)}。来源 data=null；未提供新字段或关联 ID。"
                "Invalidate 是记录来源状态，不能据此认定怪物或技能被删除、属性改变。</p>"
                f"<div class='reader-status-overview'>{status_overview}</div>"
                f"<details id='readerStatusDetails'><summary>查看 {len(status_cards)} 条原始来源与物理 ID</summary>"
                + ''.join(status_cards) + "</details></section>"
            )
        verdict = ''
        if facts is not None and world_status_cards and not confirmed_cards:
            cooldowns = []
            for f in facts:
                source = f.get('source') or {}
                if tkey(source.get('table_name')) != 'spellcooldowns' or not f.get('after_verified'):
                    continue
                try:
                    seconds = (Decimal((f.get('after') or {}).get('RecoveryTime')) / Decimal(1000)).normalize()
                except (InvalidOperation, TypeError):
                    continue
                value = f'{seconds:f} 秒'
                if value not in cooldowns:
                    cooldowns.append(value)
            verdict = f'世界交互物 {len(world_status_cards)} 条：仅见来源状态。'
            if cooldowns:
                verdict += f'同批技能冷却记录：{"、".join(cooldowns[:3])}（关联、旧值未核实）。'
            verdict += '具体改动未知。'
        reader_digest_section = (
            "<section class='reader-digest diff-section' aria-labelledby='readerDigestTitle'>"
            f"<div class='reader-digest-head diff-section-head'><h2 id='readerDigestTitle'>{'Hotfix 来源状态' if pure_invalidations else 'Hotfix 改动'}</h2>"
            f"<span id='readerCount' class='hidden'>仅新值 {len(readable_cards)} · 底层 {len(raw_cards)} 个对象</span></div>"
            + ("<p class='reader-verdict'>旧报告仅有 DB2 基表参考，不能作为热修生效值或变化幅度。</p>"
               if facts is None else '')
            + status_section
            + confirmed_section
            + impact_section
            + config_section
            + (f"<p class='reader-verdict'>{esc(verdict)}</p>" if verdict and not impact_cards else '')
            + db2_context_section
            + (world_status_section if not readable_cards and not confirmed_cards else '')
            + "<div class='hotfix-controls'><input id='hotfixFilter' type='search' placeholder='搜索对象、ID、字段…' autocomplete='off' aria-label='搜索热修对象和新值'>"
            "<span class='count' id='filterCount'>技术明细</span></div>"
            + f"<details class='reader-filter-drawer' id='readerFilterDrawer'><summary>按内容分类 <small>{len(category_counts)} 类</small></summary>"
            + f"<div class='impact-filters' role='group' aria-label='按影响范围筛选'><button type='button' class='impact-filter' data-hotfix-category='all' aria-pressed='true'><span>全部</span><strong>{entry_count}</strong></button>{''.join(category_cards)}</div>"
            + "</details>"
            + (f"<details class='reader-readable' id='readerReadable'><summary>其他记录值 · {len(readable_cards)} 个对象</summary>"
               + ''.join(card for _name_only, _priority, _score, card in readable_cards)
               + "</details>" if readable_cards else '')
            + (world_status_section if readable_cards or confirmed_cards else '')
            + f"<details class='reader-raw-only' id='readerRawOnly'><summary>无法辨认具体改动 · {len(raw_cards)} 个内部/底层对象</summary>"
            + ''.join(raw_cards)
            + "</details>"
            + "<p class='reader-empty hidden' id='readerEmpty' role='status'></p>"
            + "</section>"
        )

        quick_counts = ''
        if facts is not None:
            quick_counts = (''.join(
                f'<span><strong>{status_counts[key]}</strong> 条{esc(status_labels.get(key, table_label(key)))}</span>'
                for key in sorted(status_counts, key=lambda k: (k != 'creaturedifficulty', k)))
                            if pure_invalidations else
                            f'<span><strong>{len(comparison_cards)}</strong> 条同 build 基表对照</span>')
            if not pure_invalidations:
                if confirmed_cards:
                    quick_counts += f'<span><strong>{len(confirmed_cards)}</strong> 项热修历史变化</span>'
                if configuration_cards:
                    quick_counts += f'<span><strong>{len(configuration_cards)}</strong> 条仅本次配置（非改动数）</span>'
                quick_counts += (f'<span><strong>{readable_count}</strong> 条有新值</span>'
                                 f'<span><strong>{status_only_count}</strong> 条仅状态/来源</span>')
        html_text = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{esc(summary_title)}</title>
  <style>{build_diff.STYLE}
    .hotfix-report {{ --ink:var(--text); --soft:var(--subtle); --accent-soft:light-dark(#efedff,#332d49); }}
    .hotfix-report * {{ box-sizing:border-box; }} .hotfix-report a {{ color:var(--accent); text-decoration:none; }} .hotfix-report a:hover {{ text-decoration:underline; }}
    .hotfix-report a:focus-visible,.hotfix-report button:focus-visible,.hotfix-report input:focus-visible,.hotfix-report summary:focus-visible {{ outline:3px solid rgba(91,79,196,.28); outline-offset:2px; }}
    .report-hero {{ display:flex; justify-content:space-between; gap:18px; align-items:flex-start; padding-bottom:16px; border-bottom:1px solid var(--line); }}
    .report-kicker,.section-kicker {{ display:block; color:var(--accent); font-size:12px; font-weight:800; }}
    .hotfix-report h1 {{ margin:3px 0 0; font-size:28px; line-height:1.25; letter-spacing:-.02em; text-wrap:balance; }}
    .meta {{ color:var(--muted); font-size:12px; margin-top:8px; display:flex; flex-wrap:wrap; gap:7px 13px; }} .source-link {{ min-height:40px; display:inline-flex; align-items:center; border:1px solid var(--line); border-radius:10px; padding:7px 11px; font-weight:750; background:var(--surface); }}
    .quick-facts {{ display:flex; flex-wrap:wrap; gap:7px 16px; margin:13px 0; color:var(--muted); font-size:12px; }} .quick-facts span {{ display:inline-flex; align-items:baseline; gap:4px; }} .quick-facts strong {{ color:var(--ink); font-size:14px; font-variant-numeric:tabular-nums; }}
    .impact-filters {{ display:flex; flex-wrap:wrap; gap:7px; margin:11px 0 4px; }} .impact-filter {{ min-height:40px; text-align:left; border:1px solid var(--line); border-radius:8px; background:var(--surface); color:var(--ink); padding:6px 9px; cursor:pointer; }} .impact-filter:hover {{ border-color:#b8b0ed; }} .impact-filter[aria-pressed='true'] {{ border-color:var(--accent); background:var(--accent-soft); }} .impact-filter span {{ color:#475467; font-size:12px; font-weight:800; }} .impact-filter strong {{ margin-left:7px; font-size:12px; font-variant-numeric:tabular-nums; }} .impact-filter em {{ display:none; }}
    .reader-filter-drawer {{ margin:8px 0 12px; padding:0 9px 9px; border:1px solid var(--line); border-radius:10px; }} .reader-filter-drawer>summary {{ min-height:43px; display:flex; align-items:center; gap:8px; cursor:pointer; font-size:12px; font-weight:800; }} .reader-filter-drawer>summary small {{ color:var(--muted); font-size:11px; font-weight:500; }}
    .reader-digest {{ margin:20px 0 16px; }} .reader-digest-head {{ display:flex; justify-content:space-between; align-items:flex-end; gap:16px; margin-bottom:4px; }} .reader-digest h2 {{ margin:0; font-size:21px; }} .reader-digest-head p {{ max-width:74ch; margin:3px 0 0; color:var(--muted); font-size:12px; text-wrap:pretty; }} .reader-digest-head>span {{ color:var(--muted); font-size:12px; white-space:nowrap; }}
    .reader-verdict {{ margin:10px 0; padding:8px 11px; border-left:3px solid var(--accent); background:var(--soft); font-size:13px; overflow-wrap:anywhere; }}
    .reader-impacts {{ margin:14px 0; }} .reader-impacts>h3 {{ margin:0 0 8px; font-size:18px; }} .reader-impacts>h3 small {{ color:var(--muted); font-size:12px; }} .reader-impact-card {{ display:grid; grid-template-columns:minmax(185px,.9fr) minmax(0,2fr); gap:3px 14px; align-items:start; padding:11px 12px; margin:6px 0; border:1px solid var(--line); border-radius:9px; background:var(--surface); }} .reader-impact-card header strong {{ display:block; font-size:14px; overflow-wrap:anywhere; }} .reader-impact-card header small {{ color:var(--accent); font-size:11px; font-weight:750; }} .reader-impact-card ul {{ margin:0; padding-left:17px; font-size:13px; }} .reader-impact-card li+li {{ margin-top:3px; }} .reader-impact-card li span {{ color:var(--muted); }} .reader-impact-card li strong {{ font-weight:750; overflow-wrap:anywhere; }} .reader-impact-source {{ grid-column:2; }} .reader-impact-source>summary {{ display:inline-flex; align-items:center; min-height:30px; color:var(--accent); font-size:11px; cursor:pointer; }} .reader-impact-source small {{ display:block; color:var(--muted); overflow-wrap:anywhere; }}
    .reader-impact-summary {{ margin:9px 0 12px; padding:10px 13px; border-left:3px solid var(--accent); border-radius:6px; background:var(--accent-soft); font-size:14px; overflow-wrap:anywhere; }}
    .reader-configs {{ margin:13px 0; }} .reader-impact-more {{ margin:12px 0; padding:0 10px 10px; border:1px solid var(--line); border-radius:10px; background:var(--soft); }} .reader-impact-more>summary {{ min-height:45px; display:flex; align-items:center; font-size:13px; font-weight:750; cursor:pointer; }}
    .reader-confirmed {{ margin:12px 0; }} .reader-confirmed>h3 {{ margin:0 0 7px; font-size:18px; }} .reader-confirmed>h3 span {{ color:var(--accent); font-variant-numeric:tabular-nums; }} .reader-confirmed-card {{ padding:9px 11px; margin:6px 0; border:1px solid var(--line); border-radius:9px; background:var(--surface); }} .reader-confirmed-card h4 {{ margin:0; font-size:14px; }} .reader-effect-role {{ margin:2px 0; color:var(--muted); font-size:12px; }} .reader-confirmed-card ul {{ margin:3px 0; padding-left:19px; font-size:13px; }} .reader-confirmed-card small,.reader-confirmed-empty {{ color:var(--muted); font-size:11px; }}
    .reader-statuses {{ margin:12px 0; }} .reader-statuses h3 {{ margin:0 0 4px; font-size:18px; }} .reader-statuses>p {{ margin:0 0 12px; color:var(--muted); font-size:12px; }} .reader-status-overview {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(230px,1fr)); gap:8px; }} .reader-status-overview article {{ padding:10px 12px; border:1px solid var(--line); border-radius:9px; background:var(--surface); }} .reader-status-overview strong {{ font-size:14px; }} .reader-status-overview p {{ margin:3px 0 0; font-size:12px; color:var(--muted); overflow-wrap:anywhere; }} #readerStatusDetails {{ margin-top:11px; padding:0 10px 9px; border:1px solid var(--line); border-radius:10px; }} #readerStatusDetails>summary {{ display:flex; align-items:center; min-height:44px; cursor:pointer; font-size:13px; font-weight:750; }} .reader-status-card {{ display:grid; grid-template-columns:minmax(0,1fr) auto; gap:1px 12px; padding:9px 11px; margin:6px 0; border:1px solid var(--line); border-radius:9px; background:var(--surface); }} .reader-status-card strong {{ display:block; font-size:13px; overflow-wrap:anywhere; }} .reader-status-card span {{ grid-column:1; color:var(--muted); font-size:11px; }} .reader-status-card a {{ grid-column:2; grid-row:1/3; align-self:center; display:inline-flex; align-items:center; min-height:36px; font-size:11px; }}
    .reader-db2-names {{ margin:12px 0; }} .reader-db2-names h3 {{ margin:0 0 7px; font-size:16px; }} .reader-db2-name-card, .reader-source-text-card {{ margin:5px 0; padding:8px 11px; border:1px solid var(--line); border-radius:8px; font-size:13px; }} .reader-db2-name-card span, .reader-source-text-card span {{ display:block; color:var(--muted); font-size:11px; }} .reader-db2-name-card a, .reader-source-text-card a {{ font-size:11px; }}
    .reader-card {{ padding:15px 0; border-top:1px solid var(--line); }} .reader-card:last-child {{ border-bottom:1px solid var(--line); }} .reader-card>header {{ display:flex; justify-content:space-between; align-items:flex-start; gap:12px; margin-bottom:7px; }} .reader-card>header span {{ color:var(--accent); font-size:11px; font-weight:800; }} .reader-card h3 {{ margin:1px 0 0; font-size:17px; line-height:1.35; }} .reader-card>header small {{ color:var(--muted); font-size:11px; white-space:nowrap; }} .reader-evidence {{ display:grid; grid-template-columns:minmax(150px,1fr) auto; gap:14px; align-items:start; padding:8px 0; }} .reader-evidence+.reader-evidence {{ border-top:1px dashed var(--line); }} .reader-evidence strong {{ display:block; margin-bottom:2px; font-size:12px; }} .reader-evidence ul {{ margin:0; padding-left:18px; color:#344054; font-size:13px; }} .reader-evidence li+li {{ margin-top:2px; }} .reader-evidence>a {{ min-height:40px; display:inline-flex; align-items:center; font-size:12px; white-space:nowrap; }}
    .reader-readable {{ margin:16px 0; padding:0 13px 10px; border:1px solid var(--line); border-radius:12px; background:var(--soft); }} .reader-readable>summary {{ min-height:48px; display:flex; align-items:center; font-size:14px; font-weight:750; cursor:pointer; }} .reader-guide {{ margin:4px 0 14px; color:var(--muted); font-size:12px; }}
    .reader-summary {{ margin:6px 0 4px; padding:10px 12px; background:var(--accent-soft); border-left:3px solid var(--accent); border-radius:6px; font-size:14px; line-height:1.65; overflow-wrap:anywhere; }}
    .reader-world-statuses {{ margin:15px 0; }} .reader-world-statuses>h3 {{ margin:0; font-size:18px; }} .reader-world-status {{ padding:12px 14px; margin:9px 0; background:var(--soft); border:1px solid var(--line); border-radius:10px; }} .reader-world-status h3 {{ margin:0; font-size:16px; }} .reader-world-status p {{ margin:5px 0; font-size:13px; overflow-wrap:anywhere; }} .reader-world-status a {{ display:inline-flex; align-items:center; min-height:38px; margin-right:10px; font-size:12px; }}
    .reader-sources {{ margin-top:7px; }} .reader-sources>summary {{ min-height:38px; display:inline-flex; align-items:center; color:var(--accent); font-size:12px; font-weight:750; cursor:pointer; }} .reader-raw-only {{ margin-top:20px; padding:0 13px 13px; border:1px solid var(--line); border-radius:12px; background:var(--soft); }} .reader-raw-only>summary {{ min-height:52px; display:flex; align-items:center; cursor:pointer; font-weight:750; }}
    .reader-empty {{ padding:14px; border:1px solid var(--line); border-radius:10px; background:var(--soft); color:var(--muted); font-size:13px; }}
    .technical-report {{ margin-top:18px; border:1px solid var(--line); border-radius:12px; background:var(--soft); }} .technical-report>summary {{ min-height:52px; display:flex; align-items:center; justify-content:space-between; gap:12px; padding:8px 12px; cursor:pointer; font-weight:850; }} .technical-report>summary small {{ color:var(--muted); font-size:11px; font-weight:650; }} .technical-body {{ padding:0 12px 12px; }}
    .hotfix-controls {{ position:sticky; top:8px; z-index:5; margin:12px 0; padding:8px; background:var(--surface); border:1px solid var(--line); border-radius:12px; display:flex; gap:10px; align-items:center; }} .hotfix-controls input {{ width:100%; min-width:0; min-height:42px; border:1px solid var(--line); border-radius:9px; padding:8px 11px; font:inherit; font-size:13px; color:var(--ink); background:var(--surface); }} .hotfix-controls .count {{ white-space:nowrap; color:var(--muted); font-size:12px; }}
    .toc {{ margin:12px 0; padding:0 12px; background:var(--soft); border:1px solid var(--line); border-radius:12px; }} .toc-title {{ min-height:44px; display:flex; align-items:center; justify-content:space-between; gap:10px; cursor:pointer; font-weight:850; }} .toc-title small {{ color:var(--muted); font-size:11px; font-weight:650; }} .toc-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(210px,1fr)); gap:7px; padding:0 0 12px; }} .toc-cat {{ grid-column:1/-1; margin-top:6px; color:var(--muted); font-size:11px; font-weight:850; }} .toc a {{ min-height:40px; display:flex; align-items:center; justify-content:space-between; gap:8px; color:var(--ink); background:var(--surface); border:1px solid var(--line); border-radius:9px; padding:7px 9px; }} .toc span {{ color:var(--muted); font-size:11px; }}
    .layout {{ display:grid; grid-template-columns:minmax(250px,340px) minmax(0,1fr); gap:14px; align-items:start; }} .stats {{ position:sticky; top:72px; max-height:calc(100vh - 94px); overflow:auto; border:1px solid var(--line); border-radius:12px; background:var(--surface); }}
    .hotfix-report table {{ border-collapse:collapse; width:100%; font-size:12px; }} .hotfix-report th,.hotfix-report td {{ border-bottom:1px solid var(--line); padding:8px 10px; vertical-align:top; }} .hotfix-report th {{ background:var(--soft); text-align:left; position:sticky; top:0; }} .hotfix-report td.num {{ text-align:right; width:72px; font-weight:850; }} .hotfix-report td.tbl {{ overflow-wrap:anywhere; }} .hotfix-report td.tbl small {{ display:block; color:var(--muted); font-size:10px; margin-top:2px; }}
    .table-section,.systems-overview {{ margin:0 0 14px; padding:14px; border:1px solid var(--line); border-radius:14px; background:var(--soft); scroll-margin-top:76px; }} .table-head {{ display:flex; justify-content:space-between; gap:12px; align-items:flex-start; margin-bottom:10px; }} .table-head h2,.systems-overview h2 {{ margin:2px 0 0; font-size:20px; }} .table-head p {{ margin:4px 0 0; color:var(--muted); font-size:12px; max-width:760px; }} .table-head>a {{ min-height:40px; display:inline-flex; align-items:center; white-space:nowrap; }}
    .record,.system-card {{ margin-top:10px; padding:12px 13px; background:var(--surface); border:1px solid var(--line); border-radius:11px; }} .record-head {{ display:flex; justify-content:space-between; gap:12px; align-items:flex-start; font-size:12px; }} .record-head strong {{ display:block; margin-top:2px; font-size:14px; overflow-wrap:anywhere; }} .record-id {{ display:inline-flex; color:var(--accent); font-weight:850; margin-right:6px; font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; }}
    .object-section {{ background:#faf9ff; }} .object-kind {{ display:inline-flex; color:var(--accent); font-weight:850; margin-right:6px; font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; }} .object-tags,.object-sources {{ display:flex; flex-wrap:wrap; gap:5px; margin-top:5px; }} .object-sources {{ justify-content:flex-end; }} .object-tags span {{ color:#4c438e; background:var(--accent-soft); border:1px solid #d8d3ff; border-radius:999px; padding:1px 7px; font-size:10px; font-weight:800; }}
    .impact-callout {{ display:grid; grid-template-columns:minmax(120px,.55fr) minmax(180px,1fr); gap:3px 12px; margin-top:10px; padding:9px 10px; border:1px solid #d8d3ff; background:var(--accent-soft); border-radius:9px; }} .impact-callout span {{ color:var(--muted); font-size:10px; font-weight:800; }} .impact-callout strong {{ font-size:13px; }} .impact-callout p {{ grid-column:2; margin:0; color:#4c438e; font-size:11px; }}
    .system-card div {{ display:flex; align-items:center; gap:8px; flex-wrap:wrap; }} .system-card span {{ color:#4c438e; background:var(--accent-soft); border:1px solid #d8d3ff; border-radius:999px; padding:2px 8px; font-size:11px; font-weight:850; }} .system-card strong {{ font-size:14px; }} .system-card p {{ margin:7px 0 3px; color:var(--ink); font-size:12px; }}
    .semantic-fallback {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(210px,1fr)); gap:8px; margin-top:9px; }} .semantic-line {{ border:1px solid var(--line); background:var(--soft); border-radius:9px; padding:7px 9px; }} .semantic-line.impact-semantic {{ border-color:#d8d3ff; background:var(--accent-soft); }} .semantic-line span {{ display:block; color:var(--muted); font-size:10px; font-weight:850; }} .semantic-line strong {{ display:block; color:var(--ink); font-size:12px; overflow-wrap:anywhere; white-space:pre-wrap; }} .semantic-line small {{ display:block; margin-top:3px; color:#4c438e; font-size:10px; }}
    .fields {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(210px,1fr)); gap:8px; margin-top:9px; }} .important-fields {{ grid-template-columns:repeat(auto-fit,minmax(230px,1fr)); }} .field {{ border:1px solid var(--line); background:var(--soft); border-radius:9px; padding:7px 9px; min-width:0; }} .field.primary {{ border-color:#d8d3ff; background:#f7f5ff; }} .field.important {{ border-color:#e6c85e; background:#fff9df; }} .field span {{ display:block; color:var(--muted); font-size:10px; font-weight:800; }} .field strong {{ display:block; color:var(--ink); font-size:12px; overflow-wrap:anywhere; white-space:pre-wrap; }} .raw-fields {{ margin-top:9px; border:1px dashed #cbd1dc; border-radius:9px; background:var(--soft); padding:7px 9px; }} .raw-fields summary {{ min-height:40px; display:flex; align-items:center; cursor:pointer; color:var(--muted); font-size:11px; font-weight:850; }} .raw-grid {{ grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); }} .raw-grid .field {{ background:var(--surface); opacity:.86; }}
    .hotfix-report code {{ background:var(--soft); padding:1px 6px; border-radius:4px; }} .muted {{ color:var(--muted); font-size:12px; }} .more {{ margin-top:10px; }} .hidden {{ display:none!important; }}
    @media(max-width:920px) {{ .report-hero{{display:block}} .source-link{{margin-top:10px}} .layout{{display:block}} .stats{{position:static;max-height:none;margin-bottom:14px}} .hotfix-controls{{top:4px}} }}
    @media(max-width:560px) {{ .hotfix-report h1{{font-size:23px}} .impact-filter{{min-height:44px}} .reader-impact-card,.reader-status-card{{grid-template-columns:1fr}} .reader-impact-source,.reader-status-card span{{grid-column:1}} .reader-status-card a{{grid-column:1;grid-row:auto;min-height:40px}} .reader-digest-head,.reader-card>header,.reader-evidence,.table-head,.record-head{{display:block}} .reader-digest-head>span,.reader-card>header small{{display:block;margin-top:5px}} .reader-evidence>a,.table-head>a,.record-head>a{{margin-top:6px;min-height:44px}} .impact-callout{{grid-template-columns:1fr}} .impact-callout p{{grid-column:1}} .hotfix-controls .count{{display:none}} }}
    .reader-evidence ul,.impact-filter span,.semantic-line small,.impact-callout p {{ color:var(--secondary); }}
    .object-section,.field.primary,.field.important {{ background:var(--soft); border-color:var(--line); }}
    @media(prefers-reduced-motion:reduce) {{ .hotfix-report *{{scroll-behavior:auto!important;transition:none!important}} }}
  </style>
</head>
<body class="skill-report-standalone hotfix-report-page">
  <main class="hotfix-report skill-report--v2">
    <header class="report-hero">
      <div>
        <span class="report-kicker">Wago 数据源</span>
        <h1>{esc(summary_title)}</h1>
        <div class="meta"><span>分支：{esc(branch)}</span><span>区域/语言：{esc(wago_region_name(region_id) or region_id)} / {esc(locale)}</span><span>构建：{esc(build_num)}</span><span>推送：{int(from_push or 0)} → {int(to_push or 0)}</span></div>
      </div>
      <a class="source-link" href="{esc(wago_url)}" target="_blank" rel="noreferrer">核对 Wago 原始列表</a>
    </header>
    <div class="quick-facts" aria-label="报告摘要"><span><strong>{entry_count}</strong> 条来源</span>{quick_counts}</div>
    {class_fragment}
    {reader_digest_section}
    <details class="technical-report">
      <summary><span>查看技术明细与 DB2 基表参考字段</span><small>{table_count} 张表 · {entry_count} 条记录</small></summary>
      <div class="technical-body">

        <details class="toc"><summary class="toc-title">DB2 表目录（按类别分组，覆盖全部表）<small>{table_count} 张表 · 技术索引</small></summary><nav class="toc-grid" aria-label="DB2 表目录">{''.join(toc_items)}</nav></details>
        <div class="layout">
          <aside class="stats" id="table-list"><table><thead><tr><th>DB2 表</th><th class="num">数量</th></tr></thead><tbody>{''.join(stats_rows)}</tbody></table></aside>
          <section class="details">{system_overview}{''.join(detail_sections)}</section>
        </div>
      </div>
    </details>
  </main>
  <script>
(function(){{
  var input=document.getElementById('hotfixFilter');
  var count=document.getElementById('filterCount');
  var readerCount=document.getElementById('readerCount');
  var empty=document.getElementById('readerEmpty');
  var rawGroup=document.getElementById('readerRawOnly');
  var readableGroup=document.getElementById('readerReadable');
  var confirmedGroup=document.getElementById('readerConfirmed');
  var impactGroup=document.getElementById('readerImpacts');
  var configGroup=document.getElementById('readerConfigs');
  var impactMore=document.getElementById('readerImpactMore');
  var db2NameGroup=document.getElementById('readerDB2Names');
  var worldGroup=document.getElementById('readerWorldStatuses');
  var statusGroup=document.getElementById('readerStatuses');
  var statusDetails=document.getElementById('readerStatusDetails');
  var filterDrawer=document.getElementById('readerFilterDrawer');
  var category='all';
  if(!input){{return;}}
  if(filterDrawer && window.matchMedia('(min-width: 800px)').matches){{filterDrawer.open=true;}}
  function categoryMatches(el){{
    return category==='all' || (el.getAttribute('data-category')||'').split('|').indexOf(category)>=0;
  }}
  function apply(){{
    var q=(input.value||'').trim().toLowerCase();
    var total=0, visible=0;
    var humanTotal=0, humanVisible=0, rawTotal=0, rawVisible=0;
    document.querySelectorAll('.reader-card').forEach(function(el){{
      var textOk=!q || (el.getAttribute('data-search')||'').indexOf(q)>=0;
      var ok=categoryMatches(el) && textOk;
      el.classList.toggle('hidden', !ok);
      if(rawGroup && rawGroup.contains(el)){{rawTotal++; if(ok){{rawVisible++;}}}}
      else{{humanTotal++; if(ok){{humanVisible++;}}}}
    }});
    if(readableGroup){{
      readableGroup.classList.toggle('hidden', humanVisible===0);
      if(humanVisible && (q || category!=='all')){{readableGroup.open=true;}}
    }}
    var confirmedTotal=0, confirmedVisible=0;
    document.querySelectorAll('.reader-confirmed-card').forEach(function(el){{
      confirmedTotal++;
      var ok=categoryMatches(el) && (!q || (el.getAttribute('data-search')||'').indexOf(q)>=0);
      el.classList.toggle('hidden', !ok);
      if(ok){{confirmedVisible++;}}
    }});
    if(confirmedGroup){{confirmedGroup.classList.toggle('hidden',
      (q || category!=='all') && confirmedVisible===0);}}
    var impactVisible=0, configVisible=0;
    document.querySelectorAll('.reader-impact-card').forEach(function(el){{
      var ok=categoryMatches(el) && (!q || (el.getAttribute('data-search')||'').indexOf(q)>=0);
      el.classList.toggle('hidden', !ok);
      if(ok){{if(configGroup && configGroup.contains(el)){{configVisible++;}}else{{impactVisible++;}}}}
    }});
    var impactSummaryVisible=0, configSummaryVisible=0;
    document.querySelectorAll('.reader-impact-summary').forEach(function(el){{
      var ok=categoryMatches(el) && (!q || (el.getAttribute('data-search')||'').indexOf(q)>=0);
      el.classList.toggle('hidden', !ok);
      if(ok){{if(configGroup && configGroup.contains(el)){{configSummaryVisible++;}}else{{impactSummaryVisible++;}}}}
    }});
    if(impactMore){{
      var moreVisible=impactMore.querySelectorAll('.reader-impact-card:not(.hidden),.reader-impact-summary:not(.hidden)').length;
      impactMore.classList.toggle('hidden', moreVisible===0);
      if(moreVisible && (q || category!=='all')){{impactMore.open=true;}}
    }}
    if(impactGroup){{impactGroup.classList.toggle('hidden', impactVisible===0 && impactSummaryVisible===0);}}
    if(configGroup){{configGroup.classList.toggle('hidden', configVisible===0 && configSummaryVisible===0);}}
    var db2NameVisible=0;
    document.querySelectorAll('.reader-db2-name-card, .reader-source-text-card').forEach(function(el){{
      var ok=categoryMatches(el) && (!q || (el.getAttribute('data-search')||'').indexOf(q)>=0);
      el.classList.toggle('hidden', !ok);
      if(ok){{db2NameVisible++;}}
    }});
    if(db2NameGroup){{db2NameGroup.classList.toggle('hidden', db2NameVisible===0);}}
    if(rawGroup){{
      rawGroup.classList.toggle('hidden', rawVisible===0);
      if(rawVisible && (q || humanVisible===0)){{rawGroup.open=true;}}
    }}
    var worldVisible=0;
    document.querySelectorAll('.reader-world-status').forEach(function(el){{
      var ok=categoryMatches(el) && (!q || (el.getAttribute('data-search')||'').indexOf(q)>=0);
      el.classList.toggle('hidden', !ok);
      if(ok){{worldVisible++;}}
    }});
    if(worldGroup){{worldGroup.classList.toggle('hidden', worldVisible===0);}}
    var statusVisible=0;
    document.querySelectorAll('.reader-status-card').forEach(function(el){{
      var ok=categoryMatches(el) && (!q || (el.getAttribute('data-search')||'').indexOf(q)>=0);
      el.classList.toggle('hidden', !ok);
      if(ok){{statusVisible++;}}
    }});
    if(statusGroup){{statusGroup.classList.toggle('hidden', (q || category!=='all') && statusVisible===0);}}
    if(statusGroup){{
      var overview=statusGroup.querySelector('.reader-status-overview');
      if(overview){{overview.classList.toggle('hidden', !!q || category!=='all');}}
      if(statusDetails && statusVisible && (q || category!=='all')){{statusDetails.open=true;}}
    }}
    document.querySelectorAll('.record').forEach(function(el){{
      total++;
      var textOk=!q || (el.getAttribute('data-search')||'').indexOf(q)>=0 || (el.textContent||'').toLowerCase().indexOf(q)>=0;
      var ok=categoryMatches(el) && textOk;
      el.classList.toggle('hidden', !ok);
      if(ok){{visible++;}}
    }});
    document.querySelectorAll('.system-card').forEach(function(el){{
      var textOk=!q || (el.getAttribute('data-search')||'').indexOf(q)>=0 || (el.textContent||'').toLowerCase().indexOf(q)>=0;
      el.classList.toggle('hidden', !(categoryMatches(el) && textOk));
    }});
    document.querySelectorAll('.table-section').forEach(function(sec){{
      var ownMatch=categoryMatches(sec) && (!q || (sec.getAttribute('data-search')||'').indexOf(q)>=0);
      var ok=!!sec.querySelector('.record:not(.hidden)') || ownMatch;
      sec.classList.toggle('hidden', !ok);
    }});
    var systems=document.querySelector('.systems-overview');
    if(systems){{systems.classList.toggle('hidden', !systems.querySelector('.system-card:not(.hidden)'));}}
    if(count){{count.textContent='技术明细 '+visible+' / '+total+' 条';}}
    if(readerCount){{
      readerCount.textContent='仅新值 '+humanVisible+' / '+humanTotal+' · 底层 '+rawVisible+' / '+rawTotal+' 个对象';
      readerCount.classList.toggle('hidden', !!statusGroup || (!q && category==='all'));
    }}
    if(empty){{
      empty.textContent=rawVisible ? '具体改动未知；下方列出底层记录。' : '无匹配记录；来源详见技术明细。';
      empty.classList.toggle('hidden', confirmedVisible!==0 || impactVisible!==0 || configVisible!==0 || impactSummaryVisible!==0 || configSummaryVisible!==0 || humanVisible!==0 || worldVisible!==0 || db2NameVisible!==0 || statusVisible!==0);
    }}
  }}
  input.addEventListener('input', apply);
  document.querySelectorAll('[data-hotfix-category]').forEach(function(button){{
    button.addEventListener('click', function(){{
      category=button.getAttribute('data-hotfix-category')||'all';
      document.querySelectorAll('[data-hotfix-category]').forEach(function(item){{item.setAttribute('aria-pressed', String(item===button));}});
      apply();
    }});
  }});
  apply();
}})();
  </script>
</body>
</html>
"""
        try:
            with open(full_path, "w", encoding="utf-8") as f:
                f.write(html_text)
        except Exception:
            return "", ""
        return full_path, rel_path

    def _generate_hotfix_report(self, branch, current_build, from_push, to_push, *, locale=''):
        max_pages = int(getattr(settings, 'WAGO_HOTFIX_MAX_PAGES', 8) or 8)
        max_pushes = int(getattr(settings, 'WAGO_HOTFIX_MAX_PUSHES', 20) or 20)
        max_entries = int(getattr(settings, 'WAGO_HOTFIX_MAX_ENTRIES', 2000) or 2000)

        hotfix_rows = []
        push_ids = set()
        locale = (locale or '').strip() or self.locale
        search = locale
        page = 1
        while page <= max_pages and len(hotfix_rows) < max_entries:
            raw = self._fetch_hotfix_page_data(page=page, search=search) or []
            if not raw:
                break
            min_pid = 0
            for r in raw:
                pid = self._to_int((r or {}).get('push_id') or 0)
                if pid <= 0:
                    continue
                if min_pid <= 0 or pid < min_pid:
                    min_pid = pid
                if locale and (str((r or {}).get('locale') or '').strip() or '') != locale:
                    continue
                if pid <= int(from_push or 0):
                    continue
                if int(to_push or 0) > 0 and pid > int(to_push or 0):
                    continue
                hotfix_rows.append(r)
                push_ids.add(pid)
                if len(hotfix_rows) >= max_entries:
                    break
            if min_pid > 0 and min_pid <= int(from_push or 0):
                break
            page += 1

        if not hotfix_rows:
            return None

        push_sorted = sorted(push_ids)
        if max_pushes > 0 and len(push_sorted) > max_pushes:
            keep = set(push_sorted[-max_pushes:])
            hotfix_rows = [r for r in hotfix_rows if self._to_int((r or {}).get('push_id') or 0) in keep]
            push_sorted = sorted(keep)

        class_names = self._load_chr_classes(current_build)
        spec_meta = self._load_chr_specialization_meta(current_build)
        spec_to_class = {sid: meta.get('class_id') for sid, meta in (spec_meta or {}).items() if meta.get('class_id')}
        spell_to_specs = self._load_specialization_spells(current_build)
        if not spec_to_class or not spell_to_specs:
            return None

        spell_ids = set()
        effect_records = []
        for r in hotfix_rows:
            tkey = (str((r or {}).get('table_name') or '').strip() or '').lower()
            rid = self._to_int((r or {}).get('record_id') or 0)
            if not tkey or rid <= 0:
                continue
            if tkey not in self.core_tables:
                continue
            if tkey == 'spelleffect':
                row = self._fetch_db2_row_by_id('SpellEffect', current_build, rid)
                sid = self._extract_spell_id('spelleffect', row)
                if sid <= 0:
                    continue
                try:
                    eff_idx = int(str((row or {}).get('EffectIndex') or '0').strip() or '0')
                except Exception:
                    eff_idx = 0
                effect_records.append({'id': rid, 'spell_id': sid, 'effect_index': eff_idx})
                spell_ids.add(sid)
            else:
                spell_ids.add(rid)

        spell_ids = sorted(set(int(x) for x in spell_ids if int(x) > 0))
        if not spell_ids:
            return None

        filtered_spell_ids = []
        for sid in spell_ids:
            if self._spell_has_class(sid, spell_to_specs, spec_to_class, current_build):
                filtered_spell_ids.append(sid)
        spell_ids = filtered_spell_ids
        if not spell_ids:
            return None

        snap_spells = {}
        for sid in spell_ids:
            snap_spells[sid] = {}

        existing_spell_rows = {
            int(r.spell_id): r
            for r in WowSpellSnapshot.objects.filter(branch=branch, locale=locale, spell_id__in=spell_ids)
        }
        existing_eff_rows = {
            (int(r.spell_id), int(r.effect_index)): r
            for r in WowSpellEffectSnapshot.objects.filter(branch=branch, locale=locale, spell_id__in=spell_ids)
        }

        need_name = []
        for sid in spell_ids:
            n = (existing_spell_rows.get(sid).name if existing_spell_rows.get(sid) else '').strip()
            if not n:
                need_name.append(sid)
        if need_name:
            fetched = self._fetch_spell_names_concurrent(current_build, need_name)
            for sid, nm in (fetched or {}).items():
                if nm:
                    snap_spells.setdefault(int(sid), {})
                    snap_spells[int(sid)]['name'] = nm

        for sid in spell_ids:
            row = self._fetch_db2_row_by_id('SpellName', current_build, sid)
            n = (row.get('Name_lang') if isinstance(row, dict) else None)
            if n is not None:
                snap_spells.setdefault(sid, {})
                snap_spells[sid]['name'] = str(n)
            row = self._fetch_db2_row_by_id('SpellDescription', current_build, sid)
            if isinstance(row, dict):
                d = row.get('Description_lang')
                a = row.get('AuraDescription_lang')
                if d is not None:
                    snap_spells.setdefault(sid, {})
                    snap_spells[sid]['description'] = str(d)
                if a is not None:
                    snap_spells.setdefault(sid, {})
                    snap_spells[sid]['aura_description'] = str(a)

        snap_effects = {}
        for rec in effect_records:
            sid = int(rec.get('spell_id') or 0)
            if sid <= 0 or sid not in set(spell_ids):
                continue
            rid = int(rec.get('id') or 0)
            if rid <= 0:
                continue
            row = self._fetch_db2_row_by_id('SpellEffect', current_build, rid)
            if not isinstance(row, dict):
                continue
            try:
                eff_idx = int(str((row or {}).get('EffectIndex') or '0').strip() or '0')
            except Exception:
                eff_idx = int(rec.get('effect_index') or 0)
            key = (sid, int(eff_idx or 0))
            e = {}
            for k, nk in (('Effect', 'effect'), ('EffectAura', 'effect_aura'), ('EffectMiscValue_0', 'misc_value')):
                try:
                    e[nk] = int(str((row or {}).get(k) or '').strip() or '0')
                except Exception:
                    e[nk] = None
            bp = (row or {}).get('EffectBasePointsF')
            if bp is None or bp == '':
                bp = (row or {}).get('EffectBasePoints')
            coef = (row or {}).get('EffectBonusCoefficient')
            if coef is None or coef == '':
                coef = (row or {}).get('BonusCoefficientFromAP')
            if coef is None or coef == '':
                coef = (row or {}).get('Coefficient')
            pvp = (row or {}).get('PvpMultiplier')
            e['base_points'] = str(bp if bp is not None else '')
            e['coefficient'] = str(coef if coef is not None else '')
            e['pvp_multiplier'] = str(pvp if pvp is not None else '')
            snap_effects[key] = e

        spell_changes = {}
        changed_tables = set()
        for sid in spell_ids:
            before = existing_spell_rows.get(sid)
            after = snap_spells.get(sid) or {}
            diffs_by_table = {}
            if 'name' in after:
                b = (before.name if before else '') or ''
                a = after.get('name') or ''
                if str(b) != str(a):
                    action = 'added' if not b and a else ('removed' if b and not a else 'changed')
                    diffs_by_table.setdefault('spellname', []).append({
                        'id': sid,
                        'action': action,
                        'fields': self._filter_diff_fields('spellname', [{'field': 'Name_lang', 'before': str(b), 'after': str(a)}]),
                    })
                    changed_tables.add('spellname')
            for fk, label in (('description', 'Description_lang'), ('aura_description', 'AuraDescription_lang')):
                if fk in after:
                    b = (getattr(before, fk) if before else '') or ''
                    a = after.get(fk) or ''
                    if str(b) != str(a):
                        action = 'added' if not b and a else ('removed' if b and not a else 'changed')
                        diffs_by_table.setdefault('spelldescription', []).append({
                            'id': sid,
                            'action': action,
                            'fields': self._filter_diff_fields('spelldescription', [{'field': label, 'before': str(b), 'after': str(a)}]),
                        })
                        changed_tables.add('spelldescription')

            for (esid, eff_idx), patch in snap_effects.items():
                if esid != sid:
                    continue
                before_eff = existing_eff_rows.get((sid, eff_idx))
                fields = []
                b_effect = str(before_eff.effect) if before_eff and before_eff.effect is not None else ''
                a_effect = str(patch.get('effect') if patch.get('effect') is not None else '')
                fields.append({'field': 'Effect', 'before': b_effect, 'after': a_effect})
                b_aura = str(before_eff.effect_aura) if before_eff and before_eff.effect_aura is not None else ''
                a_aura = str(patch.get('effect_aura') if patch.get('effect_aura') is not None else '')
                fields.append({'field': 'EffectAura', 'before': b_aura, 'after': a_aura})
                b_bp = (before_eff.base_points if before_eff else '') or ''
                a_bp = (patch.get('base_points') or '')
                fields.append({'field': 'EffectBasePointsF', 'before': str(b_bp), 'after': str(a_bp)})
                b_coef = (before_eff.coefficient if before_eff else '') or ''
                a_coef = (patch.get('coefficient') or '')
                fields.append({'field': 'EffectBonusCoefficient', 'before': str(b_coef), 'after': str(a_coef)})
                b_pvp = (before_eff.pvp_multiplier if before_eff else '') or ''
                a_pvp = (patch.get('pvp_multiplier') or '')
                fields.append({'field': 'PvpMultiplier', 'before': str(b_pvp), 'after': str(a_pvp)})
                filtered_fields = self._filter_diff_fields('spelleffect', fields)
                if filtered_fields:
                    action = 'added' if not before_eff else 'changed'
                    diffs_by_table.setdefault('spelleffect', []).append({
                        'id': eff_idx,
                        'action': action,
                        'meta': {'EffectIndex': eff_idx},
                        'fields': filtered_fields,
                    })
                    changed_tables.add('spelleffect')

            visible = False
            for tkey, items in diffs_by_table.items():
                for it in items or []:
                    if it.get('fields'):
                        visible = True
                        break
                if visible:
                    break
            if visible:
                spell_changes[sid] = {'tables': set(diffs_by_table.keys()), 'diffs': diffs_by_table}

        if not spell_changes:
            now = timezone.now()
            spell_objs = []
            for sid, patch in snap_spells.items():
                spell_objs.append(
                    WowSpellSnapshot(
                        branch=branch,
                        locale=self.locale,
                        spell_id=sid,
                        name=(patch.get('name') or '')[:255],
                        description=patch.get('description') or '',
                        aura_description=patch.get('aura_description') or '',
                        snapshot_build=current_build,
                        updated_at=now,
                    )
                )
            if spell_objs:
                self._bulk_upsert_snapshots(
                    WowSpellSnapshot,
                    spell_objs,
                    unique_fields=['branch', 'locale', 'spell_id'],
                    update_fields=['name', 'description', 'aura_description', 'snapshot_build', 'updated_at'],
                )
            if snap_effects:
                eff_objs = []
                for (sid, eff_idx), patch in snap_effects.items():
                    eff_objs.append(
                        WowSpellEffectSnapshot(
                            branch=branch,
                            locale=self.locale,
                            spell_id=sid,
                            effect_index=eff_idx,
                            effect=patch.get('effect'),
                            effect_aura=patch.get('effect_aura'), misc_value=patch.get('misc_value'),
                            base_points=patch.get('base_points') or '',
                            coefficient=patch.get('coefficient') or '',
                            pvp_multiplier=patch.get('pvp_multiplier') or '',
                            snapshot_build=current_build,
                            updated_at=now,
                        )
                    )
                self._bulk_upsert_snapshots(
                    WowSpellEffectSnapshot,
                    eff_objs,
                    unique_fields=['branch', 'locale', 'spell_id', 'effect_index'],
                    update_fields=['effect', 'effect_aura', 'misc_value', 'base_points', 'coefficient', 'pvp_multiplier', 'snapshot_build', 'updated_at'],
                )
            WowSpellSnapshotState.objects.update_or_create(
                branch=branch,
                locale=self.locale,
                defaults={'snapshot_build': current_build},
            )
            return None

        snap_map_add = set()
        for sid in spell_changes.keys():
            specs = spell_to_specs.get(sid) or set()
            for spec_id in specs:
                snap_map_add.add((spec_id, sid))
            snap_spells.setdefault(sid, {})

        now = timezone.now()
        if snap_map_add:
            map_objs = []
            for spec_id, spell_id in snap_map_add:
                map_objs.append(
                    WowSpecSpellMapSnapshot(
                        branch=branch,
                        locale=self.locale,
                        spec_id=spec_id,
                        spell_id=spell_id,
                        snapshot_build=current_build,
                        updated_at=now,
                    )
                )
            self._bulk_upsert_snapshots(
                WowSpecSpellMapSnapshot,
                map_objs,
                unique_fields=['branch', 'locale', 'spec_id', 'spell_id'],
                update_fields=['snapshot_build', 'updated_at'],
            )

        if snap_spells:
            spell_objs = []
            for spell_id, patch in snap_spells.items():
                spell_objs.append(
                    WowSpellSnapshot(
                        branch=branch,
                        locale=self.locale,
                        spell_id=spell_id,
                        name=(patch.get('name') or '')[:255],
                        description=patch.get('description') or '',
                        aura_description=patch.get('aura_description') or '',
                        snapshot_build=current_build,
                        updated_at=now,
                    )
                )
            self._bulk_upsert_snapshots(
                WowSpellSnapshot,
                spell_objs,
                unique_fields=['branch', 'locale', 'spell_id'],
                update_fields=['name', 'description', 'aura_description', 'snapshot_build', 'updated_at'],
            )

        if snap_effects:
            eff_objs = []
            for (spell_id, effect_index), patch in snap_effects.items():
                eff_objs.append(
                    WowSpellEffectSnapshot(
                        branch=branch,
                        locale=self.locale,
                        spell_id=spell_id,
                        effect_index=effect_index,
                        effect=patch.get('effect'),
                        effect_aura=patch.get('effect_aura'), misc_value=patch.get('misc_value'),
                        base_points=patch.get('base_points') or '',
                        coefficient=patch.get('coefficient') or '',
                        pvp_multiplier=patch.get('pvp_multiplier') or '',
                        snapshot_build=current_build,
                        updated_at=now,
                    )
                )
            self._bulk_upsert_snapshots(
                WowSpellEffectSnapshot,
                eff_objs,
                unique_fields=['branch', 'locale', 'spell_id', 'effect_index'],
                update_fields=['effect', 'effect_aura', 'misc_value', 'base_points', 'coefficient', 'pvp_multiplier', 'snapshot_build', 'updated_at'],
            )

        WowSpellSnapshotState.objects.update_or_create(
            branch=branch,
            locale=self.locale,
            defaults={'snapshot_build': current_build},
        )

        server_title = self._branch_title(branch)
        class_spell_counts = {}
        for sid in spell_changes.keys():
            specs = spell_to_specs.get(sid) or []
            cids = set()
            for spid in specs:
                cid = spec_to_class.get(spid)
                if cid:
                    cids.add(cid)
            for cid in cids:
                class_spell_counts[cid] = int(class_spell_counts.get(cid) or 0) + 1

        summary_title = ''
        if len(spell_changes) > 0:
            zh_name_lookup = self._ensure_spell_names_zh(branch, current_build, list(spell_changes.keys()))
            samples = self._extract_summary_samples(spell_changes, snap_spells, max_samples=10, name_lookup=zh_name_lookup)
            summary_title = self._glm_summary_title(class_spell_counts, len(spell_changes), changed_tables, samples=samples) or self._heuristic_summary_title(class_spell_counts, len(spell_changes), changed_tables, samples=samples)

        display_from = f"{current_build} Hotfix#{int(from_push)}"
        display_to = f"{current_build} Hotfix#{int(to_push)}"
        from_build_key = f"{current_build}-hf{int(from_push)}"
        to_build_key = f"{current_build}-hf{int(to_push)}"

        content_md = f"# {summary_title or (server_title + ' 职业技能变更报告')}\n\n- 版本：{display_from} → {display_to}\n- 技能数：{len(spell_changes)}\n"
        html_meta = self._write_html_report(
            branch=branch,
            server_title=server_title,
            from_build=from_build_key,
            to_build=to_build_key,
            display_from_build=display_from,
            display_to_build=display_to,
            class_names=class_names,
            spec_meta=spec_meta,
            spell_to_specs=spell_to_specs,
            spec_to_class=spec_to_class,
            spell_changes=spell_changes,
            data_build=current_build,
        )
        content_html_path = (html_meta or {}).get('path') or ''
        class_count = int((html_meta or {}).get('class_count') or 0)
        return {
            'summary_title': summary_title or '',
            'from_build': from_build_key,
            'to_build': to_build_key,
            'display_from_build': display_from,
            'display_to_build': display_to,
            'content_md': content_md,
            'content_html_path': content_html_path or '',
            'changed_tables_json': json.dumps(sorted(changed_tables), ensure_ascii=False),
            'spell_count': len(spell_changes),
            'class_count': class_count,
        }

    def _branch_title(self, branch):
        m = {
            'wow': 'Retail(正式服)',
            'wow_beta': 'Beta(测试服)',
            'wowt': 'PTR(测试服)',
            'wowxptr': 'PTR X(测试服)',
        }
        return m.get(branch, branch)

    def _fetch_changed_db2_tables(self, from_build, to_build):
        # Use the site's actual datatable filter, not ignored type/search params.
        # Pagination links omit both the build interval and filter: reconstruct
        # every request rather than accidentally resuming the all-assets scan.
        query = {'from': from_build, 'to': to_build, 'filter[Type]': 'db2'}
        tables = set()
        seen_files = set()
        expected_metadata = None
        max_pages = 64
        for page in range(1, max_pages + 1):
            url = 'https://wago.tools/builds-diff?' + urlencode({**query, 'page': page})
            props = self._extract_inertia_props(self._http_get_text(url) or '')
            filters = props.get('filters') or {}
            if (props.get('fromVersion') != from_build or props.get('toVersion') != to_build
                    or not isinstance(filters, dict) or filters.get('filter') != {'Type': 'db2'}):
                raise WagoDiffUnavailable(f'Wago builds-diff incomplete identity/filter: {url}')
            payload = props.get('items') or {}
            if not isinstance(payload, dict) or not isinstance(payload.get('data'), list):
                raise WagoDiffUnavailable(f'Wago builds-diff lacks paginated items: {url}')
            try:
                total = int(payload['total'])
                current_page = int(payload['current_page'])
                last_page = int(payload['last_page'])
                per_page = int(payload['per_page'])
            except (KeyError, TypeError, ValueError):
                raise WagoDiffUnavailable(f'Wago builds-diff lacks pagination metadata: {url}')
            metadata = (total, last_page, per_page)
            if (total < 0 or per_page < 1 or current_page != page or not page <= last_page <= max_pages
                    or last_page != max(1, (total + per_page - 1) // per_page)
                    or len(payload['data']) != min(per_page, max(0, total - (page - 1) * per_page))
                    or bool(payload.get('next_page_url')) != (page < last_page)
                    or (expected_metadata is not None and metadata != expected_metadata)):
                raise WagoDiffUnavailable(f'Wago builds-diff incomplete/inconsistent pagination: {url}')
            expected_metadata = metadata
            for it in payload['data']:
                if not isinstance(it, dict):
                    raise WagoDiffUnavailable(f'Wago builds-diff malformed item: {url}')
                filename = it.get('Filename')
                if (it.get('Type') != 'db2' or not isinstance(filename, str)
                        or not re.fullmatch(r'dbfilesclient/[A-Za-z0-9_]+\.db2', filename, re.IGNORECASE)
                        or self._to_int(it.get('FDID')) <= 0):
                    raise WagoDiffUnavailable(f'Wago builds-diff invalid DB2 identity/filter: {url}')
                identity = int(it['FDID'])
                if identity in seen_files:
                    raise WagoDiffUnavailable(f'Wago builds-diff duplicate item: {identity}')
                seen_files.add(identity)
                tables.add(filename.split('/')[-1][:-4])
            if page == last_page:
                break
        if len(seen_files) != total:
            raise WagoDiffUnavailable(f'Wago builds-diff incomplete: {len(seen_files)}/{total}')
        return tables

    def _fetch_db2_diff_rows(self, table, from_build, to_build):
        url = f"https://wago.tools/db2/{table}/diff?from={from_build}&to={to_build}"
        rows = []
        next_url = url
        visited = set()
        seen_ids = set()
        legacy_limit = _positive_setting('WAGO_SKILL_DIFF_MAX_DIFF_ROWS', None)
        # 上游每页 25 行。大表优先逐行核实完整 CSV，避免重建时串行读取数百页。
        max_rows = legacy_limit or 1000
        csv_max_rows = _positive_setting('WAGO_SKILL_DIFF_MAX_CSV_DIFF_ROWS', legacy_limit or 50000)
        is_spell = table.lower() == 'spell'
        expected_total = None
        page = 1
        while next_url:
            if next_url in visited:
                raise WagoDiffUnavailable(f'Wago DB2 diff pagination loop for {table} {from_build} -> {to_build}')
            visited.add(next_url)
            text = self._http_get_text(next_url)
            if not text:
                raise WagoDiffUnavailable(
                    f'Wago DB2 diff is not available for {table} {from_build} -> {to_build}: {next_url}'
                )
            props = self._extract_inertia_props(text)
            entries = props.get('entries') or {}
            if not isinstance(entries, dict) or not isinstance(entries.get('data'), list):
                raise WagoDiffUnavailable(f'Wago DB2 diff lacks paginated entries for {table}: {next_url}')
            try:
                total = int(entries['total'])
                current_page = int(entries['current_page'])
            except (KeyError, TypeError, ValueError):
                raise WagoDiffUnavailable(f'Wago DB2 diff lacks pagination metadata for {table}: {next_url}')
            if current_page != page:
                raise WagoDiffUnavailable(f'Wago DB2 diff page sequence changed for {table}: {next_url}')
            if expected_total is None:
                expected_total = total
                if total > max_rows:
                    # Keep the web pagination threshold low. The CSV path
                    # verifies both exports on disk and only collects the actual changes.
                    return self._fetch_db2_diff_rows_from_csv(table, from_build, to_build, csv_max_rows)
            if total != expected_total:
                raise WagoDiffUnavailable(f'Wago DB2 diff total changed during pagination for {table}')
            data = entries['data']
            if not data and total > len(rows):
                raise WagoDiffUnavailable(f'Wago DB2 diff page empty before total for {table}: {next_url}')
            for row in data:
                if not isinstance(row, dict) or not str(row.get('ID') or '').strip():
                    raise WagoDiffUnavailable(f'Wago DB2 diff invalid ID for {table}: {next_url}')
                identity = str(row['ID']).strip()
                if identity in seen_ids:
                    raise WagoDiffUnavailable(f'Wago DB2 diff duplicate ID for {table}: {identity}')
                if is_spell:
                    before = row.get('oldData')
                    name_moved = (row.get('Action') == 'changed' and isinstance(before, dict)
                                  and ('Name_lang' in row) != ('Name_lang' in before))
                    if (name_moved or self._canonical_spell_field_map(row)
                            or (isinstance(before, dict) and self._canonical_spell_field_map(before))):
                        return self._fetch_db2_diff_rows_from_csv(table, from_build, to_build, csv_max_rows)
                seen_ids.add(identity)
            rows.extend(data)
            next_url = entries.get('next_page_url')
            if next_url and next_url.startswith('/'):
                next_url = "https://wago.tools" + next_url
            if next_url and 'from=' not in next_url and 'to=' not in next_url:
                sep = '&' if '?' in next_url else '?'
                next_url = f"{next_url}{sep}from={from_build}&to={to_build}"
            page += 1
        if len(rows) != expected_total:
            raise WagoDiffUnavailable(f'Wago DB2 diff incomplete for {table}: {len(rows)}/{expected_total}')
        return rows

    def _fetch_db2_table_count(self, table, build):
        url = f'https://wago.tools/db2/{table}?build={build}&locale={self.locale}'
        text = self._http_get_text(url)
        props = self._extract_inertia_props(text or '')
        filters = props.get('filters') or {}
        data = props.get('data') or {}
        try:
            if filters.get('build') != build or filters.get('locale') != self.locale:
                raise ValueError('build/locale mismatch')
            total = int(data['total'])
            if total < 0:
                raise ValueError('negative row count')
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise WagoDiffUnavailable(f'Wago DB2 table count unavailable for {table} {build}: {exc}') from exc
        return total

    @staticmethod
    def _canonical_spell_field_map(fields):
        names = ('Name_lang', 'NameSubtext_lang', 'Description_lang', 'AuraDescription_lang')
        if any(name in fields for name in names):
            return {}
        matches = [match for field in fields if (match := re.fullmatch(
            r'(Field_[0-9]+_[0-9]+_[0-9]+_[0-9]+)_00([0-3])_lang', field,
        ))]
        if len(matches) != len(names) or len({match[1] for match in matches}) != 1:
            return {}
        if {match[2] for match in matches} != {'0', '1', '2', '3'}:
            return {}
        return {match[0]: names[int(match[2])] for match in matches}

    def _normalize_spell_row(self, row):
        mapping = self._canonical_spell_field_map(row)
        return {mapping.get(key, key): value for key, value in row.items()} if mapping else row

    def _iter_db2_csv_rows(self, table, build, *, fields_out=None, locale=None):
        url = f'https://wago.tools/db2/{table}/csv?build={build}&locale={locale or self.locale}'
        try:
            with closing(self._http_session.get(url, stream=True, timeout=max(60, self.http_timeout))) as response:
                if response.status_code in (400, 404) and 'table not found' in response.text.casefold():
                    raise WagoDB2TableNotFound(f'Wago DB2 table not found for {table} {build}: HTTP {response.status_code}')
                if response.status_code != 200 or 'text/csv' not in response.headers.get('Content-Type', '').lower():
                    raise WagoDiffUnavailable(f'Wago DB2 CSV unavailable for {table} {build}: HTTP {response.status_code}')
                disposition = response.headers.get('Content-Disposition', '')
                if f'{table}.{build}.csv'.lower() not in disposition.lower():
                    raise WagoDiffUnavailable(f'Wago DB2 CSV identity unavailable for {table} {build}')
                # urllib3 can auto-close response.raw after its last bytes. Split the
                # response bytes ourselves: iter_lines can emit an extra empty segment
                # at a chunk boundary, corrupting quoted multiline CSV values.
                def physical_lines():
                    pending = b''
                    first = True
                    for chunk in response.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        pending += chunk
                        while True:
                            cr = pending.find(b'\r')
                            lf = pending.find(b'\n')
                            ends = [position for position in (cr, lf) if position >= 0]
                            if not ends:
                                break
                            position = min(ends)
                            if pending[position] == 13 and position + 1 == len(pending):
                                break  # A CRLF may straddle two HTTP chunks.
                            end = position + (2 if pending[position:position + 2] == b'\r\n' else 1)
                            line, pending = pending[:end], pending[end:]
                            yield line.decode('utf-8-sig' if first else 'utf-8')
                            first = False
                        if len(pending) > 8 * 1024 * 1024:
                            raise WagoDiffUnavailable(f'Wago DB2 CSV physical line too large for {table} {build}')
                    if pending:
                        yield pending.decode('utf-8-sig' if first else 'utf-8')

                reader = csv.DictReader(physical_lines())
                fields = reader.fieldnames or []
                if 'ID' not in fields or len(fields) != len(set(fields)):
                    raise WagoDiffUnavailable(f'Wago DB2 CSV missing unique ID/header for {table} {build}')
                if table.lower() == 'spell' and (mapping := self._canonical_spell_field_map(fields)):
                    fields = reader.fieldnames = [mapping.get(field, field) for field in fields]
                if fields_out is not None:
                    fields_out.update(fields)
                for row in reader:
                    if None in row or any(value is None for value in row.values()) or not (row.get('ID') or '').strip():
                        raise WagoDiffUnavailable(f'Wago DB2 CSV malformed row for {table} {build}')
                    yield row
        except (OSError, ValueError, UnicodeError, csv.Error, requests.RequestException) as exc:
            raise WagoDiffUnavailable(f'Wago DB2 CSV interrupted for {table} {build}: {exc}') from exc

    def _spellname_merged_into_spell(self, build):
        try:
            with closing(self._iter_db2_csv_rows('SpellName', build)) as names:
                next(names, None)
        except WagoDB2TableNotFound:
            fields = set()
            with closing(self._iter_db2_csv_rows('Spell', build, fields_out=fields)) as spells:
                next(spells, None)
            if 'Name_lang' not in fields:
                raise WagoDiffUnavailable(f'Wago DB2 SpellName missing and Spell lacks Name_lang for {build}')
            return True
        return False

    def _load_csv_spell_names(self, conn, build, check_storage):
        expected = self._fetch_db2_table_count('SpellName', build)
        conn.execute('CREATE TABLE spell_names (id TEXT PRIMARY KEY, name TEXT NOT NULL)')
        fields = set()
        count = 0
        with closing(self._iter_db2_csv_rows('SpellName', build, fields_out=fields)) as names:
            first = next(names, None)
            if 'Name_lang' not in fields:
                raise WagoDiffUnavailable(f'Wago DB2 CSV SpellName lacks Name_lang for {build}')
            for row in chain(() if first is None else (first,), names):
                conn.execute('INSERT INTO spell_names VALUES (?, ?)', (row['ID'], row['Name_lang']))
                count += 1
                if count % 2000 == 0:
                    check_storage()
        check_storage()
        if count != expected:
            raise WagoDiffUnavailable(f'Wago DB2 CSV incomplete SpellName for {build}: {count}/{expected}')

    def _fetch_db2_diff_rows_from_csv(self, table, from_build, to_build, max_rows):
        """Compare exact-build exports on disk; never publish a capped prefix of a diff."""
        old_total = self._fetch_db2_table_count(table, from_build)
        new_total = self._fetch_db2_table_count(table, to_build)
        max_diff_bytes = _positive_setting('WAGO_SKILL_DIFF_MAX_CSV_DIFF_BYTES', 32 * 1024**2)
        max_temp_bytes = int(getattr(settings, 'WAGO_SKILL_DIFF_MAX_TEMP_BYTES', 2 * 1024**3))
        min_free_bytes = int(getattr(settings, 'WAGO_SKILL_DIFF_MIN_FREE_BYTES', 1024**3))
        try:
            with tempfile.TemporaryDirectory(prefix='wago_db2_diff_') as folder:
                path = os.path.join(folder, 'rows.sqlite3')

                def check_storage():
                    size = os.path.getsize(path) if os.path.exists(path) else 0
                    free = shutil.disk_usage(folder).free
                    if size > max_temp_bytes or free < min_free_bytes:
                        raise WagoDiffUnavailable(
                            f'Wago DB2 temporary storage limit for {table}: size={size} free={free}'
                        )

                check_storage()
                conn = sqlite3.connect(path)
                try:
                    conn.execute('PRAGMA journal_mode=OFF')
                    conn.execute('PRAGMA synchronous=OFF')
                    conn.execute('CREATE TABLE old_rows (id TEXT PRIMARY KEY, payload TEXT NOT NULL, seen INTEGER NOT NULL DEFAULT 0)')
                    conn.execute('CREATE TABLE added_ids (id TEXT PRIMARY KEY)')
                    old_fields, new_fields = set(), set()
                    old_count = 0
                    with closing(self._iter_db2_csv_rows(table, from_build, fields_out=old_fields)) as old:
                        for row in old:
                            conn.execute('INSERT INTO old_rows (id, payload) VALUES (?, ?)',
                                         (row['ID'], json.dumps(row, ensure_ascii=False)))
                            old_count += 1
                            if old_count % 2000 == 0:
                                check_storage()
                    check_storage()
                    if old_count != old_total:
                        raise WagoDiffUnavailable(f'Wago DB2 CSV incomplete for {table} {from_build}: {old_count}/{old_total}')

                    rows = []
                    diff_bytes = 2  # JSON array brackets; two bytes between entries.

                    def append_diff(row):
                        nonlocal diff_bytes
                        if len(rows) >= max_rows:
                            raise WagoDiffUnavailable(f'Wago DB2 CSV real diff exceeds {max_rows} rows for {table}')
                        diff_bytes += len(json.dumps(row, ensure_ascii=False).encode('utf-8')) + (2 if rows else 0)
                        if diff_bytes > max_diff_bytes:
                            raise WagoDiffUnavailable(f'Wago DB2 CSV real diff exceeds {max_diff_bytes} bytes for {table}')
                        rows.append(row)

                    def joined_name(record_id, build):
                        result = conn.execute('SELECT name FROM spell_names WHERE id=?', (record_id,)).fetchone()
                        if result is None:
                            raise WagoDiffUnavailable(f'Wago DB2 SpellName missing ID {record_id} for {build}')
                        return result[0]

                    new_count = 0
                    with closing(self._iter_db2_csv_rows(table, to_build, fields_out=new_fields)) as new:
                        first = next(new, None)
                        old_needs_name = table.lower() == 'spell' and 'Name_lang' in (new_fields - old_fields)
                        new_needs_name = table.lower() == 'spell' and 'Name_lang' in (old_fields - new_fields)
                        if old_needs_name or new_needs_name:
                            self._load_csv_spell_names(conn, from_build if old_needs_name else to_build, check_storage)
                        fields = (old_fields | new_fields) - {'ID'}
                        for row in chain(() if first is None else (first,), new):
                            record_id = row['ID']
                            if new_needs_name:
                                row['Name_lang'] = joined_name(record_id, to_build)
                            original = conn.execute('SELECT payload, seen FROM old_rows WHERE id=?', (record_id,)).fetchone()
                            if original:
                                if original[1]:
                                    raise WagoDiffUnavailable(f'Wago DB2 CSV duplicate ID for {table} {to_build}: {record_id}')
                                before = json.loads(original[0])
                                if old_needs_name:
                                    before['Name_lang'] = joined_name(record_id, from_build)
                                conn.execute('UPDATE old_rows SET seen=1 WHERE id=?', (record_id,))
                                if any(self._db2_field_changed(field, before, row) for field in fields):
                                    append_diff({**row, 'Action': 'changed', 'oldData': before})
                            else:
                                try:
                                    conn.execute('INSERT INTO added_ids (id) VALUES (?)', (record_id,))
                                except sqlite3.IntegrityError as exc:
                                    raise WagoDiffUnavailable(f'Wago DB2 CSV duplicate ID for {table} {to_build}: {record_id}') from exc
                                append_diff({**row, 'Action': 'added'})
                            new_count += 1
                            if new_count % 2000 == 0:
                                check_storage()
                    if new_count != new_total:
                        raise WagoDiffUnavailable(f'Wago DB2 CSV incomplete for {table} {to_build}: {new_count}/{new_total}')
                    for record_id, payload in conn.execute('SELECT id, payload FROM old_rows WHERE seen=0'):
                        before = json.loads(payload)
                        if old_needs_name:
                            before['Name_lang'] = joined_name(record_id, from_build)
                        append_diff({'ID': record_id, 'Action': 'removed', 'oldData': before})
                    check_storage()
                    logger.info(f'[WagoSkillDiffMonitor] exact-build CSV diff {table} {from_build}->{to_build}: old={old_count} new={new_count} real={len(rows)}')
                    return rows
                finally:
                    conn.close()
        except (sqlite3.Error, OSError) as exc:
            raise WagoDiffUnavailable(f'Wago DB2 CSV comparison failed for {table}: {exc}') from exc

    def _load_skilllineability_spell_classmask(self, build):
        build = (build or '').strip()
        if build in self._skilllineability_cache:
            return self._skilllineability_cache.get(build) or {}
        url = f"https://wago.tools/db2/SkillLineAbility/csv?build={build}&locale={self.locale}"
        content = self._http_get_bytes(url, timeout=max(60, self.http_timeout))
        if not content:
            self._skilllineability_cache[build] = {}
            return {}
        try:
            text = content.decode('utf-8', 'replace')
        except Exception:
            self._skilllineability_cache[build] = {}
            return {}
        reader = csv.DictReader(io.StringIO(text))
        m = {}
        for row in reader:
            try:
                spell_id = int(row.get('Spell') or '0')
                class_mask = int(row.get('ClassMask') or '0')
            except Exception:
                continue
            if spell_id and class_mask:
                m[spell_id] = class_mask
        self._skilllineability_cache[build] = m
        return m

    def _load_chr_classes(self, build, locale_override=None):
        build = (build or '').strip()
        use_locale = (locale_override or self.locale or '').strip() or 'enUS'
        key = (build, use_locale)
        if key in self._chr_classes_cache:
            return self._chr_classes_cache.get(key) or {}
        url = f"https://wago.tools/db2/ChrClasses/csv?build={build}&locale={use_locale}"
        content = self._http_get_bytes(url, timeout=max(60, self.http_timeout))
        if not content:
            self._chr_classes_cache[key] = {}
            return {}
        try:
            text = content.decode('utf-8', 'replace')
        except Exception:
            self._chr_classes_cache[key] = {}
            return {}
        reader = csv.DictReader(io.StringIO(text))
        out = {}
        for row in reader:
            try:
                cid = int(row.get('ID') or '0')
            except Exception:
                continue
            if cid <= 0:
                continue
            name = self._clean_external_text(row.get('Name_lang') or row.get('Name_male_lang') or '')
            if name:
                out[cid] = name
        self._chr_classes_cache[key] = out
        return out

    def _load_chr_specialization_to_class(self, build):
        build = (build or '').strip()
        if build in self._chr_specialization_cache:
            return self._chr_specialization_cache.get(build) or {}
        url = f"https://wago.tools/db2/ChrSpecialization/csv?build={build}&locale={self.locale}"
        content = self._http_get_bytes(url, timeout=max(60, self.http_timeout))
        if not content:
            self._chr_specialization_cache[build] = {}
            return {}
        try:
            text = content.decode('utf-8', 'replace')
        except Exception:
            self._chr_specialization_cache[build] = {}
            return {}
        reader = csv.DictReader(io.StringIO(text))
        out = {}
        for row in reader:
            try:
                spec_id = int(row.get('ID') or '0')
            except Exception:
                continue
            if spec_id <= 0:
                continue
            class_id = 0
            for k in ('ClassID', 'ChrClassesID', 'Class'):
                v = row.get(k)
                if v is None:
                    continue
                try:
                    class_id = int(v or 0)
                    break
                except Exception:
                    continue
            if class_id > 0:
                out[spec_id] = class_id
        self._chr_specialization_cache[build] = out
        return out

    def _load_chr_specialization_meta(self, build, locale_override=None):
        build = (build or '').strip()
        use_locale = (locale_override or self.locale or '').strip() or 'enUS'
        key = (build, use_locale)
        if key in self._chr_specialization_meta_cache:
            return self._chr_specialization_meta_cache.get(key) or {}
        url = f"https://wago.tools/db2/ChrSpecialization/csv?build={build}&locale={use_locale}"
        content = self._http_get_bytes(url, timeout=max(60, self.http_timeout))
        if not content:
            self._chr_specialization_meta_cache[key] = {}
            return {}
        try:
            text = content.decode('utf-8', 'replace')
        except Exception:
            self._chr_specialization_meta_cache[key] = {}
            return {}
        reader = csv.DictReader(io.StringIO(text))
        out = {}
        for row in reader:
            try:
                spec_id = int(row.get('ID') or '0')
            except Exception:
                continue
            if spec_id <= 0:
                continue
            class_id = 0
            for k in ('ClassID', 'ChrClassesID', 'Class'):
                v = row.get(k)
                if v is None:
                    continue
                try:
                    class_id = int(v or 0)
                    break
                except Exception:
                    continue
            name = self._clean_external_text(row.get('Name_lang') or row.get('FemaleName_lang') or '')
            if class_id > 0:
                out[spec_id] = {'class_id': class_id, 'name': name or str(spec_id)}
        self._chr_specialization_meta_cache[key] = out
        return out

    def _load_specialization_spells(self, build):
        build = (build or '').strip()
        if build in self._specialization_spells_cache:
            return self._specialization_spells_cache.get(build) or {}
        url = f"https://wago.tools/db2/SpecializationSpells/csv?build={build}&locale={self.locale}"
        content = self._http_get_bytes(url, timeout=max(60, self.http_timeout))
        if not content:
            self._specialization_spells_cache[build] = {}
            return {}
        try:
            text = content.decode('utf-8', 'replace')
        except Exception:
            self._specialization_spells_cache[build] = {}
            return {}
        reader = csv.DictReader(io.StringIO(text))
        out = {}
        for row in reader:
            spell_id = 0
            spec_id = 0
            for k in ('SpellID', 'Spell'):
                v = row.get(k)
                if v is None:
                    continue
                try:
                    spell_id = int(v or 0)
                    break
                except Exception:
                    continue
            for k in ('SpecID', 'ChrSpecializationID', 'SpecializationID'):
                v = row.get(k)
                if v is None:
                    continue
                try:
                    spec_id = int(v or 0)
                    break
                except Exception:
                    continue
            if spell_id > 0 and spec_id > 0:
                out.setdefault(spell_id, set()).add(spec_id)
        self._specialization_spells_cache[build] = out
        return out

    def _load_spell_class_set(self, build):
        build = (build or '').strip()
        if build in self._spell_class_options_cache:
            return self._spell_class_options_cache.get(build) or {}
        url = f"https://wago.tools/db2/SpellClassOptions/csv?build={build}&locale={self.locale}"
        content = self._http_get_bytes(url, timeout=max(60, self.http_timeout))
        if not content:
            self._spell_class_options_cache[build] = {}
            return {}
        try:
            text = content.decode('utf-8', 'replace')
        except Exception:
            self._spell_class_options_cache[build] = {}
            return {}
        reader = csv.DictReader(io.StringIO(text))
        out = {}
        for row in reader:
            try:
                spell_id = int(row.get('SpellID') or '0')
                cls_set = int(row.get('SpellClassSet') or '0')
            except Exception:
                continue
            if spell_id > 0 and cls_set > 0:
                out[spell_id] = cls_set
        self._spell_class_options_cache[build] = out
        return out

    def _load_spellclassset_to_class(self, build, spell_to_specs, spec_to_class):
        build = (build or '').strip()
        if build in self._spellclassset_to_class_cache:
            return self._spellclassset_to_class_cache.get(build) or {}
        spell_to_set = self._load_spell_class_set(build)
        if not spell_to_set:
            self._spellclassset_to_class_cache[build] = {}
            return {}
        votes = {}
        for spell_id, specs in (spell_to_specs or {}).items():
            cls_set = spell_to_set.get(spell_id)
            if not cls_set:
                continue
            for sid in specs:
                cid = spec_to_class.get(sid)
                if not cid:
                    continue
                votes.setdefault(cls_set, {}).setdefault(cid, 0)
                votes[cls_set][cid] += 1
        out = {}
        for cls_set, m in votes.items():
            best = None
            for cid, cnt in m.items():
                if best is None or cnt > best[1]:
                    best = (cid, cnt)
            if best:
                out[cls_set] = best[0]
        self._spellclassset_to_class_cache[build] = out
        return out

    def _spell_class_ids(self, spell_id, spell_to_specs, spec_to_class, build):
        out = set()
        specs = spell_to_specs.get(spell_id)
        if not specs:
            specs = []
        for sid in specs:
            cid = spec_to_class.get(sid)
            if cid:
                out.add(cid)
        if out:
            return out
        spell_to_set = self._load_spell_class_set(build)
        cls_set = spell_to_set.get(spell_id)
        if not cls_set:
            return out
        set_to_class = self._load_spellclassset_to_class(build, spell_to_specs, spec_to_class)
        cid = set_to_class.get(cls_set)
        if cid:
            out.add(cid)
        return out

    def _spell_has_class(self, spell_id, spell_to_specs, spec_to_class, build):
        return bool(self._spell_class_ids(spell_id, spell_to_specs, spec_to_class, build))

    def _fetch_spell_name(self, build, spell_id):
        row = self._fetch_db2_row_by_id('SpellName', build, spell_id)
        if row:
            name = self._clean_external_text(row.get('Name_lang'))
            if name:
                return name
        row = self._fetch_db2_row_by_id('spellname', build, spell_id)
        if row:
            name = self._clean_external_text(row.get('Name_lang'))
            if name:
                return name
        return ''

    def _fetch_hotfix_db2_identity_row(self, table, build, record_id, locale):
        """One bounded name-only lookup; reject Wago's mismatched/ignored filters."""
        return (self._fetch_hotfix_db2_exact_row(table, build, record_id, locale,
                                                allowed=('TraitDefinition', 'ItemSparse')) or {})

    def _fetch_hotfix_db2_baseline_row(self, table, build, record_id, locale):
        """Read one exact client-build row for a labeled comparison, never a Hotfix predecessor."""
        return self._fetch_hotfix_db2_exact_row(
            table, build, record_id, locale,
            allowed=('SpellName', 'SpellEffect', 'SpellCooldowns', 'SpellMisc',
                     'ItemSparse', 'TraitDefinition', 'SpellTargetRestrictions',
                     'SpellRange', 'SpellCastTimes'),
        )

    def _fetch_hotfix_db2_exact_row(self, table, build, record_id, locale, *, allowed):
        if table not in allowed:
            return None
        rid = self._to_int(record_id)
        if rid <= 0 or not re.fullmatch(r'\d+\.\d+\.\d+\.\d+', str(build or '')):
            return None
        if not re.fullmatch(r'[A-Za-z]{2,6}', str(locale or '')):
            return None
        # Retry one transient failure only for the few high-signal identity/effect
        # tables. Other lookups retain the original fixed request budget.
        attempts = 2 if table in ('SpellName', 'SpellEffect', 'TraitDefinition') else 1
        response = None
        for attempt in range(attempts):
            try:
                response = requests.get(
                    f'https://wago.tools/db2/{table}',
                    params={'build': build, 'locale': locale, 'filter[ID]': f'exact:{rid}'},
                    headers={'User-Agent': 'Mozilla/5.0'}, timeout=(4, 8),
                )
            except requests.RequestException:
                if attempt + 1 < attempts:
                    continue
                return None
            if response.status_code == 200:
                break
            if response.status_code >= 500 and attempt + 1 < attempts:
                continue
            return None
        try:
            props = self._extract_inertia_props(response.text or '')
            filters = props.get('filters') or {}
            if not isinstance(filters, dict) or not isinstance(filters.get('filter'), dict):
                return None
            if (str(filters.get('build') or '') != build or
                    str(filters.get('locale') or '') != locale or
                    str((filters.get('filter') or {}).get('ID') or '') != f'exact:{rid}'):
                return None
            entries = props.get('entries') or props.get('data') or {}
            rows = entries.get('data') if isinstance(entries, dict) else entries
            if rows == []:
                return {}
            if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
                return None
            return rows[0] if self._to_int(rows[0].get('ID')) == rid else None
        except (requests.RequestException, ValueError, TypeError):
            return None

    def _fetch_db2_row_by_id(self, table, build, record_id):
        record_id = str(record_id).strip()
        if not record_id:
            return {}
        url = f"https://wago.tools/db2/{table}?build={build}&locale={self.locale}&filter%5BID%5D=exact%3A{record_id}"
        text = self._http_get_text(url, timeout=max(60, self.http_timeout))
        row = self._db2_exact_page_row(text, table, build, self.locale, record_id)
        if not row and table.lower() == 'spellname':
            merged = self._fetch_db2_row_by_id('Spell', build, record_id)
            return merged if 'Name_lang' in merged else {}
        return row

    def _db2_exact_page_row(self, text, table, build, locale, record_id):
        props = self._extract_inertia_props(text or '')
        if not isinstance(props, dict) or props.get('currentVersion', build) != build:
            return {}
        filters = props.get('filters') or {}
        if not isinstance(filters, dict) or any(
                filters.get(field) and str(filters[field]) != str(expected)
                for field, expected in (('build', build), ('locale', locale))):
            return {}
        entries = props.get('entries', props.get('data'))
        rows = entries.get('data') if isinstance(entries, dict) else entries
        if (isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict)
                and str(rows[0].get('ID', '')).strip() == str(record_id)):
            return self._normalize_spell_row(rows[0]) if table.lower() == 'spell' else rows[0]
        return {}

    def _extract_inertia_props(self, html_text):
        html_text = html_text or ''
        m = re.search(r'data-page=(?:"([^"]+)"|\'([^\']+)\')', html_text)
        if not m:
            return {}
        try:
            raw = m.group(1) or m.group(2) or ''
            obj = json.loads(html.unescape(raw))
        except (ValueError, RecursionError):
            return {}
        props = obj.get('props') if isinstance(obj, dict) else None
        return props if isinstance(props, dict) else {}

    def _field_whitelist(self):
        return {
            'spell': [],
            'spellname': [],
            'spelldescription': [],
            'spelleffect': [],
            'spellmisc': [],
            'skilllineability': [],
        }

    def _diff_fields(self, fields, before, after):
        before = before or {}
        after = after or {}
        out = []
        compare_existing = bool(before and after)
        for f in fields:
            bv, av = ('' if side.get(f) is None else str(side[f]) for side in (before, after))
            changed = self._db2_field_changed(f, before, after) if compare_existing else bv != av
            if changed:
                out.append({'field': f, 'before': bv, 'after': av})
        return out

    @staticmethod
    def _db2_field_changed(field, before, after):
        if field in before and field in after:
            return str(before[field]) != str(after[field])
        value = before[field] if field in before else after.get(field, '')
        return str(value).strip() not in ('', '0', '0.0')

    def _extract_spell_id(self, table_key, row):
        for k in ('SpellID', 'Spell', 'spellid', 'spell'):
            v = row.get(k)
            if v is None:
                continue
            try:
                iv = int(str(v).strip() or '0')
            except Exception:
                iv = 0
            if iv:
                return iv
        if table_key in ('spell', 'spellname', 'spelldescription', 'spellmisc'):
            v = row.get('ID')
            try:
                iv = int(str(v).strip() or '0')
            except Exception:
                iv = 0
            if iv:
                return iv
        return 0

    def _extract_record_id(self, table_key, row, spell_id):
        v = row.get('ID')
        if v is None:
            return None
        try:
            rid = int(str(v).strip() or '0')
        except Exception:
            rid = 0
        if rid:
            return rid
        if table_key in ('spell', 'spellname', 'spelldescription', 'spellmisc', 'skilllineability'):
            return spell_id
        return None

    def _class_ids_from_mask(self, mask):
        out = []
        try:
            m = int(mask or 0)
        except Exception:
            return out
        for cid in range(1, 20):
            bit = 1 << (cid - 1)
            if m & bit:
                out.append(cid)
        return out

    def _hotfix_cooldown_path(self):
        return Path(settings.BASE_DIR) / 'var' / 'wago-hotfix-control' / 'retry-at'

    def _hotfix_cooldown_until(self):
        path = self._hotfix_cooldown_path()
        try:
            if not safe_path(path) or not path.is_file():
                return 0
            with path.open('rb') as stream:
                return int(stream.read(32))
        except (OSError, ValueError):
            return 0

    def _check_hotfix_cooldown(self):
        until = max(self._hotfix_cooldown_until(), getattr(self, '_hotfix_retry_at', 0))
        if time.time() < until:
            raise WagoHotfixRateLimited(f'Wago Hotfix HTTP 429; retry_at_epoch={until}')

    def _defer_hotfix(self, retry_after):
        now = time.time()
        try:
            value = str(retry_after or '').strip()
            if re.fullmatch(r'[0-9]{1,10}', value):
                until = math.ceil(now) + max(1, int(value))
            else:
                date = parsedate_to_datetime(value)
                if date.utcoffset() is None:
                    raise ValueError('timezone missing')
                until = max(math.ceil(now) + 1, int(date.timestamp()))
        except (TypeError, ValueError, OverflowError, OSError):
            until = math.ceil(now) + 300
        path = self._hotfix_cooldown_path()
        self._hotfix_retry_at = until
        try:
            with download_lock(path.parent):
                until = max(until, self._hotfix_cooldown_until())
                atomic_bytes(path, f'{until}\n'.encode('ascii'))
                self._hotfix_retry_at = until
        except (OSError, ValueError):
            logger.warning('[WagoSkillDiffMonitor] Hotfix cooldown could not be persisted')
        raise WagoHotfixRateLimited(f'Wago Hotfix HTTP 429; retry_at_epoch={until}')

    def _http_get(self, url, timeout=None, *, binary=False, attempts=None):
        timeout = max(int(timeout or self.http_timeout or 30), int(getattr(settings, 'WAGO_SKILL_DIFF_MIN_TIMEOUT', 45) or 45))
        attempts = int(attempts or getattr(settings, 'WAGO_SKILL_DIFF_HTTP_RETRIES', 3) or 3)
        attempts = max(1, attempts)
        last_error = ''
        parts = urlsplit(url)
        hotfix = parts.netloc == 'wago.tools' and parts.path.rstrip('/') == '/hotfixes'
        for attempt in range(1, attempts + 1):
            if hotfix:
                self._check_hotfix_cooldown()
            started = time.monotonic()
            succeeded = False
            with self._http_metrics_lock:
                self._http_attempts += 1
            logger.info(f"[WagoSkillDiffMonitor] request {attempt}/{attempts} {url}")
            try:
                resp = self._http_session.get(url, timeout=timeout)
                elapsed = time.monotonic() - started
                if hotfix and resp.status_code == 429:
                    self._defer_hotfix(resp.headers.get('Retry-After'))
                if resp.status_code == 200:
                    size = len(resp.content or b'')
                    logger.info(f"[WagoSkillDiffMonitor] request done status=200 size={size} elapsed={elapsed:.1f}s {url}")
                    result = resp.content if binary else (resp.text or '')
                    succeeded = True
                    return result
                last_error = f"status={resp.status_code} elapsed={elapsed:.1f}s"
                logger.warning(f"[WagoSkillDiffMonitor] request failed {attempt}/{attempts} {url}: {last_error}")
            except WagoHotfixRateLimited:
                raise
            except Exception as e:
                elapsed = time.monotonic() - started
                last_error = f"{e} elapsed={elapsed:.1f}s"
                logger.warning(f"[WagoSkillDiffMonitor] request error {attempt}/{attempts} {url}: {last_error}")
            finally:
                with self._http_metrics_lock:
                    self._http_failed_attempts += int(not succeeded)
                    self._http_seconds += time.monotonic() - started
            if attempt < attempts:
                time.sleep(min(2 * attempt, 8))
        logger.warning(f"[WagoSkillDiffMonitor] request exhausted {url}: {last_error}")
        return b'' if binary else ''

    def _http_get_text(self, url, timeout=None):
        return self._http_get(url, timeout=timeout, binary=False)

    def _http_get_bytes(self, url, timeout=None):
        return self._http_get(url, timeout=timeout, binary=True)

    def _parse_first_table_rows(self, html_text):
        html_text = html_text or ''
        rows = []
        table_m = re.search(r"<table[^>]*>.*?</table>", html_text, flags=re.IGNORECASE | re.DOTALL)
        if not table_m:
            return rows
        table_html = table_m.group(0)
        headers = [self._strip_tags(x) for x in re.findall(r"<th[^>]*>(.*?)</th>", table_html, flags=re.IGNORECASE | re.DOTALL)]
        if not headers:
            return rows
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", table_html, flags=re.IGNORECASE | re.DOTALL):
            if '<td' not in tr.lower():
                continue
            cols = [self._strip_tags(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", tr, flags=re.IGNORECASE | re.DOTALL)]
            if not cols:
                continue
            if len(cols) < len(headers):
                cols = cols + [''] * (len(headers) - len(cols))
            row = {headers[i]: cols[i] for i in range(min(len(headers), len(cols)))}
            rows.append(row)
        return rows

    def _strip_tags(self, s):
        s = s or ''
        s = re.sub(r"<[^>]+>", "", s)
        s = html.unescape(s)
        return str(s).replace('\xa0', ' ').strip()

    def _fetch_wowhead_spell_ids(self, url):
        url = (url or '').strip()
        if not url:
            return set()
        def fetch(u):
            try:
                r = requests.get(u, timeout=max(30, self.http_timeout), headers={'User-Agent': 'Mozilla/5.0'})
            except Exception:
                return ''
            if r.status_code != 200:
                return ''
            return r.text or ''

        def extract(t):
            ids = set()
            for x in re.findall(r'(?:/spell=|spell=)(\d+)', t or ''):
                try:
                    ids.add(int(x))
                except Exception:
                    continue
            return ids

        candidates = [url]
        if 'www.wowhead.com/cn/' in url:
            candidates.append(url.replace('www.wowhead.com/cn/', 'www.wowhead.com/'))

        best = set()
        for u in candidates:
            t = fetch(u)
            ids = extract(t)
            if len(ids) > len(best):
                best = ids
            if len(best) >= 5:
                return best

            proxy_url = f"https://r.jina.ai/{u}"
            t2 = fetch(proxy_url)
            ids2 = extract(t2)
            if len(ids2) > len(best):
                best = ids2
            if len(best) >= 5:
                return best
        return best

    def _filter_diff_fields(self, table_key, fields):
        table_key = (table_key or '').lower()
        out = []
        for f in fields or []:
            name = (f.get('field') or '').strip()
            if not name:
                continue
            if name in ('Action', 'oldData'):
                continue
            if table_key == 'spellmisc':
                if name.startswith('Attributes_'):
                    continue
                if name in (
                    'SpellIconFileDataID',
                    'ActiveIconFileDataID',
                    'SpellVisualScript',
                    'ActiveSpellVisualScript',
                    'SpellVisualID',
                ):
                    continue
            if table_key == 'spelleffect':
                keep = {
                    'EffectAttributes',
                    'EffectIndex',
                    'Effect',
                    'EffectAura',
                    'EffectBasePointsF',
                    'EffectBasePoints',
                    'EffectBonusCoefficient',
                    'BonusCoefficientFromAP',
                    'Coefficient',
                    'PvpMultiplier',
                    'EffectMiscValue_0',
                    'EffectMiscValue_1',
                    'EffectAmplitude',
                    'EffectAuraPeriod',
                    'EffectTriggerSpell',
                    'EffectChainTargets',
                    'ImplicitTarget_0',
                    'ImplicitTarget_1',
                }
                if name not in keep:
                    continue
            if table_key in ('spellname',):
                if name != 'Name_lang':
                    continue
            if table_key in ('spelldescription', 'spell') and name not in ('Description_lang', 'AuraDescription_lang'):
                if table_key != 'spell' or name != 'Name_lang':
                    continue
            if table_key in ('spellcooldowns',):
                if name not in ('Cooldown', 'CooldownRecoveryTime', 'CategoryRecoveryTime', 'StartRecoveryTime', 'GCD'):
                    continue
            if table_key in ('spellpower',):
                if name not in ('PowerType', 'ManaCost', 'PowerCost', 'PowerCostPerSecond', 'PowerCostPerSecondPerLevel', 'PowerCostPct', 'PowerCostMaxPct'):
                    continue
            if table_key in ('spellduration',):
                if name not in ('Duration', 'MaxDuration', 'DurationPerLevel'):
                    continue
            if table_key in ('spellcasttimes',):
                if name not in ('Base', 'Minimum', 'PerLevel'):
                    continue
            if table_key in ('spellrange',):
                if name not in ('RangeMin_0', 'RangeMin_1', 'RangeMax_0', 'RangeMax_1'):
                    continue
            out.append(f)
        return out

    def _fetch_db2_row_by_id_requests(self, table, build, record_id, locale_override=None):
        table = (table or '').strip()
        build = (build or '').strip()
        try:
            record_id = int(record_id)
        except (TypeError, ValueError, OverflowError):
            return {}
        if not table or not build or record_id <= 0:
            return {}
        use_locale = (locale_override or self.locale or '').strip() or 'enUS'
        url = f"https://wago.tools/db2/{table}?build={build}&locale={use_locale}&filter[ID]=exact:{record_id}"
        try:
            r = requests.get(url, timeout=max(30, self.http_timeout), headers={'User-Agent': 'Mozilla/5.0'})
        except requests.RequestException:
            return {}
        row = self._db2_exact_page_row(
            r.content.decode('utf-8', 'replace'), table, build, use_locale, record_id,
        ) if r.status_code == 200 else {}
        if not row and table.lower() == 'spellname' and r.status_code in (200, 400, 404):
            merged = self._fetch_db2_row_by_id_requests('Spell', build, record_id, locale_override=use_locale)
            return merged if 'Name_lang' in merged else {}
        return row

    def _fetch_db2_rows_by_ids_requests(self, table, build, record_ids, locale_override=None):
        """按构建流式筛选。网页的 ID 批量过滤即使返回 200 也可能为空。"""
        wanted = {rid for value in record_ids or () if (rid := self._to_int(value)) > 0}
        if not table or not build or not wanted:
            return {}
        locale = locale_override or 'enUS'
        result = {}
        try:
            for row in self._iter_db2_csv_rows(table, build, locale=locale):
                rid = self._to_int(row['ID'])
                if rid in wanted:
                    result[rid] = row
                    wanted.remove(rid)
                    if not wanted:
                        break
        except WagoDiffUnavailable as exc:
            logger.warning('读取 %s %s 不完整，余 %d 行，最多逐条补查 4 行：%s', table, build, len(wanted), exc)
            for rid in sorted(wanted)[:4]:
                row = self._fetch_db2_row_by_id_requests(table, build, rid, locale_override=locale)
                if row and self._to_int(row.get('ID')) == rid:
                    result[rid] = row
        return result

    def _fetch_spell_names_concurrent(self, build, spell_ids, locale_override=None):
        spell_ids = [int(x) for x in (spell_ids or []) if int(x) > 0]
        if not spell_ids:
            return {}
        workers = int(getattr(settings, 'WAGO_SPELLNAME_WORKERS', 12) or 12)
        workers = max(1, min(workers, 32))
        out = {}

        def work(spell_id):
            row = self._fetch_db2_row_by_id_requests('SpellName', build, spell_id, locale_override=locale_override)
            name = self._clean_external_text(row.get('Name_lang'))
            return spell_id, name

        with ThreadPoolExecutor(max_workers=workers) as ex:
            for spell_id, name in ex.map(work, spell_ids):
                if name:
                    out[spell_id] = name
        return out

    def _fetch_spell_name_wowhead_cn(self, spell_id, branch='wow'):
        try:
            spell_id = int(spell_id)
        except Exception:
            return ''
        if spell_id <= 0:
            return ''
        url = report_spell_url(branch, spell_id).replace('www.wowhead.com/', 'www.wowhead.com/cn/', 1)
        try:
            r = requests.get(url, timeout=max(30, self.http_timeout), headers={'User-Agent': 'Mozilla/5.0'})
        except Exception:
            return ''
        if r.status_code != 200:
            return ''
        t = r.text or ''
        m = re.search(r'<h1[^>]*>\s*([^<]+?)\s*</h1>', t, flags=re.I)
        if m:
            return html.unescape(m.group(1) or '').strip()
        m = re.search(r'<title[^>]*>\s*([^<]+?)\s*</title>', t, flags=re.I)
        if not m:
            return ''
        title = html.unescape(m.group(1) or '').strip()
        title = re.sub(r'\s*-\s*Wowhead\s*$', '', title, flags=re.I).strip()
        title = re.sub(r'\s*-\s*魔兽世界\s*$', '', title, flags=re.I).strip()
        return title

    def _ensure_spell_names_zh(self, branch, build, spell_ids):
        spell_ids = [int(x) for x in (spell_ids or []) if int(x) > 0]
        if not spell_ids:
            return {}
        existing = {
            int(r['spell_id']): self._clean_external_text(r.get('name_zh'))
            for r in WowSpellSnapshot.objects.filter(branch=branch, locale=self.locale, snapshot_build=build, spell_id__in=spell_ids)
            .exclude(name_zh='')
            .values('spell_id', 'name_zh')
        }
        missing = [sid for sid in spell_ids if not (existing.get(sid) or '').strip()]
        fetched = {}
        if missing:
            fetched.update(self._fetch_spell_names_concurrent(build, missing, locale_override=self.name_locale))
        still_missing = [sid for sid in missing if not self._clean_external_text(fetched.get(sid))]
        if still_missing:
            limit = 50
            for sid in still_missing[:limit]:
                name = (self._fetch_spell_name_wowhead_cn(sid, branch=branch) or '').strip()
                if name:
                    fetched[sid] = name
        if fetched and not getattr(self, '_hotfix_report_only', False):
            now = timezone.now()
            objs = []
            for sid, name in fetched.items():
                name = self._clean_external_text(name)
                if not name:
                    continue
                objs.append(
                    WowSpellSnapshot(
                        branch=branch,
                        locale=self.locale,
                        spell_id=int(sid),
                        name_zh=name[:255],
                        snapshot_build=build,
                        updated_at=now,
                    )
                )
            if objs:
                self._bulk_upsert_snapshots(
                    WowSpellSnapshot,
                    objs,
                    unique_fields=['branch', 'locale', 'spell_id'],
                    update_fields=['name_zh', 'snapshot_build', 'updated_at'],
                )
        out = dict(existing)
        for sid, name in fetched.items():
            name = self._clean_external_text(name)
            if name:
                out[int(sid)] = name
        return out

    def _expand_spell_refs(self, build, text, depth=0, visited=None):
        if depth >= 4:
            return text or ''
        visited = visited or set()
        s = str(text or '')
        for m in re.findall(r'\$@(spelldesc|spellaura|spellname)(\d+)', s):
            kind, sid = m[0], m[1]
            key = f"{kind}{sid}"
            if key in visited:
                continue
            visited.add(key)
            spell_id = int(sid or 0)
            if kind == 'spellname':
                name_row = self._fetch_db2_row_by_id('spellname', build, spell_id)
                rep = self._clean_external_text(name_row.get('Name_lang'))
            else:
                desc_row = self._fetch_db2_row_by_id('spelldescription', build, spell_id)
                if kind == 'spelldesc':
                    rep = (desc_row.get('Description_lang') or '').strip()
                else:
                    rep = (desc_row.get('AuraDescription_lang') or '').strip()
                if not rep:
                    spell_row = self._fetch_db2_row_by_id('spell', build, spell_id)
                    if kind == 'spelldesc':
                        rep = (spell_row.get('Description_lang') or '').strip()
                    else:
                        rep = (spell_row.get('AuraDescription_lang') or '').strip()
            if rep:
                rep = self._expand_spell_refs(build, rep, depth=depth + 1, visited=visited)
                s = s.replace(f"$@{kind}{sid}", rep)
        return s

    def _fetch_spelleffect_rows_by_spell(self, build, spell_id):
        build = (build or '').strip()
        try:
            spell_id = int(spell_id)
        except Exception:
            return []
        if not build or spell_id <= 0:
            return []
        key = (build, spell_id)
        if key in self._spelleffect_by_spell_cache:
            return self._spelleffect_by_spell_cache.get(key) or []
        url = f"https://wago.tools/db2/SpellEffect?build={build}&locale={self.locale}&filter%5BSpellID%5D=exact%3A{spell_id}"
        try:
            r = requests.get(url, timeout=max(30, self.http_timeout), headers={'User-Agent': 'Mozilla/5.0'})
        except Exception:
            self._spelleffect_by_spell_cache[key] = []
            return []
        if r.status_code != 200:
            self._spelleffect_by_spell_cache[key] = []
            return []
        props = self._extract_inertia_props(r.text or '')
        payload = props.get('data')
        data = payload.get('data') if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
        out = data if isinstance(data, list) else []
        self._spelleffect_by_spell_cache[key] = out
        return out

    def _get_spelleffect_row_by_index(self, build, spell_id, effect_index):
        try:
            effect_index = int(effect_index)
        except Exception:
            return {}
        for r in self._fetch_spelleffect_rows_by_spell(build, spell_id):
            try:
                if int(str(r.get('EffectIndex') or 0)) == effect_index:
                    return r
            except Exception:
                continue
        return {}

    def _fetch_spellmisc_by_spellid(self, build, spell_id):
        build = (build or '').strip()
        try:
            spell_id = int(spell_id)
        except Exception:
            return {}
        if not build or spell_id <= 0:
            return {}
        key = (build, spell_id)
        if key in self._spellmisc_by_spell_cache:
            return self._spellmisc_by_spell_cache.get(key) or {}
        url = f"https://wago.tools/db2/SpellMisc?build={build}&locale={self.locale}&filter%5BSpellID%5D=exact%3A{spell_id}"
        try:
            r = requests.get(url, timeout=max(30, self.http_timeout), headers={'User-Agent': 'Mozilla/5.0'})
        except Exception:
            self._spellmisc_by_spell_cache[key] = {}
            return {}
        if r.status_code != 200:
            self._spellmisc_by_spell_cache[key] = {}
            return {}
        props = self._extract_inertia_props(r.text or '')
        payload = props.get('data')
        data = payload.get('data') if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
        row = {}
        if isinstance(data, list) and data:
            row = data[0] if isinstance(data[0], dict) else {}
        self._spellmisc_by_spell_cache[key] = row or {}
        return row or {}

    def _fmt_duration_seconds(self, ms):
        try:
            f = float(ms)
        except Exception:
            return ''
        if abs(f) < 1e-9:
            return '0 sec'
        sec = f / 1000.0
        if abs(sec - int(sec)) < 1e-9:
            return f"{int(sec)} sec"
        return f"{self._fmt_num(sec)} sec"

    def _fetch_spellradius(self, build, radius_id):
        build = (build or '').strip()
        try:
            radius_id = int(radius_id)
        except Exception:
            return {}
        if not build or radius_id <= 0:
            return {}
        key = (build, radius_id)
        if key in self._spellradius_cache:
            return self._spellradius_cache.get(key) or {}
        row = self._fetch_db2_row_by_id_requests('SpellRadius', build, radius_id)
        self._spellradius_cache[key] = row or {}
        return row or {}

    def _fetch_spellpower_by_spellid(self, build, spell_id):
        build = (build or '').strip()
        try:
            spell_id = int(spell_id)
        except Exception:
            return {}
        if not build or spell_id <= 0:
            return {}
        key = (build, spell_id)
        if key in self._spellpower_by_spell_cache:
            return self._spellpower_by_spell_cache.get(key) or {}
        url = f"https://wago.tools/db2/SpellPower?build={build}&locale={self.locale}&filter%5BSpellID%5D=exact%3A{spell_id}"
        try:
            r = requests.get(url, timeout=max(30, self.http_timeout), headers={'User-Agent': 'Mozilla/5.0'})
        except Exception:
            self._spellpower_by_spell_cache[key] = {}
            return {}
        if r.status_code != 200:
            self._spellpower_by_spell_cache[key] = {}
            return {}
        props = self._extract_inertia_props(r.text or '')
        payload = props.get('entries', props.get('data'))
        data = payload.get('data') if isinstance(payload, dict) else payload
        row = {}
        if props.get('currentVersion', build) == build and isinstance(data, list):
            row = next((entry for entry in data if isinstance(entry, dict)
                        and self._to_int(entry.get('SpellID')) == spell_id), {})
        self._spellpower_by_spell_cache[key] = row or {}
        return row or {}

    def _fmt_num(self, v):
        if v is None:
            return ''
        s = str(v).strip()
        if not s:
            return ''
        try:
            f = float(s)
        except Exception:
            return s
        if abs(f - int(f)) < 1e-9:
            return str(int(f))
        out = f"{f:.6f}".rstrip('0').rstrip('.')
        return out

    def _cleanup_tooltip_text(self, s):
        s = str(s or '')
        s = re.sub(r'\$@spellicon\d+', '', s)
        s = re.sub(r'\|c[0-9A-Fa-f]{8}', '', s)
        s = re.sub(r'\|r', '', s, flags=re.I)
        s = re.sub(r'\|C[0-9A-Fa-f]{8}', '', s)
        s = re.sub(r'\|R', '', s)
        s = s.replace('\r\n', '\n').replace('\r', '\n')
        return s

    def _cleanup_unresolved_tooltip_tokens(self, s):
        """Hide unresolved Blizzard tooltip placeholders before report rendering.

        Wago DB2 descriptions can contain tokens such as ``$1299405s1%``.  The
        normal renderer resolves them when the referenced SpellEffect row is
        available; when it is not, keep the report readable instead of exposing
        the raw client-side placeholder syntax.
        """
        s = str(s or '')
        s = re.sub(r'\$@spellicon\d+', '', s, flags=re.I)
        s = re.sub(r'\$@spellname\d+', '技能', s, flags=re.I)
        s = re.sub(r'\$@spelldesc\d+', '技能描述', s, flags=re.I)
        s = re.sub(r'\$\{[^{}]+\}(?:\.\d+)?', 'x', s)
        s = re.sub(r'\$\?[^\[]*\[([^\[\]]*)\]\[([^\[\]]*)\]', lambda m: (m.group(1) or m.group(2) or ''), s)
        s = re.sub(r'\$\?[^\[]*\[([^\[\]]*)\]', lambda m: m.group(1) or '', s)
        s = re.sub(r'\$\d*[swtmdaoUiL]\d*', 'x', s, flags=re.I)
        s = re.sub(r'\$<[^>]+>', 'x', s)
        s = re.sub(r'x\.\d+', 'x', s)
        s = re.sub(r'\s+', ' ', s)
        return s.strip()

    def _cleanup_unresolved_tooltip_tokens_in_html(self, s):
        """Hide unresolved tooltip placeholders after HTML diff markup is inserted.

        Some spell formulas are split by ``<span class='del/ins'>`` tags during
        inline diff rendering, so plain-text cleanup can no longer see the full
        ``${...}`` / ``$s1`` token.  This final pass keeps the report readable by
        degrading still-unresolved client formula syntax without changing the
        surrounding report structure.
        """
        s = str(s or '')
        s = re.sub(r'\$\{(?:(?!\$\{).){0,1200}?\}(?:\.\d+)?', 'x', s, flags=re.S)
        s = re.sub(r'\$\?[^<\[]*?\]\[([^\[\]]*)\]\[([^\[\]]*)\]', lambda m: m.group(1) or m.group(2) or '', s)
        s = re.sub(r'\$\?[^<\[]*?\[([^\[\]]*)\]\[([^\[\]]*)\]', lambda m: m.group(1) or m.group(2) or '', s)
        s = re.sub(r'\$\?[^<\[]*?\[([^\[\]]*)\]', lambda m: m.group(1) or '', s)
        s = re.sub(r'\$\d*[swtmdaoUiL]\d*', 'x', s, flags=re.I)
        s = re.sub(r'\$<[^>]+>', 'x', s)
        s = re.sub(r'\$@(?:spellicon|spellname|spelldesc|spellaura)\d+', 'x', s, flags=re.I)
        s = re.sub(r'x\.\d+', 'x', s)
        return s

    def _strip_conditionals(self, s):
        s = str(s or '')
        pattern2 = re.compile(r'\$\?[a-zA-Z]\d+\[([^\]]*)\]\[([^\]]*)\]')
        pattern1 = re.compile(r'\$\?[a-zA-Z]\d+\[([^\]]*)\]')
        while True:
            m = pattern2.search(s)
            if not m:
                break
            a = (m.group(1) or '').strip()
            b = (m.group(2) or '').strip()
            rep = a if a else b
            s = s[:m.start()] + rep + s[m.end():]
        while True:
            m = pattern1.search(s)
            if not m:
                break
            rep = (m.group(1) or '').strip()
            s = s[:m.start()] + rep + s[m.end():]
        return s

    def _eval_numeric_expr(self, expr):
        expr = str(expr or '').strip()
        if not expr:
            return None
        if len(expr) > 80:
            return None
        if not re.fullmatch(r'[0-9\.\+\-\*/\(\)\s<>=!]+', expr):
            return None
        try:
            return eval(expr, {"__builtins__": {}}, {})
        except Exception:
            return None

    def _replace_numeric_expressions(self, s):
        s = str(s or '')

        def repl_fmt(m):
            inner = m.group(1) or ''
            dec = m.group(2) or ''
            v = self._eval_numeric_expr(inner)
            if v is None:
                return m.group(0)
            try:
                d = int(dec)
            except Exception:
                d = 0
            try:
                f = float(v)
            except Exception:
                return self._fmt_num(v)
            out = f"{f:.{max(0, min(d, 6))}f}"
            out = out.rstrip('0').rstrip('.') if '.' in out else out
            return out

        def repl(m):
            inner = m.group(1) or ''
            v = self._eval_numeric_expr(inner)
            if v is None:
                return m.group(0)
            return self._fmt_num(v)

        s = re.sub(r'\$\{([^}]+)\}\.(\d+)', repl_fmt, s)
        s = re.sub(r'\$\{([^}]+)\}', repl, s)
        return s

    def _strip_conditionals_with_removed(self, s):
        s = str(s or '')
        removed = []

        def repl2(m):
            cond = (m.group(1) or '').strip()
            a = (m.group(2) or '').strip()
            b = (m.group(3) or '').strip()
            cv = self._eval_numeric_expr(cond)
            if cv is None:
                keep = a
                drop = b
            else:
                keep = a if float(cv) != 0 else b
                drop = b if float(cv) != 0 else a
            if drop.strip():
                removed.append(drop.strip())
            return keep

        def repl1(m):
            cond = (m.group(1) or '').strip()
            a = (m.group(2) or '').strip()
            cv = self._eval_numeric_expr(cond)
            keep = a if (cv is None or float(cv) != 0) else ''
            drop = '' if keep else a
            if drop.strip():
                removed.append(drop.strip())
            return keep

        s = re.sub(r'\$\?([^\[\]]+)\[([^\]]*)\]\[([^\]]*)\]', repl2, s)
        s = re.sub(r'\$\?([^\[\]]+)\[([^\]]*)\]', repl1, s)
        return s, removed

    def _build_spell_text_row(self, build, spell_id, locale):
        key = (build, spell_id, locale)
        if key not in self._build_spell_text_cache:
            self._build_spell_text_cache[key] = self._fetch_db2_row_by_id_requests(
                'Spell', build, spell_id, locale_override=locale,
            )
        return self._build_spell_text_cache[key]

    def _fetch_spell_description_zh(self, build, spell_id):
        row = self._build_spell_text_row(build, spell_id, 'zhCN')
        return next((row[field] for field in ('Description_lang', 'AuraDescription_lang')
                     if build_diff.CJK.search(str(row.get(field) or ''))), '')

    def _expand_build_spell_refs(self, build, text, locale, visited=()):
        def substitute(match):
            kind, sid = match[1], int(match[2])
            if sid in visited or len(visited) >= 4:
                return match[0]
            field = {'spelldesc': 'Description_lang', 'spellaura': 'AuraDescription_lang', 'spellname': 'Name_lang'}[kind]
            rep = (self._build_spell_text_row(build, sid, locale).get(field) or '').strip()
            if not rep and locale != 'enUS':
                rep = (self._build_spell_text_row(build, sid, 'enUS').get(field) or '').strip()
            if not rep:
                return match[0]
            rep = re.sub(r'\$([swtmaox]\d+|[duhr](?![A-Za-z0-9_]))', lambda token: f'${sid}{token[1]}', rep, flags=re.I)
            return self._expand_build_spell_refs(build, rep, locale, (*visited, sid))

        return re.sub(r'\$@(spelldesc|spellaura|spellname)(\d+)', substitute, text)

    def _fetch_spellauraoptions_by_spellid(self, build, spell_id):
        key = (build, spell_id)
        if key not in self._spell_aura_options_cache:
            query = urlencode({'build': build, 'locale': self.locale, 'filter[SpellID]': f'exact:{spell_id}'})
            try:
                response = requests.get(f'https://wago.tools/db2/SpellAuraOptions?{query}',
                                        timeout=max(30, self.http_timeout), headers={'User-Agent': 'Mozilla/5.0'})
                response.raise_for_status()
                props = self._extract_inertia_props(response.text)
            except requests.RequestException:
                props = {}
            payload = props.get('entries', props.get('data'))
            rows = payload.get('data') if isinstance(payload, dict) else payload
            matches = [row for row in (rows or []) if isinstance(row, dict) and (
                str(row.get('SpellID')) == str(spell_id) and str(row.get('DifficultyID') or 0) == '0'
            )] if props.get('currentVersion', build) == build else []
            self._spell_aura_options_cache[key] = matches[0] if len(matches) == 1 else {}
        return self._spell_aura_options_cache[key]

    def _build_spell_duration_ms(self, build, spell_id):
        didx = self._fetch_spellmisc_by_spellid(build, spell_id).get('DurationIndex')
        index = build_diff.number(didx)
        if index is None or index <= 0 or not index.is_integer():
            return None
        key = (build, int(index))
        if key not in self._build_duration_cache:
            row = self._fetch_db2_row_by_id('spellduration', build, key[1])
            duration = build_diff.number(row.get('Duration'))
            self._build_duration_cache[key] = duration if duration is not None else build_diff.number(row.get('MaxDuration'))
        return self._build_duration_cache[key]

    def _resolve_build_tooltip_token(self, build, spell_id, code, n, *, chinese, arithmetic=False):
        number = build_diff.number
        clean = build_diff.format_clean_number
        if code in ('u', 'h'):
            key = 'CumulativeAura' if code == 'u' else 'ProcChance'
            result = number(self._fetch_spellauraoptions_by_spellid(build, spell_id).get(key))
            return clean(result) if result is not None else None
        if code == 'd':
            duration = self._build_spell_duration_ms(build, spell_id)
            if duration is not None and duration >= 0:
                return f'{clean(duration / 1000)}' + ('秒' if chinese else ' sec')
            return None
        if code == 'r':
            index = number(self._fetch_spellmisc_by_spellid(build, spell_id).get('RangeIndex'))
            if not index or index < 0 or not index.is_integer():
                return None
            row = self._fetch_db2_row_by_id('SpellRange', build, int(index))
            first, second = (number(row.get(field)) for field in ('RangeMax_0', 'RangeMax_1'))
            distance = first or (second if second is not None else first)
            return clean(distance) if distance is not None else None
        row = self._get_spelleffect_row_by_index(build, spell_id, n - 1)
        if not row:
            return None
        period = number(row.get('EffectAuraPeriod')) or number(row.get('EffectAmplitude'))
        if code in ('x', 't'):
            result = number(row.get('EffectChainTargets')) if code == 'x' else period / 1000 if period else None
            return clean(result) if result is not None else None
        if code in ('o', 's', 'w', 'm'):
            ticks = 1
            if code == 'o':
                duration = self._build_spell_duration_ms(build, spell_id)
                if not duration or duration < 0 or not period or period < 0:
                    return None
                ticks = duration / period
            base = number(row.get('EffectBasePointsF'))
            if base is None:
                base = number(row.get('EffectBasePoints'))
            if base:
                return self._fmt_num(base * ticks) if arithmetic else clean(abs(base) * ticks)
            attack = '攻击强度' if chinese else 'Attack Power'
            spell = '法术强度' if chinese else 'Spell Power'
            for key, unit in (('BonusCoefficientFromAP', attack), ('EffectBonusCoefficient', spell), ('Coefficient', spell)):
                ratio = number(row.get(key))
                if ratio:
                    return f'{build_diff.coefficient(abs(ratio) * ticks)} {unit}'
            return '0' if base == 0 else None
        return self._resolve_tooltip_token(build, spell_id, spell_id, code, n)

    def _resolve_tooltip_token(self, build, base_spell_id, ref_spell_id, code, n):
        try:
            base_spell_id = int(base_spell_id)
            ref_spell_id = int(ref_spell_id)
            n = int(n)
        except Exception:
            return None
        if n <= 0:
            return None
        effect_index = n - 1
        row = self._get_spelleffect_row_by_index(build, ref_spell_id, effect_index)
        if not row and code in ('s', 'w', 'm'):
            best = None
            best_abs = -1.0
            for r in self._fetch_spelleffect_rows_by_spell(build, ref_spell_id):
                bp = r.get('EffectBasePointsF')
                try:
                    f = abs(float(str(bp)))
                except Exception:
                    continue
                if f > best_abs:
                    best_abs = f
                    best = r
            row = best or {}
        if not row:
            return None
        if code in ('s', 'w', 'm'):
            bp = row.get('EffectBasePointsF')
            bp_s = self._fmt_num(bp)
            if bp_s.startswith('-'):
                bp_s = bp_s[1:]
            if bp_s and bp_s not in ('0', '0.0'):
                return bp_s
            ap = self._fmt_num(row.get('BonusCoefficientFromAP'))
            if ap and ap not in ('0', '0.0'):
                return f"{ap}×AP"
            sp = self._fmt_num(row.get('EffectBonusCoefficient'))
            if sp and sp not in ('0', '0.0'):
                return f"{sp}×SP"
            sp2 = self._fmt_num(row.get('Coefficient'))
            if sp2 and sp2 not in ('0', '0.0'):
                return f"{sp2}×SP"
            return bp_s or '0'
        if code == 't':
            v = row.get('EffectAuraPeriod')
            if v is None or v == '' or str(v).strip() in ('0', '0.0'):
                v = row.get('EffectAmplitude')
            vs = self._fmt_num(v)
            if not vs or vs in ('0', '0.0'):
                return None
            try:
                f = float(vs)
            except Exception:
                return vs
            if f > 100:
                f = f / 1000.0
            return self._fmt_num(f)
        if code == 'd':
            misc = self._fetch_spellmisc_by_spellid(build, ref_spell_id)
            didx = misc.get('DurationIndex')
            if didx is None or didx == '' or str(didx).strip() in ('0', '0.0'):
                return None
            try:
                didx = int(str(didx))
            except Exception:
                return None
            drow = self._fetch_db2_row_by_id('spellduration', build, didx)
            ms = drow.get('Duration')
            if ms is None or ms == '':
                ms = drow.get('MaxDuration')
            out = self._fmt_duration_seconds(ms)
            return out or None
        if code == 'a':
            row = self._get_spelleffect_row_by_index(build, ref_spell_id, effect_index)
            ridx = row.get('EffectRadiusIndex_0')
            if ridx is None or ridx == '' or str(ridx).strip() in ('0', '0.0'):
                ridx = row.get('EffectRadiusIndex_1')
            try:
                ridx = int(str(ridx))
            except Exception:
                return None
            rr = self._fetch_spellradius(build, ridx)
            val = rr.get('RadiusMax')
            if val is None or val == '':
                val = rr.get('Radius')
            out = self._fmt_num(val)
            return out or None
        return None

    def _render_spell_text_plain(self, build, spell_id, text, *, readable=False, chinese=False):
        s = (self._expand_build_spell_refs(build, text or '', 'zhCN' if chinese else 'enUS', (spell_id,))
             if readable else self._expand_spell_refs(build, text or ''))
        s = self._cleanup_tooltip_text(s)

        def repl_c(m):
            p = self._fetch_spellpower_by_spellid(build, int(m[1]) if m[1] else spell_id)
            if m[1]:
                cost = build_diff.number(p.get('ManaCost'))
                return self._fmt_num(cost) if cost is not None else ('数值未核实' if chinese else 'unverified value')
            pct = p.get('PowerCostPct')
            try:
                f = float(str(pct))
            except Exception:
                return '0'
            c = -f * 10000.0
            return self._fmt_num(c) or '0'

        s = re.sub(r'\$(\d+)?c(?![a-z0-9_])', repl_c, s, flags=re.I)

        def repl(m):
            ref_sid = m.group(1)
            code = (m.group(2) or '').lower()
            n = m.group(3)
            if not code:
                return m.group(0)
            rsid = int(ref_sid) if ref_sid else int(spell_id)
            rep = self._resolve_tooltip_token(build, spell_id, rsid, code, n)
            return rep if rep is not None else m.group(0)

        if readable:
            # 裸算式与带花括号的算式都先保留符号，独立数值仍取绝对值。
            s = re.sub(r'\${[^{}]*\}|-?\$\d*[swmo]\d+\s*[*/]\s*[+-]?\d+(?:\.\d+)?',
                       lambda m: m[0] if m[0].startswith('${') else '${' + m[0] + '}', s, flags=re.I)

            def replace_readable(match):
                ref = int(match[1]) if match[1] else spell_id
                token = match[2] or match[4]
                arithmetic = s.rfind('${', 0, match.start()) > s.rfind('}', 0, match.start())
                result = self._resolve_build_tooltip_token(
                    build, ref, token.lower(), int(match[3] or 1), chinese=chinese, arithmetic=arithmetic)
                if result is None:
                    return '数值未核实' if chinese else 'unverified value'
                if match[5] and '%' not in result:
                    result += '%'
                if match[6] and not result.endswith(('攻击强度', '法术强度')):
                    result += match[6]
                return result

            s = re.sub(r'\$(\d+)?(?:([swtmaox])(\d+)|([duhr])(?![A-Za-z0-9_]))(%)?(点)?', replace_readable, s, flags=re.I)
            s = re.sub(r'\$@auracaster(?![A-Za-z0-9_])', '施法者' if chinese else 'caster', s, flags=re.I)
            s = re.sub(r'(?<!\$)\?c(?=\d+\[)', '$?c', s, flags=re.I)
        else:
            s = re.sub(r'\$(\d+)?([swtmda])(\d+)', repl, s, flags=re.I)

        def repl_d(m):
            ref_sid = m.group(1)
            rsid = int(ref_sid) if ref_sid else int(spell_id)
            misc = self._fetch_spellmisc_by_spellid(build, rsid)
            didx = misc.get('DurationIndex')
            if didx is None or didx == '' or str(didx).strip() in ('0', '0.0'):
                return m.group(0)
            try:
                didx = int(str(didx))
            except Exception:
                return m.group(0)
            drow = self._fetch_db2_row_by_id('spellduration', build, didx)
            ms = drow.get('Duration')
            if ms is None or ms == '':
                ms = drow.get('MaxDuration')
            out = self._fmt_duration_seconds(ms)
            return out or m.group(0)

        s = re.sub(r'\$(\d+)?d\b', repl_d, s, flags=re.I)

        def repl_big_l(m):
            return (m.group(1) or '').strip()

        s = re.sub(r'\$L\w+:([^;\]]*);', repl_big_l, s)
        s = re.sub(r'\$L:([^;\]\s]+);?', repl_big_l, s)

        def repl_l(m):
            body = (m.group(1) or '').strip()
            if ':' in body:
                body = body.split(':')[-1].strip()
            return body

        s = re.sub(r'\$l\w+:([^;\]]*);', repl_l, s)
        s = re.sub(r'\$l:([^;\]\s]+);?', repl_l, s)
        if readable:
            s = re.sub(r'-\${([^{}]+)\}', r'${-(\1)}', s)
        s = self._replace_numeric_expressions(s)
        s, removed = self._strip_conditionals_with_removed(s)
        if readable:
            residue = re.compile(r'\$\?c\d+\[', re.I)
            s = residue.sub('', s)
            removed = [residue.sub('', text) for text in removed]
        s = self._cleanup_unresolved_tooltip_tokens(s)
        if readable:
            s = build_diff.mark_unknown_points(s)
        removed = [self._cleanup_unresolved_tooltip_tokens(x) for x in (removed or []) if str(x or '').strip()]
        s = re.sub(r'\s+', ' ', s).strip()
        removed = [re.sub(r'\s+', ' ', x).strip() for x in (removed or []) if str(x or '').strip()]
        return s, removed

    def _render_spell_text_html(self, build, spell_id, text):
        plain, removed = self._render_spell_text_plain(build, spell_id, text)
        out = html.escape(plain or '')
        if removed:
            removed_text = " ".join([f"<span class='del'>已移除：{html.escape(x)}</span>" for x in removed if x])
            if removed_text:
                out = (out + " " + removed_text).strip()
        return out

    def _tokenize_for_diff(self, s):
        s = str(s or '')
        return [x for x in re.findall(r'[A-Za-z0-9_\.%×]+|\s+|.', s) if x]

    def _inline_diff_html(self, before, after):
        before = str(before or '')
        after = str(after or '')
        b = self._tokenize_for_diff(before)
        a = self._tokenize_for_diff(after)
        sm = __import__('difflib').SequenceMatcher(a=b, b=a, autojunk=False)
        ops = sm.get_opcodes()

        groups = []
        cur = None

        def flush():
            nonlocal cur
            if cur:
                groups.append(cur)
            cur = None

        for tag, i1, i2, j1, j2 in ops:
            btxt = ''.join(b[i1:i2])
            atxt = ''.join(a[j1:j2])
            if tag == 'equal':
                if cur and btxt.strip() == '' and atxt.strip() == '' and len(btxt) <= 2 and len(atxt) <= 2:
                    cur['del'] += btxt
                    cur['ins'] += atxt
                    continue
                flush()
                groups.append({'tag': 'equal', 'text': atxt})
                continue

            if not cur:
                cur = {'tag': 'change', 'del': '', 'ins': ''}
            if tag in ('delete', 'replace'):
                cur['del'] += btxt
            if tag in ('insert', 'replace'):
                cur['ins'] += atxt

        flush()

        out = []
        for g in groups:
            if g.get('tag') == 'equal':
                out.append(html.escape(g.get('text') or ''))
                continue
            d = g.get('del') or ''
            i = g.get('ins') or ''
            if d and i:
                out.append(f"<span class='del'>{html.escape(d)}</span>")
                if d and i and (not d[-1].isspace()) and (not i[0].isspace()):
                    out.append(' ')
                out.append(f"<span class='ins'>{html.escape(i)}</span>")
            elif d:
                out.append(f"<span class='del'>{html.escape(d)}</span>")
            else:
                out.append(f"<span class='ins'>{html.escape(i)}</span>")
        return ''.join(out).replace('\\n', ' ')

    def _report_change_tone(self, field, before, after):
        """按玩家可感知的方向粗分字段变化；无法可靠判断时只标记为机制调整。"""
        field = str(field or '').strip()
        before_text = '' if before is None else str(before).strip()
        after_text = '' if after is None else str(after).strip()
        if not before_text and after_text:
            return 'mechanic', '新增', ''
        if before_text and not after_text:
            return 'mechanic', '移除', ''

        def number(value):
            text = str(value or '').strip().replace(',', '')
            if text.endswith('%'):
                text = text[:-1].strip()
            try:
                return float(text)
            except Exception:
                return None

        old_value = number(before_text)
        new_value = number(after_text)
        if old_value is None or new_value is None or abs(new_value - old_value) < 1e-12:
            return 'mechanic', '调整', ''

        positive_fields = {
            'EffectBasePointsF', 'EffectBasePoints', 'EffectBonusCoefficient',
            'BonusCoefficientFromAP', 'Coefficient', 'PvpMultiplier', 'ProcChance',
            'ProcCharges', 'MaxTargets', 'Radius', 'RadiusMax', 'MinDuration',
        }
        inverse_fields = {
            'RecoveryTime', 'CategoryRecoveryTime', 'StartRecoveryTime',
            'ChargeRecoveryTime', 'CastingTime', 'BaseManaCost', 'PowerCostPct',
        }
        delta = new_value - old_value
        if field in positive_fields:
            tone = 'buff' if delta > 0 else 'nerf'
        elif field in inverse_fields:
            tone = 'nerf' if delta > 0 else 'buff'
        else:
            tone = 'mechanic'

        delta_label = ''
        if abs(old_value) > 1e-12:
            percent = delta / abs(old_value) * 100.0
            if abs(percent) >= 0.05:
                digits = 0 if abs(percent) >= 10 or abs(percent - round(percent)) < 0.05 else 1
                delta_label = f"{percent:+.{digits}f}%"
        if tone == 'buff':
            return tone, '增强', delta_label
        if tone == 'nerf':
            return tone, '削弱', delta_label
        return tone, '数值调整', delta_label

    def _report_impact_dimension(self, table_key, field):
        field = str(field or '').strip()
        table_key = str(table_key or '').strip().lower()
        field_labels = {
            'EffectBasePointsF': '基础效果数值',
            'EffectBasePoints': '基础效果数值',
            'EffectBonusCoefficient': '法术强度收益',
            'BonusCoefficientFromAP': '攻击强度收益',
            'Coefficient': '技能效果系数',
            'PvpMultiplier': 'PvP 强度',
            'EffectAuraPeriod': '光环触发周期',
            'EffectAmplitude': '周期效果间隔',
            'RecoveryTime': '技能冷却节奏',
            'CategoryRecoveryTime': '同类技能冷却节奏',
            'StartRecoveryTime': '公共冷却节奏',
            'ChargeRecoveryTime': '充能恢复节奏',
            'CastingTime': '施法节奏',
            'ProcChance': '触发几率',
            'ProcCharges': '触发次数',
            'AuraInterruptFlags_0': '效果中断条件',
            'AuraInterruptFlags_1': '效果中断条件',
            'ChannelInterruptFlags_0': '引导中断条件',
            'ChannelInterruptFlags_1': '引导中断条件',
            'InterruptFlags': '打断规则',
            'Description_lang': '技能说明与机制',
            'AuraDescription_lang': '光环说明与机制',
            'Name_lang': '技能名称',
            'MaxScalingLevel': '等级缩放范围',
            'MinScalingLevel': '等级缩放范围',
            'ScalesFromItemLevel': '物品等级缩放',
            'RangeIndex': '施法距离',
            'DurationIndex': '持续时间',
            'PvPDurationIndex': 'PvP 持续时间',
            'CastingTimeIndex': '施法时间',
        }
        if field in field_labels:
            return field_labels[field]
        table_labels = {
            'spelleffect': '技能效果',
            'spell': '技能说明与机制',
            'spelldescription': '技能说明与机制',
            'spellcooldowns': '冷却节奏',
            'spellpower': '资源消耗',
            'spellcastingtimes': '施法节奏',
            'spellinterrupts': '中断条件',
            'spellduration': '持续时间',
            'spellradius': '作用范围',
            'spellranges': '施法距离',
            'spellrange': '施法距离',
            'spelltargetrestrictions': '目标限制',
            'specializationspells': '专精归属',
            'traitdefinition': '天赋定义',
            'traitnodeentry': '天赋节点',
            'traitnode': '天赋节点',
        }
        return table_labels.get(table_key) or '技能机制'

    def _report_spell_tone(self, diffs_by_table):
        tones = set()
        for _table_key, items in (diffs_by_table or {}).items():
            for item in items or []:
                for field_diff in item.get('fields') or []:
                    tone, _label, _delta = self._report_change_tone(
                        field_diff.get('field'), field_diff.get('before'), field_diff.get('after')
                    )
                    tones.add(tone)
        if 'buff' in tones and 'nerf' in tones:
            return 'mixed'
        if 'buff' in tones:
            return 'buff'
        if 'nerf' in tones:
            return 'nerf'
        return 'mechanic'

    def _report_spell_icon_url(self, icon_name):
        from botend.templatetags.wow_tags import wow_icon_oss_url
        return wow_icon_oss_url(icon_name)

    def _write_empty_html_report(self, branch, server_title, from_build, to_build, display_from_build='', display_to_build='', message=''):
        rel_path = f"portal/reports/wow_skill_diff_{branch}_{self.locale}_{to_build.replace('.', '_')}_empty.html"
        base_dir = str(getattr(settings, 'BASE_DIR', '') or '')
        static_dir = os.path.join(base_dir, 'static') if base_dir else os.path.join(os.getcwd(), 'static')
        full_path = os.path.join(static_dir, rel_path)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        title_from = display_from_build or from_build
        title_to = display_to_build or to_build
        title = f"{server_title} 职业技能变更报告：{title_from} → {title_to}"
        html_text = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{html.escape(title)}</title>
<style>
body{{font-family:ui-sans-serif,system-ui,Segoe UI,Arial;margin:0;padding:16px;line-height:1.55;background:#f1f5f9;color:#0f172a}}
.card{{max-width:1200px;margin:0 auto;background:#fff;border:1px solid rgba(148,163,184,.35);border-radius:14px;padding:18px}}
.meta{{color:#475569;font-size:12px;margin-top:6px;display:flex;flex-wrap:wrap;gap:10px}}
.empty{{margin-top:16px;border:1px solid #c7d2fe;background:#eef2ff;color:#3730a3;border-radius:12px;padding:14px}}
</style>
</head>
<body>
<div class="card">
<h1 style="margin:0;font-size:18px">{html.escape(title)}</h1>
<div class="meta"><span>技能数：0</span><span>职业数：0</span><span>语言：{html.escape(self.locale)}</span></div>
<div class="empty">{html.escape(message or '指定版本区间未发现可归属到职业/专精的技能变更。')}</div>
</div>
</body>
</html>
"""
        try:
            with open(full_path, "w", encoding="utf-8") as f:
                f.write(html_text)
        except Exception:
            return {}
        return {'path': rel_path, 'class_count': 0}

    def _build_terms(self, build, texts):
        """仅提取待译句中的技能名，存在同名歧义时不指定译法。"""
        words = set()
        for text in texts:
            tokens = re.findall(r"[A-Za-z][A-Za-z'-]*", text)
            for i in range(len(tokens)):
                for n in range(1, min(6, len(tokens) - i) + 1):
                    words.add(' '.join(tokens[i:i+n]))
        if not words:
            return {}
        try:
            table = 'Spell' if self._spellname_merged_into_spell(build) else 'SpellName'
            names = {r['ID']: r['Name_lang'] for r in self._iter_db2_csv_rows(table, build, locale='enUS')
                     if r.get('Name_lang') in words and r['Name_lang'][:1].isupper()}
            translations = defaultdict(set)
            if names:
                for row in self._iter_db2_csv_rows(table, build, locale='zhCN'):
                    if row['ID'] in names and build_diff.CJK.search(row.get('Name_lang') or ''):
                        translations[names[row['ID']]].add(row['Name_lang'])
            return {k: next(iter(v)) for k, v in translations.items() if len(v) == 1}
        except WagoDiffUnavailable as exc:
            logger.warning('目标构建术语表读取失败 %s', exc)
            return {}

    def _resolve_misc_fields(self, changes, old_build, new_build):
        lookups = {
            'CastingTimeIndex': ('CastingTime', 'SpellCastTimes', 'Base'),
            'RangeIndex': ('Range', 'SpellRange', 'RangeMax_0'),
            'DurationIndex': ('Duration', 'SpellDuration', 'Duration'),
        }
        cache = {}
        for entry in changes.values():
            for row in entry['diffs'].get('spellmisc', ()):
                for field in list(row['fields']):
                    if field['field'] not in lookups:
                        continue
                    key, table, column = lookups[field['field']]
                    derived = {'field': key, 'derived': True, 'reverted_push': field.get('reverted_push', 0)}
                    for side, build in (('before', old_build), ('after', new_build)):
                        raw = field.get(side)
                        if raw in (None, ''):
                            derived[side] = ''
                            continue
                        index = build_diff.number(raw)
                        if index is None or index < 0 or not index.is_integer():
                            break
                        if not index:
                            derived[side] = '0'
                            continue
                        identity = table, build, int(index)
                        if identity not in cache:
                            cache[identity] = self._fetch_db2_row_by_id(*identity)
                        data = cache[identity] or {}
                        value = build_diff.number(data.get(column))
                        if key == 'Range' and not value:
                            value = build_diff.number(data.get('RangeMax_1')) or value
                        if value is None:
                            break
                        derived[side] = self._fmt_num(value)
                    else:
                        if derived['before'] != derived['after']:
                            row['fields'].append(derived)

    def _write_build_diff_html(self, full_path, branch, from_build, to_build, display_from_build, display_to_build,
                               spec_meta, spell_to_specs, spec_to_class, spell_changes, names, allow_ai_translate):
        ids = sorted(spell_changes)
        metadata = database_spell_metadata(ids, branch, to_build)

        def spell_source(sid):
            zh_before = self._fetch_spell_description_zh(from_build, sid)
            zh_after = self._fetch_spell_description_zh(to_build, sid)
            zh_row = self._build_spell_text_row(to_build, sid, 'zhCN')
            rows = [self._build_spell_text_row(build, sid, 'enUS') for build in (from_build, to_build)]
            localized = [self._build_spell_text_row(build, sid, 'zhCN') for build in (from_build, to_build)]
            descriptions = [(row.get('Description_lang') or row.get('AuraDescription_lang') or '') for row in rows]
            fields = {diff['field']: diff for table in ('spell', 'spelldescription')
                      for item in spell_changes[sid]['diffs'].get(table, ()) for diff in item['fields']}
            raw = fields.get('Description_lang') or fields.get('AuraDescription_lang') or {}
            if self.locale == 'enUS':
                descriptions = [value or raw.get(side) or '' for value, side in zip(descriptions, ('before', 'after'))]
            en_before, en_after = ('' if build_diff.CJK.search(value) else value for value in descriptions)
            before, after = (
                official or english or row.get('Description_lang') or row.get('AuraDescription_lang') or raw.get(side) or ''
                for official, english, row, side in zip((zh_before, zh_after), (en_before, en_after),
                                                        localized, ('before', 'after'))
            )
            english = (rows[1].get('Name_lang') or rows[0].get('Name_lang') or names.get(sid) or '')
            if not english:
                english = self._fetch_db2_row_by_id_requests('SpellName', to_build, sid, locale_override='enUS').get('Name_lang') or ''
            name = zh_row.get('Name_lang') or localized[0].get('Name_lang') or ''
            if not build_diff.CJK.search(name) and not build_diff.tier_set(english):
                candidate = metadata[sid].get('name') or ''
                if not build_diff.CJK.search(candidate) and 'Name_lang' not in zh_row:
                    candidate = self._fetch_db2_row_by_id_requests('SpellName', to_build, sid, locale_override='zhCN').get('Name_lang') or candidate
                name = candidate if build_diff.CJK.search(candidate) else name
            return {
                'name': name or english, 'english': english,
                'icon': self._report_spell_icon_url(metadata[sid].get('icon') or ''),
                'classes': self._spell_class_ids(sid, spell_to_specs, spec_to_class, to_build),
                'descriptions': (en_before, en_after, zh_before, zh_after),
                'tooltip': (before, after, bool(zh_before), bool(zh_after)),
            }

        with ThreadPoolExecutor(max_workers=8) as executor:
            sources = dict(zip(ids, executor.map(spell_source, ids)))

        self._resolve_misc_fields(spell_changes, from_build, to_build)

        def render_text(sid, before, after, old_zh, new_zh):
            return tuple(self._render_spell_text_plain(build, sid, desc, readable=True, chinese=chinese)[0]
                         for build, desc, chinese in ((from_build, before, old_zh), (to_build, after, new_zh)))

        document, counts = build_diff.present_report(
            spell_changes=spell_changes, spell_sources=sources, spell_to_specs=spell_to_specs,
            spec_to_class=spec_to_class, spec_meta=spec_meta, branch=branch,
            version_from=display_from_build or from_build, version_to=display_to_build or to_build,
            render_text=render_text, allow_ai_translate=allow_ai_translate,
            term_lookup=lambda texts: self._build_terms(to_build, texts),
        )
        fd, temporary = tempfile.mkstemp(dir=os.path.dirname(full_path), prefix='.build-report-')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                stream.write(document)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, 0o644)
            os.replace(temporary, full_path)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return counts

    def _write_html_report(self, branch, server_title, from_build, to_build, display_from_build, display_to_build, class_names, spec_meta, spell_to_specs, spec_to_class, spell_changes, wowhead_url='', data_build='', effect_record_ids=False, report_key='', assess_tone=True, source_uncertainty_note='', source_build_label='', stage_for_publication=False, source_names_override=None, report_mode='', allow_ai_translate=True):
        data_build = (data_build or '').strip() or to_build
        slug = re.sub(r'[^A-Za-z0-9_-]', '_', report_key) if report_key else to_build.replace('.', '_')
        rel_path = f"portal/reports/wow_skill_diff_{branch}_{self.locale}_{slug}.html"
        base_dir = str(getattr(settings, 'BASE_DIR', '') or '')
        static_dir = os.path.join(base_dir, 'static') if base_dir else os.path.join(os.getcwd(), 'static')
        full_path = (self._hotfix_report_private_path() if stage_for_publication
                     else os.path.join(static_dir, rel_path))
        os.makedirs(os.path.dirname(full_path), exist_ok=True)

        if report_mode == 'build_diff':
            counts = self._write_build_diff_html(
                full_path, branch, from_build, to_build, display_from_build, display_to_build,
                spec_meta, spell_to_specs, spec_to_class, self._repair_utf8_mojibake_obj(spell_changes),
                source_names_override or {}, allow_ai_translate,
            )
            return {'path': rel_path, **counts}

        name_cache = {}
        spell_changes = self._repair_utf8_mojibake_obj(spell_changes or {})
        spell_ids = sorted(set(int(x) for x in spell_changes.keys()))
        snapshot_rows = list(
            WowSpellSnapshot.objects.filter(branch=branch, locale=self.locale, spell_id__in=spell_ids)
            .values('spell_id', 'name', 'name_zh', 'description', 'aura_description', 'icon')
        )
        snap_names = {
            int(r['spell_id']): (r.get('name') or '')
            for r in snapshot_rows
            if (r.get('name') or '').strip()
        }
        spell_context = {
            int(r['spell_id']): {
                'description': (r.get('description') or r.get('aura_description') or '').strip(),
                'icon': (r.get('icon') or '').strip(),
            }
            for r in snapshot_rows
        }
        names_and_icons = database_spell_metadata(
            spell_ids, branch, data_build,
            **({'allow_compatible_name': True} if source_names_override is not None else {}),
        )
        for sid, metadata in names_and_icons.items():
            context = spell_context.setdefault(sid, {})
            if metadata.get('icon'):
                context['icon'] = metadata['icon']
        name_cache.update(snap_names)
        if source_names_override is not None:
            for sid, metadata in names_and_icons.items():
                name = self._clean_external_text(metadata.get('name') or '')
                if name:
                    name_cache[sid] = name
        if source_names_override is not None:
            name_cache.update(source_names_override)
        else:
            missing = [sid for sid in spell_ids if not (name_cache.get(sid) or '').strip()]
            if missing:
                fetched = self._repair_utf8_mojibake_obj(self._fetch_spell_names_concurrent(data_build, missing))
                name_cache.update(fetched)
        name_cache = self._repair_utf8_mojibake_obj(name_cache)
        if source_names_override is not None:
            # Snapshot Chinese names are labels only; don't fetch unrelated
            # Wago/Wowhead names or update snapshots during manual backfill.
            zh_name_cache = {int(r['spell_id']): r['name_zh'] for r in snapshot_rows
                             if r.get('name_zh') and int(r['spell_id']) not in source_names_override}
        else:
            zh_name_cache = self._ensure_spell_names_zh(branch, data_build, spell_ids)
        zh_name_cache = self._repair_utf8_mojibake_obj(zh_name_cache)
        zh_class_names = self._repair_utf8_mojibake_obj(self._load_chr_classes(data_build, locale_override=self.name_locale))
        zh_spec_meta = self._repair_utf8_mojibake_obj(self._load_chr_specialization_meta(data_build, locale_override=self.name_locale))
        display_class_names = dict(class_names or {})
        for cid, nm in (zh_class_names or {}).items():
            nm = self._clean_external_text(nm)
            if nm:
                display_class_names[int(cid)] = nm
        display_class_names = {int(cid): self._clean_external_text(nm) for cid, nm in (display_class_names or {}).items()}
        display_spec_meta = {}
        for sid, meta in (spec_meta or {}).items():
            zh_name = self._clean_external_text(((zh_spec_meta or {}).get(sid) or {}).get('name'))
            m = self._repair_utf8_mojibake_obj(dict(meta or {}))
            if zh_name:
                m['name'] = zh_name
            elif m.get('name'):
                m['name'] = self._clean_external_text(m.get('name'))
            display_spec_meta[sid] = m

        if report_mode == 'hotfix':
            sources = {
                sid: {
                    'name': zh_name_cache.get(sid) or name_cache.get(sid) or '',
                    'english': source_names_override.get(sid) or name_cache.get(sid) or '',
                    'classes': {spec_to_class[spec] for spec in spell_to_specs[sid]},
                    'icon': self._report_spell_icon_url(spell_context.get(sid, {}).get('icon') or ''),
                    'descriptions': (),
                }
                for sid in spell_ids
            }
            document, counts = build_diff.present_report(
                spell_changes=spell_changes, spell_sources=sources, spell_to_specs=spell_to_specs,
                spec_to_class=spec_to_class, spec_meta=display_spec_meta, branch=branch,
                version_from=display_from_build, version_to=display_to_build,
                hotfix_title=server_title, source_note=source_uncertainty_note,
            )
            with open(full_path, 'w', encoding='utf-8') as report_file:
                report_file.write(document)
            return {'path': rel_path, 'staging_path': full_path if stage_for_publication else '', **counts}

        class_to_spec_to_spells = {}
        for spell_id in spell_changes.keys():
            specs = spell_to_specs.get(spell_id) or set()
            if specs:
                for spec_id in specs:
                    meta = (spec_meta or {}).get(spec_id) or {}
                    cid = int(meta.get('class_id') or 0)
                    if cid <= 0:
                        continue
                    class_to_spec_to_spells.setdefault(cid, {}).setdefault(spec_id, set()).add(spell_id)
            else:
                for cid in self._spell_class_ids(spell_id, spell_to_specs, spec_to_class, data_build):
                    class_to_spec_to_spells.setdefault(cid, {}).setdefault(0, set()).add(spell_id)

        class_count = len(class_to_spec_to_spells)
        class_spell_counts = {}
        class_spec_counts = {}
        changed_table_counts = {}
        for cid, spec_map in (class_to_spec_to_spells or {}).items():
            class_spells = set()
            spec_total = 0
            for _spec_id, sids in (spec_map or {}).items():
                spell_set = set(sids or [])
                if spell_set:
                    spec_total += 1
                    class_spells.update(spell_set)
            class_spell_counts[cid] = len(class_spells)
            class_spec_counts[cid] = spec_total
        for entry in (spell_changes or {}).values():
            for tkey in ((entry or {}).get('diffs') or {}).keys():
                changed_table_counts[tkey] = int(changed_table_counts.get(tkey) or 0) + 1

        spell_tones = {
            int(spell_id): self._report_spell_tone((entry or {}).get('diffs') or {}) if assess_tone else 'mechanic'
            for spell_id, entry in (spell_changes or {}).items()
        }
        tone_counts = {
            tone: sum(1 for value in spell_tones.values() if value == tone)
            for tone in ('buff', 'nerf', 'mixed', 'mechanic')
        }

        parts = []
        parts.append('<!DOCTYPE html>')
        parts.append('<html lang="zh-CN">')
        parts.append('<head>')
        parts.append('<meta charset="UTF-8">')
        parts.append('<meta name="viewport" content="width=device-width, initial-scale=1.0">')
        title_from = display_from_build or from_build
        title_to = display_to_build or to_build
        parts.append(f"<title>{html.escape(server_title)} 职业技能变更报告：{html.escape(title_from)} → {html.escape(title_to)}</title>")
        parts.append('<style>')
        parts.append('.skill-report-page{font-family:ui-sans-serif,system-ui,-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;margin:0;padding:16px;line-height:1.6;background:#f1f3f7;color:#172033}')
        parts.append('.skill-report{--ink:#172033;--muted:#667085;--line:#dfe3ea;--surface:#fff;--soft:#f7f8fa;--accent:#5b4fc4;--buff:#087f5b;--buff-bg:#e8f7f1;--nerf:#b42318;--nerf-bg:#fff0ee;--mechanic:#9a6700;--mechanic-bg:#fff7dc;max-width:1280px;margin:0 auto;background:var(--surface);border:1px solid var(--line);border-radius:16px;padding:24px;box-shadow:0 16px 42px rgba(28,36,52,.08);color:var(--ink)}')
        parts.append('.skill-report *{box-sizing:border-box}.skill-report a{color:#5145b7}.skill-report a:focus-visible,.skill-report button:focus-visible,.skill-report input:focus-visible,.skill-report summary:focus-visible{outline:3px solid rgba(91,79,196,.28);outline-offset:2px}')
        parts.append('.report-hero{display:flex;justify-content:space-between;gap:18px;align-items:flex-start;border-bottom:1px solid var(--line);padding-bottom:16px;margin-bottom:16px}.report-hero h1{margin:0;font-size:24px;line-height:1.3;letter-spacing:-.02em;text-wrap:balance}.meta{color:var(--muted);font-size:12px;margin-top:7px;display:flex;flex-wrap:wrap;gap:8px 14px}')
        parts.append('.summary{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:10px;margin:16px 0}.metric{border:1px solid var(--line);background:var(--soft);border-radius:12px;padding:12px 14px}.metric span{display:block;color:var(--muted);font-size:12px}.metric strong{display:block;font-size:20px;line-height:1.2;margin-top:4px;font-variant-numeric:tabular-nums}')
        parts.append('.impact-overview{border:1px solid var(--line);border-radius:14px;background:var(--soft);padding:13px 14px;margin:14px 0}.impact-overview-head{display:flex;justify-content:space-between;align-items:baseline;gap:12px;margin-bottom:10px}.impact-overview-title{font-size:14px;font-weight:850}.impact-note{color:var(--muted);font-size:12px;line-height:1.55}.tone-tabs{display:flex;flex-wrap:wrap;gap:8px}.tone-tab{min-height:40px;border:1px solid var(--line);border-radius:10px;background:var(--surface);color:#475467;padding:7px 11px;font-size:13px;font-weight:750;cursor:pointer}.tone-tab:hover{border-color:#b8b0ed;color:#4539a8}.tone-tab[aria-pressed="true"]{border-color:var(--accent);background:#efedff;color:#4539a8}.tone-tab .tab-count{font-variant-numeric:tabular-nums;margin-left:5px;opacity:.76}')
        parts.append('.controls{position:sticky;top:8px;z-index:5;margin:14px 0;padding:9px;background:rgba(255,255,255,.96);backdrop-filter:blur(10px);border:1px solid var(--line);border-radius:12px;display:flex;gap:10px;align-items:center;box-shadow:0 8px 24px rgba(28,36,52,.06)}.controls input{width:100%;min-height:42px;border:1px solid #c9ced8;border-radius:9px;padding:9px 12px;font-size:14px;color:var(--ink);background:var(--surface)}.controls input::placeholder{color:#667085}.controls .count{white-space:nowrap;color:var(--muted);font-size:12px}.filter-empty{padding:36px 16px;text-align:center;color:var(--muted);border:1px dashed #c9ced8;border-radius:12px;background:var(--soft)}')
        parts.append('.toc{margin-top:14px;padding:14px;background:var(--soft);border:1px solid var(--line);border-radius:14px;display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:8px}.toc-title{grid-column:1/-1;font-weight:850;margin-bottom:2px}.toc a{text-decoration:none}.toc a:hover{text-decoration:underline}.toc-item{padding:9px 11px;border:1px solid var(--line);border-radius:10px;background:var(--surface)}.toc-spec{display:inline-block;margin:4px 8px 0 0;font-size:12px;color:var(--muted)}')
        parts.append('.skill-report h2{margin:0;font-size:21px;letter-spacing:-.015em}.class-section{margin-top:24px;scroll-margin-top:80px}.class-head{display:flex;justify-content:space-between;gap:12px;align-items:baseline;padding-bottom:9px;border-bottom:2px solid #cbc6f2}.skill-report h3{margin:18px 0 9px;font-size:15px;color:#344054}.spec-section{margin-top:10px;padding-top:2px}')
        parts.append('.spell{margin-top:12px;padding:16px 17px;background:var(--surface);border:1px solid var(--line);border-radius:12px;box-shadow:0 2px 8px rgba(28,36,52,.035)}.spell[data-tone="buff"]{border-color:rgba(8,127,91,.38)}.spell[data-tone="nerf"]{border-color:rgba(180,35,24,.36)}.spell[data-tone="mixed"]{border-color:rgba(121,80,178,.38)}.spell[data-tone="mechanic"]{border-color:rgba(154,103,0,.34)}')
        parts.append('.spell-head{display:flex;gap:12px;align-items:flex-start}.spell-icon,.spell-icon-fallback{width:44px;height:44px;border-radius:9px;flex:0 0 auto;border:1px solid rgba(23,32,51,.15);background:#eef0f4}.spell-icon{object-fit:cover}.spell-icon-fallback{display:grid;place-items:center;color:#667085;font-weight:850;font-size:15px}.spell-head-main{min-width:0;flex:1}.spell-title-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.spell-title{font-size:16px;font-weight:850;color:var(--ink)}.spell-id{color:var(--muted);font-size:12px;font-weight:650}.spell-desc{margin-top:8px;max-width:75ch;color:#475467;font-size:13px;line-height:1.7;text-wrap:pretty}.tone-badge,.delta-badge{display:inline-flex;align-items:center;border-radius:999px;padding:2px 8px;font-size:12px;font-weight:800;white-space:nowrap}.tone-badge.buff,.delta-badge.buff{color:var(--buff);background:var(--buff-bg)}.tone-badge.nerf,.delta-badge.nerf{color:var(--nerf);background:var(--nerf-bg)}.tone-badge.mixed{color:#6941c6;background:#f4f0ff}.tone-badge.mechanic,.delta-badge.mechanic{color:var(--mechanic);background:var(--mechanic-bg)}')
        parts.append('.impact-block{margin-top:13px}.impact-block-title{font-size:12px;font-weight:850;color:#344054;margin-bottom:7px}.impact-list{display:flex;flex-direction:column;gap:6px}.impact-row{display:grid;grid-template-columns:minmax(150px,1fr) auto;gap:14px;align-items:center;padding:9px 11px;border-radius:9px;background:var(--soft);border:1px solid #e7e9ee}.impact-label{font-size:13px;font-weight:780;color:#344054}.impact-evidence{display:block;color:var(--muted);font-size:11px;margin-top:1px}.value-flow{display:flex;align-items:center;justify-content:flex-end;gap:7px;font-size:13px;font-variant-numeric:tabular-nums}.old-value{color:#8a3029;text-decoration:line-through}.new-value{color:#067647;font-weight:800}.change-arrow{color:#98a2b3}')
        parts.append('.fact-values{display:block;line-height:1.65;text-align:right;font-size:12px;font-variant-numeric:tabular-nums}.impact-assessment{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin-top:12px;padding:9px 11px;border:1px solid var(--line);border-radius:9px;background:var(--soft);font-size:12px}.impact-assessment strong{color:var(--ink)}')
        parts.append('.tech-details{margin-top:12px;border-top:1px solid var(--line);padding-top:9px}.tech-details summary{cursor:pointer;color:var(--muted);font-size:12px;font-weight:750;min-height:32px;display:flex;align-items:center}.tech-details[open] summary{color:#344054}.line{margin-top:7px;color:#475467;font-size:12px;padding:8px 10px;border-radius:8px;background:var(--soft);overflow-wrap:anywhere}.hash{color:#5145b7;font-weight:800;margin-right:4px}.k{color:#344054;font-weight:800}.ins{color:#067647;font-weight:800}.del{color:#b42318;font-weight:750;text-decoration:line-through}.subtle{color:var(--muted);font-size:12px;font-weight:500}.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}.hidden{display:none!important}')
        parts.append('.portal-theme-dark .skill-report{--ink:#f4f1ed;--muted:#b8afa6;--line:rgba(154,141,128,.42);--surface:#302b26;--soft:#27231f;--accent:#b6adff;--buff:#77d9b6;--buff-bg:rgba(31,123,91,.24);--nerf:#ff9b94;--nerf-bg:rgba(180,53,44,.22);--mechanic:#f4cc72;--mechanic-bg:rgba(154,103,0,.24);box-shadow:none}.portal-theme-dark .skill-report .impact-row,.portal-theme-dark .skill-report .line{border-color:var(--line)}.portal-theme-dark .skill-report .impact-label,.portal-theme-dark .skill-report h3,.portal-theme-dark .skill-report .tech-details[open] summary{color:var(--ink)}.portal-theme-dark .skill-report .old-value{color:#ffaaa3}.portal-theme-dark .skill-report .new-value{color:#83dfbf}.portal-theme-dark .skill-report .tone-tab[aria-pressed="true"]{background:rgba(91,79,196,.25);color:#d8d3ff}.portal-theme-dark .skill-report .controls{background:rgba(48,43,38,.96)}')
        parts.append('@media(max-width:720px){.skill-report-page{padding:8px}.skill-report{padding:14px;border-radius:12px}.report-hero{display:block}.impact-overview-head{display:block}.impact-note{margin-top:4px}.controls{top:6px;align-items:stretch}.controls .count{display:none}.tone-tab{min-height:44px}.impact-row{grid-template-columns:1fr;gap:6px}.value-flow{justify-content:flex-start;flex-wrap:wrap}.spell{padding:14px 12px}.spell-head{gap:10px}.spell-icon,.spell-icon-fallback{width:40px;height:40px}.class-head{display:block}.class-head .subtle{display:block;margin-top:3px}}@media(prefers-reduced-motion:reduce){.skill-report *{scroll-behavior:auto!important;transition:none!important}}')
        parts.append('</style>')
        parts.append('</head>')
        parts.append('<body class="skill-report-page">')
        parts.append('<main class="skill-report">')
        parts.append('<div class="report-hero">')
        parts.append(f"<div><h1>{html.escape(server_title)} 职业技能变更报告：{html.escape(title_from)} → {html.escape(title_to)}</h1>")
        if source_build_label:
            parts.append(f"<div class='meta'><span>语言：{html.escape(self.locale)}</span><span>热修来源 build：{html.escape(source_build_label)}</span><span>DB2 名称/图标参考 build：{html.escape(data_build)}</span></div></div>")
        else:
            parts.append(f"<div class='meta'><span>语言：{html.escape(self.locale)}</span><span>数据版本：{html.escape(from_build)} → {html.escape(to_build)}</span></div></div>")
        if wowhead_url:
            parts.append(f"<div class='meta'><a href='{html.escape(wowhead_url)}' target='_blank' rel='noopener noreferrer'>Wowhead 参考链接</a></div>")
        parts.append('</div>')
        if source_uncertainty_note:
            parts.append(f"<aside role='note' style='margin:14px 0;padding:12px 16px;border:1px solid #eab308;border-radius:10px;background:#fff7dc;color:#713f12;font-weight:650'>{html.escape(source_uncertainty_note)}</aside>")
        parts.append('<div class="summary">')
        source_count_label = f'{len(spell_changes)}+' if source_uncertainty_note else str(len(spell_changes))
        source_count_title = '改动来源（已解析）' if source_uncertainty_note else '改动来源'
        parts.append(f"<div class='metric'><span>{source_count_title}</span><strong>{source_count_label}</strong></div>")
        parts.append("<div class='metric affected-metric'><span>受影响技能</span><strong>—</strong></div>")
        parts.append(f"<div class='metric'><span>涉及职业</span><strong>{class_count}</strong></div>")
        parts.append(f"<div class='metric'><span>涉及专精</span><strong>{sum(class_spec_counts.values())}</strong></div>")
        parts.append(f"<div class='metric'><span>DB2 表</span><strong>{len(changed_table_counts)}</strong></div>")
        parts.append('</div>')
        if changed_table_counts:
            table_summary = '、'.join([f"{k} {v}" for k, v in sorted(changed_table_counts.items(), key=lambda x: (-x[1], x[0]))[:8]])
            parts.append(f"<div class='meta'><span>主要变更表：{html.escape(table_summary)}</span></div>")
        parts.append("<section class='impact-overview' aria-labelledby='impactOverviewTitle'>")
        impact_note = ('仅对可直接判读的数值、系数与消耗字段评估方向；枚举与机制参数不等于伤害百分比。'
                       if assess_tone else '旧→新值标明前次热修来源；基表对照单独标注，不等同于前次热修。缺少对照时仅展示本次观察值，机制参数不直接代表强弱。')
        parts.append(f"<div class='impact-overview-head'><div class='impact-overview-title' id='impactOverviewTitle'>影响评估（独立于改动事实）</div><div class='impact-note'>{impact_note}</div></div>")
        parts.append("<div class='tone-tabs' role='group' aria-label='按改动方向筛选'>")
        parts.append(f"<button class='tone-tab' type='button' data-filter-tone='all' aria-pressed='true'>全部<span class='tab-count'>{len(spell_changes)}</span></button>")
        parts.append(f"<button class='tone-tab' type='button' data-filter-tone='buff' aria-pressed='false'>增强<span class='tab-count'>{tone_counts.get('buff', 0)}</span></button>")
        parts.append(f"<button class='tone-tab' type='button' data-filter-tone='nerf' aria-pressed='false'>削弱<span class='tab-count'>{tone_counts.get('nerf', 0)}</span></button>")
        parts.append(f"<button class='tone-tab' type='button' data-filter-tone='other' aria-pressed='false'>待评估 / 混合<span class='tab-count'>{tone_counts.get('mechanic', 0) + tone_counts.get('mixed', 0)}</span></button>")
        parts.append("</div></section>")
        parts.append("<div class='controls'><input id='spellFilter' type='search' aria-label='筛选职业改动' placeholder='搜索技能名、ID、职业或专精…' autocomplete='off'><span class='count' id='filterCount'>全部显示</span></div>")
        parts.append("<div class='filter-empty hidden' id='filterEmpty'>没有符合当前筛选条件的技能改动。</div>")

        parts.append("<div class='toc'><div class='toc-title'>目录</div>")
        for cid in sorted(class_to_spec_to_spells.keys()):
            cname = (display_class_names or {}).get(cid) or str(cid)
            parts.append(f"<div class='toc-item'><a href='#class-{cid}'>{html.escape(cname)}</a> <span class='subtle'>{class_spell_counts.get(cid, 0)} 条改动来源 / {class_spec_counts.get(cid, 0)} 专精</span>")
            spec_map = class_to_spec_to_spells.get(cid) or {}
            for spec_id in sorted(spec_map.keys()):
                if spec_id == 0:
                    spec_name = '通用'
                else:
                    spec_name = ((display_spec_meta or {}).get(spec_id) or {}).get('name') or str(spec_id)
                parts.append(f"<a class='toc-spec' href='#class-{cid}-spec-{spec_id}'>{html.escape(spec_name)}({len(spec_map.get(spec_id) or [])})</a>")
            parts.append('</div>')
        parts.append("</div>")

        table_title = {
            'spelleffect': '技能效果',
            'spell': '技能描述',
            'spelldescription': '技能描述',
            'spellname': '技能名称',
            'spellmisc': '技能杂项',
            'spellauraoptions': '光环选项',
            'spellinterrupts': '打断/中断',
            'spelltargetrestrictions': '目标限制',
            'spellclassoptions': '职业选项',
            'spellpower': '资源消耗',
            'spellprocsperminute': '每分钟触发',
            'spellcastingtimes': '施法时间',
            'spellranges': '距离',
            'spellrange': '距离',
            'spellscaling': '技能缩放',
            'spellequippeditems': '技能装备限制',
            'specializationspells': '专精技能关联',
            'traitdefinition': '天赋定义',
            'traitnodeentry': '天赋节点条目',
            'traitnode': '天赋节点',
            'traittree': '天赋树',
            'spellduration': '持续时间',
            'spellradius': '半径',
        }
        field_title = {
            'Description_lang': '描述',
            'AuraDescription_lang': '光环描述',
            'Name_lang': '名称',
            'EffectBasePointsF': '基础数值F',
            'EffectBasePoints': '基础数值',
            'EffectBonusCoefficient': '法强系数',
            'BonusCoefficientFromAP': '攻强系数',
            'Coefficient': '系数',
            'PvpMultiplier': 'PvP系数',
            'EffectAmplitude': '周期',
            'EffectAuraPeriod': '周期',
            'EffectAura': '效果光环类型',
            'EffectMiscValue_0': '效果杂项值0',
            'EffectMiscValue_1': '效果杂项值1',
            'SpellID': '技能ID',
            'DifficultyID': '难度ID',
            'RangeIndex': '距离索引',
            'DurationIndex': '持续时间索引',
            'PvPDurationIndex': 'PvP持续时间索引',
            'CastingTimeIndex': '施法时间索引',
            'ContentTuningID': '内容调优ID',
            'LaunchDelay': '发射延迟',
            'MinDuration': '最短持续时间',
            'SchoolMask': '法术系别',
            'ShowFutureSpellPlayerConditionID': '条件ID',
            'Speed': '速度',
            'ProcCategoryRecovery': '触发类别恢复',
            'CumulativeAura': '可叠加光环',
            'ProcChance': '触发几率',
            'ProcCharges': '触发次数',
            'ProcTypeMask_0': '触发类型掩码0',
            'ProcTypeMask_1': '触发类型掩码1',
            'SpellProcsPerMinuteID': 'PPM索引',
            'AuraInterruptFlags_0': '光环中断标记0',
            'AuraInterruptFlags_1': '光环中断标记1',
            'ChannelInterruptFlags_0': '引导中断标记0',
            'ChannelInterruptFlags_1': '引导中断标记1',
            'InterruptFlags': '中断标记',
            'MaxScalingLevel': '最高缩放等级',
            'MinScalingLevel': '最低缩放等级',
            'ScalesFromItemLevel': '随物品等级缩放',
            'ScalingClass': '缩放职业',
            'ScalingClassRestricted': '缩放职业限制',
            'TraitDefinitionID': '天赋定义 ID',
            'TraitNodeID': '天赋节点 ID',
            'TraitNodeEntryID': '天赋节点条目 ID',
        }

        def label_with_key(label_map, key):
            raw = str(key or '').strip()
            label = label_map.get(raw) or label_map.get(raw.lower())
            return f"{label} / {raw}" if label and label != raw else raw

        def table_change_label(key):
            return label_with_key(table_title, key)

        def field_change_label(key):
            return label_with_key(field_title, key)

        def fmt_change(b, a):
            b = '' if b is None else str(b)
            a = '' if a is None else str(a)
            if effect_record_ids and b == '旧值未核实':
                return f"观察值 <span class='ins'>{html.escape(a)}</span>（旧值未核实，不能判断是否变化）"
            if b == a:
                return html.escape(a)
            return f"<span class='del'>{html.escape(b)}</span> → <span class='ins'>{html.escape(a)}</span>"

        def fmt_removed(removed):
            removed = [x for x in (removed or []) if str(x or '').strip()]
            if not removed:
                return ''
            return ' ' + ' '.join([f"<span class='del'>{html.escape(x)}</span>" for x in removed])

        def render_impact_change(table_key, field, before, after, evidence=''):
            field = str(field or '').strip()
            technical_only = {
                'SpellID', 'DifficultyID', 'ContentTuningID', 'TraitDefinitionID',
                'TraitNodeID', 'TraitNodeEntryID', 'EffectIndex', 'Effect', 'EffectAura',
            }
            if field in technical_only:
                return ''
            evidence_html = f"<span class='impact-evidence'>{html.escape(evidence)}</span>" if evidence else ''
            old_value = '空' if before is None or str(before).strip() == '' else str(before).strip()
            new_value = '空' if after is None or str(after).strip() == '' else str(after).strip()
            value_html = (
                f"<span class='new-value'>观察值 {html.escape(new_value)}</span>"
                "<span class='subtle'>旧值未核实，不代表字段变化</span>"
                if effect_record_ids and old_value == '旧值未核实' else
                f"<span class='old-value'>{html.escape(old_value)}</span>"
                "<span class='change-arrow'>→</span>"
                f"<span class='new-value'>{html.escape(new_value)}</span>"
            )
            return (
                f"<div class='impact-row'><div><span class='impact-label'>{html.escape(field_change_label(field))}</span>"
                f"{evidence_html}</div><div class='value-flow'>{value_html}</div></div>"
            )

        for cid in sorted(class_to_spec_to_spells.keys()):
            cname = self._clean_external_text((display_class_names or {}).get(cid) or str(cid))
            parts.append(f"<section class='class-section' id='class-{cid}' data-class='{html.escape(str(cname).lower())}'>")
            parts.append(f"<div class='class-head'><h2>{html.escape(cname)}</h2><span class='subtle'>职业 {cid} ｜ {class_spell_counts.get(cid, 0)} 条改动来源</span></div>")
            spec_map = class_to_spec_to_spells.get(cid) or {}
            for spec_id in sorted(spec_map.keys()):
                if spec_id == 0:
                    spec_name = '通用'
                else:
                    spec_name = self._clean_external_text(((display_spec_meta or {}).get(spec_id) or {}).get('name') or str(spec_id))
                parts.append(f"<section class='spec-section' id='class-{cid}-spec-{spec_id}'><h3>{html.escape(spec_name)} <span class='subtle'>专精 {spec_id} ｜ {len(spec_map.get(spec_id) or [])} 条改动来源</span></h3>")
                for spell_id in sorted(spec_map.get(spec_id) or []):
                    sname = self._clean_external_text((zh_name_cache.get(spell_id) or '') or (name_cache.get(spell_id) or '') or str(spell_id))
                    wowhead_spell_url = report_spell_url(branch, spell_id)
                    diffs_by_table = (spell_changes.get(spell_id) or {}).get('diffs') or {}
                    if not diffs_by_table:
                        continue
                    desc_primary = ''
                    lines = []
                    impact_lines = []
                    fact_lines = []
                    impact_seen = set()

                    for tkey in sorted(diffs_by_table.keys()):
                        items = diffs_by_table.get(tkey) or []
                        filtered_items = []
                        for it in items:
                            fds = self._filter_diff_fields(tkey, it.get('fields') or [])
                            if not fds:
                                continue
                            filtered_items.append({'id': it.get('id'), 'action': it.get('action'), 'fields': fds, 'meta': it.get('meta') or {}})
                        if not filtered_items:
                            continue

                        if tkey == 'spelleffect':
                            numeric_fields = (
                                'EffectBasePointsF', 'EffectBasePoints', 'EffectBonusCoefficient',
                                'BonusCoefficientFromAP', 'Coefficient', 'PvpMultiplier',
                                'EffectAuraPeriod', 'EffectAmplitude',
                            )
                            effects = {}
                            for it in filtered_items:
                                kv = {}
                                for fd in it.get('fields') or []:
                                    kv[fd.get('field')] = (fd.get('before'), fd.get('after'))
                                meta = it.get('meta') or {}
                                for k in ('EffectIndex', 'Effect', 'EffectAura'):
                                    mv = meta.get(k)
                                    if mv is not None and mv != '' and k not in kv:
                                        kv[k] = (mv, mv)
                                effect_idx = kv.get('EffectIndex', ('', ''))[1] or kv.get('EffectIndex', ('', ''))[0] or ''
                                try:
                                    effect_idx = int(str(effect_idx))
                                except Exception:
                                    effect_idx = ''
                                effects.setdefault(effect_idx, []).append(kv)

                            for effect_idx in sorted(effects.keys(), key=lambda x: (9999 if x == '' else x)):
                                merged = {}
                                for kv in effects[effect_idx]:
                                    merged.update(kv)
                                eff_type = merged.get('Effect', ('', ''))
                                try:
                                    et = int(str(eff_type[1] or eff_type[0] or 0))
                                except Exception:
                                    et = 0
                                eff_cn = ''
                                if et == 6:
                                    eff_cn = '应用光环'
                                elif et == 2:
                                    eff_cn = '法术伤害'
                                elif et == 10:
                                    eff_cn = '治疗'
                                elif et == 42:
                                    eff_cn = '触发法术'
                                idx_part = f"(#{effect_idx})" if effect_idx != '' else ''
                                changes = []
                                for fk in numeric_fields:
                                    if fk not in merged:
                                        continue
                                    b, a = merged.get(fk) or ('', '')
                                    if str(b) == str(a):
                                        continue
                                    changes.append(f"{field_change_label(fk)}：{fmt_change(b, a)}")
                                if changes:
                                    label = f"{eff_cn}{idx_part}" if eff_cn else f"技能效果{idx_part}"
                                    lines.append(f"<div class='line'><span class='hash'>#</span>{html.escape(label)}（{'，'.join(changes)}）</div>")
                            for it in filtered_items:
                                technical_changes = []
                                record_changes = []
                                for fd in it.get('fields') or []:
                                    field = fd.get('field') or ''
                                    before, after = fd.get('before'), fd.get('after')
                                    if str(before) == str(after):
                                        continue
                                    change = f"{html.escape(field_change_label(field))}：{fmt_change(before, after)}"
                                    record_changes.append(change)
                                    if field not in numeric_fields:
                                        technical_changes.append(change)
                                if record_changes:
                                    raw_id = it.get('id')
                                    if not effect_record_ids:
                                        raw_id = (it.get('meta') or {}).get('EffectIndex', raw_id)
                                    identity = 'SpellEffect.ID' if effect_record_ids else 'EffectIndex'
                                    record_label = html.escape(f"{identity} {raw_id if raw_id is not None and raw_id != '' else '?'}")
                                    push_id = (it.get('meta') or {}).get('PushID')
                                    if push_id is not None:
                                        try:
                                            record_label += f" · Hotfix push {int(push_id)}"
                                        except (TypeError, ValueError):
                                            pass
                                    source_build = (it.get('meta') or {}).get('SourceBuild') if effect_record_ids else ''
                                    if source_build:
                                        record_label += f" · 来源 build {html.escape(str(source_build))}"
                                    before_push = (it.get('meta') or {}).get('BeforePushID')
                                    if before_push:
                                        before_build = (it.get('meta') or {}).get('BeforeSourceBuild') or ''
                                        record_label += f" · 前次热修 push {html.escape(str(before_push))} / build {html.escape(str(before_build))}"
                                    if (it.get('meta') or {}).get('ComparisonKind') == 'client_baseline':
                                        record_label += ' · 同版本客户端基表 → 本次热修（非前次热修值）'
                                    elif (it.get('meta') or {}).get('BaselineMissing'):
                                        record_label += ' · 同版本客户端基表无此记录'
                                    effect_index = (it.get('meta') or {}).get('EffectIndex')
                                    if effect_index is None and not effect_record_ids:
                                        effect_index = it.get('id')
                                    try:
                                        effect_marker = f"效果(#{int(effect_index)})" if int(effect_index) >= 0 else ''
                                    except (TypeError, ValueError):
                                        effect_marker = ''
                                    if technical_changes:
                                        lines.append(
                                            f"<div class='line'><span class='k'>{html.escape(table_change_label(tkey))}</span> "
                                            f"<span class='mono'>{record_label}</span> {effect_marker}（{'，'.join(technical_changes)}）</div>"
                                        )
                                    index_attr = f" data-effect-index='{int(effect_index)}'" if effect_marker else ''
                                    if source_build:
                                        index_attr += f" data-source-build='{html.escape(str(source_build), quote=True)}'"
                                    if push_id is not None and effect_record_ids:
                                        index_attr += f" data-source-push='{int(push_id)}'"
                                    fact_lines.append(
                                        f"<div class='impact-row'{index_attr}><div><span class='impact-label'>{html.escape(table_change_label(tkey))} {effect_marker}</span>"
                                        f"<span class='impact-evidence'>{record_label} · {effect_marker}</span></div>"
                                        f"<div class='fact-values'>{'<br>'.join(record_changes)}</div></div>"
                                    )
                            continue

                        if tkey in ('spell', 'spelldescription'):
                            for it in filtered_items:
                                for fd in it.get('fields') or []:
                                    atxt, a_removed = self._render_spell_text_plain(to_build, spell_id, fd.get('after'))
                                    observed = effect_record_ids and it.get('action') == 'observed'
                                    if observed:
                                        merged = f"观察文本：{html.escape(atxt)}（旧值未核实）" + fmt_removed(a_removed)
                                    else:
                                        btxt, b_removed = self._render_spell_text_plain(from_build, spell_id, fd.get('before'))
                                        merged = self._inline_diff_html(btxt, atxt) + fmt_removed(a_removed)
                                    f = fd.get('field') or ''
                                    title = field_change_label(f) or '描述'
                                    if not desc_primary and f in ('Description_lang', 'AuraDescription_lang'):
                                        desc_primary = merged
                                    else:
                                        lines.append(f"<div class='line'><span class='k'>{html.escape(table_change_label(tkey))}</span> {html.escape(title)}：{merged}</div>")
                                    evidence_label = '观察文本，旧值未核实' if observed else '文本更新'
                                    impact_key = (self._report_impact_dimension(tkey, f), evidence_label)
                                    if impact_key not in impact_seen:
                                        impact_seen.add(impact_key)
                                        impact_lines.append(
                                            "<div class='impact-row mechanic'><div><span class='impact-label'>技能说明与机制</span>"
                                            f"<span class='impact-evidence'>{html.escape(title)}{'仅观察到本次值' if observed else '发生变化'}</span></div>"
                                            f"<div class='value-flow'><span class='delta-badge mechanic'>{evidence_label}</span></div></div>"
                                        )
                            continue

                        title = table_change_label(tkey)
                        for it in filtered_items:
                            for fd in it.get('fields') or []:
                                f = fd.get('field') or ''
                                before = fd.get('before')
                                after = fd.get('after')
                                lines.append(f"<div class='line'><span class='k'>{html.escape(title)}</span> {html.escape(field_change_label(f))}：{fmt_change(before, after)}</div>")
                                impact_key = (self._report_impact_dimension(tkey, f), str(before), str(after))
                                if impact_key not in impact_seen:
                                    impact_seen.add(impact_key)
                                    impact_html = render_impact_change(tkey, f, before, after, evidence=table_title.get(tkey) or tkey)
                                    if impact_html:
                                        impact_lines.append(impact_html)

                    search_text = ' '.join([str(sname), str(spell_id), str(cname), str(spec_name), ' '.join(diffs_by_table.keys())]).lower()
                    context = spell_context.get(int(spell_id)) or {}
                    if not desc_primary and context.get('description'):
                        reference = self._render_spell_text_html(to_build, spell_id, context.get('description'))
                        desc_primary = ('<span class="subtle">快照参考描述（非本次 Hotfix payload）：</span>' + reference
                                        if effect_record_ids else reference)
                    tone = spell_tones.get(int(spell_id)) or 'mechanic'
                    tone_label = {'buff': '增强', 'nerf': '削弱', 'mixed': '有增有减', 'mechanic': '强弱待评估'}.get(tone, '强弱待评估')
                    icon_url = self._report_spell_icon_url(context.get('icon'))
                    if icon_url:
                        icon_html = f"<img class='spell-icon' src='{html.escape(icon_url, quote=True)}' alt='' loading='lazy'>"
                    else:
                        icon_html = f"<span class='spell-icon-fallback' aria-hidden='true'>{html.escape((sname or '?')[:1])}</span>"
                    parts.append(f"<article class='spell' id='spell-{spell_id}' data-tone='{tone}' data-search='{html.escape(str(search_text), quote=True)}'>")
                    parts.append("<div class='spell-head'>")
                    parts.append(icon_html)
                    parts.append("<div class='spell-head-main'>")
                    parts.append(
                        f"<div class='spell-title-row'><span class='spell-title'>{html.escape(sname)}</span>"
                        f"<span class='spell-id mono'>#{spell_id}</span>"
                        f"<a class='subtle' href='{html.escape(wowhead_spell_url)}' target='_blank' rel='noopener noreferrer'>Wowhead</a></div>"
                    )
                    if desc_primary:
                        parts.append(f"<div class='spell-desc'>{desc_primary}</div>")
                    parts.append("</div></div>")
                    heading = '本次热修来源事实（已核实变化 / 基表对照 / 前态未核实的观察值）' if effect_record_ids else '本次字段与数值变化'
                    parts.append(f"<div class='impact-block'><div class='impact-block-title'>{heading}</div><div class='impact-list'>")
                    if impact_lines or fact_lines:
                        parts.extend(impact_lines)
                        parts.extend(fact_lines)
                    else:
                        parts.append("<div class='impact-row'><div><span class='impact-label'>字段变化见下方 DB2 明细</span></div></div>")
                    parts.append("</div></div>")
                    parts.append(f"<div class='impact-assessment'><strong>影响评估</strong><span class='tone-badge {tone}'>{tone_label}</span><span class='subtle'>判断独立于上方原始字段值；机制参数不直接代表强弱。</span></div>")
                    if lines:
                        parts.append(f"<details class='tech-details'><summary>查看 DB2 字段细节（{len(lines)}）</summary>")
                        parts.extend(lines)
                        parts.append("</details>")
                    parts.append("</article>")
                parts.append('</section>')
            parts.append('</section>')
        parts.append("""<script>
(function(){
  var root=document.currentScript.closest('.skill-report') || document;
  var input=root.querySelector('#spellFilter');
  var count=root.querySelector('#filterCount');
  var empty=root.querySelector('#filterEmpty');
  var activeTone='all';
  if(!input){return;}
  function apply(){
    var q=(input.value||'').trim().toLowerCase();
    var total=0, visible=0;
    root.querySelectorAll('.spell').forEach(function(el){
      total++;
      var tone=el.getAttribute('data-tone')||'mechanic';
      var toneOk=activeTone==='all' || tone===activeTone || (activeTone==='other' && (tone==='mechanic' || tone==='mixed'));
      var queryOk=!q || (el.getAttribute('data-search')||'').indexOf(q)>=0 || (el.textContent||'').toLowerCase().indexOf(q)>=0;
      var ok=toneOk && queryOk;
      el.classList.toggle('hidden', !ok);
      if(ok){visible++;}
    });
    root.querySelectorAll('.spec-section').forEach(function(sec){
      var has=!!sec.querySelector('.spell:not(.hidden)');
      sec.classList.toggle('hidden', !has);
    });
    root.querySelectorAll('.class-section').forEach(function(sec){
      var has=!!sec.querySelector('.spell:not(.hidden)');
      sec.classList.toggle('hidden', !has);
    });
    if(count){count.textContent=(q || activeTone!=='all') ? ('显示 '+visible+' / '+total) : ('全部 '+total+' 个技能');}
    if(empty){empty.classList.toggle('hidden', visible!==0);}
  }
  input.addEventListener('input', apply);
  root.querySelectorAll('[data-filter-tone]').forEach(function(button){
    button.addEventListener('click', function(){
      activeTone=button.getAttribute('data-filter-tone')||'all';
      root.querySelectorAll('[data-filter-tone]').forEach(function(item){
        item.setAttribute('aria-pressed', item===button ? 'true' : 'false');
      });
      apply();
    });
  });
  apply();
})();
</script>""")
        parts.append('</main></body></html>')
        html_text = self._cleanup_unresolved_tooltip_tokens_in_html("\n".join(parts))
        with open(full_path, 'w', encoding='utf-8') as f:
            f.write(html_text)

        return {'path': rel_path, 'class_count': class_count,
                'staging_path': full_path if stage_for_publication else ''}

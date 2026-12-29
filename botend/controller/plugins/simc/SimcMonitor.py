#!/usr/bin/env python
# encoding: utf-8
'''
@author: LoRexxar
@contact: lorexxar@gmail.com
@file: SimcMonitor.py
@time: 2025/1/15 10:00
@desc: SimC模拟监控

'''

import os
import subprocess
import hashlib
import time
import json
import math
import re
import html
import platform as py_platform
from dataclasses import asdict, is_dataclass
from django.conf import settings
from django.db import models, transaction
from django.utils import timezone
from utils.log import logger
from botend.models import SimcTask, SimcProfile, SimcBackendBinary, SimulationRun
from botend.alerting import upsert_system_alert
from botend.controller.BaseScan import BaseScan
from botend.services.simc_player_config import (
    EQUIPMENT_SLOT_ALIASES,
    authoritative_player_baseline,
    canonical_simc_spec_identity,
    normalize_gear_candidate_value,
    validate_player_baseline,
)
from botend.services.simc_composer import SIMC_EXTRA_OPTION_VALUES, SimcComposer
from botend.services.simc_hero_talents import enrich_manifest_with_actual_hero_talents
from botend.services.task_resolver import resolve_task, is_reference_task, TaskResolutionError
from botend.models import SimulationRun
from botend.services.simc_attribute_search import advance_attribute_search
from botend.services.simc_task_service import terminalize_runs_for_failed_task


def _composer_identity(frozen_spec):
    """Convert a frozen Dashboard spec key to SimC's actor-local identity."""
    class_name, spec = canonical_simc_spec_identity(frozen_spec)
    return spec, class_name


# SimC's HTML renderer constructs C++ locales.  Keep backend-run processes
# independent from an invalid locale inherited by a service/non-interactive shell.
SIMC_PROCESS_LOCALE = 'C'


def simc_process_env():
    return {**os.environ, 'LANG': SIMC_PROCESS_LOCALE, 'LC_ALL': SIMC_PROCESS_LOCALE}


class SimcMonitor(BaseScan):
    """
    SimC模拟监控
    """

    def __init__(self, req, task):
        super().__init__(req, task)
        self.task = task
        self.hint = ""
        
        # SimC 只支持服务器本地源码编译产物；旧 nightly/上传二进制链路已移除。
        self.simc_config = getattr(settings, 'SIMC_CONFIG', {}) or {}
        self.simc_source_dir, self.simc_build_dir, self.simc_path = self._resolve_local_build_paths()
        self.result_path = os.path.join(os.getcwd(), self.simc_config.get('result_path', 'static/simc_results/'))
        self.simc_template_path = self.simc_config.get('simc_template', 'LMonitor/simc_template.txt')
        
        # 确保结果目录存在
        if not os.path.exists(self.result_path):
            os.makedirs(self.result_path, exist_ok=True)

    def _get_runtime_platform(self):
        sys_name = str(py_platform.system() or '').lower()
        if 'linux' in sys_name:
            machine = str(py_platform.machine() or '').lower()
            if machine in ('aarch64', 'arm64'):
                return 'linuxarm64'
            return 'linux64'
        return 'unsupported'

    def _resolve_local_build_paths(self):
        """Resolve the only supported SimC backend path: local source checkout + Linux build output."""
        cfg = getattr(settings, 'SIMC_CONFIG', {}) or {}
        source_dir = str(cfg.get('simc_source_dir') or '/home/lighthouse/simc').rstrip('/')
        build_dir = str(cfg.get('simc_build_dir') or os.path.join(source_dir, 'build-cli')).rstrip('/')
        binary_path = str(cfg.get('simc_path') or os.path.join(build_dir, 'simc'))
        return source_dir, build_dir, binary_path

    def _get_backend_row(self):
        row, _ = SimcBackendBinary.objects.get_or_create(
            identifier='production',
            defaults={
                'name': '正式服',
                'platform': self._get_runtime_platform(),
                'simc_path': self.simc_path,
                'current_version': '',
                'latest_version': '',
                'auto_update': True,
                'update_status': '未检查',
            }
        )
        return row

    def _set_update_status(self, row, status=None, progress=None, is_updating=None, latest_version=None, last_error=None, current_version=None, updated=False):
        try:
            fields = []
            if status is not None:
                row.update_status = str(status)[:255]
                fields.append('update_status')
            if progress is not None:
                row.update_progress = max(0, min(100, int(progress)))
                fields.append('update_progress')
            if is_updating is not None:
                row.is_updating = bool(is_updating)
                fields.append('is_updating')
            if latest_version is not None:
                row.latest_version = str(latest_version)[:128]
                fields.append('latest_version')
            if current_version is not None:
                row.current_version = str(current_version)[:128]
                fields.append('current_version')
            if last_error is not None:
                row.last_error = str(last_error)[:500]
                fields.append('last_error')
            row.last_checked_at = timezone.now()
            fields.append('last_checked_at')
            if updated:
                row.last_updated_at = timezone.now()
                fields.append('last_updated_at')
            if fields:
                row.save(update_fields=list(dict.fromkeys(fields)))
        except Exception as e:
            logger.warning(f"[SimC Monitor] Failed to update SimC backend state: {e}")

    def _git_output(self, args, cwd, timeout=30):
        result = subprocess.run(['git'] + list(args), cwd=cwd, capture_output=True, text=True, timeout=timeout)
        if result.returncode != 0:
            raise Exception((result.stderr or result.stdout or '').strip() or f"git {' '.join(args)} failed")
        return (result.stdout or '').strip()

    def _get_git_hash(self, ref='HEAD'):
        source_dir = self.simc_source_dir
        try:
            return self._git_output(['rev-parse', ref], source_dir, timeout=10)
        except Exception:
            return ''

    def _get_git_upstream_hash(self):
        source_dir = self.simc_source_dir
        try:
            # SimulationCraft is maintained on the explicit midnight branch.
            # Do not follow the checkout's configured upstream: historical
            # checkouts can point at a local/non-upstream commit and then
            # publish that value as Backend.latest_version to Agents.
            self._git_output(['fetch', '--prune', '--quiet', 'origin', 'midnight'], source_dir, timeout=120)
            return self._git_output(['rev-parse', 'refs/remotes/origin/midnight'], source_dir, timeout=10)
        except Exception as e:
            logger.warning(f"[SimC Monitor] Failed to check SimC upstream git hash: {e}")
            return ''

    def _validate_local_simc_binary(self):
        if not self.simc_path:
            return False, 'SimC路径未配置'
        if not os.path.isfile(self.simc_path):
            return False, f'SimC可执行文件不存在: {self.simc_path}'
        if not os.access(self.simc_path, os.X_OK):
            try:
                st = os.stat(self.simc_path)
                os.chmod(self.simc_path, st.st_mode | 0o111)
            except Exception:
                return False, f'SimC文件不可执行: {self.simc_path}'
        try:
            result = subprocess.run([self.simc_path], capture_output=True, text=True, timeout=10)
            output = (result.stdout or '') + (result.stderr or '')
            if 'SimulationCraft' not in output:
                return False, f'SimC二进制验证失败: {output[:300]}'
        except Exception as e:
            return False, f'SimC二进制验证异常: {e}'
        return True, ''

    def ensure_local_simc_backend_current(self):
        """Validate the currently prepared binary without checking or compiling.

        Version discovery and rebuilds are performed only by the configured
        daily maintenance window; task scheduling must never enter that path.
        """
        row = self._get_backend_row()
        if row.simc_path != self.simc_path:
            row.simc_path = self.simc_path
            row.save(update_fields=['simc_path'])
        ok, binary_error = self._validate_local_simc_binary()
        if ok:
            self._set_update_status(
                row, status='本地 SimC 二进制可用', progress=100,
                is_updating=False, last_error='',
            )
            return True
        self._set_update_status(
            row, status='等待每日维护窗口', progress=0,
            is_updating=False, last_error=binary_error,
        )
        return False

    def _save_task_fields(self, simc_task, field_names):
        """Persist Task fields only while this monitor still owns its running lease."""
        values = {field: getattr(simc_task, field) for field in field_names}
        task_pk = getattr(simc_task, 'pk', None)
        if task_pk is None:
            return True
        queryset = SimcTask.objects.filter(pk=task_pk)
        claimed_at = getattr(self, '_active_claim_started_at', None)
        claimed_task_id = getattr(self, '_active_claim_task_id', None)
        if claimed_at is not None and claimed_task_id == task_pk:
            queryset = queryset.filter(current_status=1, started_at=claimed_at)
        return queryset.update(**values) == 1

    def _active_task_claim_is_current(self, simc_task):
        claimed_at = getattr(self, '_active_claim_started_at', None)
        claimed_task_id = getattr(self, '_active_claim_task_id', None)
        if claimed_at is None or claimed_task_id != getattr(simc_task, 'pk', None):
            return True
        return self._task_claim_is_current(simc_task, claimed_at)

    def _save_run_for_active_claim(self, simc_task, run, expected_statuses, **values):
        """Persist a Run transition only while its local Task claim remains current."""
        queryset = SimulationRun.objects.filter(pk=run.pk, status__in=expected_statuses)
        claimed_at = getattr(self, '_active_claim_started_at', None)
        claimed_task_id = getattr(self, '_active_claim_task_id', None)
        if claimed_at is not None and claimed_task_id == getattr(simc_task, 'pk', None):
            queryset = queryset.filter(
                task_id=simc_task.pk,
                task__current_status=1,
                task__started_at=claimed_at,
                task__execution_owner=SimcTask.EXECUTION_OWNER_LOCAL,
            )
        updated = queryset.update(**values)
        if updated == 1:
            for field, value in values.items():
                setattr(run, field, value)
        return updated == 1

    def _persist_reference_progress(self, simc_task):
        """Persist trusted Run completion progress while the Task lease is current."""
        statuses = list(SimulationRun.objects.filter(
            task=simc_task,
        ).values_list('status', flat=True))
        if not statuses:
            return True
        terminal = sum(status in ('completed', 'failed') for status in statuses)
        payload = self.parse_task_ext(simc_task.ext)
        if not isinstance(payload, dict):
            payload = {}
        payload['progress'] = int(terminal * 100 / len(statuses))
        simc_task.ext = json.dumps(payload, ensure_ascii=False)
        return self._save_task_fields(simc_task, ['ext'])

    def mark_task_failed(self, simc_task, reason, exc=None, overwrite_when_has_error=False):
        """
        将任务标记为失败，并写入可见错误信息。
        """
        try:
            detail = str(reason or "未知错误").strip()
            if exc is not None:
                detail = f"{detail}\n异常信息: {str(exc)}"

            if exc is not None:
                self.save_simc_error_details(
                    simc_task,
                    summary=str(reason or "任务失败").strip(),
                    stderr_text=str(exc)
                )

            simc_task.current_status = 3
            simc_task.error_detail = detail
            simc_task.completed_at = timezone.now()
            with transaction.atomic():
                saved = self._save_task_fields(
                    simc_task, ['current_status', 'error_detail', 'completed_at', 'ext'],
                )
                if saved and simc_task.pk is not None:
                    terminalize_runs_for_failed_task(
                        simc_task.pk, reason=detail, completed_at=simc_task.completed_at)
        except Exception as save_err:
            logger.error(f"[SimC Monitor] Failed to persist task error for task {getattr(simc_task, 'id', '-')}: {save_err}")

    def clear_simc_error_details(self, simc_task):
        """
        清理任务中的历史SimC错误详情，避免重跑后显示旧错误。
        """
        try:
            payload = self.parse_task_ext(simc_task.ext)
            if not isinstance(payload, dict) or not payload:
                return
            changed = False
            for key in ('simc_error_summary', 'simc_error_native', 'simc_error_code'):
                if key in payload:
                    payload.pop(key, None)
                    changed = True
            if changed:
                simc_task.ext = json.dumps(payload, ensure_ascii=False) if payload else ''
        except Exception as e:
            logger.warning(f"[SimC Monitor] Failed to clear simc error details for task {getattr(simc_task, 'id', '-')}: {e}")

    def save_simc_error_details(self, simc_task, summary, return_code=None, stderr_text=None, stdout_text=None):
        """
        保存缩略错误 + 原生错误到任务ext，便于前端日志查看。
        """
        try:
            payload = self.parse_task_ext(simc_task.ext)
            if not isinstance(payload, dict):
                payload = {}

            payload['simc_error_summary'] = str(summary or '').strip()[:800]
            if return_code is not None:
                try:
                    payload['simc_error_code'] = int(return_code)
                except Exception:
                    payload['simc_error_code'] = str(return_code)

            native_parts = []
            if return_code is not None:
                native_parts.append(f"returncode: {return_code}")
            if stderr_text:
                native_parts.append("stderr:")
                native_parts.append(str(stderr_text))
            if stdout_text:
                native_parts.append("stdout:")
                native_parts.append(str(stdout_text))
            native_text = '\n'.join(native_parts).strip()
            if native_text:
                payload['simc_error_native'] = native_text

            serialized = json.dumps(payload, ensure_ascii=False)
            # Preserve the runnable task manifest. Error logging must never replace
            # player_config_mode/batch_compare with a summary, otherwise a failed
            # batch task cannot be inspected or retried.
            if len(serialized) > 4800:
                native_value = str(payload.get('simc_error_native') or '')
                available = max(0, 4600 - len(json.dumps({
                    key: value for key, value in payload.items()
                    if key != 'simc_error_native'
                }, ensure_ascii=False)))
                if available > 0 and native_value:
                    suffix = '\n...(原生错误已截断)'
                    payload['simc_error_native'] = native_value[:max(0, available - len(suffix))] + suffix
                else:
                    payload.pop('simc_error_native', None)
                serialized = json.dumps(payload, ensure_ascii=False)
            # ext is a TextField, so retain a compact native tail rather than
            # discarding the original execution context at an arbitrary 5 KB limit.
            simc_task.ext = serialized
        except Exception as e:
            logger.warning(f"[SimC Monitor] Failed to save native error details for task {getattr(simc_task, 'id', '-')}: {e}")

    def fail_pending_tasks(self, reason):
        """
        当运行前置条件不满足时，为待执行任务写入失败原因，避免前端无日志可看。
        """
        try:
            pending_tasks = SimcTask.objects.filter(is_active=True, current_status=0).exclude(mode_params__has_key='sequence_sha')
            for task in pending_tasks:
                self.mark_task_failed(task, reason)
        except Exception as e:
            logger.error(f"[SimC Monitor] Failed to mark pending tasks as failed: {e}")

    def scan(self, url=None):
        """
        执行SimC模拟扫描
        :param url: 可选参数，这里不使用
        :return:
        """
        logger.info("[SimC Monitor] Start SimC simulation check.")
        
        try:
            local_backend = SimcBackendBinary.objects.filter(identifier='production').only(
                'local_worker_enabled'
            ).first()
            local_worker_enabled = local_backend is None or local_backend.local_worker_enabled

            # Backend health is independent from accepting simulation tasks.  A
            # disabled local worker still has to clear interrupted-update status
            # and report whether its prepared binary is usable; it simply must
            # not dispatch or fail pending tasks owned by another execution face.
            backend_ready = self.ensure_local_simc_backend_current()
            if not local_worker_enabled:
                logger.info("[SimC Monitor] Local Worker task dispatch is disabled.")
                return True
            if not backend_ready:
                logger.error("[SimC Monitor] Local SimC backend is not ready")
                self.fail_pending_tasks("SimC本地编译产物不可用，请先完成后端编译更新")
                return False

            # 检查SimC路径是否正确
            if not self.simc_path:
                logger.error("[SimC Monitor] SimC path not configured")
                self.fail_pending_tasks("SimC路径未配置，请检查系统配置")
                return False
            if not os.path.exists(self.simc_path):
                logger.error(f"[SimC Monitor] SimC executable not found at path: {self.simc_path}")
                self.fail_pending_tasks(f"SimC可执行文件不存在: {self.simc_path}")
                return False
            if not os.path.isfile(self.simc_path):
                logger.error(f"[SimC Monitor] SimC path is not a file: {self.simc_path}")
                self.fail_pending_tasks(f"SimC路径不是文件: {self.simc_path}")
                return False

            # A SimC batch is one user action and must be drained during this dispatch.
            # Processing only one candidate makes global MonitorTask scheduling latency
            # multiply by the number of candidates and leaves a "completed" report partial.
            first_task = SimcTask.objects.filter(
                is_active=True,
                current_status=0,
            ).exclude(mode_params__has_key='sequence_sha').order_by('-queue_priority', 'create_time', 'id').first()
            if not first_task:
                logger.info("[SimC Monitor] No pending SimC task.")
                return True

            logger.info(f"[SimC Monitor] Processing task: {first_task.name} (ID: {first_task.id})")
            self.process_simc_task(first_task)
                
        except Exception as e:
            logger.error(f"[SimC Monitor] Error during SimC simulation: {str(e)}")
            self.fail_pending_tasks("SimC调度进程异常，请稍后重试")
            return False
            
        return True

    @staticmethod
    def is_reference_task(simc_task):
        """
        检查任务是否是完整引用型任务（新架构）。
        必须同时具有所有六个引用字段。
        """
        return is_reference_task(simc_task)

    @staticmethod
    def apply_candidate_overrides(composer_request, mode_params):
        """Apply one Batch candidate to an in-memory Composer request.

        Immutable resource payloads remain untouched; only this execution request
        is changed before composition.
        """
        request_data = dict(composer_request or {})
        params = mode_params or {}
        equipment_preset = params.get('equipment_preset')
        if equipment_preset is not None:
            if not isinstance(equipment_preset, dict) or set(equipment_preset) != {
                'trinket1', 'trinket2',
            }:
                raise ValueError('benchmark equipment_preset 必须精确包含两个饰品槽')
            if equipment_preset['trinket1'] != '' or not isinstance(
                equipment_preset['trinket2'], str
            ):
                raise ValueError('benchmark equipment_preset 必须清空 trinket1 并固定 trinket2')
            pending = {
                'trinket1': '',
                'trinket2': normalize_gear_candidate_value(
                    'trinket2', equipment_preset['trinket2'],
                ),
            }
            lines = []
            in_candidate_section = False
            for line in str(request_data.get('player_equipment') or '').splitlines():
                stripped = line.strip()
                if stripped.startswith('###'):
                    in_candidate_section = True
                current = line.partition('=')[0].strip().lower()
                canonical = EQUIPMENT_SLOT_ALIASES.get(current, current)
                if canonical in pending and not in_candidate_section:
                    lines.append(f'{current}={pending.pop(canonical)}')
                else:
                    lines.append(line)
            if pending:
                raise ValueError(
                    '基准玩家块未包含装备预设所需槽位: '
                    + ', '.join(sorted(pending))
                )
            request_data['player_equipment'] = '\n'.join(lines)
        if 'simc_options' in params:
            from botend.services.simc_candidate_options import normalize_controlled_simc_options
            request_data['_candidate_simc_options'] = normalize_controlled_simc_options(
                params['simc_options'], allow_absent=False,
            )
        candidate_type = params.get('candidate_type') or 'base'
        if params.get('equipment_effect_policy') is not None:
            from simc_equipment_control import validate_effect_policy
            validate_effect_policy(params)
            request_data['_equipment_effect_policy'] = params['equipment_effect_policy']
            request_data['_equipment_effect_control'] = params.get('equipment_effect_control') is True
            if params.get('equipment_effect_expectation') is not None:
                request_data['_equipment_effect_expectation'] = params['equipment_effect_expectation']
        if 'equipment_effect_control' in params:
            from simc_equipment_control import SLOTS, ALIASES
            from simc_equipment_control import candidate_swaps
            swaps = candidate_swaps(params)
            slots = [ALIASES.get(swap.get('slot'), swap.get('slot')) for swap in swaps]
            slot = slots[0] if len(slots) == 1 else None
            if (params['equipment_effect_control'] is not True
                    or candidate_type != 'gear_swap'
                    or not swaps or any(slot not in SLOTS for slot in slots)):
                raise ValueError('装备特效对照参数无效')
            if not params.get('equipment_effect_policy'):
                request_data['_equipment_effect_control_slot'] = slot

        if candidate_type == 'gear_swap':
            if params.get('gear_swaps'):
                if params.get('gear_swap') is not None:
                    raise ValueError('装备组合不能同时包含单件配置')
                from simc_equipment_control import apply_weapon_layout
                request_data['player_equipment'] = apply_weapon_layout(
                    request_data.get('player_equipment'), params,
                )
                for swap in params['gear_swaps']:
                    request_data = SimcMonitor.apply_candidate_overrides(
                        request_data, {'candidate_type': 'gear_swap', 'gear_swap': swap},
                    )
                request_data['player_equipment'] = apply_weapon_layout(
                    request_data.get('player_equipment'), params,
                )
                return request_data
            swap = params.get('gear_swap') or {}
            slot = str(swap.get('slot') or '').strip().lower()
            raw_value = normalize_gear_candidate_value(slot, swap.get('raw_value'))
            if not slot or not raw_value:
                raise ValueError('装备候选缺少 slot 或 raw_value')
            if swap.get('is_ptr') is True:
                request_data['use_ptr'] = True
            lines = []
            replaced = False
            in_candidate_section = False
            for line in str(request_data.get('player_equipment') or '').splitlines():
                stripped = line.strip()
                if stripped.startswith('###'):
                    in_candidate_section = True
                current = line.partition('=')[0].strip().lower()
                canonical = EQUIPMENT_SLOT_ALIASES.get(current, current)
                if canonical == slot and not replaced and not in_candidate_section:
                    lines.append(f'{current}={raw_value}')
                    replaced = True
                else:
                    lines.append(line)
            if not replaced:
                raise ValueError(f'基准玩家块未包含可替换的装备槽位: {slot}')
            from simc_equipment_control import apply_weapon_layout
            request_data['player_equipment'] = apply_weapon_layout('\n'.join(lines), params)

        elif candidate_type == 'talent_override':
            talent = str(params.get('talent_override') or '').strip()
            if not talent:
                raise ValueError('天赋候选缺少构筑码')
            lines = []
            replaced = False
            for line in str(request_data.get('player_equipment') or '').splitlines():
                key = line.partition('=')[0].strip().lower()
                if key in ('talent', 'talents') and not replaced:
                    lines.append(f'talents={talent}')
                    replaced = True
                else:
                    lines.append(line)
            if not replaced:
                raise ValueError('基准玩家块未包含 talents 行，无法应用天赋候选')
            request_data['player_equipment'] = '\n'.join(lines)
            request_data['talent'] = talent

        elif candidate_type == 'apl_override':
            request_data['override_action_list'] = str(params.get('apl_override') or '')

        elif candidate_type == 'attribute_ratings':
            ratings = params.get('attribute_ratings') or {}
            for stat in ('crit', 'haste', 'mastery', 'versatility'):
                if stat not in ratings:
                    raise ValueError(f'属性候选缺少 {stat}')
                request_data[f'gear_{stat}'] = int(ratings[stat])

        elif candidate_type == 'scenario_override':
            from copy import deepcopy
            from botend.services.simc_composer import validate_simulation_options
            from botend.services.simc_task_service import SIMULATION_PARAMS_WHITELIST

            overrides = params.get('simulation_params')
            if not isinstance(overrides, dict):
                raise ValueError('场景对比候选缺少 simulation_params 对象')
            unknown = sorted(set(overrides) - SIMULATION_PARAMS_WHITELIST)
            if unknown:
                raise ValueError(f'场景对比包含未知模拟字段: {", ".join(unknown)}')
            options_error = validate_simulation_options(overrides)
            if options_error:
                raise ValueError(options_error)
            request_overrides = deepcopy(overrides)
            if 'desired_targets' in request_overrides:
                request_overrides['target_count'] = request_overrides.pop('desired_targets')
            if 'max_time' in request_overrides:
                request_overrides['time'] = request_overrides.pop('max_time')
            request_data.update(request_overrides)

        elif candidate_type == 'option_toggle':
            option_value = params.get('option_value')
            enabled = params.get('enabled')
            if option_value not in SIMC_EXTRA_OPTION_VALUES or type(enabled) is not bool:
                raise ValueError('额外选项候选缺少合法 option_value 或 enabled')
            extra_options = request_data.get('extra_options', [])
            if not isinstance(extra_options, list):
                raise ValueError('extra_options 必须是列表')
            extra_options = [value for value in extra_options if value != option_value]
            if enabled:
                extra_options.append(option_value)
            request_data['extra_options'] = extra_options

        elif candidate_type not in ('base', 'attribute_baseline_probe'):
            raise ValueError(f'不支持的候选类型: {candidate_type}')

        return request_data

    def process_reference_run(self, simc_task, run):
        """Execute one already-created candidate Run from its frozen params."""
        try:
            # Validate complete 6-reference task
            if not is_reference_task(simc_task):
                self.mark_task_failed(
                    simc_task,
                    "引用型任务必须包含完整的六个引用字段",
                    Exception("任务缺少 profile/template/apl 的 FK 或 version FK")
                )
                return False

            started_at = timezone.now()
            if not self._save_run_for_active_claim(
                simc_task,
                run,
                ('pending',),
                status='running',
                started_at=started_at,
                completed_at=None,
                error_detail=None,
            ):
                return False

            # Resolve task to version payloads
            try:
                resolved = resolve_task(simc_task)
            except TaskResolutionError as e:
                completed_at = timezone.now()
                self._save_run_for_active_claim(
                    simc_task,
                    run,
                    ('running',),
                    status='failed',
                    error_detail=str(e),
                    completed_at=completed_at,
                )
                self.mark_task_failed(simc_task, "任务引用解析失败", e)
                return False

            # Extract profile spec from resource metadata
            profile_metadata = resolved.resource_metadata.get('profile', {})
            profile_payload = resolved.profile_payload
            profile_spec = profile_metadata.get('spec', 'fury')
            composer_spec, composer_class = _composer_identity(
                resolved.simulation_params.get('spec') or profile_spec)

            # Build Composer input exclusively from immutable version payloads.
            composer_request = {
                'spec': composer_spec,
                '_trusted_class_name': composer_class,
                'fight_style': resolved.simulation_params.get('fight_style', 'Patchwerk'),
                'time': resolved.simulation_params.get('max_time', 300),
                'target_count': resolved.simulation_params.get('desired_targets', 1),
                'enemy_initial_health_percentage': resolved.simulation_params.get('enemy_initial_health_percentage', 100),
                'iterations': resolved.simulation_params.get('iterations', 10000),
                'target_error': resolved.simulation_params.get('target_error'),
                'vary_combat_length': resolved.simulation_params.get('vary_combat_length'),
                'enemy_type': resolved.simulation_params.get('enemy_type'),
                'player_import_mode': profile_payload.get('player_config_mode', ''),
                'player_equipment': profile_payload.get('player_equipment', ''),
                'battlenet_region': profile_payload.get('battlenet_region', ''),
                'battlenet_realm': profile_payload.get('battlenet_realm', ''),
                'battlenet_character': profile_payload.get('battlenet_character', ''),
                'talent': (resolved.talent_payload.get('talent') or profile_payload.get('talent', '')),
                'use_ptr': profile_payload.get('use_ptr') is True,
                'gear_strength': profile_payload.get('gear_strength'),
                'gear_crit': profile_payload.get('gear_crit'),
                'gear_haste': profile_payload.get('gear_haste'),
                'gear_mastery': profile_payload.get('gear_mastery'),
                'gear_versatility': profile_payload.get('gear_versatility'),
                'base_template_content': resolved.template_content or '',
                'override_action_list': resolved.apl_content or '',
                **({'_cast_plan': resolved.simulation_params['cast_plan']} if 'cast_plan' in resolved.simulation_params else {}),
                'additional_simc_input': resolved.simulation_params.get('additional_simc_input', ''),
                'profile_overrides': resolved.simulation_params.get('profile_overrides') or {},
                '_result_file_path': simc_task.result_file or f'{simc_task.id}.html',
            }
            if 'raid_buffs' in resolved.simulation_params:
                composer_request['raid_buffs'] = list(resolved.simulation_params['raid_buffs'])
            if 'use_class_raid_buff' in resolved.simulation_params:
                composer_request['use_class_raid_buff'] = resolved.simulation_params['use_class_raid_buff'] is True
            if 'extra_options' in resolved.simulation_params:
                composer_request['extra_options'] = list(resolved.simulation_params['extra_options'])
            composer_request = self.apply_candidate_overrides(
                composer_request,
                run.candidate_params,
            )
            # Compose final SimC input using SimcComposer
            composer = SimcComposer(simc_task.user_id)
            simc_code, composition_manifest, compose_error = composer.compose(composer_request)
            serializable_manifest = (
                asdict(composition_manifest)
                if is_dataclass(composition_manifest)
                else (composition_manifest or {})
            )
            talent_candidate = None
            if isinstance(run.candidate_params, dict):
                raw_candidate = run.candidate_params.get('talent_candidate')
                if isinstance(raw_candidate, dict):
                    talent_candidate = {
                        key: raw_candidate.get(key) for key in ('name', 'talent', 'source')
                    }
            resource_manifest = {
                **(resolved.resource_metadata or {}),
                'composition_manifest': serializable_manifest,
                'talent_candidate': talent_candidate,
            }
            resource_manifest = enrich_manifest_with_actual_hero_talents(
                resource_manifest,
                simc_code,
                f'{composer_class}_{composer_spec}',
                use_ptr=profile_payload.get('use_ptr') is True,
            )
            if not self._save_run_for_active_claim(
                simc_task,
                run,
                ('running',),
                resource_manifest=resource_manifest,
            ):
                return False

            if compose_error or simc_code is None:
                # Compose failed - mark run as failed
                detail = compose_error or 'SimC composition failed'
                completed_at = timezone.now()
                self._save_run_for_active_claim(
                    simc_task,
                    run,
                    ('running',),
                    status='failed',
                    error_detail=detail,
                    completed_at=completed_at,
                )

                self.mark_task_failed(simc_task, "SimC 组合失败", Exception(detail))
                return False

            from simc_equipment_control import prepare_control_input

            def execute_equipment_probe(command):
                process = subprocess.Popen(
                    command, cwd=self.result_path, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, env=simc_process_env(),
                )
                deadline = time.monotonic() + 60
                try:
                    while True:
                        if not self._active_task_claim_is_current(simc_task):
                            raise RuntimeError('装备对照初始化期间任务已取消或执行权已失效')
                        if time.monotonic() >= deadline:
                            raise RuntimeError('装备对照初始化超时')
                        try:
                            out, err = process.communicate(timeout=1)
                            return subprocess.CompletedProcess(command, process.returncode, out, err)
                        except subprocess.TimeoutExpired:
                            continue
                finally:
                    if process.poll() is None:
                        process.kill()
                    process.communicate()

            simc_code = prepare_control_input(
                simc_code, self.simc_path if getattr(self, 'sequence_sha', None) else simc_task.backend.simc_path, self.result_path,
                execute=execute_equipment_probe,
            )

            # Compute input hash
            input_hash = hashlib.sha256(simc_code.encode('utf-8')).hexdigest()
            if not self._save_run_for_active_claim(
                simc_task,
                run,
                ('running',),
                input_hash=input_hash,
            ):
                return False

            # Write temporary SimC file
            result_file = simc_task.result_file or f'{simc_task.id}.html'
            simc_file_path = os.path.join(self.result_path, f'temp_{simc_task.id}_run_{run.id}.simc')

            try:
                with open(simc_file_path, 'w', encoding='utf-8') as f:
                    f.write(simc_code)

                # Execute SimC using existing command
                self._active_run = run
                success = self.execute_simc_command(simc_file_path, simc_task, result_file)

                # Update THIS run based on execution result
                if success:
                    simc_task.refresh_from_db()
                    if not self._active_task_claim_is_current(simc_task):
                        return False
                    ext_payload = self.parse_task_ext(simc_task.ext)
                    result_summary = ext_payload.get('semantic_validation') or {}
                    if getattr(self, 'sequence_sha', None):
                        result_summary['sequence_sha'] = self.sequence_sha
                    completed_at = timezone.now()
                    if not self._save_run_for_active_claim(
                        simc_task,
                        run,
                        ('running',),
                        status='completed',
                        result_summary=result_summary,
                        completed_at=completed_at,
                    ):
                        return False
                    # The request-level Task remains running until every Run and,
                    # for attribute search, every server-generated round is terminal.
                    simc_task.current_status = 1
                    from botend.services.simc_task_result_storage import result_reference
                    simc_task.result_summary = json.dumps(result_reference([run]), ensure_ascii=False)
                    simc_task.error_detail = None
                    simc_task.completed_at = None
                    return self._save_task_fields(
                        simc_task,
                        ['current_status', 'result_summary', 'error_detail', 'completed_at'],
                    )
                else:
                    simc_task.refresh_from_db()
                    detail = str(simc_task.error_detail or '').strip()
                    if not detail:
                        ext_payload = self.parse_task_ext(simc_task.ext)
                        detail = str(ext_payload.get('simc_error_summary') or 'SimC execution failed')
                        simc_task.error_detail = detail
                        self._save_task_fields(simc_task, ['error_detail'])
                    completed_at = timezone.now()
                    if not self._save_run_for_active_claim(
                        simc_task,
                        run,
                        ('running',),
                        status='failed',
                        error_detail=detail,
                        completed_at=completed_at,
                    ):
                        return False

                    # Ensure task is marked as failed
                    simc_task.refresh_from_db()
                    if simc_task.current_status != 3:
                        self.mark_task_failed(simc_task, detail)
                    return False

            finally:
                self._active_run = None
                # Clean up temporary file
                if os.path.exists(simc_file_path):
                    os.remove(simc_file_path)

        except Exception as e:
            logger.error(f"[SimC Monitor] Error processing reference task {simc_task.id}: {str(e)}")

            # Only update THIS run while it is still owned by this Task claim.
            if run is not None:
                try:
                    self._save_run_for_active_claim(
                        simc_task,
                        run,
                        ('running',),
                        status='failed',
                        error_detail=str(e),
                        completed_at=timezone.now(),
                    )
                except Exception:
                    pass

            self.mark_task_failed(simc_task, "引用型任务处理异常", e)
            return False

    @staticmethod
    def _task_claim_is_current(simc_task, claimed_at):
        return SimcTask.objects.filter(
            pk=simc_task.pk,
            current_status=1,
            started_at=claimed_at,
            execution_owner=SimcTask.EXECUTION_OWNER_LOCAL,
        ).exists()

    def process_reference_task(self, simc_task):
        """Drain Runs and let the Worker own every attribute-search round."""
        claimed_at = simc_task.started_at or timezone.now()
        if simc_task.started_at is None:
            claimed = SimcTask.objects.filter(
                pk=simc_task.pk,
                current_status__in=(0, 1, 4),
                started_at__isnull=True,
                execution_owner__in=(SimcTask.EXECUTION_OWNER_UNASSIGNED,
                                     SimcTask.EXECUTION_OWNER_LOCAL),
            ).update(
                current_status=1,
                execution_owner=SimcTask.EXECUTION_OWNER_LOCAL,
                started_at=claimed_at,
                completed_at=None,
                modified_time=timezone.now(),
            )
            if claimed != 1:
                return False
            simc_task.current_status = 1
            simc_task.execution_owner = SimcTask.EXECUTION_OWNER_LOCAL
            simc_task.started_at = claimed_at
        self._active_claim_task_id = simc_task.pk
        self._active_claim_started_at = claimed_at
        if not self._task_claim_is_current(simc_task, claimed_at):
            return False
        if not SimulationRun.objects.filter(task=simc_task).exists():
            # Run initialization belongs to backend Task processing. Request
            # creation and Worker claim only create/claim the pending Task.
            from botend.services.simc_task_service import initialize_task_runs
            initialize_task_runs(
                simc_task,
                expected_started_at=claimed_at,
            )

        while True:
            runs = list(SimulationRun.objects.filter(
                task=simc_task, status='pending',
            ).order_by('sequence'))
            for run in runs:
                if not self._task_claim_is_current(simc_task, claimed_at):
                    return False
                try:
                    self.process_reference_run(simc_task, run)
                except Exception as exc:
                    logger.exception('[SimC Monitor] run %s failed unexpectedly', run.id)
                    self._save_run_for_active_claim(
                        simc_task,
                        run,
                        ('pending', 'running'),
                        status='failed',
                        error_detail=str(exc),
                        completed_at=timezone.now(),
                    )
                if not self._persist_reference_progress(simc_task):
                    return False
                if not self._task_claim_is_current(simc_task, claimed_at):
                    return False

            all_runs = list(SimulationRun.objects.filter(task=simc_task).order_by('sequence'))
            nonterminal = [run for run in all_runs if run.status not in ('completed', 'failed')]
            if nonterminal:
                released = SimcTask.objects.filter(
                    pk=simc_task.pk,
                    current_status=1,
                    started_at=claimed_at,
                ).update(
                    current_status=0,
                    started_at=None,
                    completed_at=None,
                    modified_time=timezone.now(),
                )
                if released == 1:
                    simc_task.current_status = 0
                    simc_task.started_at = None
                    simc_task.completed_at = None
                return False

            # Attribute optimization is a server workflow, not a browser polling
            # protocol.  Only a wholly successful highest round may advance.
            if simc_task.mode == 'attribute_sweep' and all_runs:
                current_round = max(run.round_number for run in all_runs)
                current_runs = [run for run in all_runs if run.round_number == current_round]
                if current_runs and all(run.status == 'completed' for run in current_runs):
                    try:
                        advancement = advance_attribute_search(
                            simc_task.id,
                            expected_started_at=claimed_at,
                        )
                    except ValueError as exc:
                        logger.error('[SimC Monitor] invalid attribute search task %s: %s', simc_task.id, exc)
                        with transaction.atomic():
                            now = timezone.now()
                            updated = SimcTask.objects.filter(
                                pk=simc_task.pk, current_status=1, started_at=claimed_at,
                            ).update(current_status=3, error_detail=str(exc), completed_at=now, modified_time=now)
                            if updated == 1:
                                terminalize_runs_for_failed_task(simc_task.pk, reason=str(exc), completed_at=now)
                        return False
                    if advancement.get('appended') or advancement.get('awaiting'):
                        simc_task.refresh_from_db()
                        continue
            break

        simc_task.refresh_from_db()
        if not self._task_claim_is_current(simc_task, claimed_at):
            return False
        all_runs = list(SimulationRun.objects.filter(task=simc_task).order_by('sequence'))
        succeeded = [run for run in all_runs if run.status == 'completed']
        failed = [run for run in all_runs if run.status == 'failed']
        from botend.services.simc_task_result_storage import candidate_references, result_reference
        analysis = {
            **(simc_task.analysis_result if isinstance(simc_task.analysis_result, dict) else {}),
            'total': len(all_runs), 'succeeded': len(succeeded), 'failed': len(failed),
            'failed_candidates': [
                {'run_id': run.id, 'candidate_key': run.candidate_key,
                 'candidate_label': run.candidate_label, 'error': run.error_detail or ''}
                for run in failed
            ],
            'candidates': candidate_references(all_runs),
        }
        simc_task.analysis_result = analysis
        if simc_task.completed_at is None:
            simc_task.completed_at = timezone.now()
        if simc_task.mode == 'attribute_sweep' and failed:
            simc_task.current_status = 3
            simc_task.error_detail = '属性寻优当前轮存在失败候选，搜索未完成'
        elif succeeded:
            simc_task.current_status = 2
            simc_task.error_detail = None
            # Results live once in Run; API consumers already read these Runs.
            summary_payload = result_reference(all_runs)
            simc_task.result_summary = json.dumps(summary_payload, ensure_ascii=False)
        else:
            simc_task.current_status = 3
            simc_task.error_detail = '; '.join(
                filter(None, (run.error_detail for run in failed))
            ) or '所有候选执行失败'
        updated = SimcTask.objects.filter(
            pk=simc_task.pk,
            current_status=1,
            started_at=claimed_at,
        ).update(
            current_status=simc_task.current_status,
            error_detail=simc_task.error_detail,
            result_summary=simc_task.result_summary,
            analysis_result=simc_task.analysis_result,
            completed_at=simc_task.completed_at,
            modified_time=timezone.now(),
        )
        return updated == 1 and bool(succeeded) and not (
            simc_task.mode == 'attribute_sweep' and failed
        )

    def process_simc_task(self, simc_task, already_claimed=False):
        """
        处理单个SimC任务。
        ``already_claimed`` 供独立 Worker 使用：Worker 负责原子领取，Monitor 只负责执行。
        """
        try:
            if (getattr(simc_task, 'mode_params', None) or {}).get('sequence_sha') != getattr(self, 'sequence_sha', None):
                return False
            if not already_claimed:
                claimed_at = timezone.now()
                claimed = SimcTask.objects.filter(
                    id=simc_task.id,
                    is_active=True,
                    current_status=0,
                    execution_owner__in=(SimcTask.EXECUTION_OWNER_UNASSIGNED,
                                         SimcTask.EXECUTION_OWNER_LOCAL),
                ).update(
                    current_status=1,
                    execution_owner=SimcTask.EXECUTION_OWNER_LOCAL,
                    started_at=claimed_at,
                    completed_at=None,
                    modified_time=claimed_at,
                )
                if claimed != 1:
                    logger.info(f"[SimC Monitor] Task {simc_task.id} was already claimed or no longer pending, skip")
                    return False
            simc_task.refresh_from_db()
            if simc_task.execution_owner != SimcTask.EXECUTION_OWNER_LOCAL:
                logger.info('[SimC Monitor] Task %s is owned by %s execution',
                            simc_task.id, simc_task.execution_owner or 'unassigned')
                return False
            self._active_claim_task_id = simc_task.pk
            self._active_claim_started_at = simc_task.started_at
            # Binary maintenance belongs exclusively to the configured daily
            # maintenance window.  Claimed work may only use the ready binary.
            if not self.simc_path or not os.path.isfile(self.simc_path):
                self.mark_task_failed(simc_task, 'SimC 二进制不可用；请等待每日维护窗口完成编译')
                return False
            self.clear_simc_error_details(simc_task)
            if not self._save_task_fields(simc_task, ['ext']):
                return False

            # 引用型任务：新架构，动态 Composer + SimulationRun
            if self.is_reference_task(simc_task):
                return self.process_reference_task(simc_task)

            # ── All non-reference tasks rejected ──
            self.mark_task_failed(
                simc_task,
                '只支持完整引用型任务',
                Exception('任务必须包含完整的六个引用字段（profile/template/apl + versions）')
            )
            return False

        except Exception as e:
            logger.error(f"[SimC Monitor] Error processing task {simc_task.id}: {str(e)}")
            self.mark_task_failed(simc_task, "任务处理失败", e)
            return False

    def build_attribute_test_points(self, total_value, base_value, requested_step):
        """Build an exact requested-step two-stat curve, retaining endpoints and baseline.

        Attribute optimization promises a fixed rating step.  Do not silently resample
        a dense curve into arbitrary values: that makes both the displayed candidate
        points and the optimization conclusion untruthful.
        """
        try:
            total = max(0, int(total_value))
            baseline = min(total, max(0, int(base_value)))
            step = max(1, int(requested_step))
        except (TypeError, ValueError):
            return [0]
        points = list(range(0, total + 1, step))
        if points[-1] != total:
            points.append(total)
        return sorted(set(points + [baseline]) )

    def ensure_regular_result_file(self, simc_task):
        """Allocate the one report filename a regular SimC task is allowed to use."""
        current = str(simc_task.result_file or '').strip()
        if current.endswith('.html') and '\n' not in current and '/' not in current and '\\' not in current:
            return current
        result_file = f'simc_task_{simc_task.id}.html'
        simc_task.result_file = result_file
        simc_task.save(update_fields=['result_file', 'modified_time'])
        return result_file

    @staticmethod
    def ensure_result_file_directive(simc_code, result_file):
        """Render exactly one task-owned HTML output directive into SimC input."""
        result_file = str(result_file or '').strip()
        if not result_file.endswith('.html') or '/' in result_file or '\\' in result_file:
            raise ValueError('SimC任务结果文件名无效')
        code = str(simc_code or '')
        code = code.replace('{result_file}', result_file)
        lines = [line for line in code.splitlines() if not re.match(r'^\s*html\s*=', line, re.IGNORECASE)]
        lines.append(f'html={result_file}')
        return '\n'.join(lines).strip()

    @staticmethod
    def validate_simulation_semantics(
            stdout_text, *, report_html='', extract_gear_ratings=False):
        """Reject reports that technically finish but never execute a real rotation."""
        text = str(stdout_text or '')
        report_text = html.unescape(re.sub(r'<[^>]+>', ' ', str(report_html or '')))
        report_errors = list(dict.fromkeys(
            match.group(0).strip()
            for match in re.finditer(
                r"Player\s+'[^']+'\s+attempting to use Action\s+'[^']+'\s+"
                r"\([0-9]+\)\s+with invalid (?:main|off)-hand weapon type\s+'[^']+'\.?",
                report_text,
                flags=re.IGNORECASE,
            )
        ))
        # 限定首个玩家，避免将目标或其他玩家的输出计入当前角色。
        player = re.search(r'(?m)^Player:', text)
        player_text = re.split(r'(?m)^(?:Player|Targets?|Enemy):', text[player.end():] if player else text,
                               maxsplit=1)[0]
        # 宠物动作属于玩家循环，但宠物的独立摘要不能替代玩家 DPS。
        dps_text = re.split(r'(?m)^\s*(?:Player|Targets?|Pet|Enemy|Raid):', player_text, maxsplit=1)[0]
        dps_match = re.search(r'\bDPS=([^\s,;]*)', dps_text)
        try:
            dps = float(dps_match[1]) if dps_match else 0.0
        except ValueError:
            dps = 0.0
        invalid_dps = bool(dps_match and (not math.isfinite(dps) or dps <= 0))
        # 主摘要表首列为 DPS，忽略后续目标表、技能明细和其他列的非有限值。
        summary = re.search(
            r'<tr\b[^>]*>\s*<th\b[^>]*>\s*DPS\s*</th>(?:(?!</tr>).)*</tr>\s*'
            r'(?:</thead>\s*)?(?:<tbody\b[^>]*>\s*)?<tr\b[^>]*>\s*<td\b[^>]*>\s*([^<]*)</td>',
            str(report_html or ''), re.I | re.S,
        )
        if summary and re.fullmatch(r'[+-]?(?:inf(?:inity)?|nan)', summary[1].strip(), re.I):
            invalid_dps = True
        dps_error_match = re.search(
            r'\bDPS-Error=([0-9]+(?:\.[0-9]+)?)/([0-9]+(?:\.[0-9]+)?)%',
            dps_text,
            flags=re.IGNORECASE,
        )
        action_rows = re.findall(
            r'^\s{2,}([a-z][a-z0-9_]*)\s+Count=.*?\bpDPS=\s*([0-9]+)',
            player_text,
            flags=re.IGNORECASE | re.MULTILINE,
        )
        ignored = ('auto_attack', 'charge_impact', 'potion', 'blood_fury')
        non_auto_dps = sum(
            int(value) for name, value in action_rows
            if not name.lower().startswith(ignored) and int(value) > 0
        )
        declared_action_lists = set(re.findall(
            r'^\s*Priorities \(actions\.([a-z][a-z0-9_]*)\):\s*$',
            player_text,
            flags=re.IGNORECASE | re.MULTILINE,
        ))
        default_priority_match = re.search(
            r'^\s*Priorities \(actions\.default\):\s*$([\s\S]*?)(?=^\s*Priorities \(actions\.|^\s*Actions:|\Z)',
            player_text,
            flags=re.IGNORECASE | re.MULTILINE,
        )
        default_priority_text = default_priority_match.group(1) if default_priority_match else ''
        dispatch_lists = []
        talent_dispatch_lists = []
        for action_list, condition in re.findall(
            r'run_action_list,name=([a-z][a-z0-9_]*)(?:,([^/\n]*))?',
            default_priority_text,
            flags=re.IGNORECASE,
        ):
            name = action_list.lower()
            if name not in dispatch_lists:
                dispatch_lists.append(name)
            if 'talent.' in condition.lower() and name not in talent_dispatch_lists:
                talent_dispatch_lists.append(name)
        declared_action_list_names = {value.lower() for value in declared_action_lists}
        active_dispatch_lists = [
            name for name in dispatch_lists
            if name in declared_action_list_names
        ]
        unresolved_action_lists = [
            name for name in talent_dispatch_lists
            if name not in declared_action_list_names
        ]
        # A profile may legitimately select a non-talent sibling branch (for
        # example a hero-tree branch or a generic single-target/AOE branch)
        # while its talent-gated alternatives remain undeclared.  Only reject
        # the result when none of the dispatched branches exists in the report.
        missing_talent_dispatch = bool(dispatch_lists and not active_dispatch_lists)
        valid = bool(
            dps_match and not invalid_dps and non_auto_dps > 0
            and not missing_talent_dispatch and not report_errors
        )
        failure_type = ''
        reason = ''
        if not valid:
            if invalid_dps:
                failure_type = 'non_finite_dps'
                reason = 'SimC 玩家 DPS 无效，必须为大于零的有限数值'
            elif report_errors:
                failure_type = 'invalid_weapon_action'
                reason = 'SimC报告包含武器类型不兼容的技能错误：' + '；'.join(report_errors)
            elif missing_talent_dispatch:
                failure_type = 'talent_apl_dispatch'
                reason = (
                    'SimC结果语义无效：英雄天赋未进入任何有效 APL 分流；'
                    '当前天赋码可能与 SimC 天赋树版本不兼容。未激活列表: '
                    + ', '.join(unresolved_action_lists)
                )
            else:
                failure_type = 'auto_attack_only'
                reason = 'SimC结果语义无效：只有自动攻击，未执行有效技能循环'
        gear_ratings = {}
        if report_html and extract_gear_ratings:
            from botend.services.simc_result_analysis import parse_simc_html_report
            gear_ratings = parse_simc_html_report(str(report_html)).get('gear_ratings') or {}
        banners = re.findall(
            r'(?m)^(?:Nothing to sim! )?SimulationCraft [^\r\n]*?World of Warcraft (\d+\.\d+\.\d+\.\d+) (Live|PTR)\b([^\r\n]*)',
            text)
        evidence = {}
        if len(banners) == 1:
            build, branch, tail = banners[0]
            revision = re.search(r'\bgit build \S+ ([a-fA-F0-9]{7,40})(?=[,)\s]|$)', tail)
            if revision:
                evidence['simc_identity'] = dict(build=build, ptr=branch == 'PTR', revision=revision[1].lower())
        return {
            **evidence,
            'valid': valid,
            'dps': 0.0 if invalid_dps else dps,
            'dps_error': float(dps_error_match.group(1)) if dps_error_match else None,
            'dps_error_pct': float(dps_error_match.group(2)) if dps_error_match else None,
            'non_auto_dps': non_auto_dps,
            'action_row_count': len(action_rows),
            'failure_type': failure_type,
            'unresolved_action_lists': unresolved_action_lists,
            'report_errors': report_errors,
            'reason': reason,
            'gear_ratings': gear_ratings,
        }

    @staticmethod
    def persist_semantic_validation(simc_task, validation):
        try:
            manifest = json.loads(simc_task.ext) if simc_task.ext else {}
        except (TypeError, ValueError):
            manifest = {}
        if not isinstance(manifest, dict):
            manifest = {}
        manifest['semantic_validation'] = validation
        simc_task.ext = json.dumps(manifest, ensure_ascii=False)
        simc_task.result_summary = json.dumps(validation, ensure_ascii=False)
        simc_task.save(update_fields=['ext', 'result_summary'])

    def _persist_claimed_semantic_validation(self, simc_task, validation):
        try:
            manifest = json.loads(simc_task.ext) if simc_task.ext else {}
        except (TypeError, ValueError):
            manifest = {}
        if not isinstance(manifest, dict):
            manifest = {}
        manifest['semantic_validation'] = validation
        simc_task.ext = json.dumps(manifest, ensure_ascii=False)
        simc_task.result_summary = json.dumps(validation, ensure_ascii=False)
        return self._save_task_fields(simc_task, ['ext', 'result_summary'])

    @staticmethod
    def runtime_threads(simc_task):
        """Cap one SimC process while reserving at least one available CPU for web/DB."""
        params = getattr(simc_task, 'simulation_params', None)
        try:
            available = len(os.sched_getaffinity(0))
        except (AttributeError, OSError):
            available = os.cpu_count() or 1
        hardware_limit = max(1, available - 1)
        raw_requested = params.get('threads') if isinstance(params, dict) else None
        try:
            requested = int(raw_requested) if raw_requested is not None else hardware_limit
        except (TypeError, ValueError):
            requested = 1
        requested = max(1, requested)
        configured_limit = (getattr(settings, 'SIMC_CONFIG', {}) or {}).get('runtime_max_threads')
        try:
            configured_limit = int(configured_limit) if configured_limit is not None else hardware_limit
        except (TypeError, ValueError):
            configured_limit = hardware_limit
        return min(requested, hardware_limit, max(1, configured_limit))

    def execute_simc_command(self, simc_file_path, simc_task, result_file_name=None, run=None):
        """
        执行SimC命令
        :param simc_file_path: SimC文件路径
        :param simc_task: SimcTask对象
        :param result_file_name: 自定义结果文件名（可选）
        :return: 执行是否成功
        """
        try:
            
            # SimC resolves an `html=` inside an absolute input profile relative to that
            # profile, not `cwd`. Force the task-owned absolute output path on the
            # command line; this overrides the profile directive and is the exact file
            # verified below.
            active_run = run or getattr(self, '_active_run', None)
            if active_run is not None:
                from botend.services.simc_artifacts import result_filename_for_run
                target_result_file = result_filename_for_run(simc_task, active_run) or ''
            else:
                target_result_file = str(result_file_name or simc_task.result_file or '').strip()
            if (
                not target_result_file
                or not target_result_file.endswith('.html')
                or os.path.basename(target_result_file) != target_result_file
                or '/' in target_result_file
                or '\\' in target_result_file
                or '\n' in target_result_file
            ):
                raise RuntimeError('SimC任务未配置唯一 HTML 结果文件')
            result_file_path = os.path.join(self.result_path, target_result_file)
            if os.path.isfile(result_file_path):
                os.remove(result_file_path)
            if not simc_task.backend_id:
                raise RuntimeError('SimC任务未绑定执行后端')
            backend = simc_task.backend
            binary_path = str(backend.simc_path or '').strip()
            if (getattr(simc_task, 'mode_params', None) or {}).get('sequence_sha'):
                from botend.services.simc_sequence import digest
                if getattr(self, 'sequence_sha', None) != simc_task.mode_params['sequence_sha'] or digest(self.simc_path) != self.sequence_sha:
                    raise RuntimeError('专用引擎与冻结的执行凭据不符')
                binary_path = self.simc_path
            if not binary_path or not os.path.isfile(binary_path) or not os.access(binary_path, os.X_OK):
                raise RuntimeError(f'SimC后端不可用: {backend.identifier}')
            cmd = [
                binary_path,
                simc_file_path,
                f'html={result_file_path}',
                f'threads={self.runtime_threads(simc_task)}',
            ]
            
            logger.info(f"[SimC Monitor] Executing command: {' '.join(cmd)}")
            
            process = subprocess.Popen(
                cmd,
                cwd=self.result_path,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=simc_process_env(),
            )

            def stop_process():
                if process.poll() is None:
                    process.terminate()
                try:
                    return process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    return process.communicate()

            deadline = time.monotonic() + 300
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    stop_process()
                    raise subprocess.TimeoutExpired(cmd, 300)
                try:
                    stdout, stderr = process.communicate(timeout=min(1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    if not self._active_task_claim_is_current(simc_task):
                        stop_process()
                        logger.info(
                            '[SimC Monitor] Stopped cancelled SimC process for task %s',
                            simc_task.id,
                        )
                        return False
            result = subprocess.CompletedProcess(
                cmd, process.returncode, stdout=stdout, stderr=stderr,
            )
            
            combined_output = f'{result.stdout or ""}\n{result.stderr or ""}'
            if "SimulationCraft has not been built with PTR data" in combined_output:
                raise RuntimeError('当前 SimC 二进制不支持 PTR 数据，已拒绝按 Live 静默执行')

            if result.returncode == 0:
                logger.info(f"[SimC Monitor] SimC execution successful for task {simc_task.id}")
                if result.stdout:
                    logger.debug(f"[SimC Monitor] SimC output: {result.stdout[:500]}...")  # 只记录前500字符
                
                # A successful SimC process is not a successful task without this
                # task's explicitly requested report. Never borrow a stale/latest HTML.
                if not os.path.isfile(result_file_path):
                    raise RuntimeError(f'SimC未生成预期结果文件: {target_result_file}')

                with open(result_file_path, 'r', encoding='utf-8', errors='replace') as report_stream:
                    report_html = report_stream.read()
                semantic_validation = self.validate_simulation_semantics(
                    result.stdout,
                    report_html=report_html,
                    extract_gear_ratings=bool(
                        active_run
                        and isinstance(active_run.candidate_params, dict)
                        and active_run.candidate_params.get('candidate_type')
                        == 'attribute_baseline_probe'
                    ),
                )
                if active_run is not None:
                    from botend.services.simc_equipment_effect_validation import (
                        is_equipment_effect_candidate, validate_equipment_effect_report,
                    )
                    if is_equipment_effect_candidate(active_run.candidate_params):
                        from simc_equipment_control import extract_native_proof
                        try:
                            with open(simc_file_path, encoding='utf-8') as prepared_stream:
                                native_proof = extract_native_proof(prepared_stream.read())
                        except ValueError:
                            native_proof = {}
                        except OSError:
                            native_proof = None  # Legacy direct calls have no prepared input.
                        semantic_validation['equipment_effect_validation'] = validate_equipment_effect_report(
                            report_html, active_run.candidate_params, native_proof=native_proof,
                        )
                if not self._persist_claimed_semantic_validation(simc_task, semantic_validation):
                    return False
                if not semantic_validation['valid']:
                    summary = semantic_validation.get('reason') or 'SimC结果语义校验失败'
                    self.save_simc_error_details(simc_task, summary, stdout_text=result.stdout)
                    simc_task.error_detail = summary
                    self._save_task_fields(simc_task, ['ext', 'error_detail'])
                    logger.error('[SimC Monitor] Task %s semantic validation failed: %s', simc_task.id, summary)
                    return False

                if target_result_file != simc_task.result_file:
                    simc_task.result_file = target_result_file
                    if not self._save_task_fields(simc_task, ['result_file']):
                        return False
                if not self._active_task_claim_is_current(simc_task):
                    return False
                if isinstance(simc_task, SimcTask):
                    from botend.services.simc_artifacts import upsert_task_html_artifact
                    artifact = upsert_task_html_artifact(
                        simc_task,
                        target_result_file,
                        run=active_run,
                    )
                    if artifact is None:
                        raise RuntimeError('SimC结果文件未通过任务产物安全校验')
                try:
                    from botend.interface.ossupload import ossUpload
                    upload_success = ossUpload(result_file_path)
                    if upload_success:
                        logger.info(f"[SimC Monitor] Result file {target_result_file} uploaded to OSS successfully for task {simc_task.id}")
                    else:
                        logger.error(f"[SimC Monitor] Failed to upload result file {target_result_file} to OSS for task {simc_task.id}")
                except Exception as e:
                    logger.error(f"[SimC Monitor] Error uploading result file to OSS: {str(e)}")

                return True
            else:
                logger.error(f"[SimC Monitor] SimC execution failed for task {simc_task.id}")
                logger.error(f"[SimC Monitor] Return code: {result.returncode}")
                
                # Error details belong to error_detail/ext. result_file remains a
                # task-owned HTML filename so retries and diagnostics stay valid.
                error_info = f"SimC执行失败\n返回码: {result.returncode}\n"
                if result.stderr:
                    logger.error(f"[SimC Monitor] Error output: {result.stderr}")
                    error_info += f"错误输出: {result.stderr}\n"
                if result.stdout:
                    error_info += f"标准输出: {result.stdout}\n"
                
                summary = f"SimC执行失败（返回码: {result.returncode}）"
                if getattr(self, 'sequence_sha', None):
                    if 'LM_INCOMPLETE:' in combined_output:
                        summary = '序列未完成，已触发保护截止，请缩短编排'
                    elif 'LM_EMPTY:' in combined_output:
                        summary = '本轮没有经过有效战斗时间，请检查技能是否可用或添加等待'
                simc_task.error_detail = (summary + '\n' if getattr(self, 'sequence_sha', None) else '') + error_info
                self.save_simc_error_details(
                    simc_task,
                    summary=summary,
                    return_code=result.returncode,
                    stderr_text=result.stderr,
                    stdout_text=result.stdout
                )
                self._save_task_fields(simc_task, ['error_detail', 'ext'])
                return False
                
        except subprocess.TimeoutExpired:
            error_info = f"SimC执行超时\n任务ID: {simc_task.id}\n超时时间: 300秒"
            logger.error(f"[SimC Monitor] SimC execution timeout for task {simc_task.id}")
            simc_task.error_detail = error_info
            self.save_simc_error_details(
                simc_task,
                summary="SimC执行超时（300秒）"
            )
            self._save_task_fields(simc_task, ['error_detail', 'ext'])
            return False
        except Exception as e:
            error_info = f"SimC执行异常\n任务ID: {simc_task.id}\n异常信息: {str(e)}"
            logger.error(f"[SimC Monitor] Error executing SimC command: {str(e)}")
            simc_task.error_detail = error_info
            self.save_simc_error_details(
                simc_task,
                summary="SimC执行异常",
                stderr_text=str(e)
            )
            self._save_task_fields(simc_task, ['error_detail', 'ext'])
            return False


    def check_status(self, result):
        """
        检查请求状态
        :param result: 请求结果
        :return: 状态检查结果
        """
        return True

    def resolve_data(self, result):
        """
        处理返回的内容
        :param result: 返回内容
        :return: 处理结果
        """
        return True

    def trigger_webhook(self):
        """
        触发webhook
        :return: 触发结果
        """
        return True
    
    def parse_selected_attributes(self, ext_data):
        """
        解析选中的属性组合
        :param ext_data: 扩展信息字符串，单个属性组合名称（如'crit_versatility'）
        :return: 选中的属性列表
        """
        try:
            if not ext_data:
                return []
            
            # ext_data是单个属性组合字符串，如"crit_versatility"
            combination = ext_data.strip()
            
            # 属性组合映射
            combination_map = {
                'crit_mastery': ['gear_crit', 'gear_mastery'],
                'crit_haste': ['gear_crit', 'gear_haste'],
                'crit_versatility': ['gear_crit', 'gear_versatility'],
                'mastery_haste': ['gear_mastery', 'gear_haste'],
                'mastery_versatility': ['gear_mastery', 'gear_versatility'],
                'haste_versatility': ['gear_haste', 'gear_versatility'],
                'haste_mastery': ['gear_haste', 'gear_mastery']
            }
            
            # 获取选中的属性
            if combination in combination_map:
                return combination_map[combination]
            else:
                logger.warning(f"[SimC Monitor] Unknown attribute combination: {combination}")
                return []
            
        except Exception as e:
            logger.error(f"[SimC Monitor] Error parsing selected attributes: {str(e)}")
            return []

    def parse_task_ext(self, ext_data):
        if not ext_data:
            return {}
        if isinstance(ext_data, dict):
            return ext_data
        text = str(ext_data).strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
            return {}
        except Exception:
            return {'selected_attributes': text}
    
    def get_base_attributes(self, simc_profile):
        """
        获取基础属性值
        :param simc_profile: SimcProfile对象
        :return: 属性字典
        """
        def _value(field):
            try:
                return int(getattr(simc_profile, field, 0) or 0)
            except (TypeError, ValueError):
                return 0

        return {
            'gear_strength': _value('gear_strength'),
            'gear_crit': _value('gear_crit'),
            'gear_haste': _value('gear_haste'),
            'gear_mastery': _value('gear_mastery'),
            'gear_versatility': _value('gear_versatility'),
        }

    def select_template_by_spec(self, spec, player_config_mode=None):
        from botend.models import SimcContentTemplate
        spec_value = str(spec or '').strip().lower()
        import_mode = str(player_config_mode or '').strip().lower()

        queryset = SimcContentTemplate.objects.filter(
            is_active=True,
        ).order_by('id')
        return self._select_template_from_queryset(queryset, spec_value, player_config_mode=import_mode)

    @staticmethod
    def _is_executable_base_template(template):
        """Return whether a base template declares a real SimC player.

        # Attribute-only profiles need an explicit player header in the base
        # template, but do not require a persisted gear block.  Battle.net and
        # manual-equipment modes supply it through {player_config}.
        """
        content = str(getattr(template, 'content', '') or getattr(template, 'template_content', '') or '')
        return bool(re.search(
            r'^\s*(?:warrior|paladin|hunter|rogue|priest|deathknight|shaman|mage|warlock|monk|druid|demonhunter|evoker)\s*=',
            content, re.IGNORECASE | re.MULTILINE,
        ))

    def _select_template_from_queryset(self, queryset, spec_value, player_config_mode=None):
        rows = list(queryset)
        if not rows:
            return None
        # An armory directive imports a complete player, therefore it does not
        # need a template-owned player header.  It still needs the active base
        # template for shared encounter options and the selected default APL.
        if str(player_config_mode or '').strip().lower() == 'battlenet':
            usable_rows = rows
        else:
            usable_rows = [tpl for tpl in rows if self._is_executable_base_template(tpl)]
        if not usable_rows:
            logger.error('[SimC Monitor] 没有包含玩家块和装备基线的可执行基础模板')
            return None
        if len(usable_rows) != len(rows):
            skipped = [str(getattr(tpl, 'id', '')) for tpl in rows if tpl not in usable_rows]
            logger.warning('[SimC Monitor] 跳过非可执行基础模板: %s', ', '.join(skipped))
        if spec_value:
            for tpl in usable_rows:
                spec_field = str(getattr(tpl, 'spec', '') or '').strip().lower()
                if not spec_field:
                    continue
                if spec_field == spec_value:
                    return tpl
                candidates = [s.strip() for s in spec_field.split(',') if s.strip()]
                if spec_value in candidates:
                    return tpl

        for tpl in usable_rows:
            spec_field = str(getattr(tpl, 'spec', '') or '').strip().lower()
            if not spec_field:
                continue
            candidates = [s.strip() for s in spec_field.split(',') if s.strip()]
            if 'default' in candidates or 'all' in candidates or '*' in candidates:
                return tpl
        return None

    def _get_class_by_spec(self, spec):
        """Return SimC class slug by spec slug used in the dashboard selector."""
        spec = str(spec or '').strip().lower()
        spec_to_class = {
            'arms': 'warrior', 'fury': 'warrior', 'protection': 'warrior', 'protection_warrior': 'warrior',
            'havoc': 'demonhunter', 'vengeance': 'demonhunter',
            'balance': 'druid', 'feral': 'druid', 'guardian': 'druid', 'restoration': 'druid',
            'devastation': 'evoker', 'preservation': 'evoker', 'augmentation': 'evoker',
            'beast_mastery': 'hunter', 'marksmanship': 'hunter', 'survival': 'hunter',
            'arcane': 'mage', 'fire': 'mage', 'frost': 'mage',
            'brewmaster': 'monk', 'mistweaver': 'monk', 'windwalker': 'monk',
            'holy': 'priest', 'discipline': 'priest', 'shadow': 'priest',
            'retribution': 'paladin',
            'assassination': 'rogue', 'outlaw': 'rogue', 'subtlety': 'rogue',
            'elemental': 'shaman', 'enhancement': 'shaman', 'restoration_shaman': 'shaman',
            'affliction': 'warlock', 'demonology': 'warlock', 'destruction': 'warlock',
            'blood': 'deathknight', 'frost_dk': 'deathknight', 'unholy': 'deathknight',
        }
        return spec_to_class.get(spec, '')

    def apply_template(self, template_content, task_config):
        """
        新版模板渲染：接收模板内容和任务配置字典，生成SimC代码。
        
        :param template_content: 模板原始内容（包含 {spec}, {fight_style} 等占位符）
        :param task_config: SimcTask.ext 解析后的字典，包含所有运行时配置
        :return: 渲染后的SimC代码字符串
        """
        if not template_content:
            raise Exception("模板内容为空")
        if not task_config:
            task_config = {}
        
        simc_code = str(template_content)
        
        # 替换基础占位符
        simc_code = simc_code.replace('{fight_style}', str(task_config.get('fight_style', 'Patchwerk')))
        simc_code = simc_code.replace('{time}', str(task_config.get('time', 300)))
        simc_code = simc_code.replace('{target_count}', str(task_config.get('target_count', 1)))
        simc_code = simc_code.replace('{spec}', str(task_config.get('spec', 'fury')))
        simc_code = simc_code.replace('{talent}', str(task_config.get('talent', '')))
        
        # 处理 {player_config} 占位符：这里只拼“玩家信息块”，不接受完整 simc
        player_config_mode = task_config.get('player_import_mode') or task_config.get('player_config_mode', 'manual_equipment')
        if player_config_mode == 'equipment':
            player_config_mode = 'manual_equipment'

        # Manual and attribute exports are complete player blocks. Keep the template's
        # runtime/APL options, but drop fields owned by its placeholder actor. Attribute
        # tasks then append their candidate rating overrides to the frozen player block.
        if player_config_mode in ('manual_equipment', 'attribute_only'):
            player_equipment = str(task_config.get('player_equipment', '')).strip()
            if player_config_mode == 'attribute_only' and not player_equipment:
                raise ValueError('属性模拟缺少冻结的玩家装备基线')
            placeholder_count = simc_code.count('{player_config}')
            if placeholder_count != 1:
                raise ValueError('玩家模板中的 {player_config} 必须恰好一个')
            placeholder_pos = simc_code.find('{player_config}')
            prefix = simc_code[:placeholder_pos]
            suffix = simc_code[placeholder_pos + len('{player_config}'):]
            template_player_field = re.compile(
                r'^\s*(?:'
                r'warrior|paladin|hunter|rogue|priest|deathknight|shaman|mage|warlock|monk|druid|demonhunter|evoker|'
                r'source|spec|level|race|role|position|talents|'
                r'head|neck|shoulder|shoulders|back|chest|wrist|wrists|hands|waist|legs|feet|finger1|finger2|trinket1|trinket2|main_hand|off_hand|'
                r'gear_[a-z0-9_]+'
                r')\s*=',
                flags=re.IGNORECASE,
            )
            retained_prefix = '\n'.join(
                line for line in prefix.splitlines()
                if not template_player_field.match(line)
            ).strip()
            retained_suffix = '\n'.join(
                line for line in suffix.splitlines()
                if not template_player_field.match(line)
            ).strip()
            parts = ['{player_config}']
            if retained_prefix:
                parts.append(retained_prefix)
            if retained_suffix:
                parts.append(retained_suffix)
            simc_code = '\n'.join(parts)

        # ``armory`` is itself a complete SimC player import. Combining it with any
        # template-owned player option silently overrides the live character (for
        # example level=80 or an empty talents= after a level-90 Armory import).
        # Keep only global runtime options and the selected APL from the template.
        if player_config_mode == 'battlenet':
            battlenet_player_field = re.compile(
                r'^\s*(?:'
                r'warrior|paladin|hunter|rogue|priest|deathknight|shaman|mage|warlock|monk|druid|demonhunter|evoker|'
                r'source|spec|level|race|role|position|talents|'
                r'potion|flask|food|augmentation|temporary_enchant|'
                r'head|neck|shoulder|shoulders|back|chest|wrist|wrists|hands|waist|legs|feet|finger1|finger2|trinket1|trinket2|main_hand|off_hand|'
                r'gear_[a-z0-9_]+'
                r')\s*=',
                flags=re.IGNORECASE,
            )
            simc_code = '\n'.join(
                line for line in simc_code.splitlines()
                if not battlenet_player_field.match(line)
            )

        if player_config_mode == 'battlenet':
            region = str(task_config.get('battlenet_region', '')).strip().lower()
            realm = str(task_config.get('battlenet_realm', '')).strip()
            character = str(task_config.get('battlenet_character', '')).strip()
            if not region or not realm or not character:
                raise ValueError('Battle.net 导入缺少 region/realm/character')
            # ``armory`` creates the player actor, so it must precede all options
            # scoped to that imported player (source/level/role/consumables, etc.).
            # Base templates commonly put {player_config} after those options because
            # attribute/manual modes already have a template actor; leaving that order
            # in armory mode makes SimC parse them as unknown global options.
            simc_code = simc_code.replace('{player_config}', '')
            simc_code = f'armory={region},{realm},{character}\n{simc_code.lstrip()}'
            simc_code = simc_code.replace('{gear_crit}', '')
            simc_code = simc_code.replace('{gear_haste}', '')
            simc_code = simc_code.replace('{gear_mastery}', '')
            simc_code = simc_code.replace('{gear_versatility}', '')
        elif player_config_mode == 'manual_equipment':
            # 手动装备模式：只插入权威已装备区；背包/周常候选不得参与执行。
            player_equipment = authoritative_player_baseline(task_config.get('player_equipment', ''))
            simc_code = simc_code.replace('{player_config}', player_equipment)
            simc_code = simc_code.replace('{gear_crit}', '')
            simc_code = simc_code.replace('{gear_haste}', '')
            simc_code = simc_code.replace('{gear_mastery}', '')
            simc_code = simc_code.replace('{gear_versatility}', '')
        elif player_config_mode == 'attribute_only':
            # SimC treats gear_*_rating as final rating overrides. Keep one frozen
            # real player/equipment block for every candidate, remove prior overrides,
            # then append this task's talent and rating values.
            player_equipment = validate_player_baseline(task_config.get('player_equipment', ''))
            overridden_field = re.compile(
                r'^\s*(?:talents|talent|gear_strength|gear_(?:crit|haste|mastery|versatility)(?:_rating)?)\s*=',
                flags=re.IGNORECASE,
            )
            frozen_player = '\n'.join(
                line for line in player_equipment.splitlines()
                if not overridden_field.match(line)
            ).strip()
            attribute_lines = []
            talent = str(task_config.get('talent', '')).strip()
            if talent:
                attribute_lines.append(f'talents={talent}')
            # Attribute optimization searches the four secondary ratings.  It
            # must not replace the primary stat with the legacy profile value
            # (especially zero); the equipment block remains authoritative.
            for field in ('crit', 'haste', 'mastery', 'versatility'):
                value = task_config.get(f'gear_{field}')
                if value not in (None, ''):
                    # These are player-scoped SimC stats. Bare ``crit_rating`` is
                    # parsed as an unknown global option and silently ignored.
                    attribute_lines.append(f'gear_{field}_rating={value}')
            simc_code = simc_code.replace(
                '{player_config}',
                '\n'.join(part for part in (frozen_player, '\n'.join(attribute_lines)) if part),
            )
            simc_code = simc_code.replace('{gear_crit}', '')
            simc_code = simc_code.replace('{gear_haste}', '')
            simc_code = simc_code.replace('{gear_mastery}', '')
            simc_code = simc_code.replace('{gear_versatility}', '')
        else:
            raise ValueError(f'不支持的玩家信息导入方式: {player_config_mode}')
        
        # 处理 {action_list} 占位符
        override_action_list = str(task_config.get('override_action_list', '')).strip()
        simc_code = simc_code.replace('{action_list}', override_action_list)
        
        # 清理空行：连续多个空行合并为一个
        simc_code = re.sub(r'\n{3,}', '\n\n', simc_code)
        simc_code = simc_code.strip()
        result_file = task_config.get('result_file')
        if result_file not in (None, ''):
            simc_code = self.ensure_result_file_directive(simc_code, result_file)
        return simc_code

    @staticmethod
    def build_final_config_validation(simc_code):
        """Build a non-sensitive structural audit of the exact rendered input."""
        import hashlib

        text = str(simc_code or '')
        actor_pattern = r'^\s*(?:warrior|paladin|hunter|rogue|priest|deathknight|shaman|mage|warlock|monk|druid|demonhunter|evoker)\s*='
        equipment_pattern = r'^\s*(?:head|neck|shoulder|shoulders|back|chest|wrist|wrists|hands|waist|legs|feet|finger1|finger2|trinket1|trinket2|main_hand|off_hand)\s*='
        return {
            'char_count': len(text),
            'line_count': len(text.splitlines()),
            'sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
            'actor_count': len(re.findall(actor_pattern, text, flags=re.IGNORECASE | re.MULTILINE)),
            'spec_count': len(re.findall(r'^\s*spec\s*=', text, flags=re.IGNORECASE | re.MULTILINE)),
            'talents_count': len(re.findall(r'^\s*talents\s*=', text, flags=re.IGNORECASE | re.MULTILINE)),
            'equipment_count': len(re.findall(equipment_pattern, text, flags=re.IGNORECASE | re.MULTILINE)),
            'action_count': len(re.findall(r'^\s*actions(?:\.[^=\s]+)?(?:\+)?\s*=', text, flags=re.IGNORECASE | re.MULTILINE)),
            'html_output_count': len(re.findall(r'^\s*html\s*=', text, flags=re.IGNORECASE | re.MULTILINE)),
            'placeholder_count': len(re.findall(r'\{[a-zA-Z_][a-zA-Z0-9_]*\}', text)),
        }

    @staticmethod
    def persist_final_config_validation(simc_task, simc_code):
        try:
            manifest = json.loads(simc_task.ext) if simc_task.ext else {}
        except (TypeError, ValueError):
            manifest = {}
        if not isinstance(manifest, dict):
            manifest = {}
        manifest['final_config_validation'] = SimcMonitor.build_final_config_validation(simc_code)
        simc_task.ext = json.dumps(manifest, ensure_ascii=False)
        simc_task.save(update_fields=['ext'])


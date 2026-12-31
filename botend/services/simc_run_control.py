"""Authoritative Run-level control plane shared by local and remote SimC execution."""
from __future__ import annotations

import hashlib
from simc_patches.variants.enhancement125 import variant as enhancement
import json
import logging
import re
import secrets
import subprocess
from dataclasses import asdict, is_dataclass
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from copy import deepcopy
from botend.services.simc_conditional_execution import (
    MANIFEST_KEY, CONTEXT_KEY, input_context_digest, validate_prepared_context,
    freeze_for_agent, read_frozen_conditional_execution,
)
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q, Max
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from botend.models import (
    SimcAgent, SimcBenchmarkCase, SimcReferenceSimulation, SimcTask, SimcTaskArtifact, SimulationRun,
)
from botend.services.simc_agent_control import AgentAPIError, TOKEN_HASH_PREFIX, authenticate_bearer
from botend.services.simc_benchmark_scheduler import reconcile_execution_for_task
from botend.services.simc_hero_talents import enrich_manifest_with_actual_hero_talents
from botend.services.simc_task_service import initialize_task_runs
from botend.services.task_resolver import resolve_task

LEASE_TOKEN_RE = re.compile(r'^[A-Za-z0-9_-]{43,128}$')
COMPLETION_RE = re.compile(r'^[A-Za-z0-9_.:-]{1,64}$')
TERMINAL = ('completed', 'failed')
logger = logging.getLogger(__name__)


def _lease_seconds():
    return max(15, min(3600, int(getattr(settings, 'SIMC_AGENT_LEASE_SECONDS', 90))))


def _lease_digest(token):
    return TOKEN_HASH_PREFIX + hashlib.sha256(token.encode('ascii')).hexdigest()


def _agent_run_capacity(agent):
    """Return the bounded, explicitly advertised concurrent lease capacity."""
    capabilities = agent.capabilities if isinstance(agent.capabilities, dict) else {}
    value = capabilities.get('max_concurrent_runs', 1)
    return value if type(value) is int and 1 <= value <= 64 else 1


def _configured_agent_revision():
    """Return the exact deployed LMonitor revision required for standalone Agents.

    Some long-lived control-plane processes use the legacy ``settings.py``
    supplied only on deployed hosts.  When that untracked settings module does
    not define the gate itself, derive it from the checkout rather than silently
    allowing stale Agents to keep claiming Runs.
    """
    configured = str(getattr(settings, 'SIMC_AGENT_REQUIRED_REVISION', '') or '').strip().lower()
    if configured:
        return configured
    try:
        revision = subprocess.check_output(
            ['git', '-C', settings.BASE_DIR, 'rev-parse', 'HEAD'], text=True, timeout=5,
        ).strip().lower()
    except (OSError, subprocess.SubprocessError):
        return ''
    return revision if re.fullmatch(r'[0-9a-f]{40}', revision) else ''


def _check_agent_ready(agent, now):
    if not agent.backend.is_active:
        raise AgentAPIError('Backend is disabled', 403)
    if not agent.is_active:
        raise AgentAPIError('Agent is disabled', 403)
    if not agent.binary_available:
        raise AgentAPIError('Agent binary is unavailable', 403)
    required_agent_revision = _configured_agent_revision()
    if required_agent_revision and str(agent.agent_revision or '').strip().lower() != required_agent_revision:
        raise AgentAPIError('Agent update required', 426, {
            'code': 'agent_update_required', 'current_revision': str(agent.agent_revision or ''),
            'required_revision': required_agent_revision,
        })
    # SimC binaries are maintained independently by each standalone Agent.
    # Backend.current_version describes the local Django Worker only; using it
    # as a remote Agent claim gate couples two different execution planes and
    # can strand an otherwise healthy Agent in a 409 loop.  The Agent's
    # current_version remains telemetry, while task-specific binary pinning
    # (if introduced later) must be carried by the frozen Run itself.
    timeout = max(1, int(getattr(settings, 'SIMC_AGENT_ONLINE_TIMEOUT_SECONDS', 90)))
    if not agent.is_online(timeout_seconds=timeout, now=now):
        raise AgentAPIError('Agent is offline', 403)


def _output_filename(run):
    from botend.services.simc_artifacts import agent_result_filename_for_run
    filename = agent_result_filename_for_run(run.task, run)
    if not filename:
        raise AgentAPIError('Task has no valid report filename', 409)
    return filename


def _conditional_runtime_threads(task, run, *, locked_runs=None):
    """Read one Task-wide policy; only claim persists it, under Task -> Run locks.

    The first successfully composed conditional Run is the durable policy anchor.
    Siblings and retries retain it regardless of status or current CPU affinity.
    Never repair a historical missing/conflicting policy from today's CPU count.
    Read-only input previews may call this without locks; they write nothing.
    """
    from botend.services.simc_conditional_execution import is_conditional_candidate

    siblings = (locked_runs if locked_runs is not None else
                SimulationRun.objects.filter(task_id=task.pk).exclude(pk=run.pk))
    frozen_threads = None
    for row in (run, *siblings):
        if not is_conditional_candidate(row.candidate_params) or not row.input_hash:
            continue
        manifest = row.resource_manifest or {}
        if 'runtime_threads' not in manifest:
            raise ValueError('Conditional frozen runtime threads missing')
        value = manifest['runtime_threads']
        if type(value) is not int or value <= 0:
            raise ValueError('Conditional runtime threads invalid')
        if frozen_threads is not None and frozen_threads != value:
            raise ValueError('Conditional frozen runtime threads conflict')
        frozen_threads = value
    if frozen_threads is None:
        frozen_threads = runtime_threads(task)
    if type(frozen_threads) is not int or frozen_threads <= 0:
        raise ValueError('Conditional runtime threads invalid')
    return frozen_threads


def build_frozen_run_input(task, run, output_filename=None, *, enrich_hero=True, resolved=None,
                           _locked_runs=None, scene_strict=False):
    """Compose readable input without DB writes; claim supplies its locked Run set."""
    from botend.controller.plugins.simc.SimcMonitor import SimcMonitor, _composer_identity
    from botend.services.simc_composer import SimcComposer

    resolved = resolved if resolved is not None else resolve_task(task)
    profile_payload = resolved.profile_payload
    profile_spec = (resolved.resource_metadata.get('profile') or {}).get('spec', 'fury')
    composer_spec, composer_class = _composer_identity(
        resolved.simulation_params.get('spec') or profile_spec
    )
    filename = output_filename or task.result_file or f'{task.id}.html'
    request = {
        'spec': composer_spec,
        '_trusted_class_name': composer_class,
        'fight_style': resolved.simulation_params.get('fight_style', 'Patchwerk'),
        'time': resolved.simulation_params.get('max_time', 300),
        'target_count': resolved.simulation_params.get('desired_targets', 1),
        'iterations': resolved.simulation_params.get('iterations', 10000),
        'use_ptr': profile_payload.get('use_ptr') is True,
        'target_error': resolved.simulation_params.get('target_error'),
        'vary_combat_length': resolved.simulation_params.get('vary_combat_length'),
        'enemy_type': resolved.simulation_params.get('enemy_type'),
        'enemy_initial_health_percentage': resolved.simulation_params.get('enemy_initial_health_percentage', 100),
        'player_import_mode': profile_payload.get('player_config_mode', ''),
        'player_equipment': profile_payload.get('player_equipment', ''),
        'battlenet_region': profile_payload.get('battlenet_region', ''),
        'battlenet_realm': profile_payload.get('battlenet_realm', ''),
        'battlenet_character': profile_payload.get('battlenet_character', ''),
        'talent': (resolved.talent_payload.get('talent') or profile_payload.get('talent', '')),
        'gear_strength': profile_payload.get('gear_strength'),
        'gear_crit': profile_payload.get('gear_crit'),
        'gear_haste': profile_payload.get('gear_haste'),
        'gear_mastery': profile_payload.get('gear_mastery'),
        'gear_versatility': profile_payload.get('gear_versatility'),
        'base_template_content': resolved.template_content or '',
        'override_action_list': resolved.apl_content or '',
        **({'_cast_plan': resolved.simulation_params['cast_plan']} if 'cast_plan' in resolved.simulation_params else {}),
        'additional_simc_input': resolved.simulation_params.get('additional_simc_input', ''),
        '_result_file_path': filename,
    }
    if 'extra_options' in resolved.simulation_params:
        request['extra_options'] = list(resolved.simulation_params['extra_options'])
    if 'raid_buffs' in resolved.simulation_params:
        request['raid_buffs'] = list(resolved.simulation_params['raid_buffs'])
    if 'use_class_raid_buff' in resolved.simulation_params:
        request['use_class_raid_buff'] = resolved.simulation_params['use_class_raid_buff'] is True
    from botend.services.simc_conditional_execution import is_conditional_candidate
    frozen_threads = None
    if is_conditional_candidate(run.candidate_params):
        frozen_threads = _conditional_runtime_threads(task, run, locked_runs=_locked_runs)
        request['_runtime_threads'] = frozen_threads
    request = SimcMonitor.apply_candidate_overrides(request, run.candidate_params)
    code, composition_manifest, error = SimcComposer(task.user_id).compose(request)
    if error or code is None:
        raise ValueError(error or 'SimC composition failed')
    serializable = asdict(composition_manifest) if is_dataclass(composition_manifest) else (composition_manifest or {})
    talent_candidate = None
    if isinstance(run.candidate_params, dict) and isinstance(run.candidate_params.get('talent_candidate'), dict):
        raw = run.candidate_params['talent_candidate']
        talent_candidate = {key: raw.get(key) for key in ('name', 'talent', 'source')}
    manifest = {
        **(resolved.resource_metadata or {}),
        'composition_manifest': serializable,
        'talent_candidate': talent_candidate,
        'output_filename': filename,
    }
    if frozen_threads is not None:
        manifest['runtime_threads'] = frozen_threads
    if scene_strict or (getattr(run, 'resource_manifest', None) or {}).get('scene_strict'):
        talent = resolved.talent_payload['talent']
        if (not re.fullmatch(r'[A-Za-z0-9+/]{26,2000}', talent)
                or re.findall(r'(?mi)^\s*talents?\s*=\s*(\S+)', code) != [talent]):
            raise ValueError('冻结天赋与最终模拟输入不一致')
        strict_lines = re.findall(r'(?mi)^\s*strict_parsing\s*=(.*)$', code)
        if any(v.strip() != '1' for v in strict_lines):
            raise ValueError('场景模板禁用了严格解析')
        if not strict_lines:
            code = 'strict_parsing=1\n' + code
        manifest['scene_strict'] = True
    options = getattr(task, 'mode_params', None) or {}
    if 'dw_fit' in options:
        from . import simc_enhancement125 as special
        if not (task.is_benchmark_task and task.mode == 'normal' and manifest.get('scene_strict')
                and request['use_ptr'] and f'{composer_class}_{composer_spec}' == special.SPEC):
            raise ValueError('毁灭之风选项仅限已核场景')
        code = special.bind_option(code, options['dw_fit'])
        manifest['dw_fit'] = options['dw_fit']
    if enrich_hero:
        manifest = _enrich_frozen_manifest(resolved, code, manifest)
    return code, manifest


def _enrich_frozen_manifest(resolved, code, manifest):
    from botend.controller.plugins.simc.SimcMonitor import _composer_identity
    profile_spec = (resolved.resource_metadata.get('profile') or {}).get('spec', 'fury')
    spec, class_name = _composer_identity(resolved.simulation_params.get('spec') or profile_spec)
    return enrich_manifest_with_actual_hero_talents(
        manifest, code, f'{class_name}_{spec}',
        use_ptr=resolved.profile_payload.get('use_ptr') is True,
    )


def runtime_threads(task):
    from botend.controller.plugins.simc.SimcMonitor import SimcMonitor
    return SimcMonitor.runtime_threads(task)


def _task_scope_queryset(queryset, task_scope):
    if task_scope == SimcAgent.TASK_SCOPE_REGULAR_ONLY:
        return queryset.filter(is_benchmark_task=False)
    if task_scope == SimcAgent.TASK_SCOPE_BENCHMARK_ONLY:
        return queryset.filter(is_benchmark_task=True)
    return queryset


def _task_scope_allows(task_scope, is_benchmark_task):
    return task_scope == SimcAgent.TASK_SCOPE_ALL or (
        task_scope == SimcAgent.TASK_SCOPE_BENCHMARK_ONLY and is_benchmark_task
    ) or (
        task_scope == SimcAgent.TASK_SCOPE_REGULAR_ONLY and not is_benchmark_task
    )


def _discover_claim_task_id(agent, now):
    """Discover one candidate without locks; eligibility is rechecked after PK lock.

    Never add FOR UPDATE here: JOIN/order/LIMIT can lock unrelated Tasks/Runs
    on MySQL, reversing the Task -> Run order used by lease heartbeats.
    """
    expired_run = SimulationRun.objects.filter(
        task_id=OuterRef('pk'), status='running', lease_expires_at__lte=now,
    )
    pending_run = SimulationRun.objects.filter(
        task_id=OuterRef('pk'), status='pending',
    )
    candidates = _task_scope_queryset(
        SimcTask.objects.filter(backend_id=agent.backend_id, is_active=True),
        agent.task_scope,
    ).annotate(has_expired_run=Exists(expired_run)).filter(has_expired_run=False)
    if agent.host_identifier == enhancement.HOST:
        candidates = candidates.filter(reference_simulation__selection__identity__agent=agent.pk,
            reference_simulation__selection__identity__sha256=enhancement.BINARY,
            reference_simulation__scheme_trial__published=False)
    # 使用 Exists 替代 INNER JOIN simc_simulation_run，直接沿 simctask_owner_queue_idx 索引顺序 LIMIT 1。
    task_id = candidates.filter(
        execution_owner=SimcTask.EXECUTION_OWNER_AGENT,
        current_status=1,
    ).annotate(has_pending=Exists(pending_run)).filter(
        has_pending=True,
    ).order_by('-queue_priority', 'create_time', 'id').values_list('pk', flat=True).first()
    if task_id is not None:
        return task_id
    # 将 execution_owner IN ('', 'agent') 拆为两次精确前缀点探，沿 simctask_owner_queue_idx 索引顺序 LIMIT 1，
    # 避免 ORDER BY 中带 Exists(SimcBenchmarkCase) 相关子查询导致 MySQL 丢弃索引并全表 filesort。
    # simctask_queue_priority_ck 约束非基准任务 priority=100、基准任务 priority∈{10,20,30}；仅当
    # 最高优先级恰好为 100 且首行关联了历史 SimcBenchmarkCase 时，才在同一 priority=100 内点探非基准任务。
    benchmark = SimcBenchmarkCase.objects.filter(task_id=OuterRef('pk'))
    best = None
    for owner in (SimcTask.EXECUTION_OWNER_UNASSIGNED, SimcTask.EXECUTION_OWNER_AGENT):
        row = candidates.filter(
            execution_owner=owner,
            current_status=0,
        ).order_by('-queue_priority', 'create_time', 'id').values_list(
            'pk', 'queue_priority', 'is_benchmark_task', 'create_time',
        ).first()
        if row is None:
            continue
        pk, priority, is_bench_flag, create_time = row
        priority_val = int(priority)
        if best is not None and -priority_val > best[0][0]:
            continue
        is_bench = bool(is_bench_flag) or SimcBenchmarkCase.objects.filter(task_id=pk).exists()
        if (
            is_bench
            and priority_val == SimcTask.QUEUE_PRIORITY_NORMAL
            and agent.task_scope != SimcAgent.TASK_SCOPE_BENCHMARK_ONLY
            and (best is None or (-priority_val, False) <= best[0][:2])
        ):
            non_bench = candidates.filter(
                execution_owner=owner,
                current_status=0,
                queue_priority=priority_val,
                is_benchmark_task=False,
            ).annotate(has_benchmark=Exists(benchmark)).filter(
                has_benchmark=False,
            ).order_by('create_time', 'id').values_list('pk', 'queue_priority', 'create_time').first()
            if non_bench is not None:
                pk, priority_val, create_time = non_bench[0], int(non_bench[1]), non_bench[2]
                is_bench = False
        rank_key = (-priority_val, is_bench, create_time, pk)
        if best is None or rank_key < best[0]:
            best = (rank_key, pk)
    return best[1] if best is not None else None


CLAIM_DISCOVERY_PAGE_SIZE = 32


class _ConditionalIncompatible(Exception):
    """Abort only this candidate transaction; never fail it for other Agents."""


class _ReservedTask(_ConditionalIncompatible):
    """专用通道排队时，默认节点继续寻找普通任务，无任务时正常空闲。"""


def _remaining_claim_task_ids(agent, now, first_id):
    """Lock-free, bounded-page fallback after an incompatible first candidate.

    Snapshot the PK high-water mark; keyset traversal cannot get stuck on a fixed
    prefix. Only ordering scalars are hydrated (32 rows/page), never Task JSON.
    No OFFSET and no Run join duplicates. Mutations remain PK-locked by caller.
    """
    high = SimcTask.objects.aggregate(high=Max('pk'))['high']
    if high is None:
        return
    expired = SimulationRun.objects.filter(task_id=OuterRef('pk'), status='running',
                                            lease_expires_at__lte=now)
    pending = SimulationRun.objects.filter(task_id=OuterRef('pk'), status='pending')
    benchmark = SimcBenchmarkCase.objects.filter(task_id=OuterRef('pk'))
    base = _task_scope_queryset(SimcTask.objects.filter(
        backend_id=agent.backend_id, is_active=True, pk__lte=high), agent.task_scope
    ).exclude(pk=first_id).annotate(has_expired_run=Exists(expired)).filter(has_expired_run=False)
    for running in (True, False):
        if running:
            qs = base.filter(current_status=1, execution_owner=SimcTask.EXECUTION_OWNER_AGENT
                ).annotate(has_pending=Exists(pending)).filter(has_pending=True)
            fields = ('queue_priority', 'create_time', 'pk')
        else:
            qs = base.filter(current_status=0, execution_owner__in=(
                SimcTask.EXECUTION_OWNER_UNASSIGNED, SimcTask.EXECUTION_OWNER_AGENT)
                ).annotate(is_benchmark=Exists(benchmark))
            fields = ('queue_priority', 'is_benchmark', 'create_time', 'pk')
        cursor = None
        while True:
            page_qs = qs
            if cursor is not None:
                after = Q()
                equal = Q()
                for index, field in enumerate(fields):
                    after |= equal & Q(**{field + ('__lt' if index == 0 else '__gt'): cursor[index]})
                    equal &= Q(**{field: cursor[index]})
                page_qs = page_qs.filter(after)
            rows = list(page_qs.order_by('-queue_priority', *fields[1:]
                ).values_list(*fields)[:CLAIM_DISCOVERY_PAGE_SIZE])
            for row in rows:
                yield row[-1]
            if len(rows) < CLAIM_DISCOVERY_PAGE_SIZE:
                break
            cursor = rows[-1]


def claim_run(payload, authorization):
    allowed_fields = {'instance_id', 'agent_version', 'agent_revision', 'protocol_version'}
    if set(payload) - allowed_fields or 'instance_id' not in payload:
        unknown = set(payload) - allowed_fields
        raise AgentAPIError('Unknown field: ' + sorted(unknown)[0] if unknown else 'Missing field: instance_id')
    instance_id = payload.get('instance_id')
    if not isinstance(instance_id, str) or not instance_id or len(instance_id) > 128:
        raise AgentAPIError('instance_id has invalid length')

    # Authentication outside the mutation transaction discovers the backend. It
    # is repeated under the Agent lock after Task -> Run locks are acquired.
    discovered_agent = authenticate_bearer(authorization, lock=False)
    agent_version = payload.get('agent_version')
    agent_revision = payload.get('agent_revision')
    protocol_version = payload.get('protocol_version')
    if agent_version is not None and (not isinstance(agent_version, str) or len(agent_version) > 64):
        raise AgentAPIError('agent_version has invalid length')
    if agent_revision is not None and (not isinstance(agent_revision, str)
                                       or not re.fullmatch(r'[0-9a-f]{40}', agent_revision)):
        raise AgentAPIError('agent_revision must be a 40-character Git commit')

    if (protocol_version is not None and (
            isinstance(protocol_version, bool) or not isinstance(protocol_version, int)
            or protocol_version < 1)):
        raise AgentAPIError('protocol_version must be a positive integer')
    # Legacy 1.0 Agents did not send claim-time version fields and do not contain
    # the updater. They remain claim-compatible for the one-time bootstrap rollout;
    # updater-capable Agents always send both fields and are strictly gated.
    if (agent_version is None) != (protocol_version is None):
        raise AgentAPIError('agent_version and protocol_version must be sent together')
    required_version = str(getattr(settings, 'SIMC_AGENT_REQUIRED_VERSION', '1.4.0'))
    required_revision = _configured_agent_revision()
    required_protocol = int(getattr(settings, 'SIMC_AGENT_PROTOCOL_VERSION', 1))
    mismatch = None
    if required_revision and agent_revision != required_revision:
        mismatch = AgentAPIError('Agent update required', 426, {
            'code': 'agent_update_required',
            'current_revision': agent_revision or '',
            'required_revision': required_revision,
            'required_version': required_version,
        })
    elif agent_version is not None and agent_version != required_version:
        mismatch = AgentAPIError('Agent update required', 426, {
            'code': 'agent_update_required',
            'current_version': agent_version,
            'required_version': required_version,
        })
    elif protocol_version is not None and protocol_version != required_protocol:
        mismatch = AgentAPIError('Agent protocol version is incompatible', 426, {
            'code': 'agent_protocol_mismatch',
            'current_protocol_version': protocol_version,
            'required_protocol_version': required_protocol,
            'required_version': required_version,
        })
    if mismatch is not None:
        # Never tell a process to replace/re-exec its code while this Agent identity
        # still owns a live fenced Run (including uncertain completion responses).
        if SimulationRun.objects.filter(
            lease_agent=discovered_agent, status='running', lease_expires_at__gt=timezone.now(),
        ).exists():
            return None
        raise mismatch
    _check_agent_ready(discovered_agent, timezone.now())
    task_id = _discover_claim_task_id(discovered_agent, timezone.now())
    try:
        return _claim_task(task_id, discovered_agent, authorization, instance_id)
    except _ConditionalIncompatible as exc:
        first_error = None if isinstance(exc, _ReservedTask) else str(exc)
    if discovered_agent.host_identifier == enhancement.HOST:
        return None
    for next_id in _remaining_claim_task_ids(discovered_agent, timezone.now(), task_id):
        try:
            return _claim_task(next_id, discovered_agent, authorization, instance_id)
        except _ConditionalIncompatible:
            continue
    # Preserve the diagnostic for a queue with no compatible work, but never
    # prevent a later ordinary/v2 Task from being considered in this same poll.
    if first_error:
        raise AgentAPIError(first_error, 409)
    return None


def _claim_timeout(task, resolved, runs):
    """仅为连续执行超时的 PTR 公开单项及正式服同批复赛延长执行时间。"""
    default = max(1, int(getattr(settings, 'SIMC_AGENT_RUN_TIMEOUT_SECONDS', 300)))
    if default >= 600 or not task.is_benchmark_task or task.mode != 'normal' or len(runs) != 1:
        return default
    ptr = resolved.profile_payload.get('use_ptr')
    if not isinstance(ptr, bool) or (not ptr and not (runs[0].resource_manifest or {}).get('scene_required')):
        return default

    reference = SimcReferenceSimulation.objects.filter(
        task_id=task.pk, status='submitted', config__use_ptr=ptr,
        config__settings__use_ptr=ptr, scenario__isnull=False,
    ).values('pk', 'config_id', 'scenario_id', 'signature', 'selection').first()
    if not reference or not reference['signature']:
        return default
    selection = reference['selection'] or {}
    if not ptr and (selection.get('stage') != 'final' or not selection.get('batch')):
        return default

    # 先取相邻两条再核对，避免跳过成功、其他批次或非超时失败。
    previous = list(SimcReferenceSimulation.objects.filter(
        pk__lt=reference['pk'], config_id=reference['config_id'],
        scenario_id=reference['scenario_id'], signature=reference['signature'],
    ).order_by('-pk').values('task_id', 'status', 'selection')[:2])
    if len(previous) != 2 or any(row['status'] != 'failed' or not row['task_id'] or
                                 (not ptr and row['selection'] != selection) for row in previous):
        return default

    # 公开记录只保存通用错误。按任务索引读取 Agent 完成回报，避免排序快照或错误正文。
    remaining = {row['task_id'] for row in previous}
    if len(remaining) != 2:
        return default
    failures = SimulationRun.objects.filter(task_id__in=remaining).order_by().values_list(
        'task_id', 'status', 'completion_id', 'error_detail')[:3]
    for task_id, status, completion_id, error in failures:
        if (task_id not in remaining or status != 'failed' or not completion_id
                or (error or '').rstrip().rpartition('\n')[2] != 'SimC execution timed out'):
            return default
        remaining.remove(task_id)
    return default if remaining else 600


def _claim_task(task_id, discovered_agent, authorization, instance_id):
    with transaction.atomic():
        task = None
        if task_id is not None:
            try:
                # Only this PK may be locked; never combine discovery with locking.
                task = SimcTask.objects.select_for_update().get(pk=task_id)
            except SimcTask.DoesNotExist:
                return None
            if (not task.is_active or task.current_status not in (0, 1)
                    or task.backend_id != discovered_agent.backend_id
                    or not _task_scope_allows(discovered_agent.task_scope, task.is_benchmark_task)
                    or task.execution_owner not in (
                        (SimcTask.EXECUTION_OWNER_UNASSIGNED, SimcTask.EXECUTION_OWNER_AGENT)
                        if task.current_status == 0 else (SimcTask.EXECUTION_OWNER_AGENT,))):
                # A stale candidate is harmless; let the next poll select again.
                return None

        # Keep one global order for control-plane mutations: Task -> Run -> Agent.
        locked_runs = []
        if task is not None:
            locked_runs = list(SimulationRun.objects.select_for_update().filter(
                task=task,
            ).order_by('id'))
        agent = authenticate_bearer(authorization, lock=True)
        now = timezone.now()
        _check_agent_ready(agent, now)
        if agent.pk != discovered_agent.pk or (task is not None and task.backend_id != agent.backend_id):
            raise AgentAPIError('Agent backend changed during claim', 409)
        if task is not None and not _task_scope_allows(agent.task_scope, task.is_benchmark_task):
            return None
        reserved = agent.host_identifier == enhancement.HOST
        if reserved and (agent.task_scope != SimcAgent.TASK_SCOPE_BENCHMARK_ONLY
                         or not task or not task.is_benchmark_task):
            return None
        scene_claim = None
        selection = None
        if task is not None and task.is_benchmark_task:
            ref = SimcReferenceSimulation.objects.filter(task=task).values('selection', 'config__use_ptr').first()
            if not ref and task.mode == 'comparison':
                from .simc_trinket34 import task_identity
                pinned = task_identity(task)
                if pinned:
                    ref = {'config__use_ptr': True, 'selection': {
                        'identity': pinned, 'source': {'trinket34': True}}}
            if ref:
                from botend.services.simc_scene_selection import matches_agent, measured_claim
                selection = ref['selection']
                scene_claim = measured_claim(agent, ref['config__use_ptr'])
                pinned = (selection or {}).get('identity') or {}
                if reserved != (pinned.get('sha256') == enhancement.BINARY):
                    raise _ReservedTask('专用场景与默认节点隔离')
                if selection and not {'agent', 'revision', 'sha256', 'ptr', 'build'} <= pinned.keys():
                    raise _ConditionalIncompatible('缺少场景执行凭据')
                if selection and (not scene_claim or not matches_agent(agent, pinned)):
                    assigned = (agent if agent.pk == pinned['agent'] else
                                SimcAgent.objects.filter(pk=pinned['agent'], backend_id=task.backend_id).first())
                    if (not assigned or not matches_agent(assigned, pinned)) and not any(
                            r.status == 'running' for r in locked_runs):
                        task.error_detail = '场景执行节点已换版或缺少实测证据，请核查后重新调度'
                        task.current_status, task.completed_at = 3, now
                        task.save(update_fields=['current_status', 'error_detail', 'completed_at'])
                        SimulationRun.objects.filter(task=task, status='pending').update(
                            status='failed', error_detail=task.error_detail, completed_at=now)
                        return None
                    raise _ConditionalIncompatible('该场景批次已限定执行节点及二进制版本')
        fitted = bool(task and 'dw_fit' in (task.mode_params or {}))
        if reserved or fitted:
            from . import simc_enhancement125 as special
            from .simc_scheme_publication import frozen_for
            from botend.models import SchemeTrial
            trial = SchemeTrial.objects.filter(result__task=task, published=False, declined=False).first()
            if not trial or not selection or not scene_claim or selection.get('batch') != 'reference-scheme':
                return None
        elif ((agent.capabilities or {}).get('scene_binary') or {}).get('binary_sha256') == enhancement.BINARY:
            return None
        live_run_count = SimulationRun.objects.filter(
            lease_agent=agent, status='running', lease_expires_at__gt=now,
        ).count()
        if live_run_count >= _agent_run_capacity(agent):
            return None
        if task is None:
            return None
        # Public-reference jobs use the ordinary Agent queue and its current
        # binary. Legacy reference_backend metadata is provenance, not a pin.
        if task.current_status == 1 and not any(run.status == 'pending' for run in locked_runs):
            return None
        if any(run.status == 'running' and run.lease_expires_at is not None
               and run.lease_expires_at <= now for run in locked_runs):
            # Stale recovery owns retry semantics for the entire Task.
            return None

        from botend.services.simc_benchmark_purge import task_has_active_panel_purge
        if task_has_active_panel_purge(task.pk):
            return None

        if task.current_status == 0:
            task.current_status = 1
            task.execution_owner = SimcTask.EXECUTION_OWNER_AGENT
            task.started_at = now
            task.completed_at = None
            task.save(update_fields=[
                'current_status', 'execution_owner', 'started_at',
                'completed_at', 'modified_time',
            ])
            initialize_task_runs(task, expected_started_at=now)
            locked_runs = list(SimulationRun.objects.select_for_update().filter(
                task=task,
            ).order_by('id'))
        if task.execution_owner != SimcTask.EXECUTION_OWNER_AGENT:
            return None
        run = next((row for row in sorted(locked_runs, key=lambda row: (row.sequence, row.pk))
                    if row.status == 'pending'), None)
        if run is None:
            raise AgentAPIError('Task has no pending Run', 409)

        token = secrets.token_urlsafe(32)
        try:
            if reserved or fitted:
                frozen_for(trial)
            resolved = resolve_task(task)
            try:
                conditional = freeze_for_agent(run, agent=agent,
                    is_ptr=resolved.profile_payload.get('use_ptr') is True)
            except ValidationError as exc:
                # Roll back initialization too: another eligible Agent may claim.
                raise _ConditionalIncompatible('; '.join(exc.messages)) from exc
            code, manifest = build_frozen_run_input(
                task, run, _output_filename(run), enrich_hero=False, resolved=resolved,
                _locked_runs=locked_runs,
                scene_strict=bool(selection and selection.get('source', {}).get('agent_probe')),
            )
            if reserved or fitted:
                from .simc_5ed import check_reference8_input
                check_reference8_input(code, special.SPEC, single=task.simulation_params['desired_targets'] == 1)
            if selection and selection.get('batch') == 'reference-71601-5ed15ac-bloodlust8':
                from .simc_5ed import check_reference8_input
                check_reference8_input(code, resolved.profile_payload['spec'])
            if selection and selection.get('source', {}).get('trinket34'):
                from .simc_trinket34 import check_input
                check_input(code, resolved, run)
            if conditional is not None:
                manifest[MANIFEST_KEY] = deepcopy(conditional)
                manifest[CONTEXT_KEY] = input_context_digest(code)
        except (ValueError, TypeError) as exc:
            # Invalid frozen candidates cannot improve on another claim. Commit
            # their failure instead of rolling back into a permanent 409/pending
            # loop that eventually triggers an unrelated Worker stale retry.
            now = timezone.now()
            run.status = 'failed'
            run.completed_at = now
            run.error_detail = f'Unable to compose frozen Run input: {exc}'[:8000]
            run.save(update_fields=['status', 'completed_at', 'error_detail'])
            _finalize_task(task, now)
            return None
        now = timezone.now()
        expires = now + timedelta(seconds=_lease_seconds())
        digest = hashlib.sha256(code.encode('utf-8')).hexdigest()
        run.status = 'running'
        run.started_at = now
        run.completed_at = None
        run.error_detail = None
        run.input_hash = digest
        if scene_claim:
            manifest['scene_claim'] = scene_claim
            manifest['scene_required'] = bool(selection)
            if selection and selection.get('source', {}).get('trinket34'):
                manifest['trinket34'] = True
        run.resource_manifest = manifest
        run.lease_token_hash = _lease_digest(token)
        run.lease_expires_at = expires
        run.lease_heartbeat_at = now
        run.lease_instance_id = instance_id
        run.lease_agent = agent
        run.completion_id = ''
        run.save(update_fields=[
            'status', 'started_at', 'completed_at', 'error_detail', 'input_hash',
            'resource_manifest', 'lease_token_hash', 'lease_expires_at',
            'lease_heartbeat_at', 'lease_instance_id', 'lease_agent', 'completion_id',
        ])
        agent.status = agent.STATUS_BUSY
        agent.last_seen_at = now
        agent.instance_id = instance_id
        agent.save(update_fields=['status', 'last_seen_at', 'instance_id', 'updated_at'])

    # Reserve capacity before releasing locks, but never deliver the token until
    # hero facts from this exact input have been frozen under the same live fence.
    manifest = _enrich_frozen_manifest(resolved, code, manifest)
    timeout = _claim_timeout(task, resolved, locked_runs)
    with transaction.atomic():
        try:
            task = SimcTask.objects.select_for_update().get(pk=task.pk)
            run = SimulationRun.objects.select_for_update().get(pk=run.pk, task=task)
        except (SimcTask.DoesNotExist, SimulationRun.DoesNotExist):
            raise AgentAPIError('Run not found', 404)
        agent = authenticate_bearer(authorization, lock=True)
        now = timezone.now()
        if agent.pk != discovered_agent.pk or task.backend_id != agent.backend_id:
            raise AgentAPIError('Agent identity changed during claim', 409)
        _check_agent_ready(agent, now)
        if task_has_active_panel_purge(task.pk):
            raise AgentAPIError('Panel purge is in progress', 409)
        if (not task.is_active or task.current_status != 1
                or task.execution_owner != SimcTask.EXECUTION_OWNER_AGENT
                or run.status != 'running'):
            raise AgentAPIError('Run is no longer claimable', 409)
        if not _task_scope_allows(agent.task_scope, task.is_benchmark_task):
            raise AgentAPIError('Agent task scope changed during claim', 409)
        if fitted and (agent.host_identifier == enhancement.HOST or not matches_agent(agent, pinned)):
            raise AgentAPIError('普通节点在领取过程中发生变化', 409)
        if reserved and (agent.host_identifier != enhancement.HOST
                         or agent.task_scope != SimcAgent.TASK_SCOPE_BENCHMARK_ONLY
                         or not matches_agent(agent, pinned)):
            raise AgentAPIError('专用节点在领取过程中发生变化', 409)
        _validate_fence(run, agent, token, instance_id, now)
        if run.input_hash != digest:
            raise AgentAPIError('Run input changed during claim', 409)
        expires = now + timedelta(seconds=_lease_seconds())
        # Enrichment must never overwrite authority from the first fenced save.
        persisted_conditional = (run.resource_manifest or {}).get(MANIFEST_KEY)
        if persisted_conditional != conditional:
            raise AgentAPIError('Conditional freeze changed during claim', 409)
        if persisted_conditional is not None:
            if run.resource_manifest.get(CONTEXT_KEY) != input_context_digest(code):
                raise AgentAPIError('Conditional context changed during claim', 409)
            try:
                freeze_for_agent(run, agent=agent,
                    is_ptr=resolved.profile_payload.get('use_ptr') is True)
            except ValidationError as exc:
                raise AgentAPIError('; '.join(exc.messages), 409) from exc
            if run.resource_manifest.get('runtime_threads') != manifest.get('runtime_threads'):
                raise AgentAPIError('Conditional runtime threads changed during claim', 409)
            manifest[MANIFEST_KEY] = deepcopy(persisted_conditional)
            manifest[CONTEXT_KEY] = run.resource_manifest[CONTEXT_KEY]
        else:
            manifest.pop(MANIFEST_KEY, None)
        if scene_claim:
            manifest['scene_claim'] = scene_claim
            manifest['scene_required'] = bool(selection)
            if selection and selection.get('source', {}).get('trinket34'):
                manifest['trinket34'] = True
            if (run.resource_manifest or {}).get('scene_strict'):
                manifest['scene_strict'] = True
        run.resource_manifest = manifest
        run.lease_heartbeat_at = now
        run.lease_expires_at = expires
        run.save(update_fields=['resource_manifest', 'lease_heartbeat_at', 'lease_expires_at'])
        agent.last_seen_at = now
        agent.save(update_fields=['last_seen_at', 'updated_at'])
        return {
            'run_id': run.pk, 'task_id': task.pk, 'sequence': run.sequence,
            'input': code, 'input_hash': digest, 'output_filename': _output_filename(run),
            'threads': (manifest['runtime_threads'] if persisted_conditional is not None
                        else runtime_threads(task)), 'timeout_seconds': timeout,
            'lease_token': token, 'lease_expires_at': expires.isoformat(),
            'agent_id': agent.pk,
            **({'scene_sha256': scene_claim['sha256']} if scene_claim else {}),
            **({'conditional_authorization': deepcopy(persisted_conditional['conditional_authorization'])}
               if persisted_conditional is not None else {}),
        }


def _validate_fence(run, agent, token, instance_id, now, *, require_unexpired=True,
                    require_lease_agent=True):
    if require_lease_agent and run.lease_agent_id != agent.pk:
        raise AgentAPIError('Run is leased to another agent', 403)
    if not isinstance(token, str) or not LEASE_TOKEN_RE.fullmatch(token):
        raise AgentAPIError('Lease conflict', 409)
    if not constant_time_compare(_lease_digest(token), run.lease_token_hash or ''):
        raise AgentAPIError('Lease conflict', 409)
    if run.lease_instance_id != instance_id:
        raise AgentAPIError('Lease conflict', 409)
    if require_unexpired and (run.lease_expires_at is None or run.lease_expires_at <= now):
        raise AgentAPIError('Lease expired', 409)


def heartbeat_run(run_id, payload, authorization):
    if set(payload) != {'lease_token', 'instance_id'}:
        raise AgentAPIError('Heartbeat fields are invalid')
    instance_id = payload.get('instance_id')
    if not isinstance(instance_id, str) or not instance_id or len(instance_id) > 128:
        raise AgentAPIError('instance_id has invalid length')
    discovered_agent = authenticate_bearer(authorization, lock=False)
    task_id = SimulationRun.objects.filter(pk=run_id).values_list('task_id', flat=True).first()
    if task_id is None:
        raise AgentAPIError('Run not found', 404)
    with transaction.atomic():
        try:
            task = SimcTask.objects.select_for_update().get(pk=task_id)
            run = SimulationRun.objects.select_for_update().get(pk=run_id, task=task)
        except (SimcTask.DoesNotExist, SimulationRun.DoesNotExist):
            raise AgentAPIError('Run not found', 404)
        agent = authenticate_bearer(authorization, lock=True)
        now = timezone.now()
        if agent.pk != discovered_agent.pk:
            raise AgentAPIError('Agent identity changed during heartbeat', 409)
        if task.execution_owner != SimcTask.EXECUTION_OWNER_AGENT:
            raise AgentAPIError('Task is not agent-owned', 409)
        if run.status != 'running':
            raise AgentAPIError('Run is not running', 409)
        _validate_fence(run, agent, payload.get('lease_token'), instance_id, now)
        run.lease_heartbeat_at = now
        run.lease_expires_at = now + timedelta(seconds=_lease_seconds())
        run.save(update_fields=['lease_heartbeat_at', 'lease_expires_at'])
        task.modified_time = now
        task.save(update_fields=['modified_time'])
        agent.last_seen_at = now
        agent.status = agent.STATUS_BUSY
        agent.instance_id = instance_id
        agent.save(update_fields=['last_seen_at', 'status', 'instance_id', 'updated_at'])
        return run


SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
CONTENT_MD5_RE = re.compile(r'^[A-Za-z0-9+/]{22}==$')
MAX_REPORT_BYTES = 20 * 1024 * 1024
COMPLETION_TEXT_MAX_BYTES = 256 * 1024


def _validate_report_identity(payload):
    if set(payload) != {'size', 'sha256', 'content_md5'}:
        raise AgentAPIError('Report upload fields are invalid')
    size = payload.get('size')
    sha256 = payload.get('sha256')
    content_md5 = payload.get('content_md5')
    if type(size) is not int or size < 13 or size > MAX_REPORT_BYTES:
        raise AgentAPIError('report size is invalid', 413 if type(size) is int and size > MAX_REPORT_BYTES else 400)
    if type(sha256) is not str or not SHA256_RE.fullmatch(sha256):
        raise AgentAPIError('report sha256 is invalid')
    if type(content_md5) is not str or not CONTENT_MD5_RE.fullmatch(content_md5):
        raise AgentAPIError('report content_md5 is invalid')
    return {'size': size, 'sha256': sha256, 'content_md5': content_md5}


def request_evidence_upload(run_id, payload, authorization):
    return request_report_upload(run_id, payload, authorization, _conditional=True)


def request_report_upload(run_id, payload, authorization, *, _conditional=False):
    allowed = {'lease_token', 'instance_id', 'size', 'sha256', 'content_md5'}
    if set(payload) != allowed:
        raise AgentAPIError('Report upload fields are invalid')
    identity = _validate_report_identity({key: payload[key] for key in ('size', 'sha256', 'content_md5')})
    if _conditional:
        _validate_evidence_identity(identity)
    discovered_agent = authenticate_bearer(authorization, lock=False)
    task_id = SimulationRun.objects.filter(pk=run_id).values_list('task_id', flat=True).first()
    if task_id is None:
        raise AgentAPIError('Run not found', 404)
    with transaction.atomic():
        try:
            task = SimcTask.objects.select_for_update().get(pk=task_id)
            run = SimulationRun.objects.select_for_update().select_related('task').get(pk=run_id, task=task)
        except (SimcTask.DoesNotExist, SimulationRun.DoesNotExist):
            raise AgentAPIError('Run not found', 404)
        from botend.services.simc_benchmark_purge import task_has_active_panel_purge
        if task_has_active_panel_purge(task.pk):
            raise AgentAPIError('Panel purge is in progress', 409)
        agent = authenticate_bearer(authorization, lock=True)
        if agent.pk != discovered_agent.pk:
            raise AgentAPIError('Agent identity changed during report upload request', 409)
        if agent.backend_id != discovered_agent.backend_id:
            raise AgentAPIError('Agent backend changed during report upload request', 409)
        if task.backend_id != agent.backend_id:
            raise AgentAPIError('Task belongs to another backend', 403)
        if task.execution_owner != SimcTask.EXECUTION_OWNER_AGENT:
            raise AgentAPIError('Task is not agent-owned', 409)
        # A completed Run already has its one authoritative result.  A delayed
        # report retry is harmless but must not be signed again or left retrying
        # forever just because the original Agent identity later changed.
        if run.status in TERMINAL:
            return {'run_id': run.pk, 'status': run.status, 'already_completed': True}
        if run.status in ('cancelled', 'canceled'):
            raise AgentAPIError('Run was cancelled', 409, {'code': 'run_cancelled'})
        if run.status != 'running':
            raise AgentAPIError('Run is not running', 409)
        now = timezone.now()
        try:
            _validate_fence(run, agent, payload.get('lease_token'), payload.get('instance_id'), now,
                            require_lease_agent=False)
        except AgentAPIError as exc:
            if (exc.status == 409 and str(exc) == 'Lease conflict'
                    and isinstance(payload.get('lease_token'), str)
                    and LEASE_TOKEN_RE.fullmatch(payload['lease_token'])):
                # The Run is still live under a newer/different lease.  A stale
                # durable outbox must stop retrying rather than uploading a report
                # that can never become authoritative.
                return {'run_id': run.pk, 'status': run.status, 'already_completed': True}
            raise
        lease_fence = run.lease_token_hash
        lease_expires_at = run.lease_expires_at
        if _conditional:
            try:
                if read_frozen_conditional_execution(run.pk) is None:
                    raise AgentAPIError('Run is not conditional', 409)
                if not (run.resource_manifest or {}).get(CONTEXT_KEY):
                    raise AgentAPIError('Conditional claim context missing', 409)
            except ValidationError as exc:
                raise AgentAPIError('Conditional freeze is invalid', 409) from exc
    try:
        if _conditional:
            from botend.services.simc_conditional_evidence_storage import issue_upload_ticket
            return issue_upload_ticket(run, **identity, lease_fence=lease_fence,
                                       lease_expires_at=lease_expires_at)
        from botend.services.simc_agent_oss import (
            issue_upload_ticket, object_key_for_run, public_report_url,
        )
        # Fail before signing/uploading if the immutable report cannot later be
        # exposed from a separate HTTPS origin.
        public_report_url(object_key_for_run(run))
        return issue_upload_ticket(
            run, **identity, lease_fence=lease_fence,
            lease_expires_at=lease_expires_at,
        )
    except Exception as exc:
        from botend.services.simc_agent_oss import ReportLeaseExpiredError, ReportStorageError
        if isinstance(exc, ReportLeaseExpiredError):
            raise AgentAPIError(str(exc), 409) from exc
        if isinstance(exc, ReportStorageError):
            raise AgentAPIError(str(exc), 503) from exc
        if not _conditional:
            logger.exception('OSS report upload ticket failed for Run %s', run_id)
        raise AgentAPIError('OSS report upload service is unavailable', 503) from exc


def _validate_completion_report(report):
    if not isinstance(report, dict) or set(report) != {'object_key', 'size', 'sha256'}:
        raise AgentAPIError('Completion report fields are invalid')
    size = report.get('size')
    sha256 = report.get('sha256')
    object_key = report.get('object_key')
    if type(size) is not int or size < 13 or size > MAX_REPORT_BYTES:
        raise AgentAPIError('report size is invalid', 413 if type(size) is int and size > MAX_REPORT_BYTES else 400)
    if type(sha256) is not str or not SHA256_RE.fullmatch(sha256):
        raise AgentAPIError('report sha256 is invalid')
    if type(object_key) is not str or not object_key.startswith('simc_agent_results/'):
        raise AgentAPIError('report object_key is invalid')
    return report


def _validate_evidence_identity(payload):
    from simc_conditional_evidence import MAX_COMPRESSED_BYTES
    if type(payload.get('size')) is not int or not 0 < payload['size'] <= MAX_COMPRESSED_BYTES:
        raise AgentAPIError('Conditional evidence size is invalid')
    if type(payload.get('sha256')) is not str or not SHA256_RE.fullmatch(payload['sha256']):
        raise AgentAPIError('Conditional evidence sha256 is invalid')


def validate_completion_metadata(payload):
    allowed = {'lease_token', 'instance_id', 'completion_id', 'status', 'stdout', 'stderr', 'report'}
    if 'scene_sha256' in payload and not re.fullmatch('[0-9a-f]{64}', str(payload['scene_sha256'])):
        raise AgentAPIError('Invalid scene digest')
    if set(payload) not in (allowed, allowed | {'conditional_evidence'}, allowed | {'scene_sha256'}):
        raise AgentAPIError('Completion metadata fields are invalid')
    for field, limit in (('instance_id', 128), ('completion_id', 64),
                         ('stdout', COMPLETION_TEXT_MAX_BYTES),
                         ('stderr', COMPLETION_TEXT_MAX_BYTES)):
        value = payload.get(field)
        if not isinstance(value, str) or (field in ('instance_id', 'completion_id') and not value) or len(value.encode('utf-8')) > limit:
            raise AgentAPIError(f'{field} is invalid', 413 if field in ('stdout', 'stderr') else 400)
    if payload['status'] not in TERMINAL:
        raise AgentAPIError('status has invalid value')
    if not COMPLETION_RE.fullmatch(payload['completion_id']):
        raise AgentAPIError('completion_id has invalid format')
    if payload['status'] == 'completed':
        _validate_completion_report(payload['report'])
    elif payload['report'] is not None:
        raise AgentAPIError('failed status must not include report')
    if 'conditional_evidence' in payload:
        evidence = payload['conditional_evidence']
        if payload['status'] != 'completed':
            raise AgentAPIError('failed status must not include conditional evidence')
        if (not isinstance(evidence, dict)
                or set(evidence) != {'protocol_version', 'object_key', 'size', 'sha256'}
                or type(evidence['protocol_version']) is not int or evidence['protocol_version'] != 1
                or type(evidence['object_key']) is not str
                or not evidence['object_key'].startswith('simc_conditional_evidence/v1/')):
            raise AgentAPIError('Conditional evidence fields are invalid')
        _validate_evidence_identity(evidence)
    return payload


def _finalize_task(task, now):
    runs = list(SimulationRun.objects.select_for_update().filter(task=task).order_by('sequence'))
    if any(run.status not in TERMINAL for run in runs):
        task.current_status = 1
        task.completed_at = None
        task.save(update_fields=['current_status', 'completed_at', 'modified_time'])
        return
    if task.mode == 'attribute_sweep' and runs:
        from botend.services.simc_attribute_search import advance_attribute_search
        latest = max(run.round_number for run in runs)
        current = [run for run in runs if run.round_number == latest]
        if all(run.status == 'completed' for run in current):
            try:
                advancement = advance_attribute_search(task.pk, expected_started_at=task.started_at)
            except ValueError as exc:
                # The measured Run and its report are valid even if the next
                # search round cannot be planned. Persist that domain failure
                # instead of rolling back completion into an endless lease retry.
                task.current_status = 3
                task.completed_at = now
                task.error_detail = f'属性寻优推进失败：{exc}'[:8000]
                task.save(update_fields=[
                    'current_status', 'completed_at', 'error_detail', 'modified_time',
                ])
                return
            if advancement.get('appended') or advancement.get('awaiting'):
                task.current_status = 1
                task.completed_at = None
                task.save(update_fields=['current_status', 'completed_at', 'modified_time'])
                return
            task.refresh_from_db(fields=['analysis_result'])
    completed = [run for run in runs if run.status == 'completed']
    failed = [run for run in runs if run.status == 'failed']
    from botend.services.simc_task_result_storage import candidate_references, result_reference
    task.analysis_result = {
        **(task.analysis_result if isinstance(task.analysis_result, dict) else {}),
        'total': len(runs), 'succeeded': len(completed), 'failed': len(failed),
        'candidates': candidate_references(runs),
    }
    task.completed_at = now
    # Match the established local worker contract: comparison Tasks succeed when
    # at least one candidate succeeds; attribute search is all-or-nothing.
    if completed and not (task.mode == 'attribute_sweep' and failed):
        task.current_status = 2
        task.error_detail = None
        summary = result_reference(runs)
        task.result_summary = json.dumps(summary, ensure_ascii=False)
        artifacts = list(SimcTaskArtifact.objects.filter(task=task, artifact_type='html_report').order_by('run__sequence'))
        task.result_file = ','.join(row.file_path.rsplit('/', 1)[-1] for row in artifacts)
    else:
        task.current_status = 3
        task.error_detail = '; '.join(filter(None, (row.error_detail for row in failed)))[:8000] or 'Run failed'
    task.save(update_fields=['current_status', 'completed_at', 'error_detail', 'result_summary',
                             'result_file', 'analysis_result', 'modified_time'])


def complete_run(run_id, metadata, authorization):
    discovered_agent = authenticate_bearer(authorization, lock=False)
    metadata = validate_completion_metadata(metadata)
    status = metadata['status']

    # Authenticate and validate the Run fence before any OSS request. The locked
    # transaction below repeats this check before committing authoritative state.
    task_id = SimulationRun.objects.filter(pk=run_id).values_list('task_id', flat=True).first()
    if task_id is None:
        raise AgentAPIError('Run not found', 404)
    with transaction.atomic():
        try:
            locked_task = SimcTask.objects.select_for_update().get(pk=task_id)
            run_for_key = SimulationRun.objects.select_for_update().get(pk=run_id, task=locked_task)
            run_for_key.task = locked_task
        except (SimcTask.DoesNotExist, SimulationRun.DoesNotExist):
            raise AgentAPIError('Run not found', 404)
        locked_agent = authenticate_bearer(authorization, lock=True)
        if locked_agent.pk != discovered_agent.pk:
            raise AgentAPIError('Agent identity changed during completion', 409)
        if locked_agent.backend_id != discovered_agent.backend_id:
            raise AgentAPIError('Agent backend changed during completion', 409)
        if locked_task.backend_id != locked_agent.backend_id:
            raise AgentAPIError('Task belongs to another backend', 403)
        from botend.services.simc_benchmark_purge import task_has_active_panel_purge
        if task_has_active_panel_purge(task_id):
            raise AgentAPIError('Panel purge is in progress', 409)
        if run_for_key is None:
            raise AgentAPIError('Run not found', 404)
        task_id = run_for_key.task_id
        if run_for_key.task.execution_owner != SimcTask.EXECUTION_OWNER_AGENT:
            raise AgentAPIError('Task is not agent-owned', 409)
        # A terminal Run is immutable: the first valid completion won.  Any later
        # completion is only a duplicate acknowledgement so an Agent can discard a
        # locally durable outbox entry; it must not re-validate its old lease or
        # overwrite the authoritative result.
        if run_for_key.status in ('cancelled', 'canceled'):
            raise AgentAPIError('Run was cancelled', 409, {'code': 'run_cancelled'})
        if run_for_key.status in TERMINAL:
            return {'run_id': run_for_key.pk, 'status': run_for_key.status, 'idempotent': True}
        try:
            _validate_fence(
                run_for_key, locked_agent, metadata['lease_token'], metadata['instance_id'],
                timezone.now(), require_unexpired=True, require_lease_agent=False,
            )
        except AgentAPIError as exc:
            if (exc.status == 409 and str(exc) == 'Lease conflict'
                    and isinstance(metadata.get('lease_token'), str)
                    and LEASE_TOKEN_RE.fullmatch(metadata['lease_token'])):
                # A stale durable terminal record cannot win against the current
                # lease; acknowledge it solely so its Agent removes the outbox file.
                return {'run_id': run_for_key.pk, 'status': run_for_key.status, 'idempotent': True}
            raise
        if run_for_key.status != 'running':
            raise AgentAPIError('Run is not running', 409)

        try:
            conditional = read_frozen_conditional_execution(run_id)
        except ValidationError as exc:
            raise AgentAPIError('; '.join(exc.messages), 409) from exc
    report = metadata['report']
    evidence = metadata.get('conditional_evidence')
    if conditional is None and evidence is not None:
        raise AgentAPIError('Ordinary Run must not include conditional evidence')
    if conditional is not None and status == 'completed' and evidence is None:
        raise AgentAPIError('Conditional completion requires evidence')
    candidate_snapshot = deepcopy(run_for_key.candidate_params)
    context_snapshot = (run_for_key.resource_manifest or {}).get(CONTEXT_KEY)
    evidence_body = None
    if conditional is not None and status == 'completed':
        from botend.services.simc_conditional_evidence_storage import download_evidence, object_key_for_run as evidence_key
        from botend.services.simc_agent_oss import ReportStorageError, ReportValidationError
        if evidence['object_key'] != evidence_key(run_for_key, lease_fence=run_for_key.lease_token_hash):
            raise AgentAPIError('Evidence object does not belong to this Run lease', 409)
        try:
            evidence_body = download_evidence(run_for_key, object_key=evidence['object_key'],
                expected_size=evidence['size'], expected_sha256=evidence['sha256'],
                expected_lease_fence=run_for_key.lease_token_hash)
            validate_prepared_context(run_for_key, evidence_body['prepared_input'])
        except (ReportValidationError, ValidationError) as exc:
            raise AgentAPIError('Conditional evidence validation failed', 422) from exc
        except ReportStorageError as exc:
            raise AgentAPIError('Conditional evidence storage unavailable', 503) from exc
    report_html = ''
    summary = {}
    if status == 'completed':
        from botend.services.simc_agent_oss import (
            ReportStorageError, ReportValidationError, download_report_html,
            object_key_for_run, public_report_url, verify_uploaded_report,
        )
        expected_key = object_key_for_run(run_for_key)
        if report['object_key'] != expected_key:
            raise AgentAPIError('Report object does not belong to this Run', 409)
        try:
            public_report_url(expected_key)
            verify_uploaded_report(
                object_key=expected_key, size=report['size'], sha256=report['sha256'],
                lease_fence=run_for_key.lease_token_hash,
            )
            report_html, _report_sha256 = download_report_html(
                expected_key,
                expected_size=report['size'],
                expected_sha256=report['sha256'],
                expected_lease_fence=run_for_key.lease_token_hash,
            )
        except ReportValidationError as exc:
            raise AgentAPIError(str(exc), 422) from exc
        except ReportStorageError as exc:
            raise AgentAPIError(str(exc), 503) from exc

        # Frozen input/report analysis is CPU-heavy. Do not hold Task/Run/Agent
        # locks while parsing: sibling upload tickets and lease heartbeats use
        # those same locks. Revalidate ownership, cancellation and lease below
        # before persisting any summary or artifact.
        from botend.controller.plugins.simc.SimcMonitor import SimcMonitor
        summary = SimcMonitor.validate_simulation_semantics(
            metadata['stdout'],
            report_html=report_html,
            extract_gear_ratings=(
                isinstance(run_for_key.candidate_params, dict)
                and run_for_key.candidate_params.get('candidate_type')
                == 'attribute_baseline_probe'
            ),
        )
        from botend.services.simc_equipment_effect_validation import (
            is_equipment_effect_candidate, validate_equipment_effect_report,
        )
        if is_equipment_effect_candidate(run_for_key.candidate_params):
            from simc_equipment_control import extract_native_proof
            try:
                native_proof = extract_native_proof(metadata['stdout'])
            except ValueError:
                native_proof = {}  # Malformed evidence is invalid, not absent.
            summary['equipment_effect_validation'] = validate_equipment_effect_report(
                report_html, run_for_key.candidate_params, native_proof=native_proof,
                **({'conditional_authorization': conditional['conditional_authorization'],
                    'prepared_input': evidence_body['prepared_input'],
                    'report_json': evidence_body['report_json']}
                   if conditional is not None else {}),
            )

    with transaction.atomic():
        try:
            task = SimcTask.objects.select_for_update().get(pk=task_id)
            run = SimulationRun.objects.select_for_update().get(pk=run_id, task=task)
        except (SimcTask.DoesNotExist, SimulationRun.DoesNotExist):
            raise AgentAPIError('Run not found', 404)
        from botend.services.simc_benchmark_purge import (
            artifact_key_has_active_panel_purge,
            task_has_active_panel_purge,
        )
        if (
            task_has_active_panel_purge(task.pk)
            or (
                report is not None
                and artifact_key_has_active_panel_purge(report.get('object_key'))
            )
        ):
            raise AgentAPIError('Panel purge is in progress', 409)
        agent = authenticate_bearer(authorization, lock=True)
        if agent.pk != discovered_agent.pk:
            raise AgentAPIError('Agent identity changed during completion', 409)
        # Row rotation within the original Backend remains valid with the old
        # lease/instance; neither party may move Backend while I/O is unlocked.
        if agent.backend_id != discovered_agent.backend_id:
            raise AgentAPIError('Agent backend changed during completion', 409)
        if task.backend_id != agent.backend_id:
            raise AgentAPIError('Task belongs to another backend', 403)
        if task.execution_owner != SimcTask.EXECUTION_OWNER_AGENT:
            raise AgentAPIError('Task is not agent-owned', 409)
        if run.status in ('cancelled', 'canceled'):
            raise AgentAPIError('Run was cancelled', 409, {'code': 'run_cancelled'})
        if run.status in TERMINAL:
            return {'run_id': run.pk, 'status': run.status, 'idempotent': True}
        now = timezone.now()
        _validate_fence(run, agent, metadata['lease_token'], metadata['instance_id'], now,
                        require_unexpired=True, require_lease_agent=False)
        if run.status != 'running':
            raise AgentAPIError('Run is not running', 409)

        try:
            if (run.candidate_params != candidate_snapshot
                    or (run.resource_manifest or {}).get(CONTEXT_KEY) != context_snapshot):
                raise AgentAPIError('Conditional candidate/context changed during completion', 409)
            if read_frozen_conditional_execution(run_id) != conditional:
                raise AgentAPIError('Conditional freeze changed during completion', 409)
        except ValidationError as exc:
            raise AgentAPIError('; '.join(exc.messages), 409) from exc
        claim = (run.resource_manifest or {}).get('scene_claim')
        if claim and run.lease_agent_id != agent.pk:
            if run.resource_manifest.get('scene_required'):
                raise AgentAPIError('场景租约执行节点不匹配', 409)
            claim = None
        if status == 'completed':
            if claim:
                from botend.services.simc_scene_selection import verified_run
                summary['scene_sha256'] = metadata.get('scene_sha256')
                if run.resource_manifest.get('trinket34'):
                    summary['trinket34_agent'] = agent.pk
                if ((run.resource_manifest or {}).get('scene_required')
                        and not verified_run(claim, agent.pk, summary, claim)):
                    summary.update(valid=False, reason='执行文件摘要、分支、构建或修订号与认领实测不符')
            if summary.get('dps') is None or not re.search(r'\bDPS=', metadata['stdout']):
                raise AgentAPIError('SimC result does not contain DPS')
            SimcTaskArtifact.objects.update_or_create(
                task=task, run=run, artifact_type='html_report',
                defaults={
                    'file_path': report['object_key'],
                    'file_size': report['size'],
                    'content_hash': report['sha256'],
                },
            )
            run.result_summary = summary
            if summary.get('valid'):
                run.error_detail = None
            else:
                status = 'failed'
                run.error_detail = str(
                    summary.get('reason') or 'SimC结果语义无效'
                )[:8000]
        else:
            detail = (metadata['stderr'].strip() or metadata['stdout'].strip()
                      or 'Agent execution failed')
            run.error_detail = detail[:8000]
            run.result_summary = None
        run.status = status
        run.completed_at = now
        run.completion_id = metadata['completion_id']
        run.save(update_fields=['status', 'completed_at', 'completion_id',
                                'result_summary', 'error_detail'])
        _finalize_task(task, now)
        agent.last_seen_at = now
        agent.status = agent.STATUS_ONLINE
        agent.save(update_fields=['last_seen_at', 'status', 'updated_at'])
    try:
        reconcile_execution_for_task(task.pk)
    except (IntegrityError, ValueError):
        logger.exception('Benchmark projection reconcile failed for completed task %s', task.pk)
    return {'run_id': run.pk, 'status': run.status, 'idempotent': False}

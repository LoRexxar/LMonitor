"""Transactional benchmark execution orchestration and safe result projection.

Task/Run are private execution inputs. Execution/Case/Result are the durable aggregate
and the only source used by dashboard and public read paths.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from copy import deepcopy
from datetime import timezone as datetime_timezone

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, Func, JSONField, Prefetch, Q, Value, When
from django.utils import timezone

from botend.constants.hero_talents import (
    normalize_hero_subtree_names_zh, normalize_hero_subtree_title_zh,
)
from botend.constants.wow import CLASS_CN, SPEC_CN, SPEC_ICON
from botend.models import (
    SimcBenchmarkCandidate, SimcBenchmarkCase, SimcBenchmarkExecution,
    SimcBenchmarkPanel, SimcBenchmarkProfile, SimcBenchmarkResult,
    SimcBenchmarkScenario, SimcTask, SimcTaskArtifact, SimulationRun,
)
from botend.services.simc_agent_oss import (
    ReportStorageError, public_legacy_report_url, public_report_url,
)
from botend.services.simc_benchmark_config import (
    MAX_PANEL_CONFIG_BYTES, SIMC_FIGHT_STYLES, SIMC_RAID_BUFFS, benchmark_item_displays, has_chinese_label,
    build_execution_plan,
)
from botend.services.simc_composer import (
    SIMC_CLASS_RAID_BUFFS, SIMC_EXTRA_OPTIONS,
)
from botend.services.simc_benchmark_noise_display import apply_noise_display
from botend.services.simc_benchmark_result_evidence import load_candidate_result_evidence
from botend.services.simc_consumables import simc_consumable_option
from botend.services.simc_player_config import parse_manual_player_config
from botend.services.simc_talent_titles import (
    frozen_talent_display_name, frozen_talent_display_names,
)
from botend.services.simc_task_service import (
    TaskCreationError, TaskPreparedResourceChanged, TaskValidationUnavailable,
    _compute_content_hash, create_task, prepare_task_creation,
)


def _identity_display_context(swap):
    ref = swap.get('item_identity')
    if ref:
        return {'item_identity': ref, 'game_build': ref['game_build'], 'is_ptr': ref['is_ptr']}
    # An old frozen candidate is not retroactively assigned today's identity.
    return {'legacy_identity': True, **{key: swap[key] for key in ('game_build', 'is_ptr') if key in swap}}

from botend.services.task_rerun import create_rerun, TaskRerunError
from botend.services.simc_benchmark_targeting import select_rerun_coordinates
from botend.wow.talents.default_versions import DEFAULT_TALENT_VERSIONS

TASK_PENDING = 0
TASK_RUNNING = 1
TASK_SUCCESS = 2
TASK_FAILED = 3
TASK_CANCELLED = 5
TASK_TERMINAL = frozenset((TASK_SUCCESS, TASK_FAILED, TASK_CANCELLED))
TASK_STATUS_NAMES = {
    TASK_PENDING: 'pending', TASK_RUNNING: 'running', TASK_SUCCESS: 'success',
    TASK_FAILED: 'failed', TASK_CANCELLED: 'cancelled',
}
TASK_STATUS_LABELS = {
    'pending': '待运行', 'running': '运行中', 'success': '成功',
    'failed': '失败', 'cancelled': '已取消',
}
RUN_STATUS_NAMES = {
    'pending': 'pending', 'running': 'running', 'completed': 'success',
    'failed': 'failed', 'cancelled': 'cancelled', 'canceled': 'cancelled',
}
_SPEC_CN_BY_NORMALIZED_NAME = {
    re.sub(r'[^a-z0-9]', '', name.lower()): label
    for name, label in SPEC_CN.items()
}
_SPEC_ICON_BY_NORMALIZED_KEY = {
    f"{re.sub(r'[^a-z0-9]', '', class_name.lower())}_"
    f"{re.sub(r'[^a-z0-9]', '', spec_name.lower())}": icon_url
    for (class_name, spec_name), icon_url in SPEC_ICON.items()
}
_TALENT_VERSION_BY_BRANCH = {
    item['branch']: item['key'] for item in DEFAULT_TALENT_VERSIONS
}
_ERROR_LIMIT = 240
_ABSOLUTE_PATH = re.compile(
    r'(?:[A-Za-z]:[\\/]|/)(?:[^\s;:,]+[\\/])*[^\s;:,]*'
)


class BenchmarkExecutionConflict(RuntimeError):
    """Retryable preflight unavailability or resource drift during creation."""


def _ensure_panel_not_purging(panel_id):
    from botend.services.simc_benchmark_purge import panel_has_active_purge
    if panel_has_active_purge(panel_id):
        raise BenchmarkExecutionConflict('Panel purge is in progress')


def _validation_error(message, field=None):
    raise ValidationError({field: message} if field else message)


def _requester_id(requested_by):
    if requested_by is None:
        return None
    value = getattr(requested_by, 'pk', requested_by)
    if type(value) is not int or value <= 0:
        _validation_error('requested_by 必须是有效用户', 'requested_by')
    return value


def _requester_is_superuser(requested_by):
    """Allow the authenticated superuser to operate another owner's panel."""
    return bool(getattr(requested_by, 'is_superuser', False))


def _spec_display_name(value, spec_key=None):
    """Format known specializations as Chinese ``spec-class`` read-model text."""
    text = str(value or '').strip()
    normalized = re.sub(r'[^a-z0-9]', '', text.lower())
    direct = _SPEC_CN_BY_NORMALIZED_NAME.get(normalized)
    if not direct:
        for name, label in sorted(_SPEC_CN_BY_NORMALIZED_NAME.items(), key=lambda item: -len(item[0])):
            if normalized.endswith(name):
                direct = label
                break
    if not direct:
        normalized_key = re.sub(r'[^a-z0-9]', '', str(spec_key or '').lower())
        for name, label in sorted(_SPEC_CN_BY_NORMALIZED_NAME.items(), key=lambda item: -len(item[0])):
            if normalized_key.endswith(name):
                direct = label
                break
    if not direct:
        return text

    class_name = ''
    normalized_key = re.sub(r'[^a-z0-9]', '', str(spec_key or '').lower())
    for name, label in CLASS_CN.items():
        if normalized_key.startswith(re.sub(r'[^a-z0-9]', '', name.lower())):
            class_name = label
            break
    return f'{direct}-{class_name}' if class_name else direct


def _option_gain_spec_display_name(value, spec_key=None):
    """Use the canonical ``专精 · 职业`` label only on the gain table."""
    label = _spec_display_name(value, spec_key)
    if '-' not in label:
        return label
    spec_label, class_label = label.rsplit('-', 1)
    return f'{spec_label} · {class_label}'


def _normalize_trigger_slot(trigger, scheduled_slot):
    choices = {value for value, _label in SimcBenchmarkExecution.TRIGGER_CHOICES}
    if trigger not in choices:
        _validation_error('trigger 无效', 'trigger')
    if trigger == SimcBenchmarkExecution.TRIGGER_MANUAL:
        if scheduled_slot is not None:
            _validation_error('manual execution 不允许 scheduled_slot', 'scheduled_slot')
        return None
    if scheduled_slot is None:
        _validation_error('schedule execution 必须提供 scheduled_slot', 'scheduled_slot')
    if not timezone.is_aware(scheduled_slot):
        _validation_error('scheduled_slot 必须包含时区', 'scheduled_slot')
    # Scheduler slots have second precision.  This makes retries from stores with
    # different fractional-second precision identify the same logical slot.
    return scheduled_slot.astimezone(datetime_timezone.utc).replace(microsecond=0)


def _canonical_hash(value):
    encoded = json.dumps(
        value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
    ).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _safe_snapshot(panel, plan, *, execution_mode='supplement'):
    """Freeze normalized definitions once; cases contain references only."""
    resources, profiles, cases = {}, {}, []
    candidate_definitions = [{
        'key': 'baseline', 'label': 'Baseline', 'candidate_type': 'base',
        'icon_url': '', 'source_label': '',
        'params': {'candidate_type': 'base', 'is_base': True},
    }] + deepcopy(plan['candidates'])
    # 内部对照也属于冻结执行定义，但不会成为公开装备列表中的候选。
    definitions_by_key = {item['key']: item for item in candidate_definitions}
    for coordinate in plan['cases']:
        for candidate in coordinate['candidates']:
            params = candidate.get('candidate_params') or {}
            if not (params.get('equipment_effect_control') or params.get('effect_baseline_key')):
                continue
            definition = definitions_by_key.get(candidate['candidate_key'])
            if definition is None:
                definition = {
                    'key': candidate['candidate_key'], 'label': candidate['candidate_label'],
                    'candidate_type': candidate['candidate_type'],
                    'icon_url': '', 'source_label': '', 'params': deepcopy(params),
                }
                candidate_definitions.append(definition)
                definitions_by_key[definition['key']] = definition
            elif params.get('effect_baseline_key'):
                definition['params']['effect_baseline_key'] = params['effect_baseline_key']
                if params.get('equipment_effect_policy'):
                    definition['params']['equipment_effect_policy'] = deepcopy(params['equipment_effect_policy'])
    for row in plan['cases']:
        resource_key = _canonical_hash({
            'backend_id': row['backend_id'], 'profile_id': row['profile_id'],
            'apl_id': row['apl_id'], 'template_id': row['template_id'],
            'talent_string_id': row.get('talent_string_id'),
        })
        resources.setdefault(resource_key, deepcopy(row['resources']))
        profiles.setdefault(row['profile_key'], {
            'key': row['profile_key'], 'label': row['profile_label'],
            'resource_key': resource_key,
        })
        cases.append({
            'spec_key': row['spec_key'], 'scenario_key': row['scenario_key'],
            'profile_key': row['profile_key'], 'resource_key': resource_key,
            'candidate_keys': [item['candidate_key'] for item in row['candidates']],
        })
    snapshot = {
        'version': 2, 'panel': deepcopy(plan['panel']),
        'specs': deepcopy(plan['specs']), 'scenarios': deepcopy(plan['scenarios']),
        'profiles': list(profiles.values()),
        'candidates': candidate_definitions, 'resources': resources,
        'execution_mode': execution_mode,
        'excluded_candidates': deepcopy(plan.get('excluded_candidates', [])),
        # A full rerun is an atomic replacement from the panel's perspective:
        # its output is eligible for the aggregate only after every frozen input
        # has succeeded and the Execution has received its publication seal.
        # The explicit marker keeps pre-policy historical executions readable
        # without retroactively changing their established projection.
        'result_publication': 'atomic_full' if execution_mode == 'full' else 'incremental',
        'cases': cases, 'case_count': plan['case_count'], 'run_count': plan['run_count'],
    }
    if execution_mode == 'targeted':
        snapshot['result_publication'] = 'atomic_targeted'
        snapshot['rerun_selection'] = deepcopy(plan['rerun_selection'])
    size = len(json.dumps(snapshot, sort_keys=True, separators=(',', ':'),
                          ensure_ascii=False).encode('utf-8'))
    if size > MAX_PANEL_CONFIG_BYTES:
        _validation_error(f'Execution snapshot exceeds {MAX_PANEL_CONFIG_BYTES} bytes')
    return snapshot


def _coordinate_hash(case):
    return _canonical_hash({
        'spec_key': case['spec_key'], 'scenario_key': case['scenario_key'],
        'profile_key': case['profile_key'],
    })


def _task_name(panel_id, execution_id, case):
    # Every component is a stable business key; ids disambiguate renamed panels.
    value = (
        f'benchmark panel-{panel_id} execution-{execution_id} '
        f'{case["spec_key"]} {case["scenario_key"]} {case["profile_key"]}'
    )
    return value[:200]


def _preflight_error(coordinate, exc):
    """Project a coordinate-bound, path-scrubbed validator failure."""
    detail = getattr(exc, 'details', None)
    messages = []
    if isinstance(detail, dict):
        diagnostics = detail.get('diagnostics')
        if isinstance(diagnostics, list):
            messages.extend(
                item.get('message') for item in diagnostics
                if isinstance(item, dict) and item.get('message')
            )
        messages.extend(value for value in (
            detail.get('error'), detail.get('message'),
        ) if value)
        nested = detail.get('details')
        if isinstance(nested, dict):
            authoritative = nested.get('authoritative_error')
            if isinstance(authoritative, dict):
                messages.extend(value for value in (
                    authoritative.get('code'), authoritative.get('message'),
                ) if value)
    reason = '; '.join(str(item) for item in messages) or str(exc)
    coordinate_label = ' / '.join(str(coordinate[key]) for key in (
        'spec_key', 'scenario_key', 'profile_key',
    ))
    resource_label = (
        f'Profile #{coordinate["profile_id"]}, APL #{coordinate["apl_id"]}, '
        f'Template #{coordinate["template_id"]}, Backend #{coordinate["backend_id"]}'
    )
    safe_reason = _safe_error(reason) or '预检失败'
    return f'{coordinate_label} ({resource_label}): {safe_reason}'


def _candidate_input_identity(candidate):
    """Only executable candidate input participates in cross-execution reuse."""
    params = candidate.get('candidate_params')
    candidate_type = candidate.get('candidate_type')
    # Retry manifests contain normalized execution candidates: the type lives
    # inside their frozen params, not at the original planning envelope level.
    # Preserve explicit types (including invalid/conflicting values) verbatim.
    if 'candidate_type' not in candidate and isinstance(params, dict):
        candidate_type = params.get('candidate_type')
    return _canonical_hash({
        'key': candidate.get('candidate_key'),
        'candidate_type': candidate_type,
        'candidate_params': params,
    })


def _candidate_item_level(candidate):
    """Read optional item level from the frozen executable candidate input."""
    params = candidate.get('candidate_params')
    if not isinstance(params, dict):
        return None
    if params.get('gear_swaps'):
        levels = {_candidate_item_level({'candidate_params': {'gear_swap': swap}})
                  for swap in params['gear_swaps']}
        return next(iter(levels)) if len(levels) == 1 else None
    gear_swap = params.get('gear_swap')
    if not isinstance(gear_swap, dict):
        gear_swap = params
    for key in ('item_level', 'ilevel'):
        value = gear_swap.get(key)
        if value is None:
            continue
        try:
            item_level = int(value)
        except (TypeError, ValueError):
            continue
        if item_level > 0:
            return item_level
    raw_value = str(gear_swap.get('raw_value') or '')
    match = re.search(r'(?:^|,)\s*(?:ilevel|item_level)=(\d+)(?=,|$)', raw_value, re.I)
    return int(match.group(1)) if match and int(match.group(1)) > 0 else None


def _candidate_item_id(candidate):
    """Read the canonical item id used to group item-level variants in result charts."""
    params = candidate.get('candidate_params')
    if not isinstance(params, dict):
        return None
    gear_swap = params.get('gear_swap')
    if not isinstance(gear_swap, dict):
        gear_swap = params
    for key in ('item_id', 'id'):
        value = gear_swap.get(key)
        if value is None:
            continue
        try:
            item_id = int(value)
        except (TypeError, ValueError):
            continue
        if item_id > 0:
            return item_id
    raw_value = str(gear_swap.get('raw_value') or '')
    match = re.search(r'(?:^|,)\s*(?:id|item_id)=(\d+)(?=,|$)', raw_value, re.I)
    return int(match.group(1)) if match and int(match.group(1)) > 0 else None


def _candidate_bonus_ids(candidate):
    """读取候选装备中参与具体变体匹配的 bonus id。"""
    params = candidate.get('candidate_params')
    if not isinstance(params, dict):
        return ()
    gear_swap = params.get('gear_swap')
    if not isinstance(gear_swap, dict):
        gear_swap = params
    values = gear_swap.get('bonus_ids', gear_swap.get('bonus_id'))
    if isinstance(values, str):
        values = re.split(r'[/;: ]+', values)
    elif not isinstance(values, (tuple, list, set)):
        values = [values] if values not in (None, '') else []
    raw_value = str(gear_swap.get('raw_value') or '')
    raw_match = re.search(r'(?:^|,)\s*bonus_id=([^,]+)', raw_value, re.I)
    if raw_match:
        values = [*values, *re.split(r'[/;: ]+', raw_match.group(1))]
    normalized = set()
    for value in values:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            continue
        if parsed > 0:
            normalized.add(parsed)
    return tuple(sorted(normalized))


def _embellishment_result_display(candidates):
    """Resolve the selected effect, not its carrier, from canonical item facts."""
    from botend.models import WowItemSnapshot, WowItemVariantSnapshot
    from botend.services.wow_item_text import crafting_property_text
    from simc_equipment_control import equipment_rules

    selected, token_bonuses = {}, {}
    for candidate in candidates:
        params = candidate.get('candidate_params', candidate.get('params')) or {}
        swap = params.get('gear_swap')
        if (not isinstance(swap, dict) or params.get('gear_swaps')
                or params.get('equipment_effect_control')):
            continue
        rules = (params.get('equipment_effect_policy') or {}).get('rules') or equipment_rules()
        bonuses = set(_candidate_bonus_ids({'candidate_params': params}))
        tokens = {token for token, rule in rules.get('embellishments', {}).items()
                  if rule.get('bonus_id') in bonuses}
        explicit = re.search(r'(?:^|,)\s*embellishment=([a-z0-9_]+)(?=,|$)',
                             str(swap.get('raw_value') or ''))
        if explicit:
            tokens.add(explicit.group(1))
        if tokens:
            selected[candidate.get('candidate_key', candidate.get('key'))] = sorted(tokens)
            for token in tokens:
                bonus = rules.get('embellishments', {}).get(token, {}).get('bonus_id')
                # 8960 is the shared embellishment marker, not an effect identity.
                if isinstance(bonus, int) and bonus > 0 and bonus != 8960:
                    token_bonuses.setdefault(token, set()).add(bonus)
    if not selected:
        return {}
    fields = ('simc_token', 'name_zh', 'name', 'description_zh', 'description')
    rows = list(WowItemSnapshot.objects.filter(
        catalog_type='embellishment',
        simc_token__in={token for tokens in selected.values() for token in tokens},
    ).values(*fields))
    direct_tokens = {row['simc_token'] for row in rows}
    missing = {token: next(iter(bonuses)) for token, bonuses in token_bonuses.items()
               if token not in direct_tokens and len(bonuses) == 1}
    if missing:
        # Deduplicate historical batches before a bounded, small identity read.
        # Never resolve from a truncated catalog: that could hide ambiguity.
        variants = list(WowItemVariantSnapshot.objects.filter(
            variant_type=WowItemVariantSnapshot.TYPE_EMBELLISHMENT,
            item__catalog_type='embellishment',
        ).order_by().values('item_id', 'bonus_ids').distinct()[:2001])
        item_tokens = {}
        if len(variants) <= 2000:
            for variant in variants:
                for token, bonus in missing.items():
                    if bonus in (variant['bonus_ids'] or []):
                        item_tokens.setdefault(variant['item_id'], set()).add(token)
        if item_tokens:
            for row in WowItemSnapshot.objects.filter(
                pk__in=item_tokens, catalog_type='embellishment',
            ).values('pk', *fields):
                for token in item_tokens[row['pk']]:
                    rows.append({**row, 'simc_token': token})
    names, effects = {}, {}
    for row in rows:
        name = str(row['name_zh'] or row['name'] or '').strip()
        if name:
            names.setdefault(row['simc_token'], set()).add(name)
        for field in ('description_zh', 'description'):
            text = crafting_property_text(row[field])
            if text:
                effects.setdefault(row['simc_token'], {}).setdefault(field, set()).add(text)
    # Missing or ambiguous localized facts retain the exact effect token.
    resolved = {token: next(iter(values)) for token, values in names.items() if len(values) == 1}
    descriptions = {}
    for token, localized in effects.items():
        values = localized.get('description_zh') or localized.get('description', set())
        compact = {text: re.sub(r'\s+', '', text) for text in values}
        # Quality rows often contain a shortened translation or different line
        # breaks. Keep an existing complete body only when every other body is
        # identical or its whole-sentence prefix; numerical conflicts still fail.
        complete = max(values, key=lambda text: (len(compact[text]), len(text), text))
        if all(compact[text] == compact[complete] or (
                compact[complete].startswith(compact[text])
                and re.search(r'[。.!！?？]$', text)) for text in values):
            descriptions[token] = complete
    return {key: {
        'label': '美化：' + ' ＋ '.join(resolved.get(token, token) for token in tokens),
        'tooltip': '\n\n'.join(descriptions.get(token, '美化特效说明暂无可用数据') for token in tokens),
    } for key, tokens in selected.items()}


def _candidate_item_variant_key(candidate):
    """同装等组合共用装等分组；混合装等组合保持完整身份。"""
    params = deepcopy(candidate.get('candidate_params'))
    if not isinstance(params, dict):
        return None
    params.pop('effect_baseline_key', None)
    params.pop('equipment_effect_policy', None)
    if params.get('gear_swaps') and _candidate_item_level(candidate) is not None:
        for swap in params['gear_swaps']:
            swap.pop('ilevel', None)
            swap.pop('item_level', None)
            swap['raw_value'] = re.sub(r'(^|,)\s*(?:ilevel|item_level)=\d+(?=,|$)',
                                      r'\1ilevel=*', str(swap.get('raw_value') or ''), flags=re.I)
    gear_swap = params.get('gear_swap')
    if not isinstance(gear_swap, dict):
        gear_swap = params
    gear_swap.pop('ilevel', None)
    gear_swap.pop('item_level', None)
    if gear_swap.get('raw_value'):
        gear_swap['raw_value'] = re.sub(
            r'(^|,)\s*(?:ilevel|item_level)=\d+(?=,|$)',
            r'\1ilevel=*',
            str(gear_swap['raw_value']),
            flags=re.I,
        )
    canonical = json.dumps(
        {'type': candidate.get('candidate_type'), 'params': params},
        ensure_ascii=False, sort_keys=True, separators=(',', ':'),
    )
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:20]


_ITEM_EFFECT_LINE = re.compile(
    r'^\s*(?:(?:装备|使用)\s*[:：]|(?:equip|use)\s*:)',
    re.I | re.M,
)


def _candidate_display_tooltip(display, candidate):
    """缺失活动变体特效时，保留候选快照里已经冻结的特效文本。"""
    current = str(display.get('tooltip') or '').strip()
    frozen = str(candidate.get('effect') or '').strip()
    if not current:
        return frozen
    if display.get('tooltip_complete') is not False or _ITEM_EFFECT_LINE.search(current):
        return current
    match = _ITEM_EFFECT_LINE.search(frozen)
    if match is None:
        return current
    effect_suffix = frozen[match.start():].strip()
    if not effect_suffix or effect_suffix.casefold() in current.casefold():
        return current
    return f'{current}\n{effect_suffix}'


def _candidate_identities_from_candidates(candidates):
    if not isinstance(candidates, list):
        return {}
    return {
        candidate.get('candidate_key'): _candidate_input_identity(candidate)
        for candidate in candidates
        if isinstance(candidate, dict) and isinstance(candidate.get('candidate_key'), str)
    }


def _task_candidate_identities(task):
    mode_params = task.mode_params if isinstance(task.mode_params, dict) else {}
    manifest = mode_params.get('request_manifest')
    candidates = manifest.get('candidates') if isinstance(manifest, dict) else None
    return _candidate_identities_from_candidates(candidates)


class _CandidateSubsetJSONField(JSONField):
    """Decode MySQL's compressed JSON transport without changing stored data."""

    def from_db_value(self, value, expression, connection):
        if value is not None and connection.vendor == 'mysql':
            import zlib
            value = bytes(value)
            payload = zlib.decompress(value[4:])
            if len(payload) != int.from_bytes(value[:4], 'little'):
                raise ValueError('Invalid compressed candidate JSON length')
            value = payload.decode('utf-8')
        return super().from_db_value(value, expression, connection)


class _CandidateSubset(Func):
    """Filter a frozen array before JSON hydration; retain duplicate positions."""

    arity = 2
    output_field = _CandidateSubsetJSONField()

    def as_mysql(self, compiler, connection, **extra_context):
        candidates, candidate_params = compiler.compile(self.source_expressions[0])
        keys, key_params = compiler.compile(self.source_expressions[1])
        sql = f"""(
            SELECT COALESCE(JSON_ARRAYAGG(JSON_OBJECT(
                'position', subset_candidate.position,
                'candidate', subset_candidate.candidate
            )), JSON_ARRAY())
            FROM JSON_TABLE(
                CASE WHEN JSON_TYPE({candidates}) = 'ARRAY'
                    THEN {candidates} ELSE JSON_ARRAY() END,
                '$[*]' COLUMNS(position FOR ORDINALITY, candidate JSON PATH '$')
            ) AS subset_candidate
            WHERE JSON_TYPE(subset_candidate.candidate) = 'OBJECT'
                AND JSON_TYPE(JSON_EXTRACT(
                    subset_candidate.candidate, '$.candidate_key'
                )) = 'STRING'
                AND JSON_CONTAINS({keys}, JSON_EXTRACT(
                    subset_candidate.candidate, '$.candidate_key'
                ))
        )"""
        # The immutable rule payload repeats heavily between candidates. Keep
        # the filtered JSON byte-for-byte while avoiding large DB wire reads.
        return f'COMPRESS({sql})', (*candidate_params, *candidate_params, *key_params)

    def as_sqlite(self, compiler, connection, **extra_context):
        candidates, candidate_params = compiler.compile(self.source_expressions[0])
        keys, key_params = compiler.compile(self.source_expressions[1])
        # KeyTransform unquotes scalar strings on SQLite. JSON_QUOTE preserves
        # array subtypes but keeps strings (including JSON-looking ones) scalar.
        candidates = f'JSON_QUOTE({candidates})'
        candidate = "CASE WHEN subset_candidate.type = 'object' THEN subset_candidate.value ELSE '{}' END"
        sql = f"""(
            SELECT json_group_array(json_object(
                'position', subset_candidate.key, 'candidate', json({candidate})
            ))
            FROM json_each(CASE WHEN json_type({candidates}) = 'array'
                THEN {candidates} ELSE '[]' END) AS subset_candidate
            WHERE json_type({candidate}, '$.candidate_key') = 'text'
                AND json_extract({candidate}, '$.candidate_key') IN (
                    SELECT value FROM json_each({keys})
                )
        )"""
        return sql, (*candidate_params, *candidate_params, *key_params)


def _load_cached_candidate_identity_rows(task_ids, *, cache, include_ancestors, candidate_keys):
    from itertools import islice
    from django.db.models.fields.json import KeyTransform
    from botend.services import simc_benchmark_identity_cache as derived

    rows = cache if cache is not None else {}
    candidates = KeyTransform('candidates', KeyTransform('request_manifest', 'mode_params'))
    pending = {pk: set(candidate_keys.get(pk, ())) for pk in task_ids}
    visited = {}
    while pending:
        batch = {}
        for pk in list(islice(pending, 20)):
            keys = pending.pop(pk) - visited.get(pk, set())
            if keys:
                batch[pk] = keys
                visited.setdefault(pk, set()).update(keys)
        if not batch:
            continue
        # Read live provenance and content identity, never the candidate body.
        metadata = SimcTask.objects.filter(pk__in=batch).order_by().annotate(
            fingerprint=derived.CandidateFingerprint(candidates),
        ).values('id', 'source_task_id', 'fingerprint')
        metadata = {row['id']: row for row in metadata}
        needed = {}
        for pk, keys in batch.items():
            meta = metadata.get(pk)
            saved = derived.load(pk, meta['fingerprint']) if meta else None
            previous = rows.get(pk)
            rows[pk] = {'source_task_id': meta['source_task_id'] if meta else None,
                        'identities': dict(saved['identities']) if saved else {},
                        '_queried_keys': set(saved['queried_keys']) if saved else set(),
                        '_fingerprint': meta['fingerprint'] if meta else None}
            if previous and previous.get('_fingerprint') == rows[pk]['_fingerprint']:
                rows[pk]['identities'].update(previous['identities'])
                rows[pk]['_queried_keys'].update(previous.get('_queried_keys', ()))
            if saved and saved['complete']:
                rows[pk]['_queried_keys'].update(keys)
            unknown = keys - rows[pk]['_queried_keys']
            if meta and unknown:
                needed[pk] = unknown
            elif not meta:
                rows[pk]['_queried_keys'].update(keys)
        if needed:
            keys_case = Case(*[
                When(pk=pk, then=Value(sorted(keys), output_field=JSONField()))
                for pk, keys in needed.items()
            ], default=Value([], output_field=JSONField()), output_field=JSONField())
            loaded = SimcTask.objects.filter(pk__in=needed).order_by().annotate(
                frozen_candidates=_CandidateSubset(candidates, keys_case),
                fingerprint=derived.CandidateFingerprint(candidates),
            ).values('id', 'source_task_id', 'fingerprint', 'frozen_candidates')
            found = set()
            for row in loaded:
                pk = row['id']
                found.add(pk)
                # The body and fingerprint come from the SAME SQL statement.
                # A concurrent edit must not poison the prior content address.
                if row['fingerprint'] != metadata[pk]['fingerprint']:
                    # Re-read all requested keys against the new content.
                    fresh = _load_task_candidate_identity_rows(
                        [pk], cache=None, include_ancestors=False,
                        candidate_keys={pk: batch[pk]},
                    )
                    rows[pk] = fresh[pk]
                    continue
                payload = [entry['candidate'] for entry in sorted(
                    row['frozen_candidates'], key=lambda entry: entry['position'])]
                identities = _candidate_identities_from_candidates(payload)
                rows[pk]['identities'].update(identities)
                rows[pk]['_queried_keys'].update(needed[pk])
                rows[pk]['source_task_id'] = row['source_task_id']
                derived.store(pk, row['fingerprint'], identities, needed[pk])
            for pk in needed.keys() - found:
                rows[pk] = {'source_task_id': None, 'identities': {},
                            '_queried_keys': set(batch[pk])}
        if include_ancestors:
            for pk, keys in batch.items():
                row = rows[pk]
                missing = keys - row['identities'].keys()
                if missing and row['source_task_id']:
                    pending.setdefault(row['source_task_id'], set()).update(missing)
    return rows


def _load_task_candidate_identity_rows(
        task_ids, *, cache=None, include_ancestors=True, candidate_keys=None,
        derived_cache=False):
    """Return frozen identities in reads of at most 20 Tasks.

    The default retains the full-read two-field schema. With per-Task keys, SQL
    hydrates only matching candidates and the cache tracks queried keys, including
    misses. Further batches merge identities without rereading known keys.
    """
    if derived_cache and candidate_keys is not None:
        return _load_cached_candidate_identity_rows(
            task_ids, cache=cache, include_ancestors=include_ancestors,
            candidate_keys=candidate_keys,
        )
    from itertools import islice
    from django.db.models.fields.json import KeyTransform

    rows = cache if cache is not None else {}
    frozen_candidates = KeyTransform(
        'candidates', KeyTransform('request_manifest', 'mode_params'),
    )
    if candidate_keys is not None:
        pending = {task_id: set(candidate_keys.get(task_id, ())) for task_id in task_ids}
        visited = {}
        while pending:
            batch = {}
            for task_id in list(islice(pending, 20)):
                keys = pending.pop(task_id) - visited.get(task_id, set())
                if keys:
                    batch[task_id] = keys
                    visited.setdefault(task_id, set()).update(keys)
            needed = {}
            for task_id, keys in batch.items():
                cached = rows.get(task_id)
                # No marker means a legacy/full read, which knows every key.
                unknown = keys - cached.get('_queried_keys', keys) if cached is not None else keys
                if unknown:
                    needed[task_id] = unknown
            if needed:
                keys_case = Case(*[
                    When(pk=task_id, then=Value(sorted(keys), output_field=JSONField()))
                    for task_id, keys in needed.items()
                ], default=Value([], output_field=JSONField()), output_field=JSONField())
                loaded = list(SimcTask.objects.filter(pk__in=needed).order_by().annotate(
                    frozen_candidates=_CandidateSubset(frozen_candidates, keys_case),
                ).values('id', 'source_task_id', 'frozen_candidates'))
                # Missing Tasks are negative cached too, with no invented source.
                for task_id, keys in needed.items():
                    cached = rows.setdefault(task_id, {
                        'source_task_id': None, 'identities': {}, '_queried_keys': set(),
                    })
                    cached['_queried_keys'].update(keys)
                for row in loaded:
                    cached = rows[row['id']]
                    # JSON_ARRAYAGG has no ordering guarantee. Last duplicate in
                    # the original array wins, exactly like the full-read path.
                    candidates = [entry['candidate'] for entry in sorted(
                        row['frozen_candidates'], key=lambda entry: entry['position'],
                    )]
                    cached['identities'].update(_candidate_identities_from_candidates(candidates))
                    cached['source_task_id'] = row['source_task_id']
            if include_ancestors:
                for task_id, keys in batch.items():
                    cached = rows[task_id]
                    source_id = cached['source_task_id']
                    missing = keys - cached['identities'].keys()
                    if source_id and missing:
                        pending.setdefault(source_id, set()).update(missing)
        return rows

    pending = {task_id for task_id in task_ids
               if task_id not in rows or '_queried_keys' in rows[task_id]}
    attempted = {task_id for task_id, row in rows.items() if '_queried_keys' not in row}
    while pending:
        batch = list(islice(pending, 20))
        pending.difference_update(batch)
        attempted.update(batch)
        annotations = {'frozen_candidates': frozen_candidates}
        fields = ['id', 'source_task_id', 'frozen_candidates']
        if derived_cache:
            from botend.services import simc_benchmark_identity_cache as derived
            annotations['fingerprint'] = derived.CandidateFingerprint(frozen_candidates)
            fields.append('fingerprint')
        loaded = SimcTask.objects.filter(pk__in=batch).order_by().annotate(
            **annotations,
        ).values(*fields)
        # Remember missing ancestors as well, without inventing identities.
        rows.update((task_id, {'source_task_id': None, 'identities': {}}) for task_id in batch)
        for row in loaded:
            identities = _candidate_identities_from_candidates(row.pop('frozen_candidates'))
            if derived_cache:
                derived.store(row['id'], row['fingerprint'], identities, identities, complete=True)
            source_id = row['source_task_id']
            rows[row['id']] = {'source_task_id': source_id, 'identities': identities}
            if include_ancestors and source_id and source_id not in attempted:
                pending.add(source_id)
    return rows


def _task_candidate_identities_through_source_chain(task):
    """Merge frozen candidate identities from a retry Task and its provenance."""
    tasks = []
    current = task
    seen = set()
    while current is not None and current.pk not in seen:
        tasks.append(current)
        seen.add(current.pk)
        if current.source_task_id is None:
            break
        current = SimcTask.objects.only(
            'id', 'mode_params', 'source_task_id',
        ).get(pk=current.source_task_id)
    identities = {}
    for source in reversed(tasks):
        identities.update(_task_candidate_identities(source))
    return identities


def _normalized_simulation_params_for_identity(params):
    """Canonicalize historical and explicit raid-buff schemas for result reuse.

    Composer historically treated an absent ``raid_buffs`` field as the actor's
    class raid buff.  The explicit schema represents that same behavior as an
    empty extra-buff list plus ``use_class_raid_buff=true``.  When only an
    explicit list existed historically, the equivalent toggle is false.
    """
    normalized = deepcopy(params) if isinstance(params, dict) else {}
    has_raid_buffs = 'raid_buffs' in normalized
    has_class_toggle = 'use_class_raid_buff' in normalized
    if not has_raid_buffs and not has_class_toggle:
        normalized['raid_buffs'] = []
        normalized['use_class_raid_buff'] = True
    elif has_raid_buffs and not has_class_toggle:
        normalized['use_class_raid_buff'] = False
    elif has_class_toggle and not has_raid_buffs:
        normalized['raid_buffs'] = []
    return normalized


def _coordinate_input_identity(coordinate, *, include_resource_versions=False):
    identity = {
        'spec_key': coordinate['spec_key'], 'scenario_key': coordinate['scenario_key'],
        'profile_key': coordinate['profile_key'], 'profile_id': coordinate['profile_id'],
        'apl_id': coordinate['apl_id'], 'template_id': coordinate['template_id'],
        'backend_id': coordinate['backend_id'],
        'simulation_params': _normalized_simulation_params_for_identity(
            coordinate['simulation_params'],
        ),
    }
    if include_resource_versions:
        identity['resource_versions'] = coordinate.get('resource_version_hashes') or {}
    return _canonical_hash(identity)


def _task_resource_version_hashes(task):
    """Return the immutable executable resource versions frozen on one Task."""
    return {
        'profile': task.profile_version.content_hash if task.profile_version_id else None,
        'apl': task.apl_version.content_hash if task.apl_version_id else None,
        'template': task.template_version.content_hash if task.template_version_id else None,
    }


def _execution_contributes_to_projection(execution):
    """普通执行逐候选替换结果；定向重跑须整批成功后统一替换。"""
    if (execution.config_snapshot or {}).get('result_publication') == 'atomic_targeted':
        return execution.status == SimcBenchmarkExecution.STATUS_SUCCESS
    return execution.status != SimcBenchmarkExecution.STATUS_CANCELLED


def _latest_source_tasks_by_coordinate(panel, coordinate_filter=None):
    """Load the latest frozen Task for each coordinate, including failed Cases."""
    case_filters = {'execution__panel_id': panel.pk, 'task__isnull': False}
    if isinstance(coordinate_filter, dict):
        for key in ('spec_key', 'profile_key', 'scenario_key'):
            value = coordinate_filter.get(key)
            if value:
                case_filters[key] = str(value)
    cases = SimcBenchmarkCase.objects.filter(**case_filters)
    if panel.pk == 34:
        from .simc_trinket34 import hidden
        cases = cases.exclude(execution_id__in=hidden())
    # Only the newest Task reference per coordinate is kept. Do not retain
    # historical executable JSON or hydrate resource payloads before it wins.
    cases = cases.exclude(
        execution__status=SimcBenchmarkExecution.STATUS_CANCELLED,
    ).exclude(execution__in=SimcBenchmarkExecution.objects.filter(
        panel_id=panel.pk, config_snapshot__result_publication='atomic_targeted',
    ).exclude(status=SimcBenchmarkExecution.STATUS_SUCCESS)).select_related(
        'task', 'task__profile_version', 'task__talent_version',
    ).defer(
        'task__mode_params', 'task__analysis_result', 'task__result_summary', 'task__ext',
        'task__profile_version__payload', 'task__talent_version__payload',
    ).order_by('-execution_id', '-id')
    source_tasks = {}
    for case in cases.iterator(chunk_size=20):
        task = case.task
        coordinate = _coordinate_input_identity({
            'spec_key': case.spec_key, 'scenario_key': case.scenario_key,
            'profile_key': case.profile_key, 'profile_id': task.profile_id,
            'apl_id': task.apl_id, 'template_id': task.template_id,
            'backend_id': task.backend_id, 'simulation_params': task.simulation_params or {},
        })
        source_tasks.setdefault(coordinate, task)
    return source_tasks


def _reusable_candidate_tasks_by_coordinate(
        panel, coordinate_filter=None, *, include_resource_versions=False,
        summary_only=False, coordinate_plans=None):
    """Load the newest successful provenance for each coordinate/candidate identity.

    A full rerun is an asynchronous replacement. Its successful candidates must
    supersede older rows individually, while candidates that are still pending or
    failed continue to fall back to the last successful immutable Result. Ordering
    newest-first and deduplicating by executable identity provides that atomic
    per-candidate replacement without deleting historical rows.
    """
    coordinates = {}
    case_filters = {
        'execution__panel_id': panel.pk,
        'results__isnull': False,
    }
    if isinstance(coordinate_filter, dict):
        for key in ('spec_key', 'profile_key', 'scenario_key'):
            value = coordinate_filter.get(key)
            if value:
                case_filters[key] = str(value)
    cases = SimcBenchmarkCase.objects.filter(**case_filters)
    if panel.pk == 34:
        from .simc_trinket34 import hidden
        cases = cases.exclude(execution_id__in=hidden())
    if coordinate_plans:
        current_coordinates = Q(pk__in=[])
        for coordinate in coordinate_plans:
            current_coordinates |= Q(
                spec_key=coordinate['spec_key'],
                profile_key=coordinate['profile_key'],
                scenario_key=coordinate['scenario_key'],
                task__profile_id=coordinate['profile_id'],
                task__apl_id=coordinate['apl_id'],
                task__template_id=coordinate['template_id'],
                task__backend_id=coordinate['backend_id'],
            )
        cases = cases.filter(current_coordinates)
    # 定向重跑必须整批成功后才能参与复用和公开展示，包括清理使用的轻量查询。
    cases = cases.exclude(execution__in=SimcBenchmarkExecution.objects.filter(
        panel_id=panel.pk,
        config_snapshot__result_publication='atomic_targeted',
    ).exclude(status=SimcBenchmarkExecution.STATUS_SUCCESS))
    if summary_only and not include_resource_versions:
        # Cleanup only needs the newest task id for each executable candidate.
        # Do not prefetch Result model instances here: a large historical panel
        # can contain tens of thousands of results and the normal projection
        # path would otherwise materialize the whole panel at once.
        wanted_coordinates = None
        if coordinate_plans:
            wanted_coordinates = {
                _coordinate_input_identity(coordinate)
                for coordinate in coordinate_plans
            }
        coordinates = {}
        last_execution_id = None
        last_case_id = None
        while True:
            page = cases
            if last_execution_id is not None:
                page = page.filter(
                    Q(execution_id__lt=last_execution_id)
                    | Q(execution_id=last_execution_id, id__lt=last_case_id)
                )
            case_rows = list(page.order_by('-execution_id', '-id').distinct().values(
                'id', 'spec_key', 'scenario_key', 'profile_key', 'execution_id',
                'execution__status', 'task_id', 'task__profile_id', 'task__apl_id',
                'task__template_id', 'task__backend_id',
            )[:100])
            if not case_rows:
                break
            last_execution_id = case_rows[-1]['execution_id']
            last_case_id = case_rows[-1]['id']

            case_ids = [row['id'] for row in case_rows]
            result_keys = {}
            for case_id, candidate_key in SimcBenchmarkResult.objects.filter(
                    case_id__in=case_ids,
            ).order_by().values_list('case_id', 'candidate_key').iterator(chunk_size=1000):
                result_keys.setdefault(case_id, set()).add(candidate_key)

            task_rows = {}
            pending_task_ids = {
                row['task_id'] for row in case_rows if row['task_id'] is not None
            }
            while pending_task_ids:
                task_batch = pending_task_ids - task_rows.keys()
                if not task_batch:
                    break
                for row in SimcTask.objects.filter(id__in=task_batch).order_by().values(
                        'id', 'mode_params', 'source_task_id', 'simulation_params',
                ).iterator(chunk_size=100):
                    task_rows[row['id']] = row
                    if row['source_task_id'] is not None:
                        pending_task_ids.add(row['source_task_id'])

            def candidate_identities(task_id):
                chain = []
                seen = set()
                current_id = task_id
                while current_id is not None and current_id not in seen:
                    seen.add(current_id)
                    task = task_rows.get(current_id)
                    if task is None:
                        break
                    chain.append(task)
                    current_id = task['source_task_id']
                identities = {}
                for task in reversed(chain):
                    mode_params = task['mode_params'] if isinstance(task['mode_params'], dict) else {}
                    manifest = mode_params.get('request_manifest')
                    candidates = manifest.get('candidates') if isinstance(manifest, dict) else None
                    if not isinstance(candidates, list):
                        continue
                    identities.update({
                        candidate.get('candidate_key'): _candidate_input_identity(candidate)
                        for candidate in candidates
                        if isinstance(candidate, dict)
                        and isinstance(candidate.get('candidate_key'), str)
                    })
                return identities

            for row in case_rows:
                if row['execution__status'] == SimcBenchmarkExecution.STATUS_CANCELLED:
                    continue
                task_id = row['task_id']
                if task_id is None:
                    continue
                coordinate = _coordinate_input_identity({
                    'spec_key': row['spec_key'],
                    'scenario_key': row['scenario_key'],
                    'profile_key': row['profile_key'],
                    'profile_id': row['task__profile_id'],
                    'apl_id': row['task__apl_id'],
                    'template_id': row['task__template_id'],
                    'backend_id': row['task__backend_id'],
                    'simulation_params': (task_rows.get(task_id) or {}).get('simulation_params') or {},
                })
                if wanted_coordinates is not None and coordinate not in wanted_coordinates:
                    continue
                matches = coordinates.setdefault(coordinate, {})
                identities = candidate_identities(task_id)
                for candidate_key in result_keys.get(row['id'], ()):
                    identity = identities.get(candidate_key)
                    if identity and identity not in matches:
                        matches[identity] = {'task_id': task_id}
        return coordinates
    else:
        # Result provenance needs candidate identities, not the complete executable
        # Task and resource payloads. Keep historical scans bounded and hydrate
        # frozen resource payloads only when a winning row is rendered below.
        cases = cases.exclude(
            execution__status=SimcBenchmarkExecution.STATUS_CANCELLED,
        ).select_related(
            'task', 'task__profile_version', 'task__apl_version',
            'task__template_version', 'task__talent_version',
        ).defer(
            'task__mode_params', 'task__analysis_result',
            'task__result_summary', 'task__ext',
            'task__profile_version__payload', 'task__apl_version__payload',
            'task__template_version__payload', 'task__talent_version__payload',
        ).prefetch_related('results')
        last_execution_id = last_case_id = None
        while True:
            page = cases
            if last_execution_id is not None:
                page = page.filter(
                    Q(execution_id__lt=last_execution_id)
                    | Q(execution_id=last_execution_id, id__lt=last_case_id)
                )
            batch = list(page.order_by('-execution_id', '-id').distinct()[:20])
            if not batch:
                break
            last_execution_id, last_case_id = batch[-1].execution_id, batch[-1].pk
            identity_rows = _load_task_candidate_identity_rows(
                {case.task_id for case in batch if case.task_id is not None},
            )
            for case in batch:
                task = case.task
                if task is None:
                    continue
                coordinate_payload = {
                    'spec_key': case.spec_key, 'scenario_key': case.scenario_key,
                    'profile_key': case.profile_key, 'profile_id': task.profile_id,
                    'apl_id': task.apl_id, 'template_id': task.template_id,
                    'backend_id': task.backend_id, 'simulation_params': task.simulation_params or {},
                }
                if include_resource_versions:
                    coordinate_payload['resource_version_hashes'] = _task_resource_version_hashes(task)
                coordinate = _coordinate_input_identity(
                    coordinate_payload, include_resource_versions=include_resource_versions,
                )
                chain, seen, current_id = [], set(), task.pk
                while current_id is not None and current_id not in seen:
                    seen.add(current_id)
                    frozen = identity_rows.get(current_id)
                    if frozen is None:
                        break
                    chain.append(frozen)
                    current_id = frozen['source_task_id']
                identities = {}
                for frozen in reversed(chain):
                    identities.update(frozen['identities'])
                candidates = coordinates.setdefault(coordinate, {})
                for result in case.results.all():
                    identity = identities.get(result.candidate_key)
                    if identity and identity not in candidates:
                        candidates[identity] = {'task': task, 'result': result}
        return coordinates


def _candidate_raw_report_urls(reusable_by_coordinate):
    task_ids = {
        match['task'].id
        for candidates in reusable_by_coordinate.values()
        for match in candidates.values()
    }
    if not task_ids:
        return {}
    urls = {}
    artifacts = SimcTaskArtifact.objects.filter(
        task_id__in=task_ids,
        run_id__isnull=False,
        artifact_type='html_report',
    ).select_related('run').only(
        'id', 'task_id', 'run_id', 'file_path', 'run__id', 'run__candidate_key',
    ).order_by('-created_at', '-id')
    for artifact in artifacts:
        lookup = (artifact.task_id, artifact.run.candidate_key)
        if lookup in urls:
            continue
        try:
            if str(artifact.file_path or '').startswith('simc_agent_results/'):
                url = public_report_url(artifact.file_path)
            else:
                url = public_legacy_report_url(artifact.file_path)
        except ReportStorageError:
            continue
        urls[lookup] = url
    return urls


def _candidate_source_run(task, candidate_key):
    """Resolve baseline audit evidence without retaining ancestor Task payloads."""
    from django.db.models.fields.json import KeyTransform

    current_id = task.pk if task is not None else None
    seen = set()
    while current_id is not None and current_id not in seen:
        seen.add(current_id)
        run = SimulationRun.objects.filter(
            task_id=current_id, candidate_key=candidate_key, status='completed',
        ).only('id', 'task_id').annotate(
            frozen_backend_version=KeyTransform('backend_version', 'resource_manifest'),
        ).order_by('-sequence', '-id').first()
        if run is not None:
            return run
        current_id = (
            task.source_task_id if current_id == task.pk else
            SimcTask.objects.filter(pk=current_id).order_by().values_list(
                'source_task_id', flat=True,
            ).first()
        )
    return None


def _apply_conditional_result_display(row, params):
    """Describe frozen roles, never infer standalone gain from a combination."""
    policy = params.get('equipment_effect_policy') or {}
    if policy.get('version') != 3 or policy.get('comparison_kind') != 'conditional_increment':
        return
    context = '、'.join(policy['context_slots'])
    changed = '、'.join(policy['changed_slots'])
    comparison_label = f'固定 {context}；{changed} 条件增量'
    suffix = f'（{comparison_label}）'
    if not row['label'].endswith(suffix):
        row['label'] += suffix
    row.update({
        'comparison_kind': 'conditional_increment',
        'comparison_label': comparison_label,
        'comparison_baseline_label': f'保留 {context} 特效，仅关闭 {changed} 特效',
        'context_slots': list(policy['context_slots']),
        'changed_slots': list(policy['changed_slots']),
    })


def _display_equipment_effect_gain(gain_percent):
    """Display floor only; raw DPS/gain and immutable simulation evidence stay intact."""
    if gain_percent is None:
        return None
    return gain_percent if gain_percent >= 0.1 else 0.0


def _paired_effect_validation(normal, control):
    if any(side.get('status') == 'pair_pending' or 'conditional_witness' in side
           for side in (normal, control)):
        from simc_equipment_conditional import validate_pair_witness
        return validate_pair_witness(normal, control)
    if normal.get('status') == 'valid' and control.get('status') == 'valid':
        return normal
    failed = normal if normal.get('status') != 'valid' else control
    status = 'invalid' if 'invalid' in (normal.get('status'), control.get('status')) else 'unverified'
    return {**failed, 'status': status, 'valid': False if status == 'invalid' else None,
            'reason': failed.get('reason') or 'effect_pair_not_verified',
            'normal_status': normal.get('status'), 'control_status': control.get('status')}


def _equipment_effect_validations(requests):
    """Read only frozen summary subkeys, resolving supplemented source chains in batches.

    DPS and lifecycle still come exclusively from immutable aggregate Results.
    Missing legacy validation is unknown; never re-download or infer from metadata.
    """
    from django.db.models.fields.json import KeyTransform

    unknown = {'schema_version': 1, 'status': 'unverified', 'valid': None,
               'reason': 'equipment_effect_validation_missing',
               'reason_codes': ['equipment_effect_validation_missing']}
    resolved = {request: deepcopy(unknown) for request in requests}
    pending = {request: request[0] for request in resolved if request[0] is not None}
    seen = {request: set() for request in pending}
    while pending:
        task_ids = set(pending.values())
        keys = {request[1] for request in pending}
        rows = SimulationRun.objects.filter(
            task_id__in=task_ids, candidate_key__in=keys, status='completed',
        ).annotate(
            frozen_effect_validation=KeyTransform('equipment_effect_validation', 'result_summary'),
        ).order_by('task_id', 'candidate_key', '-sequence', '-id').values_list(
            'task_id', 'candidate_key', 'frozen_effect_validation',
        )
        latest = {}
        for task_id, key, validation in rows:
            latest.setdefault((task_id, key), validation)
        remaining = {}
        for request, task_id in pending.items():
            seen[request].add(task_id)
            if (task_id, request[1]) in latest:
                validation = latest[(task_id, request[1])]
                if isinstance(validation, dict) and validation.get('status') in ('valid', 'invalid', 'unverified', 'pair_pending'):
                    resolved[request] = deepcopy(validation)
            else:
                remaining[request] = task_id
        parents = dict(SimcTask.objects.filter(pk__in=set(remaining.values())).values_list(
            'pk', 'source_task_id',
        )) if remaining else {}
        pending = {request: parents[task_id] for request, task_id in remaining.items()
                   if parents.get(task_id) is not None and parents[task_id] not in seen[request]}
    return resolved


def _reusable_candidate_tasks(
        panel, coordinate, reusable_by_coordinate=None, *, include_resource_versions=False):
    """Return finalized Task provenance by full frozen coordinate/candidate input identity."""
    if reusable_by_coordinate is None:
        reusable_by_coordinate = _reusable_candidate_tasks_by_coordinate(
            panel, include_resource_versions=include_resource_versions,
        )
    identity = _coordinate_input_identity(
        coordinate, include_resource_versions=include_resource_versions,
    )
    return reusable_by_coordinate.get(identity, {})


def _incremental_coordinates(panel, plan):
    """Supplement missing results and effect pairs without frozen validation."""
    rows = []
    reusable_by_coordinate = _reusable_candidate_tasks_by_coordinate(
        panel, include_resource_versions=True, coordinate_plans=plan['cases'],
    )
    for coordinate in plan['cases']:
        reusable = _reusable_candidate_tasks(
            panel, coordinate, reusable_by_coordinate, include_resource_versions=True,
        )
        # A DPS Result is sufficient for display continuity, not proof that an
        # effect pair can be skipped. Never tighten the shared display/cleanup
        # lookup: only execution planning requires verified paired evidence.
        definitions = {c['candidate_key']: c for c in coordinate['candidates']}
        repair_keys, pairs, requests = set(), [], set()
        for key, candidate in definitions.items():
            baseline_key = (candidate.get('candidate_params') or {}).get('effect_baseline_key')
            if not baseline_key:
                continue
            control = definitions.get(baseline_key)
            normal_match = reusable.get(_candidate_input_identity(candidate))
            control_match = reusable.get(_candidate_input_identity(control)) if control else None
            if not normal_match or not control_match:
                repair_keys.update((key, baseline_key))
                continue
            normal_request = (normal_match['task'].pk, normal_match['result'].candidate_key)
            control_request = (control_match['task'].pk, control_match['result'].candidate_key)
            requests.update((normal_request, control_request))
            pairs.append((key, baseline_key, normal_request, control_request))
        validations = {}
        requests = sorted(requests)
        # Bound task/key cross-product queries and project only frozen proofs.
        for offset in range(0, len(requests), 128):
            validations.update(_equipment_effect_validations(requests[offset:offset + 128]))
        for key, baseline_key, normal_request, control_request in pairs:
            if _paired_effect_validation(validations[normal_request],
                                         validations[control_request]).get('status') != 'valid':
                repair_keys.update((key, baseline_key))
        missing = [candidate for candidate in coordinate['candidates']
                   if _candidate_input_identity(candidate) not in reusable
                   or candidate['candidate_key'] in repair_keys]
        if missing:
            row = deepcopy(coordinate)
            row['candidates'] = missing
            row['_source_task'] = next(iter(reusable.values()))['task'] if reusable else None
            rows.append(row)
    return rows


def _plan_for_coordinates(plan, coordinates):
    plan = deepcopy(plan)
    plan['cases'] = coordinates
    plan['case_count'] = len(coordinates)
    plan['run_count'] = sum(len(item['candidates']) for item in coordinates)
    return plan


def create_execution(panel, trigger='manual', scheduled_slot=None, requested_by=None,
                     execution_mode='supplement', selection=None, expected_plan_hash=None, *, _stage_5ed=False):
    """创建全量、缺失补充或指定任务及装备范围的全新执行。"""
    if execution_mode not in {'full', 'supplement', 'targeted'}:
        _validation_error('execution_mode 必须是 full、supplement 或 targeted', 'execution_mode')
    if _stage_5ed and (panel.pk != 34 or trigger != SimcBenchmarkExecution.TRIGGER_MANUAL
                       or execution_mode != 'full' or selection is not None):
        raise BenchmarkExecutionConflict('新版暂存仅允许面板34手动全量执行')
    if execution_mode != 'targeted' and (selection is not None or (expected_plan_hash is not None and not _stage_5ed)):
        _validation_error('只有定向重跑允许选择范围', 'selection')
    if execution_mode == 'targeted' and trigger != SimcBenchmarkExecution.TRIGGER_MANUAL:
        _validation_error('定向重跑只允许手动发起', 'trigger')
    slot = _normalize_trigger_slot(trigger, scheduled_slot)
    requester_id = _requester_id(requested_by)
    requester_is_superuser = _requester_is_superuser(requested_by)
    if trigger == SimcBenchmarkExecution.TRIGGER_MANUAL and requester_id is None:
        raise PermissionDenied('Manual benchmark execution requires the Panel owner')

    try:
        current_panel = SimcBenchmarkPanel.objects.get(pk=panel.pk)
    except SimcBenchmarkPanel.DoesNotExist:
        _validation_error('Panel 不存在', 'panel')
    if not current_panel.is_active:
        _validation_error('Panel 未启用，无法执行', 'panel')
    if requester_id is not None and (
            requester_id != current_panel.created_by_id and not requester_is_superuser
    ):
        raise PermissionDenied('Only the Panel owner or a superuser may create an execution')
    if trigger == SimcBenchmarkExecution.TRIGGER_SCHEDULE and not current_panel.schedule_enabled:
        _validation_error('Panel 定时执行未启用', 'trigger')
    if slot is not None:
        winner = SimcBenchmarkExecution.objects.filter(
            panel=current_panel, scheduled_slot=slot,
        ).first()
        if winner is not None:
            return winner
    if trigger == SimcBenchmarkExecution.TRIGGER_MANUAL:
        # Preserve the default winner ordering without sorting large JSON snapshots.
        active_id = SimcBenchmarkExecution.objects.filter(
            panel=current_panel, completed_at__isnull=True,
        ).values_list('pk', flat=True).first()
        if active_id is not None:
            if _stage_5ed or execution_mode == 'targeted':
                raise BenchmarkExecutionConflict('面板已有未完成执行，请结束后再定向重跑')
            return SimcBenchmarkExecution.objects.get(pk=active_id)

    # No row locks are held while SimC is executed. Deduplication intentionally
    # ignores scenario/candidate differences because APL validity is resource-bound.
    optimistic_plan = build_execution_plan(current_panel, lock=False)
    optimistic_identity = _canonical_hash(optimistic_plan)
    if expected_plan_hash is not None and expected_plan_hash != optimistic_identity:
        raise BenchmarkExecutionConflict('面板配置已变化，请重新预览重跑范围')
    preflight_coordinates = (select_rerun_coordinates(optimistic_plan, selection)
                             if execution_mode == 'targeted' else optimistic_plan['cases'])
    prepared_by_resources = {}
    preflight_errors = {}
    for coordinate in preflight_coordinates:
        key = (coordinate['backend_id'], coordinate['profile_id'],
               coordinate['apl_id'], coordinate['template_id'],
               coordinate.get('talent_string_id'))
        if key in prepared_by_resources or key in preflight_errors:
            continue
        try:
            prepared_by_resources[key] = prepare_task_creation(
                current_panel.created_by_id, coordinate['profile_id'],
                coordinate['template_id'], coordinate['apl_id'],
                backend_id=coordinate['backend_id'],
                talent_string_id=coordinate.get('talent_string_id'),
                is_admin=True,
                **({'allow_live_apl_fallback': True} if coordinate.get('allow_live_apl_fallback') else {}),
            )
        except TaskPreparedResourceChanged as exc:
            raise BenchmarkExecutionConflict(
                'Benchmark execution preflight is temporarily unavailable'
            ) from exc
        except (TaskValidationUnavailable, TaskCreationError) as exc:
            if execution_mode != 'full':
                if isinstance(exc, TaskValidationUnavailable):
                    raise BenchmarkExecutionConflict(
                        'Benchmark execution preflight is temporarily unavailable'
                    ) from exc
                _validation_error(str(exc))
            preflight_errors[key] = exc

    with transaction.atomic():
        try:
            locked_panel = SimcBenchmarkPanel.objects.select_for_update().get(pk=panel.pk)
        except SimcBenchmarkPanel.DoesNotExist:
            _validation_error('Panel 不存在', 'panel')
        _ensure_panel_not_purging(locked_panel.pk)
        if locked_panel.pk == 34:
            from .simc_trinket34 import guard
            guard(staging=_stage_5ed)
        if not locked_panel.is_active:
            _validation_error('Panel 未启用，无法执行', 'panel')
        if requester_id is not None and (
                requester_id != locked_panel.created_by_id and not requester_is_superuser
        ):
            raise PermissionDenied('Only the Panel owner or a superuser may create an execution')
        if trigger == SimcBenchmarkExecution.TRIGGER_SCHEDULE and not locked_panel.schedule_enabled:
            _validation_error('Panel 定时执行未启用', 'trigger')
        if slot is not None:
            existing = SimcBenchmarkExecution.objects.filter(
                panel=locked_panel, scheduled_slot=slot,
            ).first()
            if existing is not None:
                return existing
        active = locked_panel.active_execution
        if active is not None and active.completed_at is not None:
            locked_panel.active_execution = None
            locked_panel.save(update_fields=['active_execution'])
            active = None
        if active is not None:
            if _stage_5ed or execution_mode == 'targeted':
                raise BenchmarkExecutionConflict('面板已有未完成执行，请结束后再定向重跑')
            if trigger == SimcBenchmarkExecution.TRIGGER_MANUAL:
                return active
            raise BenchmarkExecutionConflict(
                'Panel already has an unfinished benchmark execution'
            )

        locked_plan = build_execution_plan(locked_panel, lock=True)
        if _canonical_hash(locked_plan) != optimistic_identity:
            raise BenchmarkExecutionConflict(
                'Panel configuration changed during execution preflight'
            )
        for coordinate in locked_plan['cases']:
            key = (coordinate['backend_id'], coordinate['profile_id'],
                   coordinate['apl_id'], coordinate['template_id'],
                   coordinate.get('talent_string_id'))
            prepared = prepared_by_resources.get(key)
            if prepared is None:
                continue
            coordinate['resource_version_hashes'] = {
                'profile': _compute_content_hash(json.loads(prepared.profile_payload_json)),
                'apl': _compute_content_hash(json.loads(prepared.apl_payload_json)),
                'template': _compute_content_hash(json.loads(prepared.template_payload_json)),
            }
        # Full rerun schedules the entire frozen surface. Results remain readable
        # from the previous execution until each replacement candidate succeeds.
        if execution_mode == 'targeted':
            execution_coordinates = select_rerun_coordinates(locked_plan, selection)
            locked_plan['rerun_selection'] = deepcopy(selection)
        elif execution_mode == 'full':
            execution_coordinates = locked_plan['cases']
        else:
            execution_coordinates = _incremental_coordinates(locked_panel, locked_plan)
        # Execution freezes only work it owns.  The Panel configuration remains
        # authoritative for display; completed immutable Results are reused there.
        incremental_plan = _plan_for_coordinates(locked_plan, execution_coordinates)
        snapshot = _safe_snapshot(
            locked_panel, incremental_plan, execution_mode=execution_mode,
        )
        config_hash = _canonical_hash(snapshot)

        # Only the Execution slot claim is caught. Any later Task/Case integrity
        # failure is unrelated and must abort the entire outer transaction.
        try:
            with transaction.atomic():
                execution = SimcBenchmarkExecution.objects.create(
                    panel=locked_panel, trigger=trigger, scheduled_slot=slot,
                    config_snapshot=snapshot, config_hash=config_hash,
                )
                locked_panel.active_execution = execution
                locked_panel.save(update_fields=['active_execution'])
        except IntegrityError:
            if slot is not None:
                winner = SimcBenchmarkExecution.objects.filter(
                    panel=locked_panel, scheduled_slot=slot,
                ).first()
                if winner is not None:
                    return winner
            winner = SimcBenchmarkExecution.objects.filter(
                panel=locked_panel, completed_at__isnull=True,
            ).first()
            if trigger == SimcBenchmarkExecution.TRIGGER_MANUAL and winner is not None:
                if _stage_5ed or execution_mode == 'targeted':
                    raise BenchmarkExecutionConflict('面板已有未完成执行，请结束后再定向重跑')
                return winner
            raise

        try:
            for coordinate in execution_coordinates:
                key = (coordinate['backend_id'], coordinate['profile_id'],
                       coordinate['apl_id'], coordinate['template_id'],
                       coordinate.get('talent_string_id'))
                preflight_error = preflight_errors.get(key)
                if preflight_error is not None:
                    SimcBenchmarkCase.objects.create(
                        execution=execution, task=None,
                        status=SimcBenchmarkExecution.STATUS_FAILED,
                        error_detail=_preflight_error(coordinate, preflight_error),
                        spec_key=coordinate['spec_key'], scenario_key=coordinate['scenario_key'],
                        profile_key=coordinate['profile_key'], spec_label=coordinate['spec_label'],
                        scenario_label=coordinate['scenario_label'],
                        profile_label=coordinate['profile_label'],
                        coordinate_hash=_coordinate_hash(coordinate),
                    )
                    continue
                task = create_task(
                    user_id=locked_panel.created_by_id,
                    name=_task_name(locked_panel.pk, execution.pk, coordinate),
                    profile_id=coordinate['profile_id'], template_id=coordinate['template_id'],
                    apl_id=coordinate['apl_id'], backend_id=coordinate['backend_id'],
                    talent_string_id=coordinate.get('talent_string_id'),
                    mode='comparison',
                    simulation_params=deepcopy(coordinate['simulation_params']),
                    mode_params={'request_manifest': {
                        'candidates': deepcopy(coordinate['candidates']),
                    }},
                    candidates=deepcopy(coordinate['candidates']),
                    prepared=prepared_by_resources[key],
                    is_admin=True, benchmark_queue_priority=locked_panel.queue_priority,
                    is_benchmark_task=True,
                )
                source_task = coordinate.get('_source_task')
                if source_task is not None:
                    task.source_task = source_task
                    task.save(update_fields=['source_task'])
                case = SimcBenchmarkCase(
                    execution=execution, task=task,
                    spec_key=coordinate['spec_key'], scenario_key=coordinate['scenario_key'],
                    profile_key=coordinate['profile_key'], spec_label=coordinate['spec_label'],
                    scenario_label=coordinate['scenario_label'],
                    profile_label=coordinate['profile_label'],
                    coordinate_hash=_coordinate_hash(coordinate),
                )
                case.full_clean()
                case.save()
        except (TaskPreparedResourceChanged, TaskValidationUnavailable) as exc:
            raise BenchmarkExecutionConflict('Prepared task resources changed') from exc
        except TaskCreationError as exc:
            _validation_error(str(exc))
        if not execution_coordinates:
            # A supplement with no missing frozen inputs is a successful no-op.
            # Complete it immediately without publishing an empty Execution over
            # the existing aggregate/public result surface.
            execution.status = SimcBenchmarkExecution.STATUS_SUCCESS
            execution.completed_at = timezone.now()
            execution.save(update_fields=['status', 'completed_at'])
            locked_panel.active_execution = None
            locked_panel.save(update_fields=['active_execution'])
        elif not execution.cases.filter(task__isnull=False).exists():
            execution.status = SimcBenchmarkExecution.STATUS_FAILED
            execution.completed_at = timezone.now()
            execution.save(update_fields=['status', 'completed_at'])
            locked_panel.active_execution = None
            locked_panel.save(update_fields=['active_execution'])
        return execution


def _copy_failed_runs_for_retry(source_task, rerun_task, include_completed=False):
    """Freeze only non-completed Runs into a retry Task.

    Completed Run results remain on ``source_task`` and are deliberately not copied:
    a retry Task is executable work, not a synthetic full Task history.
    """
    source_runs = list(SimulationRun.objects.filter(
        task_id=source_task.pk,
    ).order_by('sequence', 'id'))
    expected = _expected_candidate_keys(source_task)
    if expected is None:
        _validation_error('源 Task 缺少有效冻结候选', 'execution')
    frozen = source_task.mode_params.get('initial_candidates')
    if not isinstance(frozen, list) or not frozen:
        frozen = source_task.mode_params['request_manifest']['candidates']
    frozen_by_key = {candidate['candidate_key']: candidate for candidate in frozen}
    by_key = {run.candidate_key: run for run in source_runs}
    retry_candidates, retry_runs = [], []
    for candidate_key in expected:
        run = by_key.get(candidate_key)
        if run is not None and run.status == 'completed' and not include_completed:
            continue
        # Unmaterialized work must retain the exact frozen request, not empty
        # params. Existing Runs remain the authority for claim-time frozen data.
        candidate = deepcopy(frozen_by_key[candidate_key])
        if run is not None:
            candidate.update(
                candidate_label=run.candidate_label, round_number=run.round_number,
                candidate_params=deepcopy(run.candidate_params),
                display_metadata=deepcopy(run.display_metadata),
            )
        retry_candidates.append(candidate)
        retry_runs.append(SimulationRun(
            task=rerun_task, sequence=len(retry_runs) + 1, status='pending',
            candidate_key=candidate_key, candidate_label=candidate.get('candidate_label', candidate_key),
            round_number=candidate.get('round_number', 1),
            candidate_params=candidate.get('candidate_params', {}),
            display_metadata=candidate.get('display_metadata', {}),
        ))
    if not retry_runs:
        _validation_error('失败子任务没有可重跑的 Run', 'execution')
    mode_params = deepcopy(rerun_task.mode_params) or {}
    mode_params['initial_candidates'] = deepcopy(retry_candidates)
    manifest = mode_params.get('request_manifest')
    if isinstance(manifest, dict):
        manifest['candidates'] = deepcopy(retry_candidates)
    rerun_task.mode_params = mode_params
    rerun_task.save(update_fields=['mode_params'])
    SimulationRun.objects.bulk_create(retry_runs)


def cancel_execution(execution, requested_by=None):
    """Cancel one Execution without stopping the shared worker.

    The transaction is the fencing boundary: Tasks become unclaimable and active
    Run leases are invalidated before the Execution is made terminal. Agent/local
    workers must treat the resulting Task/Run state as cancellation and discard
    any late completion.
    """
    requester_id = getattr(requested_by, 'id', requested_by)
    with transaction.atomic():
        panel_id = SimcBenchmarkExecution.objects.values_list('panel_id', flat=True).get(
            pk=execution.pk,
        )
        panel = SimcBenchmarkPanel.objects.select_for_update().get(pk=panel_id)
        _ensure_panel_not_purging(panel.pk)
        locked = SimcBenchmarkExecution.objects.select_for_update().select_related(
            'panel',
        ).get(pk=execution.pk)
        if locked.panel_id != panel.pk:
            raise BenchmarkExecutionConflict('Execution Panel changed during cancellation')
        if requester_id != panel.created_by_id and not _requester_is_superuser(requested_by):
            raise PermissionDenied('Only the Panel owner or a superuser may cancel this Execution')
        if locked.completed_at is not None:
            return locked

        now = timezone.now()
        cases = list(SimcBenchmarkCase.objects.select_for_update().filter(
            execution_id=locked.pk,
        ).select_related('task'))
        task_ids = [case.task_id for case in cases if case.task_id is not None]
        tasks = SimcTask.objects.select_for_update().filter(pk__in=task_ids).in_bulk()
        runs = list(SimulationRun.objects.select_for_update().filter(
            task_id__in=task_ids,
        ))

        changed_runs = []
        for run in runs:
            if run.status not in ('completed', 'failed', 'cancelled', 'canceled'):
                run.status = 'cancelled'
                run.error_detail = run.error_detail or 'Execution cancelled by owner'
                run.completed_at = now
                run.lease_token_hash = ''
                run.lease_expires_at = None
                run.lease_heartbeat_at = None
                run.lease_instance_id = ''
                run.lease_agent = None
                changed_runs.append(run)
        if changed_runs:
            SimulationRun.objects.bulk_update(changed_runs, [
                'status', 'error_detail', 'completed_at', 'lease_token_hash',
                'lease_expires_at', 'lease_heartbeat_at', 'lease_instance_id',
                'lease_agent',
            ])

        changed_tasks = []
        changed_cases = []
        for case in cases:
            task = tasks.get(case.task_id)
            if task is not None and task.current_status not in TASK_TERMINAL:
                task.current_status = TASK_CANCELLED
                task.is_active = False
                task.error_detail = task.error_detail or 'Execution cancelled by owner'
                task.completed_at = now
                changed_tasks.append(task)
            if task is None or task.current_status != TASK_SUCCESS:
                case.status = SimcBenchmarkExecution.STATUS_CANCELLED
                case.error_detail = case.error_detail or 'Execution cancelled by owner'
                changed_cases.append(case)
            elif case.status != SimcBenchmarkExecution.STATUS_SUCCESS:
                case.status = SimcBenchmarkExecution.STATUS_SUCCESS
                case.error_detail = ''
                changed_cases.append(case)
        if changed_tasks:
            SimcTask.objects.bulk_update(changed_tasks, [
                'current_status', 'is_active', 'error_detail', 'completed_at',
            ])
        if changed_cases:
            SimcBenchmarkCase.objects.bulk_update(changed_cases, ['status', 'error_detail'])

        locked.status = SimcBenchmarkExecution.STATUS_CANCELLED
        locked.completed_at = now
        locked.result_hash = ''
        locked.results_finalized_at = None
        locked.save(update_fields=[
            'status', 'completed_at', 'result_hash', 'results_finalized_at',
        ])
        if panel.active_execution_id == locked.pk:
            panel.active_execution = None
            panel.save(update_fields=['active_execution'])
        return locked


def rerun_failed_cases(execution, requested_by=None, case_id=None, *, staged_retry=False):
    """Create a retry Execution and materialize validation failures per Case.

    Cases with a frozen source Task keep the immutable Task-rerun path.  A Case
    rejected before Task creation is rebuilt from the Panel's current coordinate,
    so Profile/APL fixes can take effect; another rejection becomes a failed child
    Case instead of aborting the whole rerun request.
    """
    requester_id = getattr(requested_by, 'id', requested_by)

    preliminary_source = SimcBenchmarkExecution.objects.select_related('panel').get(pk=execution.pk)
    preliminary_panel = preliminary_source.panel
    if (preliminary_source.config_snapshot or {}).get('result_publication') == 'atomic_targeted':
        if preliminary_source.completed_at is None:
            raise BenchmarkExecutionConflict('定向重跑仍在执行中')
        if case_id is not None:
            _validation_error('定向重跑需要整批更新，请使用定向重跑入口重新选择范围', 'case_id')
        # 重新生成整批选中项，不能让失败重试提前发布其中几个装等。
        return create_execution(preliminary_panel, requested_by=requested_by,
            execution_mode='targeted', selection=preliminary_source.config_snapshot['rerun_selection'])
    if requester_id != preliminary_panel.created_by_id:
        raise PermissionDenied('Only the Panel owner may rerun failed benchmark cases')
    if preliminary_source.completed_at is None:
        raise BenchmarkExecutionConflict('Only a completed Execution can be rerun')
    case_filter = {'execution': preliminary_source}
    if case_id is None:
        case_filter['status__in'] = (
            SimcBenchmarkExecution.STATUS_FAILED,
            SimcBenchmarkExecution.STATUS_PARTIAL,
            SimcBenchmarkExecution.STATUS_CANCELLED,
        )
    else:
        case_filter['pk'] = case_id
    preliminary_failed_cases = list(SimcBenchmarkCase.objects.filter(
        **case_filter,
    ).select_related('task').order_by('id'))
    if case_id is not None and not preliminary_failed_cases:
        _validation_error('指定的 Benchmark 子任务不存在', 'case_id')
    if not preliminary_failed_cases:
        _validation_error('没有可重跑的失败子任务', 'execution')

    current_plan = None
    current_plan_identity = None
    current_coordinates = {}
    resource_key_by_coordinate = {}
    prepared_by_resources = {}
    preflight_errors = {}
    if any(case.task_id is None for case in preliminary_failed_cases):
        current_plan = build_execution_plan(preliminary_panel, lock=False)
        current_plan_identity = _canonical_hash(current_plan)
        current_coordinates = {
            (row['spec_key'], row['scenario_key'], row['profile_key']): row
            for row in current_plan['cases']
        }
        for case in preliminary_failed_cases:
            if case.task_id is not None:
                continue
            coordinate_key = (case.spec_key, case.scenario_key, case.profile_key)
            coordinate = current_coordinates.get(coordinate_key)
            if coordinate is None:
                continue
            resource_key = (
                coordinate['backend_id'], coordinate['profile_id'],
                coordinate['apl_id'], coordinate['template_id'],
                coordinate.get('talent_string_id'),
            )
            resource_key_by_coordinate[coordinate_key] = resource_key
            if resource_key in prepared_by_resources or resource_key in preflight_errors:
                continue
            try:
                prepared_by_resources[resource_key] = prepare_task_creation(
                    preliminary_panel.created_by_id, coordinate['profile_id'],
                    coordinate['template_id'], coordinate['apl_id'],
                    backend_id=coordinate['backend_id'],
                    talent_string_id=coordinate.get('talent_string_id'),
                    is_admin=True,
                    **({'allow_live_apl_fallback': True} if coordinate.get('allow_live_apl_fallback') else {}),
                )
            except (TaskPreparedResourceChanged, TaskValidationUnavailable,
                    TaskCreationError) as exc:
                preflight_errors[resource_key] = exc

    with transaction.atomic():
        panel_id = SimcBenchmarkExecution.objects.values_list('panel_id', flat=True).get(
            pk=execution.pk,
        )
        panel = SimcBenchmarkPanel.objects.select_for_update().get(pk=panel_id)
        _ensure_panel_not_purging(panel.pk)
        source = SimcBenchmarkExecution.objects.select_for_update().get(pk=execution.pk)
        if panel.pk == 34 and not staged_retry:
            from .simc_trinket34 import guard
            guard(source)
        if source.panel_id != panel.pk:
            raise BenchmarkExecutionConflict('Execution Panel changed during rerun')
        if requester_id != panel.created_by_id:
            raise PermissionDenied('Only the Panel owner may rerun failed benchmark cases')
        if source.completed_at is None:
            raise BenchmarkExecutionConflict('Only a completed Execution can be rerun')
        case_filter = {'execution': source}
        if case_id is None:
            case_filter['status__in'] = (
                SimcBenchmarkExecution.STATUS_FAILED,
                SimcBenchmarkExecution.STATUS_PARTIAL,
                SimcBenchmarkExecution.STATUS_CANCELLED,
            )
        else:
            case_filter['pk'] = case_id
        failed_cases = list(SimcBenchmarkCase.objects.filter(
            **case_filter,
        ).select_related('task').order_by('id'))
        if not failed_cases:
            _validation_error('没有可重跑的失败子任务', 'execution')
        if current_plan is not None:
            locked_current_plan = build_execution_plan(panel, lock=True)
            if _canonical_hash(locked_current_plan) != current_plan_identity:
                raise BenchmarkExecutionConflict(
                    'Panel configuration changed during failed-case preflight'
                )
        if panel.active_execution_id:
            active = panel.active_execution
            if active and active.completed_at is None:
                raise BenchmarkExecutionConflict('Panel already has an unfinished benchmark execution')

        source_cases = {(case.spec_key, case.scenario_key, case.profile_key): case
                        for case in SimcBenchmarkCase.objects.filter(execution=source)
                        .select_related('task').order_by('id')}
        failed_coordinates = {
            (case.spec_key, case.scenario_key, case.profile_key)
            for case in failed_cases
        }
        # A retry retains the full frozen logical surface.  It schedules Tasks only
        # for failed coordinates, while independently persisted Case Results from
        # earlier Executions remain available to the incremental aggregate.
        snapshot = deepcopy(source.config_snapshot)
        snapshot['execution_mode'] = 'supplement'
        snapshot['source_execution_id'] = source.pk
        snapshot_coordinates = {
            (case_data.get('spec_key'), case_data.get('scenario_key'),
             case_data.get('profile_key'))
            for case_data in snapshot.get('cases', [])
        }
        if not failed_coordinates.issubset(snapshot_coordinates):
            _validation_error('失败子任务缺少冻结坐标', 'execution')
        new_execution = SimcBenchmarkExecution.objects.create(
            panel=panel, trigger=SimcBenchmarkExecution.TRIGGER_MANUAL,
            config_snapshot=snapshot,
            display_metadata=deepcopy(source.display_metadata),
            config_hash=_canonical_hash(snapshot),
        )
        panel.active_execution = new_execution
        panel.save(update_fields=['active_execution'])
        for case_data in snapshot['cases']:
            coordinate = (
                case_data['spec_key'], case_data['scenario_key'], case_data['profile_key'],
            )
            if coordinate not in failed_coordinates:
                continue
            source_case = source_cases[coordinate]
            if source_case.task_id is None:
                current_coordinate = current_coordinates.get(coordinate)
                if current_coordinate is None:
                    error_detail = (
                        f'{source_case.spec_key} / {source_case.scenario_key} / '
                        f'{source_case.profile_key}: 当前 Panel 配置中已找不到该坐标；'
                        '请恢复对应专精、场景和 Profile 后重跑'
                    )
                    SimcBenchmarkCase.objects.create(
                        execution=new_execution, task=None,
                        status=SimcBenchmarkExecution.STATUS_FAILED,
                        error_detail=_safe_error(error_detail),
                        spec_key=source_case.spec_key,
                        scenario_key=source_case.scenario_key,
                        profile_key=source_case.profile_key,
                        spec_label=source_case.spec_label,
                        scenario_label=source_case.scenario_label,
                        profile_label=source_case.profile_label,
                        coordinate_hash=source_case.coordinate_hash,
                    )
                    continue
                resource_key = resource_key_by_coordinate[coordinate]
                preflight_error = preflight_errors.get(resource_key)
                if preflight_error is not None:
                    SimcBenchmarkCase.objects.create(
                        execution=new_execution, task=None,
                        status=SimcBenchmarkExecution.STATUS_FAILED,
                        error_detail=_preflight_error(current_coordinate, preflight_error),
                        spec_key=source_case.spec_key,
                        scenario_key=source_case.scenario_key,
                        profile_key=source_case.profile_key,
                        spec_label=current_coordinate['spec_label'],
                        scenario_label=current_coordinate['scenario_label'],
                        profile_label=current_coordinate['profile_label'],
                        coordinate_hash=_coordinate_hash(current_coordinate),
                    )
                    continue
                try:
                    task = create_task(
                        user_id=panel.created_by_id,
                        name=_task_name(panel.pk, new_execution.pk, current_coordinate),
                        profile_id=current_coordinate['profile_id'],
                        template_id=current_coordinate['template_id'],
                        apl_id=current_coordinate['apl_id'],
                        backend_id=current_coordinate['backend_id'],
                        talent_string_id=current_coordinate.get('talent_string_id'),
                        mode='comparison',
                        simulation_params=deepcopy(current_coordinate['simulation_params']),
                        mode_params={'request_manifest': {
                            'candidates': deepcopy(current_coordinate['candidates']),
                        }},
                        candidates=deepcopy(current_coordinate['candidates']),
                        prepared=prepared_by_resources[resource_key],
                        is_admin=True, benchmark_queue_priority=panel.queue_priority,
                        is_benchmark_task=True,
                    )
                except (TaskPreparedResourceChanged, TaskValidationUnavailable,
                        TaskCreationError) as exc:
                    SimcBenchmarkCase.objects.create(
                        execution=new_execution, task=None,
                        status=SimcBenchmarkExecution.STATUS_FAILED,
                        error_detail=_preflight_error(current_coordinate, exc),
                        spec_key=source_case.spec_key,
                        scenario_key=source_case.scenario_key,
                        profile_key=source_case.profile_key,
                        spec_label=current_coordinate['spec_label'],
                        scenario_label=current_coordinate['scenario_label'],
                        profile_label=current_coordinate['profile_label'],
                        coordinate_hash=_coordinate_hash(current_coordinate),
                    )
                    continue
                SimcBenchmarkCase.objects.create(
                    execution=new_execution, task=task,
                    spec_key=source_case.spec_key,
                    scenario_key=source_case.scenario_key,
                    profile_key=source_case.profile_key,
                    spec_label=current_coordinate['spec_label'],
                    scenario_label=current_coordinate['scenario_label'],
                    profile_label=current_coordinate['profile_label'],
                    coordinate_hash=_coordinate_hash(current_coordinate),
                )
                continue
            try:
                task = create_rerun(
                    source_task_id=source_case.task_id,
                    user_id=panel.created_by_id,
                )
            except TaskRerunError as exc:
                _validation_error(str(exc), 'execution')
            # Retry Tasks contain only failed executable candidates.  Completed
            # candidates remain immutable provenance on the source Task/Case.
            task.name = _task_name(panel.pk, new_execution.pk, case_data)
            task.save(update_fields=['name'])
            _copy_failed_runs_for_retry(
                source_case.task, task,
                include_completed=case_id is not None,
            )
            SimcBenchmarkCase.objects.create(
                execution=new_execution, task=task,
                spec_key=source_case.spec_key, scenario_key=source_case.scenario_key,
                profile_key=source_case.profile_key, spec_label=source_case.spec_label,
                scenario_label=source_case.scenario_label, profile_label=source_case.profile_label,
                coordinate_hash=source_case.coordinate_hash,
            )
        if not new_execution.cases.filter(task__isnull=False).exists():
            new_execution.status = SimcBenchmarkExecution.STATUS_FAILED
            new_execution.completed_at = timezone.now()
            new_execution.save(update_fields=['status', 'completed_at'])
            panel.active_execution = None
            panel.save(update_fields=['active_execution'])
        return new_execution


def rerun_case(execution, case_id, requested_by=None):
    """Rerun exactly one frozen Benchmark Case as an independent Execution."""
    return rerun_failed_cases(execution, requested_by=requested_by, case_id=case_id)


def _reusable_result_counts_for_plans(panels, plans):
    """Count current-plan Result identities without materializing result details."""
    panel_ids = [panel.pk for panel in panels if panel.pk in plans]
    counts = {panel_id: {'available': 0, 'sources': {}} for panel_id in panel_ids}
    if not panel_ids:
        return counts

    results_qs = SimcBenchmarkResult.objects.all()
    if 34 in panel_ids:
        from .simc_trinket34 import hidden
        results_qs = results_qs.exclude(case__execution_id__in=hidden())
    results = list(results_qs.filter(
        case__execution__panel_id__in=panel_ids,
        case__task__isnull=False,
    ).exclude(case__execution__in=SimcBenchmarkExecution.objects.filter(
        panel_id__in=panel_ids,
        config_snapshot__result_publication='atomic_targeted',
    ).exclude(status=SimcBenchmarkExecution.STATUS_SUCCESS)).values(
        'candidate_key', 'case__execution_id', 'case__execution__panel_id',
        'case__spec_key', 'case__scenario_key', 'case__profile_key',
        'case__task_id', 'case__task__profile_id', 'case__task__apl_id',
        'case__task__template_id', 'case__task__backend_id',
        'case__task__simulation_params',
    ).order_by('-case__execution_id', '-case_id', '-id'))
    # Build the wanted surface first. Old results are metadata until they can
    # still fill a current input identity; never decode every historical Task.
    wanted = {}
    candidate_lists = {}
    for panel_id, plan in plans.items():
        for coordinate in plan['cases']:
            candidates = coordinate['candidates']
            candidates_key = id(candidates)
            if candidates_key not in candidate_lists:
                candidate_lists[candidates_key] = {
                    candidate['candidate_key']: _candidate_input_identity(candidate)
                    for candidate in candidates
                }
            wanted[(panel_id, _coordinate_input_identity(coordinate))] = candidate_lists[candidates_key]
    tasks = {}
    identity_cache = {}

    def candidate_identity(task_id, key):
        cache_key = (task_id, key)
        if cache_key in identity_cache:
            return identity_cache[cache_key]
        current_id = task_id
        seen = set()
        while current_id and current_id not in seen:
            seen.add(current_id)
            if current_id not in tasks or key not in tasks[current_id].get('_queried_keys', {key}):
                _load_task_candidate_identity_rows(
                    [current_id], cache=tasks, include_ancestors=False,
                    candidate_keys={current_id: {key}}, derived_cache=True,
                )
            task = tasks.get(current_id)
            if task is None:
                break
            if key in task['identities']:
                identity_cache[cache_key] = task['identities'][key]
                return identity_cache[cache_key]
            current_id = task['source_task_id']
        identity_cache[cache_key] = None
        return None

    reusable = {panel_id: {} for panel_id in panel_ids}
    coordinate_cache = {}
    pending_rows, pending_tasks, pending_identities = [], {}, set()

    def flush():
        if not pending_rows:
            return
        _load_task_candidate_identity_rows(
            tuple(pending_tasks), cache=tasks, include_ancestors=False,
            candidate_keys=pending_tasks, derived_cache=True,
        )
        # Retry manifests may omit inherited keys. Load only ancestors that
        # supply those keys, in bounded batches rather than one query per row.
        while True:
            missing = {}
            for row, _, _ in pending_rows:
                current_id, seen = row['case__task_id'], set()
                key = row['candidate_key']
                while current_id and current_id not in seen:
                    seen.add(current_id)
                    if current_id not in tasks or key not in tasks[current_id].get('_queried_keys', {key}):
                        missing.setdefault(current_id, set()).add(key)
                        break
                    task = tasks[current_id]
                    if key in task['identities']:
                        break
                    current_id = task['source_task_id']
            if not missing:
                break
            missing_ids = list(missing)
            for start in range(0, len(missing_ids), 20):
                batch = missing_ids[start:start + 20]
                _load_task_candidate_identity_rows(
                    batch, cache=tasks, include_ancestors=False,
                    candidate_keys={task_id: missing[task_id] for task_id in batch}, derived_cache=True,
                )
        for row, coordinate, expected in pending_rows:
            panel_id = row['case__execution__panel_id']
            candidate = candidate_identity(row['case__task_id'], row['candidate_key'])
            if candidate == expected:
                reusable[panel_id].setdefault((coordinate, candidate), row['case__execution_id'])
        pending_rows.clear()
        pending_tasks.clear()
        pending_identities.clear()

    for row in results:
        panel_id = row['case__execution__panel_id']
        task_id = row['case__task_id']
        case_key = (task_id, row['case__spec_key'], row['case__scenario_key'], row['case__profile_key'])
        if case_key not in coordinate_cache:
            coordinate_cache[case_key] = _coordinate_input_identity({
                'spec_key': row['case__spec_key'],
                'scenario_key': row['case__scenario_key'],
                'profile_key': row['case__profile_key'],
                'profile_id': row['case__task__profile_id'],
                'apl_id': row['case__task__apl_id'],
                'template_id': row['case__task__template_id'],
                'backend_id': row['case__task__backend_id'],
                'simulation_params': row['case__task__simulation_params'] or {},
            })
        coordinate = coordinate_cache[case_key]
        expected = wanted.get((panel_id, coordinate), {}).get(row['candidate_key'])
        # Disjoint identities can share a batch across executions. Resolve a
        # pending newer winner before reading an older copy of that identity.
        identity = (panel_id, coordinate, expected)
        if identity in pending_identities:
            flush()
        if expected is None or (coordinate, expected) in reusable[panel_id]:
            continue
        if task_id not in pending_tasks and len(pending_tasks) == 20:
            flush()
            if (coordinate, expected) in reusable[panel_id]:
                continue
        pending_rows.append((row, coordinate, expected))
        pending_tasks.setdefault(task_id, set()).add(row['candidate_key'])
        pending_identities.add(identity)
    flush()

    for panel_id, plan in plans.items():
        available = 0
        source_counts = {}
        for coordinate in plan['cases']:
            coordinate_identity = _coordinate_input_identity(coordinate)
            for candidate in coordinate['candidates']:
                source_execution_id = reusable[panel_id].get((
                    coordinate_identity, wanted[(panel_id, coordinate_identity)][candidate['candidate_key']],
                ))
                if source_execution_id is None:
                    continue
                available += 1
                source_counts[source_execution_id] = source_counts.get(source_execution_id, 0) + 1
        counts[panel_id] = {'available': available, 'sources': source_counts}
    return counts


def summarize_panel_coverage_counts(panels):
    """Return list-safe coverage projected against each Panel's current plan.

    The baseline snapshot remains display metadata, while result availability uses
    the same coordinate/candidate identities as the detail projection. Historical
    Result rows for removed or changed candidates therefore do not inflate counts.
    """
    panels = list(panels)
    coverage = {
        panel.pk: {
            'aggregate_baseline_execution_id': panel.aggregate_baseline_execution_id,
            'coordinates': 0,
            'candidate_runs': 0,
            'current_plan_runs': 0,
            'plan_delta_runs': None,
            'available_results': 0,
            'missing_results': 0,
            'source_executions': [],
        }
        for panel in panels
    }
    if not panels:
        return coverage

    plans = {}
    for panel in panels:
        try:
            plans[panel.pk] = build_execution_plan(
                panel, validate_for_execution=False, lock=False, copy_candidates=False,
            )
        except ValidationError:
            continue
        coverage[panel.pk]['current_plan_runs'] = plans[panel.pk]['run_count']

    # Old Panels predate aggregate_baseline_execution. Their largest frozen
    # snapshot remains the baseline denominator shown on the Dashboard.
    from django.db.models.fields.json import KeyTransform

    executions_by_panel = {}
    history = SimcBenchmarkExecution.objects.filter(panel__in=panels)
    if 34 in coverage:
        from .simc_trinket34 import hidden
        history = history.exclude(pk__in=hidden())
    for row in history.order_by().annotate(
        snapshot_case_count=KeyTransform('case_count', 'config_snapshot'),
        snapshot_run_count=KeyTransform('run_count', 'config_snapshot'),
    ).values(
        'id', 'panel_id', 'snapshot_case_count', 'snapshot_run_count',
    ):
        executions_by_panel.setdefault(row['panel_id'], []).append(row)

    for panel in panels:
        rows = executions_by_panel.get(panel.pk, [])
        selected = next(
            (row for row in rows if row['id'] == panel.aggregate_baseline_execution_id), None,
        )
        if selected is None:
            selected = max(
                rows,
                key=lambda row: (
                    int(row['snapshot_run_count'] or 0),
                    int(row['snapshot_case_count'] or 0),
                    row['id'],
                ),
                default=None,
            )
        if selected is None:
            continue
        item = coverage[panel.pk]
        item['aggregate_baseline_execution_id'] = selected['id']
        item['coordinates'] = int(selected['snapshot_case_count'] or 0)
        item['candidate_runs'] = int(selected['snapshot_run_count'] or 0)
        item['plan_delta_runs'] = item['current_plan_runs'] - item['candidate_runs']

    result_counts = _reusable_result_counts_for_plans(panels, plans)
    for panel_id, result_count in result_counts.items():
        item = coverage[panel_id]
        available = result_count['available']
        item['available_results'] = available
        denominator = item['current_plan_runs']
        item['missing_results'] = max(0, denominator - available)
        item['source_executions'] = [
            {'execution_id': execution_id, 'results': count}
            for execution_id, count in sorted(result_count['sources'].items())
        ]

    return coverage


def summarize_incremental_panel_coverage(panel):
    """Summarize the current Panel's full logical surface and reusable Results.

    This is deliberately separate from any one Execution snapshot: retry Executions
    can own only a small subset of Cases while older immutable Results still cover
    the rest of the Panel's current 96-coordinate plan.
    """
    plan = build_execution_plan(panel)
    reusable_by_coordinate = _reusable_candidate_tasks_by_coordinate(panel)
    available_results = 0
    source_counts = {}
    for coordinate in plan['cases']:
        reusable = _reusable_candidate_tasks(panel, coordinate, reusable_by_coordinate)
        for candidate in coordinate['candidates']:
            match = reusable.get(_candidate_input_identity(candidate))
            if match is None:
                continue
            available_results += 1
            execution_id = match['result'].case.execution_id
            source_counts[execution_id] = source_counts.get(execution_id, 0) + 1
    candidate_runs = sum(len(coordinate['candidates']) for coordinate in plan['cases'])
    return {
        'aggregate_baseline_execution_id': panel.aggregate_baseline_execution_id,
        'coordinates': len(plan['cases']),
        'candidate_runs': candidate_runs,
        'available_results': available_results,
        'missing_results': max(0, candidate_runs - available_results),
        'source_executions': [
            {'execution_id': execution_id, 'results': count}
            for execution_id, count in sorted(source_counts.items())
        ],
    }


def _selected_plan_coordinate(cases, requested):
    """Resolve possibly-invalid URL keys to the first compatible plan coordinate."""
    if not cases:
        return None
    requested = requested if isinstance(requested, dict) else {}
    spec_key = str(requested.get('spec_key') or '')
    matching_specs = [row for row in cases if row['spec_key'] == spec_key]
    spec_cases = matching_specs or [row for row in cases if row['spec_key'] == cases[0]['spec_key']]

    profile_key = str(requested.get('profile_key') or '')
    matching_profiles = [row for row in spec_cases if row['profile_key'] == profile_key]
    profile_cases = matching_profiles or [
        row for row in spec_cases if row['profile_key'] == spec_cases[0]['profile_key']
    ]

    scenario_key = str(requested.get('scenario_key') or '')
    return next(
        (row for row in profile_cases if row['scenario_key'] == scenario_key),
        profile_cases[0],
    )


def _hero_talent_label(result=None):
    """Return only the hero tree frozen on the immutable Benchmark Result."""
    names = normalize_hero_subtree_names_zh(
        _normalized_hero_talent_names(
            result.hero_talent_names if result is not None else []
        )
    )
    return ' / '.join(names) if names else '无法获取'


def _project_profile_labels(labels, payloads):
    """Display only: retain custom/Profile context and never invent frozen code."""
    labels, payloads = list(labels), list(payloads)
    clean_labels = frozen_talent_display_names([{'name': label} for label in labels])
    clean_names = frozen_talent_display_names([
        {'name': (payload or {}).get('name')} for payload in payloads
    ])
    titles = frozen_talent_display_names(payloads, [(p or {}).get('_talent_id') for p in payloads])
    output = []
    for label, name, title, payload in zip(clean_labels, clean_names, titles, payloads):
        if (not payload or not payload.get('spec') or not payload.get('talent')
                or not title or title == name
                or not (payload.get('_talent_id') or str(payload.get('name') or '').startswith(('[Icy Veins]', '[Maxroll]')))):
            output.append(label)
        elif name and name in label:
            output.append(label.replace(name, title, 1))
        elif name and normalize_hero_subtree_title_zh(name) in label:
            output.append(label.replace(normalize_hero_subtree_title_zh(name), title, 1))
        elif title in label:
            output.append(label)
        else:
            output.append(f'{label} · {title}' if label else title)
    return output


def _frozen_task_talents(task_ids):
    """Bounded relation batches; never read mutable talent resources by ID."""
    ids = sorted({pk for pk in task_ids if pk})
    payloads = {}
    for start in range(0, len(ids), 200):
        for pk, resource_id, payload in SimcTask.objects.filter(pk__in=ids[start:start + 200]).values_list(
                'pk', 'talent_string_id', 'talent_version__payload'):
            if isinstance(payload, dict) and not str(payload.get('name')).startswith(('[Icy Veins]', '[Maxroll]')):
                payload = dict(payload, _talent_id=resource_id)
            payloads[pk] = payload
    return payloads


def _coordinate_option(coordinate, display_label=None):
    params = coordinate.get('simulation_params') or {}
    talent_label = display_label if display_label is not None else _project_profile_labels(
        [coordinate['profile_label']],
        [(coordinate.get('resources') or {}).get('talent_string') or {}],
    )[0]
    return {
        'spec_key': coordinate['spec_key'],
        'scenario_key': coordinate['scenario_key'],
        'profile_key': coordinate['profile_key'],
        'talent_key': coordinate['profile_key'],
        'labels': {
            'spec': _spec_display_name(coordinate['spec_label'], coordinate['spec_key']),
            'scenario': coordinate['scenario_label'],
            'profile': talent_label,
            'talent': talent_label,
            'hero_talent': _hero_talent_label(),
        },
        'scenario_detail': {
            'desired_targets': params.get('desired_targets', 1),
            'max_time': params.get('max_time', 300),
        },
    }


def _profile_detail_from_payload(
        payload, spec_key, talent_payload=None, fallback_talent_name='', talent_id=None):
    """Project the immutable Profile snapshot used by a result-producing Task."""
    payload = payload if isinstance(payload, dict) else {}
    talent_payload = talent_payload if isinstance(talent_payload, dict) else None
    detail = parse_manual_player_config(
        payload.get('player_equipment') or '', payload.get('spec') or spec_key,
    )
    identity = detail.get('identity')
    if isinstance(identity, dict):
        class_key, _, fallback_spec_key = str(spec_key or '').partition('_')
        identity['class_name'] = identity.get('class_name') or class_key
        identity['spec_key'] = identity.get('spec') or fallback_spec_key
        identity['spec'] = _spec_display_name(identity.get('spec'), spec_key)
    profile_talent_code = detail['talents']['build_code'] or payload.get('talent') or ''
    if talent_payload is not None:
        detail['talents']['name'] = talent_payload.get('name') or '无法获取'
        detail['talents']['build_code'] = talent_payload.get('talent') or profile_talent_code
    else:
        detail['talents']['name'] = (
            str(fallback_talent_name or '').strip()
            or ('Profile 默认天赋' if profile_talent_code else '无法获取')
        )
        detail['talents']['build_code'] = profile_talent_code
    detail['talents']['name'] = normalize_hero_subtree_title_zh(
        detail['talents']['name'],
    )
    # Resolve only a display title from the frozen identity. Keep the existing
    # name/build_code projection and immutable resource payload untouched.
    detail['talents']['display_name'] = frozen_talent_display_name(
        talent_payload if talent_payload is not None else {
            'name': detail['talents']['name'],
            'spec': payload.get('spec') or spec_key,
            'talent': profile_talent_code,
        }, resource_id=talent_id if payload.get('use_ptr') and talent_payload else None,
    )
    is_ptr = payload.get('use_ptr') is True
    detail['is_ptr'] = is_ptr
    from botend.services.simc_player_config import _enrich_omnium_talents
    _enrich_omnium_talents(detail)
    branch = 'ptr' if is_ptr else 'retail'
    detail['talent_version'] = _TALENT_VERSION_BY_BRANCH.get(branch, '')
    return detail


def _simulation_detail_from_task(task, fallback_params, profile_detail):
    """Project the effective combat and Buff facts frozen on the result Task."""
    params = task.simulation_params if task is not None else fallback_params
    params = params if isinstance(params, dict) else {}
    fight_style = str(params.get('fight_style') or 'Patchwerk')
    fight_style_labels = dict(SIMC_FIGHT_STYLES)
    raid_buff_labels = dict(SIMC_RAID_BUFFS)

    def labeled_buffs(values):
        return [
            {'value': value, 'label': raid_buff_labels.get(value, value)}
            for value in values
        ]

    # Preserve the Composer's historical three-state contract: a request with
    # neither key enables the actor's own class Buff, while explicit raid_buffs
    # without the newer toggle means extras only.
    use_class_raid_buff = (
        params.get('use_class_raid_buff') is True
        if 'use_class_raid_buff' in params
        else 'raid_buffs' not in params
    )
    identity = (profile_detail or {}).get('identity') or {}
    class_name = str(identity.get('class_name') or '').strip().lower()
    class_raid_buffs = SIMC_CLASS_RAID_BUFFS.get(class_name, ()) if use_class_raid_buff else ()
    raid_buffs = params.get('raid_buffs') or ()

    profile_consumables = (profile_detail or {}).get('consumables') or {}
    profile_overrides = params.get('profile_overrides') or {}
    profile_overrides = profile_overrides if isinstance(profile_overrides, dict) else {}
    consumables = {}
    for key in ('flask', 'potion', 'food', 'augmentation'):
        value = (
            profile_overrides[key]
            if key in profile_overrides else profile_consumables.get(key, '')
        )
        if value:
            consumables[key] = simc_consumable_option(value)

    if 'temporary_enchant' in profile_overrides:
        temporary_enchants = {}
        for token in str(profile_overrides['temporary_enchant'] or '').split('/'):
            slot, separator, value = token.strip().partition(':')
            if separator and slot and value:
                temporary_enchants[slot] = value
    else:
        temporary_enchants = profile_consumables.get('temporary_enchant') or {}
    consumables['temporary_enchant'] = {
        slot: simc_consumable_option(value)
        for slot, value in temporary_enchants.items() if value
    }

    extra_option_catalog = {row['value']: row for row in SIMC_EXTRA_OPTIONS}
    extra_options = []
    for value in params.get('extra_options') or ():
        option = extra_option_catalog.get(value) or {}
        extra_options.append({
            'value': value,
            'label': option.get('label', value),
            'description': option.get('description', ''),
        })
    return {
        'fight_style': {
            'value': fight_style,
            'label': fight_style_labels.get(fight_style, fight_style),
        },
        'desired_targets': params.get('desired_targets', 1),
        'max_time': params.get('max_time', 300),
        'vary_combat_length': params.get('vary_combat_length'),
        'enemy_type': params.get('enemy_type'),
        'enemy_initial_health_percentage': params.get('enemy_initial_health_percentage', 100),
        'iterations': params.get('iterations', 10000),
        'target_error': params.get('target_error'),
        'use_class_raid_buff': use_class_raid_buff,
        'class_raid_buffs': labeled_buffs(class_raid_buffs),
        'raid_buffs': labeled_buffs(raid_buffs),
        'consumables': consumables,
        'extra_options': extra_options,
        'additional_simc_input': str(params.get('additional_simc_input') or '').strip(),
        'source_task_id': task.pk if task is not None else None,
    }


def _spec_icon_url(spec_key):
    class_key, _, spec_name = str(spec_key or '').lower().partition('_')
    normalized = (
        f"{re.sub(r'[^a-z0-9]', '', class_key)}_"
        f"{re.sub(r'[^a-z0-9]', '', spec_name)}"
    )
    return _SPEC_ICON_BY_NORMALIZED_KEY.get(normalized, '')


def _apply_candidate_noise_display(rows, sources_by_key):
    """Batch evidence only for numeric multi-level gear in one final coordinate.

    Sources are the existing Result matches, not a new result-selection rule.
    Keep baseline and unknown rows intact so the pure helper sees adjacency and
    the ordinary coordinate baseline, without exposing private Run provenance.
    """
    groups = {}
    for row in rows:
        if row.get('type') != 'gear_swap' or row.get('key') == 'baseline':
            continue
        item_id, level = row.get('item_id'), row.get('item_level')
        variant = row.get('item_variant_key') or row.get('equipment_group_key')
        dps = row.get('dps')
        if (type(item_id) is not int or item_id <= 0 or not variant
                or type(level) is not int or level <= 0
                or isinstance(dps, bool) or not isinstance(dps, (int, float))
                or not math.isfinite(dps) or dps <= 0):
            continue
        if row.get('comparison_mode') == 'equipment_effect':
            value = row.get('effect_delta_percent')
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value)):
                continue
        groups.setdefault((item_id, variant), []).append(row)
    eligible = [row for group in groups.values()
                if len({row['item_level'] for row in group}) > 1 for row in group]
    requests, pairs = {}, {}
    for row in eligible:
        normal = sources_by_key.get(row['key'])
        control_key = row.get('baseline_key')
        control = sources_by_key.get(control_key) if control_key else None
        if normal is None:
            continue
        normal_key = (normal[0], row['key'])
        control_request = (control[0], control_key) if control is not None else None
        requests[normal_key] = normal[1]
        if control_request is not None:
            requests[control_request] = control[1]
        pairs[row['key']] = (normal_key, control_request)
    evidence = load_candidate_result_evidence(requests) if requests else {}
    apply_noise_display(rows, {
        key: {'normal': evidence.get(normal), 'control': evidence.get(control)}
        for key, (normal, control) in pairs.items()
    })


def serialize_incremental_panel_results(panel, *, coordinate_filter=None,
                                        scenario_filter=None, spec_filter=None,
                                        include_coordinate_options=False,
                                        include_details=True, _prepared_plan=None):
    """Aggregate reusable Results as a light summary or full coordinate detail."""
    # The background read-model builder shares one plan across bounded coordinates.
    plan = _prepared_plan if _prepared_plan is not None else build_execution_plan(panel, lock=False)
    is_option_gain = (
        plan['panel'].get('benchmark_type')
        == SimcBenchmarkPanel.BENCHMARK_TYPE_OPTION_GAIN
    )
    comparison_config = plan['panel'].get('comparison_config') or {}
    comparison_label = str(comparison_config.get('label') or '').strip()
    if is_option_gain and not comparison_label:
        option_catalog = {row['value']: row['label'] for row in SIMC_EXTRA_OPTIONS}
        comparison_label = option_catalog.get(
            plan['panel'].get('comparison_option'), '对比配置',
        )
    plan_cases = plan['cases']
    historical_filter = {}
    if spec_filter is not None:
        spec_key = str(spec_filter)
        plan_cases = [row for row in plan_cases if row['spec_key'] == spec_key]
        historical_filter['spec_key'] = spec_key
    selected = (
        _selected_plan_coordinate(plan_cases, coordinate_filter)
        if coordinate_filter is not None else None
    )
    selected_scenario = None
    if coordinate_filter is None and scenario_filter is not None and plan_cases:
        requested_scenario = str(scenario_filter or '')
        selected_scenario = next(
            (row['scenario_key'] for row in plan_cases
             if row['scenario_key'] == requested_scenario),
            plan_cases[0]['scenario_key'],
        )
    if selected is not None:
        projected_cases = [selected]
        selected_filter = {
            key: selected[key] for key in ('spec_key', 'profile_key', 'scenario_key')
        }
    elif selected_scenario is not None:
        projected_cases = [
            row for row in plan_cases if row['scenario_key'] == selected_scenario
        ]
        selected_filter = {
            **historical_filter, 'scenario_key': selected_scenario,
        }
    else:
        projected_cases = [] if coordinate_filter is not None else plan_cases
        selected_filter = historical_filter or None
    embellishment_display = _embellishment_result_display(
        [candidate for coordinate in projected_cases for candidate in coordinate['candidates']])
    display_candidates = []
    display_requests = []
    group_display_members = {}
    seen_display_identities = set()
    for coordinate in projected_cases:
        for candidate in coordinate['candidates']:
            item_id = _candidate_item_id(candidate)
            identity = _candidate_input_identity(candidate)
            display_identity = (coordinate['spec_key'], identity)
            swaps = (candidate.get('candidate_params') or {}).get('gear_swaps')
            if swaps and display_identity not in seen_display_identities:
                seen_display_identities.add(display_identity)
                members = []
                for swap in swaps:
                    member = {'candidate_params': {'gear_swap': swap}}
                    member_identity = (*display_identity, swap['slot'])
                    members.append((member_identity, _candidate_item_level(member)))
                    display_candidates.append(member_identity)
                    display_requests.append({'item_id': _candidate_item_id(member),
                                             'item_level': _candidate_item_level(member),
                                             'bonus_ids': _candidate_bonus_ids(member),
                                             **_identity_display_context(swap),
                                             'spec_key': coordinate['spec_key']})
                group_display_members[display_identity] = members
                continue
            if not item_id or display_identity in seen_display_identities:
                continue
            seen_display_identities.add(display_identity)
            display_candidates.append(display_identity)
            display_requests.append({
                'item_id': item_id,
                'item_level': _candidate_item_level(candidate),
                'bonus_ids': _candidate_bonus_ids(candidate),
                **_identity_display_context((candidate.get('candidate_params') or {}).get('gear_swap') or {}),
                'spec_key': coordinate['spec_key'],
            })
    display_by_identity = dict(zip(
        display_candidates,
        benchmark_item_displays(display_requests),
    ))
    for identity, members in group_display_members.items():
        displays = [(display_by_identity[key], level) for key, level in members]
        names = [f'{row["display_name"]} · {level}' for row, level in displays]
        # 没有活动目录时保留配置中完整的组合名称与特效。
        display_by_identity[identity] = {
            'display_name': ' ＋ '.join(names) if all(not row['display_name'].startswith('#') for row, _ in displays) else '',
            'icon_url': next((row.get('icon_url') for row, _ in displays if row.get('icon_url')), ''),
            'tooltip': '\n\n'.join(f'{row["display_name"]}\n{row["tooltip"]}' for row, _ in displays if row.get('tooltip')),
            'tooltip_complete': all(row.get('tooltip_complete') for row, _ in displays),
        }
    # The projection needs the matched Task and Result objects below even when
    # optional detail fields are omitted.  ``summary_only`` is reserved for the
    # cleanup planner, which only needs task identities.
    reusable_by_coordinate = _reusable_candidate_tasks_by_coordinate(
        panel, selected_filter, summary_only=False,
        coordinate_plans=projected_cases,
    )
    # Display continuity is resource/key based, never an execution-reuse grant.
    # Central activation repair changes frozen executable hashes; retain the old
    # result with its own validity evidence until a corrected result completes.
    for coordinate in projected_cases:
        matches = reusable_by_coordinate.get(_coordinate_input_identity(coordinate), {})
        latest_by_key = {}
        for match in matches.values():
            latest_by_key.setdefault(match['result'].candidate_key, match)
        for definition in coordinate['candidates']:
            params = definition.get('candidate_params') or {}
            if params.get('equipment_effect_expectation') or params.get('equipment_weapon_layout'):
                previous = latest_by_key.get(definition['candidate_key'])
                if previous is not None:
                    matches.setdefault(_candidate_input_identity(definition), previous)
    report_urls = (
        _candidate_raw_report_urls(reusable_by_coordinate) if include_details else {}
    )
    source_tasks_by_coordinate = (
        _latest_source_tasks_by_coordinate(panel, selected_filter)
        if include_details else {}
    )
    profiles = (
        {
            row.profile_id: row.profile
            for spec in panel.specs.prefetch_related('profiles__profile')
            for row in spec.profiles.all()
            if selected is None or row.profile_id == selected['profile_id']
        }
        if include_details else {}
    )
    profile_details = {}
    title_task_ids = []
    coordinates = []
    option_gain_rows = []
    for coordinate in projected_cases:
        profile_id = coordinate['profile_id']
        reusable = _reusable_candidate_tasks(panel, coordinate, reusable_by_coordinate)
        baseline_candidate = next(
            (
                candidate for candidate in coordinate['candidates']
                if candidate['candidate_key'] == 'baseline'
            ),
            None,
        )
        source_match = (
            reusable.get(_candidate_input_identity(baseline_candidate))
            if baseline_candidate is not None else None
        )
        if source_match is None:
            source_match = next(
                (
                    reusable[identity]
                    for candidate in coordinate['candidates']
                    for identity in [_candidate_input_identity(candidate)]
                    if identity in reusable
                ),
                None,
            )
        source_task = (
            source_match['task'] if source_match is not None
            else source_tasks_by_coordinate.get(_coordinate_input_identity(coordinate))
        )
        source_result = source_match['result'] if source_match is not None else None
        title_task_ids.append(source_task.pk if source_task is not None else None)
        detail_key = None
        if include_details:
            profile_version = source_task.profile_version if source_task is not None else None
            talent_version = source_task.talent_version if source_task is not None else None
            detail_key = (
                coordinate['profile_key'],
                profile_id,
                profile_version.pk if profile_version is not None else None,
                talent_version.pk if talent_version is not None else None,
            )
            if detail_key not in profile_details:
                if profile_version is not None:
                    profile_details[detail_key] = _profile_detail_from_payload(
                        profile_version.payload, coordinate['spec_key'],
                        talent_version.payload if talent_version is not None else None,
                        coordinate['profile_label'], talent_id=coordinate.get('talent_string_id'),
                    )
                else:
                    profile = profiles.get(profile_id)
                    profile_details[detail_key] = (
                        _profile_detail_from_payload({
                            'player_equipment': profile.player_equipment,
                            'spec': profile.spec,
                            'talent': profile.talent,
                            'use_ptr': profile.use_ptr,
                        }, coordinate['spec_key'], fallback_talent_name=coordinate['profile_label'])
                        if profile is not None else None
                    )
                if profile_details[detail_key] is not None:
                    profile_details[detail_key]['profile_id'] = profile_id
        scenario_params = next(
            (match['task'].simulation_params or {} for match in reusable.values()),
            coordinate['simulation_params'],
        )
        rows = []
        coordinate_audit = None
        for candidate in coordinate['candidates']:
            if (candidate.get('candidate_params') or {}).get('equipment_effect_control'):
                continue
            match = reusable.get(_candidate_input_identity(candidate))
            if match:
                result_task = match['task']
                source_run = (
                    _candidate_source_run(result_task, candidate['candidate_key'])
                    if include_details and candidate['candidate_key'] == 'baseline' else None
                )
                display = display_by_identity.get((
                    coordinate['spec_key'], _candidate_input_identity(candidate),
                )) or {}
                item_level = _candidate_item_level(candidate)
                display_name = str(display.get('display_name') or '').strip()
                swap = (candidate.get('candidate_params') or {}).get('gear_swap') or {}
                if display_name.startswith('#') or (
                        _identity_display_context(swap).get('is_ptr') and not has_chinese_label(display_name)
                        and has_chinese_label(candidate['candidate_label']) and not candidate['candidate_label'].startswith('物品 ')):
                    display_name = ''
                label = display_name or candidate['candidate_label']
                if display_name and item_level and not (candidate.get('candidate_params') or {}).get('gear_swaps'):
                    label = f'{display_name} · {item_level}'
                tooltip = _candidate_display_tooltip(display, candidate)
                embellishment = embellishment_display.get(candidate['candidate_key'])
                if embellishment:
                    label, tooltip = embellishment['label'], embellishment['tooltip']
                row = {
                    'key': candidate['candidate_key'],
                    'label': label,
                    'type': candidate['candidate_type'],
                    'icon_url': display.get('icon_url') or candidate['icon_url'],
                    'source_label': candidate['source_label'],
                    'dps': float(match['result'].dps),
                }
                _apply_conditional_result_display(row, candidate.get('candidate_params') or {})
                if include_details:
                    row.update({
                        'task_id': result_task.pk,
                        'source_result_id': match['result'].pk,
                    })
                if tooltip:
                    row['effect'] = tooltip
                    row['tooltip'] = tooltip
                row['effects'] = display.get('effects', [])
                row['effects_status'] = display.get('effects_status', 'unknown')
                if display.get('variant_id'):
                    row['tooltip_complete'] = bool(display.get('tooltip_complete'))
                report_url = report_urls.get((match['task'].pk, candidate['candidate_key']))
                if report_url:
                    row['raw_report_url'] = report_url
                item_id = _candidate_item_id(candidate)
                if item_id is not None and item_level is not None:
                    row['item_id'] = item_id
                    row['item_variant_key'] = _candidate_item_variant_key(candidate)
                if item_level is not None:
                    row['item_level'] = item_level
                swaps = (candidate.get('candidate_params') or {}).get('gear_swaps')
                if swaps:
                    row['equipment_group_key'] = _candidate_item_variant_key(candidate)
                    row['equipment_items'] = deepcopy(swaps)
                rows.append(row)
                if include_details and candidate['candidate_key'] == 'baseline':
                    coordinate_audit = {
                        'profile_identity': (
                            result_task.profile_version.content_hash
                            if result_task.profile_version_id else None
                        ),
                        'apl_identity': (
                            result_task.apl_version.content_hash
                            if result_task.apl_version_id else None
                        ),
                        'apl_label': result_task.apl.name,
                        'template_identity': (
                            result_task.template_version.content_hash
                            if result_task.template_version_id else None
                        ),
                        'backend_version': (
                            source_run.frozen_backend_version if source_run is not None else None
                        ),
                        'simulation_params': result_task.simulation_params or {},
                    }
        if not is_option_gain:
            definitions = {item['candidate_key']: item for item in coordinate['candidates']}
            validation_requests = {
                (reusable[_candidate_input_identity(definitions[row['key']])]['task'].pk, row['key'])
                for row in rows if (definitions[row['key']].get('candidate_params') or {}).get('effect_baseline_key')
            }
            for row in rows:
                baseline_key = (definitions[row['key']].get('candidate_params') or {}).get('effect_baseline_key')
                control = definitions.get(baseline_key) if baseline_key else None
                control_match = reusable.get(_candidate_input_identity(control)) if control else None
                if control_match:
                    validation_requests.add((control_match['task'].pk, baseline_key))
            effect_validations = _equipment_effect_validations(validation_requests)
            paired_rows = []
            for row in rows:
                params = definitions[row['key']].get('candidate_params') or {}
                baseline_key = params.get('effect_baseline_key')
                if baseline_key:
                    control = definitions.get(baseline_key)
                    match = reusable.get(_candidate_input_identity(control)) if control else None
                    if not match:
                        continue
                    normal = reusable[_candidate_input_identity(definitions[row['key']])]
                    # 补跑可以跨任务复用，但不允许新 APL 与旧配装对照混算收益。
                    resources = ('profile_version_id', 'apl_version_id', 'template_version_id',
                                 'talent_version_id', 'backend_id')
                    if any(getattr(normal['task'], field) != getattr(match['task'], field)
                           for field in resources):
                        continue
                    baseline_dps = float(match['result'].dps)
                    row.update({
                        'baseline_key': baseline_key, 'baseline_dps': baseline_dps,
                        'gain_dps': row['dps'] - baseline_dps,
                        'gain_percent': ((row['dps'] - baseline_dps) / baseline_dps * 100
                                         if baseline_dps > 0 else None),
                        'comparison_mode': 'equipment_effect',
                    })
                    row['effect_validation'] = _paired_effect_validation(
                        effect_validations[(normal['task'].pk, row['key'])],
                        effect_validations[(match['task'].pk, baseline_key)],
                    )
                    if row['effect_validation'].get('status') == 'valid':
                        row['effect_delta_percent'] = _display_equipment_effect_gain(row['gain_percent'])
                    elif row.get('comparison_kind') == 'conditional_increment':
                        # Raw sides stay inspectable, but an unproven conditional
                        # pair must never publish an attributed gain.
                        row['gain_dps'] = row['gain_percent'] = None
                paired_rows.append(row)
            rows = paired_rows
            _apply_candidate_noise_display(rows, {
                definition['candidate_key']: (match['task'].pk, match['result'].dps)
                for definition in coordinate['candidates']
                if (match := reusable.get(_candidate_input_identity(definition))) is not None
            })
        if is_option_gain:
            result_by_key = {row['key']: row for row in rows}
            baseline = result_by_key.get('baseline')
            comparison_candidate = next(
                (candidate for candidate in coordinate['candidates']
                 if candidate['candidate_key'] != 'baseline'),
                None,
            )
            comparison = (
                result_by_key.get(comparison_candidate['candidate_key'])
                if comparison_candidate is not None else None
            )
            if baseline is not None and comparison is not None and baseline['dps'] != 0:
                baseline_dps = float(baseline['dps'])
                comparison_dps = float(comparison['dps'])
                gain_dps = comparison_dps - baseline_dps
                option_gain_rows.append({
                    'spec_key': coordinate['spec_key'],
                    'spec_icon_url': _spec_icon_url(coordinate['spec_key']),
                    'spec_label': _option_gain_spec_display_name(
                        coordinate['spec_label'], coordinate['spec_key'],
                    ),
                    'profile_key': coordinate['profile_key'],
                    'profile_label': normalize_hero_subtree_title_zh(
                        coordinate['profile_label'],
                    ),
                    'scenario_key': coordinate['scenario_key'],
                    'scenario_label': coordinate['scenario_label'],
                    'baseline_dps': baseline_dps,
                    'comparison_dps': comparison_dps,
                    'gain_dps': round(gain_dps, 4),
                    'gain_percent': round(gain_dps / baseline_dps * 100, 4),
                })
        talent_label = normalize_hero_subtree_title_zh(coordinate['profile_label'])
        coordinate_payload = {
            'spec_key': coordinate['spec_key'], 'scenario_key': coordinate['scenario_key'],
            'profile_key': coordinate['profile_key'],
            'talent_key': coordinate['profile_key'],
            'spec_icon_url': _spec_icon_url(coordinate['spec_key']),
            'labels': {
                'spec': _spec_display_name(coordinate['spec_label'], coordinate['spec_key']),
                'scenario': coordinate['scenario_label'],
                'profile': talent_label,
                'talent': talent_label,
                'hero_talent': _hero_talent_label(source_result),
            },
            'scenario_detail': {
                'desired_targets': scenario_params.get('desired_targets', 1),
                'max_time': scenario_params.get('max_time', 300),
            },
            'candidates': [] if is_option_gain else rows,
        }
        if include_details:
            coordinate_payload.update({
                'profile_detail': profile_details[detail_key],
                'simulation_detail': _simulation_detail_from_task(
                    source_task, coordinate['simulation_params'], profile_details[detail_key],
                ),
            })
            if coordinate_audit is not None:
                coordinate_payload['audit'] = coordinate_audit
        coordinates.append(coordinate_payload)
    frozen_titles = _frozen_task_talents(title_task_ids)
    projected_titles = _project_profile_labels(
        [row['profile_label'] for row in projected_cases],
        [frozen_titles.get(task_id) or (row.get('resources') or {}).get('talent_string') or {}
         for row, task_id in zip(projected_cases, title_task_ids)],
    )
    titles_by_coordinate = {}
    for row, title in zip(coordinates, projected_titles):
        row['labels']['profile'] = row['labels']['talent'] = title
        titles_by_coordinate[(row['spec_key'], row['scenario_key'], row['profile_key'])] = title
    for row in option_gain_rows:
        row['profile_label'] = titles_by_coordinate[(row['spec_key'], row['scenario_key'], row['profile_key'])]
    payload = {'panel_id': panel.pk, 'coordinates': coordinates}
    if is_option_gain:
        payload['comparison_option_label'] = comparison_label
        payload['comparison_label'] = comparison_label
        comparison_rows = sorted(
            option_gain_rows,
            key=lambda row: (
                -row['gain_percent'], row['spec_key'], row['profile_key'],
                row['scenario_key'],
            ),
        )
        payload['comparison_rows'] = comparison_rows
        # Compatibility alias for existing Portal/Dashboard clients.
        payload['option_gain_rows'] = [
            {**row, 'enabled_dps': row['comparison_dps']}
            for row in comparison_rows
        ]
    if include_coordinate_options:
        option_titles = _project_profile_labels(
            [row['profile_label'] for row in plan_cases],
            [(row.get('resources') or {}).get('talent_string') or {} for row in plan_cases],
        )
        payload['coordinate_options'] = [
            _coordinate_option(row, titles_by_coordinate.get(
                (row['spec_key'], row['scenario_key'], row['profile_key']), title,
            )) for row, title in zip(plan_cases, option_titles)
        ]
    return payload


def serialize_panel_apl_ranking_results(panel, *, spec_key, scenario_key):
    """Project auditable historical baseline APL results for one bounded coordinate."""
    panel_spec = panel.specs.filter(spec_key=spec_key, is_enabled=True).first()
    if panel_spec is None:
        return []
    results = SimcBenchmarkResult.objects.all()
    if panel.pk == 34:
        from .simc_trinket34 import hidden
        results = results.exclude(case__execution_id__in=hidden())
    results = results.filter(
        case__execution__panel_id=panel.pk,
        case__spec_key=spec_key,
        case__scenario_key=scenario_key,
        case__task__isnull=False,
        candidate_key='baseline',
    ).select_related(
        'case', 'case__task', 'case__task__profile_version',
        'case__task__apl_version', 'case__task__template_version', 'case__task__apl',
    ).order_by('-case__execution_id', '-case_id', '-id')

    def project(result):
        task = result.case.task
        source_run = _candidate_source_run(task, 'baseline')
        if not (task.profile_version_id and task.apl_version_id and task.template_version_id):
            return None
        backend_version = source_run.frozen_backend_version if source_run is not None else None
        apl_payload = task.apl_version.payload or {}
        return {
            'spec_key': result.case.spec_key,
            'spec_label': result.case.spec_label,
            'profile_key': result.case.profile_key,
            'profile_label': normalize_hero_subtree_title_zh(
                result.case.profile_label,
            ),
            'scenario_label': result.case.scenario_label,
            'apl_key': task.apl_version.content_hash,
            'apl_label': apl_payload.get('name') or task.apl.name,
            '_apl_id': task.apl_id,
            'dps': float(result.dps),
            'source_result_id': result.pk,
            'resource_versions': {
                'profile': task.profile_version.content_hash,
                'template': task.template_version.content_hash,
                'apl': task.apl_version.content_hash,
                'backend': backend_version,
            },
            'simulation_params': task.simulation_params or {},
        }

    raw_results = list(results)
    # Pick the newest result for each mutable APL before auditing it. An invalid
    # newest result must not silently fall back to an older APL version.
    latest_by_apl = {}
    for result in raw_results:
        apl_id = result.case.task.apl_id
        latest_by_apl.setdefault(apl_id, result)
    projected = [project(result) for result in latest_by_apl.values()]
    projected = [row for row in projected if row is not None]
    if raw_results and not projected:
        return None
    anchor = next((row for row in projected if row['_apl_id'] == panel_spec.apl_id), None)
    if anchor is None:
        return []
    anchor_identity = (
        anchor['resource_versions']['profile'], anchor['resource_versions']['template'],
        anchor['resource_versions']['backend'],
        json.dumps(anchor['simulation_params'], sort_keys=True, separators=(',', ':'), ensure_ascii=False),
    )
    rankings = []
    seen_apls = set()
    for row in projected:
        identity = (
            row['resource_versions']['profile'], row['resource_versions']['template'],
            row['resource_versions']['backend'],
            json.dumps(row['simulation_params'], sort_keys=True, separators=(',', ':'), ensure_ascii=False),
        )
        # APL identity is the mutable SimcApl row, not one immutable version.
        # The queryset is newest-first, so the first comparable row wins.
        if identity != anchor_identity or row['_apl_id'] in seen_apls:
            continue
        seen_apls.add(row['_apl_id'])
        row.pop('_apl_id', None)
        rankings.append(row)
    return rankings


def _safe_error(value):
    text = ' '.join(str(value or '').split())
    if not text:
        return None
    text = _ABSOLUTE_PATH.sub('[redacted]', text)
    # Never return accidental inline SimC input directives from an error payload.
    text = re.sub(r'(?i)\b(?:actions?|input|profile|player_equipment)\s*=\s*\S+',
                  '[redacted]', text)
    return text[:_ERROR_LIMIT]


class _ReconcileJSONKeys(Func):
    """Project object keys without scalar coercion or hydrating the whole document.

    KeyTransform alone can conflate JSON strings such as "false" with booleans on
    SQLite. Return a JSON object instead, preserving types for the validity/DPS
    gates. Non-object documents retain the old isinstance(..., dict) fallback.
    """
    output_field = JSONField()

    def __init__(self, field, keys):
        self.keys = keys
        super().__init__(field)

    def as_sql(self, compiler, connection, **extra_context):
        field, field_params = compiler.compile(self.source_expressions[0])
        params = list(field_params)
        pairs = []
        for key in self.keys:
            path = '$.' + json.dumps(key)
            if connection.vendor == 'sqlite':
                # Keep raw JSON rather than round-tripping through SQL scalars:
                # JSON_EXTRACT loses boolean types and large-number precision.
                value = f'JSON({field} -> %s)'
                params.extend([key, *field_params, path])
            else:
                value = f'JSON_EXTRACT({field}, %s)'
                params.extend([key, *field_params, path])
            pairs.append(f'%s, {value}')
        object_type = 'object' if connection.vendor == 'sqlite' else 'OBJECT'
        sql = (
            f"CASE WHEN JSON_TYPE({field}) = '{object_type}' "
            f"THEN JSON_OBJECT({', '.join(pairs)}) ELSE JSON_OBJECT() END"
        )
        return sql, params


def _reconcile_run_queryset():
    return SimulationRun.objects.only(
        'id', 'task_id', 'sequence', 'candidate_key', 'candidate_label',
        'status', 'error_detail',
    ).annotate(
        _reconcile_summary=_ReconcileJSONKeys(
            'result_summary', ('valid', 'reason', 'error', 'dps'),
        ),
        _reconcile_manifest=_ReconcileJSONKeys('resource_manifest', ('hero_talent_names',)),
    ).order_by('sequence', 'id')


def _reconcile_task_queryset():
    # Keep the actual frozen mode_params and ext: candidate fallback/ownership and
    # task_progress must not see fabricated or truncated mode/progress state.
    return SimcTask.objects.only(
        'id', 'source_task_id', 'current_status', 'error_detail', 'mode_params', 'ext',
    ).prefetch_related(
        Prefetch('simulation_runs', queryset=_reconcile_run_queryset(), to_attr='_benchmark_runs'),
    )


def _reconcile_case_queryset():
    return SimcBenchmarkCase.objects.prefetch_related(
        Prefetch('task', queryset=_reconcile_task_queryset()),
    ).order_by('id')


def _execution_queryset():
    # This loader is private to live reconciliation; full Run consumers keep their
    # ordinary queryset and never receive these read-only projected instances.
    return SimcBenchmarkExecution.objects.prefetch_related(
        Prefetch('cases', queryset=_reconcile_case_queryset(), to_attr='_benchmark_cases'),
    )


def _load_execution(execution):
    try:
        return _execution_queryset().get(pk=execution.pk)
    except SimcBenchmarkExecution.DoesNotExist:
        _validation_error('Execution 不存在', 'execution')


def _expected_candidate_keys(task):
    """Return ordered executable candidates, or None if the frozen state is unusable."""
    mode_params = task.mode_params if isinstance(task.mode_params, dict) else {}
    candidates = mode_params.get('initial_candidates')
    if not isinstance(candidates, list) or not candidates:
        manifest = mode_params.get('request_manifest')
        candidates = manifest.get('candidates') if isinstance(manifest, dict) else None
    if not isinstance(candidates, list) or not candidates:
        return None
    keys = []
    for candidate in candidates:
        key = candidate.get('candidate_key') if isinstance(candidate, dict) else None
        if not isinstance(key, str) or not key or key in keys:
            return None
        keys.append(key)
    return keys


def _case_status(run_statuses, task_status, expected_keys, actual_keys):
    # Task lifecycle is authoritative: completed Runs cannot make any other Task
    # lifecycle state successful.
    if task_status in ('failed', 'cancelled'):
        return task_status
    if task_status == 'pending':
        return 'pending'
    if task_status == 'running':
        return 'running'

    # Success requires an exact ordered one-to-one Run collection. A proper prefix
    # is incomplete work; unknown, duplicate, reordered, and surplus keys are corrupt.
    if expected_keys is None:
        return 'failed'
    if len(actual_keys) != len(set(actual_keys)):
        return 'failed'
    if actual_keys != expected_keys:
        if actual_keys == expected_keys[:len(actual_keys)]:
            if any(item == 'running' for item in run_statuses):
                return 'running'
            if any(item == 'pending' for item in run_statuses):
                return 'running' if any(item != 'pending' for item in run_statuses) else 'pending'
            return 'pending'
        return 'failed'

    if not run_statuses:
        return 'pending'
    if all(item == 'pending' for item in run_statuses):
        return 'pending'
    if any(item in ('pending', 'running') for item in run_statuses):
        return 'running'
    if all(item == 'success' for item in run_statuses):
        return 'success'
    if all(item == 'cancelled' for item in run_statuses):
        return 'cancelled'
    if any(item == 'success' for item in run_statuses):
        return 'partial'
    return 'failed'


def _effective_run_status(task_status, raw_status):
    # Unknown persisted values are corruption, never evidence of live work.
    status = RUN_STATUS_NAMES.get(raw_status, 'failed')
    # Cancelled/failed Tasks are never claimed again by the worker. Their leftover
    # pending rows are therefore abandoned terminal work, not live work. Folding them
    # into the Task's terminal outcome avoids a permanently-running Execution while
    # remaining conservative (they can never contribute to success/publication).
    if status in ('pending', 'running') and task_status in ('failed', 'cancelled'):
        return task_status
    return status


def task_progress(task):
    """Return only trusted lifecycle progress persisted by the worker."""
    if task is None:
        return None
    status = getattr(task, 'current_status', None)
    if status == TASK_PENDING:
        return 0
    if status in TASK_TERMINAL:
        return 100
    if status == TASK_RUNNING:
        try:
            ext = json.loads(task.ext) if isinstance(task.ext, str) else (task.ext or {})
            progress = ext.get('progress') if isinstance(ext, dict) else None
            if isinstance(progress, (int, float)) and not isinstance(progress, bool) and 0 <= progress <= 100:
                return int(progress)
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
    return None


def _runs_through_source_chain(task, *, compact=False):
    """Overlay retry Runs on their immutable source Task history by candidate key."""
    tasks = []
    current = task
    seen = set()
    while current is not None and current.pk not in seen:
        tasks.append(current)
        seen.add(current.pk)
        if current.source_task_id is None:
            break
        sources = (_reconcile_task_queryset() if compact
                   else SimcTask.objects.select_related('source_task'))
        current = sources.get(pk=current.source_task_id)
    runs_by_key = {}
    for source in reversed(tasks):
        # A retry owns its frozen candidates even before claim initializes Runs.
        # Only candidates NOT scheduled in that attempt may inherit source Runs
        # (the failed-only retry contract). Never republish a superseded success.
        for key in _expected_candidate_keys(source) or []:
            runs_by_key.pop(key, None)
        runs = getattr(source, '_benchmark_runs', None)
        if runs is None:
            queryset = _reconcile_run_queryset() if compact else SimulationRun.objects.all()
            runs = queryset.filter(task_id=source.pk).order_by('sequence', 'id')
        for run in runs:
            runs_by_key[run.candidate_key] = run
    return runs_by_key


def _normalized_hero_talent_names(value):
    if not isinstance(value, list):
        return []
    names = []
    for item in value:
        name = str(item or '').strip()
        if name and name not in names:
            names.append(name)
    return names


def _summarize_live_execution(execution, *, case_id=None):
    """Derive state from Runs, optionally loading only one Case for incremental reconcile."""
    if case_id is None:
        execution = _load_execution(execution)
        cases = execution._benchmark_cases
    else:
        try:
            execution = SimcBenchmarkExecution.objects.get(pk=execution.pk)
        except SimcBenchmarkExecution.DoesNotExist:
            _validation_error('Execution 不存在', 'execution')
        cases = list(_reconcile_case_queryset().filter(
            execution_id=execution.pk, pk=case_id,
        ))
    expected_by_coordinate = dict(_snapshot_layout(execution) or [])
    count_names = ('pending', 'running', 'success', 'partial', 'failed', 'cancelled')
    counts = {name: 0 for name in count_names}
    run_counts = {name: 0 for name in ('pending', 'running', 'success', 'failed', 'cancelled')}
    rows = []
    total_runs = 0

    for case in cases:
        task = case.task
        if task is None:
            coordinate = (case.spec_key, case.scenario_key, case.profile_key)
            failed_runs = len(expected_by_coordinate.get(coordinate) or [])
            total_runs += failed_runs
            run_counts['failed'] += failed_runs
            counts['failed'] += 1
            rows.append({
                'spec_key': case.spec_key, 'scenario_key': case.scenario_key,
                'profile_key': case.profile_key, '_case_id': case.pk,
                'labels': {'spec': case.spec_label, 'scenario': case.scenario_label,
                           'profile': case.profile_label},
                'status': 'failed', 'task_id': None, 'task_status': 'failed',
                'task_status_label': '失败', 'task_progress': None,
                'error': case.error_detail or None, 'runs': [],
            })
            continue
        task_status = TASK_STATUS_NAMES.get(task.current_status, 'failed')
        coordinate = (case.spec_key, case.scenario_key, case.profile_key)
        expected_keys = expected_by_coordinate.get(coordinate) or _expected_candidate_keys(task)
        run_rows, effective_statuses = [], []
        errors = [task.error_detail]
        if task.source_task_id is None:
            ordered_runs = list(task._benchmark_runs)
        else:
            runs_by_key = _runs_through_source_chain(task, compact=True)
            ordered_runs = [runs_by_key[key] for key in expected_keys if key in runs_by_key] \
                if expected_keys is not None else list(runs_by_key.values())
        for run in ordered_runs:
            total_runs += 1
            summary = run._reconcile_summary
            semantic_error = ''
            if summary.get('valid') is False:
                semantic_error = str(
                    summary.get('reason') or summary.get('error')
                    or 'SimC 结果语义校验未通过'
                ).strip()
            run_status = (
                'failed' if semantic_error
                else _effective_run_status(task_status, run.status)
            )
            effective_statuses.append(run_status)
            run_counts[run_status] += 1
            errors.extend((run.error_detail, semantic_error))
            run_rows.append({
                'key': run.candidate_key, 'label': run.candidate_label,
                # Live DPS is internal reconciliation input, never display output.
                'status': run_status, 'dps': None,
                '_raw_dps': None if semantic_error else summary.get('dps'),
                '_hero_talent_names': _normalized_hero_talent_names(
                    run._reconcile_manifest.get('hero_talent_names')
                ),
            })
        actual_keys = [run.candidate_key for run in ordered_runs]
        case_status = _case_status(
            effective_statuses, task_status, expected_keys, actual_keys,
        )
        counts[case_status] += 1
        safe_errors = [_safe_error(item) for item in errors]
        error = next((item for item in safe_errors if item), None)
        rows.append({
            'spec_key': case.spec_key, 'scenario_key': case.scenario_key,
            'profile_key': case.profile_key, '_case_id': case.pk,
            'labels': {
                'spec': case.spec_label, 'scenario': case.scenario_label,
                'profile': case.profile_label,
            },
            'status': case_status, 'task_id': task.pk, 'task_status': task_status,
            'task_status_label': TASK_STATUS_LABELS.get(task_status, '未知'),
            'task_progress': task_progress(task),
            'error': error, 'runs': run_rows,
        })

    total_cases = len(cases)
    if not total_cases or all(row['status'] == 'pending' for row in rows):
        status = 'pending'
    elif any(row['status'] in ('pending', 'running') for row in rows):
        status = 'running'
    elif all(row['status'] == 'success' for row in rows):
        status = 'success'
    elif all(row['status'] == 'cancelled' for row in rows):
        status = 'cancelled'
    elif not any(row['status'] in ('success', 'partial') for row in rows):
        status = 'failed'
    else:
        status = 'partial'

    return {
        'id': execution.pk, 'status': status,
        'created_at': execution.created_at, 'completed_at': execution.completed_at,
        'total_cases': total_cases, 'total_runs': total_runs,
        **counts, 'run_counts': run_counts, 'cases': rows,
    }


def _result_seal(rows, completed_at):
    completed_value = completed_at.isoformat() if completed_at is not None else None
    return _canonical_hash({'completed_at': completed_value, 'rows': [{
        'spec_key': row['spec_key'], 'scenario_key': row['scenario_key'],
        'profile_key': row['profile_key'], 'spec_label': row['spec_label'],
        'scenario_label': row['scenario_label'], 'profile_label': row['profile_label'],
        'status': row['status'], 'candidate_key': row['candidate_key'],
        'dps': float(row['dps']),
        'hero_talent_names': _normalized_hero_talent_names(
            row.get('hero_talent_names')
        ),
    } for row in rows]})


def _snapshot_layout(execution):
    snapshot = execution.config_snapshot
    try:
        hash_valid = (isinstance(snapshot, dict) and bool(execution.config_hash)
                      and execution.config_hash == _canonical_hash(snapshot))
    except (TypeError, ValueError):
        hash_valid = False
    if (not hash_valid or snapshot.get('version') != 2
            or not isinstance(snapshot.get('cases'), list)):
        return None
    layout = []
    for item in snapshot['cases']:
        if (not isinstance(item, dict)
                or not all(isinstance(item.get(key), str) and item[key]
                           for key in ('spec_key', 'scenario_key', 'profile_key'))
                or not isinstance(item.get('candidate_keys'), list)
                or not item['candidate_keys']
                or any(not isinstance(key, str) or not key for key in item['candidate_keys'])
                or len(item['candidate_keys']) != len(set(item['candidate_keys']))):
            return None
        layout.append(((item['spec_key'], item['scenario_key'], item['profile_key']),
                       item['candidate_keys']))
    if (len({coordinate for coordinate, _keys in layout}) != len(layout)
            or type(snapshot.get('case_count')) is not int
            or type(snapshot.get('run_count')) is not int
            or snapshot['case_count'] != len(layout)
            or snapshot['run_count'] != sum(len(keys) for _coordinate, keys in layout)):
        return None
    return layout


def _benchmark_failed_run_queryset():
    return SimulationRun.objects.filter(status='failed').only(
        'id', 'task_id', 'sequence', 'candidate_key', 'candidate_label', 'error_detail',
    ).order_by('sequence', 'id')


def _benchmark_failed_run_rows(task):
    rows = []
    for run in getattr(task, '_benchmark_failed_runs', ()) if task else ():
        rows.append({
            'key': run.candidate_key,
            'label': run.candidate_label or run.candidate_key,
            'status': 'failed', 'dps': None,
            'error': run.error_detail or None,
            'error_log': run.error_detail or None,
        })
    return rows


def _benchmark_lifecycle_case_queryset():
    """Read lifecycle/error evidence, never hydrate executable Task payloads."""
    return SimcBenchmarkCase.objects.select_related('task').only(
        'id', 'execution_id', 'task_id', 'status', 'error_detail',
        'spec_key', 'scenario_key', 'profile_key',
        'spec_label', 'scenario_label', 'profile_label',
        'task__id', 'task__current_status', 'task__ext', 'task__error_detail',
    )


def _summarize_active_lifecycle(execution):
    """Project active progress from Case/Task lifecycle without exposing Run results."""
    cases = list(_benchmark_lifecycle_case_queryset().filter(
        execution_id=execution.pk,
    ).prefetch_related(
        Prefetch(
            'task__simulation_runs',
            queryset=_benchmark_failed_run_queryset(),
            to_attr='_benchmark_failed_runs',
        ),
    ).order_by('id'))
    names = ('pending', 'running', 'success', 'partial', 'failed', 'cancelled')
    counts = {name: 0 for name in names}
    expected_by_coordinate = dict(_snapshot_layout(execution) or [])
    failed_runs = 0
    rows = []
    for case in cases:
        status = case.status if case.status in counts else 'failed'
        counts[status] += 1
        task = case.task
        task_status = TASK_STATUS_NAMES.get(task.current_status, 'failed') if task else None
        if task is None and status == 'failed':
            failed_runs += len(expected_by_coordinate.get(
                (case.spec_key, case.scenario_key, case.profile_key),
            ) or [])
        rows.append({
            'spec_key': case.spec_key, 'scenario_key': case.scenario_key,
            'profile_key': case.profile_key, '_case_id': case.pk,
            'labels': {'spec': case.spec_label, 'scenario': case.scenario_label,
                       'profile': case.profile_label},
            'status': status, 'task_id': case.task_id,
            'task_status': task_status,
            'task_status_label': TASK_STATUS_LABELS.get(task_status, '未知'),
            'task_progress': task_progress(task),
            'error': case.error_detail or (task.error_detail if task else None) or None,
            'error_log': case.error_detail or (task.error_detail if task else None) or None,
            'runs': _benchmark_failed_run_rows(task),
        })
    return {
        'id': execution.pk, 'status': execution.status,
        'created_at': execution.created_at, 'completed_at': execution.completed_at,
        'total_cases': len(cases), 'total_runs': failed_runs,
        **counts,
        'run_counts': {
            'pending': 0, 'running': 0, 'success': 0,
            'failed': failed_runs, 'cancelled': 0,
        },
        'cases': rows,
    }


def _summarize_persisted_execution(execution):
    """Build terminal output solely from Execution/Case/Result aggregate tables."""
    result_qs = SimcBenchmarkResult.objects.order_by('case_id', 'id')
    cases = list(_benchmark_lifecycle_case_queryset().filter(
        execution_id=execution.pk,
    ).prefetch_related(
        Prefetch('results', queryset=result_qs, to_attr='_persisted_results'),
        Prefetch(
            'task__simulation_runs',
            queryset=_benchmark_failed_run_queryset(),
            to_attr='_benchmark_failed_runs',
        ),
    ).order_by('id'))
    definitions = execution.config_snapshot.get('candidates', []) \
        if isinstance(execution.config_snapshot, dict) else []
    labels = {item.get('key'): item.get('label') for item in definitions
              if isinstance(item, dict)}
    labels.update({key: display['label'] for key, display in
                   _embellishment_result_display(definitions).items()})
    rows, result_runs = [], 0
    layout = _snapshot_layout(execution) or []
    expected_by_coordinate = dict(layout)
    synthetic_failed_runs = 0
    for case in cases:
        run_rows = [{
            'key': result.candidate_key,
            'label': labels.get(result.candidate_key, result.candidate_key),
            'status': 'success', 'dps': result.dps,
            'hero_talent_names': _normalized_hero_talent_names(
                result.hero_talent_names
            ),
        } for result in case._persisted_results]
        failed_run_rows = _benchmark_failed_run_rows(case.task)
        run_rows.extend(failed_run_rows)
        result_runs += len(run_rows)
        if case.task_id is None and case.status == SimcBenchmarkExecution.STATUS_FAILED:
            synthetic_failed_runs += len(expected_by_coordinate.get(
                (case.spec_key, case.scenario_key, case.profile_key),
            ) or [])
        task_error = case.task.error_detail if case.task_id and case.task else None
        error_log_parts = [
            value for value in (
                case.error_detail, task_error,
                *(row.get('error_log') for row in failed_run_rows),
            ) if value
        ]
        rows.append({
            'spec_key': case.spec_key, 'scenario_key': case.scenario_key,
            'profile_key': case.profile_key, '_case_id': case.pk,
            'labels': {'spec': case.spec_label, 'scenario': case.scenario_label,
                       'profile': case.profile_label},
            'status': case.status,
            # A terminal summary is immutable: expose the frozen Case lifecycle,
            # never the mutable Task currently referenced by the Case.
            'task_id': case.task_id,
            'task_status': case.status,
            'task_status_label': TASK_STATUS_LABELS.get(case.status, '未知'),
            'task_progress': 100,
            'error': case.error_detail or task_error or None,
            'error_log': '\n\n'.join(error_log_parts) or None,
            'runs': run_rows,
        })
    names = ('pending', 'running', 'success', 'partial', 'failed', 'cancelled')
    counts = {name: 0 for name in names}
    for case in cases:
        counts[case.status if case.status in counts else 'failed'] += 1
    run_counts = {name: 0 for name in ('pending', 'running', 'success', 'failed', 'cancelled')}
    run_counts['success'] = sum(
        sum(1 for row in case['runs'] if row['status'] == 'success')
        for case in rows
    )
    run_counts['failed'] = sum(
        sum(1 for row in case['runs'] if row['status'] == 'failed')
        for case in rows
    ) + synthetic_failed_runs
    total_runs = sum(run_counts.values())
    return {
        'id': execution.pk, 'status': execution.status,
        'created_at': execution.created_at, 'completed_at': execution.completed_at,
        'total_cases': len(cases), 'total_runs': total_runs,
        **counts, 'run_counts': run_counts, 'cases': rows,
    }


def summarize_execution(execution):
    # Seal verification consumes original labels; project only after it finishes.
    summary = _summarize_execution_facts(execution)
    rows = summary['cases']
    talents = _frozen_task_talents(row.get('task_id') for row in rows)
    titles = _project_profile_labels(
        [row['labels']['profile'] for row in rows],
        [talents.get(row.get('task_id')) or {} for row in rows],
    )
    for row, title in zip(rows, titles):
        row['labels']['profile'] = title
    return summary


def _summarize_execution_facts(execution):
    """Use live Task/Run state only before finalization; terminal reads are aggregate-only."""
    current = SimcBenchmarkExecution.objects.get(pk=execution.pk)
    if current.status in (
        SimcBenchmarkExecution.STATUS_PENDING,
        SimcBenchmarkExecution.STATUS_RUNNING,
    ):
        return _summarize_active_lifecycle(current)
    summary = _summarize_persisted_execution(current)
    layout = _snapshot_layout(current)
    if layout is None:
        summary['status'] = SimcBenchmarkExecution.STATUS_FAILED
        summary['run_counts']['success'] = 0
        summary['total_runs'] = 0
        for case in summary['cases']:
            case['runs'] = []
        return summary
    if current.status == SimcBenchmarkExecution.STATUS_SUCCESS:
        seal_rows = []
        expected = {coordinate: keys for coordinate, keys in layout}
        seen = set()
        snapshot = current.config_snapshot if isinstance(current.config_snapshot, dict) else {}
        is_failed_case_retry = (
            snapshot.get('execution_mode') == 'supplement'
            and type(snapshot.get('source_execution_id')) is int
        )
        valid = current.completed_at is not None
        if is_failed_case_retry:
            valid = valid and not current.result_hash and current.results_finalized_at is None
        else:
            valid = (
                valid
                and current.results_finalized_at is not None
                and isinstance(current.result_hash, str)
                and len(current.result_hash) == 64
            )
        for case in summary['cases']:
            coordinate = (case['spec_key'], case['scenario_key'], case['profile_key'])
            keys = [run['key'] for run in case['runs']]
            valid = (
                valid
                and case['status'] == SimcBenchmarkExecution.STATUS_SUCCESS
                and coordinate not in seen
                and expected.get(coordinate) == keys
                and all(
                    isinstance(run['dps'], (int, float))
                    and not isinstance(run['dps'], bool)
                    and math.isfinite(run['dps'])
                    and run['dps'] > 0
                    for run in case['runs']
                )
            )
            seen.add(coordinate)
            for run in case['runs']:
                seal_rows.append({
                    'spec_key': coordinate[0], 'scenario_key': coordinate[1],
                    'profile_key': coordinate[2],
                    'spec_label': case['labels']['spec'],
                    'scenario_label': case['labels']['scenario'],
                    'profile_label': case['labels']['profile'],
                    'status': case['status'], 'candidate_key': run['key'],
                    'dps': run['dps'],
                    'hero_talent_names': run['hero_talent_names'],
                })
        if is_failed_case_retry:
            valid = valid and bool(seen) and seen.issubset(expected)
        else:
            valid = valid and seen == set(expected)
            try:
                valid = valid and _result_seal(seal_rows, current.completed_at) == current.result_hash
            except (TypeError, ValueError):
                valid = False
        if not valid:
            summary['status'] = SimcBenchmarkExecution.STATUS_FAILED
            summary['success'] = 0
            summary['failed'] = len(summary['cases'])
            summary['run_counts']['success'] = 0
            summary['total_runs'] = 0
            for case in summary['cases']:
                case['status'] = SimcBenchmarkExecution.STATUS_FAILED
                case['runs'] = []
    return summary


def _collect_success_results(execution, live, *, require_complete_execution, require_complete_cases=False):
    """Extract valid candidate rows from the frozen snapshot.

    Incremental collection may retain valid siblings of an unfinished/invalid
    candidate. Retry success additionally requires every materialized Case to be
    complete; only the Execution publication seal requires all snapshot Cases.
    """
    complete_cases = require_complete_execution or require_complete_cases
    layout = _snapshot_layout(execution)
    if layout is None or (require_complete_execution and live['status'] != 'success'):
        return None
    live_by_coordinate = {}
    for case in live['cases']:
        coordinate = (case['spec_key'], case['scenario_key'], case['profile_key'])
        if coordinate in live_by_coordinate:
            return None
        live_by_coordinate[coordinate] = case
    expected = {coordinate: keys for coordinate, keys in layout}
    live_coordinates = set(live_by_coordinate)
    expected_coordinates = set(expected)
    if require_complete_execution:
        if live_coordinates != expected_coordinates:
            return None
    elif not live_coordinates.issubset(expected_coordinates):
        return None

    rows = []
    for coordinate, candidate_keys in layout:
        if coordinate not in live_by_coordinate:
            if require_complete_execution:
                return None
            continue
        case = live_by_coordinate[coordinate]
        if type(case.get('_case_id')) is not int:
            return None
        runs_by_key = {run['key']: run for run in case['runs']}
        if len(runs_by_key) != len(case['runs']) or not set(runs_by_key).issubset(candidate_keys):
            return None
        if complete_cases and (
                case['status'] != 'success' or list(runs_by_key) != candidate_keys):
            return None
        for candidate_key in candidate_keys:
            run = runs_by_key.get(candidate_key)
            if run is None or run.get('status') != 'success':
                if complete_cases:
                    return None
                continue
            dps = run.get('_raw_dps')
            if (isinstance(dps, bool) or not isinstance(dps, (int, float))
                    or not math.isfinite(dps) or dps <= 0):
                if complete_cases:
                    return None
                continue
            rows.append({
                'case_id': case['_case_id'],
                'spec_key': coordinate[0], 'scenario_key': coordinate[1],
                'profile_key': coordinate[2],
                'spec_label': case['labels']['spec'],
                'scenario_label': case['labels']['scenario'],
                'profile_label': case['labels']['profile'],
                'status': case['status'], 'candidate_key': candidate_key,
                'dps': float(dps),
                'hero_talent_names': _normalized_hero_talent_names(
                    run.get('_hero_talent_names')
                ),
            })
    return rows


def backfill_completed_case_results(execution):
    """Restore missing immutable rows for historical successful Cases only.

    This deliberately does not alter Task/Run or Execution lifecycle fields.  It is
    for legacy terminal Executions created before incremental Case result sealing.
    """
    with transaction.atomic():
        locked = SimcBenchmarkExecution.objects.select_for_update().get(pk=execution.pk)
        if locked.completed_at is None:
            _validation_error('只能回填已完成的 Execution', 'execution')
        layout = _snapshot_layout(locked)
        if layout is None:
            _validation_error('Execution 缺少有效冻结快照', 'execution')
        expected = dict(layout)
        cases = list(SimcBenchmarkCase.objects.filter(
            execution_id=locked.pk,
        ).select_related('task').order_by('id'))
        rows = []
        existing = {
            (row.case_id, row.candidate_key): row.dps
            for row in SimcBenchmarkResult.objects.filter(case__execution_id=locked.pk)
        }
        for case in cases:
            coordinate = (case.spec_key, case.scenario_key, case.profile_key)
            candidate_keys = expected.get(coordinate)
            task = case.task
            runs_by_key = _runs_through_source_chain(task) if task is not None else {}
            ordered_runs = [runs_by_key[key] for key in candidate_keys if key in runs_by_key] \
                if candidate_keys is not None else []
            # A Result can be restored for every independently verified completed
            # candidate. The Case lifecycle remains unchanged unless reconcile owns it.
            if candidate_keys is None:
                continue
            case_rows = []
            for run in ordered_runs:
                summary = run.result_summary if isinstance(run.result_summary, dict) else {}
                dps = summary.get('dps')
                if run.status != 'completed':
                    continue
                if (isinstance(dps, bool) or not isinstance(dps, (int, float))
                        or not math.isfinite(dps) or dps <= 0):
                    continue
                expected_dps = float(dps)
                current_dps = existing.get((case.pk, run.candidate_key))
                if current_dps is not None:
                    if current_dps != expected_dps:
                        _validation_error('已有结果与冻结 Run DPS 不一致', 'execution')
                    continue
                case_rows.append(SimcBenchmarkResult(
                    case_id=case.pk,
                    candidate_key=run.candidate_key,
                    dps=expected_dps,
                    hero_talent_names=_normalized_hero_talent_names(
                        (run.resource_manifest or {}).get('hero_talent_names')
                        if isinstance(run.resource_manifest, dict) else []
                    ),
                ))
            if case_rows:
                rows.extend(case_rows)
        if rows:
            SimcBenchmarkResult.objects.bulk_create(rows)
            from botend.services.simc_benchmark_result_snapshot import invalidate_result_snapshot
            invalidate_result_snapshot(locked.panel_id)
        return len(rows)


def _append_incremental_results(execution_id, rows):
    """Persist only newly completed candidate rows during a live Execution.

    Completed Run results are immutable. Rewriting every previously completed row on
    each reconcile makes the Panel lock scale with all historical progress and blocks
    cancellation behind a large DELETE/INSERT transaction.
    """
    if not rows:
        return 0
    case_ids = {row['case_id'] for row in rows}
    existing = {
        (case_id, candidate_key): dps
        for case_id, candidate_key, dps in SimcBenchmarkResult.objects.filter(
            case__execution_id=execution_id,
            case_id__in=case_ids,
        ).values_list('case_id', 'candidate_key', 'dps')
    }
    new_rows = []
    for row in rows:
        key = (row['case_id'], row['candidate_key'])
        current_dps = existing.get(key)
        if current_dps is not None:
            if current_dps != row['dps']:
                _validation_error('已有结果与冻结 Run DPS 不一致', 'execution')
            continue
        new_rows.append(SimcBenchmarkResult(
            case_id=row['case_id'], candidate_key=row['candidate_key'],
            dps=row['dps'], hero_talent_names=row['hero_talent_names'],
        ))
    if new_rows:
        SimcBenchmarkResult.objects.bulk_create(new_rows, batch_size=500)
        from botend.services.simc_benchmark_result_snapshot import invalidate_result_snapshot
        panel_id = SimcBenchmarkExecution.objects.values_list('panel_id', flat=True).get(pk=execution_id)
        coordinates = list(SimcBenchmarkCase.objects.filter(
            pk__in={row.case_id for row in new_rows},
        ).values('spec_key', 'profile_key', 'scenario_key'))
        invalidate_result_snapshot(panel_id, coordinates)
    return len(new_rows)


def reconcile_execution_case(execution, case_id):
    """Project one live Case; run the full finalizer only after every Case is terminal."""
    with transaction.atomic():
        try:
            panel_id = SimcBenchmarkExecution.objects.values_list('panel_id', flat=True).get(
                pk=execution.pk,
            )
        except SimcBenchmarkExecution.DoesNotExist:
            _validation_error('Execution 不存在', 'execution')
        panel = SimcBenchmarkPanel.objects.select_for_update().get(pk=panel_id)
        _ensure_panel_not_purging(panel.pk)
        locked = SimcBenchmarkExecution.objects.select_for_update().get(pk=execution.pk)
        if locked.panel_id != panel.pk:
            raise BenchmarkExecutionConflict('Execution Panel changed during reconciliation')
        if locked.completed_at is not None:
            return locked

        live = _summarize_live_execution(locked, case_id=case_id)
        if len(live['cases']) != 1:
            _validation_error('Benchmark Case 不属于当前 Execution', 'case')
        row = live['cases'][0]
        case = SimcBenchmarkCase.objects.select_for_update().get(
            pk=case_id, execution_id=locked.pk,
        )
        error_detail = (
            (row.get('error') or '')
            if row['status'] in ('partial', 'failed', 'cancelled') else ''
        )
        if case.status != row['status'] or case.error_detail != error_detail:
            case.status = row['status']
            case.error_detail = error_detail
            case.save(update_fields=['status', 'error_detail'])

        partial_rows = _collect_success_results(
            locked, live, require_complete_execution=False,
        )
        if partial_rows is not None:
            _append_incremental_results(locked.pk, partial_rows)

        live_case_states = (
            SimcBenchmarkExecution.STATUS_PENDING,
            SimcBenchmarkExecution.STATUS_RUNNING,
        )
        if SimcBenchmarkCase.objects.filter(
            execution_id=locked.pk, status__in=live_case_states,
        ).exists():
            status = (
                SimcBenchmarkExecution.STATUS_RUNNING
                if SimcBenchmarkCase.objects.filter(execution_id=locked.pk).exclude(
                    status=SimcBenchmarkExecution.STATUS_PENDING,
                ).exists()
                else SimcBenchmarkExecution.STATUS_PENDING
            )
            if locked.status != status:
                locked.status = status
                locked.save(update_fields=['status'])
            return locked

    # Full snapshot validation and publication happen once, after the final Case exits.
    return reconcile_execution(execution)


def reconcile_execution(execution):
    """Finalize exactly once under Execution/Panel locks and publish monotonically."""
    with transaction.atomic():
        try:
            panel_id = SimcBenchmarkExecution.objects.values_list('panel_id', flat=True).get(
                pk=execution.pk,
            )
        except SimcBenchmarkExecution.DoesNotExist:
            _validation_error('Execution 不存在', 'execution')
        panel = SimcBenchmarkPanel.objects.select_for_update().get(pk=panel_id)
        _ensure_panel_not_purging(panel.pk)
        locked = SimcBenchmarkExecution.objects.select_for_update().get(pk=execution.pk)
        if locked.panel_id != panel.pk:
            raise BenchmarkExecutionConflict('Execution Panel changed during reconciliation')
        if panel.published_execution_id:
            published = SimcBenchmarkExecution.objects.filter(
                pk=panel.published_execution_id,
            ).first()
            if published is None or published.panel_id != panel.pk:
                _validation_error('published_execution 不属于当前 Panel', 'published_execution')

        # Completion is the durable idempotency boundary: never inspect Tasks/Runs again.
        if locked.completed_at is not None:
            if panel.active_execution_id == locked.pk:
                panel.active_execution = None
                panel.save(update_fields=['active_execution'])
            return locked
        snapshot = locked.config_snapshot if isinstance(locked.config_snapshot, dict) else {}
        if (snapshot.get('execution_mode') == 'supplement'
                and snapshot.get('case_count') == 0
                and not locked.cases.exists()):
            # Older no-op supplements may predate immediate completion in
            # create_execution(). Close them without replacing the last
            # published Execution with an empty result surface.
            locked.status = SimcBenchmarkExecution.STATUS_SUCCESS
            locked.completed_at = timezone.now()
            locked.save(update_fields=['status', 'completed_at'])
            if panel.active_execution_id == locked.pk:
                panel.active_execution = None
                panel.save(update_fields=['active_execution'])
            return locked
        live = _summarize_live_execution(locked)
        live_status = live['status']
        case_state = {
            row['_case_id']: (
                row['status'],
                (row.get('error') or '')
                if row['status'] in ('partial', 'failed', 'cancelled') else '',
            )
            for row in live['cases'] if type(row.get('_case_id')) is int
        }
        persisted_cases = SimcBenchmarkCase.objects.filter(
            execution_id=locked.pk, pk__in=case_state,
        ).in_bulk()
        changed_cases = []
        for case_id, (status, error_detail) in case_state.items():
            case = persisted_cases.get(case_id)
            if case is None:
                continue
            if case.status != status or case.error_detail != error_detail:
                case.status = status
                case.error_detail = error_detail
                changed_cases.append(case)
        if changed_cases:
            SimcBenchmarkCase.objects.bulk_update(
                changed_cases, ['status', 'error_detail'],
            )
        if live_status in ('pending', 'running'):
            partial_rows = _collect_success_results(
                locked, live, require_complete_execution=False,
            )
            if partial_rows is not None:
                _append_incremental_results(locked.pk, partial_rows)
            if locked.status != live_status:
                locked.status = live_status
                locked.save(update_fields=['status'])
            return locked

        now = timezone.now()
        partial_rows = _collect_success_results(
            locked, live, require_complete_execution=False,
        )
        if partial_rows is None:
            SimcBenchmarkResult.objects.filter(case__execution_id=locked.pk).delete()
        else:
            successful_case_ids = {row['case_id'] for row in partial_rows}
            SimcBenchmarkResult.objects.filter(
                case__execution_id=locked.pk,
            ).exclude(case_id__in=successful_case_ids).delete()
            SimcBenchmarkResult.objects.filter(
                case_id__in=successful_case_ids,
            ).delete()
            SimcBenchmarkResult.objects.bulk_create([
                SimcBenchmarkResult(
                    case_id=row['case_id'], candidate_key=row['candidate_key'],
                    dps=row['dps'], hero_talent_names=row['hero_talent_names'],
                )
                for row in partial_rows
            ])
        if live_status != 'success':
            locked.status = live_status
            locked.completed_at = now
            locked.result_hash = ''
            locked.results_finalized_at = None
            locked.save(update_fields=[
                'status', 'completed_at', 'result_hash', 'results_finalized_at',
            ])
            if panel.active_execution_id == locked.pk:
                panel.active_execution = None
                panel.save(update_fields=['active_execution'])
            return locked

        is_failed_case_retry = (
            snapshot.get('execution_mode') == 'supplement'
            and type(snapshot.get('source_execution_id')) is int
        )
        retry_rows = _collect_success_results(
            locked, live, require_complete_execution=False, require_complete_cases=True,
        ) if is_failed_case_retry else None
        if is_failed_case_retry and retry_rows is not None:
            # A failed-case retry intentionally materializes only its failed Cases.
            # Strict case collection verified every materialized Case/candidate,
            # and those immutable rows can enter the incremental projection.  This
            # Execution must not claim the full-snapshot publication seal, even when
            # every coordinate in the source snapshot happened to fail.
            locked.status = SimcBenchmarkExecution.STATUS_SUCCESS
            locked.completed_at = now
            locked.result_hash = ''
            locked.results_finalized_at = None
            locked.save(update_fields=[
                'status', 'completed_at', 'result_hash', 'results_finalized_at',
            ])
            if panel.active_execution_id == locked.pk:
                panel.active_execution = None
                panel.save(update_fields=['active_execution'])
            return locked

        rows = _collect_success_results(locked, live, require_complete_execution=True)
        if rows is None:
            # Bad/missing/non-finite/non-positive DPS is terminal aggregate failure,
            # rather than an exception that leaves the scheduler retrying forever.
            SimcBenchmarkResult.objects.filter(case__execution_id=locked.pk).delete()
            SimcBenchmarkCase.objects.filter(execution_id=locked.pk).update(
                status=SimcBenchmarkExecution.STATUS_FAILED,
            )
            locked.status = SimcBenchmarkExecution.STATUS_FAILED
            locked.completed_at = now
            locked.result_hash = ''
            locked.results_finalized_at = None
            locked.save(update_fields=[
                'status', 'completed_at', 'result_hash', 'results_finalized_at',
            ])
            if panel.active_execution_id == locked.pk:
                panel.active_execution = None
                panel.save(update_fields=['active_execution'])
            return locked

        SimcBenchmarkResult.objects.filter(case__execution_id=locked.pk).delete()
        SimcBenchmarkResult.objects.bulk_create([
            SimcBenchmarkResult(case_id=row['case_id'], candidate_key=row['candidate_key'],
                                dps=row['dps'],
                                hero_talent_names=row['hero_talent_names'])
            for row in rows
        ])
        locked.status = SimcBenchmarkExecution.STATUS_SUCCESS
        locked.result_hash = _result_seal(rows, now)
        locked.results_finalized_at = now
        locked.completed_at = now
        locked.save(update_fields=[
            'status', 'result_hash', 'results_finalized_at', 'completed_at',
        ])
        published = panel.published_execution
        newer_already_published = bool(snapshot.get('trinket34')) or published is not None and (
            published.created_at, published.pk
        ) > (locked.created_at, locked.pk)
        panel_fields = []
        if panel.active_execution_id == locked.pk:
            panel.active_execution = None
            panel_fields.append('active_execution')
        if not newer_already_published and panel.published_execution_id != locked.pk:
            panel.published_execution = locked
            panel_fields.append('published_execution')
        if (snapshot.get('execution_mode') == 'full'
                and not newer_already_published
                and panel.aggregate_baseline_execution_id != locked.pk):
            # A full rerun becomes the aggregate denominator only after every
            # frozen Case has been verified and sealed successfully. Until then,
            # the previous successful full surface remains authoritative.
            panel.aggregate_baseline_execution = locked
            panel_fields.append('aggregate_baseline_execution')
        if panel_fields:
            panel.save(update_fields=panel_fields)
        return locked


def serialize_public_execution(panel_or_execution):
    """Serialize only a Panel's exact public, published Execution."""
    if isinstance(panel_or_execution, SimcBenchmarkExecution):
        requested_execution_id = panel_or_execution.pk
        panel_id = panel_or_execution.panel_id
    elif isinstance(panel_or_execution, SimcBenchmarkPanel):
        requested_execution_id = None
        panel_id = panel_or_execution.pk
    else:
        _validation_error('必须提供 Panel 或 Execution')

    panel = SimcBenchmarkPanel.objects.filter(pk=panel_id).first()
    if (panel is None or not panel.is_active or
            panel.published_execution_id is None or
            (requested_execution_id is not None and
             requested_execution_id != panel.published_execution_id)):
        return {'status': 'not_ready', 'execution': None}
    execution = SimcBenchmarkExecution.objects.filter(
        pk=panel.published_execution_id, panel_id=panel.pk,
    ).first()
    if execution is None:
        return {'status': 'not_ready', 'execution': None}
    display_metadata = execution.display_metadata if isinstance(execution.display_metadata, dict) else {}
    raw_snapshot = execution.config_snapshot
    snapshot = raw_snapshot if isinstance(raw_snapshot, dict) else {}
    # ``config_hash`` is the publication seal, not optional historical metadata.
    # Validate it before deriving or inspecting any mutable Task/Run state.
    try:
        snapshot_hash_valid = (
            isinstance(raw_snapshot, dict)
            and isinstance(execution.config_hash, str)
            and bool(execution.config_hash)
            and execution.config_hash == _canonical_hash(snapshot)
        )
    except (TypeError, ValueError):
        snapshot_hash_valid = False
    if not snapshot_hash_valid:
        return {'status': 'not_ready', 'execution': None}

    if (execution.status != SimcBenchmarkExecution.STATUS_SUCCESS
            or execution.completed_at is None
            or execution.results_finalized_at is None
            or not isinstance(execution.result_hash, str)
            or len(execution.result_hash) != 64):
        return {'status': 'not_ready', 'execution': None}
    summary = _summarize_persisted_execution(execution)
    if summary['status'] != 'success':
        return {'status': 'not_ready', 'execution': None}
    panel_snapshot = snapshot.get('panel') if isinstance(snapshot.get('panel'), dict) else {}
    snapshot_cases = snapshot.get('cases') if isinstance(snapshot.get('cases'), list) else []
    definitions = snapshot.get('candidates') if isinstance(snapshot.get('candidates'), list) else []
    specs = snapshot.get('specs') if isinstance(snapshot.get('specs'), list) else []
    scenarios = snapshot.get('scenarios') if isinstance(snapshot.get('scenarios'), list) else []
    profiles = snapshot.get('profiles') if isinstance(snapshot.get('profiles'), list) else []
    # Public history is fail-closed. Never repair corrupt historical data from the
    # mutable Panel/Task rows, because doing so can publish a different benchmark.
    counts_valid = all(
        type(snapshot.get(key)) is int and snapshot[key] >= 0
        for key in ('case_count', 'run_count')
    )
    if (snapshot.get('version') != 2
            or not all(isinstance(panel_snapshot.get(key), str)
                       for key in ('name', 'slug', 'description'))
            or not panel_snapshot.get('name') or not panel_snapshot.get('slug')
            or not definitions or not snapshot_cases or not specs or not scenarios or not profiles
            or not counts_valid
            or snapshot['case_count'] != summary['total_cases']
            or snapshot['run_count'] != summary['total_runs']):
        return {'status': 'not_ready', 'execution': None}

    candidate_metadata = {}
    for item in definitions:
        required = {'key', 'label', 'candidate_type', 'icon_url', 'source_label', 'params'}
        if (not isinstance(item, dict)
                or not required.issubset(item)
                or set(item) - required - {'id'}
                or ('id' in item and
                    (type(item['id']) is not int or item['id'] <= 0))
                or not all(isinstance(item.get(key), str)
                           for key in required - {'params'})
                or not isinstance(item.get('params'), dict)
                or not item['key'] or not item['label'] or not item['candidate_type']
                or item['key'] in candidate_metadata):
            return {'status': 'not_ready', 'execution': None}
        candidate_metadata[item['key']] = item

    spec_labels = {}
    for item in specs:
        if (not isinstance(item, dict)
                or set(item) != {'id', 'class_name', 'spec_key', 'display_label'}
                or type(item.get('id')) is not int or item['id'] <= 0
                or not all(isinstance(item.get(key), str) and bool(item[key])
                           for key in ('class_name', 'spec_key', 'display_label'))
                or item['spec_key'] in spec_labels):
            return {'status': 'not_ready', 'execution': None}
        spec_labels[item['spec_key']] = item['display_label']

    scenario_labels = {}
    for item in scenarios:
        if (not isinstance(item, dict)
                or set(item) != {'id', 'key', 'label', 'simulation_params'}
                or type(item.get('id')) is not int or item['id'] <= 0
                or not isinstance(item.get('key'), str) or not item['key']
                or not isinstance(item.get('label'), str) or not item['label']
                or not isinstance(item.get('simulation_params'), dict)
                or item['key'] in scenario_labels):
            return {'status': 'not_ready', 'execution': None}
        scenario_labels[item['key']] = item['label']

    profile_labels = {}
    profile_resources = {}
    for item in profiles:
        if (not isinstance(item, dict)
                or set(item) != {'key', 'label', 'resource_key'}
                or not all(isinstance(item.get(key), str) and bool(item[key])
                           for key in ('key', 'label', 'resource_key'))
                or item['key'] in profile_labels):
            return {'status': 'not_ready', 'execution': None}
        profile_labels[item['key']] = item['label']
        profile_resources[item['key']] = item['resource_key']

    frozen_by_coordinate = {}
    for item in snapshot_cases:
        if (not isinstance(item, dict)
                or set(item) != {'spec_key', 'scenario_key', 'profile_key',
                                 'resource_key', 'candidate_keys'}
                or item.get('spec_key') not in spec_labels
                or item.get('scenario_key') not in scenario_labels
                or item.get('profile_key') not in profile_labels
                or item.get('resource_key') != profile_resources.get(item.get('profile_key'))
                or not isinstance(item.get('candidate_keys'), list)
                or not item['candidate_keys']
                or any(not isinstance(key, str) or not key
                       or key not in candidate_metadata for key in item['candidate_keys'])
                or len(item['candidate_keys']) != len(set(item['candidate_keys']))):
            return {'status': 'not_ready', 'execution': None}
        coordinate = (item['spec_key'], item['scenario_key'], item['profile_key'])
        if coordinate in frozen_by_coordinate:
            return {'status': 'not_ready', 'execution': None}
        frozen_by_coordinate[coordinate] = item

    summary_by_coordinate = {}
    for row in summary['cases']:
        coordinate = (row['spec_key'], row['scenario_key'], row['profile_key'])
        if coordinate in summary_by_coordinate:
            return {'status': 'not_ready', 'execution': None}
        summary_by_coordinate[coordinate] = row
    if set(frozen_by_coordinate) != set(summary_by_coordinate):
        return {'status': 'not_ready', 'execution': None}

    effect_validations = _equipment_effect_validations({
        (row['task_id'], run['key']) for row in summary['cases'] for run in row['runs']
        if candidate_metadata[run['key']]['params'].get('effect_baseline_key')
    })
    effect_validations.update(_equipment_effect_validations({
        (row['task_id'], candidate_metadata[run['key']]['params']['effect_baseline_key'])
        for row in summary['cases'] for run in row['runs']
        if candidate_metadata[run['key']]['params'].get('effect_baseline_key')
    }))
    embellishment_display = _embellishment_result_display(list(candidate_metadata.values()))
    public_cases = []
    seal_rows = []
    noise_coordinates = []
    for row in summary['cases']:
        coordinate = (row['spec_key'], row['scenario_key'], row['profile_key'])
        frozen = frozen_by_coordinate[coordinate]
        run_keys = [run['key'] for run in row['runs']]
        if (row['status'] != SimcBenchmarkExecution.STATUS_SUCCESS
                or frozen['candidate_keys'] != run_keys):
            return {'status': 'not_ready', 'execution': None}
        candidates = []
        for run in row['runs']:
            candidate = candidate_metadata[run['key']]
            display = display_metadata.get(run['key'])
            display = display if isinstance(display, dict) else {}
            seal_rows.append({
                'spec_key': row['spec_key'], 'scenario_key': row['scenario_key'],
                'profile_key': row['profile_key'],
                'spec_label': row['labels']['spec'],
                'scenario_label': row['labels']['scenario'],
                'profile_label': row['labels']['profile'],
                'status': row['status'], 'candidate_key': run['key'],
                'dps': run['dps'],
            })
            if candidate['params'].get('equipment_effect_control'):
                continue
            candidate_row = {
                'key': run['key'],
                'label': (embellishment_display.get(run['key']) or {}).get('label') or str(display.get('label') or candidate['label']),
                'type': candidate['candidate_type'],
                'icon_url': str(display.get('icon_url') or candidate['icon_url']),
                'source_label': candidate['source_label'],
                'status': run['status'], 'dps': run['dps'],
            }
            _apply_conditional_result_display(candidate_row, candidate['params'])
            baseline_key = candidate['params'].get('effect_baseline_key')
            if baseline_key:
                control = next((item for item in row['runs'] if item['key'] == baseline_key), None)
                if control is None:
                    continue
                baseline_dps = float(control['dps'])
                gain = float(run['dps']) - baseline_dps
                candidate_row.update({
                    'baseline_key': baseline_key, 'baseline_dps': baseline_dps,
                    'gain_dps': gain, 'gain_percent': gain / baseline_dps * 100 if baseline_dps > 0 else None,
                    'comparison_mode': 'equipment_effect',
                })
                candidate_row['effect_validation'] = _paired_effect_validation(
                    effect_validations[(row['task_id'], run['key'])],
                    effect_validations[(row['task_id'], candidate['params']['effect_baseline_key'])],
                )
                if candidate_row['effect_validation'].get('status') == 'valid':
                    candidate_row['effect_delta_percent'] = _display_equipment_effect_gain(candidate_row['gain_percent'])
                elif candidate_row.get('comparison_kind') == 'conditional_increment':
                    candidate_row['gain_dps'] = candidate_row['gain_percent'] = None
            frozen_candidate = {'candidate_type': candidate['candidate_type'],
                                'candidate_params': candidate['params']}
            item_id = _candidate_item_id(frozen_candidate)
            item_level = _candidate_item_level(frozen_candidate)
            if item_id is not None and item_level is not None:
                candidate_row['item_id'] = item_id
                candidate_row['item_variant_key'] = _candidate_item_variant_key(frozen_candidate)
            if item_level is not None:
                candidate_row['item_level'] = item_level
            swaps = candidate['params'].get('gear_swaps')
            if swaps:
                candidate_row['equipment_items'] = deepcopy(swaps)
                candidate_row['equipment_group_key'] = _candidate_item_variant_key(frozen_candidate)
                candidate_row['item_level'] = item_level
            effect = str((embellishment_display.get(run['key']) or {}).get('tooltip')
                         or display.get('effect') or candidate.get('effect') or '')
            if effect:
                candidate_row['effect'] = effect
            candidates.append(candidate_row)
        noise_coordinates.append((candidates, {
            run['key']: (row['task_id'], run['dps']) for run in row['runs']
        }))
        public_cases.append({
            'coordinates': {
                'spec_key': row['spec_key'], 'scenario_key': row['scenario_key'],
                'profile_key': row['profile_key'],
            },
            'labels': {
                'spec': spec_labels[coordinate[0]],
                'scenario': scenario_labels[coordinate[1]],
                'profile': profile_labels[coordinate[2]],
            },
            'status': row['status'],
            'candidates': candidates,
        })
    if _result_seal(seal_rows, execution.completed_at) != execution.result_hash:
        return {'status': 'not_ready', 'execution': None}
    # This aggregate-only public path has no frozen code: clean names only.
    public_titles = _project_profile_labels(
        [row['labels']['profile'] for row in public_cases], [{} for _ in public_cases],
    )
    for row, title in zip(public_cases, public_titles):
        row['labels']['profile'] = title
    for candidates, sources in noise_coordinates:
        _apply_candidate_noise_display(candidates, sources)
    return {
        'status': 'ready',
        'panel': {
            'slug': panel_snapshot['slug'], 'name': panel_snapshot['name'],
            'description': panel_snapshot['description'],
        },
        'execution': {
            'status': summary['status'],
            'completed_at': summary['completed_at'],
            'total_cases': summary['total_cases'], 'total_runs': summary['total_runs'],
            'success': summary['success'], 'partial': summary['partial'],
            'failed': summary['failed'], 'cancelled': summary['cancelled'],
            'cases': public_cases,
        },
    }

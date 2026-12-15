from copy import deepcopy
import json
from pathlib import Path
import re

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import F, Q

from botend.models import (
    SimcBenchmarkCandidate, SimcBenchmarkExecution, SimcBenchmarkPanel, SimulationRun,
    SimcBenchmarkProfile, WowItemSnapshot,
)
from botend.services.simc_benchmark_config import benchmark_item_displays, has_chinese_label, has_tooltip_detail
from botend.services.simc_benchmark_execution import _candidate_bonus_ids, _candidate_display_tooltip


SPECIAL_BONUS_LABELS = {
    250462: {606: '暴击', 604: '急速', 605: '精通', 607: '全能'},
    248583: {13183: '暴击', 13184: '急速', 13185: '精通', 13186: '全能'},
}


def _best_tooltip(description_zh, description):
    """Keep public Benchmark descriptions Chinese whenever the item snapshot has one."""
    return str(description_zh or '').strip() or str(description or '').strip()



def _item_id(candidate_params):
    if not isinstance(candidate_params, dict):
        return None
    swap = candidate_params.get('gear_swap')
    if not isinstance(swap, dict):
        return None
    value = swap.get('item_id')
    return value if isinstance(value, int) and value > 0 else None


def _item_level(candidate_params):
    if not isinstance(candidate_params, dict):
        return None
    swap = candidate_params.get('gear_swap')
    if not isinstance(swap, dict):
        return None
    for field in ('item_level', 'ilevel'):
        value = swap.get(field)
        if isinstance(value, int) and value > 0:
            return value
    raw_value = swap.get('raw_value')
    if not isinstance(raw_value, str):
        return None
    match = re.search(r'(?:^|,)\s*ilevel\s*=\s*(\d+)(?:\s*,|$)', raw_value, re.IGNORECASE)
    if not match:
        return None
    value = int(match.group(1))
    return value if value > 0 else None


def _load_candidate_tooltips(path_value, allow_unresolved=False):
    if not path_value:
        return None
    path = Path(path_value).expanduser()
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CommandError(f'无法读取候选级 tooltip 数据：{path}: {exc}') from exc
    schema_version = payload.get('schema_version') if isinstance(payload, dict) else None
    if schema_version not in (1, 2):
        raise CommandError('候选级 tooltip 数据必须是 schema_version=1 或 2 的 JSON 对象。')
    source = payload.get('source')
    rows = payload.get('tooltips')
    if not isinstance(source, dict) or not isinstance(rows, list):
        raise CommandError('候选级 tooltip 数据缺少 source 或 tooltips。')
    required_source = ('wago_build', 'wago_locale', 'simc_build', 'simc_revision')
    if any(not str(source.get(field) or '').strip() for field in required_source):
        raise CommandError('候选级 tooltip 数据的来源元数据不完整。')
    tooltips = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise CommandError(f'候选级 tooltip 第 {index + 1} 行不是对象。')
        item_id = row.get('item_id')
        item_level = row.get('item_level')
        description = str(row.get('description_zh') or '').strip()
        spell_ids = row.get('spell_ids')
        unresolved_tokens = row.get('unresolved_tokens', [])
        if (
            not isinstance(item_id, int) or item_id <= 0
            or not isinstance(item_level, int) or item_level <= 0
            or not description
            or not isinstance(spell_ids, list)
            or any(not isinstance(spell_id, int) or spell_id <= 0 for spell_id in spell_ids)
            or not isinstance(unresolved_tokens, list)
            or any(not isinstance(token, str) or not token for token in unresolved_tokens)
        ):
            raise CommandError(f'候选级 tooltip 第 {index + 1} 行字段无效。')
        if unresolved_tokens and not allow_unresolved:
            raise CommandError(
                f'候选级 tooltip 第 {index + 1} 行包含 unresolved token；'
                '确认发布原始模板语法时请使用 --allow-unresolved-tooltips。'
            )
        key = (item_id, item_level)
        if key in tooltips:
            raise CommandError(f'候选级 tooltip 存在重复键：item={item_id}, ilevel={item_level}。')
        if schema_version == 1:
            tooltips[key] = {'effect': description}
            continue
        name_zh = str(row.get('name_zh') or '').strip()
        icon_url = str(row.get('icon_url') or '').strip()
        stats = row.get('stats')
        effects = row.get('effects')
        if (
            not name_zh or not icon_url.startswith('/static/wow_icons/small/')
            or not isinstance(stats, list) or not isinstance(effects, list)
            or any(not isinstance(stat, dict) or not str(stat.get('text') or '').strip() for stat in stats)
            or any(not isinstance(effect, str) or not effect.strip() for effect in effects)
        ):
            raise CommandError(f'候选级 tooltip 第 {index + 1} 行 schema v2 展示字段无效。')
        tooltips[key] = {
            'label': name_zh,
            'icon_url': icon_url,
            'effect': '\n'.join([
                *(str(stat['text']).strip() for stat in stats),
                *(effect.strip() for effect in effects),
            ]),
        }
    return tooltips


def _bonus_id(swap):
    value = swap.get('bonus_id')
    if isinstance(value, int) and value > 0:
        return value
    raw_value = swap.get('raw_value')
    if not isinstance(raw_value, str):
        return None
    for assignment in raw_value.split(','):
        key, separator, raw_bonus_id = assignment.partition('=')
        if key.strip() != 'bonus_id' or not separator:
            continue
        raw_bonus_id = raw_bonus_id.strip()
        return int(raw_bonus_id) if raw_bonus_id.isdigit() and int(raw_bonus_id) > 0 else None
    return None


def _bonus_label(candidate_params):
    if not isinstance(candidate_params, dict):
        return ''
    swap = candidate_params.get('gear_swap')
    if not isinstance(swap, dict):
        return ''
    item_id = swap.get('item_id')
    if not isinstance(item_id, int) or item_id <= 0:
        return ''
    bonus_id = _bonus_id(swap)
    if bonus_id is None:
        return ''
    return SPECIAL_BONUS_LABELS.get(item_id, {}).get(bonus_id, '')


def _display_metadata(items, candidate_params, candidate_tooltips=None):
    item_id = _item_id(candidate_params)
    item = items.get(item_id)
    label = ''
    icon_url = ''
    if item is not None:
        label = str(item.name_zh or item.name or '').strip()
        variant = _bonus_label(candidate_params)
        if label and variant:
            label = f'{label} · {variant}'
        icon_name = str(item.icon or '').strip().split('?', 1)[0].rsplit('/', 1)[-1]
        while icon_name.rsplit('.', 1)[-1].lower() in {'jpg', 'jpeg', 'png', 'gif', 'webp'}:
            icon_name = icon_name.rsplit('.', 1)[0]
        icon_url = f'/static/wow_icons/small/{icon_name}.jpg' if icon_name else ''
    frozen = candidate_tooltips.get((item_id, _item_level(candidate_params))) if candidate_tooltips else None
    if isinstance(frozen, dict):
        label = str(frozen.get('label') or label).strip()
        icon_url = str(frozen.get('icon_url') or icon_url).strip()
        effect = str(frozen.get('effect') or '').strip()
    elif candidate_tooltips is None:
        effect = _best_tooltip(item.description_zh, item.description) if item is not None else ''
    else:
        effect = ''
    return label, effect, icon_url


def _ptr_display_resolver(items, candidates, executions, runs, candidate_tooltips):
    profiles = SimcBenchmarkProfile.objects.filter(panel_spec__is_enabled=True, is_enabled=True)
    branches = set(profiles.values_list('panel_spec__panel_id', 'profile__use_ptr'))

    def identity(panel_id, params):
        item_id = _item_id(params)
        if not item_id:
            return None
        swap = params['gear_swap']
        ptr = (swap.get('item_identity') or {}).get('is_ptr', swap.get('is_ptr'))
        if ptr is None:
            ptr = (panel_id, True) in branches and (panel_id, False) not in branches
        if ptr is True:
            return item_id, _item_level(params), tuple(_candidate_bonus_ids({'candidate_params': params}))

    keys = {identity(row.panel_id, row.params) for row in candidates}
    keys.update(identity(row.benchmark_panel_id, row.candidate_params) for row in runs)
    for execution in executions:
        if isinstance(execution.config_snapshot, dict):
            keys.update(identity(execution.panel_id, row.get('params'))
                        for row in execution.config_snapshot.get('candidates') or [] if isinstance(row, dict))
    keys.discard(None)
    requests = [dict(item_id=sid, item_level=level, bonus_ids=bonuses, is_ptr=True)
                for sid, level, bonuses in keys]
    displays = dict(zip(keys, benchmark_item_displays(requests), strict=True))

    def resolve(panel_id, params, current):
        key = identity(panel_id, params)
        if not key or candidate_tooltips is not None:
            return _display_metadata(items, params, candidate_tooltips)
        row = displays[key]
        name = row.get('display_name') or ''
        if name.startswith('#') or (not has_chinese_label(name) and has_chinese_label(current.get('label'))):
            name = ''
        if name and (variant := _bonus_label(params)):
            name += f' · {variant}'
        if name and key[1]:
            name += f' · {key[1]}'
        effect = _candidate_display_tooltip(row, current) if has_tooltip_detail(row) else ''
        return name, effect, row.get('icon_url')

    return resolve


def _execution_candidate_metadata(execution, resolve):
    snapshot = execution.config_snapshot
    if not isinstance(snapshot, dict):
        return {}
    definitions = snapshot.get('candidates')
    if not isinstance(definitions, list):
        return {}
    metadata = {}
    for candidate in definitions:
        if not isinstance(candidate, dict):
            continue
        key = candidate.get('key')
        params = candidate.get('params')
        if not isinstance(key, str) or not key or not isinstance(params, dict):
            continue
        label, effect, icon_url = resolve(execution.panel_id, params, execution.display_metadata.get(key) or candidate)
        if label or effect or icon_url:
            metadata[key] = {
                **({'label': label} if label else {}),
                **({'effect': effect} if effect else {}),
                **({'icon_url': icon_url} if icon_url else {}),
            }
    return metadata


class Command(BaseCommand):
    help = (
        'Backfill local Chinese item labels and icon URLs into existing Benchmark '
        'candidate and Run display snapshots without creating or rerunning work.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument(
            '--batch-size', type=int, default=500,
            help='每条 bulk update 的最大行数；大 JSON 快照在空间受限环境可调小。',
        )
        parser.add_argument('--panel-slug', default='', help='仅回填指定 Benchmark Panel')
        parser.add_argument(
            '--tooltip-data', default='',
            help='候选级 item_id + ilevel 中文 tooltip 固定 JSON；未精确命中时保留现有 effect',
        )
        parser.add_argument(
            '--allow-unresolved-tooltips', action='store_true',
            help='允许回填含 unresolved token 的 tooltip 原始模板语法',
        )

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        batch_size = options['batch_size']
        if batch_size <= 0:
            raise CommandError('--batch-size 必须为正整数。')
        panel_slug = str(options.get('panel_slug') or '').strip()
        candidate_tooltips = _load_candidate_tooltips(
            options.get('tooltip_data'),
            allow_unresolved=options.get('allow_unresolved_tooltips', False),
        )
        candidate_query = SimcBenchmarkCandidate.objects
        execution_query = SimcBenchmarkExecution.objects
        run_query = SimulationRun.objects
        if panel_slug:
            panel = SimcBenchmarkPanel.objects.get(slug=panel_slug)
            candidate_query = candidate_query.filter(panel=panel)
            execution_query = execution_query.filter(panel=panel)
            run_query = run_query.filter(task__benchmark_case__execution__panel=panel)
        candidates = list(candidate_query.only(
            'id', 'panel_id', 'key', 'label', 'icon_url', 'effect', 'params',
        ).order_by('id'))
        executions = list(execution_query.only(
            'id', 'panel_id', 'config_snapshot', 'display_metadata',
        ).order_by('id'))
        candidate_keys = {candidate.key for candidate in candidates}
        runs = list(run_query.filter(
            Q(task__benchmark_case__isnull=False) | Q(candidate_key__in=candidate_keys),
        ).annotate(benchmark_panel_id=F('task__benchmark_case__execution__panel_id')).only(
            'id', 'candidate_label', 'candidate_params', 'display_metadata').order_by('id'))
        item_ids = {
            item_id for item_id in (
                *(_item_id(candidate.params) for candidate in candidates),
                *(_item_id(candidate.get('params')) for execution in executions
                  if isinstance(execution.config_snapshot, dict)
                  for candidate in (execution.config_snapshot.get('candidates') or [])
                  if isinstance(candidate, dict)),
                *(_item_id(run.candidate_params) for run in runs),
            ) if item_id is not None
        }
        items = {
            item.item_id: item for item in WowItemSnapshot.objects.filter(
                item_id__in=item_ids,
            ).only('item_id', 'name_zh', 'name', 'description_zh', 'description', 'icon')
        }

        resolve = _ptr_display_resolver(items, candidates, executions, runs, candidate_tooltips)
        candidate_updates = []
        for candidate in candidates:
            label, effect, icon_url = resolve(candidate.panel_id, candidate.params,
                                              {'label': candidate.label, 'effect': candidate.effect})
            if not label and not effect and not icon_url:
                continue
            changed = False
            if label and candidate.label != label:
                candidate.label = label
                changed = True
            if icon_url and candidate.icon_url != icon_url:
                candidate.icon_url = icon_url
                changed = True
            if effect and candidate.effect != effect:
                candidate.effect = effect
                changed = True
            if changed:
                candidate_updates.append(candidate)

        run_updates = []
        for run in runs:
            label, effect, icon_url = resolve(run.benchmark_panel_id, run.candidate_params,
                                              dict(run.display_metadata, label=run.candidate_label))
            if not label and not effect and not icon_url:
                continue
            changed = False
            if label and run.candidate_label != label:
                run.candidate_label = label
                changed = True
            if icon_url and run.display_metadata.get('icon_url') != icon_url:
                metadata = deepcopy(run.display_metadata)
                metadata['icon_url'] = icon_url
                run.display_metadata = metadata
                changed = True
            if effect and run.display_metadata.get('effect') != effect:
                metadata = deepcopy(run.display_metadata)
                metadata['effect'] = effect
                run.display_metadata = metadata
                changed = True
            if changed:
                run_updates.append(run)

        execution_updates = []
        for execution in executions:
            desired = _execution_candidate_metadata(execution, resolve)
            if not desired:
                continue
            metadata = deepcopy(execution.display_metadata)
            changed = False
            for key, values in desired.items():
                current = metadata.get(key)
                current = current if isinstance(current, dict) else {}
                merged = {**current}
                for field, value in values.items():
                    if merged.get(field) != value:
                        merged[field] = value
                        changed = True
                metadata[key] = merged
            if changed:
                execution.display_metadata = metadata
                execution_updates.append(execution)

        if not dry_run:
            with transaction.atomic():
                if candidate_updates:
                    SimcBenchmarkCandidate.objects.bulk_update(
                        candidate_updates, ['label', 'icon_url', 'effect'], batch_size=batch_size,
                    )
                if run_updates:
                    SimulationRun.objects.bulk_update(
                        run_updates, ['candidate_label', 'display_metadata'], batch_size=batch_size,
                    )
                if execution_updates:
                    SimcBenchmarkExecution.objects.bulk_update(
                        execution_updates, ['display_metadata'], batch_size=batch_size,
                    )
                # The selected result projection reads current candidate display
                # fields; bulk_update bypasses their post_save invalidation signal.
                # The service queues only on commit, including any outer transaction.
                if candidate_updates:
                    from botend.services.simc_benchmark_result_snapshot import invalidate_result_snapshot
                    for panel_id in sorted({candidate.panel_id for candidate in candidate_updates}):
                        invalidate_result_snapshot(panel_id)

        action = 'would update' if dry_run else 'updated'
        self.stdout.write(self.style.SUCCESS(
            f'{action} {len(candidate_updates)} candidates, {len(run_updates)} runs, and '
            f'{len(execution_updates)} executions '
            f'from {len(items)} local item snapshots.'
        ))

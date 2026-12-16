"""WCL 采集、部分发布和续采；同一榜单的纯配额等待不重复发布。

控制状态只保存引用。锁顺序为任务、租约、赛季、周期；网络和聚合计算在事务外执行，
榜单替换与最终文件发布仍验证周期所有权，发布失败时优先恢复发布。
"""
from botend.constants.wow import spec_ranking_metric
import json
import logging
from contextlib import contextmanager
from copy import copy
from datetime import datetime, timedelta, timezone as dt_timezone
from hashlib import sha256
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from botend.models import (MonitorTask, MonitorTaskLease, SeasonMeta,
                           SpecDungeonRanking, SpecRaidRanking, WclCollectionCycle)

LOCAL_TZ = ZoneInfo('Asia/Shanghai')
RETRY_DELAY = timedelta(minutes=5)
COLLECTING = ('rankings', 'combatants')
PUBLISHING = ('ready', 'aggregating')
NO_OVERRIDE = object()
PUBLISHED_RANKING_COVERAGE = '_published_ranking_coverage'
logger = logging.getLogger(__name__)


class CycleOwnershipLost(RuntimeError):
    pass


def ranking_slot(now=None):
    now = (now or timezone.now()).astimezone(LOCAL_TZ)
    slot = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return slot if slot <= now else slot - timedelta(days=1)


def active_cycle(season_id, *, lock=False, only_fields=None):
    rows = WclCollectionCycle.objects.filter(season_id=season_id).exclude(phase='published')
    if only_fields is not None:
        rows = rows.only(*only_fields)
    if lock:
        rows = rows.select_for_update()
    return rows.order_by('slot', 'pk').first()


@contextmanager
def task_lease_guard(task):
    """Validate a real scheduler lease before taking any downstream lock."""
    with transaction.atomic():
        owner = getattr(task, '_monitor_task_lease_owner', None)
        if owner:
            MonitorTask.objects.select_for_update().get(pk=task.pk)
            if not MonitorTaskLease.objects.select_for_update().filter(
                    task_id=task.pk, owner=owner, expires_at__gt=timezone.now()).exists():
                raise CycleOwnershipLost('monitor task lease lost')
        yield


@contextmanager
def fenced_cycle(cycle, *, phases):
    with transaction.atomic():
        current = WclCollectionCycle.objects.select_for_update().get(pk=cycle.pk)
        if current.owner != cycle.owner or current.phase not in phases:
            raise CycleOwnershipLost(f'cycle {cycle.pk} owner/phase changed')
        yield current


def _save(current, cycle, **updates):
    for key, value in updates.items():
        setattr(current, key, value)
        setattr(cycle, key, value)
    current.save(update_fields=list(updates))


def with_publication_state(current, counts):
    """Attempt counters/checkpoints cannot replace evidence of publication."""
    counts = dict(counts)
    counts.pop(PUBLISHED_RANKING_COVERAGE, None)
    prior_counts = current.counts or {}
    if PUBLISHED_RANKING_COVERAGE in prior_counts:
        counts[PUBLISHED_RANKING_COVERAGE] = prior_counts[PUBLISHED_RANKING_COVERAGE]
    return counts


def _retire_previous_partial(cycle, now):
    """已发布的旧日批次不阻塞新榜单；新批次继续复用其已采事实。"""
    if (cycle and cycle.published_at and cycle.phase in COLLECTING
            and cycle.slot < ranking_slot(now)):
        cycle.phase, cycle.next_retry_at = 'published', None
        cycle.save(update_fields=['phase', 'next_retry_at'])
        return None
    return cycle


def begin_collection(season, task=None, *, now=None):
    now = now or timezone.now()
    owner = getattr(task, '_wcl_cycle_owner', None) or uuid4().hex
    with task_lease_guard(task):
        SeasonMeta.objects.select_for_update().get(pk=season.pk)
        cycle = _retire_previous_partial(active_cycle(season.pk, lock=True), now)
        if cycle:
            if cycle.phase not in COLLECTING or (cycle.next_retry_at and cycle.next_retry_at > now):
                return None
            cycle.owner = owner
            cycle.last_attempt_at = now
            cycle.next_retry_at = None
            cycle.error = ''
            cycle.save(update_fields=['owner', 'last_attempt_at', 'next_retry_at', 'error'])
            return cycle
        slot = ranking_slot(now)
        # Legacy 03:00 cycles already represent this local day; never duplicate
        # them just because the configured slot moved to midnight.
        if WclCollectionCycle.objects.filter(
                season=season, slot__gte=slot, slot__lt=slot + timedelta(days=1)).exists():
            return None
        cycle, created = WclCollectionCycle.objects.get_or_create(
            season=season, slot=slot,
            defaults={'owner': owner, 'started_at': now, 'last_attempt_at': now})
        return cycle if created else None


def checkpoint_scope(cycle, scope):
    """Call inside the SAME transaction as the fenced ranking replacement."""
    with fenced_cycle(cycle, phases=('rankings',)) as current:
        scopes = list(current.completed_scopes)
        if scope not in scopes:
            scopes.append(scope)
        _save(current, cycle, completed_scopes=scopes)


def defer_cycle(cycle, error, retry_at=None, *, counts=None):
    now = timezone.now()
    retry_at = _retry_deadline(retry_at, now=now)
    with fenced_cycle(cycle, phases=COLLECTING + ('aggregating',)) as current:
        updates = dict(next_retry_at=retry_at, error=str(error), last_attempt_at=now)
        if counts is not None:
            updates['counts'] = with_publication_state(current, counts)
        _save(current, cycle, **updates)


def freeze_samples(cycle, season, identities, *, allow_partial=False, retry_at=None):
    """冻结轻量榜单入选记录，后续只补这些日志的详情。"""
    from botend.services.spec_stats_service import _select_dungeon_sample_records
    expected = {f'dungeon:{enc["id"]}' for enc in season.mplus_encounters or []}
    expected.update(f'raid:{difficulty}:{enc["id"]}'
                    for difficulty in (5, 4) for enc in season.raid_encounters or [])
    with fenced_cycle(cycle, phases=('rankings',)) as current:
        if not allow_partial and not expected.issubset(current.completed_scopes):
            raise ValueError('cannot freeze unfinished ranking scopes')
        previous_pending = set((current.counts or {}).get('_ranking_pending', []))
        selected = {}
        for class_name, spec_name in identities:
            scopes = {}
            for enc in season.mplus_encounters or []:
                previous = current.selected_samples.get(f'{class_name}/{spec_name}', {})
                if str(enc['id']) in previous and f'dungeon:{enc["id"]}' not in previous_pending:
                    scopes[str(enc['id'])] = previous[str(enc['id'])]
                    continue
                rows = SpecDungeonRanking.objects.filter(season_id=season.pk,
                    dungeon_id=enc['id'], class_name=class_name, spec_name=spec_name, metric=spec_ranking_metric(class_name, spec_name))
                scopes[str(enc['id'])] = [row['id'] for row in _select_dungeon_sample_records(
                    rows, max_samples=100, hydrate_fields=('id',))]
            selected[f'{class_name}/{spec_name}'] = scopes
            from botend.services.raid_aggregation import select_raid_records
            raid_scopes = {}
            previous = current.selected_samples.get(f'raid:{class_name}/{spec_name}', {})
            for difficulty in (5, 4):
                for enc in season.raid_encounters or []:
                    key = f'{difficulty}:{enc["id"]}'
                    if key in previous and f'raid:{key}' not in previous_pending:
                        raid_scopes[key] = previous[key]
                    else:
                        raid_scopes[key] = [row['id'] for row in select_raid_records(
                            season.pk, enc['id'], class_name, spec_name, difficulty, hydrate_fields=('id',))]
            selected[f'raid:{class_name}/{spec_name}'] = raid_scopes

        counts = dict(current.counts or {})
        counts.pop('_ranking_pending', None)
        counts.pop('_ranking_retry_at', None)
        missing = sorted(expected - set(current.completed_scopes))
        if missing:
            counts['_ranking_pending'] = missing
            counts['_ranking_retry_at'] = _retry_deadline(retry_at).isoformat()
        _save(current, cycle, selected_samples=selected, counts=counts,
              phase='combatants', next_retry_at=None, error='')


def frozen_season(cycle, season):
    """Project this cycle's scope references onto metadata without mutating it.

    Season discovery may add/remove encounters while a frozen cycle waits.
    Removed labels come from central ranking facts, never invented names.
    """
    projected = copy(season)
    dungeon_ids = dict.fromkeys(int(key) for name, scopes in cycle.selected_samples.items()
                                if not name.startswith('raid:') for key in scopes)
    # 以冻结范围排序，避免补齐顺序改变榜单顺序并使无关发布缓存失效。
    raid_ids = dict.fromkeys(int(scope.split(':')[1]) for name, scopes in cycle.selected_samples.items()
                            if name.startswith('raid:') for scope in scopes)
    for scope in cycle.completed_scopes:
        if scope.startswith('raid:'):
            raid_ids.setdefault(int(scope.split(':')[2]), None)
    current_dungeons = {int(enc['id']): enc for enc in season.mplus_encounters or []}
    current_bosses = {int(enc['id']): enc for enc in season.raid_encounters or []}
    dungeon_names = {}
    for enc_id, name in SpecDungeonRanking.objects.filter(
            season_id=season.pk, dungeon_id__in=set(dungeon_ids) - current_dungeons.keys()
    ).exclude(dungeon_name='').order_by('dungeon_id', 'dungeon_name').values_list(
            'dungeon_id', 'dungeon_name').distinct():
        dungeon_names.setdefault(enc_id, name)
    boss_facts = {}
    for row in SpecRaidRanking.objects.filter(
            season_id=season.pk, boss_id__in=raid_ids
    ).order_by('boss_id', 'boss_name').values(
            'boss_id', 'boss_name', 'raid_zone_id', 'raid_zone_name').distinct():
        boss_facts.setdefault(row['boss_id'], row)
    projected.mplus_encounters = [dict(current_dungeons[enc_id]) if enc_id in current_dungeons else
        {'id': enc_id, 'name': dungeon_names.get(enc_id) or str(enc_id)} for enc_id in dungeon_ids]
    projected.raid_encounters = [dict(current_bosses[enc_id]) if enc_id in current_bosses else
        {'id': enc_id, 'name': boss_facts.get(enc_id, {}).get('boss_name') or str(enc_id)}
        for enc_id in raid_ids]
    projected.raid_zones = []
    assigned = set()
    for zone in season.raid_zones or []:
        encounters = [dict(enc) for enc in zone.get('encounters', []) if int(enc['id']) in raid_ids]
        if encounters:
            projected.raid_zones.append({**zone, 'encounters': encounters})
            assigned.update(int(enc['id']) for enc in encounters)
    for enc in projected.raid_encounters:
        if enc['id'] in assigned:
            continue
        fact = boss_facts.get(enc['id'], {})
        zone_id, zone_name = fact.get('raid_zone_id'), fact.get('raid_zone_name') or ''
        zone = next((zone for zone in projected.raid_zones if zone.get('id') == zone_id), None)
        if zone is None:
            zone = {'id': zone_id, 'name': zone_name, 'encounters': []}
            projected.raid_zones.append(zone)
        zone['encounters'].append(enc)
    return projected


def frozen_combatant_records(cycle, *, references=None):
    records = []
    for raid, model in ((False, SpecDungeonRanking), (True, SpecRaidRanking)):
        ids = {pk for name, scopes in cycle.selected_samples.items()
               if name.startswith('raid:') == raid for rows in scopes.values() for pk in rows}
        prefix = 'r' if raid else 'd'
        if references is not None:
            ids = {pk for pk in ids if f'{prefix}:{pk}' in references}
        selected = list(model.objects.filter(season_id=cycle.season_id, pk__in=ids).values(
            'id', 'report_code', 'fight_id', 'character_name', 'realm', 'region', 'class_name', 'spec_name'))
        if len(selected) != len(ids):
            raise ValueError('冻结的日志样本引用已丢失')
        for row in selected:
            row['_cycle_ref'] = f'{prefix}:{row["id"]}'
        records.extend(selected)
    return records


def collection_incomplete(counts):
    return bool(counts.get('failed', 0) or counts.get('pending', 0) or counts.get('_ranking_pending'))


def _parse_retry_at(value):
    if isinstance(value, str):
        try:
            value = parse_datetime(value)
        except ValueError:
            return None
    return value if isinstance(value, datetime) else None


def _retry_deadline(value, *, now=None):
    now = now or timezone.now()
    value = _parse_retry_at(value)
    if value is not None and timezone.is_naive(value):
        value = timezone.make_aware(value, LOCAL_TZ)
    # Invalid/past retry hints must not create a hot scheduler loop.
    return value if value and value > now else now + RETRY_DELAY


def _ranking_coverage(cycle, published_at):
    if not cycle.collected_at or not published_at or cycle.counts.get('_ranking_pending'):
        return None
    completed = set(cycle.completed_scopes)
    expected = {f'{"raid" if name.startswith("raid:") else "dungeon"}:{scope}'
                for name, scopes in cycle.selected_samples.items() for scope in scopes}
    if not expected or not expected.issubset(completed):
        return None
    identity = [1, cycle.pk, cycle.season_id, sorted(completed), cycle.selected_samples,
                cycle.collected_at.astimezone(dt_timezone.utc).isoformat(),
                published_at.astimezone(dt_timezone.utc).isoformat()]
    return sha256(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def finish_collection(cycle, counts):
    """Keep the last publication across proven budget-only waits."""
    with fenced_cycle(cycle, phases=('combatants',)) as current:
        now = timezone.now()
        counts = with_publication_state(current, counts)
        counts.pop('_collection_retry_at', None)
        retry_at = _parse_retry_at(counts.get('retry_at'))
        coverage = counts.get(PUBLISHED_RANKING_COVERAGE)
        # retry_reason is the collector's attempt-wide classification, not a
        # single worker's last error or an inference from retry_at alone.
        if (counts.get('pending', 0) > 0 and counts.get('failed') == 0
                and not counts.get('_ranking_pending') and counts.get('retry_reason') == 'budget_wait'
                and retry_at and timezone.is_aware(retry_at) and retry_at > now
                and coverage and coverage == _ranking_coverage(current, current.published_at)):
            # Progress and backoff advance; the public timestamps do not.
            _save(current, cycle, counts=counts, next_retry_at=retry_at, last_attempt_at=now, error='')
            logger.info('WCL retained partial publication: cycle=%s pending=%s retry_at=%s',
                        current.pk, counts['pending'], retry_at.isoformat())
            return True
        deadlines = []
        if counts.get('failed', 0) or counts.get('pending', 0):
            deadlines.append(_retry_deadline(retry_at, now=now))
        if counts.get('_ranking_pending'):
            deadlines.append(_retry_deadline(counts.get('_ranking_retry_at'), now=now))
        if deadlines:
            counts['_collection_retry_at'] = min(deadlines).isoformat()
        _save(current, cycle, phase='ready', counts=counts, collected_at=now,
              next_retry_at=None, error='')
    return True


def begin_aggregation(season, task=None, *, now=None, replay_published=False):
    now = now or timezone.now()
    with task_lease_guard(task):
        SeasonMeta.objects.select_for_update().get(pk=season.pk)
        cycle = active_cycle(season.pk, lock=True)
        if cycle is not None and replay_published:
            return None
        refresh_projection = False
        if cycle is None:
            published = WclCollectionCycle.objects.select_for_update().filter(
                season=season, phase='published').order_by('-slot').first()
            if published and not replay_published:
                refresh_projection = _metadata_projection_due(published)
            if replay_published or refresh_projection:
                cycle = published
        allowed = PUBLISHING + (('published',) if replay_published or refresh_projection else ())
        if cycle is None or cycle.phase not in allowed or not cycle.collected_at:
            return None
        due = max(ranking_slot(cycle.slot), cycle.collected_at)
        if not replay_published and (due > now or (cycle.next_retry_at and cycle.next_retry_at > now)):
            return None
        cycle.owner = getattr(task, '_wcl_cycle_owner', None) or uuid4().hex
        cycle.phase = 'aggregating'
        cycle.last_attempt_at = now
        cycle.next_retry_at = None
        cycle.save(update_fields=['owner', 'phase', 'last_attempt_at', 'next_retry_at'])
        return cycle


def _metadata_projection_due(published):
    """中央装备/天赋发布后刷新普通投影；不依赖独立爆发统计。"""
    from botend.models import WowDataUpdateState
    if published.published_at and (published.counts or {}).get('statistics_contract') != 'wcl-log-v2':
        return True
    return bool(published.published_at and WowDataUpdateState.objects.filter(
        branch='retail', published_at__gt=published.last_attempt_at).exists())


def finish_publication(cycle, *, metadata_checked_at=None):
    with fenced_cycle(cycle, phases=('aggregating',)) as current:
        incomplete = collection_incomplete(current.counts or {})
        phase = ('rankings' if current.counts.get('_ranking_pending') else 'combatants') if incomplete else 'published'
        now = timezone.now()
        counts = dict(current.counts)
        counts.pop(PUBLISHED_RANKING_COVERAGE, None)
        fields = {'phase': phase, 'published_at': now,
                  'next_retry_at': _retry_deadline(counts.get('_collection_retry_at'), now=now) if incomplete else None,
                  'error': '', 'counts': counts}
        if metadata_checked_at is not None:
            # 手工只重建部分专精不能确认其他专精已消费本轮中央更新。
            fields['last_attempt_at'] = metadata_checked_at
        else:
            counts['statistics_contract'] = 'wcl-log-v2'
            if incomplete and (coverage := _ranking_coverage(current, now)):
                counts[PUBLISHED_RANKING_COVERAGE] = coverage
        _save(current, cycle, **fields)


@contextmanager
def legacy_publication(season):
    """Explicit migration compatibility only; never race the first new cycle."""
    with transaction.atomic():
        SeasonMeta.objects.select_for_update().get(pk=season.pk)
        if WclCollectionCycle.objects.filter(season=season).exists():
            raise CycleOwnershipLost('legacy publication cannot bypass a collection cycle')
        yield


def scheduled_cycle_due_at(task, now):
    """Only persisted tasks opt into DB state; simple due-time callers stay pure."""
    if not isinstance(task, MonitorTask) or task._state.adding or not task.pk:
        return NO_OVERRIDE
    if task.name not in ('SpecDetailRankingMonitor', 'SpecDetailAggregationMonitor'):
        return NO_OVERRIDE
    season = SeasonMeta.objects.filter(is_active=True).first()
    if not season:
        return NO_OVERRIDE
    cycle = active_cycle(season.pk)
    if task.name == 'SpecDetailRankingMonitor':
        if cycle:
            if cycle.phase not in COLLECTING:
                return None
            if cycle.published_at and cycle.slot < ranking_slot(now):
                return ranking_slot(now)
            due = cycle.next_retry_at or cycle.last_attempt_at
            return due if due <= now else None
        # Before the first durable claim, preserve the legacy daily-slot contract.
        if not WclCollectionCycle.objects.filter(season=season).exists():
            return NO_OVERRIDE
        slot = ranking_slot(now)
        # last_scan_time is a CLAIM, never completion evidence.
        return None if WclCollectionCycle.objects.filter(
            season=season, slot__gte=slot, slot__lt=slot + timedelta(days=1)).exists() else slot
    if cycle and cycle.phase in PUBLISHING:
        due = max(ranking_slot(cycle.slot),
                  cycle.collected_at or cycle.last_attempt_at,
                  cycle.next_retry_at or cycle.slot)
        if due <= now:
            return due
        return None
    if cycle is None:
        published = WclCollectionCycle.objects.filter(season=season, phase='published').order_by('-slot').first()
        if published and published.collected_at and _metadata_projection_due(published):
            # 中央资料发布不受当天已领取标记抑制；爆发缺失不触发普通聚合。
            due = max(ranking_slot(published.slot), published.collected_at)
            return due if due <= now else None
    # The independent leaderboard can run daily; WCL publication still requires ready.
    return NO_OVERRIDE


def fence_claimed_cycle(task, *, claim_time):
    """Called by scheduler under task->lease locks, before returning a claim.

    Persist the first ranking claim and change the cycle token immediately, not
    when the replacement worker starts, so crashes remain resumable and the
    previous worker cannot commit in that interval.
    """
    if task.name not in ('SpecDetailRankingMonitor', 'SpecDetailAggregationMonitor'):
        return
    season = SeasonMeta.objects.filter(is_active=True).first()
    if not season:
        return
    SeasonMeta.objects.select_for_update().get(pk=season.pk)
    cycle = active_cycle(season.pk, lock=True)
    if task.name == 'SpecDetailRankingMonitor':
        cycle = _retire_previous_partial(cycle, claim_time)
    phases = COLLECTING if task.name == 'SpecDetailRankingMonitor' else PUBLISHING
    task._wcl_cycle_owner = uuid4().hex
    if cycle is None and task.name == 'SpecDetailRankingMonitor':
        slot = ranking_slot(claim_time)
        if WclCollectionCycle.objects.filter(
                season=season, slot__gte=slot, slot__lt=slot + timedelta(days=1)).exists():
            return
        cycle, _ = WclCollectionCycle.objects.get_or_create(
            season=season, slot=slot,
            defaults={'owner': task._wcl_cycle_owner, 'started_at': claim_time,
                      'last_attempt_at': claim_time})
    if cycle and cycle.phase in phases:
        WclCollectionCycle.objects.filter(pk=cycle.pk).update(owner=task._wcl_cycle_owner)

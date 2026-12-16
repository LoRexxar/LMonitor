"""事务内发布客户端资料及按副本物化的查询数据。"""

import hashlib
import json
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path
from statistics import median

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from botend.models import PtrAtlasAsset, PtrAtlasAttempt, PtrAtlasBuild, PtrAtlasDungeon, PtrAtlasSample, PtrMplusFight
from botend.services.ptr_mplus_collector import PtrWclClient
from .client_data import build_sources, creature_data, map_data, spell_data
from .npc_control import control_groups, fetch_control
from .observations import BOSS_NPCS, MAPS, ZONE, collect_observations, duplicate_run, fight_evidence
from .wcl import SampleUnavailable, fetch_report

DAILY_FIGHTS = 4
PUBLIC_SAMPLE_LIMIT = 20
DEFAULT_BUILD = '12.2.0.71371'
ROLES = ('boss', 'summon', 'enemy', 'unknown')


def current_build():
    return PtrAtlasBuild.objects.filter(zone_id=ZONE).order_by('-released_at', '-version').first()


def asset_rows(images):
    for digest, content in images.items():
        yield PtrAtlasAsset(digest=digest, content=content, media_type='image/webp')


def lookup_ids(observations):
    units, spells = set(), set()
    for observation in observations:
        for unit in observation['units']:
            units.add(unit['id'])
            spells.update(map(int, unit['spells']))
    return units, spells


def first_activity(review):
    """同一场的所有实例只贡献一个最早活动时间，包含未归波记录。"""
    first = {}
    groups = [wave['units'] for wave in review.get('waves', [])] + [review.get('unassigned', [])]
    for group in groups:
        for entry in group:
            npc = entry['id']
            for actor in entry.get('actors', []):
                if len(actor) >= 3 and actor[2] is not None:
                    first[npc] = min(first.get(npc, actor[2]), actor[2])
    return first


def summarize(dungeon, samples):
    client_data = dungeon.client_data
    projection = {key: client_data[key] for key in ('id', 'name', 'icon', 'floors', 'bosses')}
    units, runs, controls = {}, [], []
    progress = defaultdict(list)
    used_spells = set()
    for sample in samples:
        run = len(runs)
        evidence = sample.evidence
        runs.append({key: evidence[key] for key in
                     ('code', 'fight', 'level', 'started_at', 'completion', 'log_build', 'duration_ms')})
        if evidence['duration_ms'] > 0:
            for npc, offset in first_activity(sample.observations.get('review', {})).items():
                progress[npc].append(offset / evidence['duration_ms'])
        runs[-1]['wave_count'] = len(sample.observations.get('review', {}).get('waves', []))
        runs[-1]['control_sampled'] = 'npc_control' in sample.observations
        controls.extend(dict(entry, run=run) for entry in control_groups(sample.observations))
        for record in sample.observations['units']:
            npc = record['id']
            label = client_data['names'].get(str(npc), {})
            unit = units.setdefault(npc, dict(id=npc, name=label.get('name') or record['original'],
                                              original=record['original'], name_source=label.get('source', 'wcl'),
                                              roles=set(), points=[], spells={}, runs=[]))
            unit['roles'].update(record['roles'])
            unit['runs'].append(run)
            unit['points'].extend([[*point[:3], run, point[3]] for point in record['points']])
            for sid, source in record['spells'].items():
                used_spells.add(sid)
                info = unit['spells'].setdefault(sid, dict(id=int(sid), types=Counter(), evidence=[],
                                                          original=source.get('original', '')))
                if not info['original'] and source.get('original'):
                    info['original'] = source['original']
                info['types'].update(source['types'])
                info['evidence'].append(dict(run=run, types=source['types'], first=source['first']))
    for unit in units.values():
        times = progress[unit['id']]
        unit['first_progress'] = median(times) if times else None
        roles = unit.pop('roles')
        # 已采场次可能早于首领身份确认，只修正投影，不改写场次及控场证据。
        if unit['id'] in BOSS_NPCS.get(client_data['id'], ()):
            roles.add('boss')
        unit['role'] = next(role for role in ROLES if role in roles)
        unit['spells'] = sorted(unit['spells'].values(), key=lambda spell: (
            -spell['types']['interrupt'], -len(spell['evidence']), spell['id'],
        ))
    unit_list = sorted(units.values(), key=lambda unit: (ROLES.index(unit['role']), unit['id']))
    if not runs:
        for boss in client_data['journal']:
            unit_list.append(dict(id=boss['id'], name=boss['name'], role='boss', journal=True,
                                  description=boss['description'], points=[], runs=[],
                                  spells=[dict(id=sid, types={}, evidence=[]) for sid in boss['spells']]))
            used_spells.update(map(str, boss['spells']))
    used_spells.update(str(effect['trigger']) for sid in list(used_spells)
                       for effect in client_data['spells'].get(sid, {}).get('effects', []) if effect.get('trigger'))
    return dict(projection, runs=runs, units=unit_list, controls=controls,
                spells={sid: client_data['spells'][sid] for sid in sorted(used_spells)
                        if sid in client_data['spells']})


def project_dungeon(dungeon):
    release = dungeon.build.released_at
    ordered = dungeon.samples.order_by('-started_at', '-report_code', '-fight_id')
    recent = list(ordered.filter(started_at__gte=release)[:PUBLIC_SAMPLE_LIMIT])
    historical = list(ordered.filter(started_at__lt=release)[:PUBLIC_SAMPLE_LIMIT])
    result = summarize(dungeon, reversed(recent + historical))
    if dungeon.projection != result:
        dungeon.projection = result
        dungeon.save(update_fields=['projection'])


def prepare_sample(report, dungeon_data, *, digest=None):
    evidence = fight_evidence(report)
    if not evidence:
        return None
    if evidence['map_id'] != dungeon_data['id']:
        raise ValueError('日志与底图副本不匹配')
    if digest:
        evidence['source_sha256'] = digest
    evidence['source'] = 'cache' if digest else 'wcl'
    return evidence, collect_observations(report, dungeon_data)


def cached_runs(paths, maps):
    result = defaultdict(list)
    summary = Counter()
    for path in paths:
        raw = path.read_bytes()
        report = json.loads(raw)
        evidence = fight_evidence(report)
        if not evidence:
            summary['incomplete'] += 1
            continue
        map_id = evidence['map_id']
        if any(duplicate_run(old, evidence) for old, _ in result[map_id]):
            summary['duplicate'] += 1
            continue
        sample = prepare_sample(report, maps[map_id], digest=hashlib.sha256(raw).hexdigest())
        result[map_id].append(sample)
        summary['selected'] += 1
    return result, summary


def store_sample(dungeon, evidence, observations):
    existing = dungeon.samples.filter(report_code=evidence['code'], fight_id=evidence['fight']).first()
    if existing:
        digest = evidence.get('source_sha256')
        if digest and digest == existing.evidence.get('source_sha256'):
            if 'npc_control' in existing.observations:
                observations = dict(observations, npc_control=existing.observations['npc_control'])
            if observations != existing.observations:
                existing.observations = observations
                existing.save(update_fields=['observations'])
        return False
    start = parse_datetime(evidence['started_at'])
    nearby = dungeon.samples.filter(started_at__range=(start - timedelta(seconds=20), start + timedelta(seconds=20)))
    for prior in nearby.values_list('evidence', flat=True):
        if duplicate_run(prior, evidence):
            return False
    _, created = dungeon.samples.get_or_create(
        report_code=evidence['code'], fight_id=evidence['fight'],
        defaults=dict(started_at=start, evidence=evidence, observations=observations),
    )
    return created


def enrich(data, observations, db2, assets, version, images):
    npc_ids, spell_ids = lookup_ids(observations)
    spell_ids.update(sid for boss in data['journal'] for sid in boss['spells'])
    data['names'] = {str(k): v for k, v in creature_data(db2, assets, npc_ids, version).items()}
    data['spells'] = {str(k): v for k, v in spell_data(db2, assets, spell_ids, version, images).items()}


def import_client(version, db2, assets, paths):
    sources = build_sources(version, db2, assets)
    images = {}
    maps = map_data(db2, assets, images)
    imported, summary = cached_runs(paths, maps)
    # 编译每个构建一次，避免为各副本反复扫描完整客户端法术表。
    old_dungeons = PtrAtlasDungeon.objects.filter(build_id=version)
    observations = defaultdict(list)
    for row in PtrAtlasSample.objects.filter(dungeon__in=old_dungeons).values_list('dungeon__map_id', 'observations'):
        observations[row[0]].append(row[1])
    for map_id, samples in imported.items():
        observations[map_id].extend(record for _, record in samples)
    combined = {'journal': [boss for data in maps.values() for boss in data['journal']]}
    enrich(combined, (record for collection in observations.values() for record in collection),
           db2, assets, version, images)
    with transaction.atomic():
        build, _ = PtrAtlasBuild.objects.select_for_update().get_or_create(
            version=version, defaults=dict(zone_id=ZONE, released_at=parse_datetime(sources['released_at'])),
        )
        for map_id, data in maps.items():
            npc_ids, spell_ids = lookup_ids(observations[map_id])
            spell_ids.update(sid for boss in data['journal'] for sid in boss['spells'])
            spell_ids.update(effect['trigger'] for sid in list(spell_ids)
                             for effect in combined['spells'].get(str(sid), {}).get('effects', [])
                             if effect.get('trigger'))
            old = old_dungeons.filter(map_id=map_id).first()
            if old and old.client_data['bounds'] != data['bounds'] and old.samples.exists():
                raise ValueError(f'构建 {version} 的副本 {map_id} 楼层边界已变化，请使用正确的数据源')
            # 部分图像暂缺时继续提供同构建已发布的图像。
            previous = old.client_data if old else {}
            if not data['icon']:
                data['icon'] = previous.get('icon')
            previous_floors = {floor['id']: floor for floor in previous.get('floors', [])}
            data['floors'] = [floor if floor['image'] else previous_floors.get(floor['id'], floor)
                              for floor in data['floors']]
            data['names'] = previous.get('names', {}) | {str(i): combined['names'][str(i)]
                                                       for i in npc_ids if str(i) in combined['names']}
            data['spells'] = previous.get('spells', {}) | {str(i): combined['spells'][str(i)]
                                                         for i in spell_ids if str(i) in combined['spells']}
            for key, spell in data['spells'].items():
                if not spell.get('icon'):
                    prior_icon = previous.get('spells', {}).get(key, {}).get('icon')
                    if prior_icon:
                        spell['icon'] = prior_icon
            dungeon, _ = PtrAtlasDungeon.objects.update_or_create(
                build=build, map_id=map_id,
                defaults=dict(name=data['name'], encounter_id=data['encounter'], client_data=data),
            )
            for evidence, record in imported[map_id]:
                if store_sample(dungeon, evidence, record):
                    summary['inserted'] += 1
            project_dungeon(dungeon)
        PtrAtlasAsset.objects.bulk_create(list(asset_rows(images)), ignore_conflicts=True)
        if build.sources != sources:
            build.sources = sources
            build.save(update_fields=['sources', 'updated_at'])
    return dict(summary, inserted=summary['inserted'], floors=sum(len(data['floors']) for data in maps.values()))


def next_build_release(build):
    return PtrAtlasBuild.objects.filter(
        zone_id=build.zone_id, released_at__gt=build.released_at,
    ).order_by('released_at').values_list('released_at', flat=True).first()


def add_report(build, report):
    evidence = fight_evidence(report)
    if not evidence:
        return 'incomplete'
    with transaction.atomic():
        build = PtrAtlasBuild.objects.select_for_update().get(pk=build.pk)
        started_at = parse_datetime(evidence['started_at'])
        end = next_build_release(build)
        # 发现时间与报告正文允许有小幅偏差，发布时按报告的实际开打时间核对边界。
        if started_at < build.released_at or (end is not None and started_at >= end):
            return 'outside_build_window'
        dungeon = PtrAtlasDungeon.objects.get(build=build, map_id=evidence['map_id'])
        evidence, result = prepare_sample(report, dungeon.client_data)
        if not store_sample(dungeon, evidence, result):
            return 'duplicate'
        project_dungeon(dungeon)
    return 'inserted'


def claim_candidate(build, candidate, now):
    with transaction.atomic():
        row, created = PtrAtlasAttempt.objects.select_for_update().get_or_create(
            build=build, report_code=candidate.report_code, fight_id=candidate.fight_id,
            defaults=dict(status='fetching', retry_after=now + timedelta(minutes=10)),
        )
        if not created:
            if row.retry_after is None or row.retry_after > now:
                return None
            row.status, row.retry_after = 'fetching', now + timedelta(minutes=10)
            row.save(update_fields=['status', 'retry_after'])
        return row


def refresh_discovered(*, client=None, version=None, max_fights=DAILY_FIGHTS):
    build = current_build() if version is None else PtrAtlasBuild.objects.filter(version=version, zone_id=ZONE).first()
    summary = Counter(attempted=0, inserted=0)
    if not build:
        return dict(summary, reason='未初始化')
    now = timezone.now()
    identity = dict(report_code=OuterRef('report_code'), fight_id=OuterRef('fight_id'))
    known = PtrAtlasSample.objects.filter(dungeon__build=build, **identity)
    waiting = PtrAtlasAttempt.objects.filter(
        Q(retry_after__isnull=True) | Q(retry_after__gt=now), build=build, **identity,
    )
    query = PtrMplusFight.objects.filter(
        zone_id=build.zone_id, is_timed=True, fight_started_at__gte=build.released_at,
        encounter_id__in=MAPS,
    ).exclude(Exists(known)).exclude(Exists(waiting)).order_by('-fight_started_at', 'id')
    end = next_build_release(build)
    if end is not None:
        query = query.filter(fight_started_at__lt=end)
    coverage = {r['encounter_id']: r['coverage'] for r in build.dungeons.annotate(coverage=Count('samples'))
                .values('encounter_id', 'coverage')}
    # 保证每个副本都有候选机会，优先安排覆盖较少或无覆盖的副本。
    windows = [list(query.filter(encounter_id=encounter)[:max_fights])
               for encounter in sorted(coverage, key=lambda e: (coverage[e], e))]
    candidates = [rows[index] for index in range(max_fights) for rows in windows if len(rows) > index]
    if not candidates:
        return dict(summary, build=build.version)
    client = client if client is not None else PtrWclClient()
    for candidate in candidates:
        if summary['attempted'] >= max_fights:
            break
        claim = claim_candidate(build, candidate, timezone.now())
        if claim is None:
            continue
        summary['attempted'] += 1
        error_retry = None
        try:
            status = add_report(build, fetch_report(client, candidate))
        except SampleUnavailable as error:
            status = 'deferred' if error.deferred else 'unavailable'
            error_retry = getattr(client, '_wcl_retry_at', None)
        except (ValueError, KeyError, TypeError, OverflowError):
            status = 'invalid'
        summary[status] += 1
        if status in {'inserted', 'duplicate', 'outside_build_window'}:
            retry_after = None
        elif status == 'deferred':
            retry_after = error_retry or timezone.now() + timedelta(hours=1)
        else:
            retry_after = timezone.now() + timedelta(days=1)
        PtrAtlasAttempt.objects.filter(pk=claim.pk, retry_after=claim.retry_after).update(
            status=status, retry_after=retry_after,
        )
        if status == 'deferred':
            break
    if summary['inserted']:
        media_root = getattr(settings, 'MEDIA_ROOT', '')
        source_root = Path(media_root) if media_root else Path(settings.BASE_DIR) / '.cache'
        staged = source_root / 'ptr-mplus-atlas' / 'source' / build.version
        if (staged / 'assets' / 'builds.json').is_file():
            try:
                import_client(build.version, staged / 'db2', staged / 'assets', ())
            except (OSError, ValueError, KeyError, TypeError):
                summary['client_refresh_failed'] += 1
    return dict(summary, build=build.version)


def supplement_control(report_fights, *, version=None, client=None):
    build = current_build() if version is None else PtrAtlasBuild.objects.filter(version=version, zone_id=ZONE).first()
    if not build:
        return {'未初始化': True}
    results = {}
    for code, fight_id in dict.fromkeys(report_fights):
        key = f'{code}-{fight_id}'
        # 仅排序主键，避免 MySQL 将场次和副本的大 JSON 放入排序缓冲区。
        sample_id = PtrAtlasSample.objects.filter(
            dungeon__build=build, report_code=code, fight_id=fight_id,
        ).values_list('pk', flat=True).first()
        if sample_id is None:
            results[key] = {'状态': '该构建未收录场次'}
            continue
        sample = PtrAtlasSample.objects.select_related('dungeon').get(pk=sample_id)
        if 'npc_control' in sample.observations:
            results[key] = {'状态': '已补证', '请求': 0}
            continue
        client = client if client is not None else PtrWclClient()
        try:
            proof = fetch_control(client, sample)
        except SampleUnavailable as error:
            results[key] = {'状态': '延后' if error.deferred else '未补证', '原因': str(error)}
            if error.deferred:
                break
            continue
        except (ValueError, KeyError, TypeError, OverflowError):
            results[key] = {'状态': '未补证', '原因': '报告结构无效'}
            continue
        with transaction.atomic():
            # 与来源重放、增量发布遵循同一构建锁次序，避免物化覆盖。
            PtrAtlasBuild.objects.select_for_update().get(pk=build.pk)
            sample = PtrAtlasSample.objects.select_for_update().select_related('dungeon').get(pk=sample.pk)
            if 'npc_control' not in sample.observations:
                sample.observations['npc_control'] = proof
                sample.save(update_fields=['observations'])
                project_dungeon(sample.dungeon)
        results[key] = dict({'状态': '已保存', '请求': proof['pages']}, **dict(
            Counter(event[-1] for event in proof['events']),
        ))
    return results

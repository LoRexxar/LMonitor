"""聚合并发布 PTR 大秘境选样的专精快照。"""

from collections import defaultdict
from statistics import mean
from urllib.parse import quote

from botend.constants.wow import spec_ranking_metric
from django.db.models import Q
from django.utils import timezone

from botend.constants.wow import CLASS_CN, CLASS_SPEC_MAP, canonical_class_spec
from botend.models import WclConsumableObservation
from botend.services import wcl_combatant_snapshot, wcl_combatant_store
from botend.services.mplus_dps_rankings_service import atomic_write_payload
from botend.services.ptr_mplus_dps_rankings import (
    LOW_SAMPLE_THRESHOLD, _load_snapshot, build_ptr_dps_rankings_payload, dungeon_breakdown,
    ptr_dungeon_name, ptr_mplus_snapshot_dir, ptr_spec_identity, select_ptr_rankings_samples, selected_totals,
)
from botend.services.ptr_mplus_selection import (
    get_ptr_mplus_config, select_all_spec_samples_from_db, weighted_metric_average,
)
from botend.services.spec_stats_service import SpecStatsService, _ms_to_time
from botend.wow.talents.metadata import TalentMetadataProvider
from botend.wow.talents.versioning import TalentVersionResolver


def resolve_ptr_talent_provider():
    try:
        version = TalentVersionResolver.resolve(version_key='ptr', usage=TalentVersionResolver.USAGE_STATS)
    except ValueError:
        return None
    return TalentMetadataProvider(talent_version=version, version_key='ptr', usage=TalentVersionResolver.USAGE_STATS)


def _log_record(row, config):
    return dict(
        report_code=row['report_code'], fight_id=row['fight_id'], character_name=row['character_name'],
        realm=row['realm'], region=row['region'], dps=row['dps'], active_dps=row['active_dps'],
        keystone_level=row['keystone_level'], clear_time=row['keystone_time_ms'], score=row['rating'],
        dungeon_id=row['encounter_id'], dungeon_name=ptr_dungeon_name(row, config),
        fight_started_at=row['fight_started_at'].isoformat(), wcl_actor_id=row['actor_id'],
        item_level=row['item_level'],
    )


def _selected_run(rank, row, record):
    return dict(
        rank=rank, character_name=record['character_name'], realm=record['realm'], region=record['region'],
        encounter_id=record['dungeon_id'], dungeon_name=record['dungeon_name'], keystone_level=record['keystone_level'],
        keystone_time_ms=record['clear_time'], clear_time_fmt=_ms_to_time(record['clear_time']),
        dps=record['dps'], active_dps=record['active_dps'], item_level=record['item_level'],
        fight_started_at=record['fight_started_at'], age_days=row['age_days'], effective_level=row['effective_level'],
        selection_score=row['selection_score'], report_code=record['report_code'], fight_id=record['fight_id'],
        wcl_url=f'https://www.warcraftlogs.com/reports/{quote(record["report_code"], safe="")}#fight={record["fight_id"]}',
    )


def _enrich_ptr_logs(records, class_name, spec_name):
    actors_by_fight = defaultdict(set)
    for row in records:
        actors_by_fight[row['report_code'], row['fight_id']].add(row['wcl_actor_id'])
    facts = wcl_combatant_store.load_facts(records, actor_ids_by_fight=actors_by_fight)
    enriched = wcl_combatant_snapshot.enrich_dungeon_records(
        records, class_name, spec_name, facts=facts, require_actor_id=True,
    )
    observations = {}
    scopes = list(actors_by_fight.items())
    batch_size = wcl_combatant_store.BATCH_SIZE
    for offset in range(0, len(scopes), batch_size):
        where = Q()
        for (code, fight), actor_ids in scopes[offset:offset + batch_size]:
            where |= Q(report_code=code, fight_id=fight, actor_id__in=actor_ids)
        for code, fight, actor, payload in WclConsumableObservation.objects.filter(where).values_list(
                'report_code', 'fight_id', 'actor_id', 'payload'):
            observations[code, fight, actor] = payload
    for row, enriched_row in zip(records, enriched):
        key = row['report_code'], row['fight_id'], row['wcl_actor_id']
        if key in observations:
            enriched_row['consumables'] = {**enriched_row.get('consumables', {}), **observations[key]}
            enriched_row['wcl_actor_id'] = key[2]
    return enriched


def _build_spec_summary(class_name, spec_name, selected_rows, config, as_of, provider):
    metric = spec_ranking_metric(class_name, spec_name)
    selected_rows = [row for row in selected_rows if row.get(metric) is not None]
    # 共用统计器的 dps 参数代表当前专精每秒量，原始样本的伤害列保持不变。
    records = [_log_record(dict(row, dps=row[metric], active_dps=row.get('active_' + metric)), config)
               for row in selected_rows]
    stats = SpecStatsService._compute_dungeon_records(
        records, config.zone_id, None, '全副本综合', class_name, spec_name,
        full=True, include_talent_build_popularity=True, talent_provider=provider, data_branch='ptr',
        enriched_records=_enrich_ptr_logs(records, class_name, spec_name) if records else [],
    )
    count = len(records)
    weighted_avg = weighted_metric_average(selected_rows, metric, decay_factor=config.decay_factor) if count else None
    if weighted_avg is not None and isinstance(stats.get('dps'), dict):
        stats['dps']['avg'] = weighted_avg
    stats.update(
        ptr_spec_identity(class_name, spec_name),
        metric_version=2, branch='ptr', zone_id=config.zone_id, season_name=config.season_name, generated_at=as_of.isoformat(),
        sample_size=count, sample_cap=config.sample_cap_per_spec,
        low_sample=count < LOW_SAMPLE_THRESHOLD,
        avg_keystone_level=round(mean(record['keystone_level'] for record in records), 1) if count else None,
        dungeon_breakdown=dungeon_breakdown(selected_rows, config),
        talent_version=TalentVersionResolver.serialize(provider.resolved_version if provider else None),
        talent_version_available=provider is not None,
        selected_runs=[_selected_run(rank, row, record)
                       for rank, (row, record) in enumerate(zip(selected_rows, records), start=1)],
    )
    if metric == 'hps':
        for run in stats['selected_runs']:
            run.update(hps=run['dps'], active_hps=run['active_dps'])
    stats.setdefault('talent_sample_size', 0)
    return stats


def build_ptr_spec_stats_payload(class_name, spec_name, selected_rows, config, *, as_of=None, talent_provider=None):
    if spec_name not in CLASS_SPEC_MAP.get(class_name, ()):
        raise ValueError('未知职业或专精')
    provider = talent_provider if talent_provider is not None else resolve_ptr_talent_provider()
    if provider is not None and getattr(provider.resolved_version, 'branch', '') != 'ptr':
        raise ValueError('PTR 大秘境统计需要测试服天赋版本')
    return _build_spec_summary(class_name, spec_name, list(selected_rows), config, as_of or timezone.now(), provider)


def _build_spec_snapshots(config, selected, as_of):
    provider = resolve_ptr_talent_provider()
    summaries = {}
    classes, specs = [], []
    for class_name, spec_names in CLASS_SPEC_MAP.items():
        class_specs = []
        for spec_name in spec_names:
            key = (class_name, spec_name)
            summary = _build_spec_summary(*key, selected.get(key, []), config, as_of, provider)
            summaries[key] = summary
            count, cap = summary['sample_size'], summary['sample_cap']
            spec = ptr_spec_identity(*key)
            spec.update(sample_size=count, sample_cap=cap, coverage=f'{count}/{cap}',
                        low_sample=summary['low_sample'], has_data=count > 0,
                        average_dps=summary.get('dps', {}).get('avg'), avg_keystone_level=summary['avg_keystone_level'])
            if spec['metric'] == 'hps':
                spec['average_hps'] = spec['average_dps']
            class_specs.append(spec)
        classes.append(dict(class_name=class_name, class_name_cn=CLASS_CN[class_name], specs=class_specs))
        specs.extend(class_specs)
    index = dict(selected_totals(selected), metric_version=2, branch='ptr', zone_id=config.zone_id,
                 season_name=config.season_name, generated_at=as_of.isoformat(),
                 sample_cap_per_spec=config.sample_cap_per_spec,
                 talent_version_available=provider is not None,
                 covered_specs=sum(spec['has_data'] for spec in specs), total_specs=len(specs),
                 classes=classes, specs=specs)
    return summaries, index


def _write_spec_snapshots(directory, summaries, index):
    for (class_name, spec_name), summary in summaries.items():
        atomic_write_payload(directory / class_name / spec_name / 'summary.json', summary)
    atomic_write_payload(directory / 'index.json', index)


def publish_ptr_spec_stats(config=None, *, as_of=None):
    config = config if config is not None else get_ptr_mplus_config(persist=False)
    as_of = as_of or timezone.now()
    selected = select_all_spec_samples_from_db(config, as_of=as_of)
    summaries, index = _build_spec_snapshots(config, selected, as_of)
    _write_spec_snapshots(ptr_mplus_snapshot_dir(), summaries, index)
    return index


def publish_ptr_mplus_snapshots(config=None, *, as_of=None):
    config = config if config is not None else get_ptr_mplus_config(persist=False)
    as_of = as_of or timezone.now()
    by_scope = select_ptr_rankings_samples(config, as_of=as_of)
    rankings = build_ptr_dps_rankings_payload(config, samples_by_scope=by_scope, as_of=as_of)
    summaries, index = _build_spec_snapshots(config, by_scope['overall'], as_of)
    directory = ptr_mplus_snapshot_dir()
    atomic_write_payload(directory / 'dps-rankings.json', rankings)
    _write_spec_snapshots(directory, summaries, index)
    return {field: index[field] for field in ('branch', 'zone_id', 'generated_at', 'total_fights', 'total_samples',
                                              'covered_specs', 'total_specs', 'talent_version_available')}


def load_ptr_spec_index():
    payload = _load_snapshot(ptr_mplus_snapshot_dir() / 'index.json', {'classes': list, 'specs': list})
    if payload is not None and 'sample_cap_per_dungeon' not in payload:
        return payload
    return None


def load_ptr_spec_summary(class_name, spec_name):
    if any(not isinstance(value, str) or '/' in value or '\\' in value for value in (class_name, spec_name)):
        return None
    identity = canonical_class_spec(class_name, spec_name)
    if identity is None:
        return None
    class_name, spec_name = identity
    path = ptr_mplus_snapshot_dir() / class_name / spec_name / 'summary.json'
    payload = _load_snapshot(path, {'selected_runs': list, 'sample_size': int})
    if (payload is not None and 'sample_cap_per_dungeon' not in payload
            and (payload.get('class_name'), payload.get('spec_name')) == identity):
        return payload
    return None

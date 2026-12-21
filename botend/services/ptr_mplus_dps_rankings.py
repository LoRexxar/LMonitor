"""构建和读取独立的 PTR 大秘境 DPS 榜单。"""

from botend.constants.wow import ranking_labels, spec_ranking_metric
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median
from urllib.parse import quote

from django.conf import settings
from django.utils import timezone

from botend.constants.wow import SPEC_ROLE
from botend.services.mplus_dps_rankings_service import (
    _identity_payload, _project_local_tiers, _rank, _tier_method, atomic_write_payload,
)
from botend.services.ptr_mplus_selection import (
    DEFAULT_PTR_DUNGEON_TIMERS, dungeon_par_time_ms, get_ptr_mplus_config, rank_ptr_spec_samples_from_db,
    weighted_metric_average,
)

LOW_SAMPLE_THRESHOLD = 5
ROLES = (
    ('dps', '输出 (DPS)'),
    ('tank', '坦克'),
    ('healer', '治疗量 (HPS)'),
)


def ptr_mplus_snapshot_dir():
    return Path(settings.MEDIA_ROOT) / 'aggregated' / 'ptr-mplus'


def ptr_spec_identity(class_name, spec_name):
    return dict(
        _identity_payload(class_name, spec_name),
        **ranking_labels(class_name, spec_name),
        role=SPEC_ROLE[(class_name, spec_name)],
        detail_url=f'/portal/ptr/spec/{quote(class_name, safe="")}/{quote(spec_name, safe="")}/',
    )


def _scope_definitions(config):
    yield dict(key='overall', label='全副本综合', name='全副本综合', dungeon_id=None)
    timers = config.dungeon_timers_json or DEFAULT_PTR_DUNGEON_TIMERS
    for encounter, value in timers.items():
        encounter = int(encounter)
        details = value if isinstance(value, dict) else {}
        default = DEFAULT_PTR_DUNGEON_TIMERS.get(str(encounter), {})
        name_en = details.get('name_en') or default.get('name_en', '')
        name = details.get('name_zh') or default.get('name_zh') or name_en or str(encounter)
        yield dict(key=f'dungeon:{encounter}', label=name, name=name, name_en=name_en,
                   dungeon_id=encounter, par_time_ms=dungeon_par_time_ms(encounter, timers))


def ptr_dungeon_name(row, config):
    encounter = row['encounter_id']
    timers = config.dungeon_timers_json or DEFAULT_PTR_DUNGEON_TIMERS
    timer = timers.get(str(encounter), timers.get(encounter))
    name = timer.get('name_zh') if isinstance(timer, dict) else ''
    return name or DEFAULT_PTR_DUNGEON_TIMERS.get(str(encounter), {}).get('name_zh') or row['dungeon_name']


def dungeon_breakdown(rows, config):
    counts = Counter(row['encounter_id'] for row in rows)
    names = {row['encounter_id']: ptr_dungeon_name(row, config) for row in rows}
    return [dict(encounter_id=eid, dungeon_name=names[eid], count=count)
            for eid, count in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))]


def selected_totals(selected):
    return dict(total_fights=len({(row['report_code'], row['fight_id'])
                                  for rows in selected.values() for row in rows}),
                total_samples=sum(map(len, selected.values())))


def _rank_scope(selected, config):
    by_role = {role: [] for role, _ in ROLES}
    for (class_name, spec_name), rows in selected.items():
        if not rows:
            continue
        item = ptr_spec_identity(class_name, spec_name)
        metric = item['metric']
        dps = [row[metric] for row in rows]
        weighted_avg = weighted_metric_average(rows, metric, decay_factor=config.decay_factor)
        levels = [row['keystone_level'] for row in rows]
        times = [row['fight_started_at'] for row in rows]
        item.update(sample_size=len(rows), sample_cap=config.sample_cap_per_spec,
                    low_sample=len(rows) < LOW_SAMPLE_THRESHOLD,
                    average_dps=weighted_avg, median_dps=median(dps), lower_dps=min(dps), highest_dps=max(dps),
                    avg_keystone_level=round(mean(levels), 1), min_keystone_level=min(levels),
                    max_keystone_level=max(levels), oldest_sample_at=min(times).isoformat(),
                    newest_sample_at=max(times).isoformat(), dungeon_breakdown=dungeon_breakdown(rows, config))
        if metric == 'hps':
            item.update(average_hps=weighted_avg, median_hps=median(dps), lower_hps=min(dps), highest_hps=max(dps))
        by_role[item['role']].append(item)
    for items in by_role.values():
        _rank(items)
        enough = [row for row in items if not row['low_sample']]
        if len(enough) >= 2:
            for row in items:
                if row['low_sample']:
                    row['tier'] = '—'
            _project_local_tiers(enough)
    return by_role


def select_ptr_rankings_samples(config, *, as_of):
    """综合榜和单本榜各自从同一批去重记录取前 N 份。"""
    ranked = rank_ptr_spec_samples_from_db(config, as_of=as_of)
    cap = max(0, config.sample_cap_per_spec)
    by_scope = {'overall': {spec: rows[:cap] for spec, rows in ranked.items()}}
    per_dungeon = defaultdict(lambda: defaultdict(list))
    for spec, rows in ranked.items():
        for row in rows:
            dungeon_rows = per_dungeon[row['encounter_id']][spec]
            if len(dungeon_rows) < cap:
                dungeon_rows.append(row)
    by_scope.update({f'dungeon:{encounter}': selected for encounter, selected in per_dungeon.items()})
    return by_scope


def build_ptr_dps_rankings_payload(config, *, samples_by_scope=None, as_of=None):
    as_of = as_of or timezone.now()
    if timezone.is_naive(as_of):
        raise ValueError('快照基准时间必须带时区。')
    scopes = list(_scope_definitions(config))
    if samples_by_scope is None:
        samples_by_scope = select_ptr_rankings_samples(config, as_of=as_of)
    role_rankings = {role: {} for role, _ in ROLES}
    all_scope_times = []
    for scope in scopes:
        key = scope['key']
        selected = {identity: [row for row in rows if row.get(spec_ranking_metric(*identity)) is not None]
                    for identity, rows in samples_by_scope.get(key, {}).items()}
        totals = selected_totals(selected)
        scope.update(has_samples=bool(totals['total_samples']), sample_count=totals['total_samples'])
        for role, items in _rank_scope(selected, config).items():
            role_rankings[role][key] = items
        all_scope_times.extend(row['fight_started_at'] for rows in selected.values() for row in rows)
        if key == 'overall':
            summary = dict(totals, dps_spec_count=len(role_rankings['dps'][key]),
                           all_spec_count=sum(len(by_scope[key]) for by_scope in role_rankings.values()))
    updated_at = max(all_scope_times, default=config.last_synced_at)
    return dict(
        metric_version=2, branch='ptr', zone_id=config.zone_id,
        season=dict(id=config.zone_id, key=f'ptr-zone-{config.zone_id}', name=config.season_name),
        generated_at=as_of.isoformat(), source_updated_at=updated_at.isoformat() if updated_at else None,
        roles=[dict(key=role, label=label) for role, label in ROLES],
        scopes=scopes, rankings=role_rankings['dps'], role_rankings=role_rankings, summary=summary,
        method=dict(_tier_method(), zone_id=config.zone_id, min_keystone_level=config.min_keystone_level,
                    min_item_level=config.min_item_level, sample_cap_per_spec=config.sample_cap_per_spec,
                    decay_factor=config.decay_factor, decay_cap_days=config.decay_cap_days,
                    age_unit='continuous_24h', expiration='none',
                    cutoff_at=config.cutoff_at.isoformat() if config.cutoff_at else None,
                    dedup_scope='per_spec_dungeon_character', dedup_ignores_region=True,
                    aggregation_weight='selection_score',
                    low_sample_threshold=LOW_SAMPLE_THRESHOLD),
    )


def _load_snapshot(path, required_fields):
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if (isinstance(payload, dict) and payload.get('branch') == 'ptr' and payload.get('metric_version') == 2
            and type(payload.get('zone_id')) is int and isinstance(payload.get('generated_at'), str)
            and all(isinstance(payload.get(field), kind) for field, kind in required_fields.items())):
        return payload
    return None


def publish_ptr_dps_rankings(config=None, *, as_of=None):
    config = config if config is not None else get_ptr_mplus_config(persist=False)
    payload = build_ptr_dps_rankings_payload(config, as_of=as_of)
    atomic_write_payload(ptr_mplus_snapshot_dir() / 'dps-rankings.json', payload)
    return payload


def load_ptr_dps_rankings():
    payload = _load_snapshot(ptr_mplus_snapshot_dir() / 'dps-rankings.json',
                             {'season': dict, 'rankings': dict, 'role_rankings': dict,
                              'scopes': list, 'summary': dict, 'method': dict})
    if payload is not None and 'overall_sample_cap_per_spec' not in payload['method']:
        return payload
    return None

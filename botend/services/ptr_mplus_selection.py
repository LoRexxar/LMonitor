"""12.2 PTR 限时判定与按专精选样。"""

import csv
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timedelta, timezone as dt_timezone
from math import isfinite
from operator import itemgetter
from pathlib import Path
from statistics import mean

from botend.constants.wow import spec_ranking_metric
from django.db import transaction
from django.utils import timezone

from botend.constants.wow import DUNGEON_CN
from botend.models import PtrMplusConfig, PtrMplusSample
from botend.services.wcl_combatant_store import normalize_combatant_realm

DEFAULT_PTR_ZONE_ID = 64
IRON_DOCKS_ENCOUNTER_ID = 161195
IRON_DOCKS_BOSS_IDS = {1749, 1748, 1750, 1754}
DEFAULT_PTR_DUNGEON_TIMERS = {
    str(encounter): dict(encounter_id=encounter, map_id=map_id, challenge_mode_id=challenge,
                         name_en=name, name_zh=DUNGEON_CN[name], par_time_ms=seconds * 1000)
    for encounter, map_id, challenge, name, seconds in (
        (IRON_DOCKS_ENCOUNTER_ID, 1195, 169, 'Iron Docks', 1920),
        (162811, 2811, 558, "Magisters' Terrace", 2040),
        (162874, 2874, 560, 'Maisara Caverns', 1980),
        (112284, 2284, 380, 'Sanguine Depths', 1980),
        (60725, 725, 541, 'The Stonecore', 1980),
        (161841, 1841, 251, 'The Underrot', 1860),
        (63062, 3062, 593, "Thraegar's Stand", 1920),
        (162451, 2451, 403, 'Uldaman: Legacy of Tyr', 1980),
    )
}
SAMPLE_FIELDS = ('actor_id', 'class_name', 'spec_name', 'role', 'character_name', 'realm', 'region',
                 'total_healing', 'hps', 'active_hps', 'total_damage', 'dps', 'active_dps', 'item_level', 'has_combatant_info', 'created_at', 'updated_at')
FIGHT_FIELDS = ('fight_started_at', 'report_code', 'fight_id', 'encounter_id', 'dungeon_name', 'keystone_level',
                'keystone_time_ms', 'par_time_ms', 'rating', 'is_timed')


def get_ptr_mplus_config(*, persist=True):
    config = PtrMplusConfig.objects.filter(pk=1).first()
    if config is None:
        defaults = {'dungeon_timers_json': deepcopy(DEFAULT_PTR_DUNGEON_TIMERS)}
        if not persist:
            return PtrMplusConfig(pk=1, **defaults)
        config, _ = PtrMplusConfig.objects.get_or_create(pk=1, defaults=defaults)
    previous_timers = config.dungeon_timers_json
    if not previous_timers and config.zone_id == DEFAULT_PTR_ZONE_ID:
        config.dungeon_timers_json = deepcopy(DEFAULT_PTR_DUNGEON_TIMERS)
        if persist:
            PtrMplusConfig.objects.filter(pk=1, dungeon_timers_json=previous_timers).update(
                dungeon_timers_json=config.dungeon_timers_json, updated_at=timezone.now())
            config.refresh_from_db()
    return config


def integer(value):
    if type(value) is int:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 19:
        return int(value)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def sync_timers_from_challenge_mode_csv(csv_path):
    """优先匹配挑战模式 ID，只有地图唯一对应有效限时时才回退。"""
    by_id, by_map = defaultdict(set), defaultdict(set)
    with Path(csv_path).open(encoding='utf-8-sig', newline='') as stream:
        for row in csv.DictReader(stream):
            seconds = integer(row.get('CriteriaCount_0'))
            if seconds and 0 < seconds <= 2147483647 // 1000:
                by_id[integer(row.get('ID'))].add(seconds)
                by_map[integer(row.get('MapID'))].add(seconds)
    updates = {}
    for key, default in DEFAULT_PTR_DUNGEON_TIMERS.items():
        times = by_id.get(default['challenge_mode_id']) or by_map.get(default['map_id'])
        if times and len(times) == 1:
            updates[key] = next(iter(times)) * 1000
    if not updates:
        raise ValueError('MapChallengeMode.csv 未匹配到有效的 12.2 PTR 副本限时')

    with transaction.atomic():
        config, _ = PtrMplusConfig.objects.select_for_update().get_or_create(pk=1)
        timers = deepcopy(config.dungeon_timers_json or DEFAULT_PTR_DUNGEON_TIMERS)
        for key, milliseconds in updates.items():
            timer = timers.setdefault(key, deepcopy(DEFAULT_PTR_DUNGEON_TIMERS[key]))
            if isinstance(timer, dict):
                timer['par_time_ms'] = milliseconds
            else:
                timers[key] = milliseconds
        if timers != config.dungeon_timers_json:
            config.dungeon_timers_json = timers
            config.save(update_fields=['dungeon_timers_json', 'updated_at'])
            return True
        return False


def numeric(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


def dungeon_par_time_ms(encounter_id, timers=None):
    if timers is None:
        timers = DEFAULT_PTR_DUNGEON_TIMERS
    if not isinstance(timers, dict):
        return None
    timer = timers.get(str(encounter_id), timers.get(integer(encounter_id)))
    value = timer.get('par_time_ms') if isinstance(timer, dict) else timer
    milliseconds = integer(value)
    return milliseconds if milliseconds is not None and milliseconds > 0 else None


def evaluate_fight_timed(encounter_id, keystone_level, keystone_time_ms, keystone_bonus, *,
                         min_keystone_level=15, timers=None):
    par_time = dungeon_par_time_ms(encounter_id, timers)
    level, time_ms, bonus = map(integer, (keystone_level, keystone_time_ms, keystone_bonus))
    eligible = level is not None and level >= min_keystone_level and (
        (bonus is not None and bonus >= 1) or
        (par_time is not None and time_ms is not None and 0 < time_ms <= par_time)
    )
    return eligible, par_time


def iron_docks_fallback_time_ms(raw, *, par_time_ms, min_keystone_level):
    """钢铁码头缺少结算事件时，用四个首领的击杀记录和战斗时长确认限时。"""
    level = integer(raw.get('keystoneLevel'))
    if (integer(raw.get('encounterID')) != IRON_DOCKS_ENCOUNTER_ID or raw.get('kill') is not False
            or raw.get('keystoneTime') is not None or raw.get('keystoneBonus') is not None
            or level is None or level < min_keystone_level or par_time_ms is None):
        return None
    pulls = raw.get('dungeonPulls')
    if not isinstance(pulls, list):
        return None
    killed_bosses = {integer(pull.get('encounterID')) for pull in pulls
                     if isinstance(pull, dict) and pull.get('kill') is True}
    if not IRON_DOCKS_BOSS_IDS.issubset(killed_bosses):
        return None
    start, end = numeric(raw.get('startTime')), numeric(raw.get('endTime'))
    if start is None or start < 0 or end is None:
        return None
    duration = end - start
    if 0 < duration <= par_time_ms:
        return round(duration) or None
    return None


def _utc(value):
    if isinstance(value, datetime) and timezone.is_aware(value):
        return value.astimezone(dt_timezone.utc)
    return None


def score_sample(keystone_level, fight_started_at, as_of, *, min_keystone_level=15,
                 decay_factor=0.8, decay_cap_days=None):
    started, reference = _utc(fight_started_at), _utc(as_of)
    level = integer(keystone_level)
    if started is None or reference is None or level is None or started - reference > timedelta(days=1):
        return None
    if (not 0 < decay_factor <= 1
            or (decay_cap_days is not None
                and (isinstance(decay_cap_days, bool) or not isfinite(decay_cap_days) or decay_cap_days < 0))):
        raise ValueError('衰减因子需在 (0, 1]，封顶天数需为非负有限值或留空。')
    age_days = max(0.0, (reference - started).total_seconds() / 86400.0)
    effective_age_days = age_days if decay_cap_days is None else min(age_days, float(decay_cap_days))
    time_weight = decay_factor ** effective_age_days
    level_weight = (1.0 / decay_factor) ** (level - min_keystone_level)
    return dict(age_days=age_days, effective_age_days=effective_age_days,
                effective_level=round(level - effective_age_days, 9),
                time_weight=time_weight, level_weight=level_weight,
                selection_score=round(time_weight * level_weight, 6))


def weighted_metric_average(rows, metric, *, decay_factor=0.8):
    """按与选样排名一致的衰减与层数权重计算指标加权均值。"""
    pairs = []
    for row in rows:
        value = numeric(row.get(metric))
        if value is None:
            continue
        pairs.append((value, numeric(row.get('effective_level')), numeric(row.get('selection_score'))))
    if not pairs:
        return None
    if decay_factor is not None and 0 < decay_factor <= 1 and all(eff is not None for _, eff, _ in pairs):
        max_eff = max(eff for _, eff, _ in pairs)
        weights = [decay_factor ** (max_eff - eff) for _, eff, _ in pairs]
    else:
        weights = [score if score is not None and score > 0 else 1.0 for _, _, score in pairs]
    total_weight = sum(weights)
    if total_weight <= 0 or not isfinite(total_weight):
        return mean(value for value, _, _ in pairs)
    return sum(value * weight for (value, _, _), weight in zip(pairs, weights)) / total_weight


def _sample_entry(sample):
    if isinstance(sample, dict):
        fight = sample.get('fight')
        return {**(fight if isinstance(fight, dict) else {}), **sample}
    return {**{key: getattr(sample, key) for key in SAMPLE_FIELDS},
            **{key: getattr(sample.fight, key) for key in FIGHT_FIELDS}}


def select_spec_samples(samples, *, as_of=None, sample_cap=20, min_keystone_level=15,
                        min_item_level=None, decay_factor=0.8, decay_cap_days=None, cutoff_at=None,
                        encounter_id=None, rank_by_damage=True):
    """在指定范围内按角色和副本去重，每专精选取最高优先级的日志。"""
    ranked = _rank_spec_samples(samples, as_of=as_of, min_keystone_level=min_keystone_level,
                                min_item_level=min_item_level, decay_factor=decay_factor,
                                decay_cap_days=decay_cap_days, cutoff_at=cutoff_at,
                                encounter_id=encounter_id, rank_by_damage=rank_by_damage)
    return {spec: rows[:max(0, sample_cap)] for spec, rows in ranked.items()}


def _rank_spec_samples(samples, *, as_of, min_keystone_level, min_item_level=None, decay_factor, decay_cap_days,
                       cutoff_at, encounter_id, rank_by_damage):
    reference = _utc(as_of if as_of is not None else timezone.now())
    cutoff = _utc(cutoff_at)
    if reference is None or (cutoff_at is not None and cutoff is None):
        raise ValueError('选样基准时间和截止时间必须带时区。')
    min_ilvl = None
    if min_item_level is not None:
        min_ilvl = numeric(min_item_level)
        if min_ilvl is None or min_ilvl < 0:
            raise ValueError('最低装等需为非负有限值或留空。')
    encounter_filter = integer(encounter_id)
    by_spec = defaultdict(dict)
    for sample in samples:
        entry = _sample_entry(sample)
        level = integer(entry.get('keystone_level'))
        item_level = numeric(entry.get('item_level'))
        encounter = integer(entry.get('encounter_id'))
        name = str(entry.get('character_name') or '').strip().casefold()
        started = _utc(entry.get('fight_started_at'))
        spec = entry.get('class_name'), entry.get('spec_name')
        metric = spec_ranking_metric(*spec)
        amount = numeric(entry.get(metric))
        invalid_amount = amount is None or amount < 0 or (metric == 'dps' and amount == 0)
        if (entry.get('is_timed') is not True or level is None or level < min_keystone_level
                or (min_ilvl is not None and (item_level is None or item_level < min_ilvl))
                or (rank_by_damage and invalid_amount) or name in ('', 'anonymous') or not all(spec)
                or started is None or (cutoff is not None and started < cutoff)
                or encounter is None or encounter <= 0
                or (encounter_id is not None and encounter != encounter_filter)):
            continue
        score = score_sample(level, started, reference, min_keystone_level=min_keystone_level,
                             decay_factor=decay_factor, decay_cap_days=decay_cap_days)
        if score is None:
            continue
        identity = (encounter, normalize_combatant_realm(entry.get('realm')), name)
        order = (-score['effective_level'], -level, reference - started, -amount if rank_by_damage else 0,
                 str(entry.get('report_code') or ''), integer(entry.get('fight_id')) or 0,
                 integer(entry.get('actor_id')) or 0)
        characters = by_spec[spec]
        previous = characters.get(identity)
        if previous is None or order < previous[0]:
            characters[identity] = (order, {
                **dict.fromkeys(FIGHT_FIELDS), **entry, **score,
                'fight_started_at': started, 'encounter_id': encounter, 'keystone_level': level, 'metric': metric, metric: amount,
            })
    return {spec: [entry for _, entry in sorted(characters.values(), key=itemgetter(0))]
            for spec, characters in sorted(by_spec.items())}


def select_all_spec_samples_from_db(config=None, *, as_of=None, encounter_id=None):
    if config is None:
        config = get_ptr_mplus_config(persist=False)
    ranked = rank_ptr_spec_samples_from_db(config, as_of=as_of, encounter_id=encounter_id)
    return {spec: rows[:max(0, config.sample_cap_per_spec)] for spec, rows in ranked.items()}


def rank_ptr_spec_samples_from_db(config, *, as_of=None, encounter_id=None):
    """一次读取合格样本并去重排序，供综合和单副本分别截取。"""
    rows = PtrMplusSample.objects.select_related('fight').filter(
        fight__zone_id=config.zone_id, fight__is_timed=True, fight__fetch_status='fetched',
        fight__keystone_level__gte=config.min_keystone_level,
    )
    if encounter_id is not None:
        rows = rows.filter(fight__encounter_id=encounter_id)
    else:
        timers = config.dungeon_timers_json or DEFAULT_PTR_DUNGEON_TIMERS
        rows = rows.filter(fight__encounter_id__in=timers)
    if config.cutoff_at is not None:
        rows = rows.filter(fight__fight_started_at__gte=config.cutoff_at)
    if config.min_item_level is not None:
        rows = rows.filter(item_level__gte=config.min_item_level)
    return _rank_spec_samples(rows.iterator(), as_of=as_of, min_keystone_level=config.min_keystone_level,
                              min_item_level=config.min_item_level, decay_factor=config.decay_factor,
                              decay_cap_days=config.decay_cap_days, cutoff_at=config.cutoff_at,
                              encounter_id=encounter_id, rank_by_damage=True)

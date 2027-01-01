"""从 WCL 报告归档采集 PTR 大秘境原始池。"""

from datetime import datetime, timedelta, timezone as dt_timezone

from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from botend.constants.wow import SPEC_IDENTITY_MAP, SPEC_ROLE, canonical_class_spec
from botend.controller.plugins.portal.SpecDetailBase import SpecDetailBase
from botend.models import PtrMplusConfig, PtrMplusFight, PtrMplusSample, WclConsumableObservation
from botend.services import wcl_combatant_store, wcl_consumables
from botend.services.ptr_mplus_items import DEFAULT_ITEM_LIMIT, sync_ptr_mplus_items
from botend.services.ptr_mplus_selection import (
    DEFAULT_PTR_DUNGEON_TIMERS, evaluate_fight_timed, get_ptr_mplus_config, integer,
    iron_docks_fallback_time_ms, numeric,
)

FIGHT_FIELDS = 'id encounterID name startTime endTime kill keystoneLevel keystoneTime keystoneBonus rating'
# 包含预算字段的发现查询需要在 WCL 单次复杂度上限内留出余量。
DISCOVERY_PAGE_LIMIT = 30
DISCOVERY_MAX_PAGES = 50
DISCOVERY_QUERY = """
query PtrMplusReports($zoneId:Int!, $startTime:Float!, $endTime:Float!, $page:Int!) {
  reportData { reports(zoneID:$zoneId, startTime:$startTime, endTime:$endTime, limit:PAGE_LIMIT, page:$page) {
    current_page has_more_pages
    data { code startTime region { slug } zone { id } fights { FIELDS dungeonPulls { encounterID kill } } }
  } }
}
""".replace('FIELDS', FIGHT_FIELDS).replace('PAGE_LIMIT', str(DISCOVERY_PAGE_LIMIT))
DETAIL_QUERY = """
query PtrMplusDetail($code:String!, $fightId:Int!, $filter:String!) {
  reportData { report(code:$code) {
    code region { slug } zone { id }
    fights(fightIDs:[$fightId]) { FIELDS friendlyPlayers }
    masterData { actors(type:"Player") { id name server type subType } }
    healing: table(fightIDs:[$fightId], dataType:Healing)
    damage: table(fightIDs:[$fightId], dataType:DamageDone)
    combatants: events(fightIDs:[$fightId], dataType:CombatantInfo, limit:100) { data nextPageTimestamp }
    consumableEvents: events(fightIDs:[$fightId], dataType:All, filterExpression:$filter, limit:10000) {
      data nextPageTimestamp
    }
  } }
}
""".replace('FIELDS', FIGHT_FIELDS)
COMBATANT_PAGE_QUERY = """
query PtrMplusCombatants($code:String!, $fightId:Int!, $start:Float!, $end:Float!) {
  reportData { report(code:$code) {
    combatants: events(fightIDs:[$fightId], dataType:CombatantInfo, startTime:$start, endTime:$end, limit:100) {
      data nextPageTimestamp
    }
  } }
}
"""
DEFERRED_ERRORS = {'budget_wait', 'rate_limit', 'admission_busy'}
DAY_MS = 86400 * 1000
REPORT_OVERLAP_MS = 3 * DAY_MS


class PtrWclClient(SpecDetailBase):
    def __init__(self):
        super().__init__(None, None)


def _object(value):
    return value if isinstance(value, dict) else {}


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _request_state(client):
    quota_exhausted = bool(getattr(client, '_wcl_quota_exhausted', False))
    error = getattr(client, '_wcl_last_error', '') or ('quota_exhausted' if quota_exhausted else 'request_failed')
    deferred = error in DEFERRED_ERRORS or quota_exhausted
    return error, deferred


def _report_data(data):
    return _object(_object(data).get('reportData'))


def _region(report):
    region = report.get('region')
    if isinstance(region, dict):
        region = region.get('slug') or region.get('compactName')
    return _text(region).lower()[:16]


def _fight_defaults(raw, config, report_start, region):
    encounter = integer(raw.get('encounterID'))
    level = integer(raw.get('keystoneLevel'))
    elapsed = integer(raw.get('keystoneTime'))
    bonus = integer(raw.get('keystoneBonus'))
    eligible, par = evaluate_fight_timed(encounter, level, elapsed, bonus,
                                        min_keystone_level=config.min_keystone_level,
                                        timers=config.dungeon_timers_json)
    if raw.get('kill') is False:
        elapsed = iron_docks_fallback_time_ms(
            raw, par_time_ms=par, min_keystone_level=config.min_keystone_level,
        )
        eligible = elapsed is not None
    if not eligible or encounter is None or encounter <= 0:
        return None
    start, end = numeric(raw.get('startTime')), numeric(raw.get('endTime'))
    if start is None or start < 0:
        raise ValueError('invalid_fight_start')
    timer = (config.dungeon_timers_json or DEFAULT_PTR_DUNGEON_TIMERS).get(str(encounter))
    if not isinstance(timer, dict):
        timer = {}
    return dict(zone_id=config.zone_id, encounter_id=encounter, keystone_level=level,
                dungeon_name=(timer.get('name_zh') or _text(raw.get('name')))[:120],
                keystone_time_ms=elapsed, par_time_ms=par, keystone_bonus=bonus, is_timed=True,
                rating=numeric(raw.get('rating')), region=region, report_start_ms=int(report_start),
                fight_started_at=datetime.fromtimestamp((report_start + start) / 1000, tz=dt_timezone.utc),
                duration_ms=round(end - start) if end is not None and end > start else None)


def _discovery_page(rows, config):
    candidates = []
    watermark = None
    for row in rows:
        report = _object(row)
        zone = _object(report.get('zone')).get('id')
        if zone is not None and integer(zone) != config.zone_id:
            continue
        code, start = _text(report.get('code')), numeric(report.get('startTime'))
        fights = report.get('fights')
        if not code or len(code) > 50 or not start or start < 0 or not isinstance(fights, list):
            raise ValueError('invalid_report')
        watermark = max(watermark or 0, int(start))
        region = _region(report)
        for raw in fights:
            if not isinstance(raw, dict):
                raise ValueError('invalid_fight')
            defaults = _fight_defaults(raw, config, start, region)
            if defaults is None:
                continue
            fight_id = integer(raw.get('id'))
            if fight_id is None or fight_id <= 0:
                raise ValueError('invalid_fight_id')
            candidates.append((code, fight_id, defaults))
    return candidates, watermark


def _store_fight(code, fight_id, defaults, *, dry_run):
    scope = PtrMplusFight.objects.filter(report_code=code, fight_id=fight_id)
    if dry_run:
        return not scope.exists()
    with transaction.atomic():
        fight, created = scope.select_for_update().get_or_create(
            report_code=code, fight_id=fight_id, defaults=defaults)
        if not created and fight.zone_id == defaults['zone_id']:
            fields = [field for field, value in defaults.items()
                      if value not in (None, '') and getattr(fight, field) in (None, '')]
            for field in fields:
                setattr(fight, field, defaults[field])
            if fields:
                fight.save(update_fields=[*fields, 'updated_at'])
        return created


def discover_zone_reports(client, config, *, lookback_days=None, max_pages=DISCOVERY_MAX_PAGES,
                          now=None, dry_run=False):
    now = now if now is not None else timezone.now()
    end = int(now.timestamp() * 1000)
    if lookback_days is None and config.last_report_watermark_ms is not None:
        start = config.last_report_watermark_ms - REPORT_OVERLAP_MS
    else:
        start = end - (7 if lookback_days is None else lookback_days) * DAY_MS
    variables = dict(zoneId=config.zone_id, startTime=max(0, start), endTime=end)
    summary = dict(pages=0, reports=0, eligible=0, discovered=0, complete=False,
                   deferred=False, reason='', watermark_ms=config.last_report_watermark_ms)
    latest = None
    seen_reports, seen_fights = set(), set()
    for page in range(1, max_pages + 1):
        data = client._wcl_graphql(DISCOVERY_QUERY, {**variables, 'page': page})
        if not data:
            summary['reason'], summary['deferred'] = _request_state(client)
            return summary
        envelope = _object(_report_data(data).get('reports'))
        rows, more = envelope.get('data'), envelope.get('has_more_pages')
        if (not isinstance(rows, list) or not isinstance(more, bool)
                or envelope.get('current_page', page) != page):
            summary['reason'] = 'invalid_report_page'
            return summary
        try:
            candidates, watermark = _discovery_page(rows, config)
        except (ValueError, OverflowError, OSError) as exc:
            summary['reason'] = str(exc)[:120]
            return summary
        if watermark is not None and watermark > end:
            summary['reason'] = 'report_after_window'
            return summary
        if watermark is not None:
            latest = max(latest or 0, watermark)
        seen_reports.update(_text(_object(row).get('code')) for row in rows)
        summary.update(pages=page, reports=len(seen_reports))
        for code, fight_id, defaults in candidates:
            if (code, fight_id) in seen_fights:
                continue
            seen_fights.add((code, fight_id))
            summary['eligible'] += 1
            summary['discovered'] += _store_fight(code, fight_id, defaults, dry_run=dry_run)
        if not more:
            summary['complete'] = True
            break
    if not summary['complete']:
        summary['reason'] = 'page_limit'
    elif latest is not None and latest > (config.last_report_watermark_ms or 0):
        if not dry_run:
            PtrMplusConfig.objects.filter(pk=config.pk).filter(
                Q(last_report_watermark_ms__lt=latest) | Q(last_report_watermark_ms__isnull=True)
            ).update(last_report_watermark_ms=latest, updated_at=now)
            config.refresh_from_db(fields=['last_report_watermark_ms'])
        summary['watermark_ms'] = latest if dry_run else config.last_report_watermark_ms
    return summary


def _combatant_events(client, fight, report, end_time):
    """分页集齐开场人物证据后才允许写入共享事实。"""
    events = []
    cursor = None
    for page in range(20):
        envelope = _object(report.get('combatants'))
        rows, next_cursor = envelope.get('data'), envelope.get('nextPageTimestamp')
        if not isinstance(rows, list) or 'nextPageTimestamp' not in envelope:
            raise ValueError('invalid_combatant_page')
        events.extend(rows)
        if next_cursor is None:
            return events
        next_cursor = numeric(next_cursor)
        if (next_cursor is None or end_time is None or not 0 <= next_cursor <= end_time
                or (cursor is not None and next_cursor <= cursor)):
            raise ValueError('invalid_combatant_cursor')
        if page == 19:
            break
        cursor = next_cursor
        data = client._wcl_graphql(COMBATANT_PAGE_QUERY, dict(
            code=fight.report_code, fightId=fight.fight_id, start=cursor, end=end_time))
        if not data:
            return None
        report = _object(_report_data(data).get('report'))
    raise ValueError('combatant_page_limit')


def _spec(actor, damage, event):
    spec_id = integer(event.get('specID'))
    if spec_id in SPEC_IDENTITY_MAP:
        return SPEC_IDENTITY_MAP[spec_id]
    icon = _text(damage.get('icon'))
    _, _, suffix = icon.partition('-')
    return canonical_class_spec(actor.get('subType'), suffix or icon)


HEALING_QUERY = """
query PtrHealing($code:String!, $fightId:Int!) {
  reportData { report(code:$code) {
    fights(fightIDs:[$fightId]) { id encounterID startTime endTime }
    healing: table(fightIDs:[$fightId], dataType:Healing)
  } }
}
"""


def _healing(report, duration):
    table = _object(_object(report.get('healing')).get('data'))
    elapsed = numeric(table.get('totalTime', duration))
    if not elapsed or elapsed <= 0 or not isinstance(table.get('entries'), list):
        return {}
    result = {}
    for row in table['entries']:
        actor = integer(_object(row).get('id'))
        total = integer(_object(row).get('total'))
        if not actor or total is None or total < 0:
            continue
        active = numeric(row.get('activeTime')) or elapsed
        result[actor] = dict(total_healing=total, hps=total * 1000 / elapsed,
                             active_hps=total * 1000 / (active if active > 0 else elapsed))
    return result


def backfill_healing(config, limit, dry_run, client=None, *, after_id=0):
    fights = PtrMplusFight.objects.filter(
        zone_id=config.zone_id, fetch_status='fetched', pk__gt=after_id,
        samples__role='healer', samples__hps__isnull=True,
    ).distinct().order_by('pk')
    result = dict(pending=fights.count(), updated=0, skipped=0, deferred=False, last_id=after_id)
    if dry_run:
        return result
    client = client or PtrWclClient()
    for fight in fights[:limit]:
        data = client._wcl_graphql(HEALING_QUERY, dict(code=fight.report_code, fightId=fight.fight_id))
        if not data:
            reason, deferred = _request_state(client)
            if deferred or reason == 'authentication':
                result.update(deferred=True, reason=reason)
                break
        result['last_id'] = fight.pk
        report = _object(_report_data(data).get('report'))
        remote = next((r for r in report.get('fights') or []
                       if isinstance(r, dict) and integer(r.get('id')) == fight.fight_id
                       and integer(r.get('encounterID')) == fight.encounter_id), {})
        start, end = numeric(remote.get('startTime')), numeric(remote.get('endTime'))
        valid = start is not None and end is not None and end > start
        values = _healing(report, end - start) if valid else {}
        with transaction.atomic():
            rows = list(fight.samples.select_for_update().filter(hps__isnull=True, actor_id__in=values))
            if not any(row.role == 'healer' for row in rows):
                result['skipped'] += 1
                continue
            for row in rows:
                for field, amount in values[row.actor_id].items():
                    setattr(row, field, amount)
            PtrMplusSample.objects.bulk_update(rows, ['total_healing', 'hps', 'active_hps'])
            result['updated'] += 1
    return result


def _participants(fight, report, remote_fight, events):
    actors = _object(report.get('masterData')).get('actors')
    friendlies = remote_fight.get('friendlyPlayers')
    damage = _object(_object(report.get('damage')).get('data'))
    entries = damage.get('entries')
    if not all(isinstance(rows, list) for rows in (actors, friendlies, entries)):
        raise ValueError('invalid_player_roster')
    roster = {actor_id for value in friendlies if (actor_id := integer(value)) is not None and actor_id > 0}
    start, end = numeric(remote_fight.get('startTime')), numeric(remote_fight.get('endTime'))
    duration = end - start if start is not None and end is not None and end > start else fight.duration_ms
    healing = _healing(report, duration)
    total_time = numeric(damage.get('totalTime')) or duration
    if not total_time or total_time <= 0:
        raise ValueError('invalid_damage_duration')
    # 表格包含宠物、其他战斗角色时，按已核验的本场友方玩家 ID 归属。
    player_rows = {integer(row.get('id')): row for row in actors if isinstance(row, dict)
                   and row.get('type') == 'Player' and integer(row.get('id')) in roster}
    damage_rows = {integer(row.get('id')): row for row in entries if isinstance(row, dict)
                   and integer(row.get('id')) in player_rows}
    combatants = {}
    for event in events:
        if not isinstance(event, dict):
            raise ValueError('invalid_combatant_event')
        actor_id = integer(event.get('sourceID'))
        if actor_id not in player_rows:
            continue
        if event.get('fight') is not None and integer(event['fight']) != fight.fight_id:
            raise ValueError('combatant_fight_mismatch')
        if actor_id in combatants and event != combatants[actor_id]:
            raise ValueError('duplicate_combatant')
        combatants[actor_id] = event
    samples, facts, evidence = [], [], []
    for actor_id, actor in sorted(player_rows.items()):
        event = combatants.get(actor_id, {})
        entry = damage_rows.get(actor_id, {})
        spec = _spec(actor, entry, event)
        name, realm = _text(actor.get('name')), _text(actor.get('server'))
        if not name or name.casefold() == 'anonymous' or spec not in SPEC_ROLE:
            continue
        total = integer(entry.get('total', 0))
        active_time = numeric(entry.get('activeTime')) or 0
        if total is None or total < 0:
            raise ValueError('invalid_player_damage')
        dps = total * 1000 / total_time
        item_level = numeric(entry.get('itemLevel') or event.get('itemLevel') or event.get('ilvl'))
        event = {**event, 'sourceID': actor_id, 'fight': fight.fight_id,
                 'source': {'id': actor_id, 'name': name, 'server': realm}}
        evidence.append(event)
        if integer(event.get('specID')) in SPEC_IDENTITY_MAP:
            facts.append(event)
        samples.append(PtrMplusSample(
            fight=fight, actor_id=actor_id, class_name=spec[0], spec_name=spec[1], role=SPEC_ROLE[spec],
            character_name=name[:80], realm=realm[:80], region=fight.region or _region(report),
            **healing.get(actor_id, {}),
            total_damage=total, dps=dps, active_dps=total * 1000 / active_time if active_time > 0 else dps,
            item_level=item_level if item_level and item_level > 0 else None,
            has_combatant_info=actor_id in combatants,
        ))
    return samples, facts, evidence


def _finish_fight(fight, status, now, *, reason='', samples=(), facts=(), evidence=()):
    with transaction.atomic():
        current = PtrMplusFight.objects.select_for_update().get(pk=fight.pk)
        if current.fetch_status != 'pending':
            return dict(status='skipped', samples=0, reason='')
        if status == 'fetched':
            wcl_combatant_store.persist_events(fight.report_code, {fight.fight_id: facts}, fetched_at=now)
            observations = []
            for event in evidence:
                usage = event['consumables']
                weapon = wcl_combatant_store.weapon_consumables(event.get('gear'))
                if weapon is not None:
                    usage['weapon'] = weapon
                observations.append(WclConsumableObservation(
                    report_code=fight.report_code, fight_id=fight.fight_id,
                    actor_id=event['sourceID'], payload=usage, fetched_at=now,
                ))
            WclConsumableObservation.objects.bulk_create(observations, ignore_conflicts=True)
            unique_fields = ['fight', 'actor_id'] if connection.features.supports_update_conflicts_with_target else None
            PtrMplusSample.objects.bulk_create(
                samples, update_conflicts=True, unique_fields=unique_fields,
                update_fields=['class_name', 'spec_name', 'role', 'character_name', 'realm', 'region',
                               'total_healing', 'hps', 'active_hps',
                               'total_damage', 'dps', 'active_dps', 'item_level', 'has_combatant_info', 'updated_at'],
            )
            current.detail_fetched_at = now
        current.fetch_status = status
        current.last_error = reason[:120]
        current.save(update_fields=['fetch_status', 'last_error', 'detail_fetched_at', 'updated_at'])
    return dict(status=status, samples=len(samples), reason=reason)


def _detail_failure(client, fight, now):
    reason, deferred = _request_state(client)
    if deferred:
        return dict(status='deferred', samples=0, reason=reason)
    if reason == 'authentication':
        return dict(status='halted', samples=0, reason=reason)
    return _finish_fight(fight, 'permission' if reason == 'permission' else 'error', now, reason=reason)


def fetch_fight_detail(client, fight, *, now=None):
    now = now if now is not None else timezone.now()
    if not PtrMplusFight.objects.filter(pk=fight.pk, fetch_status='pending', is_timed=True).exists():
        return dict(status='skipped', samples=0, reason='')
    variables = dict(code=fight.report_code, fightId=fight.fight_id, filter=wcl_consumables.EVENT_FILTER)
    data = client._wcl_graphql(DETAIL_QUERY, variables)
    if not data:
        return _detail_failure(client, fight, now)
    report = _object(_report_data(data).get('report'))
    code, zone = report.get('code'), _object(report.get('zone')).get('id')
    if (code is not None and code != fight.report_code) or (zone is not None and integer(zone) != fight.zone_id):
        return _finish_fight(fight, 'error', now, reason='report_identity_mismatch')
    fights = report.get('fights')
    if not isinstance(fights, list):
        return _finish_fight(fight, 'error', now, reason='invalid_fight_response')
    remote = next((item for item in fights if isinstance(item, dict)
                   and integer(item.get('id')) == fight.fight_id), None)
    if remote is None:
        return _finish_fight(fight, 'empty', now, reason='fight_missing')
    if integer(remote.get('encounterID')) != fight.encounter_id:
        return _finish_fight(fight, 'error', now, reason='encounter_mismatch')
    try:
        events = _combatant_events(client, fight, report, numeric(remote.get('endTime')))
        if events is None:
            return _detail_failure(client, fight, now)
        samples, facts, evidence = _participants(fight, report, remote, events)
        if not samples:
            return _finish_fight(fight, 'empty', now, reason='no_valid_players')
        completed = wcl_consumables.fetch_usage(client, fight.report_code, [fight.fight_id], evidence, report)
        if completed is None:
            return _detail_failure(client, fight, now)
        return _finish_fight(fight, 'fetched', now, samples=samples, facts=facts, evidence=completed)
    except ValueError as exc:
        return _finish_fight(fight, 'error', now, reason=str(exc)[:120])


def fetch_pending_fight_details(client, config, *, max_fights=120, dry_run=False, now=None):
    rows = list(PtrMplusFight.objects.filter(
        zone_id=config.zone_id, fetch_status='pending', is_timed=True, keystone_level__gte=config.min_keystone_level,
    ).order_by('-keystone_level', '-fight_started_at', 'pk')[:max_fights])
    summary = dict(pending=len(rows), attempted=0, fetched=0, samples=0, permission=0,
                   empty=0, error=0, skipped=0, deferred=False, reason='')
    if dry_run:
        return summary
    for fight in rows:
        result = fetch_fight_detail(client, fight, now=now)
        summary['attempted'] += 1
        status = result['status']
        if status in ('deferred', 'halted'):
            summary.update(deferred=status == 'deferred', reason=result['reason'])
            break
        summary[status] += 1
        summary['samples'] += result['samples']
    return summary


def sync_ptr_mplus(*, client=None, lookback_days=None, max_pages=DISCOVERY_MAX_PAGES, max_fights=120,
                  skip_discover=False, skip_details=False, dry_run=False, now=None,
                  sync_items=True, max_items=DEFAULT_ITEM_LIMIT):
    now = now if now is not None else timezone.now()
    config = get_ptr_mplus_config(persist=not dry_run)
    summary = dict(enabled=config.enabled, zone_id=config.zone_id, dry_run=dry_run,
                   synced_at=now.isoformat(), discovery={}, details={}, deferred=False, spec_count=0)
    if not config.enabled:
        return summary
    client = client if client is not None else PtrWclClient()
    if not skip_discover:
        summary['discovery'] = discover_zone_reports(
            client, config, lookback_days=lookback_days, max_pages=max_pages, now=now, dry_run=dry_run)
    if not skip_details and not summary['discovery'].get('deferred'):
        summary['details'] = fetch_pending_fight_details(
            client, config, max_fights=max_fights, dry_run=dry_run, now=now)
    summary['deferred'] = bool(summary['discovery'].get('deferred') or summary['details'].get('deferred'))
    samples = PtrMplusSample.objects.filter(fight__zone_id=config.zone_id, fight__is_timed=True,
                                          fight__fetch_status='fetched',
                                          fight__keystone_level__gte=config.min_keystone_level)
    from django.db.models import Q
    samples = samples.filter(Q(role='healer', hps__isnull=False) | (~Q(role='healer') & Q(dps__gt=0)))
    if config.cutoff_at is not None:
        samples = samples.filter(fight__fight_started_at__gte=config.cutoff_at)
    summary['spec_count'] = samples.values('class_name', 'spec_name').distinct().count()
    if not dry_run:
        if sync_items:
            summary['items'] = sync_ptr_mplus_items(config, limit=max_items)
        config.last_synced_at = now
        config.last_sync_summary = summary
        config.save(update_fields=['last_synced_at', 'last_sync_summary', 'updated_at'])
    return summary

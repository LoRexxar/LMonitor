"""Bounded Raider.IO character activity collection and network-free projection.

Only four raw modules are stored, once per season/region/realm/name. Profile
gear/talents remain the existing monitor's responsibility. Missing modules do
not erase last-good facts; source identity and current-season gates are strict.
"""
import logging
import math
import re
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit

import requests
from django.conf import settings
from django.db import DatabaseError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from botend.constants.wow import CLASS_SPEC_MAP, RAID_ZONE_CN
from botend.models import PlayerSpecTopPlayer, RaiderIOCharacterActivity, SeasonMeta
from botend.raiderio_identity import RAIDERIO_WEB_HOSTS, activity_identity_digest, normalized_name
from botend.services.player_external_links import build_player_external_links
from botend.wow_i18n import cn_dungeon_from_slug, cn_spec_from_slug

MODULES = {
    'best_runs': 'mythic_plus_best_runs',
    'recent_runs': 'mythic_plus_recent_runs',
    'dungeon_counts': 'mythic_plus_dungeon_run_counts',
    'raid_progression': 'raid_progression',
}
TTL = timedelta(hours=24)
REFRESH_META = 'activity_refresh_meta'


def _module_fresh(row, field, now, raid_scope=None):
    """按各模块自己的成功时钟判断，不把其他模块的新请求视为失效。"""
    meta = row.payload_json.get(REFRESH_META, {})
    if field in meta.get('pending', {}):
        return False
    try:
        stamp = _date(row.module_fetched_at.get(field))
    except (ValueError, TypeError):
        return False
    if not stamp or not timedelta(0) <= now - stamp < TTL:
        return False
    # 旧记录或未经过本采集器的新尝试，仍需保守识别保留的旧值。
    if (meta.get('attempted_at') != (row.last_attempt_at.isoformat() if row.last_attempt_at else None)
            and row.last_attempt_at and stamp < row.last_attempt_at):
        return False
    if field != 'raid_progression':
        return isinstance(row.payload_json.get(field), list)
    from botend.services.player_raid_progression import META, progress_complete
    if raid_scope is False or not isinstance(row.payload_json.get(field), dict):
        return False
    raid_meta = row.payload_json.get(META, {})
    return (progress_complete(raid_scope, row.payload_json[field])
            and raid_meta.get('complete') is not False
            and (not raid_scope or raid_meta.get('scope_fingerprint') == raid_scope['fingerprint']))


def _module_deadline(row, field, now, raid_scope):
    pending = row.payload_json.get(REFRESH_META, {}).get('pending', {})
    if field in pending:
        try:
            return _date(pending[field]) or now
        except (ValueError, TypeError):
            return now
    if _module_fresh(row, field, now, raid_scope):
        return _date(row.module_fetched_at[field]) + TTL
    return now


def _schedule_activity(row, now, raid_scope):
    """完成状态来自完整缓存；下次领取由最早的模块到期或重试时间决定。"""
    row.status = 'ready' if all(_module_fresh(row, field, now, raid_scope)
                              for field in MODULES.values()) else 'partial'
    row.next_attempt_at = min(
        now + timedelta(hours=1) if field == 'raid_progression' and raid_scope is False
        else _module_deadline(row, field, now, raid_scope)
        for field in MODULES.values())


def mplus_modules_ready(row):
    """检查大秘境模块有效性，不依赖团本进度是否完整。

    未补齐的模块不能借用保留旧值冒充成功，其他模块仍按自己的时钟复用。
    """
    now = timezone.now()
    if (row.status not in ('ready', 'partial') or row.last_error or not row.fetched_at
            or not timedelta(0) <= now - row.fetched_at <= TTL):
        return False
    for module, field in MODULES.items():
        if module == 'raid_progression':
            continue
        if not _module_fresh(row, field, now):
            return False
    return True


def activity_fields(rio_season, raid_slugs=None, *, modules=None):
    raid = 'raid_progression:' + (':'.join(sorted(set(raid_slugs))) if raid_slugs is not None else 'current-tier')
    fields = dict(zip(MODULES.values(), ('mythic_plus_best_runs:all', 'mythic_plus_recent_runs',
                  f'mythic_plus_dungeon_run_counts:{rio_season}',
                  raid if raid_slugs is None or raid_slugs else '')))
    selected = set(MODULES.values() if modules is None else modules)
    return ','.join([value for field, value in fields.items() if field in selected and value]
                    + ['mythic_plus_scores_by_season:current'])


def player_identity(player):
    if str(player.profile_url or '').strip():
        from botend.services.player_external_links import raiderio_url_identity
        identity = raiderio_url_identity(player)
        if identity is None or identity['realm_slug'].lower() == 'anonymous':
            return None
        return {**identity, 'character_name': normalized_name(identity['character_name'])}
    links = build_player_external_links(player)
    link = next((link for link in links if link['key'] == 'raiderio'), None)
    if not link:
        return None
    parts = [unquote(part) for part in urlsplit(link['url']).path.strip('/').split('/')]
    if parts[2].lower() == 'anonymous':
        return None
    return {'region': parts[1], 'realm_slug': parts[2], 'character_name': normalized_name(parts[3])}


def _date(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError('invalid timestamp')
    parsed = parse_datetime(value)
    if parsed is None or timezone.is_naive(parsed):
        raise ValueError('invalid timestamp')
    return parsed


def _number(value, *, integer=False):
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int if integer else (int, float)):
        raise ValueError('invalid numeric fact')
    if value < 0 or not math.isfinite(value):
        raise ValueError('invalid numeric fact')


def _run_url(value, season):
    if not isinstance(value, str):
        raise ValueError('missing run URL')
    parsed = urlsplit(value)
    parts = parsed.path.strip('/').split('/')
    if (parsed.scheme != 'https' or parsed.netloc not in RAIDERIO_WEB_HOSTS
            or len(parts) != 3 or parts[:2] != ['mythic-plus-runs', season]
            or not re.fullmatch(r'[0-9]+(?:-[a-zA-Z0-9-]+)?', parts[2])
            or parsed.query or parsed.fragment):
        raise ValueError('wrong run scope')


def validate_profile_identity(data, identity):
    """Gate both profile and activity publication on the same source identity."""
    if not isinstance(data, dict):
        raise ValueError('invalid envelope')
    source = SimpleNamespace(region=data.get('region'), realm=data.get('realm'),
                             character_name=data.get('name'), profile_url=data.get('profile_url'))
    if not data.get('profile_url') or player_identity(source) != identity:
        raise ValueError('wrong character identity')


def validate_payload(data, identity, season, *, modules=None):
    """Validate before publication. Return only activity facts, never profile gear."""
    validate_profile_identity(data, identity)
    scores = data.get('mythic_plus_scores_by_season')
    if (not isinstance(scores, list) or len(scores) != 1 or not isinstance(scores[0], dict)
            or scores[0].get('season') != season.rio_season):
        raise ValueError('wrong current season')
    updated = _date(data.get('last_crawled_at'))
    from botend.services.player_raid_progression import bound_scope
    try:
        raid_scope = bound_scope(season)
    except (ValueError, KeyError, TypeError):
        raid_scope = False
    facts = {}
    for module, field in MODULES.items():
        if modules is not None and field not in modules:
            continue
        if module == 'raid_progression' and raid_scope is False:
            continue
        if field not in data or data[field] is None:
            continue
        value = data[field]
        expected = dict if module == 'raid_progression' else list
        if not isinstance(value, expected):
            raise ValueError('invalid module')
        if len(value) > (10 if module == 'recent_runs' else 100):
            raise ValueError('unbounded module')
        if module == 'raid_progression' and raid_scope:
            expected_raids = {r['slug']: len(r['boss_ids']) for r in raid_scope['raids']}
            value = {slug: item for slug, item in value.items() if slug in expected_raids}
            if any(not isinstance(item, dict) or type(item.get('total_bosses')) is not int
                   or item['total_bosses'] != expected_raids[slug] for slug, item in value.items()):
                raise ValueError('invalid physical raid total')
        rows = value.values() if isinstance(value, dict) else value
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError('invalid row')
            if module in ('best_runs', 'recent_runs'):
                if not isinstance(row.get('dungeon'), str) or not row['dungeon']:
                    raise ValueError('missing dungeon')
                if row.get('mythic_level') is None or row.get('clear_time_ms') is None:
                    raise ValueError('missing run facts')
                for key in ('mythic_level', 'clear_time_ms', 'par_time_ms', 'num_keystone_upgrades'):
                    _number(row.get(key), integer=True)
                _number(row.get('score'))
                _date(row.get('completed_at'))
                _run_url(row.get('url'), season.rio_season)
                spec = row.get('spec')
                if spec is not None and not isinstance(spec, dict):
                    raise ValueError('invalid run spec')
                for text in ((spec or {}).get('slug'), (spec or {}).get('name'), row.get('role')):
                    if text is not None and not isinstance(text, str):
                        raise ValueError('invalid run label')
            elif module == 'dungeon_counts':
                if not isinstance(row.get('dungeon'), str) or not row['dungeon']:
                    raise ValueError('missing dungeon')
                for key in ('zone_id', 'season_runs_total', 'season_runs_timed'):
                    _number(row.get(key), integer=True)
                total, timed = row.get('season_runs_total'), row.get('season_runs_timed')
                if total is not None and timed is not None and timed > total:
                    raise ValueError('inconsistent counts')
            else:
                total = row.get('total_bosses')
                _number(total, integer=True)
                for key in ('normal_bosses_killed', 'heroic_bosses_killed', 'mythic_bosses_killed'):
                    _number(row.get(key), integer=True)
                    if total is not None and row.get(key) is not None and row[key] > total:
                        raise ValueError('inconsistent raid progress')
        facts[field] = value
    return facts, updated


class ActivityCollector:
    """One batch; 429 stops every subsequent request, including forced retries."""
    def __init__(self, transport=None, proxies=None, *, defer_enrichment=False):
        self.transport = transport or requests.get
        cfg = getattr(settings, 'REQUEST_CONFIG', {})
        self.proxies = proxies if proxies is not None else cfg.get('proxies') if cfg.get('enable_proxy') else None
        self.stopped = False
        self.defer_enrichment = defer_enrichment
        from botend.services.raiderio_run_roster import RosterCollector
        self.roster_collector = RosterCollector(transport=self.transport, proxies=self.proxies)

    def refresh(self, player, season, *, force=False, include_profile=False, refresh_ready=False):
        if self.stopped:
            return {'status': 'batch_stopped'}
        identity = player_identity(player)
        if not identity:
            return {'status': 'unresolved'}
        if not season.is_active or not season.rio_season or player.season_id != season.pk:
            return {'status': 'wrong_season'}
        from botend.services.player_raid_progression import (
            bound_scope, merge_progress, source_is_older, seed_source_clock, progress_complete, progress_meta, META)
        try:
            raid_scope = bound_scope(season)
            raid_slugs = [r['slug'] for r in raid_scope['raids']] if raid_scope else None
        except (ValueError, TypeError, KeyError):
            raid_scope, raid_slugs = False, []
        now = timezone.now()
        with transaction.atomic():
            row, _ = RaiderIOCharacterActivity.objects.get_or_create(
                season=season, identity_digest=activity_identity_digest(**identity), defaults=identity)
            row = RaiderIOCharacterActivity.objects.select_for_update().get(pk=row.pk)
            starting_raid_clock = row.module_fetched_at.get('raid_progression')
            deferred = None
            requested = []
            if row.next_attempt_at and row.next_attempt_at > now:
                if row.status == 'fetching':
                    deferred = 'busy'
                elif not (force or (refresh_ready and row.status == 'ready')):
                    deferred = 'fresh' if row.status == 'ready' else 'backoff'
            if deferred is None:
                requested = [field for field in MODULES.values()
                             if not (field == 'raid_progression' and raid_scope is False)
                             and (force or (refresh_ready and row.status == 'ready')
                                  or _module_deadline(row, field, now, raid_scope) <= now)]
                if not requested:
                    _schedule_activity(row, now, raid_scope)
                    row.save(update_fields=['status', 'next_attempt_at'])
                    deferred = 'fresh' if row.status == 'ready' else 'backoff'
            # A profile refresh can reuse the transport even when activity is fresh;
            # only due activity fields are attached, never another activity request.
            collect_activity = deferred is None
            if collect_activity:
                row.status = 'fetching'
                row.last_attempt_at = now
                row.next_attempt_at = now + timedelta(minutes=2)
                pending = dict(row.payload_json.get(REFRESH_META, {}).get('pending', {}))
                pending.update({field: row.next_attempt_at.isoformat() for field in requested})
                row.payload_json[REFRESH_META] = {'attempted_at': now.isoformat(), 'pending': pending}
                row.save(update_fields=['status', 'last_attempt_at', 'next_attempt_at', 'payload_json'])
        if deferred and not include_profile:
            return self._refresh_rosters({'status': deferred, 'activity_id': row.pk}, row, season, player)
        fields = activity_fields(season.rio_season, raid_slugs, modules=requested) if collect_activity else ''
        if include_profile:
            fields = ','.join(filter(None, ('gear,talents', fields)))
        result = {'activity_id': row.pk, 'requested_modules': requested}
        error, retry_seconds = '', None
        try:
            response = self.transport('https://raider.io/api/v1/characters/profile',
                params={'region': identity['region'], 'realm': identity['realm_slug'],
                        'name': player.character_name, 'fields': fields},
                timeout=25, headers={'User-Agent': 'Mozilla/5.0'}, proxies=self.proxies)
            if response.status_code == 429:
                self.stopped = True
                error = 'rate_limited'
                try:
                    retry_seconds = max(60, min(86400, int(response.headers.get('Retry-After', 3600))))
                except (ValueError, TypeError):
                    retry_seconds = 3600
            elif response.status_code != 200:
                error = f'http_{response.status_code}'
            else:
                data = response.json()
                validate_profile_identity(data, identity)
                # Profile freshness is independent of activity validity/season.
                # Retain the verified profile even if activity publication fails.
                if include_profile:
                    result['profile_payload'] = data
                if not collect_activity:
                    return self._refresh_rosters({**result, 'status': deferred}, row, season, player)
                facts, updated = validate_payload(data, identity, season, modules=requested)
        except (ValueError, TypeError, KeyError, AttributeError):
            error = 'invalid_payload'
        except requests.RequestException:
            error = 'transport_error'
        if not collect_activity:
            return {**result, 'status': error}
        with transaction.atomic():
            current = RaiderIOCharacterActivity.objects.select_for_update().get(pk=row.pk)
            if current.last_attempt_at != now or current.status != 'fetching':
                return {**result, 'status': 'superseded'}
            pending = dict(current.payload_json.get(REFRESH_META, {}).get('pending', {}))
            if error:
                current.failure_count += 1
                current.status = 'error'
                current.last_error = error
                current.next_attempt_at = timezone.now() + timedelta(seconds=(retry_seconds or min(21600, 300 * 2 ** min(current.failure_count - 1, 6))))
                pending.update({field: current.next_attempt_at.isoformat() for field in requested})
                current.payload_json[REFRESH_META] = {'attempted_at': now.isoformat(), 'pending': pending}
            else:
                # Merge the freshly locked payload: independent raid_first_kills
                # and mythic_plus_scored_history retain their own clocks/leases.
                stamp = timezone.now()
                completed = set(facts)
                seed_source_clock(current)
                if raid_scope and 'raid_progression' in requested and 'raid_progression' not in facts:
                    current.payload_json[META] = {**current.payload_json.get(META, {}),
                        'status': 'partial', 'complete': False,
                        'next_attempt_at': (stamp + timedelta(hours=1)).isoformat()}
                if 'raid_progression' in facts:
                    raid_complete = progress_complete(raid_scope, facts['raid_progression'])
                    if not raid_complete:
                        completed.discard('raid_progression')
                    try:
                        latest_scope = bound_scope(SeasonMeta.objects.get(pk=season.pk))
                    except (ValueError, TypeError, KeyError):
                        latest_scope = False
                    if (current.module_fetched_at.get('raid_progression') != starting_raid_clock
                            or latest_scope != raid_scope or source_is_older(current, updated)):
                        facts.pop('raid_progression')
                        completed.discard('raid_progression')
                    else:
                        current.payload_json[META] = progress_meta(current.payload_json.get(META, {}),
                            raid_scope, updated, stamp, raid_complete)
                        facts['raid_progression'] = merge_progress(current.payload_json.get('raid_progression'), facts['raid_progression'])
                current.payload_json = {**current.payload_json, **facts}
                current.module_fetched_at = {**current.module_fetched_at, **{key: stamp.isoformat() for key in facts}}
                if facts:
                    current.fetched_at = stamp
                    current.source_updated_at = updated
                for field in requested:
                    if field in completed:
                        pending.pop(field, None)
                    else:
                        pending[field] = (stamp + timedelta(hours=1)).isoformat()
                current.payload_json[REFRESH_META] = {'attempted_at': now.isoformat(), 'pending': pending}
                current.failure_count = 0
                current.last_error = ''
                _schedule_activity(current, stamp, raid_scope)
            current.save()
        result['status'] = error or current.status
        return self._refresh_rosters(result, current, season, player)

    def _refresh_rosters(self, result, row, season, player):
        # Only published local references: failed incoming activity never leaks
        # new runs. Run TTL/lease is independent of activity/profile freshness.
        # Called outside the activity transaction, and never during its busy lease.
        if self.stopped or result['status'] == 'busy':
            return result
        if self.defer_enrichment:
            from botend.services.character_enrichment import enqueue_enrichment
            result['enrichment_queued'] = enqueue_enrichment(row, season, player)
            return result
        # Maintain only explicitly enrolled raid pilots; never expand to all players.
        # Its lease/TTL live inside the module, independent of M+ and profile clocks.
        if result['status'] in ('ready', 'fresh', 'partial') and 'raid_first_kills' in row.payload_json:
            try:
                from botend.services.player_raid_observation_sources import refresh_raid_sources
                raid = refresh_raid_sources(player, transport=self.transport)
                result['raid_first_kills'] = raid
                if raid['status'] == 'rate_limited':
                    self.stopped = True
                    return result
            except Exception as exc:
                logging.getLogger(__name__).warning('Raider.IO raid enrichment failed (%s)', type(exc).__name__)
                result['raid_first_kills'] = {'status': 'enrichment_error'}
        runs = row.payload_json.get('mythic_plus_best_runs')
        if not isinstance(runs, list) or not runs:
            return result
        try:
            result['roster_results'] = self.roster_collector.refresh_best_runs(runs, season.rio_season)
        except Exception:
            # Roster persistence/transport must not discard verified gear/talents.
            logging.getLogger(__name__).exception('Raider.IO roster enrichment failed')
            result['roster_results'] = [{'status': 'enrichment_error'}]
        finally:
            if self.roster_collector.stopped:
                self.stopped = True
        return result


def top20_candidates(season, *, class_name=None, spec_name=None, limit=None):
    """Scalar Top20 IDs first; never scan historical profile JSON for candidates."""
    ids = []
    for cls, specs in CLASS_SPEC_MAP.items():
        if class_name and cls != class_name:
            continue
        for spec in specs:
            if spec_name and spec != spec_name:
                continue
            ids.extend(PlayerSpecTopPlayer.objects.filter(season_id=season.pk,
                class_name=cls, spec_name=spec, rank__gte=1, rank__lte=20)
                .order_by('rank', 'pk').values_list('pk', flat=True)[:20])
    candidates, keyed = [], {}
    fields = ('id', 'season_id', 'region', 'realm', 'character_name', 'profile_url', 'rank')
    for player in PlayerSpecTopPlayer.objects.filter(pk__in=ids).only(*fields).order_by('pk'):
        identity = player_identity(player)
        key = tuple(identity.values()) if identity else ('unresolved', player.pk)
        if key not in keyed:
            candidate = {'player': player, 'player_ids': [], 'identity': identity}
            keyed[key] = candidate
            candidates.append(candidate)
        keyed[key]['player_ids'].append(player.pk)
    return candidates[:limit] if limit is not None else candidates


def maintained_candidates(season):
    """活动维护同时覆盖有效绑定，跨专精和重复绑定按身份只刷新一次。"""
    from botend.services.player_maintenance_scope import active_bindings
    candidates = top20_candidates(season)
    keyed = {tuple(c['identity'].values()): c for c in candidates if c['identity']}
    bindings = active_bindings().filter(player__season_id=season.pk).select_related('player').only(
        'identity_digest', 'player_id', 'player__id', 'player__season_id', 'player__region',
        'player__realm', 'player__character_name', 'player__profile_url', 'player__rank')
    for binding in bindings:
        player = binding.player
        value = player_identity(player)
        if value is None or activity_identity_digest(**value) != binding.identity_digest:
            continue
        key = tuple(value.values())
        if key not in keyed:
            candidate = {'player': player, 'player_ids': [], 'identity': value}
            keyed[key] = candidate
            candidates.append(candidate)
        if player.pk not in keyed[key]['player_ids']:
            keyed[key]['player_ids'].append(player.pk)
    return candidates


def _activity_deadline(row):
    # next_attempt_at is the collector's authoritative lease/retry/TTL clock.
    # Legacy ready rows without that clock may still have a fresh publication.
    return row['next_attempt_at'] or (
        row['fetched_at'] + TTL if row['status'] == 'ready' and row['fetched_at'] else None)


def _activity_metadata(season, digests):
    return {row['identity_digest']: row for row in RaiderIOCharacterActivity.objects.filter(
        season=season, identity_digest__in=digests).values(
            'id', 'identity_digest', 'status', 'last_error', 'next_attempt_at', 'fetched_at')}


def _rate_limit_deadline(result, metadata, season):
    """Read only the exact causal 429 clock; TTLs are not source backoff.

    A concurrent replacement/missing clock cannot establish retry permission.
    The caller persists that uncertainty and fails closed, rather than inventing
    a delay or borrowing the profile's unrelated ready TTL.
    """
    if result['status'] == 'rate_limited':
        row = metadata.get(result['identity_digest'])
        if row and row['id'] == result.get('activity_id') and row['last_error'] == 'rate_limited':
            return row['next_attempt_at']
    for roster in result.get('roster_results') or []:
        if roster['status'] == 'rate_limited':
            from botend.models import RaiderIORunRoster
            return RaiderIORunRoster.objects.filter(rio_season=season.rio_season,
                run_id=roster.get('run_id'), last_error='rate_limited').values_list(
                    'next_attempt_at', flat=True).first()
    if (result.get('raid_first_kills') or {}).get('status') == 'rate_limited':
        clock = RaiderIOCharacterActivity.objects.filter(pk=result.get('activity_id'),
            season=season, identity_digest=result['identity_digest'],
            payload_json__raid_first_kills__last_error='rate_limited').values_list(
                'payload_json__raid_first_kills__next_attempt_at', flat=True).first()
        return _date(clock)
    return None


def refresh_due_top20_activity(season, *, limit=100, collector=None,
                               rate_limited_until=None, rate_limit_clock_error='', should_continue=None):
    """仅维护到期的Top20与有效绑定活动身份，不抓取人物详情或运行AI。

    Candidate discovery is bounded per canonical spec before identity deduplication.
    The lightweight snapshot is scheduling advice only: refresh() rechecks the
    original row lease/backoff under lock and retains its existing CAS/publication
    and roster budgets. Fresh candidates never enter refresh(), whose fresh branch
    can otherwise perform independent enrichment HTTP.

    ``due`` is the initial snapshot; ``remaining_due`` is a new metadata read of
    that same candidate identity set after the batch (not a global ready claim).
    Deferred candidates and collector race outcomes remain visible instead of
    being counted as ready; attempted counts collector invocations, not HTTP.
    ``rate_limited_until`` is the causal source's persisted retry deadline (not
    the activity TTL). A task-level gate blocks all HTTP until then; missing or
    replaced causal clocks produce a durable, explicit fail-closed diagnostic.
    """
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('activity batch limit must be 1..100')
    active = list(SeasonMeta.objects.filter(is_active=True).values('id', 'rio_season')[:2])
    if (season is None or not season.is_active or not season.rio_season
            or len(active) != 1 or active[0]['id'] != season.pk
            or active[0]['rio_season'] != season.rio_season):
        raise ValueError('activity maintenance requires the unique active Raider.IO season')
    candidates = maintained_candidates(season)
    keyed = {activity_identity_digest(**candidate['identity']): candidate
             for candidate in candidates if candidate['identity']}
    summary = dict(candidates=len(candidates), unresolved=len(candidates) - len(keyed),
        due=0, selected=0, attempted=0, ready=0, partial=0, fresh=0, fresh_race=0,
        busy=0, backoff=0, error=0, roster_error=0, raid_error=0,
        remaining_due=0, stopped=False, stop='', states={}, module_requests={}, results=[])
    now = timezone.now()
    metadata = _activity_metadata(season, keyed)
    due = []
    for digest, candidate in keyed.items():
        row = metadata.get(digest)
        deadline = _activity_deadline(row) if row else None
        if deadline and deadline > now:
            state = 'busy' if row['status'] == 'fetching' else 'fresh' if row['status'] == 'ready' else 'backoff'
            summary[state] += 1
            continue
        due.append((deadline, digest, candidate))
    # Missing/unclocked rows first, then oldest deadline; identity breaks ties,
    # not the iteration order of specs or representative player primary keys.
    due.sort(key=lambda item: (item[0] is not None, item[0] or now, item[1]))
    summary['due'] = len(due)
    selected = due[:limit]
    summary['selected'] = len(selected)
    if rate_limit_clock_error or (rate_limited_until and rate_limited_until > now):
        summary.update(selected=0, remaining_due=len(due), stopped=True, stop='rate_limited',
            rate_limited_until=rate_limited_until.isoformat() if rate_limited_until else None,
            rate_limit_clock_error=rate_limit_clock_error)
        return summary
    collector = collector if collector is not None else ActivityCollector()
    deferred_module_states = {'ready', 'fresh', 'busy', 'backoff', 'unavailable', 'private', 'batch_stopped'}
    for _, digest, candidate in selected:
        if collector.stopped:
            break
        if should_continue is not None and not should_continue():
            summary['stop'] = 'budget'
            break
        summary['attempted'] += 1
        try:
            result = collector.refresh(candidate['player'], season, force=False, include_profile=False)
        except Exception:
            logging.getLogger(__name__).exception('Raider.IO due activity refresh failed player_id=%s',
                                                  candidate['player'].pk)
            result = {'status': 'collector_error'}
        state = result['status']
        for field in result.get('requested_modules', []):
            if field in MODULES.values():
                summary['module_requests'][field] = summary['module_requests'].get(field, 0) + 1
        summary['states'][state] = summary['states'].get(state, 0) + 1
        counter = 'fresh_race' if state == 'fresh' else state if state in (
            'ready', 'partial', 'busy', 'backoff', 'unresolved') else 'error'
        summary[counter] += 1
        roster = result.get('roster_results') or []
        raid = result.get('raid_first_kills')
        summary['roster_error'] += sum(r['status'] not in deferred_module_states for r in roster)
        summary['raid_error'] += int(bool(raid and raid['status'] not in deferred_module_states))
        summary['results'].append({'identity_digest': digest, 'player_ids': candidate['player_ids'], **result})
        if collector.stopped:
            summary['stop'] = ('rate_limited' if state == 'rate_limited'
                or any(r['status'] == 'rate_limited' for r in roster)
                or (raid and raid['status'] == 'rate_limited') else 'batch_stopped')
    summary['stopped'] = collector.stopped
    if collector.stopped and not summary['stop']:
        summary['stop'] = 'batch_stopped'
    # Read back exact identities; a competing collector can have won a snapshot
    # candidate, while an exceptional failure may leave it eligible for retry.
    metadata = _activity_metadata(season, keyed)
    finished_at = timezone.now()
    summary['remaining_due'] = sum(
        not metadata.get(digest) or not _activity_deadline(metadata[digest])
        or _activity_deadline(metadata[digest]) <= finished_at for digest in keyed)
    summary.update(rate_limited_until=None, rate_limit_clock_error='')
    if collector.stopped:
        try:
            deadline = _rate_limit_deadline(summary['results'][-1], metadata, season) if summary['results'] else None
            if deadline is None or timezone.is_naive(deadline):
                raise ValueError('missing source clock')
            summary['rate_limited_until'] = deadline.isoformat()
        except (DatabaseError, ValueError, TypeError, KeyError, AttributeError):
            summary['rate_limit_clock_error'] = 'causal_429_clock_missing_or_changed'
    return summary


def _slug(value):
    return re.sub(r'[^a-z0-9]+', '-', value.lower().replace("'", '')).strip('-')


def _percent(timed, total):
    return round(100 * timed / total, 1) if timed is not None and total else None


def _run(row):
    seconds = row['clear_time_ms'] // 1000
    upgrades = row.get('num_keystone_upgrades')
    spec = row.get('spec') or {}
    return {'dungeon_name': cn_dungeon_from_slug(_slug(row['dungeon']), row['dungeon']),
            'level': row['mythic_level'], 'score': row.get('score'),
            'clear_time': f'{seconds // 60:02d}:{seconds % 60:02d}', 'clear_time_ms': row['clear_time_ms'],
            'completed_at': _date(row.get('completed_at')),
            'timed': upgrades > 0 if upgrades is not None else None, 'upgrades': upgrades,
            'spec_label': cn_spec_from_slug(spec.get('slug'), spec.get('name') or '') if spec else '',
            'role_label': {'tank': '坦克', 'healer': '治疗', 'dps': '输出'}.get(row.get('role'), row.get('role') or ''),
            'url': row['url']}


def project_player_activity(player):
    """Read-only, local ORM + source facts; no source discovery on page opens."""
    season = SeasonMeta.objects.filter(pk=player.season_id).first()
    view = {'status': 'pending', 'source_label': 'Raider.IO',
            'season_name': season.season_name if season else '',
            'rio_season': season.rio_season if season else '',
            'fetched_at': None, 'source_updated_at': None,
            **{key: {'status': 'missing', 'rows': []} for key in MODULES}}
    view['dungeon_counts'].update(total=None, timed=None, timed_percent=None)
    from botend.services.player_raid_progression import project_progress
    physical_progress = project_progress(season, {}) if season else None
    if physical_progress is not None:
        view['raid_progression'] = physical_progress
    identity = player_identity(player)
    if not identity or not season:
        view['status'] = 'unavailable'
        return view
    row = RaiderIOCharacterActivity.objects.filter(
        season=season, identity_digest=activity_identity_digest(**identity)).first()
    if not row:
        return view
    view.update(fetched_at=row.fetched_at, source_updated_at=row.source_updated_at)
    if physical_progress is not None:
        view['raid_progression'] = project_progress(season, row.payload_json.get('raid_progression', {}),
                                                   row.payload_json.get('raid_progression_meta'))
    present = set(row.payload_json) & set(MODULES.values())
    if not present:
        view['status'] = 'unavailable' if row.last_error else 'partial' if row.status == 'partial' else 'pending'
        return view
    view['status'] = 'partial' if row.status == 'partial' or len(present) < len(MODULES) else 'ready'
    stamps = [_date(value) for value in row.module_fetched_at.values()]
    if row.last_error or any(stamp and stamp < timezone.now() - TTL for stamp in stamps):
        view['status'] = 'stale'
    for module, field in MODULES.items():
        if field not in present:
            continue
        if module == 'raid_progression' and physical_progress is not None:
            continue
        raw = row.payload_json[field]
        block = view[module]
        block['status'] = 'ready'
        if module in ('best_runs', 'recent_runs'):
            from botend.services.mplus_run_detail import run_detail_url
            block['rows'] = [{**_run(run), 'detail_url': run_detail_url(run.get('url', ''), season.rio_season)} for run in raw]
            if module == 'best_runs':
                from botend.services.raiderio_run_roster import project_run_rosters
                for projected, roster in zip(block['rows'], project_run_rosters(raw, season.rio_season)):
                    projected.update(roster)
        elif module == 'dungeon_counts':
            block['rows'] = [{'dungeon_name': cn_dungeon_from_slug(_slug(item['dungeon']), item['dungeon']),
                'total': item.get('season_runs_total'), 'timed': item.get('season_runs_timed'),
                'timed_percent': _percent(item.get('season_runs_timed'), item.get('season_runs_total'))} for item in raw]
            for key in ('total', 'timed'):
                values = [item[key] for item in block['rows']]
                block[key] = sum(values) if all(value is not None for value in values) else None
            block['timed_percent'] = _percent(block['timed'], block['total'])
        else:
            raid_names = {_slug(name): translated for name, translated in RAID_ZONE_CN.items()}
            block['rows'] = [{'name': raid_names.get(slug, slug), 'total_bosses': item.get('total_bosses'),
                **{diff: item.get(f'{diff}_bosses_killed') for diff in ('normal', 'heroic', 'mythic')}}
                for slug, item in raw.items()]
    return view

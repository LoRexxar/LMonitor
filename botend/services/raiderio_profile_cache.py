"""人物详情增量缓存：资料变化失效、独立复核时钟、失败退避和并发租约。"""
import hashlib
import json
import math
from collections import Counter
from contextlib import nullcontext
from datetime import timedelta
from uuid import uuid4

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from botend.models import RaiderIOProfileCache
from botend.raiderio_identity import activity_identity_digest
from botend.services.player_raiderio_activity import player_identity, validate_profile_identity


def ranking_signal(player):
    """只记录资料变化信号；评分、排名不代表装备或天赋变化。"""
    values = {}
    value = player.get('item_level')
    if type(value) in (int, float) and math.isfinite(value) and value > 0:
        values['item_level'] = value
    if player.get('gear'):
        values['gear'] = sorted(player['gear'], key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=False))
    if player.get('talent_build_code'):
        values['talent_build_code'] = player['talent_build_code']
    return json.dumps({'v': 2, 'fields': values}, sort_keys=True, ensure_ascii=False) if values else ''


def _fields(signal):
    try:
        value = json.loads(signal)
        if value.get('v') == 2 and isinstance(value.get('fields'), dict):
            # 兼容已保存的旧信号，忽略其中的评分；无需清缓存或全量回源。
            return {key: value['fields'][key] for key in ('item_level', 'gear', 'talent_build_code')
                    if key in value['fields']}
        return None
    except (ValueError, TypeError, AttributeError, KeyError):
        return None


def _signal_state(signal, previous):
    current, old = _fields(signal), _fields(previous)
    if current is None or old is None:
        if current is not None:
            return bool(current.get('gear') and current.get('talent_build_code')), False
        return bool(signal and previous is not None and signal != previous), False
    changed = any(key not in old or current[key] != old[key] for key in current)
    strong = all(key in current and key in old for key in ('gear', 'talent_build_code'))
    return changed, strong and not changed


def compact_profile_payload(payload):
    """活动已独立持久化，资料缓存不保存活动、横幅及抓取时间。"""
    return {key: value for key, value in (payload or {}).items()
            if not key.startswith('mythic_plus_') and key not in
            ('raid_progression', 'profile_banner', 'last_crawled_at', 'last_updated_at')}


def _payload_bytes(payload):
    return len(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode())


def maintain_profile_cache(*, apply=False, stale_days=14, limit=500, compact_retained=True,
                           now=None, after=0):
    """按主键扫描一批空闲资料。字节数按紧凑 JSON 估算，不代表物理文件缩容。"""
    if type(stale_days) is not int or stale_days < 4:
        raise ValueError('过期天数必须为至少 4 天的整数')
    if type(limit) is not int or not 1 <= limit <= 5000:
        raise ValueError('每批行数必须为 1 至 5000 的整数')
    now = now or timezone.now()
    cutoff = now - timedelta(days=stale_days)
    stale = (
        Q(season__is_active=False) | Q(fetched_at__lt=cutoff)
        | (Q(fetched_at__isnull=True) & (
            Q(next_attempt_at__lt=cutoff)
            | (Q(next_attempt_at__isnull=True) & (
                Q(lease_expires_at__lt=cutoff) | Q(lease_expires_at__isnull=True, payload={})
            ))
        ))
    )
    idle = RaiderIOProfileCache.objects.exclude(
        Q(lease_expires_at__gt=now) | Q(next_attempt_at__gt=now)
    ).order_by('pk')
    candidates = idle if compact_retained else idle.filter(stale)
    ids = list(candidates.filter(pk__gt=after).values_list('pk', flat=True)[:limit + 1])
    more = len(ids) > limit
    ids = ids[:limit]
    result = dict(kind='raiderio_profile_cache', apply=apply, status='ok', error='',
                  deleted=0, deleted_bytes=0, compacted=0, compacted_bytes_saved=0,
                  has_more=more, next_cursor=ids[-1] if more else 0)
    if not ids:
        return result

    # 首次只取候选主键。锁定读取时重新检查租约、退避及过期条件，不锁关联赛季。
    with transaction.atomic() if apply else nullcontext():
        rows = idle.filter(pk__in=ids).only('payload').annotate(stale=stale)
        if apply:
            rows = rows.select_for_update(of=('self',))
        expired = []
        for row in rows.iterator(chunk_size=100):
            if row.stale:
                expired.append(row.pk)
                result['deleted_bytes'] += _payload_bytes(row.payload)
            elif compact_retained and isinstance(row.payload, dict):
                compact = compact_profile_payload(row.payload)
                if compact != row.payload:
                    result['compacted'] += 1
                    result['compacted_bytes_saved'] += _payload_bytes(row.payload) - _payload_bytes(compact)
                    if apply:
                        row.payload = compact
                        row.save(update_fields=['payload'])
        result['deleted'] = len(expired)
        if apply and expired:
            RaiderIOProfileCache.objects.filter(pk__in=expired).delete()
    return result


def _scope(season):
    return hashlib.sha256(json.dumps([season.pk, season.rio_season, season.game_build], sort_keys=True).encode()).hexdigest()


class ProfileCache:
    def __init__(self):
        self.counts = Counter()

    def get(self, player, season, fetch, *, signal='', signal_scope='', required_after=None):
        identity = player_identity(player)
        if not season.is_active or player.season_id != season.pk:
            self.counts['wrong_season'] += 1
            return None
        if (player.realm or '').strip().lower() == 'anonymous':
            self.counts['anonymous'] += 1
            return None
        if not identity:
            self.counts['unresolved'] += 1
            return fetch()
        now = timezone.now()
        scope = _scope(season)
        owner = uuid4().hex
        with transaction.atomic():
            row, _ = RaiderIOProfileCache.objects.select_for_update().get_or_create(
                season=season, identity_digest=activity_identity_digest(**identity))
            signals = row.ranking_signals or {}
            previous = signals.get(signal_scope)
            # 不同专精的历史榜单信号不可互相比对，否则同一角色会反复失效。
            changed, strong = _signal_state(signal, previous)
            # 不完整或未知信号仍每天复核；完整信号且真实响应重复一致才逐步延长。
            ttl = timedelta(days=1 + min(row.unchanged_count, 2) if strong else 1)
            if row.scope_token != scope:
                changed = True
            if (row.payload and row.fetched_at and not changed
                    and (required_after is None or row.fetched_at >= required_after)
                    and timedelta(0) <= now - row.fetched_at < ttl):
                if signal and previous != signal:
                    row.ranking_signals = {**signals, signal_scope: signal}
                    row.save(update_fields=['ranking_signals'])
                self.counts['hit'] += 1
                return compact_profile_payload(row.payload)
            if ((row.lease_expires_at and row.lease_expires_at > now)
                    or (row.next_attempt_at and row.next_attempt_at > now)):
                self.counts['deferred'] += 1
                return None
            row.lease_owner = owner
            row.lease_expires_at = now + timedelta(minutes=5)
            row.save(update_fields=['lease_owner', 'lease_expires_at'])
        self.counts['request'] += 1
        payload = None
        owned = True
        try:
            candidate = fetch()
            validate_profile_identity(candidate, identity)
            payload = compact_profile_payload(candidate)
        except (ValueError, TypeError, KeyError, AttributeError):
            payload = None
        finally:
            with transaction.atomic():
                # 请求超过租约时，旧行可能已被回收，不能重新发布过期结果。
                row = RaiderIOProfileCache.objects.select_for_update().filter(pk=row.pk).first()
                owned = row is not None and row.lease_owner == owner
                if owned:
                    row.lease_owner = ''
                    row.lease_expires_at = None
                    if payload:
                        row.unchanged_count = (min(2, row.unchanged_count + 1)
                            if row.scope_token == scope and row.payload
                            and compact_profile_payload(row.payload) == payload else 0)
                        row.scope_token = scope
                        row.payload = payload
                        row.fetched_at = timezone.now()
                        if signal:
                            row.ranking_signals = {**(row.ranking_signals or {}), signal_scope: signal}
                        row.failure_count = 0
                        row.next_attempt_at = None
                    else:
                        self.counts['failed'] += 1
                        row.failure_count += 1
                        row.next_attempt_at = timezone.now() + timedelta(
                            hours=min(24, 2 ** min(row.failure_count - 1, 5)))
                    row.save()
        return payload if owned else None

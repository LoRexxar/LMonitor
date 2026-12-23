# -*- coding: utf-8 -*-
"""
人物榜采集器
从 Raider.IO 获取每个专精榜单玩家数据，从 Battle.net 补充前排玩家属性面板
"""

import math
import time
import unicodedata
from types import SimpleNamespace

from django.utils import timezone
from django.db import IntegrityError, transaction
from django.db.models import IntegerField, Value

from botend.controller.plugins.portal.SpecDetailBase import SpecDetailBase
from botend.models import SeasonMeta, PlayerSpecTopPlayer
from botend.constants.wow import CLASS_SPEC_MAP
from botend.wow.talents.build_code import TalentBuildCodeDecoder
from botend.wow.talents.view_model import build_talent_view_model
from botend.wow.talents.service import TalentBuildCodeService
from botend.services.player_profile_storage import compact_player_talents

from utils.log import logger


class SpecDetailPlayerMonitor(SpecDetailBase):
    PLAYER_RANKING_LIMIT = 20
    PROFILE_ENRICH_LIMIT = 20
    RANKING_SAMPLE_BACKFILL_LIMIT = 100
    PROFILE_LOOKUP_BATCH_SIZE = 100
    # Ranking reconciliation never consumes profile content. Keep every field
    # read by identity matching, differential updates and retry detection loaded
    # together so deferred attributes cannot turn this index into N+1 queries.
    PEAK_RANKING_INDEX_FIELDS = (
        'id', 'region', 'realm', 'character_name', 'class_name',
        'rank', 'score', 'last_updated',
    )
    PROFILE_UPDATE_FIELDS = (
        # Rank/score are owned exclusively by the short peak-ranking writer.
        # Include neither in daily updates nor insert-conflict recovery.
        'class_name', 'faction', 'race', 'gender', 'guild_name',
        'realm_rank', 'avatar_url', 'profile_url', 'achievement_points', 'item_level',
        'gear_json', 'talents_json', 'talent_build_code', 'stats_json',
        'stats_crawl_status',
    )

    DEFAULT_GEAR_SLOTS = [
        'head', 'neck', 'shoulder', 'shirt', 'chest', 'waist', 'legs', 'feet',
        'wrist', 'hands', 'finger1', 'finger2', 'trinket1', 'trinket2',
        'back', 'main_hand', 'off_hand', 'tabard',
    ]

    def __init__(self, req, task):
        super().__init__(req, task)

    def scan(self, url):
        import requests
        from collections import Counter
        counts, seconds = Counter(), Counter()
        with requests.Session() as session:
            def get(endpoint, **kwargs):
                kind = ('battlenet' if '/statistics' in endpoint else
                        'roster' if 'run-details' in endpoint else
                        'ranking' if '/rankings/' in endpoint else 'profile_activity')
                started = time.monotonic()
                counts[kind] += 1
                try:
                    return session.get(endpoint, **kwargs)
                finally:
                    seconds[kind] += time.monotonic() - started
            from botend.services.character_enrichment import guarded_get
            self._http_get = lambda endpoint, **kwargs: guarded_get(get, endpoint, **kwargs)
            try:
                return self._scan_daily(url)
            finally:
                logger.info(f'[SpecDetailPlayer] phase=http_summary requests={dict(counts)} seconds={dict(seconds)}')
                del self._http_get

    def _scan_daily(self, url):
        logger.info("[SpecDetailPlayer] 开始采集人物榜")
        started = time.monotonic()
        from botend.services.raiderio_profile_cache import ProfileCache
        from botend.services.player_daily_checkpoint import DailyProgress
        self._profile_cache, self._activity_collector = ProfileCache(), None
        season = SeasonMeta.objects.filter(is_active=True).first()
        if not season:
            from botend.controller.plugins.portal.SpecDetailSeasonMonitor import SpecDetailSeasonMonitor
            SpecDetailSeasonMonitor(self.req, self.task).scan('')
            season = SeasonMeta.objects.filter(is_active=True).first()
        if not season or not season.rio_season:
            logger.error('[SpecDetailPlayer] 缺少活跃赛季或Raider.IO赛季')
            return False
        plan = {'classes': CLASS_SPEC_MAP, 'ranking_limit': self.PLAYER_RANKING_LIMIT,
                'source_contract': 'top20-full-wcl-statistics-separate-v1'}
        progress = DailyProgress(self.task, season, plan)
        if progress.complete:
            logger.info('[SpecDetailPlayer] 当天同范围检查点已完成，跳过重复运行')
            return True
        refreshed_identities = set()
        total_inserted = 0
        required = []
        for class_name, specs in CLASS_SPEC_MAP.items():
            for spec_name in specs:
                key = f'{class_name}/{spec_name}'
                profiles_key = key + ':profiles'
                required.append(profiles_key)
                pending_profiles = progress.pending_profiles(profiles_key)
                saved = progress.stages.get(profiles_key, pending_profiles or {})
                total_inserted += saved.get('players', 0)
                refreshed_identities.update(saved.get('identities', []))
                if progress.done(profiles_key):
                    logger.info(f'[SpecDetailPlayer] phase=checkpoint_reuse spec={key}')
                    continue
                progress.check_scope()
                from botend.services.player_normalization_cache import normalization_batch
                with normalization_batch(season.id, class_name, spec_name) as normalization:
                    before_counts = self._profile_cache.counts.copy()
                    spec_started = time.monotonic()
                    if not progress.done(profiles_key):
                        waiting = []
                        if pending_profiles:
                            from botend.services.player_daily_resume import restore
                            players, waiting = restore(self, season, class_name, spec_name,
                                                       pending_profiles['remaining'])
                            logger.info(f'[SpecDetailPlayer] phase=profile_resume {key} '
                                        f'ready={len(players)} waiting={len(waiting)}')
                        else:
                            players = self._fetch_top_players(class_name, spec_name, season.rio_season)
                        fetched = time.monotonic()
                        logger.info(f'[SpecDetailPlayer] phase=daily_fetch_enrich {key} seconds={fetched-spec_started:.3f} players={len(players)}')
                        if players:
                            progress.check_scope()
                            count, identities, failures = self._write_daily_profiles(season, class_name, spec_name, players)
                            total_inserted += sum(not p.get('_profile_refresh_failed') for p in players)
                            refreshed_identities.update(identities)
                            progress.record_profiles(profiles_key, players, identities,
                                previous=pending_profiles, waiting=waiting)
                        logger.info(f'[SpecDetailPlayer] phase=daily_profile_write {key} seconds={time.monotonic()-fetched:.3f}')
                    logger.info(f'[SpecDetailPlayer] 专精 {key} 耗时 {time.monotonic()-spec_started:.1f}s，详情缓存统计 '
                                f'{dict(self._profile_cache.counts-before_counts)}')
                logger.info(f"[SpecDetailPlayer] phase=normalization_cache {key} hits={normalization['hits']} builds={normalization['builds']}")
                time.sleep(0.2)
        from botend.services.character_enrichment import enqueue_battlenet_profiles
        enqueue_battlenet_profiles(season, PlayerSpecTopPlayer.objects.filter(
            season_id=season.pk, rank__gte=1, rank__lte=self.PLAYER_RANKING_LIMIT).exclude(region='cn').only(
                'id', 'season_id', 'region', 'realm', 'character_name', 'rank'))
        progress.mark('battlenet-enqueued')
        from botend.services.character_bindings import refresh_bound_characters
        binding_failures = []
        bound_count = refresh_bound_characters(self, season, refreshed_identities,
            completed={key.split(':', 1)[1] for key in progress.stages if key.startswith('binding:')},
            on_complete=lambda digest: progress.mark('binding:' + digest), on_failure=binding_failures.append,
            defer_stats=True, respect_backoff=True)
        complete = all(progress.done(key) for key in required) and not binding_failures
        progress.finish(complete, failed_bindings=binding_failures)
        logger.info(f'[SpecDetailPlayer] 人物采集耗时 {time.monotonic()-started:.1f}s，详情缓存统计 '
                    f'{dict(self._profile_cache.counts)}，完成={complete}，人物={total_inserted}，绑定={bound_count}')
        return complete

    def _write_daily_profiles(self, season, class_name, spec_name, players):
        """先计算内容，再用短事务读取最新行并写入差异；不持有旧排名和属性快照。"""
        total_inserted, failures = 0, sum(bool(p.get('_profile_refresh_failed')) for p in players)
        refreshed_identities = set()
        for player in players:
            if player.get('_profile_refresh_failed') or player.get('_profile_refresh_unavailable'):
                player['_daily_values'] = {}
                continue
            try:
                defaults = {
                    'faction': player.get('faction'),
                    'race': player.get('race'),
                    'gender': player.get('gender'),
                    'guild_name': player.get('guild_name'),
                    'realm_rank': player.get('realm_rank'),
                    'avatar_url': player.get('avatar_url'),
                    'profile_url': player.get('profile_url'),
                    'achievement_points': player.get('achievement_points'),
                    'item_level': player.get('item_level'),
                    'gear_json': self._normalize_gear_list(player.get('gear', [])),
                    'talent_build_code': player.get('talent_build_code', '') or TalentBuildCodeService.extract_build_code(
                        talents_json=player.get('talents', [])
                    ),
                    'talents_json': self._normalize_talent_nodes(
                        player.get('talents', []),
                        class_name,
                        spec_name,
                    ),
                    'last_updated': timezone.now(),
                }
                player['_daily_values'] = defaults
            except Exception:
                failures += 1
                player['_profile_refresh_failed'], player['_daily_values'] = True, {}
                logger.exception('[SpecDetailPlayer] 资料预处理失败')
        with transaction.atomic():
            existing_map = self._load_profiles_for_identities(
                season.id, spec_name,
                ((p.get('region'), p.get('realm'), p.get('name')) for p in players), for_update=True,
            )
            for player in players:
                try:
                    region = player.get('region', '')
                    realm = player.get('realm', '')
                    character_name = player.get('name', '')
                    row_key = self._profile_identity_key(region, realm, character_name)
                    if row_key is None:
                        raise ValueError('来源人物身份不完整')

                    existing = existing_map.get(row_key)
                    stats_json = existing.stats_json if existing and existing.stats_json else {}
                    stats_status = existing.stats_crawl_status if existing else 0

                    defaults = dict(player['_daily_values'])
                    defaults.update(stats_json=stats_json, stats_crawl_status=stats_status)
                    if player.get('_profile_refresh_failed') or player.get('_profile_refresh_unavailable'):
                        # A failed source is not empty content or a successful
                        # initialization. Short-task ranks may already be newer.
                        defaults = {} if existing else {'last_updated': None}
                    self._preserve_complete_talents_when_new_payload_is_downgrade(existing, defaults, class_name, spec_name)
                    if existing:
                        defaults['class_name'] = class_name
                        self._save_changed_profile(existing, defaults)
                    else:
                        profile = PlayerSpecTopPlayer(
                            season_id=season.id,
                            region=(region or '').strip().lower(),
                            realm=(realm or '').strip(),
                            character_name=(character_name or '').strip(),
                            class_name=class_name,
                            spec_name=spec_name,
                        )
                        for field, value in defaults.items():
                            setattr(profile, field, value)
                        existing_map[row_key] = self._save_profile_safely(profile)
                    total_inserted += 1
                    if not (player.get('_profile_refresh_failed') or player.get('_profile_refresh_unavailable')):
                        from botend.services.player_raiderio_activity import player_identity
                        from botend.raiderio_identity import activity_identity_digest
                        identity = player_identity(SimpleNamespace(region=region, realm=realm,
                            character_name=character_name, profile_url=player.get('profile_url')))
                        if identity:
                            refreshed_identities.add(activity_identity_digest(**identity))
                except Exception as e:
                    failures += 1
                    player['_profile_refresh_failed'] = True
                    from botend.models import MonitorTaskLeaseLost
                    from django.db import DatabaseError
                    if isinstance(e, (MonitorTaskLeaseLost, DatabaseError)):
                        raise
                    logger.warning(f"[SpecDetailPlayer] 插入失败 {player.get('name')}: {e}")

        return total_inserted, refreshed_identities, failures

    # 需要覆盖的地区列表
    REGIONS = ['us', 'eu', 'tw', 'kr', 'cn']

    def _fetch_top_players(self, class_name, spec_name, season):
        """从 Raider.IO 获取全球榜单玩家，优先使用世界榜。"""
        self._activity_season = SeasonMeta.objects.filter(is_active=True, rio_season=season).first()
        players = self._fetch_world_top_players(class_name, spec_name, season)

        if len(players) < self.PLAYER_RANKING_LIMIT:
            logger.warning(
                f"[SpecDetailPlayer] world 榜单不足 {self.PLAYER_RANKING_LIMIT} 条，回退到多地区聚合: {class_name}/{spec_name}"
            )
            players = self._fetch_top_players_from_regions(class_name, spec_name, season)

        self._reuse_saved_profiles(players[:self.PROFILE_ENRICH_LIMIT], class_name, spec_name)
        # 只有前排玩家需要补充装备/天赋/属性等昂贵 profile 数据；race/faction 在榜单响应里已包含。
        self._enrich_talents(players[:self.PROFILE_ENRICH_LIMIT])

        return players

    def _reuse_saved_profiles(self, players, class_name, spec_name):
        """榜单缺项先复用已有同身份资料，保留原始信号供来源缓存独立判断。"""
        from copy import deepcopy
        from botend.services.raiderio_profile_cache import ranking_signal
        started = time.monotonic()
        if self._activity_season is None:
            return
        saved = self._load_profiles_for_identities(self._activity_season.pk, spec_name,
            ((p.get('region'), p.get('realm'), p.get('name')) for p in players))
        reused = 0
        for player in players:
            player['_ranking_signal'] = ranking_signal(player)
            row = saved.get(self._profile_identity_key(player.get('region'), player.get('realm'), player.get('name')))
            if row is None or row.class_name != class_name:
                continue
            reused += 1
            if not player.get('gear'):
                player['gear'] = deepcopy(row.gear_json or [])
                player['_reused_gear'] = bool(player['gear'])
            incoming = player.get('talent_build_code') or ''
            if not incoming or incoming == row.talent_build_code:
                if not incoming:
                    player['talent_build_code'] = row.talent_build_code
                    player['_reused_code'] = True
                if not self._has_display_ready_talents(player.get('talents')):
                    player['talents'] = deepcopy(row.talents_json or [])
                    player['_reused_talents'] = bool(player['talents'])
            # CN没有详情复核请求：用轻量榜单版本检测避免已有资料永久冻结。
            player['_local_recheck'] = (str(player.get('region', '')).lower() == 'cn'
                and bool(player.get('_reused_gear') or player.get('_reused_talents')))
            for field in ('faction', 'race', 'gender', 'guild_name', 'realm_rank', 'avatar_url',
                          'profile_url', 'achievement_points', 'item_level'):
                if player.get(field) in (None, ''):
                    player[field] = getattr(row, field)
        logger.info(f'[SpecDetailPlayer] phase=profile_reuse {class_name}/{spec_name} '
                    f'players={len(players)} reused={reused} seconds={time.monotonic()-started:.3f}')

    def _fetch_world_top_players(self, class_name, spec_name, season):
        """直接抓取 Raider.IO 世界榜。"""
        data = self.fetch_raiderio_top(
            class_name, spec_name, season, region='world', limit=self.PLAYER_RANKING_LIMIT, page=0
        )
        if not data:
            return []

        rankings = data.get('rankings', {}) or {}
        ranked_characters = rankings.get('rankedCharacters', []) if isinstance(rankings, dict) else []

        result = []
        for r in ranked_characters[:self.PLAYER_RANKING_LIMIT]:
            player = self._build_player_from_ranking(class_name, spec_name, r)
            if player:
                result.append(player)
        return result

    def _fetch_top_players_from_regions(self, class_name, spec_name, season):
        """兜底策略：按地区抓取第一页，再按分数聚合。"""
        all_players = []

        for region in self.REGIONS:
            data = self.fetch_raiderio_top(
                class_name, spec_name, season, region=region, limit=self.PLAYER_RANKING_LIMIT, page=0
            )
            if not data:
                continue

            rankings = data.get('rankings', {}) or {}
            ranked_characters = rankings.get('rankedCharacters', []) if isinstance(rankings, dict) else []

            for r in ranked_characters:
                player = self._build_player_from_ranking(class_name, spec_name, r)
                if player:
                    all_players.append(player)

            time.sleep(0.3)  # 限速

        all_players.sort(key=lambda p: p.get('score', 0) or 0, reverse=True)
        return all_players[:self.PLAYER_RANKING_LIMIT]

    def preload_peak_rankings(self, *, rio_season, class_name, spec_name, rankings):
        """高频本地阶段：身份占位、排名/分数/离榜、展示投影；禁止人物补采。"""
        started = time.monotonic()
        season = SeasonMeta.objects.filter(is_active=True, rio_season=rio_season).first()
        if not season:
            logger.warning(f"[SpecDetailPlayer] 预载跳过，无匹配赛季: {rio_season}")
            return {'new': 0, 'updated': 0, 'departed': 0}

        initialized = 0
        updated = 0
        departed = 0
        with transaction.atomic():
            # Historical profiles can be large and numerous. Lock only current
            # ranks here; returning/new identities use the unique-key probe below.
            # idx_peak_current_rank keeps NULL-rank history out of this scan.
            existing_rows = list(PlayerSpecTopPlayer.objects.select_for_update().only(
                *self.PEAK_RANKING_INDEX_FIELDS,
            ).filter(
                season_id=season.id,
                class_name=class_name,
                spec_name=spec_name,
                rank__isnull=False,
            ))
            existing_map = {
                self._profile_identity_key(row.region, row.realm, row.character_name): row
                for row in existing_rows
            }
            existing_map.pop(None, None)

            current_keys = set()
            current_ids = set()
            for index, ranking in enumerate((rankings or [])[:self.PLAYER_RANKING_LIMIT]):
                player = self._build_player_from_ranking(class_name, spec_name, ranking, include_profile=False)
                if not player:
                    continue
                key = self._profile_identity_key(player.get('region'), player.get('realm'), player.get('name'))
                if not key or key in current_keys:
                    continue
                current_keys.add(key)
                rank = index + 1
                profile = existing_map.get(key)
                if profile:
                    if profile.pk in current_ids:
                        continue
                    current_ids.add(profile.pk)
                    updated += int(self._save_changed_profile(profile, {
                        'rank': rank,
                        'score': player.get('score'),
                    }))
                else:
                    # Match the DB unique key, including its case/accent rules,
                    # without class (historical misclassification is repairable).
                    # get_or_create retains this lock on its conflict retry too.
                    profile, created = PlayerSpecTopPlayer.objects.select_for_update().only(
                        *self.PEAK_RANKING_INDEX_FIELDS,
                    ).get_or_create(
                        season_id=season.id,
                        region=(player.get('region') or '').strip().lower(),
                        realm=(player.get('realm') or '').strip(),
                        character_name=(player.get('name') or '').strip(),
                        spec_name=spec_name,
                        defaults={
                            'class_name': class_name,
                            'rank': rank,
                            'score': player.get('score'),
                            'faction': player.get('faction'),
                            'race': player.get('race'),
                            'gender': player.get('gender'),
                            'guild_name': player.get('guild_name'),
                            'realm_rank': player.get('realm_rank'),
                            'avatar_url': player.get('avatar_url'),
                            'profile_url': player.get('profile_url'),
                            'achievement_points': player.get('achievement_points'),
                            'item_level': player.get('item_level'),
                            'stats_crawl_status': 0,
                            'last_updated': None,
                        },
                    )
                    if profile.pk in current_ids:
                        continue
                    current_ids.add(profile.pk)
                    if created:
                        initialized += 1
                    else:
                        light_updates = {
                            'rank': rank,
                            'score': player.get('score'),
                        }
                        # 数据库唯一键不含职业；只修正 canonical 身份，不覆盖人物内容。
                        if profile.class_name != class_name:
                            light_updates['class_name'] = class_name
                        updated += int(self._save_changed_profile(profile, light_updates))

            # Database collation can equate names that Python NFKD does not.
            # Reconcile departures by persisted ID, not a second identity test.
            for profile in existing_rows:
                if profile.pk in current_ids:
                    continue
                profile.rank = None
                profile.save(update_fields=['rank'])
                departed += 1

        # Daily scan already owns profile/activity (including roster maintenance)
        # and current-ranked Battle.net refresh, with their existing TTL/backoff.
        reconciled = time.monotonic()
        from botend.controller.plugins.portal.SpecDetailAggregationMonitor import SpecDetailAggregationMonitor
        SpecDetailAggregationMonitor.refresh_leaderboard_projection(
            season.id, class_name, spec_name,
        )

        logger.info(
            f"[SpecDetailPlayer] 巅峰榜预载 {class_name}/{spec_name}: "
            f"new={initialized}, initialized=0, updated={updated}, departed={departed} "
            f"phase=short_local reconcile_seconds={reconciled - started:.3f} "
            f"projection_seconds={time.monotonic() - reconciled:.3f}"
        )
        return {
            'new': initialized,
            'initialized': 0,
            'updated': updated,
            'departed': departed,
        }

    def _backfill_ranking_sample_profiles(self, season_id, class_name, spec_name, limit=100):
        """兼容旧调用：WCL统计样本不再创建、刷新或排队采集个人资料。"""
        return 0

    def _add_profile_rows_to_sample_map(self, sample_map, rows):
        for row in rows:
            key = self._profile_identity_key(row.get('region'), row.get('realm'), row.get('character_name'))
            if key and key not in sample_map:
                sample_map[key] = row

    @staticmethod
    def _normalize_identity_part(value):
        value = (value or '').strip().lower()
        if not value:
            return ''
        normalized = unicodedata.normalize('NFKD', value)
        return ''.join(ch for ch in normalized if not unicodedata.combining(ch))

    @classmethod
    def _profile_identity_key(cls, region, realm, character_name):
        region = cls._normalize_identity_part(region)
        realm = cls._normalize_identity_part(realm)
        character_name = cls._normalize_identity_part(character_name)
        if not region or not realm or not character_name:
            return None
        return region, realm, character_name

    def _save_profile_safely(self, profile):
        try:
            with transaction.atomic():
                profile.save()
            return profile
        except IntegrityError:
            existing = self._find_existing_profile_for_unique_key(profile)
            if not existing:
                raise
            values = {
                field: getattr(profile, field)
                for field in self.PROFILE_UPDATE_FIELDS
            }
            values['last_updated'] = profile.last_updated
            self._save_changed_profile(existing, values)
            profile.id = existing.id
            return existing

    @staticmethod
    def _save_changed_profile(profile, values):
        """只持久化发生实质变化的字段；时间戳本身不触发写入。"""
        changed_fields = [
            field
            for field, value in values.items()
            if field != 'last_updated' and getattr(profile, field) != value
        ]
        # A verified first profile may match every ranking-derived placeholder
        # field. Mark it initialized once, but never refresh a timestamp alone.
        initializing = ('last_updated' in values and values['last_updated'] is not None
                        and profile.last_updated is None)
        if not changed_fields and not initializing:
            return False
        for field in changed_fields:
            setattr(profile, field, values[field])
        if 'last_updated' in values:
            profile.last_updated = values['last_updated']
            changed_fields.append('last_updated')
        profile.save(update_fields=changed_fields)
        return True

    def _find_existing_profile_for_unique_key(self, profile):
        # Let the unique index/collation resolve concurrent inserts too. Class is
        # deliberately absent: a historical class mistake must remain repairable.
        return PlayerSpecTopPlayer.objects.filter(
            season_id=profile.season_id,
            spec_name=profile.spec_name,
            region=profile.region,
            realm=profile.realm,
            character_name=profile.character_name,
        ).first()

    def _load_profiles_for_identities(self, season_id, spec_name, identities, *, for_update=False):
        """Resolve bounded unique keys in SQL, then hydrate only matched IDs.

        UNION ALL retains each input's ordinal: Python accent normalization is
        not MySQL collation (e.g. Straße/Strasse). A Python re-key of an OR-query
        would lose those aliases and could overwrite saved content on insert
        recovery. Each branch is a full unique-key probe, with no class filter.
        Only IDs cross this first query; large JSON is loaded once per DB row.
        Both query size and full-row reads are bounded by actual input, never
        by the number of retained historical profiles in the specialization.
        """
        incoming = {}
        for region, realm, name in identities:
            key = self._profile_identity_key(region, realm, name)
            if key and key not in incoming:
                incoming[key] = ((region or '').strip().lower(),
                                 (realm or '').strip(), (name or '').strip())
        entries = list(incoming.items())
        result, profiles_by_id = {}, {}
        for start in range(0, len(entries), self.PROFILE_LOOKUP_BATCH_SIZE):
            batch = entries[start:start + self.PROFILE_LOOKUP_BATCH_SIZE]
            probes = [
                PlayerSpecTopPlayer.objects.filter(
                    season_id=season_id, spec_name=spec_name,
                    region=region, realm=realm, character_name=name,
                ).order_by().annotate(
                    _incoming_index=Value(index, output_field=IntegerField()),
                ).values_list('_incoming_index', 'pk')
                for index, (_, (region, realm, name)) in enumerate(batch)
            ]
            matches = list(probes[0].union(*probes[1:], all=True))
            missing_ids = {pk for _, pk in matches} - profiles_by_id.keys()
            if missing_ids:
                query = PlayerSpecTopPlayer.objects.select_for_update() if for_update else PlayerSpecTopPlayer.objects.all()
                profiles_by_id.update(query.in_bulk(sorted(missing_ids)))
            for index, pk in matches:
                profile = profiles_by_id.get(pk)
                if profile is not None:
                    result[batch[index][0]] = profile
        return result

    @staticmethod
    def _profile_needs_rio_enrichment(profile):
        if not profile:
            return True
        gear = profile.gear_json or []
        has_profile_gear = any(
            isinstance(item, dict) and (item.get('gems_detail') or item.get('enchants_detail') or item.get('source') == 'raiderio_profile')
            for item in gear
        )
        return not has_profile_gear or not profile.talent_build_code

    def _apply_ranking_row_to_profile(self, profile, row):
        if row.get('faction') is not None and profile.faction in (None, ''):
            profile.faction = str(row.get('faction'))
        if row.get('guild_name') and not profile.guild_name:
            profile.guild_name = row.get('guild_name')
        if row.get('talent_build_code') and not profile.talent_build_code:
            profile.talent_build_code = row.get('talent_build_code')
        if row.get('talents_json') and not profile.talents_json:
            profile.talents_json = self._normalize_talent_nodes(row.get('talents_json'), profile.class_name, profile.spec_name)
        if row.get('gear_json') and not profile.gear_json:
            profile.gear_json = self._normalize_gear_list(row.get('gear_json'))

    @classmethod
    def _preserve_complete_talents_when_new_payload_is_downgrade(cls, existing, defaults, class_name, spec_name):
        """Keep older complete structured talents when a refresh payload regresses.

        Raider.IO/ranking refreshes may contain a valid build code but a stale
        structured talents list that is missing 12.1 apex nodes. If saved as-is,
        the next render can lose the previous complete structured state. Preserve
        the old talents_json only when it has current-spec apex points and the new
        structured payload does not; keep the newer build code because it can be
        decoded by the service with the compatible metadata version.
        """
        if not existing or not isinstance(defaults, dict):
            return False
        old_talents = getattr(existing, 'talents_json', None)
        new_talents = defaults.get('talents_json')
        if not old_talents or not new_talents:
            return False
        if not cls._talents_payload_has_spec_apex_points(old_talents, class_name, spec_name):
            return False
        if cls._talents_payload_has_spec_apex_points(new_talents, class_name, spec_name):
            return False
        defaults['talents_json'] = old_talents
        return True

    @staticmethod
    def _talents_payload_has_spec_apex_points(talents_json, class_name, spec_name):
        try:
            payload = TalentBuildCodeService.build_full_payload(
                class_name=class_name,
                spec_name=spec_name,
                talent_build_code='',
                talents_json=talents_json,
            )
        except Exception:
            return False
        for node in payload or []:
            if not isinstance(node, dict) or not node.get('is_apex_talent'):
                continue
            if int(node.get('points') or 0) > 0:
                return True
        return False

    def _get_activity_collector(self):
        from botend.services.player_raiderio_activity import ActivityCollector
        if not getattr(self, '_activity_collector', None):
            import requests
            from botend.services.character_enrichment import guarded_get
            transport = getattr(self, '_http_get', None)
            if transport is None:
                transport = lambda endpoint, **kwargs: guarded_get(requests.get, endpoint, **kwargs)
            self._activity_collector = ActivityCollector(proxies=self._proxies,
                transport=transport, defer_enrichment=True)
        return self._activity_collector

    def _fetch_profile_with_activity(self, profile, season):
        fetched = False

        def fetch():
            nonlocal fetched
            fetched = True
            try:
                result = self._get_activity_collector().refresh(profile, season, include_profile=True)
            finally:
                time.sleep(0.2)
            if result['status'] == 'unresolved' and (profile.realm or '').lower() != 'anonymous':
                return self.fetch_raiderio_character(profile.region, profile.realm, profile.character_name)
            return result.get('profile_payload')

        payload = self._get_profile_cache().get(
            profile, season, fetch, signal=getattr(profile, '_ranking_signal', ''),
            signal_scope=getattr(profile, '_ranking_scope', ''),
            required_after=getattr(profile, '_profile_required_after', None))
        if not fetched:
            # 详情复用不能冻结活动与队伍成员各自的更新时钟。
            self._get_activity_collector().refresh(profile, season)
        return payload

    def _request_raiderio_character(self, region, realm, name):
        """限速仅发生在实际请求后，缓存命中无需等待。"""
        try:
            return self.fetch_raiderio_character(region, realm, name)
        finally:
            time.sleep(0.2)

    def _get_profile_cache(self):
        if not getattr(self, '_profile_cache', None):
            from botend.services.raiderio_profile_cache import ProfileCache
            self._profile_cache = ProfileCache()
        return self._profile_cache

    def refresh_top20_activity(self, season, class_name, spec_name):
        from botend.services.player_raiderio_activity import top20_candidates
        collector = self._get_activity_collector()
        results = []
        for candidate in top20_candidates(season, class_name=class_name, spec_name=spec_name):
            result = collector.refresh(candidate['player'], season)
            results.append({'player_ids': candidate['player_ids'], **result})
            if collector.stopped:
                break
        return results

    def _enrich_profile_model_from_raiderio(self, profile):
        from botend.services.player_maintenance_scope import maintained
        if not maintained(profile):
            return False
        season = SeasonMeta.objects.filter(pk=profile.season_id, is_active=True).first()
        if season:
            char_data = self._fetch_profile_with_activity(profile, season)
        else:
            return False
        if not char_data:
            return False

        return self._apply_raiderio_profile(profile, char_data)

    def _apply_raiderio_profile(self, profile, char_data):
        """Apply verified profile content for both ranking and account targets."""
        gear_items = self._parse_rio_gear(char_data.get('gear'))
        if gear_items:
            profile.gear_json = self._normalize_gear_list(gear_items)
            item_level = self._coerce_item_level(char_data.get('gear'))
            if item_level:
                profile.item_level = item_level
        profile.achievement_points = char_data.get('achievement_points') or profile.achievement_points
        profile.profile_url = char_data.get('profile_url') or profile.profile_url
        profile.avatar_url = char_data.get('thumbnail_url') or profile.avatar_url
        profile.race = char_data.get('race') or profile.race
        profile.faction = char_data.get('faction') or profile.faction

        talent_build_code = self._extract_rio_talent_build_code(char_data)
        if talent_build_code and TalentBuildCodeDecoder.matches_spec(
            talent_build_code, profile.class_name, profile.spec_name,
        ):
            profile.talent_build_code = talent_build_code
        elif talent_build_code:
            # Raider.IO's character endpoint reports the currently active spec,
            # which may differ from the specialization leaderboard being stored.
            # Ignore that response rather than destroying a previously verified build.
            existing_identity = TalentBuildCodeDecoder.resolve_spec_identity(
                profile.talent_build_code,
            )
            if existing_identity and existing_identity != (profile.class_name, profile.spec_name):
                profile.talent_build_code = ''
                profile.talents_json = []
        elif not profile.talents_json:
            structured = self._parse_rio_talents_from_profile(char_data)
            if structured:
                profile.talents_json = self._normalize_talent_nodes(structured, profile.class_name, profile.spec_name)
        return True

    def _build_player_from_ranking(self, class_name, spec_name, ranking, *, include_profile=True):
        """将 Raider.IO 排名响应中的单个角色转换为统一结构。"""
        char = ranking.get('character', {}) or {}
        if not char:
            return None

        realm = char.get('realm', {}) or {}
        region_info = char.get('region', {}) or {}
        race = char.get('race', {}) or {}
        guild = ranking.get('guild', {}) or {}

        path = char.get('path', '')
        profile_url = ('https://raider.io' + path) if path else None
        talent_build_code = self._extract_rio_talent_build_code(char) if include_profile else ''
        if talent_build_code and not TalentBuildCodeDecoder.matches_spec(
            talent_build_code, class_name, spec_name,
        ):
            talent_build_code = ''

        return {
            '_class_name': class_name,
            '_spec_name': spec_name,
            'name': char.get('name', ''),
            'realm': realm.get('name', ''),
            'region': region_info.get('short_name', '') or region_info.get('slug', ''),
            'score': ranking.get('score', 0),
            'faction': char.get('faction', ''),
            'race': race.get('name', ''),
            'gender': None,
            'guild_name': guild.get('name', ''),
            'realm_rank': None,
            'avatar_url': None,
            'profile_url': profile_url,
            'achievement_points': None,
            'item_level': self._coerce_item_level(char.get('gear')),
            'gear': self._parse_rio_gear(char.get('gear')) if include_profile else [],
            'talent_build_code': talent_build_code,
            'talents': self._parse_rio_talents(talent_build_code),
        }

    def _parse_rio_gear(self, gear_data):
        """解析 Raider.IO gear 数据"""
        if not gear_data or not isinstance(gear_data, dict):
            return []
        items = gear_data.get('items', {}) or {}
        result = []
        for slot, item in items.items():
            if not item:
                continue
            normalized_slot = self._normalize_rio_slot(slot)
            result.append({
                'slot': normalized_slot,
                'name': item.get('name', ''),
                'id': item.get('item_id'),
                'icon': self._normalize_icon_name(item.get('icon', '')),
                'itemLevel': item.get('item_level'),
                'quality': item.get('quality', '') or item.get('item_quality', ''),
                'bonusIDs': item.get('bonuses', []) or [],
                'gems': item.get('gems', []) or [],
                'gems_detail': item.get('gems_detail', []) or [],
                'enchants': item.get('enchants', []) or [],
                'enchants_detail': item.get('enchants_detail', []) or [],
                'source': 'raiderio_profile',
            })
        return result

    def _parse_rio_talents(self, talent_loadout_text):
        """解析 Raider.IO talentLoadoutText — 直接返回 Blizz talent code 字符串
        作为 fallback，当结构化数据获取失败时使用"""
        if not talent_loadout_text:
            return []
        return [{
            'tree_type': 'build_code',
            'talent_code': talent_loadout_text,
            'talentID': None,
            'spellID': None,
            'talent_id': None,
            'spell_id': None,
            'name': 'Talent Loadout',
            'icon': '',
            'points': 0,
            'row': None,
            'column': None,
        }]

    @staticmethod
    def _extract_rio_talent_build_code(char_data):
        """兼容 Raider.IO 新旧字段，提取天赋导入字符串。"""
        if not isinstance(char_data, dict):
            return ''
        loadout_obj = char_data.get('talentLoadout')
        if isinstance(loadout_obj, dict):
            loadout_text = loadout_obj.get('loadout_text') or loadout_obj.get('loadoutText')
            if loadout_text:
                return str(loadout_text).strip()
        return str(char_data.get('talentLoadoutText') or '').strip()

    def _enrich_talents(self, players):
        """为前排玩家补充结构化天赋+装备数据。
        
        执行顺序：
        1. 先调用 Raider.IO profile 获取装备+天赋（数据最完整，有 enchants_detail/gems_detail）
        2. 再从本地 ranking 表补充缺失的天赋（WCL 的天赋数据更可靠）
        """
        # 先为所有玩家调用 Raider.IO profile，获取装备+天赋（优先级最高）
        for player in players[:self.PROFILE_ENRICH_LIMIT]:
            region = player.get('region', '')
            realm = player.get('realm', '')
            name = player.get('name', '')
            if not all([region, realm, name]):
                continue
            if realm.strip().lower() == 'anonymous':
                player['_profile_refresh_unavailable'] = True
                continue

            char_data = None
            attempt_started = timezone.now()
            try:
                season = getattr(self, '_activity_season', None)
                if season:
                    identity = SimpleNamespace(season_id=season.pk, region=region, realm=realm,
                        character_name=name, profile_url=player.get('profile_url'), _top20_snapshot=True)
                    from botend.services.raiderio_profile_cache import ranking_signal
                    identity._ranking_signal = player.get('_ranking_signal', ranking_signal(player))
                    identity._ranking_scope = f"{player.get('_class_name', '')}/{player.get('_spec_name', '')}"
                    from botend.services.player_daily_resume import required_after
                    identity._profile_required_after = required_after(player.get('_profile_required_after'))
                    if region.lower() == 'cn':
                        # Preserve the existing CN profile branch, but activity is supported.
                        self._get_activity_collector().refresh(identity, season)
                        continue
                    char_data = self._fetch_profile_with_activity(identity, season)
                else:
                    if region.lower() == 'cn':
                        continue
                    char_data = self._request_raiderio_character(region, realm, name)
                if not char_data:
                    player['_profile_refresh_failed'] = True
                    # 失败恢复不能用缺少原始榜单信号的旧缓存认证成功。
                    player.setdefault('_profile_required_after', attempt_started.isoformat())
                    continue

                self._pending_build_code = None  # 重置 build_code

                gear_items = self._parse_rio_gear(char_data.get('gear'))
                if gear_items:
                    # 始终用 Raider.IO profile 覆盖（数据更完整：有 enchants_detail/gems_detail/slot）
                    player['gear'] = self._normalize_gear_list(gear_items)

                profile_ilvl = self._coerce_item_level(char_data.get('gear'))
                if profile_ilvl:
                    player['item_level'] = profile_ilvl

                player['achievement_points'] = char_data.get('achievement_points') or player.get('achievement_points')
                player['profile_url'] = char_data.get('profile_url') or player.get('profile_url')
                player['avatar_url'] = char_data.get('thumbnail_url') or player.get('avatar_url')
                player['race'] = char_data.get('race') or player.get('race')
                player['faction'] = char_data.get('faction') or player.get('faction')

                talent_build_code = self._extract_rio_talent_build_code(char_data)
                if talent_build_code and TalentBuildCodeDecoder.matches_spec(
                    talent_build_code,
                    player.get('_class_name', ''),
                    player.get('_spec_name', ''),
                ):
                    if talent_build_code != player.get('talent_build_code'):
                        player['talents'] = self._parse_rio_talents(talent_build_code)
                    player['talent_build_code'] = talent_build_code
                elif talent_build_code:
                    existing_code = player.get('talent_build_code', '')
                    existing_identity = TalentBuildCodeDecoder.resolve_spec_identity(existing_code)
                    if existing_identity and existing_identity != (
                        player.get('_class_name', ''), player.get('_spec_name', ''),
                    ):
                        player['talent_build_code'] = ''
                        player['talents'] = []

                structured = []
                if not talent_build_code or TalentBuildCodeDecoder.matches_spec(
                    talent_build_code,
                    player.get('_class_name', ''),
                    player.get('_spec_name', ''),
                ):
                    structured = self._parse_rio_talents_from_profile(char_data)

                if structured:
                    player['talents'] = self._normalize_talent_nodes(
                        structured,
                        player.get('_class_name', ''),
                        player.get('_spec_name', ''),
                    )
                # 如果从 talentLoadout 提取到了 build_code，存储它
                if (
                    hasattr(self, '_pending_build_code')
                    and self._pending_build_code
                    and TalentBuildCodeDecoder.matches_spec(
                        self._pending_build_code,
                        player.get('_class_name', ''),
                        player.get('_spec_name', ''),
                    )
                ):
                    player['talent_build_code'] = self._pending_build_code
                    self._pending_build_code = None

            except Exception as e:
                player['_profile_refresh_failed'] = True
                if not char_data:
                    player.setdefault('_profile_required_after', attempt_started.isoformat())
                logger.warning(f"[SpecDetailPlayer] 获取天赋失败 {name}-{realm}@{region}: {e}")

        # 再从本地 ranking 表补充缺失的天赋（WCL 的 talents_json 更可靠）
        self._enrich_from_local_rankings(players[:self.PROFILE_ENRICH_LIMIT])

    @staticmethod
    def _has_display_ready_talents(talents):
        """判断当前天赋是否已具备展示所需信息。"""
        if not talents or not isinstance(talents, list):
            return False

        count = 0
        for node in talents:
            if not isinstance(node, dict) or node.get('tree_type') == 'build_code':
                continue
            if not any(SpecDetailPlayerMonitor._coerce_positive_int(node.get(key))
                       for key in ('node_id', 'talent_id', 'talentID')):
                continue
            if node.get('selected') or SpecDetailPlayerMonitor._coerce_positive_int(node.get('points')):
                count += 1
                if count >= 5:
                    return True
        return False

    @staticmethod
    def _derive_item_level_from_gear(gear_list):
        levels = [item['itemLevel'] for item in gear_list or [] if isinstance(item, dict)
                  and item.get('slot') not in ('shirt', 'tabard')
                  and type(item.get('itemLevel')) is int and item['itemLevel'] > 0]
        return int(round(sum(levels) / len(levels))) if levels else None

    def _enrich_from_local_rankings(self, players, *, season=None, write_cache=True):
        """只对Top20缺项批量回填；未匹配结果不再逐人物反复查询大表。"""
        from botend.services.player_ranking_reuse import ranking_fallbacks, identity
        if season is None:
            season = getattr(self, '_activity_season', None)
            players = players[:self.PROFILE_ENRICH_LIMIT]
        candidates = [p for p in players
                      if p.get('_local_recheck') or not (
                          self._has_display_ready_talents(p.get('talents')) and p.get('gear'))]
        if season is None or not candidates:
            return 0
        started = time.monotonic()
        rows, counts = ranking_fallbacks(season, candidates, write_cache=write_cache)
        logger.info(f'[SpecDetailPlayer] phase=local_ranking_lookup seconds={time.monotonic()-started:.3f} '
                    f'counts={counts}')
        apply_started = time.monotonic()
        for player in candidates:
            name = player.get('name', '')
            class_name = player.get('_class_name', '')
            spec_name = player.get('_spec_name', '')
            if not name or not class_name or not spec_name:
                continue

            key = identity(player.get('region'), player.get('realm'), name)
            ranking = rows.get((key, class_name, spec_name))

            if ranking:
                ranking_build_code = str(getattr(ranking, 'talent_build_code', '') or '').strip()
                ranking_code_mismatch = bool(
                    ranking_build_code
                    and not TalentBuildCodeDecoder.matches_spec(
                        ranking_build_code, class_name, spec_name,
                    )
                )
                if ranking_build_code and not ranking_code_mismatch and (
                        not player.get('talent_build_code') or player.get('_local_recheck') and player.get('_reused_code')):
                    player['talent_build_code'] = ranking_build_code
                if (
                    not ranking_code_mismatch
                    and (not self._has_display_ready_talents(player.get('talents'))
                         or player.get('_local_recheck') and player.get('_reused_talents'))
                    and not (ranking_build_code and player.get('talent_build_code')
                             and ranking_build_code != player['talent_build_code'])
                    and ranking.talents_json
                    and isinstance(ranking.talents_json, list)
                ):
                    if ranking.talents_json and isinstance(ranking.talents_json[0], dict):
                        player['talents'] = self._normalize_talent_nodes(
                            ranking.talents_json,
                            class_name,
                            spec_name,
                        )
                if ((not player.get('gear') or player.get('_local_recheck') and player.get('_reused_gear'))
                        and isinstance(ranking.gear_json, list) and ranking.gear_json):
                    player['gear'] = self._normalize_gear_list(ranking.gear_json)
                    if not player.get('item_level'):
                        player['item_level'] = self._derive_item_level_from_gear(player['gear'])
        logger.info(f'[SpecDetailPlayer] phase=local_ranking_apply seconds={time.monotonic()-apply_started:.3f}')
        return len(rows)

    def backfill_top20_from_local_rankings(self, season, *, dry_run=False, class_name=None, spec_name=None):
        """只读本赛季本地榜单及战斗事实，按专精锁定仍在榜的角色并补空。"""
        from collections import defaultdict
        from botend.controller.plugins.portal.SpecDetailAggregationMonitor import SpecDetailAggregationMonitor

        qs = PlayerSpecTopPlayer.objects.filter(season_id=season.pk, rank__range=(1, 20)).exclude(
            realm__iexact='anonymous').order_by('pk')
        if class_name:
            qs = qs.filter(class_name=class_name)
        if spec_name:
            qs = qs.filter(spec_name=spec_name)
        stats = dict(dry_run=dry_run, scanned=0, matched=0, updated=0, gear_filled=0,
                     talents_filled=0, item_level_filled=0, specs_refreshed=0)
        players, groups = {}, defaultdict(dict)
        for row in qs:
            stats['scanned'] += 1
            if row.gear_json and self._has_display_ready_talents(row.talents_json):
                continue
            groups[row.class_name, row.spec_name][row.pk] = row
            players[row.pk] = dict(region=row.region, realm=row.realm, name=row.character_name,
                                   _class_name=row.class_name, _spec_name=row.spec_name,
                                   gear=row.gear_json, talents=row.talents_json,
                                   talent_build_code=row.talent_build_code, item_level=row.item_level)
        stats['matched'] = self._enrich_from_local_rankings(
            list(players.values()), season=season, write_cache=not dry_run)

        def fill(rows, original):
            changed = False
            for row in rows:
                player = players[row.pk]
                before = original[row.pk]
                if (row.region, row.realm, row.character_name) != (player['region'], player['realm'], player['name']):
                    continue
                fields = {}
                if not before.gear_json and not row.gear_json and player['gear']:
                    fields['gear_json'] = player['gear']
                    stats['gear_filled'] += 1
                if not row.item_level:
                    level = self._derive_item_level_from_gear(row.gear_json or fields.get('gear_json'))
                    if level:
                        fields['item_level'] = level
                        stats['item_level_filled'] += 1
                code = player['talent_build_code']
                if (not before.talent_build_code and not row.talent_build_code and code
                        and row.talents_json == before.talents_json):
                    fields['talent_build_code'] = code
                if (not before.talents_json and not row.talents_json and player['talents']
                        and row.talent_build_code == before.talent_build_code):
                    fields['talents_json'] = player['talents']
                    stats['talents_filled'] += 1
                if fields:
                    if not dry_run:
                        PlayerSpecTopPlayer.objects.filter(pk=row.pk).update(**fields)
                    stats['updated'] += 1
                    changed = True
            return changed

        for (cls, spec), original in groups.items():
            if dry_run:
                fill(original.values(), original)
                continue
            with transaction.atomic():
                locked = qs.select_for_update().filter(pk__in=original, class_name=cls, spec_name=spec)
                changed = fill(locked, original)
            if changed:
                SpecDetailAggregationMonitor.refresh_leaderboard_projection(season.pk, cls, spec)
                stats['specs_refreshed'] += 1
        return stats

    def _parse_rio_talents_from_profile(self, char_data):
        """从 Raider.IO 角色 profile 响应中解析结构化天赋数据"""
        # 优先使用 talentLoadout。loadout_text 只适合作为导入代码保存；展示/统计仍需
        # 解析同一对象里的结构化 loadout，因为 12.1 顶峰天赋是同一个 TraitNode
        # 下多个 entry 的点数池（如 1+2+1=4），部分 Raider.IO loadout_text 解码会
        # 丢失这类点池状态。
        loadout_obj = char_data.get('talentLoadout')
        if loadout_obj and isinstance(loadout_obj, dict):
            loadout_text = loadout_obj.get('loadout_text', '')
            if loadout_text:
                self._pending_build_code = loadout_text
            structured_loadout = self._parse_rio_talent_loadout_nodes(loadout_obj.get('loadout'))
            if structured_loadout:
                return structured_loadout

        # 回退到旧的 talents 字段
        talents_obj = char_data.get('talents')
        if not talents_obj or not isinstance(talents_obj, dict):
            return None

        selected = talents_obj.get('selected')
        if not selected or not isinstance(selected, list):
            return None

        result = []
        for entry in selected:
            talent = entry.get('talent') or entry
            if not isinstance(talent, dict):
                continue
            spell = talent.get('spell') or {}
            result.append({
                'tree_type': talent.get('treeType') or talent.get('tree_type') or 'spec',
                'talentID': talent.get('id'),
                'spellID': spell.get('id'),
                'talent_id': talent.get('id'),
                'spell_id': spell.get('id'),
                'name': spell.get('name', ''),
                'icon': spell.get('icon', ''),
                'points': 1,
                'tier': talent.get('tier'),
                'row': talent.get('row') or talent.get('tier'),
                'column': talent.get('column'),
            })

        return result if result else None

    @staticmethod
    def _parse_rio_talent_loadout_nodes(loadout_entries):
        """解析 Raider.IO talentLoadout.loadout 结构化节点。

        Raider.IO 中 node.id 是 Blizzard TraitNode ID；node.entries[*].id 才是
        TraitNodeEntry ID。LMonitor 的 DB2 元数据里普通/顶峰渲染节点使用 entry id
        作为 node_id、TraitNode ID 作为 talent_id，因此这里必须同时保留两者。
        顶峰天赋（entry type=13）会以一个 TraitNode 下多个 entry 表示，总点数在
        外层 rank 上，max_points 为各 entry maxRanks 之和。
        """
        if not isinstance(loadout_entries, list):
            return []

        result = []
        for item in loadout_entries:
            if not isinstance(item, dict):
                continue
            node = item.get('node') or {}
            entries = node.get('entries') or []
            if not isinstance(node, dict) or not isinstance(entries, list) or not entries:
                continue

            try:
                entry_index = int(item.get('entryIndex') or 0)
            except (TypeError, ValueError):
                entry_index = 0
            if entry_index < 0 or entry_index >= len(entries):
                entry_index = 0
            selected_entry = entries[entry_index] or {}
            if not isinstance(selected_entry, dict):
                continue

            rank = SpecDetailPlayerMonitor._coerce_positive_int(item.get('rank'), default=1)
            if rank <= 0:
                continue
            max_points = SpecDetailPlayerMonitor._coerce_positive_int(selected_entry.get('maxRanks'), default=1)
            is_apex = any(SpecDetailPlayerMonitor._coerce_positive_int(entry.get('type'), default=0) == 13 for entry in entries if isinstance(entry, dict))
            if is_apex:
                max_points = sum(
                    SpecDetailPlayerMonitor._coerce_positive_int(entry.get('maxRanks'), default=1)
                    for entry in entries
                    if isinstance(entry, dict)
                ) or max_points

            spell = selected_entry.get('spell') or {}
            tree_type = SpecDetailPlayerMonitor._infer_tree_type_from_rio_node(node)
            result.append({
                'tree_type': tree_type,
                'node_id': selected_entry.get('id'),
                'talentID': node.get('id'),
                'talent_id': node.get('id'),
                'spellID': spell.get('id') if isinstance(spell, dict) else None,
                'spell_id': spell.get('id') if isinstance(spell, dict) else None,
                'display_spell_id': spell.get('id') if isinstance(spell, dict) else None,
                'name': spell.get('name', '') if isinstance(spell, dict) else '',
                'icon': spell.get('icon', '') if isinstance(spell, dict) else '',
                'points': rank,
                'max_points': max_points,
                'row': node.get('posY') or node.get('row'),
                'column': node.get('posX') or node.get('col'),
                'choice_selection': entry_index if len(entries) > 1 and not is_apex else None,
                'source': 'raiderio_loadout',
            })
        return result

    @staticmethod
    def _infer_tree_type_from_rio_node(node):
        subtree_id = SpecDetailPlayerMonitor._coerce_positive_int((node or {}).get('subTreeId'), default=0)
        if subtree_id:
            return 'hero'
        row = SpecDetailPlayerMonitor._coerce_positive_int((node or {}).get('row'), default=0)
        col = SpecDetailPlayerMonitor._coerce_positive_int((node or {}).get('col'), default=0)
        # Raider.IO 的 Warrior/Fury 等 profile 中职业树位于左侧低 col，专精树位于右侧高 col。
        # 后续 metadata merge 会以 node_id/talent_id 修正更精确的 tree_type；这里仅用于
        # 没有命中元数据时的合理初始分类。
        if row >= 11 and col >= 8:
            return 'hero_anchor'
        return 'spec' if col >= 10 else 'class'

    @staticmethod
    def _coerce_positive_int(value, default=0):
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return default
        return parsed if parsed >= 0 else default

    def _crawl_battlenet_stats(self, season_id, class_name=None, spec_name=None, retry_failed=False, limit=None,
                              ranked_only=False):
        """补充 Battle.net 属性面板"""
        pending = PlayerSpecTopPlayer.objects.filter(season_id=season_id).exclude(region='cn')
        if ranked_only:
            pending = pending.filter(rank__gte=1, rank__lte=self.PLAYER_RANKING_LIMIT)
        if class_name:
            pending = pending.filter(class_name=class_name)
        if spec_name:
            pending = pending.filter(spec_name=spec_name)
        # 每日核对当前榜单属性，成功状态不能意味着永久不更新。
        if not ranked_only:
            pending = pending.filter(stats_crawl_status__in=[0, -1, -2] if retry_failed else [0])
        if limit:
            pending = pending[:limit]
        pending = list(pending.only('id', 'season_id', 'region', 'realm', 'character_name',
                                    'stats_json', 'stats_crawl_status'))

        if not self._get_battlenet_token():
            updated = 0
            for player in pending:
                if player.stats_crawl_status != -2:
                    player.stats_crawl_status = -2
                    player.save(update_fields=['stats_crawl_status'])
                    updated += 1
            logger.warning(f"[SpecDetailPlayer] Battle.net 未配置，跳过属性采集 {updated} 条")
            return

        success = 0
        fail = 0
        self._prime_battlenet_cache(pending)

        for player in pending:
            if self._crawl_battlenet_stats_for_profile(player):
                success += 1
            else:
                fail += 1

        logger.info(f"[SpecDetailPlayer] Battle.net 属性补充: 成功 {success}, 失败 {fail}")

    def backfill_missing_battlenet_stats(self, *, season_id, class_name, spec_name):
        """有界补采指定专精当前 Top20 旧人物的空属性，返回成功数。

        只写属性及其状态，不刷新 RIO 内容/last_updated；失败留给下轮重试。
        """
        # 先用标量列锁定 Top20 ID，再查空属性；避免历史资料的 JSON 条件扫描，
        # 也不加载本次不会更新的装备/天赋大字段。
        top_ids = list(PlayerSpecTopPlayer.objects.filter(
            season_id=season_id,
            class_name=class_name,
            spec_name=spec_name,
            rank__gte=1,
            rank__lte=self.PLAYER_RANKING_LIMIT,
        ).order_by('rank', 'id').values_list('id', flat=True)[:self.PLAYER_RANKING_LIMIT])
        pending = list(PlayerSpecTopPlayer.objects.filter(
            pk__in=top_ids,
            last_updated__isnull=False,
            stats_json={},
            stats_crawl_status__in=(0, -1, -2),
        ).exclude(region__iexact='cn').only(
            'id', 'season_id', 'region', 'realm', 'character_name', 'stats_json',
            'stats_crawl_status', 'last_updated',
        ).order_by('rank', 'id'))
        if not pending:
            return 0
        # 成功 token 由基类缓存；失败按批短路，避免每个人都等待 OAuth 超时。
        if not self._get_battlenet_token():
            logger.warning(f"[SpecDetailPlayer] 旧人物属性补采跳过，Battle.net token 不可用: {class_name}/{spec_name}")
            return 0

        success = 0
        self._prime_battlenet_cache(pending)
        for player in pending:
            try:
                success += int(self._crawl_battlenet_stats_for_profile(player))
            except Exception as exc:
                logger.warning(
                    f"[SpecDetailPlayer] 旧人物属性补采失败 "
                    f"{class_name}/{spec_name}/{player.character_name}: {exc}"
                )
        logger.info(
            f"[SpecDetailPlayer] 旧人物属性补采 {class_name}/{spec_name}: "
            f"成功 {success}, 失败 {len(pending) - success}"
        )
        return success

    @staticmethod
    def _battlenet_scope(player):
        from botend.services.spec_stats_snapshot import content_digest
        return 'battlenet:' + content_digest([
            (player.region or '').casefold(), (player.realm or '').casefold(),
            (player.character_name or '').casefold()])

    def _prime_battlenet_cache(self, players):
        from botend.models import SpecAggregationWorkCache
        from botend.services.spec_stats_snapshot import content_digest
        keys = {(player.season_id, self._battlenet_scope(player)) for player in players}
        self._battlenet_cached = {key: None for key in keys}
        for row in SpecAggregationWorkCache.objects.filter(
                season_id__in={key[0] for key in keys}, scope__in={key[1] for key in keys},
                fingerprint=content_digest('battlenet-stats-v1')):
            if content_digest(row.payload) == row.payload_hash:
                self._battlenet_cached[(row.season_id, row.scope)] = row.payload

    def _crawl_battlenet_stats_for_profile(self, player):
        """只写单个人物的 Battle.net 属性及状态，不刷新 RIO 内容。"""
        if (player.region or '').lower() == 'cn':
            return False
        from botend.services.spec_aggregation_cache import load_state, save_state
        from botend.services.spec_stats_snapshot import content_digest
        scope = self._battlenet_scope(player)
        fingerprint = content_digest('battlenet-stats-v1')
        cached_rows = getattr(self, '_battlenet_cached', {})
        cache_key = (player.season_id, scope)
        cached = (cached_rows[cache_key] if cache_key in cached_rows else
                  load_state(player.season_id, scope, fingerprint))
        now = time.time()
        if cached and cached['next_attempt'] > now:
            if cached.get('ok') and cached.get('stats'):
                self._save_changed_profile(player, {'stats_json': cached['stats'], 'stats_crawl_status': 1})
            return cached.get('ok', False)
        if not self._get_battlenet_token():
            player.stats_crawl_status = -2
            player.save(update_fields=['stats_crawl_status'])
            return False

        try:
            data = self.fetch_battlenet_stats(player.realm, player.character_name, player.region)
        finally:
            time.sleep(0.1)
        try:
            stats = self.parse_battlenet_stats(data) if data else None
        except (ValueError, TypeError, AttributeError):
            stats = None
        failures = 0 if stats else min(8, (cached or {}).get('failures', 0) + 1)
        # MySQL JSON can round fractional epochs and invalidate the payload hash.
        # Whole seconds round-trip exactly; ceil never shortens the retry window.
        next_attempt = math.ceil(now) + (86400 if stats else min(21600, 300 * 2 ** (failures - 1)))
        saved = save_state(player.season_id, scope, fingerprint, {'ok': bool(stats), 'stats': stats or {},
            'failures': failures, 'next_attempt': next_attempt})
        cached_rows[cache_key] = saved
        self._battlenet_cached = cached_rows
        if stats:
            self._save_changed_profile(player, {'stats_json': stats, 'stats_crawl_status': 1})
            return True

        player.stats_crawl_status = -1
        player.save(update_fields=['stats_crawl_status'])
        return False

    @staticmethod
    def _normalize_icon_name(icon_name):
        icon_name = str(icon_name or '').strip()
        if not icon_name:
            return ''
        if '.' in icon_name:
            icon_name = icon_name.rsplit('/', 1)[-1].rsplit('.', 1)[0]
        return icon_name

    def _normalize_gear_list(self, gear_list):
        result = []
        for item in gear_list or []:
            if not isinstance(item, dict):
                continue
            normalized = dict(item)
            normalized['icon'] = self._normalize_icon_name(item.get('icon', ''))
            result.append(normalized)
        if result and all((item.get('slot') or 'unknown') == 'unknown' for item in result):
            for idx, item in enumerate(result):
                if idx >= len(self.DEFAULT_GEAR_SLOTS):
                    break
                item['slot'] = self.DEFAULT_GEAR_SLOTS[idx]
        return result

    @staticmethod
    def _normalize_rio_slot(slot):
        mapping = {
            'mainhand': 'main_hand',
            'offhand': 'off_hand',
        }
        return mapping.get((slot or '').strip().lower(), slot)

    @staticmethod
    def _coerce_item_level(gear_data):
        if not isinstance(gear_data, dict):
            return None
        value = gear_data.get('item_level_equipped') or gear_data.get('item_level_total')
        try:
            return int(value) if value is not None else None
        except Exception:
            return None

    @staticmethod
    def _normalize_talent_nodes(talents, class_name, spec_name):
        if not talents:
            return []
        from botend.services.player_normalization_cache import normalized_view
        vm = normalized_view(talents, class_name, spec_name, build_talent_view_model)
        nodes = compact_player_talents(vm.get('nodes'))
        # 展示模型将赠送节点转为非购买状态，不透传显式 granted 标记。
        grants = {(raw.get('tree_type') or 'spec', raw.get('node_id') or raw.get('nodeID')
                   or raw.get('talent_id') or raw.get('talentID'))
                  for raw in talents if isinstance(raw, dict) and raw.get('granted') is True}
        if grants:
            for node in nodes:
                if node.get('node_id') and (node['tree_type'], node['node_id']) in grants:
                    node['granted'] = True
        return nodes

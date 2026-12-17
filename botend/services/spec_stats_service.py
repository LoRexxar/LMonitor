# -*- coding: utf-8 -*-
"""
专精详情数据聚合 Service
从原始数据表计算统计值（avg/median/p25/p75/选取率/分布）
"""

from collections import Counter, defaultdict
from botend.constants.wow import spec_ranking_metric, ranking_labels
import time
from botend.services.player_external_links import build_player_external_links
from botend.services.player_raiderio_activity import project_player_activity
from django.db import connection
from django.db.models import Avg, Max, Min, StdDev

from botend.models import (
    SeasonMeta, PlayerSpecTopPlayer, SpecDungeonRanking, SpecRaidRanking, WowItemSnapshot,
    WowTalentNodeMetadata,
)
from botend.constants.hero_talents import (
    hero_subtree_name_by_id, hero_subtree_name_zh,
    spec_hero_subtree_ids, spec_hero_subtree_names,
)
from botend.constants.wow import CLASS_CN, SPEC_CN, SPEC_ICON, SPEC_ROLE, DUNGEON_CN, RAID_BOSS_CN, RAID_ZONE_CN, SLOT_CN, RACE_CN, ENCHANT_CN, GEM_STAT_CN, QUALITY_CN
from botend.wow.talents.parser import normalize_talent_payload
from botend.wow.talents.build_code import TalentBuildCodeDecoder
from botend.services.wow_talent_display import project_choice
from botend.wow.talents.metadata import TalentMetadataProvider, dedupe_talent_option_nodes, normalize_talent_option_spell_id
from botend.wow.talents.versioning import TalentVersionResolver
from botend.wow.talents.models import TREE_COLUMNS, TalentBuildStateModel, TalentNodeModel, TalentTreeModel, TalentTreeSetModel
from botend.wow.talents.render import build_talent_render_model
from botend.wow.talents.view_model import build_talent_view_model
from botend.wow.talents.service import TalentBuildCodeService

import json
import re
import hashlib


def _translate_gem_name(name):
    """将宝石英文名翻译为中文，如 '16 Crit & 7 Mast' → '16 暴击 & 7 精通'"""
    if not name:
        return name
    result = name
    for en, cn in GEM_STAT_CN.items():
        result = result.replace(en, cn)
    return result


def _translate_enchant_name(name):
    """将附魔英文名翻译为中文"""
    if not name:
        return name
    return ENCHANT_CN.get(name, name)


def _translate_quality(quality):
    """将品质值翻译为中文"""
    if quality is None:
        return ''
    return QUALITY_CN.get(quality, str(quality))


def _translate_race(race):
    """将种族英文名翻译为中文"""
    if not race:
        return race
    return RACE_CN.get(race, race)


def _aggregate_gems(gear_items):
    """从装备列表聚合宝石，按名称去重计数"""
    gem_counter = {}  # name -> {name, icon, id, count}
    for item in gear_items:
        gems = item.get('gems_detail') or []
        for g in gems:
            if not isinstance(g, dict):
                continue
            name = g.get('display_name') or g.get('name_zh') or g.get('name') or f"#{g.get('id', '?')}"
            if name not in gem_counter:
                gem_counter[name] = {
                    'name': name,
                    'icon': _normalize_icon_name(g.get('icon', '')),
                    'id': g.get('id'),
                    'count': 0,
                }
            gem_counter[name]['count'] += 1
    result = sorted(gem_counter.values(), key=lambda x: -x['count'])
    return result


def _aggregate_enchants(gear_items):
    """从装备列表聚合附魔，按槽位展示"""
    from botend.services.wow_item_display import load_enchantment_catalog
    catalog = load_enchantment_catalog(
        e.get('enchantment_id') for item in gear_items
        for e in item.get('enchants_detail') or [] if isinstance(e, dict)
    )
    result = []
    for item in gear_items:
        enchants = item.get('enchants_detail') or []
        for e in enchants:
            if not isinstance(e, dict):
                continue
            enchantment_id = _coerce_item_id(e.get('enchantment_id'))
            meta = catalog.get(enchantment_id) or {}
            name = (e.get('display_name') or e.get('name_zh') or e.get('name')
                    or meta.get('name_zh') or meta.get('name'))
            if not name:
                name = (f'附魔 #{enchantment_id}（名称待补全）' if enchantment_id
                        else f"#{e['id']}" if e.get('id') else '附魔名称未提供')
            result.append({
                'name': name,
                'icon': _normalize_icon_name(e.get('icon') or meta.get('icon', '')),
                'id': e.get('id') or meta.get('item_id'),
                'enchantment_id': enchantment_id,
                'slot': item.get('slot', ''),
            })
    return result



def _coerce_item_id(value):
    try:
        parsed = int(str(value).strip())
    except Exception:
        return None
    return parsed if parsed > 0 else None


def _wowhead_item_url(item_id):
    item_id = _coerce_item_id(item_id)
    return f'https://www.wowhead.com/cn/item={item_id}' if item_id else ''


def _has_cjk(value):
    """是否包含中文/中日韩字符。避免把英文 fallback 当作中文名显示。"""
    return bool(re.search(r'[\u3400-\u9fff]', str(value or '')))


def _is_wowhead_seo_description(value):
    value = str(value or '')
    if not value:
        return False
    noise_markers = (
        '添加于 [World of Warcraft',
        'Always up to date with the latest patch',
        '始终保持更新',
        '[In the ',
        '物品放置于',
        '这件0等级',
        '这是295级',
    )
    return any(marker in value for marker in noise_markers)


def _collect_item_ids_from_records(records, include_gear=True, include_gems=True, include_enchants=True):
    ids = _item_ids_from_records(records, include_gear, include_gems, include_enchants)
    if not ids:
        return {}
    try:
        return {
            int(row.item_id): row
            for row in WowItemSnapshot.objects.filter(item_id__in=ids)
        }
    except Exception:
        # 兼容迁移尚未执行的页面环境；聚合依赖读取使用严格查询，不缓存查询失败。
        return {}


def _item_ids_from_records(records, include_gear=True, include_gems=True, include_enchants=True):
    """只提取装备、宝石和附魔物品身份，不读取或补全资料。"""
    ids = set()
    for record in records or []:
        gear = record.get('gear_json') or []
        if not isinstance(gear, list):
            continue
        for item in gear:
            if not isinstance(item, dict):
                continue
            if include_gear:
                item_id = _coerce_item_id(item.get('id') or item.get('itemID') or item.get('item_id'))
                if item_id:
                    ids.add(item_id)
            if include_gems:
                for gem in (item.get('gems_detail') or []) + (item.get('gems') or []):
                    if isinstance(gem, dict):
                        item_id = _coerce_item_id(gem.get('id'))
                        if item_id:
                            ids.add(item_id)
            if include_enchants:
                for ench in item.get('enchants_detail') or []:
                    if isinstance(ench, dict):
                        item_id = _coerce_item_id(ench.get('id'))
                        if item_id:
                            ids.add(item_id)
    return ids


def _item_snapshot_payload(item_id, fallback_name='', fallback_icon='', fallback_description='', fallback_quality=0, snapshots=None):
    item_id = _coerce_item_id(item_id)
    snapshot = (snapshots or {}).get(item_id) if item_id else None
    name = fallback_name or ''
    description = fallback_description or ''
    icon = _normalize_icon_name(fallback_icon or '')
    quality = fallback_quality or 0
    if snapshot:
        name = snapshot.name or name
        description = snapshot.description or description
        icon = snapshot.icon or icon
        quality = snapshot.quality or quality
    raw_name_zh = snapshot.name_zh if snapshot else ''
    raw_description_zh = snapshot.description_zh if snapshot else ''
    # 旧数据曾把英文 fallback 写进 name_zh；只有真正含中文时才当中文显示。
    name_zh = raw_name_zh if _has_cjk(raw_name_zh) else ''
    description_zh = raw_description_zh if _has_cjk(raw_description_zh) and not _is_wowhead_seo_description(raw_description_zh) else ''
    description = description if not _is_wowhead_seo_description(description) else ''
    display_name = name_zh or name or (f'#{item_id}' if item_id else '')
    return {
        'id': item_id,
        'name': name,
        'name_zh': name_zh,
        'display_name': display_name,
        'description': description,
        'description_zh': description_zh,
        'display_description': description_zh or description,
        'icon': icon,
        'quality': quality,
        'wowhead_url': _wowhead_item_url(item_id),
    }


def _normalize_icon_name(icon):
    icon = str(icon or '').strip()
    if not icon:
        return ''
    icon = icon.split('?', 1)[0].strip()
    icon = icon.rsplit('/', 1)[-1].strip()
    while '.' in icon:
        base, ext = icon.rsplit('.', 1)
        if ext.lower() in {'jpg', 'jpeg', 'png', 'gif', 'webp'}:
            icon = base
            continue
        break
    return icon.strip()


class SpecStatsService:
    """所有页面数据的统一入口"""

    # ========== 通用 ==========

    @staticmethod
    def get_active_season():
        return SeasonMeta.objects.filter(is_active=True).first()

    @staticmethod
    def get_spec_nav(class_name, spec_name):
        """页面导航数据"""
        return {
            'class_name': class_name,
            'spec_name': spec_name,
            'class_cn': CLASS_CN.get(class_name, class_name),
            'spec_cn': SPEC_CN.get(spec_name, spec_name),
            'spec_icon': SPEC_ICON.get((class_name, spec_name), ''),
            'role': SPEC_ROLE.get((class_name, spec_name), 'dps'),
        }

    # ========== 人物榜 ==========

    @staticmethod
    def get_player_list(class_name, spec_name, season_id=None, page=1, page_size=20):
        """Top 20 玩家列表（分页）"""
        if not season_id:
            season = SeasonMeta.objects.filter(is_active=True).first()
            if not season:
                return {'players': [], 'total': 0, 'page': page, 'pages': 0}
            season_id = season.id

        qs = PlayerSpecTopPlayer.objects.filter(
            season_id=season_id,
            class_name=class_name,
            spec_name=spec_name,
            rank__isnull=False,
            score__isnull=False,
        ).order_by('rank', '-score')

        total = qs.count()
        pages = (total + page_size - 1) // page_size
        start = (page - 1) * page_size
        players = list(qs[start:start + page_size].values(
            'id', 'rank', 'character_name', 'realm', 'region', 'score',
            'faction', 'race', 'guild_name', 'item_level', 'avatar_url', 'profile_url', 'last_updated'
        ))

        updated_at = None
        if players:
            updated_at = players[0].get('last_updated')

        return {
            'players': players,
            'total': total,
            'page': page,
            'pages': pages,
            'updated_at': updated_at,
        }

    @staticmethod
    def get_player_detail(player_id):
        """单玩家完整详情"""
        player = PlayerSpecTopPlayer.objects.filter(id=player_id).first()
        if not player:
            return None

        talent_view = TalentBuildCodeService.build_api_view(
            talent_build_code=getattr(player, 'talent_build_code', ''),
            talents_json=player.talents_json or [],
            class_name=player.class_name,
            spec_name=player.spec_name,
        )
        talent_vm = talent_view.get('talent_view_model') or {}
        gear_payload = _resolve_player_gear(player)
        player_stats = player.stats_json or {}

        # 从 gear_json 计算平均装等
        gear_items = gear_payload.get('items') or []
        ilvls = [int(g.get('itemLevel', 0)) for g in gear_items if g.get('itemLevel')]
        avg_ilvl = round(sum(ilvls) / len(ilvls), 1) if ilvls else None

        # 统计宝石总数
        total_gems = sum(len(g.get('gems', [])) for g in gear_items)

        # 阵营中文
        faction_cn = {'alliance': '联盟', 'horde': '部落'}.get(
            (player.faction or '').lower(), player.faction or ''
        )

        # 种族中文
        race_cn = _translate_race(player.race)

        # Observation projection is local-only; generation is an explicit command.
        from botend.services.player_observation import project_player_observation
        from botend.services.player_consumables import project_player_consumables
        activity = project_player_activity(player)
        return {
            'id': player.id,
            'rank': player.rank,
            'observation': project_player_observation(player),
            'character_name': player.character_name,
            'realm': player.realm,
            'region': player.region,
            'score': player.score,
            'class_name': player.class_name,
            'spec_name': player.spec_name,
            'faction': player.faction,
            'faction_cn': faction_cn,
            'race': player.race,
            'race_cn': race_cn,
            'gender': player.gender,
            'guild_name': player.guild_name,
            'realm_rank': player.realm_rank,
            'avatar_url': player.avatar_url,
            'profile_url': player.profile_url,
            'external_links': build_player_external_links(player),
            'raiderio_activity': activity,
            'consumable_preferences': project_player_consumables(player, activity),
            'achievement_points': player.achievement_points,
            'item_level': player.item_level or avg_ilvl,
            'gear': gear_items,
            'gear_source': gear_payload['source'],
            'total_gems': total_gems,
            'talents': talent_vm.get('nodes', []),
            'talent_groups': talent_vm.get('trees', []),
            'talent_code': talent_view.get('talent_build_code', ''),
            'talent_build_code': talent_view.get('talent_build_code', ''),
            'has_talent_build_code': talent_view.get('has_talent_build_code', False),
            'talent_parse_status': talent_view.get('talent_parse_status', 'missing'),
            'talent_render_model': talent_view.get('talent_render_model') or {},
            'stats': player_stats,
            'stats_source': _describe_player_stats_source(player),
            'last_updated': player.last_updated,
            'aggregated_gems': _aggregate_gems(gear_items),
            'aggregated_enchants': _aggregate_enchants(gear_items),
        }

    # ========== M+ 副本统计 ==========

    @staticmethod
    def get_dungeon_overview(class_name, spec_name, season_id=None):
        """该专精在 8 个副本的统计概览"""
        if not season_id:
            season = SeasonMeta.objects.filter(is_active=True).first()
            if not season:
                return []
            season_id = season.id

        encounters = []
        season = SeasonMeta.objects.filter(id=season_id).first()
        if not season or not season.mplus_encounters:
            return []

        for enc in season.mplus_encounters:
            cn_name = _lookup_dungeon_cn(enc['name'])
            stats = SpecStatsService._compute_dungeon_stats(
                season_id, enc['id'], cn_name, class_name, spec_name
            )
            encounters.append(stats)

        return encounters

    @staticmethod
    def get_dungeon_detail(dungeon_id, class_name, spec_name, season_id=None):
        """单副本详情"""
        if not season_id:
            season = SeasonMeta.objects.filter(is_active=True).first()
            if not season:
                return None
            season_id = season.id

        qs = SpecDungeonRanking.objects.filter(
            season_id=season_id, dungeon_id=dungeon_id,
            class_name=class_name, spec_name=spec_name, metric=spec_ranking_metric(class_name, spec_name)
        )
        if not qs.exists():
            return None

        dungeon_name = qs.first().dungeon_name
        cn_name = _lookup_dungeon_cn(dungeon_name)
        return SpecStatsService._compute_dungeon_stats(
            season_id, dungeon_id, cn_name, class_name, spec_name, full=True
        )

    @staticmethod
    def _compute_dungeon_stats(season_id, dungeon_id, dungeon_name, class_name, spec_name, full=False):
        """从原始数据计算副本统计"""
        qs = SpecDungeonRanking.objects.filter(
            season_id=season_id, dungeon_id=dungeon_id,
            class_name=class_name, spec_name=spec_name, metric=spec_ranking_metric(class_name, spec_name)
        )

        selected_records = _select_dungeon_sample_records(qs, max_samples=100)
        return SpecStatsService._compute_dungeon_records(
            selected_records, season_id, dungeon_id, dungeon_name, class_name, spec_name, full,
        )

    @staticmethod
    def get_dungeon_summary(class_name, spec_name, season_id=None):
        """合并各副本的 WCL 日志样本后计算，始终不使用人物当前资料。"""
        season = (SeasonMeta.objects.filter(id=season_id).first() if season_id
                  else SpecStatsService.get_active_season())
        if not season:
            return None
        records, coverage, seen = [], [], set()
        encounters = {int(enc['id']): enc for enc in (season.mplus_encounters or [])}
        for dungeon_id, enc in encounters.items():
            qs = SpecDungeonRanking.objects.filter(
                season_id=season.id, dungeon_id=dungeon_id,
                class_name=class_name, spec_name=spec_name, metric=spec_ranking_metric(class_name, spec_name),
            )
            selected = _select_dungeon_sample_records(qs, max_samples=100)
            contributed = 0
            for row in selected:
                identity = _dungeon_log_identity(row)
                if identity in seen:
                    continue
                seen.add(identity)
                records.append(row)
                contributed += 1
            coverage.append({'dungeon_id': dungeon_id, 'dungeon_name': _lookup_dungeon_cn(enc['name']),
                             'sample_size': len(selected), 'contributed_sample_size': contributed,
                             'target_sample_size': 100})
        stats = SpecStatsService._compute_dungeon_records(
            records, season.id, 'all', '全部副本汇总', class_name, spec_name, full=True,
            include_talent_build_popularity=False,
        )
        target = len(encounters) * 100
        stats.update(target_sample_size=target, missing_sample_size=max(0, target - len(records)),
                     dungeon_samples=coverage)
        return stats

    @staticmethod
    def _compute_dungeon_records(selected_records, season_id, dungeon_id, dungeon_name,
                                 class_name, spec_name, full=False, *, include_talent_build_popularity=True,
                                 enriched_records=None, phase_timings=None, prepared_log_records=None,
                                 talent_provider=None, cached_log_statistics=None, data_branch=''):
        """Shared single/combined detail statistics over actual selected records."""
        stats = {
            **ranking_labels(class_name, spec_name),
            'dungeon_id': dungeon_id,
            'dungeon_name': dungeon_name,
            'sample_size': 0,
            'source': 'Warcraft Logs',
            'data_contract': 'wcl-log-v2',
            'field_sources': {
                'performance': 'Warcraft Logs 原始日志',
                'talent_usage': 'Warcraft Logs 日志天赋（仅有效天赋样本）',
                **({'talent_build_popularity': 'Warcraft Logs 对应战斗的天赋节点；导入码由日志节点生成'}
                   if include_talent_build_popularity else {}),
                'consumables': 'Warcraft Logs 对应战斗和角色的增益、药水施放与开场武器强化',
                'gear': 'Warcraft Logs 对应战斗的装备、宝石与附魔',
                'secondary_stats': 'Warcraft Logs 对应角色的 CombatantInfo 原始绿字；可能包含日志时点增益，不等同于无增益装备面板；未提供百分比时不推算',
                'race': 'Warcraft Logs 日志种族；仅统计提供种族的样本',
            },
        }
        from botend.services.wcl_combatant_snapshot import _fight_key
        selected_records = [row for row in selected_records if _fight_key(row)]
        if not selected_records:
            _omit_unavailable_log_statistics(stats)
            return stats

        # DPS 统计
        dps_list = sorted([r.get('dps') or 0 for r in selected_records])
        n = len(dps_list)

        stats['sample_size'] = n
        p25 = _percentile(dps_list, 25)
        p75 = _percentile(dps_list, 75)
        median = _percentile(dps_list, 50)
        dps_min = min(dps_list)
        dps_max = max(dps_list)
        dps_avg = sum(dps_list) / n if n else 0
        dps_stddev = _stddev(dps_list)
        dps_range = dps_max - dps_min

        stats['dps'] = {
            'avg': dps_avg,
            'median': median,
            'max': dps_max,
            'min': dps_min,
            'p25': p25,
            'p75': p75,
            'stddev': dps_stddev,
            # 百分比字段（给前端 DPS 分布条用）
            'p25_pct': round((p25 - dps_min) / dps_range * 100, 1) if p25 and dps_range else 0,
            'iqr_pct': round((p75 - p25) / dps_range * 100, 1) if dps_range else 0,
            'median_pct': round((median - dps_min) / dps_range * 100, 1) if dps_range else 50,
        }

        if stats['metric'] == 'hps':
            stats['hps'] = stats['dps']

        # 钥石等级
        ks_list = sorted([r.get('keystone_level') for r in selected_records if r.get('keystone_level')])
        if ks_list:
            stats['keystone'] = {
                'avg': sum(ks_list) / len(ks_list),
                'max': max(ks_list),
                'min': min(ks_list),
            }

        # 通关时间
        ct_list = sorted([r.get('clear_time') for r in selected_records if r.get('clear_time')])
        if ct_list:
            ct_median = _percentile(ct_list, 50)
            ct_avg = sum(ct_list) // len(ct_list)
            stats['clear_time'] = {
                'avg': ct_avg,
                'median': ct_median,
                'avg_fmt': _ms_to_time(ct_avg),
                'median_fmt': _ms_to_time(ct_median),
            }

        # M+ 分数统计
        score_list = sorted([r.get('score') for r in selected_records if r.get('score')])
        if score_list:
            stats['score'] = {
                'avg': sum(score_list) / len(score_list),
                'median': _percentile(score_list, 50),
                'max': max(score_list),
                'min': min(score_list),
                'p25': _percentile(score_list, 25),
                'p75': _percentile(score_list, 75),
            }

        # 阵营分布
        faction_counter = Counter(r.get('faction') for r in selected_records if r.get('faction') is not None and r.get('faction') != -1)
        if faction_counter:
            total_factions = sum(faction_counter.values())
            stats['faction_distribution'] = {
                str(f): {'count': cnt, 'pct': round(cnt / total_factions * 100, 1)}
                for f, cnt in faction_counter.most_common()
            }

        # Consume only the matching WCL fight/actor snapshot; never current profiles.
        from botend.services.wcl_combatant_snapshot import enrich_dungeon_records
        records = (prepared_log_records if prepared_log_records is not None else
                   enriched_records if enriched_records is not None else
                   enrich_dungeon_records(selected_records, class_name, spec_name))
        records = sorted(records, key=lambda row: repr(_dungeon_log_identity(row)))
        from botend.services.log_talent_analysis import prepare_log_talents
        phase_timings = phase_timings if phase_timings is not None else defaultdict(float)
        phase_started = time.monotonic()
        gear_limit = 5 if full else 3
        if data_branch != 'ptr' or talent_provider is not None:
            provider = talent_provider or TalentMetadataProvider(usage=TalentVersionResolver.USAGE_STATS)
            if prepared_log_records is None:
                records = prepare_log_talents(records, class_name, spec_name,
                                          encode_builds=include_talent_build_popularity,
                                          provider=provider)
            elif not include_talent_build_popularity:
                records = [dict(row, talent_build_code='') for row in records]
            if data_branch == 'ptr':
                hero_names = {}
                for row in records:
                    for hero in (row.get('_log_talent_state') or {}).get('hero_talent_summary', []):
                        subtree_id = hero['subtree_id']
                        if subtree_id not in hero_names:
                            hero_names[subtree_id] = _hero_subtree_display_title(
                                class_name, spec_name, subtree_id, branch=data_branch)
                        hero['name'] = hero_names[subtree_id]
            phase_timings['talent_prepare'] += time.monotonic() - phase_started
            phase_started = time.monotonic()
            talent_limit = 20 if full else 10
            usage_snapshot = _build_talent_usage_snapshot(records, class_name, spec_name, provider=provider)
            stats['talent_sample_size'] = usage_snapshot.get('total', 0)
            stats['talent_popularity'] = _compute_talent_popularity(
                records, top_n=talent_limit, snapshot=usage_snapshot,
            )
            stats['talent_usage'] = _compute_talent_usage(
                records,
                class_name,
                spec_name,
                top_n=talent_limit,
                snapshot=usage_snapshot,
            )
            stats['talent_popularity_tree'] = _compute_talent_popularity_tree(
                records,
                class_name,
                spec_name,
                top_n=talent_limit,
                snapshot=usage_snapshot, provider=provider if data_branch else None,
                branch=data_branch or 'retail',
            )
            if include_talent_build_popularity:
                stats['talent_build_popularity'] = _compute_talent_build_popularity(
                    records, class_name, spec_name, top_n=20 if full else 5, provider=provider,
                    trees=stats['talent_popularity_tree'].get('render_model', {}).get('trees', []),
                )
        else:
            stats['talent_sample_size'] = 0
        phase_timings['talent_statistics'] += time.monotonic() - phase_started
        phase_started = time.monotonic()

        if cached_log_statistics is not None:
            for key in LOG_STATISTIC_FIELDS:
                if key in cached_log_statistics:
                    stats[key] = cached_log_statistics[key]
            _omit_unavailable_log_statistics(stats)
            phase_timings['gear_statistics_reused'] += 1
        else:
            from .wcl_consumables import statistics as consumable_statistics
            stats['consumables'] = consumable_statistics(records)
            # Gear and enhancements are frozen in the same WCL observations.
            if data_branch == 'ptr':
                stats.update(_compute_equipment_statistics(
                    records, top_n=gear_limit, data_branch=data_branch, class_name=class_name, spec_name=spec_name))
                from botend.services.wow_item_display import refresh_localized_equipment
                stats['gem_popularity'] = refresh_localized_equipment(
                    _compute_gem_popularity(records, top_n=20, data_branch=data_branch),
                    class_name=class_name, spec_name=spec_name, data_branch=data_branch,
                )
                stats['enchant_popularity'] = _compute_enchant_popularity(records, top_n=20, data_branch=data_branch)
            else:
                stats.update(_compute_equipment_statistics(records, top_n=gear_limit, data_branch='retail'))
                stats['gem_popularity'] = _compute_gem_popularity(records, top_n=20)
                stats['enchant_popularity'] = _compute_enchant_popularity(records, top_n=20)
            stats['secondary_stats'] = _compute_secondary_stats_distribution(records)
            for stat in stats['secondary_stats']:
                stat['sample_size'] = sum(bool((row.get('stats_json') or {}).get(stat['key'])) for row in records)
            stats['race_distribution'] = _compute_race_distribution([row for row in records if row.get('race')])
            _omit_unavailable_log_statistics(stats)
        phase_timings['gear_statistics'] += time.monotonic() - phase_started

        if full:
            # 详细模式：Top 5 玩家（与统计口径使用同一批筛选样本）
            full_records = [dict(r) for r in selected_records]
            stats['top5'] = sorted(full_records, key=lambda r: r['dps'] or 0, reverse=True)[:5]
            # 格式化 top5 通关时间
            for r in stats['top5']:
                if r.get('clear_time'):
                    r['clear_time_fmt'] = _ms_to_time(r['clear_time'])

        return stats

    # ========== 团本统计 ==========

    @staticmethod
    def get_raid_overview(class_name, spec_name, season_id=None, difficulty=5):
        """该专精在指定团本难度各 Boss 的统计概览。"""
        if not season_id:
            season = SeasonMeta.objects.filter(is_active=True).first()
            if not season:
                return []
            season_id = season.id
        season = SeasonMeta.objects.filter(id=season_id).first()
        if not season or not season.raid_encounters:
            return []
        # Group by zone if raid_zones data is available
        if season.raid_zones:
            zones = []
            for rz in season.raid_zones:
                zone_cn = RAID_ZONE_CN.get(rz.get('name', ''), rz.get('name', ''))
                zone_bosses = []
                for enc in rz.get('encounters', []):
                    cn_name = RAID_BOSS_CN.get(enc['name'], enc['name'])
                    stats = SpecStatsService._compute_raid_stats(
                        season_id, enc['id'], cn_name, class_name, spec_name, difficulty=difficulty
                    )
                    zone_bosses.append(stats)
                if zone_bosses:
                    zones.append({
                        'zone_id': rz.get('id'),
                        'zone_name': rz.get('name', ''),
                        'zone_cn': zone_cn,
                        'bosses': zone_bosses,
                    })
            return zones
        else:
            # Fallback: flat list (backward compat)
            bosses = []
            for enc in season.raid_encounters:
                cn_name = RAID_BOSS_CN.get(enc['name'], enc['name'])
                stats = SpecStatsService._compute_raid_stats(
                    season_id, enc['id'], cn_name, class_name, spec_name, difficulty=difficulty
                )
                bosses.append(stats)
            return [{'zone_id': 0, 'zone_name': '', 'zone_cn': '', 'bosses': bosses}]

    @staticmethod
    def get_raid_detail(boss_id, class_name, spec_name, season_id=None, difficulty=5):
        """单 Boss 详情；默认只读 Mythic，绝不混合 Heroic。"""
        if not season_id:
            season = SeasonMeta.objects.filter(is_active=True).first()
            if not season:
                return None
            season_id = season.id

        qs = SpecRaidRanking.objects.filter(
            season_id=season_id, boss_id=boss_id,
            class_name=class_name, spec_name=spec_name, metric=spec_ranking_metric(class_name, spec_name), difficulty=difficulty
        )
        if not qs.exists():
            return None

        boss_name = qs.first().boss_name
        cn_name = RAID_BOSS_CN.get(boss_name, boss_name)
        stats = SpecStatsService._compute_raid_stats(
            season_id, boss_id, cn_name, class_name, spec_name, full=True, difficulty=difficulty
        )
        # Add zone info if available
        zone_rec = qs.first()
        if zone_rec and zone_rec.raid_zone_name:
            stats['raid_zone_id'] = zone_rec.raid_zone_id
            stats['raid_zone_name'] = zone_rec.raid_zone_name
            stats['raid_zone_cn'] = RAID_ZONE_CN.get(zone_rec.raid_zone_name, zone_rec.raid_zone_name)
        return stats

    @staticmethod
    def _compute_raid_stats(season_id, boss_id, boss_name, class_name, spec_name, full=False, difficulty=5):
        """只聚合对应 WCL 日志；不读取人物当前资料。"""
        from botend.services.raid_aggregation import select_raid_records
        rows = select_raid_records(
            season_id, boss_id, class_name, spec_name, difficulty,
            hydrate_fields=('id', 'report_code', 'fight_id', 'character_name', 'region', 'realm',
                            'dps', 'metric', 'kill_time', 'faction', 'last_updated'))
        # 全样本属性由日志提供，只有榜首五条需要保留原始排名详情。
        if full and rows:
            top = {row['id']: row for row in SpecRaidRanking.objects.filter(
                pk__in=[r['id'] for r in rows[:5]], metric=spec_ranking_metric(class_name, spec_name)
            ).values()}
            rows[:5] = [top.get(row['id'], row) for row in rows[:5]]
        return SpecStatsService._compute_raid_records(
            rows, season_id, boss_id, boss_name, class_name, spec_name, full=full)

    @staticmethod
    def _compute_raid_records(records, season_id, boss_id, boss_name, class_name, spec_name,
                              full=False, *, enriched_records=None, phase_timings=None,
                              prepared_log_records=None, talent_provider=None, cached_log_statistics=None):
        # 装备、天赋、属性与大秘境共用同一日志投影，避免两套来源规则漂移。
        from botend.services.wcl_combatant_snapshot import _fight_key
        records = [row for row in records if _fight_key(row)]
        result = SpecStatsService._compute_dungeon_records(
            records, season_id, boss_id, boss_name, class_name, spec_name, full=full,
            enriched_records=enriched_records, phase_timings=phase_timings,
            prepared_log_records=prepared_log_records, talent_provider=talent_provider,
            cached_log_statistics=cached_log_statistics)
        result['boss_id'] = result.pop('dungeon_id')
        result['boss_name'] = result.pop('dungeon_name')
        times = sorted(row['kill_time'] for row in records if row.get('kill_time'))
        if times:
            avg, median = sum(times) // len(times), _percentile(times, 50)
            result['kill_time'] = {'avg': avg, 'median': median,
                                   'avg_fmt': _ms_to_time(avg), 'median_fmt': _ms_to_time(median)}
        for row in result.get('top5', []):
            if row.get('kill_time'):
                row['kill_time_fmt'] = _ms_to_time(row['kill_time'])
        return result


LOG_STATISTIC_FIELDS = (
    'gear_popularity', 'trinket_popularity', 'gem_popularity', 'enchant_popularity',
    'secondary_stats', 'race_distribution', 'consumables',
)


def _omit_unavailable_log_statistics(result):
    """没有日志事实的具体板块不输出；部分缺失时保留实际有效样本。"""
    for key in ('gear_popularity', 'trinket_popularity', 'gem_popularity', 'enchant_popularity',
                'secondary_stats', 'race_distribution'):
        if not result.get(key):
            result.pop(key, None)
    sources = result.get('field_sources', {})
    if not any(group['samples'] for group in result.get('consumables', [])):
        sources.pop('consumables', None)
    if not result.get('secondary_stats'):
        sources.pop('secondary_stats', None)
    if not result.get('race_distribution'):
        sources.pop('race', None)
    if not any(result.get(key) for key in ('gear_popularity', 'trinket_popularity', 'gem_popularity', 'enchant_popularity')):
        sources.pop('gear', None)
    if not (result.get('talent_build_popularity') or {}).get('total'):
        result.pop('talent_build_popularity', None)
        sources.pop('talent_build_popularity', None)
    if not result.get('talent_sample_size'):
        for key in ('talent_popularity', 'talent_usage', 'talent_popularity_tree', 'talent_build_popularity'):
            result.pop(key, None)
        sources.pop('talent_usage', None)
        sources.pop('talent_build_popularity', None)


# ========== 辅助函数 ==========

def _percentile(sorted_list, pct):
    """计算百分位数（已排序列表）"""
    if not sorted_list:
        return None
    k = (len(sorted_list) - 1) * pct / 100
    f = int(k)
    c = f + 1
    if c >= len(sorted_list):
        return sorted_list[-1]
    return sorted_list[f] + (k - f) * (sorted_list[c] - sorted_list[f])


def _stddev(values):
    """计算样本标准差，避免筛选后的内存样本再走 ORM aggregate。"""
    if len(values) <= 1:
        return 0
    avg = sum(values) / len(values)
    variance = sum((v - avg) ** 2 for v in values) / (len(values) - 1)
    return variance ** 0.5


def _dungeon_log_identity(row):
    # actorID is not persisted by the collector. Its actor identity is the
    # region/realm/name tuple; report+fight alone would collapse distinct actors.
    actor = tuple(str(row.get(key) or '').strip().casefold()
                  for key in ('region', 'realm', 'character_name'))
    if row.get('report_code') and row.get('fight_id') is not None and all(actor):
        return ('wcl', row['report_code'], row['fight_id'], actor)
    # Incomplete identity cannot prove duplication; do not collapse unknown logs.
    return ('row', row.get('id') if row.get('id') is not None else id(row))


DUNGEON_SAMPLE_FIELDS = (
    'id', 'report_code', 'fight_id',
    'talents_json', 'talent_build_code', 'gear_json', 'faction', 'guild_name',
    'character_name', 'realm', 'region', 'dps', 'keystone_level', 'clear_time', 'score',
)


def _select_dungeon_sample_records(qs, max_samples=100, *, hydrate_fields=None):
    """读取已入选的最多100人；旧数据只按DPS和身份去重，不再按层数、中位数缩减。"""
    from .wcl_combatant_snapshot import _fight_key, _realm
    fields = DUNGEON_SAMPLE_FIELDS if hydrate_fields is None else tuple(dict.fromkeys(('id', *hydrate_fields)))
    selection_fields = ('id', 'report_code', 'fight_id', 'character_name',
                        'realm', 'region', 'dps', 'keystone_level')
    selected, seen_players = [], set()
    if max_samples <= 0:
        return []
    rows = qs.exclude(report_code='').filter(fight_id__gt=0).order_by('-dps', 'pk').values(*selection_fields)
    for row in rows.iterator(chunk_size=100):
        player = (str(row.get('region') or '').strip().casefold(), _realm(row.get('realm')),
                  str(row.get('character_name') or '').strip().casefold())
        if not _fight_key(row) or not all(player) or player[2] == 'anonymous' or player in seen_players:
            continue
        seen_players.add(player)
        selected.append(row)
        if len(selected) >= max_samples:
            break
    return _hydrate_dungeon_samples(qs, selected, fields)


def _hydrate_dungeon_samples(qs, selected, fields):
    if not selected:
        return selected
    payloads = {row['id']: row for row in qs.filter(
        id__in=[row['id'] for row in selected],
    ).values(*fields)}
    return [payloads[row['id']] for row in selected if row['id'] in payloads]


def _ms_to_time(ms):
    """毫秒转 M:SS 格式"""
    if not ms:
        return None
    total_seconds = int(ms / 1000)
    minutes = total_seconds // 60
    seconds = total_seconds % 60
    return f"{minutes}:{seconds:02d}"


def _lookup_dungeon_cn(name):
    """Robust dungeon name → Chinese translation lookup.

    Tries direct match, case-insensitive match, and slug-to-name match
    (e.g. 'algeth-ar-academy' → "Algeth'ar Academy").
    """
    if not name:
        return name

    # 1. Direct match
    if name in DUNGEON_CN:
        return DUNGEON_CN[name]

    # 2. Case-insensitive match
    name_lower = name.lower()
    for key, val in DUNGEON_CN.items():
        if key.lower() == name_lower:
            return val

    # 3. Slug-to-name match (normalise away hyphens, apostrophes, spaces, commas)
    def _norm(s):
        return s.lower().replace("'", "").replace("-", "").replace(" ", "").replace(",", "")

    name_norm = _norm(name)
    for key, val in DUNGEON_CN.items():
        if _norm(key) == name_norm:
            return val

    return name


def _talent_tree_label(tree_type):
    mapping = {
        'class': '职业天赋',
        'spec': '专精天赋',
        'hero': '英雄天赋',
        'build_code': '导入代码',
    }
    return mapping.get(tree_type or 'spec', tree_type or '天赋')


def _talent_tree_render_title(tree_type, hero_index=None):
    if tree_type == 'hero' and hero_index:
        return f'英雄天赋 {hero_index}'
    return _talent_tree_label(tree_type)


def _is_placeholder_hero_subtree_name(name):
    if not name:
        return True
    normalized = str(name).strip().lower()
    return (
        normalized in {'ph', 'placeholder'}
        or '[dnt]' in normalized
        or normalized.startswith('ping cho:')
    )


def _hero_subtree_name_from_table(subtree_id, *, branch='retail', class_name='', spec_name=''):
    """正式服沿用标准目录，PTR 优先使用本分支精确专精的记录。"""
    if not subtree_id:
        return ''
    canonical_name = hero_subtree_name_by_id(subtree_id)
    if canonical_name and (class_name or spec_name) and canonical_name not in spec_hero_subtree_names(class_name, spec_name):
        return ''
    if canonical_name and branch == 'retail':
        return hero_subtree_name_zh(canonical_name)
    try:
        version = TalentVersionResolver.resolve(version_key=branch)
    except ValueError:
        return ''
    rows = WowTalentNodeMetadata.objects.filter(talent_version=version,
        tree_type='hero_anchor', db2_subtree_id=subtree_id).order_by('pk')
    if class_name or spec_name:
        rows = rows.filter(class_name=class_name, spec_name=spec_name)
    names = {hero_subtree_name_zh(row.name_zh or row.name) or row.name_zh or row.name for row in rows}
    names = {name for name in names if not _is_placeholder_hero_subtree_name(name)}
    if len(names) == 1:
        return names.pop()
    return hero_subtree_name_zh(canonical_name) if canonical_name else ''


def _stats_talent_version_filter():
    try:
        version = TalentVersionResolver.get_default(TalentVersionResolver.USAGE_STATS)
    except Exception:
        version = None
    return {'talent_version': version} if version else {}


def _hero_subtree_display_title(class_name, spec_name, subtree_id, hero_index=None, *, branch='retail'):
    return _hero_subtree_name_from_table(
        subtree_id, branch=branch, class_name=class_name, spec_name=spec_name,
    ) or _talent_tree_render_title('hero', hero_index)


def _hero_subtree_sort_key(subtree_key, nodes):
    count_score = sum((getattr(node, 'count', 0) or 0) for node in nodes)
    pct_score = sum((getattr(node, 'usage_pct', 0) or 0) for node in nodes)
    first_column = min((node.column or 999999 for node in nodes), default=999999)
    return (first_column, -count_score, -pct_score, -len(nodes), subtree_key)


def _has_valid_talent_payload(record):
    """Return True when a ranking record contains real talent nodes.

    WCL M+ rankings occasionally return empty combatant talent data for an
    otherwise valid DPS ranking. Those rows should remain in DPS/gear samples,
    but must not dilute talent usage percentages.
    """
    for raw in record.get('talents_json') or []:
        if isinstance(raw, dict) and raw.get('tree_type') != 'build_code':
            return True
    return False


def _valid_talent_records(records, class_name=None, spec_name=None, *, provider=None, context=None):
    """Reject talents contradicted by the target spec; keep ranking facts intact."""
    if not class_name or not spec_name:
        return [record for record in (records or []) if _has_valid_talent_payload(record)]
    allowed_heroes = spec_hero_subtree_ids(class_name, spec_name)
    if not allowed_heroes:
        return []
    provider = provider or TalentMetadataProvider(usage=TalentVersionResolver.USAGE_STATS)
    context = context if context is not None else {}
    accepted = []
    for record in records or []:
        if not _has_valid_talent_payload(record):
            continue
        code = str(record.get('talent_build_code') or '').strip()
        if code and not TalentBuildCodeDecoder.matches_spec(code, class_name, spec_name):
            continue
        mismatched = False
        for raw in record.get('talents_json') or []:
            if not isinstance(raw, dict) or raw.get('tree_type') == 'build_code':
                continue
            raw_subtree = _coerce_positive_int(raw.get('db2_subtree_id') or raw.get('db2SubtreeID'))
            if raw_subtree and raw_subtree not in allowed_heroes:
                mismatched = True
                break
            node = _request_normalized_talent_node(raw, provider, class_name, spec_name, context)
            if node and node.tree_type == 'hero' and node.db2_subtree_id and node.db2_subtree_id not in allowed_heroes:
                mismatched = True
                break
        if not mismatched:
            accepted.append(record)
    return accepted


def _build_decoder_node_key(node):
    tree_type = (node or {}).get('tree_type') or 'spec'
    node_id = _coerce_positive_int((node or {}).get('node_id'))
    return f'{tree_type}:{node_id}' if node_id else ''


def _add_selected_choice_options_from_build_code(record_nodes, build_code, decoder_nodes, decoder_nodes_by_key):
    """Add the actual alternative selected in a WCL ranking build code.

    WCL's structured talent payload only identifies a choice node itself, not
    its selected DB2 entry.  The row's frozen import string has the choice bit.
    Never use it unless the same base node was present in the WCL payload.
    """
    if not build_code or not decoder_nodes or not record_nodes:
        return
    decoded_states = TalentBuildCodeDecoder.decode_node_states(build_code, decoder_nodes)
    for base_key, state in decoded_states.items():
        if not state.get('selected') or not state.get('is_choice_node') or base_key not in record_nodes:
            continue
        base_node = decoder_nodes_by_key.get(base_key) or {}
        options = base_node.get('choice_options') or []
        try:
            choice_index = int(state.get('choice_selection'))
        except (TypeError, ValueError):
            continue
        if choice_index < 0 or choice_index >= len(options):
            continue
        selected_option = options[choice_index]
        if not isinstance(selected_option, dict):
            continue
        option_node = TalentNodeModel.from_raw({
            **selected_option,
            'tree_type': base_node.get('tree_type') or 'spec',
            'points': state.get('points') or 1,
            'selected': True,
        })
        option_key = _build_talent_node_key(option_node)
        if option_key:
            if any(option.get('node_id') == base_node.get('node_id') for option in options):
                record_nodes.pop(base_key)
            record_nodes[option_key] = option_node


def _build_talent_usage_snapshot(records, class_name, spec_name, *, provider=None):
    """聚合统计页热门天赋所需的节点、使用率、玩家样本与父子连线。"""
    provider = provider or TalentMetadataProvider(usage=TalentVersionResolver.USAGE_STATS)
    normalization_context = {}
    records = _valid_talent_records(
        records, class_name, spec_name, provider=provider, context=normalization_context,
    )
    total = len(records)
    decoder_nodes = provider.get_decoder_node_list(class_name)
    decoder_nodes_by_key = {
        _build_decoder_node_key(node): node
        for node in decoder_nodes
        if _build_decoder_node_key(node)
    }
    usage = {}
    canonical_nodes = {}
    parent_edges = defaultdict(Counter)

    hero_subtree_counts = Counter()
    # Snapshot-local only: the entire raw observation (including points, choice,
    # source and metadata overrides) is the key, never just the node identity.
    # Nodes are read-only during this loop; rendering happens after it completes.
    for record_index, record in enumerate(records):
        record_nodes = {}
        identity_lookup = {}
        for raw in record.get('talents_json') or []:
            node = _request_normalized_talent_node(raw, provider, class_name, spec_name, normalization_context)
            if not node or node.tree_type == 'build_code':
                continue
            node_key = _build_talent_node_key(node)
            if not node_key:
                continue
            existing = record_nodes.get(node_key)
            if existing is None or _score_talent_node(node) >= _score_talent_node(existing):
                record_nodes[node_key] = node

        # 日志及其工作缓存已按 Entry 解析，导入码是同一事实的导出结果。
        if '_log_talent_state' not in record:
            _add_selected_choice_options_from_build_code(
                record_nodes, record.get('talent_build_code'), decoder_nodes, decoder_nodes_by_key,
            )

        selected_hero_subtrees = {
            node.db2_subtree_id
            for node in record_nodes.values()
            if node.tree_type == 'hero' and node.db2_subtree_id
        }
        for subtree_id in selected_hero_subtrees:
            hero_subtree_counts[subtree_id] += 1

        player_payload = _talent_usage_player_payload(record, record_index) if record_nodes else None
        for node_key, node in record_nodes.items():
            usage_item = usage.get(node_key)
            if usage_item is None:
                usage_item = usage[node_key] = {
                    'node_key': node_key,
                    'tree_type': node.tree_type or 'spec',
                    'tree_label': _talent_tree_label(node.tree_type),
                    'spell_id': node.spell_id,
                    'talent_id': node.talent_id,
                    'node_id': node.node_id,
                    'name': node.name or (f"技能ID {node.spell_id or node.talent_id or node.node_id}"),
                    'icon': node.icon or '',
                    'points': 0,
                    'max_points': node.max_points or 1,
                    '_point_counts': Counter(),
                    'count': 0,
                    'top_players': [],
                    '_player_keys': set(),
                }
            max_points = max(1, int(node.max_points or 1))
            selected_points = min(max(1, int(node.points or 1)), max_points)
            usage_item['count'] += 1
            usage_item['points'] = max(usage_item.get('points') or 0, selected_points)
            usage_item['max_points'] = max(usage_item.get('max_points') or 1, max_points)
            usage_item['_point_counts'][selected_points] += 1
            player_key = player_payload.get('player_key')
            if player_key and player_key not in usage_item['_player_keys']:
                usage_item['_player_keys'].add(player_key)
                usage_item['top_players'].append(player_payload)
            if node_key not in canonical_nodes or _score_talent_node(node) >= _score_talent_node(canonical_nodes[node_key]):
                canonical_nodes[node_key] = node
                usage_item.update({
                    'spell_id': node.spell_id,
                    'talent_id': node.talent_id,
                    'node_id': node.node_id,
                    'name': node.name or usage_item['name'],
                    'icon': node.icon or usage_item['icon'],
                })
            _register_talent_identity(identity_lookup, node, node_key)

        for node_key, node in record_nodes.items():
            for raw_parent in node.parents or []:
                parent_id = _coerce_positive_int(raw_parent)
                parent_key = identity_lookup.get(parent_id) if parent_id is not None else None
                if not parent_key or parent_key == node_key:
                    continue
                parent_edges[node_key][parent_key] += 1

    usage_list = []
    for node_key, item in usage.items():
        max_points = max(1, int(item.get('max_points') or 1))
        selection_pct = round(item['count'] / total * 100, 1) if total else 0
        point_distribution = [
            {
                'points': points,
                'count': (item.get('_point_counts') or {}).get(points, 0),
                'pct': round((item.get('_point_counts') or {}).get(points, 0) / total * 100, 1) if total else 0,
            }
            for points in range(1, max_points + 1)
        ]
        top_players = sorted(
            item.get('top_players') or [],
            key=lambda player: (player.get('sort_score') or 0, player.get('dps') or 0),
            reverse=True,
        )[:5]
        clean_item = {
            key: value
            for key, value in item.items()
            if key not in {'_player_keys', '_point_counts', 'top_players'}
        }
        usage_list.append({
            **clean_item,
            'usage_pct': selection_pct,
            'pct': selection_pct,
            'selection_pct': selection_pct,
            'point_distribution': point_distribution,
            'top_players': [
                {key: value for key, value in player.items() if key not in {'player_key', 'sort_score'}}
                for player in top_players
            ],
        })

    usage_list.sort(key=lambda item: (-item['usage_pct'], item['name']))
    usage_map = {item['node_key']: item for item in usage_list}
    return {
        'total': total,
        'usage_list': usage_list,
        'usage_map': usage_map,
        'canonical_nodes': canonical_nodes,
        'observed_slots': _observed_talent_slots(decoder_nodes, usage_map),
        'parent_edges': parent_edges,
        'hero_subtree_counts': dict(hero_subtree_counts),
    }


def _talent_usage_player_payload(record, record_index):
    character_name = (record.get('character_name') or '').strip() or '未知玩家'
    realm = (record.get('realm') or '').strip()
    region = (record.get('region') or '').strip()
    dps = record.get('dps') or 0
    score = record.get('score') or 0
    player_key = ':'.join([
        (region or '').lower(),
        (realm or '').lower(),
        character_name.lower(),
    ]) or f'row:{record_index}'
    return {
        'player_key': player_key,
        'name': character_name,
        'realm': realm,
        'region': region,
        'dps': dps,
        'dps_fmt': f'{dps:,.0f}' if dps else '',
        'score': score,
        'score_fmt': f'{score:.1f}' if score else '',
        'sort_score': dps,
    }


def _compute_talent_popularity(records, top_n=20, snapshot=None):
    """计算天赋选取率（以 spellID 为 key）"""
    if snapshot is not None:
        result = {}
        for item in (snapshot.get('usage_list') or [])[:top_n]:
            sid = item.get('spell_id') or item.get('talent_id')
            if not sid:
                continue
            result[str(sid)] = {
                'count': item.get('count', 0),
                'max_points': item.get('max_points', 1),
                'pct': item.get('usage_pct', 0),
                'selection_pct': item.get('selection_pct', 0),
                'point_distribution': item.get('point_distribution') or [],
                'name': item.get('name', ''),
                'icon': item.get('icon', ''),
            }
        return result

    records = _valid_talent_records(records)
    talent_counts = Counter()
    talent_max_points = {}
    talent_point_distributions = defaultdict(Counter)
    talent_info = {}  # spellID → {name, icon}
    total = len(records)

    for r in records:
        talents = normalize_talent_payload(r.get('talents_json') or []).get('nodes', [])
        for t in talents:
            if t.get('tree_type') == 'build_code':
                continue
            # 优先用 spellID（Wowhead 用），fallback 到 talentID
            sid = t.get('spell_id') or t.get('talent_id')
            if sid:
                max_points = max(1, int(t.get('max_points') or 1))
                selected_points = min(max(1, int(t.get('points') or 1)), max_points)
                talent_counts[sid] += 1
                talent_max_points[sid] = max(talent_max_points.get(sid, 1), max_points)
                talent_point_distributions[sid][selected_points] += 1
                if sid not in talent_info:
                    talent_info[sid] = {
                        'name': t.get('name', ''),
                        'icon': t.get('icon', ''),
                    }

    # 按选过该节点的人数降序；多级天赋的各点数选择率单独输出。
    result = {}
    ordered_talents = sorted(
        talent_counts,
        key=lambda sid: (
            -talent_counts[sid],
            str(sid),
        ),
    )[:top_n]
    for sid in ordered_talents:
        count = talent_counts[sid]
        max_points = talent_max_points[sid]
        info = talent_info.get(sid, {})
        result[str(sid)] = {
            'count': count,
            'max_points': max_points,
            'pct': round(count / total * 100, 1) if total else 0,
            'selection_pct': round(count / total * 100, 1) if total else 0,
            'point_distribution': [
                {
                    'points': points,
                    'count': talent_point_distributions[sid].get(points, 0),
                    'pct': round(talent_point_distributions[sid].get(points, 0) / total * 100, 1) if total else 0,
                }
                for points in range(1, max_points + 1)
            ],
            'name': info.get('name', ''),
            'icon': info.get('icon', ''),
        }
    return result


def _compute_talent_usage(records, class_name, spec_name, top_n=20, snapshot=None):
    """返回更适合页面展示的天赋使用率列表。"""
    snapshot = snapshot or _build_talent_usage_snapshot(records, class_name, spec_name)
    return [dict(item) for item in snapshot['usage_list'][:top_n]]


def _request_normalized_talent_node(raw, provider, class_name, spec_name, context):
    if isinstance(raw, dict) and raw.get('_log_resolved'):
        return TalentNodeModel.from_raw(raw)
    # Full observation, including source overrides, choice, points and parents.
    # Consumers only read the model; per-record dictionaries are built afresh.
    if context is None:
        return _normalize_stats_talent_node(raw, provider, class_name, spec_name)
    try:
        key = ('normalized', json.dumps(raw, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError):
        return _normalize_stats_talent_node(raw, provider, class_name, spec_name)
    if key not in context:
        context[key] = _normalize_stats_talent_node(raw, provider, class_name, spec_name)
    return context[key]


def _talent_build_record_state(record, provider, class_name, spec_name, context=None):
    """返回一条排行记录的完整天赋状态，保留点数和二选一信息。"""
    nodes_by_key = {}
    hero_nodes_by_subtree = defaultdict(list)
    for raw in record.get('talents_json') or []:
        node = _request_normalized_talent_node(raw, provider, class_name, spec_name, context)
        if not node or node.tree_type == 'build_code':
            continue
        node_key = _build_talent_node_key(node)
        if not node_key:
            continue
        if node.tree_type == 'hero':
            hero_nodes_by_subtree[getattr(node, 'db2_subtree_id', 0) or 0].append(node)
        existing = nodes_by_key.get(node_key)
        if existing is None or _score_talent_node(node) >= _score_talent_node(existing):
            nodes_by_key[node_key] = node

    hero_summary = _build_hero_talent_summary(hero_nodes_by_subtree, class_name, spec_name, context=context)
    return {
        'keys': set(nodes_by_key.keys()),
        'nodes': {
            node_key: {
                'node_key': node_key,
                'tree_type': node.tree_type or 'spec',
                'tree_label': _talent_tree_label(node.tree_type),
                'spell_id': node.spell_id,
                'talent_id': node.talent_id,
                'node_id': node.node_id,
                'name': node.name or (f"技能ID {node.spell_id or node.talent_id or node.node_id}"),
                'icon': node.icon or '',
                'points': max(1, int(node.points or 1)),
                'max_points': max(1, int(node.max_points or 1)),
                'is_choice_node': bool(node.is_choice_node),
                'choice_selection': node.choice_selection,
                'choice_key': (
                    _talent_build_choice_payload(node.to_dict(), node.choice_selection).get('key')
                    if node.is_choice_node else None
                ),
                'choice_name': (
                    _talent_build_choice_payload(node.to_dict(), node.choice_selection).get('name')
                    if node.is_choice_node else ''
                ),
                'choice_options': [dict(option) for option in (node.choice_options or [])],
            }
            for node_key, node in nodes_by_key.items()
        },
        'hero_talent_summary': hero_summary,
    }


def _talent_build_choice_payload(node, choice_selection):
    """返回二选一节点实际选择的选项；无法解析时保留索引。"""
    options = (node or {}).get('choice_options') or []
    try:
        choice_index = int(choice_selection)
    except (TypeError, ValueError):
        choice_index = 0
    option = options[choice_index] if 0 <= choice_index < len(options) else {}
    return {
        'index': choice_index,
        'key': (
            option.get('node_id') or option.get('talent_id')
            or option.get('spell_id') or option.get('display_spell_id')
            or choice_index
        ),
        'name': option.get('name') or option.get('name_zh') or f'选项 {choice_index + 1}',
        'spell_id': option.get('spell_id') or option.get('display_spell_id'),
        'icon': option.get('icon') or '',
    }


def _talent_build_semantic_state(record, provider, class_name, spec_name, decoder_nodes, decoder_nodes_by_key, context=None):
    """将原始字符串和结构化节点合并为可比较、可归类的规范状态。"""
    if record.get('_log_talent_state'):
        state = record['_log_talent_state']
        signature = tuple(sorted(
            (key, node['points'], node.get('choice_key') or -1)
            for key, node in state['nodes'].items()
        ))
        return signature, state
    structured_state = _talent_build_record_state(record, provider, class_name, spec_name, context=context)
    structured_nodes = structured_state.get('nodes') or {}
    structured_nodes_by_alias = {}
    for structured_key, structured_node in structured_nodes.items():
        structured_nodes_by_alias.setdefault(structured_key, structured_node)
        for alias in TalentBuildCodeService._node_alias_keys_for_matching(structured_node):
            structured_nodes_by_alias.setdefault(alias, structured_node)
    decoder_keys_by_alias = context.get('decoder_aliases') if context is not None else None
    if decoder_keys_by_alias is None:
        decoder_keys_by_alias = {}
        for decoder_key, decoder_node in decoder_nodes_by_key.items():
            decoder_keys_by_alias.setdefault(decoder_key, decoder_key)
            for alias in TalentBuildCodeService._node_alias_keys_for_matching(decoder_node):
                decoder_keys_by_alias.setdefault(alias, decoder_key)
        if context is not None:
            context['decoder_aliases'] = decoder_keys_by_alias
    build_code = str(record.get('talent_build_code') or '').strip()
    decode_key = ('decoded', build_code)
    if context is not None and decode_key in context:
        decoded_states = context[decode_key]
    else:
        decoded_states = TalentBuildCodeDecoder.decode_node_states(build_code, decoder_nodes) if decoder_nodes else {}
        if context is not None:
            context[decode_key] = decoded_states
    # Cache only raw decoding. Stale-code fallback must still run for every
    # record's structured nodes; it returns fresh mappings, not mutations.
    if decoded_states:
        decoded_states = TalentBuildCodeService._prefer_structured_nodes_when_build_code_looks_stale(
            decoded_states,
            record.get('talents_json') or [],
            decoder_nodes,
            class_name=class_name,
            spec_name=spec_name,
        )

    if not decoded_states:
        signature = tuple(sorted(
            (
                node_key,
                max(1, int(node.get('points') or 1)),
                int(node.get('choice_selection') or 0) if node.get('is_choice_node') else -1,
            )
            for node_key, node in structured_nodes.items()
        ))
        return signature, structured_state

    semantic_nodes = {}
    for node_key, decoded_state in decoded_states.items():
        if not decoded_state.get('selected') or int(decoded_state.get('points') or 0) <= 0:
            continue
        canonical_node_key = node_key
        decoder_node = decoder_nodes_by_key.get(canonical_node_key) or {}
        structured_node = structured_nodes_by_alias.get(node_key)
        if not decoder_node and structured_node:
            for alias in TalentBuildCodeService._node_alias_keys_for_matching(structured_node):
                mapped_key = decoder_keys_by_alias.get(alias)
                if mapped_key:
                    canonical_node_key = mapped_key
                    decoder_node = decoder_nodes_by_key.get(mapped_key) or {}
                    break
        if not structured_node:
            for alias in TalentBuildCodeService._node_alias_keys_for_matching(decoder_node):
                structured_node = structured_nodes_by_alias.get(alias)
                if structured_node:
                    break
        structured_node = structured_node or {}
        source = dict(decoder_node)
        source.update({
            key: value
            for key, value in structured_node.items()
            if value not in (None, '', [])
        })
        points = max(1, int(decoded_state.get('points') or source.get('points') or 1))
        is_choice_node = bool(decoded_state.get('is_choice_node') or source.get('is_choice_node'))
        choice_selection = int(decoded_state.get('choice_selection') or 0) if is_choice_node else None
        choice = _talent_build_choice_payload(source, choice_selection) if is_choice_node else {}
        semantic_nodes[canonical_node_key] = {
            'node_key': canonical_node_key,
            'tree_type': source.get('tree_type') or canonical_node_key.partition(':')[0] or 'spec',
            'tree_label': _talent_tree_label(source.get('tree_type') or canonical_node_key.partition(':')[0]),
            'spell_id': choice.get('spell_id') or source.get('display_spell_id') or source.get('spell_id'),
            'talent_id': source.get('talent_id'),
            'node_id': source.get('node_id'),
            'name': source.get('name') or canonical_node_key,
            'icon': choice.get('icon') or source.get('icon') or '',
            'points': points,
            'max_points': max(1, int(source.get('max_points') or 1)),
            'is_choice_node': is_choice_node,
            'choice_selection': choice_selection,
            'choice_key': choice.get('key') if is_choice_node else None,
            'choice_name': choice.get('name') if is_choice_node else '',
            'choice_options': [dict(option) for option in (source.get('choice_options') or [])],
        }

    signature = tuple(sorted(
        (
            node_key,
            node.get('points') or 1,
            node.get('choice_key') if node.get('is_choice_node') else -1,
        )
        for node_key, node in semantic_nodes.items()
    ))
    return signature, {
        'keys': set(semantic_nodes.keys()),
        'nodes': semantic_nodes,
        'hero_talent_summary': structured_state.get('hero_talent_summary') or [],
    }


def _build_hero_talent_summary(hero_nodes_by_subtree, class_name, spec_name, context=None):
    """Summarize selected hero subtree names for a build row."""
    if not hero_nodes_by_subtree:
        return []

    subtree_ids = [subtree_id for subtree_id in hero_nodes_by_subtree.keys() if subtree_id]
    # The exact subtree set determines names, never the player's node count.
    cache_key = ('hero_names', frozenset(hero_nodes_by_subtree))
    if context is not None and cache_key in context:
        names = context[cache_key]
        return [dict(subtree_id=subtree_id, name=names[subtree_id], selected_count=len(nodes))
                for subtree_id, nodes in sorted(hero_nodes_by_subtree.items(), key=lambda item: item[0] or 0)]
    anchor_names = {}
    if subtree_ids:
        anchors = WowTalentNodeMetadata.objects.filter(
            class_name=class_name or '',
            spec_name=spec_name or '',
            tree_type='hero_anchor',
            db2_subtree_id__in=subtree_ids,
        ).exclude(name='').values('db2_subtree_id', 'name', 'name_zh')
        for anchor in anchors:
            anchor_name = anchor.get('name') or ''
            anchor_names[anchor['db2_subtree_id']] = anchor.get('name_zh') or hero_subtree_name_zh(anchor_name) or anchor_name

    summary = []
    for subtree_id, nodes in sorted(hero_nodes_by_subtree.items(), key=lambda item: item[0] or 0):
        fallback_name = f"英雄天赋 {subtree_id}" if subtree_id else '英雄天赋'
        summary.append({
            'subtree_id': subtree_id,
            'name': hero_subtree_name_zh(hero_subtree_name_by_id(subtree_id)) or _hero_subtree_name_from_table(subtree_id) or anchor_names.get(subtree_id) or fallback_name,
            'selected_count': len(nodes),
        })
    if context is not None:
        context[cache_key] = {item['subtree_id']: item['name'] for item in summary}
    return summary


def _compute_talent_build_popularity(records, class_name, spec_name, top_n=20, *, provider=None, trees=()):
    """日志投影保留全部方案，旧调用方仍可使用有界的历史语义投影。"""
    is_log = any('_log_talent_status' in row for row in records or [])
    result = _aggregate_talent_build_popularity(
        records, class_name, spec_name, top_n=(len(records) or 1) if is_log else top_n,
        provider=provider)
    if is_log:
        from botend.services.log_talent_analysis import add_template_analysis
        states = {}
        for row in records:
            state = row.get('_log_talent_state')
            if state:
                signature = tuple(sorted((key, node['points'], node.get('choice_key') or -1)
                                         for key, node in state['nodes'].items()))
                states[hashlib.sha256(repr(signature).encode()).hexdigest()] = state
        return add_template_analysis(result, states, records, trees)
    return result


def _aggregate_talent_build_popularity(records, class_name, spec_name, top_n=20, *, provider=None):
    """按解码后的天赋语义聚合，并输出与最热门模板状态的完整差异。"""
    coded_records = [record for record in records or []
                     if record.get('_log_talent_state') or str(record.get('talent_build_code') or '').strip()]
    if not coded_records:
        return {
            'semantic_state_version': 2,
            'total': 0,
            'template_code': '',
            'template_count': 0,
            'hero_groups': [],
            'builds': [],
        }
    provider = provider or TalentMetadataProvider(usage=TalentVersionResolver.USAGE_STATS)
    context = {}
    candidate_records = []
    for record in _valid_talent_records(coded_records, class_name, spec_name, provider=provider, context=context):
        candidate_records.append((record, str(record['talent_build_code']).strip()))

    if not candidate_records:
        return {
            'semantic_state_version': 2,
            'total': 0,
            'template_code': '',
            'template_count': 0,
            'hero_groups': [],
            'builds': [],
        }

    decoder_nodes = list(provider.get_decoder_node_list(class_name) or [])
    decoder_nodes_by_key = {
        TalentBuildCodeService._build_node_key(node): node
        for node in decoder_nodes
        if TalentBuildCodeService._build_node_key(node)
    }
    build_counter = Counter()
    build_states = {}
    build_players_by_key = {}
    build_players = {}
    raw_code_counts = defaultdict(Counter)
    raw_code_first_seen = {}
    total = 0
    first_seen_order = {}

    def _hero_group(state):
        heroes = state.get('hero_talent_summary') or []
        if not heroes:
            return ('unknown',), '未解析英雄天赋'
        return (
            tuple(hero.get('subtree_id') or hero.get('name') or 'unknown' for hero in heroes),
            ' · '.join(hero.get('name') or '未解析英雄天赋' for hero in heroes),
        )

    for record, build_code in candidate_records:
        total += 1
        signature, state = _talent_build_semantic_state(
            record, provider, class_name, spec_name, decoder_nodes, decoder_nodes_by_key,
            context=context,
        )
        group_key, hero_talent_name = _hero_group(state)
        # 无法得到任何节点状态时保留原始字符串边界，避免把未知数据错误合并。
        if not signature:
            signature = ((f'raw:{build_code}', 0, -1),)
        build_key = (group_key, signature)
        if build_key not in first_seen_order:
            first_seen_order[build_key] = len(first_seen_order)
            build_states[build_key] = state
            build_states[build_key]['hero_talent_name'] = hero_talent_name
        build_counter[build_key] += 1
        raw_code_counts[build_key][build_code] += 1
        raw_code_first_seen.setdefault(build_code, len(raw_code_first_seen))
        player_payload = _talent_usage_player_payload(record, total)
        player_key = player_payload.get('player_key')
        if player_key:
            build_player_map = build_players.setdefault(build_key, {})
            if player_key not in build_player_map:
                build_player_map[player_key] = player_payload
            players_by_key = build_players_by_key.setdefault(build_key, defaultdict(dict))
            for node_key in state.get('keys') or set():
                if player_key not in players_by_key[node_key]:
                    players_by_key[node_key][player_key] = player_payload

    if not build_counter:
        return {
            'semantic_state_version': 2,
            'total': 0,
            'template_code': '',
            'template_count': 0,
            'hero_groups': [],
            'builds': [],
        }

    def _representative_code(build_key):
        counts = {code: count for code, count in (raw_code_counts.get(build_key) or {}).items() if code}
        if not counts:
            return ''
        return min(
            counts,
            key=lambda code: (-counts[code], raw_code_first_seen.get(code, 0)),
        )

    grouped_codes = {}
    for build_key, count in build_counter.items():
        state = build_states.get(build_key) or {}
        group_key = build_key[0]
        hero_talent_name = state.get('hero_talent_name') or '未解析英雄天赋'
        group = grouped_codes.setdefault(group_key, {
            'hero_talent_name': hero_talent_name,
            'hero_talent_summary': state.get('hero_talent_summary') or [],
            'codes': [],
            'first_seen_order': first_seen_order.get(build_key, 0),
        })
        group['codes'].append((build_key, count))
        group['first_seen_order'] = min(group['first_seen_order'], first_seen_order.get(build_key, 0))

    def _node_payload(node_map, node_key, build_key_for_players, template_nodes):
        payload = dict(node_map.get(node_key) or template_nodes.get(node_key) or {'node_key': node_key, 'name': node_key, 'icon': ''})
        players = list((build_players_by_key.get(build_key_for_players, {}).get(node_key) or {}).values())
        top_players = sorted(
            players,
            key=lambda player: (player.get('sort_score') or 0, player.get('dps') or 0),
            reverse=True,
        )[:5]
        payload['top_players'] = [
            {key: value for key, value in player.items() if key not in {'player_key', 'sort_score'}}
            for player in top_players
        ]
        return payload

    hero_groups = []
    for group in sorted(grouped_codes.values(), key=lambda item: item['first_seen_order']):
        ordered = sorted(
            group['codes'],
            key=lambda item: (-item[1], first_seen_order.get(item[0], 0)),
        )[:top_n]
        template_key, template_count = ordered[0]
        template_code = _representative_code(template_key)
        template_state = build_states.get(template_key) or {'keys': set(), 'nodes': {}}
        template_keys = template_state.get('keys') or set()
        template_nodes = template_state.get('nodes') or {}
        group_total = sum(count for _, count in group['codes'])
        builds = []
        for index, (build_key, count) in enumerate(ordered, start=1):
            build_code = _representative_code(build_key)
            state = build_states.get(build_key) or {'keys': set(), 'nodes': {}}
            keys = state.get('keys') or set()
            nodes = state.get('nodes') or {}
            build_top_players = sorted(
                (build_players.get(build_key) or {}).values(),
                key=lambda player: (player.get('sort_score') or 0, player.get('dps') or 0),
                reverse=True,
            )[:5]
            added_keys = sorted(keys - template_keys, key=lambda key: (nodes.get(key, {}).get('tree_type', ''), nodes.get(key, {}).get('name', key)))
            missing_keys = sorted(template_keys - keys, key=lambda key: (template_nodes.get(key, {}).get('tree_type', ''), template_nodes.get(key, {}).get('name', key)))
            changed_keys = sorted(
                (
                    key for key in keys & template_keys
                    if (
                        int((nodes.get(key) or {}).get('points') or 1)
                        != int((template_nodes.get(key) or {}).get('points') or 1)
                    ) or (
                        (nodes.get(key) or {}).get('choice_key')
                        != (template_nodes.get(key) or {}).get('choice_key')
                    )
                ),
                key=lambda key: (nodes.get(key, {}).get('tree_type', ''), nodes.get(key, {}).get('name', key)),
            )
            changed_talents = []
            for node_key in changed_keys:
                current_node = nodes.get(node_key) or {}
                template_node = template_nodes.get(node_key) or {}
                payload = _node_payload(nodes, node_key, build_key, template_nodes)
                payload.update({
                    'template_points': int(template_node.get('points') or 1),
                    'points': int(current_node.get('points') or 1),
                    'template_choice_name': template_node.get('choice_name') or '',
                    'choice_name': current_node.get('choice_name') or '',
                })
                changed_talents.append(payload)
            builds.append({
                'state_key': hashlib.sha256(repr(build_key[1]).encode()).hexdigest(),
                'rank': index,
                'code': build_code,
                'count': count,
                'pct': round(count / group_total * 100, 1) if group_total else 0,
                'is_template': build_key == template_key,
                'merged_code_count': len(raw_code_counts.get(build_key) or {}),
                'top_players': [
                    {key: value for key, value in player.items() if key not in {'player_key', 'sort_score'}}
                    for player in build_top_players
                ],
                'hero_talent_summary': state.get('hero_talent_summary') or [],
                'diff_count': len(added_keys) + len(missing_keys) + len(changed_keys),
                'added_talents': [_node_payload(nodes, key, build_key, template_nodes) for key in added_keys],
                'missing_talents': [_node_payload(template_nodes, key, template_key, template_nodes) for key in missing_keys],
                'changed_talents': changed_talents,
            })
        hero_groups.append({
            'hero_talent_name': group['hero_talent_name'],
            'hero_talent_summary': group['hero_talent_summary'],
            'total': group_total,
            'template_code': template_code,
            'template_count': template_count,
            'builds': builds,
        })

    first_group = hero_groups[0]
    return {
        'semantic_state_version': 2,
        'total': total,
        'template_code': first_group['template_code'],
        'template_count': first_group['template_count'],
        'hero_groups': hero_groups,
        # 保留扁平投影，兼容仍消费旧字段的调用方；页面应使用 hero_groups 独立比较。
        'builds': [build for group in hero_groups for build in group['builds']],
    }


def _observed_talent_slots(decoder_nodes, usage_map):
    """按本版本的完整 TraitNode 取选项，必须有本专精实际选中的 Entry 作证。"""
    slots = defaultdict(list)
    for node in decoder_nodes:
        options = node.get('choice_options') or []
        tree = node.get('tree_type')
        if (tree not in ('class', 'spec', 'hero') or node.get('is_apex_talent')
                or node.get('row') is None or node.get('column') is None):
            continue
        for option in options or [node]:
            item = usage_map.get(f"{tree}:{option['node_id']}")
            if (item and item.get('count') and item.get('talent_id') == node.get('talent_id')
                    and item.get('spell_id') in (option.get('spell_id'), option.get('display_spell_id'))):
                key = (tree, node.get('db2_subtree_id') or 0, node['row'], node['column'])
                slots[key].append(node)
                break
    return {key: nodes[0] for key, nodes in slots.items() if len(nodes) == 1}


def _visible_slot_entries(observed, raw_nodes):
    """底图可能把同法术合为别名，或把真实分支藏在同坐标的另一个节点内。"""
    visible = set()
    for raw in raw_nodes:
        visible.add(raw.get('node_id'))
        visible.update(raw.get('node_aliases') or [])
        visible.update(option.get('node_id') for option in raw.get('choice_options') or [])
    # 职业解码表还包含隐藏英雄入口，不能仅凭选择位将它加回可见树。
    options = observed.get('choice_options') or [observed]
    if len(visible) > 1 and all(option['node_id'] in visible for option in options):
        return [dict(option) for option in options]
    return []


def _compute_talent_popularity_tree(records, class_name, spec_name, top_n=20, snapshot=None, *,
                                    provider=None, branch='retail'):
    """把热门天赋聚合成可直接给模板消费的 render_model。"""
    provider = provider or TalentMetadataProvider(usage=TalentVersionResolver.USAGE_STATS)
    snapshot = snapshot or _build_talent_usage_snapshot(records, class_name, spec_name, provider=provider)
    usage_list = snapshot.get('usage_list') or []
    usage_map = snapshot.get('usage_map') or {}
    hero_subtree_counts = snapshot.get('hero_subtree_counts') or {}
    total_samples = snapshot.get('total', 0)
    highlighted_keys = [item['node_key'] for item in usage_list[:top_n] if item.get('node_key')]

    # 使用全量节点作为底板
    full_tree_nodes = provider.get_full_tree_nodes(class_name, spec_name)
    if not full_tree_nodes:
        return {}
    full_tree_nodes = _filter_spec_nodes_by_usage_component(full_tree_nodes, usage_map)

    # 展示层去重/合并：同一坐标视为同一展示节点
    # 按 (tree_type, db2_subtree_id, row, column) 分组，row/column 缺失时用 identity 兜底
    display_groups = defaultdict(list)

    for raw_node in full_tree_nodes:
        tree_type = raw_node.get('tree_type') or 'spec'
        if tree_type == 'hero_anchor':
            continue

        node_id = raw_node.get('node_id')
        talent_id = raw_node.get('talent_id')
        spell_id = raw_node.get('spell_id')
        key = node_id or talent_id or spell_id
        if not key:
            continue

        # 构建展示坐标 key：优先用 row/column，缺失时用 identity 兜底避免乱合并
        row = raw_node.get('row')
        column = raw_node.get('column')
        db2_subtree_id = raw_node.get('db2_subtree_id', 0) or 0

        if row is not None and column is not None:
            display_key = (tree_type, db2_subtree_id, row, column)
        else:
            display_key = (tree_type, db2_subtree_id, 'identity', key)

        display_groups[display_key].append(raw_node)

    # 将全量节点转换为 TalentNodeModel 并按 tree_type 分组
    grouped_nodes = defaultdict(list)
    node_key_map = {}  # node_key -> node，用于快速查找
    single_aliases = {}

    for display_key, raw_nodes in display_groups.items():
        observed = (snapshot.get('observed_slots') or {}).get(display_key)
        visible_options = _visible_slot_entries(observed, raw_nodes) if observed else []
        # 先按原有逻辑确定底图身份及父边，另行投影实际选项。
        raw_nodes = dedupe_talent_option_nodes(raw_nodes)
        candidates = []
        for raw_node in raw_nodes:
            tree_type = raw_node.get('tree_type') or 'spec'
            node_id = raw_node.get('node_id')
            talent_id = raw_node.get('talent_id')
            spell_id = raw_node.get('spell_id')
            key = node_id or talent_id or spell_id
            node_key = f'{tree_type}:{key}'
            candidate_keys = _talent_usage_candidate_keys(tree_type, raw_node)
            usage_item = _best_talent_usage_item(candidate_keys, usage_map)
            is_highlighted = any(candidate_key in highlighted_keys for candidate_key in candidate_keys)
            usage_pct = usage_item.get('usage_pct', 0)
            usage_count = usage_item.get('count', 0)
            top_players = usage_item.get('top_players') or []
            has_icon = bool(raw_node.get('icon'))
            has_name = bool(raw_node.get('name'))

            usage_points = usage_item.get('points') or (1 if usage_count else 0)
            raw_apex_max_points = raw_node.get('max_points') or 1
            is_apex_candidate = bool(raw_node.get('is_apex_talent') or raw_node.get('apex_entries'))
            if is_apex_candidate:
                raw_apex_max_points = sum(
                    (entry.get('max_points') or 1)
                    for entry in (raw_node.get('apex_entries') or raw_node.get('choice_options') or [])
                    if isinstance(entry, dict)
                ) or raw_apex_max_points
            usage_max_points = max(usage_item.get('max_points') or 1, raw_apex_max_points)
            if is_apex_candidate and usage_count:
                usage_points = usage_max_points
            candidates.append({
                'raw_node': raw_node,
                'node_key': node_key,
                'is_highlighted': is_highlighted,
                'usage_pct': usage_pct,
                'usage_count': usage_count,
                'usage_points': usage_points,
                'usage_max_points': usage_max_points,
                'top_players': top_players,
                'has_icon': has_icon,
                'has_name': has_name,
            })

        # 选择 base 节点：优先 highlighted，其次 usage_pct/count 最高，其次有 icon/name
        candidates.sort(key=lambda c: (
            c['is_highlighted'],
            c['usage_pct'],
            c['usage_count'],
            c['has_icon'],
            c['has_name'],
        ), reverse=True)

        base_candidate = candidates[0]
        base_raw_node = base_candidate['raw_node']
        base_node_key = base_candidate['node_key']
        # 同一展示坐标的候选节点只渲染一个图标；使用率/高亮应取该坐标所有候选的最大值。
        # 否则二选一或 hero 节点的 base key 未命中时会显示成全灰 0%。
        display_usage_pct = max((c['usage_pct'] or 0) for c in candidates)
        display_usage_count = max((c['usage_count'] or 0) for c in candidates)
        display_usage_points = max((c.get('usage_points') or 0) for c in candidates)
        display_usage_max_points = max((c.get('usage_max_points') or 1) for c in candidates)
        display_top_players = []
        for candidate in candidates:
            if candidate.get('usage_count') == display_usage_count:
                display_top_players = candidate.get('top_players') or []
                break
        base_is_highlighted = any(c['is_highlighted'] for c in candidates) or display_usage_count > 0

        # 构建 base 节点
        node = TalentNodeModel.from_raw({
            **base_raw_node,
            'points': display_usage_points if base_is_highlighted else 0,
            'max_points': display_usage_max_points,
            'selected': base_is_highlighted,
        })
        node.count = display_usage_count
        node.usage_pct = display_usage_pct
        node.pct = display_usage_pct
        node.top_players = display_top_players

        # 合并组中其它节点作为 choice_options
        choice_options = []
        seen_option_keys = set()

        if visible_options:
            node.is_choice_node = len(visible_options) > 1
            node.choice_options = visible_options if node.is_choice_node else []
            entry_keys = [f"{node.tree_type}:{option['node_id']}" for option in visible_options]
            selected_usage = _best_talent_usage_item(entry_keys, usage_map)
            if not node.is_choice_node:
                # 同一位置在其他专精可以是二选一，本专精只有一个独立 Entry。
                single_aliases[base_node_key] = observed
                node_key_map[entry_keys[0]] = node
            node.selected = True
            node.points = selected_usage['points']
            node.max_points = selected_usage['max_points']

        for candidate in ([] if visible_options else candidates):
            option_raw = candidate['raw_node']
            option_spell_id = normalize_talent_option_spell_id(option_raw) or option_raw.get('spell_id')
            option_key = f"{option_raw.get('node_id')}:{option_raw.get('talent_id')}:{option_spell_id}"
            if option_key not in seen_option_keys:
                seen_option_keys.add(option_key)
                option_usage = _best_talent_usage_item(
                    _talent_usage_candidate_keys(option_raw.get('tree_type') or 'spec', option_raw),
                    usage_map,
                )
                option_usage_pct = option_usage.get('usage_pct', 0)
                option_usage_count = option_usage.get('count', 0)
                option_raw_max_points = option_raw.get('max_points') or 1
                if option_raw.get('is_apex_talent') or option_raw.get('apex_entries'):
                    option_raw_max_points = sum(
                        (entry.get('max_points') or 1)
                        for entry in (option_raw.get('apex_entries') or option_raw.get('choice_options') or [])
                        if isinstance(entry, dict)
                    ) or option_raw_max_points
                option_max_points = max(option_usage.get('max_points') or 1, option_raw_max_points)
                choice_options.append({
                    'node_id': option_raw.get('node_id'),
                    'talent_id': option_raw.get('talent_id'),
                    'spell_id': option_spell_id,
                    'display_spell_id': option_raw.get('display_spell_id') or option_spell_id,
                    'points': option_usage.get('points') or (1 if option_usage_count else 0),
                    'max_points': option_max_points,
                    'name': option_raw.get('name', ''),
                    'icon': option_raw.get('icon', ''),
                    'description': option_raw.get('description', '') or '',
                    'description_zh': option_raw.get('description_zh', '') or '',
                    'count': option_usage_count,
                    'usage_pct': option_usage_pct,
                    'pct': option_usage_pct,
                    'selection_pct': option_usage.get('selection_pct', option_usage_pct),
                    'point_distribution': option_usage.get('point_distribution') or [],
                    'top_players': option_usage.get('top_players') or [],
                    'is_active': option_usage_count > 0,
                })

        # 二选一节点在树上优先展示实际选择人数最多的选项；同票保留元数据原顺序。
        # 共同 node_id 的 WCL 记录本身没有 option spell_id，不能继续以共同节点的图标/链接代表选择结果。
        if len(choice_options) > 1:
            choice_options.sort(key=lambda option: option.get('count') or 0, reverse=True)
            preferred_option = choice_options[0]
            if preferred_option.get('count'):
                for field_name in (
                    'talent_id', 'spell_id', 'display_spell_id', 'name', 'icon',
                    'description', 'description_zh',
                ):
                    setattr(node, field_name, preferred_option.get(field_name) or getattr(node, field_name))
            node.is_choice_node = True
            node.choice_options = choice_options

        tree_type = base_raw_node.get('tree_type') or 'spec'
        grouped_nodes[tree_type].append(node)
        node_key_map[base_node_key] = node
        for candidate in candidates:
            node_key_map[candidate['node_key']] = node
        if node.is_choice_node:
            for option in node.choice_options:
                if option.get('node_id'):
                    node_key_map[f"{tree_type}:{option['node_id']}"] = node

    # 聚合页展示两棵英雄天赋树：与个人页不同，不再只保留使用量最高的一棵。
    hero_subtrees = {}
    if 'hero' in grouped_nodes:
        hero_nodes = grouped_nodes.pop('hero')
        hero_subtrees = _group_hero_subtrees_by_column(hero_nodes)
        hero_subtrees = _filter_hero_subtrees_for_spec(
            hero_subtrees,
            class_name,
            spec_name,
            hero_subtree_counts.keys(),
        )

    # 构建树结构
    trees = []
    ordered_tree_groups = []
    for tree_type in _iter_render_tree_types(grouped_nodes):
        ordered_tree_groups.append((tree_type, grouped_nodes[tree_type], None))
        if tree_type == 'class' and hero_subtrees:
            sorted_hero_items = sorted(
                hero_subtrees.items(),
                key=lambda item: _hero_subtree_sort_key(item[0], item[1]),
            )
            for index, (subtree_key, nodes) in enumerate(sorted_hero_items[:2], start=1):
                ordered_tree_groups.append(('hero', nodes, index))

    if hero_subtrees and not any(tree_type == 'hero' for tree_type, _, _ in ordered_tree_groups):
        sorted_hero_items = sorted(
            hero_subtrees.items(),
            key=lambda item: _hero_subtree_sort_key(item[0], item[1]),
        )
        for index, (subtree_key, nodes) in enumerate(sorted_hero_items[:2], start=1):
            ordered_tree_groups.append(('hero', nodes, index))

    hero_tree_meta = []

    for tree_type, tree_nodes, hero_index in ordered_tree_groups:
        nodes = sorted(
            tree_nodes,
            key=lambda item: (
                item.row if item.row is not None else 999,
                item.column if item.column is not None else 999,
                item.node_id or item.talent_id or item.spell_id or 0,
                item.name or '',
            ),
        )
        subtree_id = None
        subtree_count = 0
        subtree_usage_pct = 0
        subtree_title = _talent_tree_render_title(tree_type, hero_index)
        if tree_type == 'hero':
            subtree_ids = [node.db2_subtree_id for node in nodes if node.db2_subtree_id]
            subtree_id = Counter(subtree_ids).most_common(1)[0][0] if subtree_ids else None
            if subtree_id is not None:
                subtree_count = hero_subtree_counts.get(subtree_id, 0)
                subtree_usage_pct = round(subtree_count / total_samples * 100, 1) if total_samples else 0
                subtree_title = _hero_subtree_display_title(class_name, spec_name, subtree_id, hero_index, branch=branch)
        default_columns = TREE_COLUMNS.get(tree_type, 8)
        rows = [node.row for node in nodes if node.row is not None]
        columns = [node.column for node in nodes if node.column is not None]
        if tree_type == 'hero':
            hero_tree_meta.append({
                'subtree_id': subtree_id,
                'subtree_count': subtree_count,
                'subtree_usage_pct': subtree_usage_pct,
                'pct': subtree_usage_pct,
            })
        trees.append(TalentTreeModel(
            tree_type=tree_type,
            title=subtree_title,
            nodes=nodes,
            grid_columns=max([default_columns, *columns]) if columns else default_columns,
            grid_rows=max(rows) if rows else max(1, (len(nodes) + default_columns - 1) // default_columns),
            synthetic_layout=not any(rows or columns),
        ))

    # 构建 build_state
    highlighted_node_keys = set()
    for node_key in highlighted_keys:
        if node_key in node_key_map:
            node = node_key_map[node_key]
            highlighted_node_keys.add(str(node.key))

    build_state = TalentBuildStateModel(
        source_type='stats',
        source_id=':'.join(part for part in [class_name, spec_name, 'popularity'] if part),
        selected_nodes=highlighted_node_keys,
        node_ranks={str(key): 1 for key in highlighted_node_keys},
    )

    # 构建 render_model
    render_model = build_talent_render_model(
        tree_set=TalentTreeSetModel(
            set_key=':'.join(part for part in [class_name, spec_name] if part),
            class_name=class_name,
            spec_name=spec_name,
            trees=trees,
            layout_mode='three-column',
            meta={},
        ),
        build_state=build_state,
    ).to_dict()

    for tree in render_model.get('trees', []) or []:
        if tree.get('tree_type') != 'hero' or not hero_tree_meta:
            continue
        tree.update(hero_tree_meta.pop(0))

    # 附加使用率数据
    _attach_usage_to_render_model(render_model, usage_map, highlighted_keys, single_aliases)

    total_nodes = sum(len(tree.nodes) for tree in trees)
    preserved_parent_edges = 0
    for tree in render_model.get('trees', []) or []:
        preserved_parent_edges += len(tree.get('paths') or [])
    return {
        'point_statistics_version': 2,
        'metadata_version_id': getattr(provider.resolved_version, 'pk', None),
        'sample_size': snapshot.get('total', 0),
        'highlighted_node_count': len(highlighted_keys),
        'rendered_node_count': total_nodes,
        'preserved_parent_edges': preserved_parent_edges,
        'render_model': render_model,
        'usage': [dict(item) for item in usage_list[:top_n]],
    }


def _normalize_stats_talent_node(raw, provider, class_name, spec_name):
    if isinstance(raw, str) or not isinstance(raw, dict):
        return None
    node_data = {
        'tree_type': raw.get('tree_type') or raw.get('treeType') or 'spec',
        'talent_code': raw.get('talent_code', ''),
        'node_id': raw.get('node_id') or raw.get('nodeID') or raw.get('talent_id') or raw.get('talentID') or raw.get('spell_id') or raw.get('spellID'),
        'talent_id': raw.get('talent_id') or raw.get('talentID'),
        'spell_id': raw.get('spell_id') or raw.get('spellID') or raw.get('talent_id') or raw.get('talentID'),
        'display_spell_id': raw.get('display_spell_id') or raw.get('displaySpellID'),
        'name': raw.get('name') or '',
        'icon': raw.get('icon', ''),
        'points': raw.get('points', 0) or 0,
        'max_points': raw.get('max_points') or raw.get('maxPoints'),
        'row': raw.get('row') if raw.get('row') is not None else raw.get('tier'),
        'column': raw.get('column'),
        'selected': raw.get('selected', False),
        'is_choice_node': raw.get('is_choice_node') or raw.get('isChoiceNode') or False,
        'choice_selection': raw.get('choice_selection') if raw.get('choice_selection') is not None else raw.get('choiceSelection'),
        'choice_options': [
            dict(option)
            for option in (raw.get('choice_options') or raw.get('choiceOptions') or [])
            if isinstance(option, dict)
        ],
        'source': raw.get('source', 'stats'),
        'parents': list(raw.get('parents') or raw.get('parents_json') or []),
        'db2_subtree_id': raw.get('db2_subtree_id') or raw.get('db2SubtreeID') or 0,
    }
    node_data = provider.merge_into_node(node_data, class_name=class_name, spec_name=spec_name)
    node = TalentNodeModel.from_raw(node_data)
    if (node.tree_type or '') == 'hero_anchor':
        return None
    if node.key is None:
        return None
    return node


def _build_talent_node_key(node):
    node_identity = node.key
    if node_identity is None:
        return ''
    return f'{node.tree_type or "spec"}:{node_identity}'


def _talent_usage_candidate_keys(tree_type, raw_node):
    if raw_node.get('is_choice_node') and raw_node.get('choice_options') and not raw_node.get('is_apex_talent'):
        return [f"{tree_type}:{option['node_id']}" for option in raw_node['choice_options']
                if option.get('node_id')]
    keys = []
    seen = set()
    for value in (
        raw_node.get('node_id'),
        raw_node.get('talent_id'),
        raw_node.get('spell_id'),
        raw_node.get('display_spell_id'),
    ):
        value = _coerce_positive_int(value)
        if value is None:
            continue
        key = f'{tree_type}:{value}'
        if key not in seen:
            seen.add(key)
            keys.append(key)
    return keys


def _best_talent_usage_item(candidate_keys, usage_map):
    matched = [usage_map.get(key) for key in candidate_keys if usage_map.get(key)]
    if not matched:
        return {}
    return max(matched, key=lambda item: (item.get('count', 0), item.get('usage_pct', 0)))


def _register_talent_identity(identity_lookup, node, node_key):
    for value in {node.node_id, node.talent_id, node.spell_id, node.key}:
        parsed = _coerce_positive_int(value)
        if parsed is not None:
            identity_lookup[parsed] = node_key


def _score_talent_node(node):
    score = 0
    if node.tree_type and node.tree_type != 'unknown':
        score += 1
    if node.row is not None and node.column is not None:
        score += 4
    if node.parents:
        score += 3
    if node.icon:
        score += 1
    if node.name and not str(node.name).startswith('技能ID '):
        score += 1
    return score


def _attach_usage_to_render_model(render_model, usage_map, highlighted_keys, single_aliases):
    highlighted_set = set(highlighted_keys or [])

    def _merge(node_payload):
        usage_key = node_payload.get('node_key')
        alias = single_aliases.get(usage_key)
        if alias:
            usage_key = _build_decoder_node_key(alias)
            for field in ('talent_id', 'spell_id', 'display_spell_id', 'name', 'icon', 'description', 'description_zh'):
                node_payload[field] = alias.get(field)
        usage_item = usage_map.get(usage_key, {})
        fallback_count = node_payload.get('count') or 0
        fallback_pct = node_payload.get('usage_pct') or node_payload.get('pct') or 0
        node_payload['count'] = usage_item.get('count', fallback_count)
        node_payload['usage_pct'] = usage_item.get('usage_pct', fallback_pct)
        node_payload['pct'] = usage_item.get('usage_pct', fallback_pct)
        node_payload['selection_pct'] = usage_item.get('selection_pct', node_payload['usage_pct'])
        node_payload['point_distribution'] = usage_item.get('point_distribution', node_payload.get('point_distribution') or [])
        node_payload['top_players'] = usage_item.get('top_players', node_payload.get('top_players') or [])
        node_payload['is_highlighted'] = usage_key in highlighted_set or bool(node_payload.get('selected'))
        choice_options = node_payload.get('choice_options') or []
        if node_payload.get('is_apex_talent'):
            return node_payload
        for option in choice_options:
            option_key = f"{node_payload.get('tree_type') or 'spec'}:{option.get('node_id')}"
            option_usage = usage_map.get(option_key, {})
            option['points'] = option_usage.get('points', 0)
            option['count'] = option_usage.get('count', 0)
            option['usage_pct'] = option_usage.get('usage_pct', 0)
            option['pct'] = option_usage.get('usage_pct', 0)
            option['selection_pct'] = option_usage.get('selection_pct', option['usage_pct'])
            option['point_distribution'] = option_usage.get('point_distribution') or []
            option['top_players'] = option_usage.get('top_players') or []
            option['is_active'] = option['count'] > 0
        if len(choice_options) > 1:
            choice_options.sort(key=lambda option: option.get('count') or 0, reverse=True)
            project_choice(node_payload, popularity=True, highlighted_keys=highlighted_set)
        return node_payload

    for node in render_model.get('nodes', []):
        _merge(node)
    for tree in render_model.get('trees', []):
        for node in tree.get('nodes', []):
            _merge(node)


def _filter_hero_subtrees_for_spec(hero_subtrees, class_name, spec_name, used_subtree_ids):
    if not hero_subtrees:
        return {}
    # Neither a contaminated observation nor a stale anchor may expand the
    # two-tree choice defined for the target specialization.
    allowed = spec_hero_subtree_ids(class_name, spec_name)
    return {subtree_id: nodes for subtree_id, nodes in hero_subtrees.items() if subtree_id in allowed}


def _group_hero_subtrees_by_column(hero_nodes):
    """将 hero 节点按 db2_subtree_id 分组为不同子树。

    优先使用 db2_subtree_id，如果都是 0 则回退到 column 分组。
    """
    if not hero_nodes:
        return {}

    # 优先按 db2_subtree_id 分组
    by_subtree_id = {}
    for node in hero_nodes:
        sid = getattr(node, 'db2_subtree_id', 0) or 0
        if sid > 0:
            by_subtree_id.setdefault(sid, []).append(node)

    if by_subtree_id:
        return by_subtree_id

    # 回退到 column 分组
    columns = sorted({(n.column or 0) for n in hero_nodes if (n.column or 0) > 0})
    if not columns:
        return {0: hero_nodes}

    groups = []
    current_group = [columns[0]]
    for i in range(1, len(columns)):
        if columns[i] - columns[i - 1] > 3000:
            groups.append(current_group)
            current_group = [columns[i]]
        else:
            current_group.append(columns[i])
    groups.append(current_group)

    if len(groups) <= 1:
        return {0: hero_nodes}

    column_to_group = {}
    for group_idx, group_cols in enumerate(groups):
        for col in group_cols:
            column_to_group[col] = group_idx

    result = {}
    for node in hero_nodes:
        col = node.column or 0
        group_key = column_to_group.get(col, 0)
        result.setdefault(group_key, []).append(node)

    return result


def _filter_spec_nodes_by_usage_component(full_tree_nodes, usage_map):
    """过滤同一职业 TraitTree 中混入的其它专精 spec 子图。

    DB2 的 TraitTreeID 是按职业划分的，部分 backfill 数据会把同一职业的三个
    spec 子图都写到每个 spec 下。聚合页用全量节点做底板时，如果直接按坐标合并，
    Blood/Frost/Unholy 这类同坐标入口会被误判为 3 选 1。

    当前详情页 records 的 usage_map 只包含真实样本点过的 spec 节点。这里用
    parents_json（父 node_id / entry_id）构建 spec 节点无向图，只保留与实际使用
    节点同一连通分量的 spec 节点；class/hero 节点保持不变。若没有可匹配 usage
    节点，则保持原始行为，避免空数据页面被误删。
    """
    if not full_tree_nodes or not usage_map:
        return full_tree_nodes

    spec_nodes = []
    by_node_id = {}
    adjacency = defaultdict(set)

    for raw_node in full_tree_nodes:
        if (raw_node.get('tree_type') or 'spec') != 'spec':
            continue
        spec_nodes.append(raw_node)
        node_id = _coerce_positive_int(raw_node.get('node_id'))
        if node_id:
            by_node_id[node_id] = raw_node
            adjacency.setdefault(node_id, set())

    if not spec_nodes or not by_node_id:
        return full_tree_nodes

    for raw_node in spec_nodes:
        node_id = _coerce_positive_int(raw_node.get('node_id'))
        if not node_id:
            continue
        for parent_id in raw_node.get('parents') or raw_node.get('parents_json') or []:
            parent_id = _coerce_positive_int(parent_id)
            if not parent_id or parent_id not in by_node_id:
                continue
            adjacency[node_id].add(parent_id)
            adjacency[parent_id].add(node_id)

    usage_node_ids = set()
    for raw_node in spec_nodes:
        node_id = _coerce_positive_int(raw_node.get('node_id'))
        candidate_keys = _talent_usage_candidate_keys('spec', raw_node)
        if any((usage_map.get(key) or {}).get('count', 0) > 0 for key in candidate_keys):
            if node_id:
                usage_node_ids.add(node_id)

    if not usage_node_ids:
        return full_tree_nodes

    kept_node_ids = set()
    stack = list(usage_node_ids)
    while stack:
        current = stack.pop()
        if current in kept_node_ids:
            continue
        kept_node_ids.add(current)
        stack.extend(adjacency.get(current, set()) - kept_node_ids)

    if not kept_node_ids:
        return full_tree_nodes

    filtered = []
    for raw_node in full_tree_nodes:
        if (raw_node.get('tree_type') or 'spec') != 'spec':
            filtered.append(raw_node)
            continue
        node_id = _coerce_positive_int(raw_node.get('node_id'))
        if node_id in kept_node_ids or _is_apex_full_tree_node(raw_node):
            filtered.append(raw_node)
    return filtered


def _is_apex_full_tree_node(raw_node):
    """Return True for PTR 12.1 apex nodes represented as one TraitNode with 1+2+1 entries.

    These nodes are isolated spec components. If popularity samples do not contain the
    PTR apex entries yet, component filtering would otherwise remove them from the
    stats tree baseplate before render.py can mark the separate apex point pool.
    """
    if (raw_node.get('tree_type') or 'spec') != 'spec':
        return False
    options = raw_node.get('choice_options') or []
    if len(options) < 3:
        return False
    try:
        total_max_points = sum(int(option.get('max_points') or 1) for option in options)
    except (TypeError, ValueError):
        return False
    if total_max_points != 4:
        return False
    return bool(raw_node.get('talent_id') and raw_node.get('row') is not None and raw_node.get('column') is not None)


def _iter_render_tree_types(grouped_nodes):
    ordered = ['class', 'hero', 'spec']
    yielded = set()
    for tree_type in ordered:
        if tree_type in grouped_nodes:
            yielded.add(tree_type)
            yield tree_type
    for tree_type in sorted(grouped_nodes.keys()):
        if tree_type not in yielded and tree_type != 'hero_anchor':
            yield tree_type


def _coerce_positive_int(value):
    try:
        parsed = int(str(value).strip())
    except Exception:
        return None
    return parsed if parsed > 0 else None


SECONDARY_STAT_LABELS = {
    'crit': '暴击',
    'haste': '急速',
    'mastery': '精通',
    'versatility': '全能',
}


def _compute_numeric_summary(values):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    return {
        'avg': round(sum(values) / len(values), 1),
        'median': round(_percentile(values, 50), 1),
        'min': round(values[0], 1),
        'max': round(values[-1], 1),
        'p25': round(_percentile(values, 25), 1),
        'p75': round(_percentile(values, 75), 1),
    }



def _compute_race_distribution(player_records):
    """聚合当前样本种族分布。缺失种族显式计入未知，避免样本人数凭空丢失。"""
    race_counter = Counter()
    total = 0
    for record in player_records or []:
        race = record.get('race') or 'unknown'
        total += 1
        race_counter[str(race)] += 1
    return [
        {
            'race': race,
            'race_cn': '未知' if race == 'unknown' else _translate_race(race),
            'count': count,
            'pct': round(count / total * 100, 1) if total else 0,
        }
        for race, count in race_counter.most_common(12)
    ]


def _compute_secondary_stats_distribution(player_records):
    """聚合传入样本中已明确来源的属性绿字，此处不补采或推算缺失字段。"""
    buckets = {key: {'pct': [], 'rating': []} for key in SECONDARY_STAT_LABELS}
    sample_size = 0
    for record in player_records or []:
        stats_json = record.get('stats_json') or {}
        if not isinstance(stats_json, dict):
            continue
        has_any = False
        for key in SECONDARY_STAT_LABELS:
            payload = stats_json.get(key) or {}
            if not isinstance(payload, dict):
                continue
            pct = payload.get('pct')
            rating = payload.get('rating')
            try:
                if pct is not None:
                    buckets[key]['pct'].append(float(pct))
                    has_any = True
            except (TypeError, ValueError):
                pass
            try:
                if rating is not None:
                    buckets[key]['rating'].append(float(rating))
                    has_any = True
            except (TypeError, ValueError):
                pass
        if has_any:
            sample_size += 1

    result = []
    for key, label in SECONDARY_STAT_LABELS.items():
        pct_summary = _compute_numeric_summary(buckets[key]['pct'])
        rating_summary = _compute_numeric_summary(buckets[key]['rating'])
        if not pct_summary and not rating_summary:
            continue
        result.append({
            'key': key,
            'label': label,
            'pct': pct_summary,
            'rating': rating_summary,
            'sample_size': sample_size,
        })
    return result


def _normalize_gear_items(items):
    """统一装备展示字段并过滤明显无效项。附魔/宝石/品质自动中文化。"""
    default_slots = [
        'head', 'neck', 'shoulder', 'shirt', 'chest', 'waist', 'legs', 'feet',
        'wrist', 'hands', 'finger1', 'finger2', 'trinket1', 'trinket2',
        'back', 'main_hand', 'off_hand', 'tabard',
    ]
    result = []
    item_snapshots = _collect_item_ids_from_records([{'gear_json': items}], include_gems=False, include_enchants=False)
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        slot = raw.get('slot', 'unknown')
        item_name = raw.get('name') or '未知物品'
        if item_name == 'Unknown Item':
            item_name = '未知物品'
        icon = _normalize_icon_name(raw.get('icon', ''))

        # 翻译附魔名称
        enchants_detail = raw.get('enchants_detail', []) or []
        translated_enchants = []
        for e in enchants_detail:
            if isinstance(e, dict):
                translated = dict(e)
                translated['name'] = _translate_enchant_name(e.get('name', ''))
                translated_enchants.append(translated)
            else:
                translated_enchants.append(e)

        # 翻译宝石名称
        gems_detail = raw.get('gems_detail', []) or []
        translated_gems = []
        for g in gems_detail:
            if isinstance(g, dict):
                translated = dict(g)
                translated['name'] = _translate_gem_name(g.get('name', ''))
                translated_gems.append(translated)
            else:
                translated_gems.append(g)

        item_id = raw.get('id') or raw.get('itemID') or raw.get('item_id')
        item_meta = _item_snapshot_payload(
            item_id,
            fallback_name=item_name,
            fallback_icon=icon,
            fallback_description=raw.get('description', ''),
            fallback_quality=raw.get('quality', 0),
            snapshots=item_snapshots,
        )
        result.append({
            'slot': SLOT_CN.get(slot, '' if slot == 'unknown' else slot),
            'name': item_meta['name'],
            'name_zh': item_meta['name_zh'],
            '_source_name': item_name,
            'display_name': item_meta['display_name'],
            'description': item_meta['description'],
            'description_zh': item_meta['description_zh'],
            'display_description': item_meta['display_description'],
            'id': item_meta['id'],
            'wowhead_url': item_meta['wowhead_url'],
            'icon': item_meta['icon'],
            'itemLevel': raw.get('itemLevel') or raw.get('item_level'),
            'quality': _translate_quality(item_meta['quality'] or raw.get('quality', '')),
            'bonusIDs': raw.get('bonusIDs', []),
            'gems': raw.get('gems', []),
            'gems_detail': translated_gems,
            'enchants': raw.get('enchants', []),
            'enchants_detail': translated_enchants,
            'source': raw.get('source', ''),
        })
    if result and all(item.get('slot') in ('', '未知') for item in result):
        for idx, item in enumerate(result):
            if idx >= len(default_slots):
                break
            item['slot'] = SLOT_CN.get(default_slots[idx], default_slots[idx])
    from botend.services.wow_item_display import refresh_localized_equipment
    result = refresh_localized_equipment(result)
    for item in result:
        candidates = (item['name_zh'], item.pop('_source_name'), item['name'])
        names = []
        for value in candidates:
            name = str(value or '').strip()
            if name and name not in ('未知物品', 'Unknown Item') and not name.lstrip('#').isdigit():
                names.append(name)
        fallback_name = names[-1] if names else '未知物品'
        item['display_name'] = next((name for name in names if _has_cjk(name)), fallback_name)
    return result


def _resolve_player_gear(player):
    gear_items = player.gear_json or []
    if gear_items:
        return {
            'items': _normalize_gear_items(gear_items),
            'source': '人物榜 Monitor 落库',
        }

    # Raider.IO's anonymous realm is not a resolvable character identity. Do
    # not search unrelated historical logs for this placeholder's equipment.
    if (player.realm or '').strip().casefold() == 'anonymous':
        return {'items': [], 'source': '匿名角色未公开装备资料'}

    for model in (SpecDungeonRanking, SpecRaidRanking):
        ranking = model.objects.filter(
            character_name=player.character_name,
            class_name=player.class_name,
            spec_name=player.spec_name,
        ).exclude(gear_json='[]').only('gear_json').order_by('pk').first()
        if ranking:
            return {
                'items': _normalize_gear_items(ranking.gear_json or []),
                'source': '本地 WCL 榜单回填',
            }
    return {
        'items': [],
        'source': '暂无稳定装备来源',
    }


def _describe_player_stats_source(player):
    if player.stats_json:
        return 'Battle.net 属性 Monitor 已采集'
    if player.stats_crawl_status == -2:
        return 'Battle.net 属性 Monitor 未配置'
    if (player.region or '').lower() == 'cn':
        return '国服未接 Battle.net 属性源'
    if player.stats_crawl_status == -1:
        return 'Battle.net 属性 Monitor 采集失败'
    if player.stats_crawl_status == 0:
        return 'Battle.net 属性 Monitor 待采集'
    return '暂无稳定属性来源'


def _selected_player_profiles(keys, season_id, class_name, spec_name, fields, profile_cache=None):
    """Select identities before hydrating JSON; keep last-row-wins ordering.

    The optional cache belongs to one aggregation, never the process. Projecting
    only requested fields also preserves talent-code rejection's original scope.
    """
    from botend.models import PlayerSpecTopPlayer
    cache = profile_cache if profile_cache is not None else {}
    identity_scope = (season_id, class_name, spec_name)
    scope = (*identity_scope, frozenset(keys))
    queryset = PlayerSpecTopPlayer.objects.filter(
        season_id=season_id, class_name=class_name, spec_name=spec_name)
    identity_key = ('profile-identities', identity_scope)
    if identity_key not in cache:
        identities = {}
        for profile in queryset.values('id', 'region', 'realm', 'character_name'):
            key = tuple((profile.get(field) or '').lower()
                        for field in ('region', 'realm', 'character_name'))
            identities[key] = profile['id']
        cache[identity_key] = identities
    if scope not in cache:
        cache[scope] = {key: pk for key, pk in cache[identity_key].items() if key in keys}
    selected = cache[scope]
    payload_key = (scope, tuple(fields))
    if payload_key not in cache:
        rows = {row['id']: row for row in queryset.filter(id__in=selected.values()).values('id', *fields)}
        cache[payload_key] = {key: rows[pk] for key, pk in selected.items() if pk in rows}
    return cache[payload_key]


def _merge_player_profile_fields(records, season_id, class_name, spec_name, fields=('race', 'stats_json'), *, profile_cache=None):
    """按角色身份把人物榜字段回填到当前 ranking 样本，保持 records 长度不变。"""
    try:
        keys = set()
        for r in records or []:
            key = (
                (r.get('region') or '').lower(),
                (r.get('realm') or '').lower(),
                (r.get('character_name') or '').lower(),
            )
            if all(key):
                keys.add(key)
        if not keys:
            return [dict(r) for r in records or []]

        profiles = _selected_player_profiles(
            keys, season_id, class_name, spec_name, fields, profile_cache)

        merged = []
        for r in records or []:
            row = dict(r)
            key = (
                (row.get('region') or '').lower(),
                (row.get('realm') or '').lower(),
                (row.get('character_name') or '').lower(),
            )
            profile = profiles.get(key) or {}
            profile_build_code = str(profile.get('talent_build_code') or '').strip()
            profile_identity = TalentBuildCodeDecoder.resolve_spec_identity(profile_build_code)
            reject_profile_talents = bool(
                profile_build_code and profile_identity != (class_name, spec_name)
            )
            for field in fields:
                if reject_profile_talents and field in {'talent_build_code', 'talents_json'}:
                    continue
                if profile.get(field) not in (None, '', [], {}):
                    row[field] = profile.get(field)
            merged.append(row)
        return merged
    except Exception:
        return [dict(r) for r in records or []]

def _merge_player_profile_gear(records, season_id, class_name, spec_name, *, profile_cache=None):
    """把人物榜 gear_json 的 gems_detail/enchants_detail 按角色匹配回填到 ranking 样本。

    ranking 表通常只有装备和 gems id，没有 enchants_detail；人物榜有完整 gear_json。
    返回长度不变的 records，分母仍是当前详情页的 100 个 ranking 样本。
    """
    try:
        keys = set()
        for r in records or []:
            key = (
                (r.get('region') or '').lower(),
                (r.get('realm') or '').lower(),
                (r.get('character_name') or '').lower(),
            )
            if all(key):
                keys.add(key)
        if not keys:
            return records
        profiles = {
            key: profile.get('gear_json') or []
            for key, profile in _selected_player_profiles(
                keys, season_id, class_name, spec_name, ('gear_json',), profile_cache).items()
        }
        if not profiles:
            return records
        merged = []
        for r in records or []:
            row = dict(r)
            key = (
                (row.get('region') or '').lower(),
                (row.get('realm') or '').lower(),
                (row.get('character_name') or '').lower(),
            )
            profile_gear = profiles.get(key)
            if profile_gear:
                # 人物榜装备包含 gems_detail/enchants_detail，优先用于宝石/附魔聚合。
                row['gear_json'] = profile_gear
            merged.append(row)
        return merged
    except Exception:
        return records


def _compute_gem_popularity(records, top_n=20, *, data_branch=''):
    """计算宝石选取率：按玩家去重，并从 WowItemSnapshot 读取中文名/描述。"""
    snapshots = ({} if data_branch == 'ptr' else
                 _collect_item_ids_from_records(records, include_gear=False, include_gems=True, include_enchants=False))
    gem_players = {}  # gem_id → set of player indices
    gem_info = {}
    total = len(records)

    for idx, r in enumerate(records):
        gear = r.get('gear_json') or []
        player_gems = set()
        for g in gear:
            if not isinstance(g, dict):
                continue
            for gem in (g.get('gems_detail') or []) + (g.get('gems') or []):
                if not isinstance(gem, dict):
                    continue
                gem_id = _coerce_item_id(gem.get('id'))
                if not gem_id:
                    continue
                player_gems.add(gem_id)
                if gem_id not in gem_info:
                    payload = _item_snapshot_payload(
                        gem_id,
                        fallback_name=_translate_gem_name(gem.get('name', '') or f'#{gem_id}'),
                        fallback_icon=gem.get('icon', ''),
                        snapshots=snapshots,
                    )
                    gem_info[gem_id] = payload
        for gem_id in player_gems:
            gem_players.setdefault(gem_id, set()).add(idx)

    result = []
    for gem_id, player_set in sorted(gem_players.items(), key=lambda x: len(x[1]), reverse=True)[:top_n]:
        info = gem_info.get(gem_id, {})
        player_count = len(player_set)
        result.append({
            **info,
            'count': player_count,
            'pct': round(player_count / total * 100, 1) if total else 0,
        })
    return result

def _normalize_enchant_aggregation_slot(slot):
    raw_slot = slot or 'unknown'
    normalized_slot = _GEAR_AGGREGATION_SLOT_MAP.get(raw_slot, raw_slot)
    return _GEAR_AGGREGATION_SLOT_LABELS.get(normalized_slot) or SLOT_CN.get(normalized_slot, normalized_slot)


def _format_enchant_display_label(slot_label, enchant_name):
    label = str(enchant_name or '').strip()
    label = re.sub(r'\s*[-－—:]\s*', '：', label, count=1)
    return f'{slot_label}：{label}' if label else slot_label


def _compute_enchant_popularity(enchant_records, top_n=20, *, data_branch=''):
    """计算附魔选取率：按装备位置分组，每个位置内按附魔统计玩家去重。"""
    snapshots = ({} if data_branch == 'ptr' else _collect_item_ids_from_records(
        enchant_records, include_gear=False, include_gems=False, include_enchants=True))
    if data_branch == 'ptr':
        from botend.services.wow_item_display import load_enchantment_catalog
        catalog = load_enchantment_catalog(
            (enchant.get('enchantment_id') for row in enchant_records for item in row.get('gear_json') or []
             if isinstance(item, dict) for enchant in item.get('enchants_detail') or []
             if isinstance(enchant, dict) and enchant.get('kind') != 'temporary'), data_branch=data_branch,
        )
    slot_enchant_players = {}
    enchant_info = {}
    total = len(enchant_records)

    for idx, r in enumerate(enchant_records):
        gear = r.get('gear_json') or []
        player_enchants = set()
        for g in gear:
            if not isinstance(g, dict):
                continue
            slot_label = _normalize_enchant_aggregation_slot(g.get('slot'))
            for e in g.get('enchants_detail') or []:
                if not isinstance(e, dict) or (data_branch == 'ptr' and e.get('kind') == 'temporary'):
                    continue
                eid = _coerce_item_id(e.get('enchantment_id') if data_branch == 'ptr' else e.get('id'))
                if not eid:
                    continue
                key = (slot_label, eid)
                player_enchants.add(key)
                if key not in enchant_info:
                    metadata = catalog.get(eid, {}) if data_branch == 'ptr' else e
                    name = metadata.get('name_zh') or metadata.get('name', '')
                    payload = _item_snapshot_payload(
                        eid,
                        fallback_name=_translate_enchant_name(name),
                        fallback_icon=metadata.get('icon', ''),
                        snapshots=snapshots,
                    )
                    if data_branch == 'ptr':
                        item_id = metadata.get('item_id')
                        payload.update(enchantment_id=eid, item_id=item_id, name_zh=metadata.get('name_zh', ''),
                                       wowhead_url=f'https://www.wowhead.com/ptr-2/item={item_id}' if item_id else '')
                    display_name = payload.get('display_name') or payload.get('name_zh') or payload.get('name') or f'#{eid}'
                    enchant_info[key] = {
                        **payload,
                        'slot': slot_label,
                        'slot_label': slot_label,
                        'display_label': _format_enchant_display_label(slot_label, display_name),
                    }
        for slot_label, eid in player_enchants:
            slot_enchant_players.setdefault(slot_label, {}).setdefault(eid, set()).add(idx)

    result = []
    for slot_label in sorted(slot_enchant_players.keys(), key=equipment_slot_sort_key):
        enchants = []
        for eid, player_set in sorted(
            slot_enchant_players[slot_label].items(),
            key=lambda x: (-len(x[1]), str(enchant_info.get((slot_label, x[0]), {}).get('display_label') or '')),
        )[:top_n]:
            info = enchant_info.get((slot_label, eid), {})
            player_count = len(player_set)
            enchants.append({
                **info,
                'count': player_count,
                'pct': round(player_count / total * 100, 1) if total else 0,
            })
        if enchants:
            result.append({
                'slot': slot_label,
                'slot_label': slot_label,
                'enchants': enchants,
            })
    return result

_GEAR_DEFAULT_SLOTS = [
    'head', 'neck', 'shoulder', 'shirt', 'chest', 'waist', 'legs', 'feet',
    'wrist', 'hands', 'finger1', 'finger2', 'trinket1', 'trinket2',
    'back', 'main_hand', 'off_hand', 'tabard',
]

_GEAR_AGGREGATION_SLOT_MAP = {
    'finger1': 'finger',
    'finger2': 'finger',
    'FINGER_1': 'finger',
    'FINGER_2': 'finger',
    '戒指1': 'finger',
    '戒指2': 'finger',
    'trinket1': 'trinket',
    'trinket2': 'trinket',
    'TRINKET_1': 'trinket',
    'TRINKET_2': 'trinket',
    '饰品1': 'trinket',
    '饰品2': 'trinket',
}

_GEAR_AGGREGATION_SLOT_LABELS = {
    'finger': '戒指',
    'trinket': '饰品',
}

_GEAR_AGGREGATION_EXCLUDED_SLOTS = {'shirt', 'SHIRT', '衬衫', 'tabard', 'TABARD', '战袍'}


_EQUIPMENT_ORDER = ('头盔', '项链', '肩甲', '披风', '胸甲', '护腕', '手套', '腰带',
                    '腿甲', '靴子', '戒指', '主手', '副手', '未知')


def equipment_slot_sort_key(label):
    return (_EQUIPMENT_ORDER.index(label) if label in _EQUIPMENT_ORDER else len(_EQUIPMENT_ORDER), label)


def _trinket_pair(slots):
    """只用同一场次的两个槽位配对，兼容只标为“饰品”的旧装备。"""
    if any(len(ids) > 1 for slot, ids in slots.items() if slot != '饰品'):
        return None
    numbered = [next(iter(slots[slot])) for slot in ('饰品1', '饰品2') if slot in slots]
    anonymous = slots.get('饰品', set()) - set(numbered)
    items = numbered + list(anonymous)
    return tuple(sorted(items)) if len(items) == 2 else None


def _compute_equipment_statistics(records, top_n=5, *, data_branch='', class_name='', spec_name=''):
    """按角色场次统计装备；同场单件去重，组合保留两个饰品槽位。"""
    snapshots = ({} if data_branch == 'ptr' else
                 _collect_item_ids_from_records(records, include_gear=True, include_gems=False, include_enchants=False))
    counts = defaultdict(Counter)
    info = {}
    pairs = Counter()
    trinket_samples = set()

    for record in records:
        gear = record.get('gear_json') or []
        positional = all(g.get('slot', 'unknown') in ('unknown', '', None) for g in gear if isinstance(g, dict))
        equipped = set()
        trinkets = defaultdict(set)
        for index, item in enumerate(gear):
            if not isinstance(item, dict):
                continue
            item_id = _coerce_item_id(item.get('id') or item.get('itemID') or item.get('item_id'))
            if not item_id:
                continue
            slot = item.get('slot')
            if positional:
                slot = index
            if type(slot) is int:
                slot = _GEAR_DEFAULT_SLOTS[slot] if 0 <= slot < len(_GEAR_DEFAULT_SLOTS) else f'slot_{slot}'
            slot = str(slot or 'unknown')
            raw_label = SLOT_CN.get(slot, SLOT_CN.get(slot.upper(), SLOT_CN.get(slot.lower(), slot.lower())))
            label = _GEAR_AGGREGATION_SLOT_LABELS.get(_GEAR_AGGREGATION_SLOT_MAP.get(raw_label, raw_label), raw_label)
            if label in _GEAR_AGGREGATION_EXCLUDED_SLOTS:
                continue
            if label == '饰品':
                trinkets[raw_label if raw_label in ('饰品1', '饰品2') else '饰品'].add(item_id)
            else:
                equipped.add((label, item_id))
            key = (label, item_id)
            if key not in info:
                info[key] = _item_snapshot_payload(item_id, fallback_name=item.get('name', ''),
                    fallback_icon=item.get('icon', ''), fallback_quality=item.get('quality') or 0, snapshots=snapshots)
                info[key]['itemLevel'] = item.get('itemLevel')
                if data_branch == 'ptr':
                    info[key]['bonus_ids'] = item.get('bonusIDs') or item.get('bonus_ids') or []
        for label, item_id in equipped:
            counts[label][item_id] += 1
        if trinkets:
            actor = record.get('wcl_actor_id')
            identity = ((record['report_code'], record['fight_id'], actor)
                        if actor and record.get('report_code') and record.get('fight_id')
                        else _dungeon_log_identity(record))
            if identity in trinket_samples:
                continue
            trinket_samples.add(identity)
            counts['饰品'].update(set().union(*trinkets.values()))
            pair = _trinket_pair(trinkets)
            if pair:
                pairs[pair] += 1

    def ranked_items(label, total, limit=None):
        ranked = sorted(counts[label].items(), key=lambda entry: (-entry[1], entry[0]))
        return [dict(info[label, item_id], itemID=item_id, count=count, pct=round(100 * count / total, 1))
                for item_id, count in ranked[:limit]]

    result = {'gear_popularity': {label: ranked_items(label, len(records), top_n)
              for label in sorted(counts, key=equipment_slot_sort_key) if label != '饰品'}}
    if trinket_samples:
        pair_samples = sum(pairs.values())
        result['trinket_popularity'] = {
            'sample_size': len(trinket_samples), 'pair_sample_size': pair_samples,
            'singles': ranked_items('饰品', len(trinket_samples)),
            'pairs': [{'item_ids': list(pair), 'count': count, 'pct': round(100 * count / pair_samples, 1)}
                      for pair, count in sorted(pairs.items(), key=lambda entry: (-entry[1], entry[0]))],
        }

    from botend.services.wow_item_display import refresh_localized_equipment
    return refresh_localized_equipment(
        result, class_name=class_name, spec_name=spec_name, data_branch=data_branch, observed_equipment=True)

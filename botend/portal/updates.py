"""首页公开数据动态：只统计可见内容，不把监控检查时间当作更新。"""
from datetime import datetime, time
from zoneinfo import ZoneInfo

from django.db.models import Count, Max, Q
from django.http import JsonResponse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import cache_page

from botend.journal_models import JournalState
from botend.models import (
    MythicDungeonDataVersion, SpecDungeonRanking, SpecRaidRanking,
    WowHotfixReport, WowItemVariantSnapshot, WowSkillDiffReport,
    WowTalentNodeMetadata,
)
from botend.services.gear_builder import active_season as gear_active_season
from botend.services.mplus_dps_rankings_service import active_season
from botend.services.wow_report_titles import class_report_title
from botend.wow.talents.versioning import TalentVersionResolver


SITE_TIMEZONE = ZoneInfo('Asia/Shanghai')


def build_site_updates(now=None):
    now = now or timezone.now()
    local_now = now.astimezone(SITE_TIMEZONE)
    start = datetime.combine(local_now.date(), time.min, tzinfo=SITE_TIMEZONE)
    items = []

    def add(key, label, url, updated_at, *, count=None, detail='', headline=''):
        updated_at = updated_at if updated_at and updated_at <= now else None
        today = bool(updated_at and updated_at >= start)
        status = 'today' if today else 'older' if updated_at else 'empty'
        summary = (f'今日新增 {count} 份报告' if count is not None else '今日已同步') if today else (
            '今日暂无更新' if updated_at else '暂无数据'
        )
        items.append({
            'key': key, 'label': label, 'url': url, 'status': status,
            # 同步时间不是内容变化；无可核实变化摘要时不生成今日重点。
            'summary': summary, 'detail': detail, 'headline': headline,
            'updated_at': updated_at.astimezone(SITE_TIMEZONE).isoformat() if updated_at else None,
            'updated_label': updated_at.astimezone(SITE_TIMEZONE).strftime('%m-%d %H:%M') if updated_at else '',
            'today_count': count if count is not None else None,
        })

    for key, label, model, detail_route in (
        ('skill_diffs', '改动挖掘', WowSkillDiffReport, 'wow-skill-diff'),
        ('hotfixes', '热修报告', WowHotfixReport, 'wow-hotfix-class'),
    ):
        reports = model.objects.filter(created_at__lte=now)
        if key == 'skill_diffs':
            reports = reports.filter(class_count__gt=0, spell_count__gt=0).exclude(
                content_md='', content_html_path='',
            )
        else:
            reports = reports.filter(
                collection_complete=True, class_class_count__gt=0, class_spell_count__gt=0,
            ).exclude(class_content_html_path='')
        stats = reports.aggregate(latest=Max('created_at'), today=Count('id', filter=Q(created_at__gte=start)))
        latest = reports.order_by('-created_at', '-id').first()
        headline = ''
        if latest and key == 'skill_diffs':
            headline = f'{latest.class_count} 职业 · {latest.spell_count} 项技能改动'
        elif latest and key == 'hotfixes':
            headline = f'{latest.class_class_count} 职业 · {latest.class_spell_count} 项改动来源'
            if latest.class_unresolved_count:
                headline += f'（另 {latest.class_unresolved_count} 条来源归属待核实）'
        if stats['today'] > 1 and latest:
            headline = f'新增 {stats["today"]} 份 · 最新：{headline}'
        is_hotfix = key == 'hotfixes'
        title = class_report_title(latest.branch, latest.summary_title if is_hotfix else latest.content_md,
                                   hotfix=is_hotfix) if latest else ''
        add(key, label, f'/portal/{detail_route}/{latest.pk}/' if latest else '/portal/wow-updates/',
            stats['latest'], count=stats['today'], detail=title,
            headline=headline)

    journal = JournalState.objects.filter(key='wow-zhCN', active_release__status='completed').select_related('active_release').first()
    release = journal.active_release if journal else None
    add('journal', '冒险手册', '/portal/adventure-journal/', release.completed_at if release else None,
        detail=release.build if release else '')

    season = active_season()
    dungeon_ids = [item.get('id') for item in (season.mplus_encounters or []) if isinstance(item, dict)] if season else []
    # One covering-index seek per current dungeon, not MAX over large JSON rows.
    # Keep the original source timestamps (including partial source updates),
    # rather than substituting monitor check or aggregation publication times.
    dungeon_times = []
    raid_time = None
    if season:
        for dungeon_id in dict.fromkeys(dungeon_ids):
            updated = SpecDungeonRanking.objects.filter(
                season_id=season.pk, dungeon_id=dungeon_id, last_updated__lte=now,
            ).order_by('-last_updated').values_list('last_updated', flat=True).first()
            if updated is not None:
                dungeon_times.append(updated)
        raid_time = SpecRaidRanking.objects.filter(
            season_id=season.pk, last_updated__lte=now,
        ).order_by('-last_updated').values_list('last_updated', flat=True).first()
    for key, label, url, updated in (
        ('mplus', '大秘境 DPS', '/portal/mplus/dps-rankings/', max(dungeon_times, default=None)),
        ('raid', '团本数据', '/portal/specs/', raid_time),
    ):
        add(key, label, url, updated, detail=season.season_name if season else '')

    gear_season = gear_active_season()
    has_gear = bool(gear_season and gear_season.gear_batch_key and WowItemVariantSnapshot.objects.filter(
        season=gear_season, batch_key=gear_season.gear_batch_key).exists())
    add('gear', '装备目录', '/portal/gear-builder/', gear_season.gear_synced_at if has_gear else None)

    mdt = MythicDungeonDataVersion.objects.filter(is_active=True).order_by('-imported_at', '-id').first()
    add('mdt', 'MDT 副本数据', '/portal/mythic-planner/',
        mdt.imported_at if mdt and mdt.dungeons.exists() else None, detail=mdt.label if mdt else '')

    version = TalentVersionResolver.get_default()
    talent_time = WowTalentNodeMetadata.objects.filter(talent_version=version, last_updated__lte=now).aggregate(
        latest=Max('last_updated'))['latest'] if version else None
    add('talents', '天赋数据', '/portal/talents/', talent_time, detail=version.label if version else '')

    # 今日更新置顶；其余保持固定顺序，方便重复访问时寻找同一板块。
    items.sort(key=lambda item: item['status'] != 'today')
    return {
        'date': local_now.date().isoformat(), 'timezone': 'Asia/Shanghai',
        'checked_at': local_now.isoformat(), 'today_modules': sum(item['status'] == 'today' for item in items),
        'items': items,
    }


@method_decorator(cache_page(60), name='dispatch')
class PortalSiteUpdatesAPIView(View):
    def get(self, request):
        return JsonResponse(build_site_updates())

"""手动回溯、续采或查看 PTR 大秘境样本池。"""

import csv
import json
from contextlib import nullcontext

from django.core.management.base import BaseCommand, CommandError

from botend.constants.wow import CLASS_SPEC_MAP
from botend.models import MonitorTask, MonitorTaskLeaseLost, PtrMplusConfig, PtrMplusFight, PtrMplusSample
from botend.services.monitor_task_execution import MonitorTaskAdmissionBusy, monitor_task_execution
from botend.services.ptr_mplus_collector import DISCOVERY_MAX_PAGES, sync_ptr_mplus
from botend.services.ptr_mplus_items import list_pending_ptr_item_icons, sync_ptr_mplus_items
from botend.services.ptr_mplus_selection import (
    DEFAULT_PTR_DUNGEON_TIMERS, DEFAULT_PTR_ZONE_ID, get_ptr_mplus_config, select_all_spec_samples_from_db,
    sync_timers_from_challenge_mode_csv,
)
from botend.services.ptr_mplus_spec_stats import publish_ptr_mplus_snapshots


def pool_summary(config):
    selected = select_all_spec_samples_from_db(config)
    cap = config.sample_cap_per_spec
    specs = []
    for class_name, spec_names in CLASS_SPEC_MAP.items():
        for spec_name in spec_names:
            rows = selected.get((class_name, spec_name), ())
            count = len(rows)
            specs.append(dict(class_name=class_name, spec_name=spec_name, selected=count,
                              cap=cap, coverage=f'{count}/{cap}',
                              avg_keystone_level=round(sum(row['keystone_level'] for row in rows) / count, 2)
                              if count else None))
    return dict(zone_id=config.zone_id, season_name=config.season_name, enabled=config.enabled,
                fights=PtrMplusFight.objects.filter(zone_id=config.zone_id).count(),
                samples=PtrMplusSample.objects.filter(fight__zone_id=config.zone_id).count(),
                specs=specs)


class Command(BaseCommand):
    help = '同步或查看 12.2 PTR 大秘境原始池与专精选样。'

    def add_arguments(self, parser):
        parser.add_argument('--backfill-healing', action='store_true')
        parser.add_argument('--after-id', type=int, default=0, help='从上一批 last_id 之后继续回填，跳过暂缺日志。')
        parser.add_argument('--limit', type=int, default=120)
        parser.add_argument('--lookback-days', type=int, help='显式指定报告回溯天数。')
        parser.add_argument('--max-pages', type=int, default=DISCOVERY_MAX_PAGES, help='本批报告列表页数上限。')
        parser.add_argument('--max-fights', type=int, default=120, help='本批待抓详情的战斗数上限。')
        parser.add_argument('--skip-discover', action='store_true', help='跳过新报告发现。')
        parser.add_argument('--skip-details', action='store_true', help='跳过待抓战斗详情。')
        parser.add_argument('--dry-run', action='store_true', help='预览发现和现有待抓范围，跳过详情请求及 PTR 入库。')
        parser.add_argument('--summary-only', action='store_true', help='仅从本地库输出 40 个专精的当前选样统计。')
        parser.add_argument('--recompute-only', action='store_true', help='从本地库重算并发布 PTR 快照。')
        parser.add_argument('--skip-publish', action='store_true', help='同步数据后跳过快照发布。')
        timers = parser.add_mutually_exclusive_group()
        timers.add_argument('--timers-csv', help='从 PTR MapChallengeMode.csv 更新匹配的副本限时，可与 --lookback-days 同用。')
        timers.add_argument('--sync-default-timers', action='store_true',
                            help='用当前默认值覆盖已保存的副本限时。可与 --recompute-only 或 --lookback-days 同用。')
        parser.add_argument('--sync-items', action='store_true',
                            help='仅补全 PTR 装备，和 --recompute-only 一起使用可立即发布快照。')
        parser.add_argument('--max-items', type=int, default=None,
                            help='本批装备补全上限。常规同步默认 60，显式补全默认 0（不限）。')
        parser.add_argument('--list-pending-icons', action='store_true', help='只读列出 PTR 样本物品待发布的图标原图地址。')

    def handle(self, *args, **options):
        lookback = options['lookback_days']
        if lookback is not None and lookback <= 0:
            raise CommandError('回溯天数必须为正整数。')
        if options['max_pages'] <= 0 or options['max_fights'] < 0:
            raise CommandError('页数上限必须为正整数，战斗数上限必须为非负整数。')
        max_items = options['max_items']
        if max_items is not None and max_items < 0:
            raise CommandError('装备补全上限必须为非负整数。')
        sync_items = options['sync_items']
        sync_timers = options['sync_default_timers'] or options['timers_csv']
        recompute = options['recompute_only']
        dry_run = options['dry_run']
        skip_publish = options['skip_publish']
        if options['list_pending_icons']:
            if sync_items or sync_timers or recompute or options['summary_only'] or dry_run or skip_publish:
                raise CommandError('--list-pending-icons 仅能单独运行。')
            for url in list_pending_ptr_item_icons():
                self.stdout.write(url)
            return
        if recompute and (options['summary_only'] or dry_run or skip_publish):
            raise CommandError('--recompute-only 与 --summary-only、--dry-run、--skip-publish 互斥。')
        if sync_items and (options['summary_only'] or dry_run):
            raise CommandError('--sync-items 与 --summary-only、--dry-run 互斥。')
        if sync_timers and (options['summary_only'] or dry_run):
            raise CommandError('限时同步与 --summary-only、--dry-run 互斥。')
        if options['backfill_healing'] and (options['limit'] <= 0 or options['summary_only'] or sync_items
                                            or recompute or sync_timers or skip_publish):
            raise CommandError('治疗回填需单独执行，limit 必须为正数。')
        result = {}
        if not options['summary_only']:
            sync_options = dict(
                lookback_days=lookback, max_pages=options['max_pages'], max_fights=options['max_fights'],
                skip_discover=options['skip_discover'], skip_details=options['skip_details'], dry_run=dry_run)
            if max_items:
                sync_options['max_items'] = max_items
            registered = not dry_run and MonitorTask.objects.filter(name='PtrMplusMonitor').exists()
            # 离线重算和同步发布都与自动任务共用租约。
            try:
                with (monitor_task_execution('PtrMplusMonitor') if registered else nullcontext()):
                    if sync_timers and get_ptr_mplus_config(persist=False).zone_id != DEFAULT_PTR_ZONE_ID:
                        raise CommandError('历史八本限时命令不适用当前赛季，请使用图鉴自动同步或后台手动设置')
                    if options['timers_csv']:
                        try:
                            result['timers_changed'] = sync_timers_from_challenge_mode_csv(options['timers_csv'])
                        except (OSError, ValueError, csv.Error) as exc:
                            raise CommandError(f'限时同步失败：{exc}') from exc
                    elif options['sync_default_timers']:
                        config, created = PtrMplusConfig.objects.get_or_create(
                            pk=1, defaults={'dungeon_timers_json': DEFAULT_PTR_DUNGEON_TIMERS},
                        )
                        changed = config.dungeon_timers_json != DEFAULT_PTR_DUNGEON_TIMERS
                        if changed:
                            config.dungeon_timers_json = DEFAULT_PTR_DUNGEON_TIMERS
                            config.save(update_fields=['dungeon_timers_json', 'updated_at'])
                        result['default_timers_changed'] = created or changed
                    if options['backfill_healing']:
                        from botend.services.ptr_mplus_collector import backfill_healing
                        result['healing'] = backfill_healing(get_ptr_mplus_config(persist=False),
                                                             options['limit'], dry_run, after_id=options['after_id'])
                        if not dry_run:
                            result['publish'] = publish_ptr_mplus_snapshots()
                    elif sync_items:
                        config = get_ptr_mplus_config(persist=False)
                        result['items'] = sync_ptr_mplus_items(config, limit=max_items or 0)
                    elif not recompute and (not sync_timers or lookback is not None):
                        result['sync'] = sync_ptr_mplus(**sync_options)
                    if recompute or ('sync' in result and not dry_run and not skip_publish and result['sync']['enabled']):
                        result['publish'] = publish_ptr_mplus_snapshots()
            except (MonitorTaskAdmissionBusy, MonitorTaskLeaseLost) as exc:
                raise CommandError(str(exc)) from exc
        result['pool'] = pool_summary(get_ptr_mplus_config(persist=False))
        self.stdout.write(json.dumps(result, ensure_ascii=False, indent=2))

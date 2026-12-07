"""手动回溯、续采或查看 PTR 大秘境样本池。"""

import json

from django.core.management.base import BaseCommand, CommandError

from botend.constants.wow import CLASS_SPEC_MAP
from botend.models import MonitorTask, MonitorTaskLeaseLost, PtrMplusFight, PtrMplusSample
from botend.services.monitor_task_execution import MonitorTaskAdmissionBusy, monitor_task_execution
from botend.services.ptr_mplus_collector import sync_ptr_mplus
from botend.services.ptr_mplus_selection import get_ptr_mplus_config, select_all_spec_samples_from_db


def pool_summary(config):
    selected = select_all_spec_samples_from_db(config)
    specs = []
    for class_name, spec_names in CLASS_SPEC_MAP.items():
        for spec_name in spec_names:
            rows = selected.get((class_name, spec_name), ())
            count = len(rows)
            specs.append(dict(class_name=class_name, spec_name=spec_name, selected=count,
                              cap=config.sample_cap_per_spec, coverage=f'{count}/{config.sample_cap_per_spec}',
                              avg_keystone_level=round(sum(row['keystone_level'] for row in rows) / count, 2)
                              if count else None))
    return dict(zone_id=config.zone_id, season_name=config.season_name, enabled=config.enabled,
                fights=PtrMplusFight.objects.filter(zone_id=config.zone_id).count(),
                samples=PtrMplusSample.objects.filter(fight__zone_id=config.zone_id).count(),
                specs=specs)


class Command(BaseCommand):
    help = '同步或查看 12.2 PTR 大秘境原始池与专精选样。'

    def add_arguments(self, parser):
        parser.add_argument('--lookback-days', type=int, help='显式指定报告回溯天数。')
        parser.add_argument('--max-pages', type=int, default=30, help='本批报告列表页数上限。')
        parser.add_argument('--max-fights', type=int, default=120, help='本批待抓详情的战斗数上限。')
        parser.add_argument('--skip-discover', action='store_true', help='跳过新报告发现。')
        parser.add_argument('--skip-details', action='store_true', help='跳过待抓战斗详情。')
        parser.add_argument('--dry-run', action='store_true', help='预览发现和现有待抓范围，跳过详情请求及 PTR 入库。')
        parser.add_argument('--summary-only', action='store_true', help='仅从本地库输出 40 个专精的当前选样统计。')

    def handle(self, *args, **options):
        lookback = options['lookback_days']
        if lookback is not None and lookback <= 0:
            raise CommandError('回溯天数必须为正整数。')
        if options['max_pages'] <= 0 or options['max_fights'] < 0:
            raise CommandError('页数上限必须为正整数，战斗数上限必须为非负整数。')
        result = {}
        if not options['summary_only']:
            sync_options = dict(
                lookback_days=lookback, max_pages=options['max_pages'], max_fights=options['max_fights'],
                skip_discover=options['skip_discover'], skip_details=options['skip_details'], dry_run=options['dry_run'])
            if options['dry_run'] or not MonitorTask.objects.filter(name='PtrMplusMonitor').exists():
                result['sync'] = sync_ptr_mplus(**sync_options)
            else:
                # 与自动任务共用租约，避免手工同步同时读取同一批待抓战斗。
                try:
                    with monitor_task_execution('PtrMplusMonitor'):
                        result['sync'] = sync_ptr_mplus(**sync_options)
                except (MonitorTaskAdmissionBusy, MonitorTaskLeaseLost) as exc:
                    raise CommandError(str(exc)) from exc
        result['pool'] = pool_summary(get_ptr_mplus_config(persist=False))
        self.stdout.write(json.dumps(result, ensure_ascii=False, indent=2))

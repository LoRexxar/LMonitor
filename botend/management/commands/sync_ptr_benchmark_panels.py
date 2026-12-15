"""生成当前 PTR 专精和饰品基准面板。"""

import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from botend.models import SimcBenchmarkPanel
from botend.services.simc_benchmark_execution import create_execution
from botend.services.simc_ptr_benchmarks import (
    DPS_SLUG, TRINKET_SLUG, build_ptr_dps_benchmark_payload, build_ptr_trinket_benchmark_payload,
    sync_ptr_benchmark_panel,
)


class Command(BaseCommand):
    help = '生成 12.2 PTR 单体、AOE 与饰品基准面板，默认仅加入后台列表'

    def add_arguments(self, parser):
        parser.add_argument('--kind', choices=('dps', 'trinket', 'all'), default='all')
        parser.add_argument('--owner-id', type=int)
        parser.add_argument('--specs', default='')
        parser.add_argument('--dps-slug', default=DPS_SLUG)
        parser.add_argument('--trinket-slug', default=TRINKET_SLUG)
        parser.add_argument('--trinket-source', choices=('db', 'fixture', 'journal'), default='db')
        parser.add_argument('--from-reference-publication', action='store_true')
        parser.add_argument('--snapshot-id', type=int)
        parser.add_argument('--enqueue', action='store_true', help='保存后投递饰品基准，预览时不投递')
        parser.add_argument('--execution-mode', choices=('full', 'supplement'), default='full',
                            help='默认全量，supplement 仅补齐缺失的有效结果')
        parser.add_argument('--fixture', default='')
        parser.add_argument('--trinket-item-levels', default='')
        parser.add_argument('--include-20t', action='store_true', help='为专精基准增加 20 目标场景')
        parser.add_argument('--include-wcl-talents', dest='include_wcl_talents', action='store_true', default=True)
        parser.add_argument('--no-wcl-talents', dest='include_wcl_talents', action='store_false')
        parser.add_argument('--allow-live-apl-fallback', action='store_true')
        parser.add_argument('--public', action='store_true')
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument('--strict', action='store_true', help='任一专精缺少资源时终止本批同步')

    def handle(self, *args, **options):
        owners = get_user_model().objects.filter(is_active=True)
        owner_id = options['owner_id']
        if owner_id is None and options['from_reference_publication']:
            owner_id = SimcBenchmarkPanel.objects.filter(slug=options['trinket_slug']).values_list(
                'created_by_id', flat=True).first()
        if owner_id is None:
            owner_id = owners.filter(is_superuser=True).order_by('pk').values_list('pk', flat=True).first()
        if owner_id is None or not owners.filter(pk=owner_id).exists():
            raise CommandError('找不到启用的面板所有者，请指定 --owner-id')
        kind = options['kind']
        reference = options['from_reference_publication']
        if (reference or options['enqueue']) and kind != 'trinket':
            raise CommandError('公开配置和投递仅适用于 --kind trinket')
        if options['snapshot_id'] is not None and not reference:
            raise CommandError('--snapshot-id 需要 --from-reference-publication')
        if reference and options['allow_live_apl_fallback']:
            raise CommandError('公开配置不能回退正式服 APL')
        if kind == 'all' and options['dps_slug'] == options['trinket_slug']:
            raise CommandError('专精和饰品面板必须使用不同的 slug')
        common = {
            'specs': [part.strip() for part in options['specs'].split(',') if part.strip()],
            'is_public': options['public'], 'include_wcl_talents': options['include_wcl_talents'],
            'allow_live_apl_fallback': options['allow_live_apl_fallback'],
        }
        plans = []
        try:
            if kind in ('dps', 'all'):
                plans.append(('dps', build_ptr_dps_benchmark_payload(
                    owner_id, slug=options['dps_slug'], include_20t=options['include_20t'], **common,
                )))
            if kind in ('trinket', 'all'):
                source = options['trinket_source']
                fixture = None
                if source == 'fixture':
                    if not options['fixture']:
                        raise CommandError('fixture 目录来源需要指定 --fixture')
                    fixture = json.loads(Path(options['fixture']).read_text(encoding='utf-8-sig'))
                levels = [int(part.strip()) for part in options['trinket_item_levels'].split(',') if part.strip()]
                plans.append(('trinket', build_ptr_trinket_benchmark_payload(
                    owner_id, slug=options['trinket_slug'], source=source, fixture=fixture,
                    item_levels=levels, from_reference_publication=reference,
                    snapshot_id=options['snapshot_id'], **common,
                )))
            summaries = []
            with transaction.atomic():
                for panel_kind, (payload, skipped) in plans:
                    blocked = '没有可用专精' if not payload['specs'] else ''
                    if panel_kind == 'trinket' and not payload['candidates']:
                        blocked = '没有可用的 PTR 饰品装等候选'
                    if (options['strict'] or reference or options['enqueue']) and (blocked or skipped):
                        raise CommandError(f'{payload["slug"]}：{blocked or skipped}')
                    if blocked:
                        summary = {
                            'slug': payload['slug'], 'panel_id': None, 'spec_count': len(payload['specs']),
                            'case_count': 0, 'run_count': 0, 'candidate_count': len(payload['candidates']),
                            'reason': blocked,
                        }
                    else:
                        summary = sync_ptr_benchmark_panel(payload, owner_id, dry_run=options['dry_run'])
                        if options['enqueue'] and not options['dry_run']:
                            execution = create_execution(
                                SimcBenchmarkPanel.objects.get(pk=summary['panel_id']), trigger='manual',
                                execution_mode=options['execution_mode'], requested_by=owners.get(pk=owner_id),
                            )
                            failed = execution.cases.filter(task__isnull=True).first()
                            if failed:
                                raise CommandError(f'{failed.spec_key} 投递预检失败：{failed.error_detail}')
                            summary['execution_id'] = execution.pk
                    summaries.append({**summary, 'skipped_specs': skipped})
        except (OSError, ValueError, ValidationError) as exc:
            raise CommandError(f'PTR 基准面板生成失败：{exc}') from exc
        self.stdout.write(json.dumps({'dry_run': options['dry_run'], 'panels': summaries}, ensure_ascii=False))

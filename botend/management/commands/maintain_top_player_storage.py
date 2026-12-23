"""预览或分批精简角色榜单资料。"""
import json

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from botend.services.player_profile_storage import maintain_top_player_storage


class Command(BaseCommand):
    help = '默认只读预览一批，不删除角色行。节省字节按紧凑 JSON 估算。'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='实际写入')
        parser.add_argument('--backfill-top20-local', action='store_true', help='仅从活跃赛季本地榜单补齐前 20 名资料')
        parser.add_argument('--class-name', help='限定补齐职业')
        parser.add_argument('--spec-name', help='限定补齐专精')
        parser.add_argument('--json', action='store_true', help='输出 JSON 汇总（默认）')
        parser.add_argument('--stale-days', type=int, default=30, help='掉榜保护天数，至少 7 天')
        parser.add_argument('--limit', type=int, default=500, help='每批扫描行数（1 至 2000）')
        parser.add_argument('--max-batches', type=int, default=1, help='最多执行批数（1 至 500）')
        parser.add_argument('--after', type=int, default=0, help='从该主键之后开始')

    def handle(self, *args, **options):
        if options['backfill_top20_local']:
            from botend.controller.plugins.portal.SpecDetailPlayerMonitor import SpecDetailPlayerMonitor
            from botend.models import SeasonMeta

            season = SeasonMeta.objects.filter(is_active=True).first()
            if not season:
                raise CommandError('没有活跃赛季')
            result = SpecDetailPlayerMonitor(None, None).backfill_top20_from_local_rankings(
                season, dry_run=not options['apply'], class_name=options['class_name'], spec_name=options['spec_name'])
            return json.dumps(result, ensure_ascii=False)
        if options['class_name'] or options['spec_name']:
            raise CommandError('职业和专精筛选仅适用于 --backfill-top20-local')
        if not 1 <= options['max_batches'] <= 500:
            raise CommandError('批数须在 1 至 500 之间')
        totals = dict(scanned=0, pruned_unranked_rows=0, compacted_active_rows=0, deleted_bytes=0)
        cursor, now = options['after'], timezone.now()
        for batch in range(1, options['max_batches'] + 1):
            try:
                result = maintain_top_player_storage(
                    apply=options['apply'], stale_days=options['stale_days'], limit=options['limit'],
                    after=cursor, now=now)
            except (ValueError, OverflowError) as exc:
                raise CommandError(str(exc)) from exc
            for key in totals:
                totals[key] += result[key]
            if not result['has_more']:
                break
            cursor = result['next_cursor']
        return json.dumps(dict(result, batches=batch, **totals), ensure_ascii=False)

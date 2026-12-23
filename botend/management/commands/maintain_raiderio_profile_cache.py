"""有界回收过期角色资料并精简保留的载荷。"""
import json

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from botend.services.raiderio_profile_cache import maintain_profile_cache


class Command(BaseCommand):
    help = '默认只读预览一批。字节数按紧凑 JSON 估算，不代表数据库文件缩容。'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='实际删除和精简')
        parser.add_argument('--stale-days', type=int, default=14, help='过期天数，至少 4 天')
        parser.add_argument('--limit', type=int, default=500, help='每批最多扫描的行数（1 至 5000）')
        parser.add_argument('--max-batches', type=int, default=1, help='单次最多处理批数（1 至 200）')
        parser.add_argument('--no-compact', action='store_true', help='只检查过期记录')

    def handle(self, *args, **options):
        if not 1 <= options['max_batches'] <= 200:
            raise CommandError('批数必须在 1 至 200 之间')
        now = timezone.now()
        totals = dict(deleted=0, deleted_bytes=0, compacted=0, compacted_bytes_saved=0)
        cursor = 0
        for batch in range(1, options['max_batches'] + 1):
            try:
                result = maintain_profile_cache(
                    apply=options['apply'], stale_days=options['stale_days'], limit=options['limit'],
                    compact_retained=not options['no_compact'], after=cursor, now=now)
            except (ValueError, OverflowError) as exc:
                raise CommandError(str(exc)) from exc
            for key in totals:
                totals[key] += result[key]
            if not result['has_more']:
                break
            cursor = result['next_cursor']
        return json.dumps(dict(result, batches=batch, **totals), ensure_ascii=False)

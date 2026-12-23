"""分批迁移 WCL 内联文档到追加式压缩包。"""
import json

from django.core.management.base import BaseCommand, CommandError

from botend.services.wcl_document_pack import externalize_wcl_documents


class Command(BaseCommand):
    help = '默认只读估算内联正文、压缩流及分包字节。实际外置前须确保所有读写进程共享存储目录。'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='写入分包并验证后更新数据库')
        parser.add_argument('--limit', type=int, default=1000, help='每批文档上限（1 至 5000）')
        parser.add_argument('--max-batches', type=int, default=1, help='最多执行批数（1 至 2000）')
        parser.add_argument('--after', type=int, default=0, help='从该主键之后开始')

    def handle(self, *args, **options):
        if not 1 <= options['max_batches'] <= 2000:
            raise CommandError('批数须在 1 至 2000 之间')
        cursor = options['after']
        totals = dict(scanned=0, externalized=0, inline_bytes=0, compressed_bytes=0, pack_bytes=0)
        for batch in range(1, options['max_batches'] + 1):
            try:
                result = externalize_wcl_documents(apply=options['apply'], limit=options['limit'], after=cursor)
            except (ValueError, OSError) as exc:
                raise CommandError(str(exc)) from exc
            for key in totals:
                totals[key] += result[key]
            if not result['has_more']:
                break
            cursor = result['next_cursor']
        return json.dumps(dict(result, batches=batch, **totals), ensure_ascii=False)

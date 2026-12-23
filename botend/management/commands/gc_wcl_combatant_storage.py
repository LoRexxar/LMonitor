"""按战斗引用与宽限期分批回收中央事实、消耗品及孤儿文档。"""
import json

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from botend.services.wcl_document_pack import gc_wcl_combatant_storage


class Command(BaseCommand):
    help = '默认只读，仅统计当前孤儿文档。实际执行时复核引用，不删除分包文件。'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='实际删除')
        parser.add_argument('--grace-days', type=int, default=14, help='宽限天数，至少 7 天')
        parser.add_argument('--fact-limit', type=int, default=2000, help='事实及消耗品每类每批上限（1 至 10000）')
        parser.add_argument('--doc-limit', type=int, default=2000, help='每批孤儿文档上限（1 至 10000）')
        parser.add_argument('--max-batches', type=int, default=1, help='最多执行批数（1 至 2000）')

    def handle(self, *args, **options):
        if not 1 <= options['max_batches'] <= 2000:
            raise CommandError('批数须在 1 至 2000 之间')
        scan, now = {}, timezone.now()
        totals = dict(deleted_facts=0, deleted_consumables=0, deleted_documents=0,
                      deleted_document_inline_bytes=0)
        for batch in range(1, options['max_batches'] + 1):
            try:
                result = gc_wcl_combatant_storage(
                    apply=options['apply'], grace_days=options['grace_days'], now=now,
                    fact_limit=options['fact_limit'], doc_limit=options['doc_limit'], _scan=scan)
            except (ValueError, OverflowError) as exc:
                raise CommandError(str(exc)) from exc
            for key in totals:
                totals[key] += result[key]
            if not any(result['has_more_' + key] for key in ('facts', 'consumables', 'documents')):
                break
        return json.dumps(dict(result, batches=batch, **totals), ensure_ascii=False)

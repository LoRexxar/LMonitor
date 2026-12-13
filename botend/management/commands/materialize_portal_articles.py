from collections import Counter
from contextlib import nullcontext
from math import ceil

from django.core.management.base import BaseCommand, CommandError

from botend.models import WowArticle
from botend.services.article_presentation import PRESENTATION_READY, materialize_presentation
from botend.services.news_entity_tooltips import article_tooltip_index_session


class Command(BaseCommand):
    help = '按明确的文章 ID 或主键范围补建正文成品。默认只预览，已定稿的同版正文直接跳过。'

    def add_arguments(self, parser):
        parser.add_argument('--ids', help='逗号分隔的文章 ID。')
        parser.add_argument('--after-id', type=int, default=0, help='从此文章 ID 之后接续。')
        parser.add_argument('--through-id', type=int, help='范围上界，含该 ID。')
        parser.add_argument('--limit', type=int, default=25, help='本批最多读取的文章数，1 至 100。')
        parser.add_argument('--batches', type=int, help='本次批数上限，1 至 100。指定 ID 默认处理完整清单，范围默认一批。')
        parser.add_argument('--apply', action='store_true', help='实际物化。默认只显示候选范围。')

    def handle(self, *args, **options):
        lower, upper, limit = options['after_id'], options['through_id'], options['limit']
        if not 1 <= limit <= 100:
            raise CommandError('--limit 应为 1 至 100。')
        if lower < 0:
            raise CommandError('--after-id 不能为负数。')
        batches = options['batches']
        requested = None
        if options['ids'] is not None:
            if upper is not None:
                raise CommandError('--ids 与 --through-id 互斥。')
            try:
                requested = sorted({int(value.strip()) for value in options['ids'].split(',')})
            except ValueError as error:
                raise CommandError('--ids 应为逗号分隔的正整数。') from error
            if not requested or requested[0] <= 0:
                raise CommandError('--ids 必须为正整数。')
            requested = [ident for ident in requested if ident > lower]
            if batches is None:
                batches = max(1, ceil(len(requested) / limit))
        elif upper is None or upper <= lower:
            raise CommandError('请输入有效的 --after-id 与 --through-id，或使用 --ids。')
        if batches is None:
            batches = 1
        if not 1 <= batches <= 100:
            raise CommandError('一次最多 100 批。请增大 --limit 或用 --batches 限批后接续。')

        apply = options['apply']
        rows = WowArticle.objects.filter(is_active=True).exclude(PRESENTATION_READY).order_by('pk')
        cursor = lower
        results = Counter()
        with article_tooltip_index_session() if apply else nullcontext():
            for batch in range(batches):
                if requested is None:
                    ids = list(rows.filter(pk__gt=cursor, pk__lte=upper).values_list('pk', flat=True)[:limit])
                    if not ids:
                        break
                    next_cursor = ids[-1]
                else:
                    selected = requested[batch * limit:(batch + 1) * limit]
                    if not selected:
                        break
                    ids = list(rows.filter(pk__in=selected).values_list('pk', flat=True))
                    next_cursor = selected[-1]
                self.stdout.write(f'{"执行" if apply else "预览"}第 {batch + 1} 批 {len(ids)} 篇，'
                                  f'ID {",".join(map(str, ids)) or "无"}。')
                if apply:
                    results.update(materialize_presentation(ident, historical=True) for ident in ids)
                cursor = next_cursor
                self.stdout.write(f'{"已处理至" if apply else "已预览至"} ID {cursor}。')
        if not apply:
            return
        labels = {'published': '已定稿', 'unchanged': '已有同版', 'deferred': '待后台', 'failed': '失败', 'missing': '已移除'}
        self.stdout.write('，'.join(f'{label} {results[code]}' for code, label in labels.items()))
        if (requested and cursor < requested[-1]) or (upper is not None and cursor < upper and rows.filter(
            pk__gt=cursor, pk__lte=upper,
        ).exists()):
            self.stdout.write(f'下批保留原范围或 ID 清单，使用 --after-id {cursor} 接续。')

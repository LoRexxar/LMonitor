from collections import Counter

from django.core.management.base import BaseCommand, CommandError

from botend.models import WowArticle
from botend.services.article_presentation import materialize_presentation


class Command(BaseCommand):
    help = '按明确的文章 ID 或主键范围补建正文成品。默认只预览，已定稿的同版正文直接跳过。'

    def add_arguments(self, parser):
        parser.add_argument('--ids', help='逗号分隔的文章 ID。')
        parser.add_argument('--after-id', type=int, default=0, help='范围下界，不含该 ID。')
        parser.add_argument('--through-id', type=int, help='范围上界，含该 ID。')
        parser.add_argument('--limit', type=int, default=25, help='本批最多读取的文章数，1 至 100。')
        parser.add_argument('--apply', action='store_true', help='实际物化。默认只显示候选范围。')

    def handle(self, *args, **options):
        lower, upper, limit = options['after_id'], options['through_id'], options['limit']
        if not 1 <= limit <= 100:
            raise CommandError('--limit 应为 1 至 100。')
        rows = WowArticle.objects.filter(is_active=True)
        if options['ids'] is not None:
            if lower or upper is not None:
                raise CommandError('--ids 与范围参数互斥。')
            try:
                requested = sorted({int(value.strip()) for value in options['ids'].split(',')})
            except ValueError as error:
                raise CommandError('--ids 应为逗号分隔的正整数。') from error
            if not requested or requested[0] <= 0 or len(requested) > limit:
                raise CommandError('--ids 必须为正整数且数量不超过 --limit。')
            rows = rows.filter(pk__in=requested)
        elif upper is None or lower < 0 or upper <= lower:
            raise CommandError('请输入有效的 --after-id 与 --through-id，或使用 --ids。')
        else:
            rows = rows.filter(pk__gt=lower, pk__lte=upper)
        ids = list(rows.order_by('pk').values_list('pk', flat=True)[:limit])
        self.stdout.write(f'{"执行" if options["apply"] else "预览"} {len(ids)} 篇，ID {",".join(map(str, ids)) or "无"}。')
        if not options['apply']:
            return
        results = Counter(materialize_presentation(ident, historical=True) for ident in ids)
        labels = {'published': '已定稿', 'unchanged': '已有同版', 'deferred': '待后台', 'failed': '失败', 'missing': '已移除'}
        self.stdout.write('，'.join(f'{label} {results[code]}' for code, label in labels.items()))
        if ids and upper is not None and ids[-1] < upper:
            self.stdout.write(f'下批可用 --after-id {ids[-1]} --through-id {upper} --limit {limit}。')

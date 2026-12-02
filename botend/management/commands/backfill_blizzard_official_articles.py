import json

from django.core.management.base import BaseCommand, CommandError

from botend.controller.plugins.portal.PortalPostMonitor import PortalPostMonitor
from botend.models import MonitorTask, WowArticle
from botend.services.article_content_service import loads_blocks
from botend.services.blizzard_official_article import official_news_link
from utils.LReq import LReq


def _stored_official_link(article):
    blocks = loads_blocks(article.content_blocks)
    if any(block.get('official_article_url') for block in blocks):
        return ''
    return official_news_link(blocks)


class Command(BaseCommand):
    help = '回填已保存暴雪官网导读链接的论坛文章，支持试运行和延后翻译。'

    def add_arguments(self, parser):
        parser.add_argument('--ids', nargs='*', type=int, help='仅检查指定文章 ID。')
        parser.add_argument('--limit', type=int, default=10, help='自动筛选的文章数，范围 1 到 50。')
        parser.add_argument('--no-translate', action='store_true', help='发布官网全文后交给后台翻译。')
        parser.add_argument('--dry-run', action='store_true', help='只列出候选文章与已保存的官网链接。')

    def handle(self, *args, **options):
        limit = options['limit']
        if not 1 <= limit <= 50:
            raise CommandError('--limit 必须在 1 到 50 之间。')

        ids = options['ids']
        queryset = WowArticle.objects.filter(source='blizzard_tracker', is_active=True)
        if ids is not None:
            queryset = queryset.filter(pk__in=ids)

        targets = []
        candidates = queryset.order_by('-publish_time', '-pk').only('pk', 'title', 'url', 'content_blocks')
        for article in candidates.iterator(chunk_size=100):
            if link := _stored_official_link(article):
                targets.append({'id': article.pk, 'title': article.title, 'forum_url': article.url, 'official_url': link})
                if ids is None and len(targets) >= limit:
                    break

        report = {
            'mode': 'dry-run' if options['dry_run'] else 'apply',
            'targets': targets,
            'upgraded': 0,
            'skipped': len(set(ids)) - len(targets) if ids is not None else 0,
        }
        if targets and not options['dry_run']:
            rows = queryset.in_bulk([target['id'] for target in targets])
            task = MonitorTask.objects.filter(name=PortalPostMonitor.__name__).order_by('pk').first()
            req = LReq(is_chrome=False)
            try:
                if task is not None:
                    req.set_current_task(task)
                monitor = PortalPostMonitor(req, task)
                monitor._official_budget = monitor._translate_budget = len(targets)
                for target in targets:
                    article = rows.get(target['id'])
                    # 并发变更后重新筛选，避免把已升级的全文当成回填对象。
                    upgraded = article is not None and _stored_official_link(article) and (
                        monitor._ensure_article_filled_and_translated(
                            article, source='blizzard_tracker', allow_translate=not options['no_translate'],
                        )
                    )
                    status = 'upgraded' if upgraded else 'skipped'
                    target['status'] = status
                    report[status] += 1
            finally:
                req.s.close()
        self.stdout.write(json.dumps(report, ensure_ascii=False))

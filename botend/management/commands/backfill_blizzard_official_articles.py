import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from botend.controller.plugins.portal.PortalPostMonitor import PortalPostMonitor
from botend.models import MonitorTask, WowArticle
from botend.plugin_sync import BLIZZARD_BLUEPOST_TASK
from botend.services.article_content_service import loads_blocks
from botend.services.blizzard_forum import forum_post_identity
from botend.services.blizzard_official_article import official_news_link
from botend.services.blizzard_tracker_archive import (
    archive_fingerprint, controlled_archive, enqueue_archive, publish_archive, validate_archive,
)
from botend.services.monitor_task_execution import MonitorTaskAdmissionBusy, monitor_task_execution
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
        parser.add_argument('--forum-body', action='store_true', help='补采空正文的论坛指定楼层，包含纯视频蓝贴。')
        parser.add_argument('--forum-rss-file', type=Path, help='保留的官方 Tracker RSS 或单个 item XML。')
        parser.add_argument('--forum-post-file', type=Path, help='保留的官方 Discourse 主题 JSON。')
        parser.add_argument('--forum-url', help='补建蓝贴的官方精确楼层 URL。')
        parser.add_argument('--forum-guid', help='补建蓝贴的官方 RSS GUID。')
        parser.add_argument('--queue-forum-archive', action='store_true', help='在固定留档目录预览或登记单条蓝贴。')
        parser.add_argument('--forum-archive-sha256', help='登记时提供固定目录预览返回的留档指纹。')

    def handle(self, *args, **options):
        archive = (options['forum_rss_file'], options['forum_post_file'], options['forum_url'], options['forum_guid'])
        if options['queue_forum_archive']:
            if (any(archive[:2]) or not all(archive[2:]) or options['ids'] is not None or options['forum_body']):
                raise CommandError('待办仅接受精确楼层 URL 和 GUID，原件必须来自固定留档目录。')
            self._queue_forum_archive(*archive[2:], options=options)
            return
        if options['forum_archive_sha256']:
            raise CommandError('--forum-archive-sha256 仅用于留档待办。')
        if any(archive):
            if not all(archive) or options['ids'] is not None or options['forum_body']:
                raise CommandError('留档导入须同时指定 RSS、楼层文件、楼层 URL 和 GUID，并单独运行。')
            self._import_forum_archive(*archive, dry_run=options['dry_run'])
            return
        limit = options['limit']
        if not 1 <= limit <= 50:
            raise CommandError('--limit 必须在 1 到 50 之间。')

        ids = options['ids']
        queryset = WowArticle.objects.filter(source='blizzard_tracker', is_active=True)
        if ids is not None:
            queryset = queryset.filter(pk__in=ids)
        if options['forum_body']:
            self._backfill_forum_body(queryset, limit, options)
            return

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

    def _import_forum_archive(self, rss_file, post_file, url, guid, *, dry_run):
        try:
            identity, values, published, report = validate_archive(
                rss_file.read_text(encoding='utf-8-sig'), post_file.read_text(encoding='utf-8-sig'), url, guid,
            )
        except (OSError, ValueError) as exc:
            raise CommandError(f'官方蓝贴留档校验失败：{exc}') from exc
        if not dry_run:
            try:
                with monitor_task_execution('PortalPostMonitor', preferred_name=BLIZZARD_BLUEPOST_TASK) as task:
                    report.update(publish_archive(task, identity, values, published))
            except (ValueError, MonitorTaskAdmissionBusy) as exc:
                raise CommandError(str(exc)) from exc
        report['mode'] = 'dry-run' if dry_run else 'apply'
        self.stdout.write(json.dumps(report, ensure_ascii=False))

    def _queue_forum_archive(self, url, guid, *, options):
        try:
            bundle = controlled_archive(url, guid)
            _, _, _, report = validate_archive(**bundle)
            fingerprint = archive_fingerprint(bundle)
            report.update(archive_sha256=fingerprint, mode='dry-run' if options['dry_run'] else 'queue')
            if not options['dry_run']:
                if options['forum_archive_sha256'] != fingerprint:
                    raise ValueError('先预览固定目录留档，再提交匹配的 --forum-archive-sha256。')
                report['status'] = enqueue_archive(bundle, fingerprint)
        except (OSError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(report, ensure_ascii=False))

    def _backfill_forum_body(self, queryset, limit, options):
        from django.db.models import Q

        missing = queryset.filter(Q(content__isnull=True) | Q(content='')).order_by('-publish_time', '-pk')
        targets = []
        for article in missing.only('pk', 'url', 'content_blocks').iterator(chunk_size=100):
            try:
                identity = forum_post_identity(article.url)
            except ValueError:
                continue
            if identity[2] and not loads_blocks(article.content_blocks):
                targets.append(article.pk)
            if len(targets) == limit:
                break

        report = {'mode': 'dry-run' if options['dry_run'] else 'apply', 'target_ids': targets, 'filled_ids': []}
        if targets and not options['dry_run']:
            try:
                with monitor_task_execution('PortalPostMonitor', preferred_name=BLIZZARD_BLUEPOST_TASK) as task:
                    req = LReq(is_chrome=False)
                    with req.s:
                        req.set_current_task(task)
                        monitor = PortalPostMonitor(req, task)
                        monitor._official_budget = len(targets)
                        for article in missing.in_bulk(targets).values():
                            if not loads_blocks(article.content_blocks):
                                monitor.ensure_article_channel(article)
                                if monitor._ensure_article_filled_and_translated(
                                    article, 'blizzard_tracker', allow_translate=not options['no_translate'],
                                    fill_body=True,
                                ):
                                    report['filled_ids'].append(article.pk)
            except MonitorTaskAdmissionBusy as exc:
                raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(report, ensure_ascii=False))

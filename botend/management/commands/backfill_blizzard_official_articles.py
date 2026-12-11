import json
import re
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree.ElementTree import ParseError

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils.dateparse import parse_datetime

from botend.controller.plugins.portal.PortalPostMonitor import PortalPostMonitor
from botend.models import MonitorTask, WowArticle
from botend.plugin_sync import BLIZZARD_BLUEPOST_TASK
from botend.services.article_content_service import blocks_to_plain_text, dumps_blocks, loads_blocks
from botend.services.blizzard_forum import forum_post_identity, tracker_feed_items, validate_metadata_lease
from botend.services.blizzard_official_article import official_news_link
from botend.services.blizzard_post_body import extract_archived_post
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

    def handle(self, *args, **options):
        archive = (options['forum_rss_file'], options['forum_post_file'], options['forum_url'], options['forum_guid'])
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
            identity = forum_post_identity(url)
            forum_url, _, number = identity
            host = urlsplit(forum_url).hostname
            prefix = f'{host}-post-'
            if not number or not re.fullmatch(re.escape(prefix) + r'[1-9][0-9]*', guid):
                raise ValueError('论坛地区、楼层或 GUID 不匹配')
            post_id = int(guid[len(prefix):])
            rows = [entry for entry in tracker_feed_items(rss_file.read_text(encoding='utf-8-sig'), forum_url)
                    if entry[0] == guid]
            if len(rows) != 1 or rows[0][1] != identity:
                raise ValueError('RSS 中未找到唯一匹配的 GUID 与楼层')
            _, _, metadata, published = rows[0]
            if not published or not metadata['author']:
                raise ValueError('RSS 缺少原始发布时间或作者')
            post, blocks = extract_archived_post(post_file.read_text(encoding='utf-8-sig'), metadata['url'], post_id)
            created_at = parse_datetime(post.get('created_at') or '')
            username, name = post.get('username'), post.get('name')
            if (not username or metadata['author'] not in {username, name, f'@{username}', f'@{username} {name}'}
                    or not created_at or created_at.replace(microsecond=0) != published):
                raise ValueError('RSS 与楼层的作者或发布时间不一致')
        except (OSError, TypeError, ValueError, ParseError) as exc:
            raise CommandError(f'官方蓝贴留档校验失败：{exc}') from exc
        body = blocks_to_plain_text(blocks)
        if not blocks or not body:
            raise CommandError('官方楼层留档未提供可确认的正文')
        report = {'mode': 'dry-run' if dry_run else 'apply', 'guid': guid, 'forum_url': metadata['url'],
                  'author': metadata['author'], 'publish_time': published.isoformat(),
                  'title': metadata['title'], 'blocks': len(blocks), 'body_chars': len(body)}
        if not dry_run:
            fields = dict(content=body, description=body[:1200], content_blocks=dumps_blocks(blocks))
            try:
                with monitor_task_execution('PortalPostMonitor', preferred_name=BLIZZARD_BLUEPOST_TASK) as task:
                    with transaction.atomic():
                        validate_metadata_lease(task.pk, task._monitor_task_lease_owner)
                        article, created = PortalPostMonitor._upsert_bluepost(identity, {**metadata, **fields}, published)
                        if article.source != metadata['source'] or not article.is_active:
                            raise CommandError('同一楼层已有其他来源或停用的文章')
                        status = 'created' if created else 'exists'
                        if not created and not article.content and not loads_blocks(article.content_blocks):
                            for key, value in fields.items():
                                setattr(article, key, value)
                            article.content_fetch_retry_at = None
                            article.save(update_fields=[*fields, 'content_fetch_retry_at'])
                            status = 'filled'
                        report.update(article_id=article.pk, status=status)
            except MonitorTaskAdmissionBusy as exc:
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

"""一次只处理一条经离线预览的官方 Tracker 留档。"""

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree.ElementTree import ParseError

from django.conf import settings
from django.db import transaction
from django.utils.dateparse import parse_datetime

from botend.models import MonitorTask
from botend.plugin_sync import BLIZZARD_BLUEPOST_TASK
from botend.services.article_content_service import blocks_to_plain_text, dumps_blocks, loads_blocks
from botend.services.blizzard_forum import (
    forum_post_identity, tracker_feed_items, upsert_tracker_article, validate_metadata_lease,
)
from botend.services.blizzard_post_body import extract_archived_post
from botend.services.download_checkpoint import atomic_json, encoded


def validate_archive(rss, topic, url, guid):
    identity = forum_post_identity(url)
    forum_url, _, floor = identity
    prefix = f'{urlsplit(forum_url).hostname}-post-'
    if not floor or not re.fullmatch(re.escape(prefix) + r'[1-9][0-9]*', guid):
        raise ValueError('论坛地区、楼层或 GUID 不匹配')
    try:
        rows = [entry for entry in tracker_feed_items(rss, forum_url) if entry[0] == guid]
        if len(rows) != 1 or rows[0][1] != identity:
            raise ValueError('RSS 中未找到唯一匹配的 GUID 与楼层')
        _, _, metadata, published = rows[0]
        if not published or not metadata['author']:
            raise ValueError('RSS 缺少原始发布时间或作者')
        post, blocks = extract_archived_post(topic, metadata['url'], int(guid[len(prefix):]))
        created_at = parse_datetime(post.get('created_at') or '')
        username, name = post.get('username'), post.get('name')
        if (not username or metadata['author'] not in {username, name, f'@{username}', f'@{username} {name}'}
                or not created_at or created_at.replace(microsecond=0) != published):
            raise ValueError('RSS 与楼层的作者或发布时间不一致')
    except (TypeError, ParseError) as exc:
        raise ValueError('官方蓝贴留档格式无效') from exc
    body = blocks_to_plain_text(blocks)
    if not blocks or not body:
        raise ValueError('官方楼层留档未提供可确认的正文')
    fields = dict(content=body, description=body[:1200], content_blocks=dumps_blocks(blocks))
    report = {'guid': guid, 'forum_url': metadata['url'], 'author': metadata['author'],
              'publish_time': published.isoformat(), 'title': metadata['title'],
              'blocks': len(blocks), 'body_chars': len(body)}
    return identity, {**metadata, **fields}, published, report


def publish_archive(task, identity, values, published):
    with transaction.atomic():
        validate_metadata_lease(task.pk, task._monitor_task_lease_owner)
        article, created = upsert_tracker_article(identity, values, published)
        if article.source != values['source'] or not article.is_active:
            raise ValueError('同一楼层已有其他来源或停用的文章')
        status = 'created' if created else 'exists'
        if not created and not article.content and not loads_blocks(article.content_blocks):
            fields = ('content', 'description', 'content_blocks')
            for key in fields:
                setattr(article, key, values[key])
            article.content_fetch_retry_at = None
            article.save(update_fields=[*fields, 'content_fetch_retry_at'])
            status = 'filled'
    return {'article_id': article.pk, 'status': status}


def controlled_archive(url, guid):
    forum_url, topic_id, floor = forum_post_identity(url)
    if not floor:
        raise ValueError('必须指定官方楼层')
    region = urlsplit(forum_url).hostname.split('.')[0]
    root = Path(settings.BASE_DIR).resolve() / '.cache' / f'bluepost-{region}-{topic_id}-{floor}'

    def read(path):
        if path.resolve() != path:
            raise ValueError('蓝贴留档路径必须位于固定目录内')
        with path.open(encoding='utf-8-sig') as file:
            text = file.read(1024 * 1024 + 1)
        if len(text) > 1024 * 1024:
            raise ValueError('蓝贴留档超过单文件大小限制')
        return text

    return {'url': url, 'guid': guid, 'rss': read(root / f'official-{region}.xml'),
            'topic': read(root / f'official-{region}-post.json')}


def archive_fingerprint(bundle):
    return hashlib.sha256(encoded(bundle)).hexdigest()


def _queue_path():
    path = Path(settings.BASE_DIR).resolve() / 'var' / 'blizzard-tracker' / 'archive-replay.json'
    if path.resolve() != path:
        raise ValueError('蓝贴待办路径必须位于固定目录内')
    return path


def _read_queue(path):
    try:
        value = json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict) or value.get('state') not in ('pending', 'processed'):
        raise ValueError('蓝贴待办状态无效')
    return value


def enqueue_archive(bundle, fingerprint):
    # Registration uses a short row lock, without claiming a worker slot.
    with transaction.atomic():
        if not MonitorTask.objects.select_for_update().filter(name=BLIZZARD_BLUEPOST_TASK, is_active=True).first():
            raise ValueError('未配置启用的独立暴雪蓝贴任务')
        path = _queue_path()
        current = _read_queue(path)
        if current.get('fingerprint') == fingerprint:
            return current['state']
        if current.get('state') == 'pending':
            raise ValueError('已登记一条待处理的蓝贴')
        atomic_json(path, {'state': 'pending', 'fingerprint': fingerprint, 'bundle': bundle})
    return 'pending'


def consume_archive(task):
    path = _queue_path()
    current = _read_queue(path)
    if current.get('state') != 'pending':
        return
    bundle, fingerprint = current.get('bundle'), current.get('fingerprint')
    if not isinstance(bundle, dict) or archive_fingerprint(bundle) != fingerprint:
        raise ValueError('蓝贴待办的留档指纹不匹配')
    identity, values, published, _ = validate_archive(**bundle)
    result = publish_archive(task, identity, values, published)

    def confirm():
        with transaction.atomic():
            validate_metadata_lease(task.pk, task._monitor_task_lease_owner)
            if _read_queue(path) == current:
                atomic_json(path, {'state': 'processed', 'fingerprint': fingerprint, **result})

    # A saved article can be replayed after interruption, but never acknowledge before commit.
    transaction.on_commit(confirm)

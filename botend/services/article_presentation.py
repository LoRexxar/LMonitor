"""文章正文成品及其按写入推进的后台队列。"""
from datetime import timedelta
from functools import lru_cache
from hashlib import sha256
import json
import logging
import threading
import uuid

from django.db import close_old_connections, transaction
from django.db.models import Case, F, JSONField, Q, TextField, Value, When
from django.utils import timezone

from botend.models import WowArticle, WowArticlePresentation
from botend.services.article_content_service import loads_blocks
from botend.services.wowhead_tables import repair_wowhead_table_html
from botend.services.content_image_display import display_article_blocks, display_image_html
from botend.services.wow_news_glossary_service import resolve_article_game_version


logger = logging.getLogger(__name__)
_BODY_FIELDS = tuple(sorted(WowArticle.PRESENTATION_FIELDS))
_RETRY_MINUTES = (1, 5, 20, 60)
# 成功发布同时保存正文和摘要。终止重试的任务也没有 due_at，须检查 failures。
PRESENTATION_READY = Q(presentation__due_at__isnull=True, presentation__failures=0) & ~Q(presentation__body_digest='')


def body_digest(article):
    checksum = sha256()
    for field in _BODY_FIELDS:
        value = (getattr(article, field) or '').encode('utf-8')
        checksum.update(len(value).to_bytes(8, 'big'))
        checksum.update(value)
    return checksum.hexdigest()


def enqueue_presentation(article_id, *, using='default'):
    WowArticlePresentation.objects.using(using).update_or_create(article_id=article_id, defaults={
        'generation': uuid.uuid4(), 'due_at': timezone.now(), 'failures': 0,
    })


def _base_body(article):
    content_cn = None
    if article.content_cn:
        try:
            content_cn = json.loads(article.content_cn)
        except ValueError:
            pass
    content = article.content or ''
    if article.source == 'nga':
        # 首页悬停预览继续使用纯文本，NGA 专用读页仍读其原始主帖。
        from bs4 import BeautifulSoup
        from botend.services.nga_browse_service import render_main_post

        content = BeautifulSoup(str(render_main_post(content)), 'html.parser').get_text('\n', strip=True)
    branch = resolve_article_game_version(article)
    return {
        'content': display_image_html(content), 'content_cn': content_cn,
        'content_blocks': display_article_blocks(loads_blocks(article.content_blocks)),
        'content_blocks_cn': display_article_blocks(loads_blocks(article.content_blocks_cn)),
        'resolved_game_version': branch, 'tooltip_branch': branch if branch in ('retail', 'ptr') else '',
    }


def build_presentation(article):
    from botend.services.news_entity_tooltips import (
        decorate_article_blocks_with_tooltips, decorate_legacy_pairs_with_tooltips,
    )

    body = _base_body(article)
    if body['content_blocks_cn']:
        decorated = decorate_article_blocks_with_tooltips(body['content_blocks_cn'], article=article,
            blocks_en=loads_blocks(article.content_blocks), content_en=article.content or '')
        body['content_blocks_cn'] = display_article_blocks(decorated)
    elif isinstance(body['content_cn'], list):
        pairs = decorate_legacy_pairs_with_tooltips(body['content_cn'], article=article)
        body['content_cn'] = [{**pair, 'translated_html': display_image_html(pair['translated_html'])}
                              if isinstance(pair, dict) and 'translated_html' in pair else pair for pair in pairs]
    return body


def article_presentation_rows(articles):
    # 正文与成品失效在同一事务内提交。只传输本次实际使用的一种正文。
    return articles.select_related('blizzard_topic__category').only(
        'title', 'title_cn', 'url', 'author', 'source', 'category', 'publish_time',
        'blizzard_topic__category__game_version', 'blizzard_topic__category__external_id',
        'blizzard_topic__category__name', 'blizzard_topic__category__url',
    ).annotate(
        finalized_document=Case(When(PRESENTATION_READY, then=F('presentation__document')), output_field=JSONField()),
        **{f'fallback_{field}': Case(When(PRESENTATION_READY, then=Value(None)), default=F(field),
                                     output_field=TextField()) for field in _BODY_FIELDS},
    )


# 仅复用不可变的展示片段。原文、分支或地址变化即失效，限制每进程保留的数量及大小。
_cached_table_html = lru_cache(maxsize=8)(repair_wowhead_table_html)


def read_presentation(article):
    body = article.finalized_document
    if body is None:
        # 历史件和正文刚更新的文章继续可读，不进入游戏数据词表。
        for field in _BODY_FIELDS:
            setattr(article, field, getattr(article, f'fallback_{field}'))
        body = _base_body(article)
    if article.source != 'wowhead':
        return body
    for key in ('content_blocks', 'content_blocks_cn'):
        blocks = body.get(key) or []
        for index, block in enumerate(blocks):
            if not isinstance(block, dict) or block.get('type') != 'html':
                continue
            value = block.get('html')
            if isinstance(value, str):
                repair = _cached_table_html if len(value) <= 524288 else repair_wowhead_table_html
                repaired = repair(value, base_url=getattr(article, 'url', ''), branch=body.get('tooltip_branch'))
                if repaired != value:
                    if body[key] is blocks:
                        body = {**body, key: list(blocks)}
                    body[key][index] = {**block, 'html': repaired}
    return body


def materialize_presentation(article_id, *, using='default', historical=False):
    articles = WowArticle.objects.using(using)
    jobs = WowArticlePresentation.objects.using(using)
    state = jobs.defer('document')
    previous = state.filter(pk=article_id).first()
    now = timezone.now()
    if historical and (not previous or previous.due_at is None):
        if previous and previous.body_digest and not previous.failures:
            return 'unchanged'
        if previous:
            jobs.filter(pk=article_id, generation=previous.generation, due_at__isnull=True).update(due_at=now, failures=0)
        else:
            if not articles.filter(pk=article_id).exists():
                return 'missing'
            jobs.get_or_create(article_id=article_id, defaults={'due_at': now})
        previous = state.get(pk=article_id)
    if not previous or previous.due_at is None or previous.due_at > now:
        return 'deferred'

    leased = uuid.uuid4()
    owned = jobs.filter(pk=article_id, generation=leased)
    if not jobs.filter(pk=article_id, generation=previous.generation, due_at=previous.due_at).update(
        generation=leased, due_at=now + timedelta(minutes=10),
    ):
        return 'deferred'

    # 历史模式排队期间可能已有新写入。获取租约后重读正式正文。
    article = articles.select_related('blizzard_topic__category').filter(pk=article_id).first()
    if not article:
        return 'missing'
    digest = body_digest(article)
    if previous.body_digest == digest and owned.exclude(document={}).exists():
        owned.update(due_at=None, failures=0)
        return 'unchanged'
    try:
        document = build_presentation(article)
    except Exception as error:
        failures = previous.failures + 1
        due = timezone.now() + timedelta(minutes=_RETRY_MINUTES[failures - 1]) if failures <= len(_RETRY_MINUTES) else None
        owned.update(due_at=due, failures=failures)
        logger.warning('文章 %s 成品生成失败，次数 %s，异常 %s', article_id, failures, type(error).__name__)
        return 'failed'

    with transaction.atomic(using=using):
        current = articles.select_for_update().only(*_BODY_FIELDS).filter(pk=article_id).first()
        if current is None or body_digest(current) != digest:
            owned.update(due_at=timezone.now())
            return 'deferred'
        written = owned.update(body_digest=digest, document=document, due_at=None, failures=0)
    return 'published' if written else 'deferred'


def process_pending_presentations(*, limit=2):
    ids = list(WowArticlePresentation.objects.filter(due_at__lte=timezone.now())
               .order_by('due_at', 'pk').values_list('pk', flat=True)[:limit])
    return [materialize_presentation(ident) for ident in ids]


def start_article_presentation_worker(*, lifecycle=None):
    from botend.backend_lifecycle import worker_cycles

    def run():
        for _ in worker_cycles(lifecycle, interval=15, label='article-presentation'):
            close_old_connections()
            try:
                process_pending_presentations()
            except Exception as error:
                logger.error('文章成品队列维护失败，异常 %s', type(error).__name__, exc_info=True)
            finally:
                close_old_connections()

    worker = threading.Thread(target=run, name='article-presentation', daemon=True)
    worker.start()
    return worker

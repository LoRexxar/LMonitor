import json
import re
import time
import html
from copy import copy
from datetime import timedelta
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Substr
from django.utils import timezone

from botend.services.wowhead_source import check_blocks
from botend.controller.BaseScan import BaseScan
from botend.models import WowArticle
from botend.services.article_content_service import article_blocks_match_reference, blocks_to_plain_text, dumps_blocks, extract_structured_article, loads_blocks, plain_text_to_blocks
from botend.services.article_image_service import upload_article_images_in_blocks
from botend.services.article_translation_service import _rich_translation_gaps, _title_needs_retranslation, build_translation_service
from utils.log import logger


_GAP_CURSOR = 'article-rich-gap:'
_GAP_ARTICLES_PER_PASS = 2
_BLIZZARD_FORUM_URL_RE = re.compile(r'^https?://([a-z0-9-]+\.)*forums\.blizzard\.com([:/]|$)', re.IGNORECASE)
_CANDIDATE_BATCH_LIMIT = 15


class PortalArticleTranslateMonitor(BaseScan):
    requires_browser = False

    def __init__(self, req, task):
        super().__init__(req, task)
        self.task = task
        self.translation_service = build_translation_service()

    @staticmethod
    def _article_filters():
        source_query = Q(
            source__in=['blizzard_tracker', 'wowhead', 'icy_veins'],
            category__in=['bluepost', 'news'],
            is_active__in=[True],
            url__isnull=False,
        ) & ~Q(url='')
        missing = (
            Q(content__isnull=True) | Q(content='') |
            Q(title_cn__isnull=True) | Q(title_cn='') |
            Q(content_cn__isnull=True) | Q(content_cn='')
        )
        return source_query, missing

    def _select_pending_articles(self):
        source_query, missing = self._article_filters()

        # Filter before LIMIT so rejected newest articles do not monopolize
        # every run. Persist the bounded cooldown across backend restarts.
        # 避免在 MySQL 中对 LONGTEXT/URL 执行 REGEXP 扫全表，先沿 article_active_time_id 索引
        # 流式扫描轻量标量字段并在 Python 中判定论坛链接与空白正文，最多回表 15 条完整记录。
        now = timezone.now()
        has_content = Q(content__isnull=False) & ~Q(content='')
        retry_due = Q(content_fetch_retry_at__isnull=True) | Q(content_fetch_retry_at__lte=now)
        candidate_ids = []
        candidate_stream = (
            WowArticle.objects.filter(source_query & missing & (has_content | retry_due))
            .annotate(content_head=Substr('content', 1, 64))
            .order_by('-publish_time', '-pk')
            .values('id', 'source', 'category', 'blizzard_topic_id', 'url', 'content_head')
            .iterator(chunk_size=64)
        )
        for row in candidate_stream:
            is_forum = row['source'] == 'blizzard_tracker' and (
                row['category'] == 'bluepost'
                or row['blizzard_topic_id'] is not None
                or bool(_BLIZZARD_FORUM_URL_RE.match(row['url'] or ''))
            )
            if is_forum:
                head = row['content_head'] or ''
                if not head.strip():
                    if len(head) < 64:
                        continue
                    full_content = WowArticle.objects.filter(pk=row['id']).values_list('content', flat=True).first() or ''
                    if not full_content.strip():
                        continue
            candidate_ids.append(row['id'])
            if len(candidate_ids) >= _CANDIDATE_BATCH_LIMIT:
                break
        if not candidate_ids:
            return []
        by_id = WowArticle.objects.in_bulk(candidate_ids)
        return [by_id[pk] for pk in candidate_ids if pk in by_id]

    def scan(self, url):
        source_query, missing = self._article_filters()
        articles = self._select_pending_articles()

        fetched_count = 0
        translated_count = 0
        for article in articles:
            try:
                if not article.content:
                    blocks = self._fetch_content_blocks(
                        article.url,
                        article.source,
                        reference_text=article.content or article.description or "",
                        reference_title=article.title or "",
                    )
                    changed_source = False
                    if blocks and article.source == "wowhead":
                        old_blocks = loads_blocks(article.content_blocks)
                        changed_source = blocks != old_blocks
                        try:
                            check_blocks(blocks, old_blocks, fetching=True)
                            if changed_source and (article.content_cn or article.content_blocks_cn):
                                if not self._translate(article, replacement=blocks):
                                    raise ValueError("新译文未完成或原文已变化")
                                fetched_count += 1
                                translated_count += 1
                                continue
                        except Exception as exc:
                            logger.warning(f"[PortalArticleTranslateMonitor] 补抓保留原值 #{article.pk}: {exc}")
                            blocks = []
                    content = blocks_to_plain_text(blocks)
                    if not content:
                        # _fetch_content_blocks already tries structured and
                        # plaintext extraction on the same response. Repeating
                        # it cannot turn rejected content into a trusted body.
                        pending = WowArticle.objects.filter(pk=article.pk, url=article.url)
                        if article.source == "wowhead":
                            pending = pending.filter(content=article.content, content_blocks=article.content_blocks,
                                                     content_cn=article.content_cn, content_blocks_cn=article.content_blocks_cn,
                                                     content_fetch_retry_at=article.content_fetch_retry_at)
                        pending.update(
                            content_fetch_retry_at=timezone.now() + timedelta(hours=1),
                        )
                        continue
                    if content:
                        article.content = content
                        article.content_fetch_retry_at = None
                        update_fields = ["content", "content_fetch_retry_at"]
                        if changed_source or not (article.content_blocks or "").strip():
                            article.content_blocks = dumps_blocks(blocks)
                            update_fields.append("content_blocks")
                        article.save(update_fields=update_fields)
                        fetched_count += 1
                        logger.info(f"[PortalArticleTranslateMonitor] fetched content: {article.title[:50]}")

                had_content_cn = bool((article.content_cn or "").strip())
                did_translate = self._translate(article)
                if did_translate and not had_content_cn and (article.content_cn or "").strip():
                    translated_count += 1
                    logger.info(f"[PortalArticleTranslateMonitor] translated: {article.title[:50]}")

                time.sleep(0.2)
            except Exception as e:
                logger.error(f"[PortalArticleTranslateMonitor] error processing {article.url}: {str(e)}")
                continue

        repaired_count = self._repair_recent(source_query & ~missing)
        logger.info(f"[PortalArticleTranslateMonitor] fetched {fetched_count}, translated {translated_count}, repaired {repaired_count}")
        return True

    def _repair_recent(self, query):
        task = getattr(self, 'task', None)
        if not task or not task.pk:
            return 0
        flag = task.flag or ''
        suffix = flag.removeprefix(_GAP_CURSOR)
        cursor_text, _, retry_text = suffix.partition(':')
        retry_ids = retry_text.split(',') if retry_text else []
        if flag and (flag == suffix or not cursor_text.isdecimal()
                     or any(not value.isdecimal() for value in retry_ids)):
            return 0
        cursor = int(cursor_text or '0')
        initial = cursor
        recent = WowArticle.objects.filter(query, publish_time__gte=timezone.now() - timedelta(days=10)).exclude(
            content_blocks_cn__isnull=True,
        ).exclude(content_blocks_cn='')
        inspected = recent.filter(pk__gt=cursor).order_by('pk')[:24]
        attempted = repaired = 0
        retry_next = []
        for article in inspected:
            changed, pending = self._attempt_rich_repair(article)
            repaired += changed
            cursor = article.pk
            attempted += bool(changed or pending)
            if pending:
                retry_next.append(str(article.pk))
            if attempted >= _GAP_ARTICLES_PER_PASS:
                break
        # 每轮先保留新文名额；本轮未排到的旧文原样保留，重试中取得进展但仍有缺口的继续下一轮补齐，
        # 重试无进展的文章不再无限循环。
        if retry_ids:
            selected_retries = retry_ids[:_GAP_ARTICLES_PER_PASS]
            deferred_retries = retry_ids[_GAP_ARTICLES_PER_PASS:]
            for article in recent.filter(pk__in=selected_retries).order_by('pk'):
                changed, still_pending = self._attempt_rich_repair(article)
                repaired += changed
                if changed and still_pending:
                    retry_next.append(str(article.pk))
            retry_next.extend(deferred_retries)
        retry_next = list(dict.fromkeys(retry_next))
        if cursor > initial or retry_ids or retry_next:
            task.flag = f'{_GAP_CURSOR}{cursor}:{",".join(retry_next)}'
            task.save(update_fields=['flag'])
        return repaired

    def _attempt_rich_repair(self, article):
        diagnostics = {}
        try:
            changed = self._translate(article, repair_diagnostics=diagnostics)
        except Exception as exc:
            logger.warning('[PortalArticleTranslateMonitor] rich repair interrupted for article_id=%s: %s',
                           article.pk, type(exc).__name__)
            return False, True
        gaps = diagnostics.get('gaps', 0)
        fixed = diagnostics.get('reused', 0) + diagnostics.get('translated', 0) if changed else 0
        return changed, gaps > fixed

    def _translate(self, article, *, repair_diagnostics=None, replacement=None):
        translate = self.translation_service.translate_article_fields
        if replacement is None and repair_diagnostics is None and article.source != 'blizzard_tracker':
            return translate(article, logger_prefix='PortalArticleTranslateMonitor')

        translated = ('title_cn', 'content_cn', 'content_blocks_cn')
        fields = ('source', 'url', 'category', 'is_active', 'blizzard_topic_id', 'title',
                  'description', 'content', 'content_blocks', *translated)
        if replacement is not None:
            fields += ('content_fetch_retry_at',)
            translated += ('content', 'content_blocks', 'content_fetch_retry_at')
        before = {f: getattr(article, f) for f in fields}
        # The service saves title and body separately. Buffer both while the
        # engine runs, retaining the model's forum context for the glossary.
        draft = copy(article)
        draft.save = lambda **kwargs: None
        if replacement is not None:
            draft.content = blocks_to_plain_text(replacement)
            draft.content_blocks = dumps_blocks(replacement)
            draft.content_fetch_retry_at = None
            draft.content_cn = draft.content_blocks_cn = ""
        if repair_diagnostics is not None:
            blocks = self.translation_service.repair_missing_blocks(draft, diagnostics=repair_diagnostics)
            if blocks:
                if draft.source == "wowhead":
                    check_blocks(blocks, loads_blocks(draft.content_blocks))
                draft.content_blocks_cn = dumps_blocks(blocks)
            bluepost = draft.source == 'blizzard_tracker'
            if _title_needs_retranslation(draft.title or '', draft.title_cn or '', bluepost=bluepost):
                if self.translation_service.available():
                    title_cn = self.translation_service.translate_title(
                        draft.title,
                        glossary=self.translation_service._glossary_for_article(draft),
                        bluepost=bluepost,
                    )
                    if title_cn:
                        draft.title_cn = title_cn
            if not blocks and draft.title_cn == before['title_cn']:
                return False
        elif not translate(draft, logger_prefix='PortalArticleTranslateMonitor'):
            return False
        if replacement is not None:
            localized = loads_blocks(draft.content_blocks_cn)
            localized_text = blocks_to_plain_text(localized).strip()
            if (not (draft.content_cn or "").strip() or len(localized) != len(replacement)
                    or not localized_text or localized_text == draft.content.strip()
                    or any(_rich_translation_gaps(replacement, localized))
                    or any(dst.get("type") != src.get("type") or dst.get("original_html") != src.get("html")
                           for src, dst in zip(replacement, localized))):
                return False
            check_blocks(localized, replacement)
        changes = {f: getattr(draft, f) for f in translated if getattr(draft, f) != before[f]}
        if not changes:
            return False
        with transaction.atomic():
            current = WowArticle.objects.select_for_update().filter(pk=article.pk).values(*fields).first()
            # Compare exact text in Python, not under the database collation.
            if current != before:
                return False
            for field, value in changes.items():
                setattr(article, field, value)
            article.save(update_fields=list(changes))
        return True

    def _fetch_content(self, url, source, reference_text="", reference_title=""):
        blocks = self._fetch_content_blocks(url, source, reference_text=reference_text, reference_title=reference_title)
        if blocks:
            return blocks_to_plain_text(blocks)
        return None

    def _fetch_content_blocks(self, url, source, reference_text="", reference_title=""):
        try:
            html_text = self._fetch_html(url, source)
            if not html_text:
                return []

            blocks = extract_structured_article(html_text, base_url=url, source=source, req=self.req,
                                                **({"archive_source": True} if source == "wowhead" else {}))
            if source == "wowhead":
                check_blocks(blocks, fetching=True)
            if blocks:
                uploaded = upload_article_images_in_blocks(
                    blocks,
                    req=self.req,
                    article_url=url,
                    source=source,
                )
                if source == "wowhead":
                    check_blocks(uploaded or blocks, blocks)
                blocks = uploaded or blocks
                if article_blocks_match_reference(blocks, reference_text=reference_text, reference_title=reference_title):
                    return blocks
                logger.warning(f"[PortalArticleTranslateMonitor] skip unsafe content blocks: {url}")
                return []

            soup = BeautifulSoup(html_text, 'html.parser')

            if source == 'icy_veins':
                return []

            for tag in soup(['script', 'style', 'nav', 'header', 'footer', 'aside', 'iframe']):
                tag.decompose()

            content = None
            if source == 'blizzard_tracker':
                content = self._extract_blizzard_content(soup)
            else:
                content = self._extract_generic_content(soup)

            if content:
                content = self._clean_content(content)
            fallback_blocks = plain_text_to_blocks(content or "")
            if fallback_blocks and article_blocks_match_reference(fallback_blocks, reference_text=reference_text, reference_title=reference_title):
                return fallback_blocks
            if fallback_blocks:
                logger.warning(f"[PortalArticleTranslateMonitor] skip unsafe fallback content: {url}")
            return []
        except Exception as e:
            logger.error(f"[PortalArticleTranslateMonitor] fetch error: {str(e)}")
            return []

    def _fetch_html(self, url, source):
        """
        优先使用 LReq（可选 Chrome/代理/重试），避免 requests 直接拉取在某些站点被拦截/拿到不完整 HTML。
        """
        url = (url or '').strip()
        if not url:
            return None
        if source == 'icy_veins':
            from botend.services.icy_veins_news import fetch_html, news_url
            if not news_url(url):
                return None
            return fetch_html(self.req, url, lambda text: extract_structured_article(text, base_url=url, source=source))
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122 Safari/537.36'
        }
        # Wowhead 原始 HTML 包含权威的 WH.markup.printHtml 与 Gatherer 数据，
        # 优先走 requests/LReq，避免 Chrome 返回未渲染完成的骨架壳导致丢失格式和图片。
        if source == 'wowhead':
            for fetcher in (
                lambda: self.req.getResponse(url, '', headers=headers) if self.req and hasattr(self.req, 'getResponse') else None,
                lambda: requests.get(url, headers=headers, timeout=30),
            ):
                try:
                    resp = fetcher()
                    if resp and getattr(resp, 'status_code', 0) == 200:
                        t = (getattr(resp, 'text', '') or '').strip()
                        if t and ('WH.markup.printHtml' in t or 'news-post-content' in t or 'id="news-post"' in t or 'id="blog-post"' in t):
                            return t
                except (requests.RequestException, ValueError, RuntimeError):
                    pass

        try:
            if source == 'wowhead' and self.req and getattr(self.req, 'is_chrome', False):
                driver = None
                try:
                    driver = self.req.get(url, 'RespByChrome', 0, '', is_origin=1)
                except (RuntimeError, ValueError, OSError):
                    driver = None
                if driver and hasattr(driver, 'html'):
                    t = (getattr(driver, 'html', '') or '').strip()
                    if t:
                        return t
        except (RuntimeError, ValueError, OSError):
            pass

        # 通用：走 LReq 的 Response（含重试/代理等）
        try:
            if self.req and hasattr(self.req, 'getResponse'):
                resp = self.req.getResponse(url, '', headers=headers)
                if resp and getattr(resp, 'status_code', 0) == 200:
                    t = (getattr(resp, 'text', '') or '').strip()
                    if t:
                        return t
        except Exception:
            pass

        # 兜底：requests 直接抓
        try:
            resp = requests.get(url, headers=headers, timeout=30)
            if resp.status_code != 200:
                return None
            return (resp.text or '').strip() or None
        except Exception:
            return None

    def _extract_blizzard_content(self, soup):
        selectors = [
            '.topic-body .post-content',
            '.TopicPost-bodyContent',
            '.post-content',
            'article .content',
            '.topic-content',
        ]
        for selector in selectors:
            el = soup.select_one(selector)
            if el:
                return el.get_text(separator='\n', strip=True)

        main = soup.find('main') or soup.find('article')
        if main:
            return main.get_text(separator='\n', strip=True)
        return None

    def _extract_wowhead_content(self, soup):
        # 1) 优先尝试 JSON-LD 中的 articleBody（通常最干净）
        try:
            for sc in soup.find_all('script', attrs={'type': 'application/ld+json'}):
                raw = (sc.string or sc.get_text() or '').strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except Exception:
                    continue
                candidates = []
                if isinstance(obj, dict):
                    candidates.append(obj)
                elif isinstance(obj, list):
                    candidates.extend([x for x in obj if isinstance(x, dict)])
                for it in candidates:
                    body = (it.get('articleBody') or it.get('text') or '').strip()
                    if body and len(body) > 200:
                        return body
        except Exception:
            pass

        selectors = [
            # Wowhead 文章正文常见容器
            '#blog-post .text',
            '#news-post .text',
            '.news-post .text',
            '.blog-post .text',
            '.article-content',
            '.post-content',
            '.news-post-content',
            '.news-post-text',
            '.content-body',
            # 兜底：页面上可能存在多个 .text，放最后再尝试
            '.text',
            '.blog-content',
            'article .content',
            '.news-content',
        ]
        for selector in selectors:
            el = soup.select_one(selector)
            if el:
                return el.get_text(separator='\n', strip=True)

        main = soup.find('main') or soup.find('article')
        if main:
            return main.get_text(separator='\n', strip=True)
        return None

    def _extract_generic_content(self, soup):
        main = soup.find('main') or soup.find('article') or soup.find('div', class_='content')
        if main:
            return main.get_text(separator='\n', strip=True)
        return soup.get_text(separator='\n', strip=True)[:5000]

    def _clean_content(self, text):
        if not text:
            return None
        text = re.sub(r'\n{3,}', '\n\n', text)
        text = re.sub(r' {2,}', ' ', text)
        lines = [line.strip() for line in text.split('\n')]
        lines = [line for line in lines if line]
        return '\n'.join(lines)

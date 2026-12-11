import hashlib
import html
import json
import re
import time
import email.utils
import datetime
from copy import copy
from urllib.parse import urljoin, urlparse

from botend.controller.BaseScan import BaseScan
from botend.models import TargetAuth, WowArticle, MonitorTask, MonitorTaskLeaseLost
from botend.plugin_sync import BLIZZARD_BLUEPOST_TASK
from botend.alerting import upsert_system_alert
from botend.services.article_image_service import upload_article_images_in_blocks
from django.utils import timezone
from django.db import transaction
from utils.log import logger
from botend.services.article_content_service import blocks_to_plain_text, dumps_blocks, extract_structured_article, loads_blocks, plain_text_to_blocks
from botend.services.article_translation_service import build_translation_service
from botend.services.blizzard_forum import (FORUM_URLS, ForumMetadataCollector, forum_post_identity,
                                           tracker_feed_items, validate_metadata_lease)
from botend.services.blizzard_official_article import official_news_id, official_news_link
from botend.services.blizzard_official_transport import fetch_official_blocks


def _hash_url(url):
    u = (url or '').strip()
    if not u:
        return None
    return hashlib.sha256(u.encode('utf-8')).hexdigest()


class PortalPostMonitor(BaseScan):
    def __init__(self, req, task):
        super().__init__(req, task)
        self.task = task
        self.translation_service = build_translation_service()
        self._translate_budget = 3
        self._official_budget = 3

    @staticmethod
    def _normalize_nga_url(url):
        url = str(url or '').strip()
        if url.startswith('https://nga.178.com/'):
            return 'https://bbs.nga.cn/' + url[len('https://nga.178.com/'):]
        return urljoin('https://bbs.nga.cn/', url)

    def scan(self, url):
        if getattr(self.task, 'name', '') == BLIZZARD_BLUEPOST_TASK:
            return self.update_blueposts()
        self.update_exwind_latest()
        self.update_blizzard_cn_news()
        self.update_nga_hot()
        try:
            from botend.services.icy_veins_news import update_news
            update_news(self)
        except MonitorTaskLeaseLost:
            raise
        except Exception as exc:
            self.last_error_detail = str(exc)
            logger.warning('[PortalPostMonitor] Icy Veins 新闻更新失败：{}'.format(exc))
            return False
        return True

    def _upsert_article(self, *, title, url, source, category, author=None, description=None, publish_time=None, reply_count=None, body_blocks=None, exwind_before=None):
        url = (url or '').strip()
        if not url:
            return
        if source == 'exwind':
            return self._upsert_exwind_article(title, url, publish_time, body_blocks, exwind_before)
        url_hash = _hash_url(url)
        existing = WowArticle.objects.filter(url_hash=url_hash).only("id", "publish_time").first()
        try:
            reply_count_i = int(reply_count) if reply_count is not None else None
        except Exception:
            reply_count_i = None
        defaults = {
            'title': (title or '').strip() or None,
            'url': url,
            'author': (author or '').strip() or None,
            'description': (description or '').strip() or None,
            'reply_count': reply_count_i if reply_count_i is not None else 0,
            'source': source,
            'category': category,
            'url_hash': url_hash,
            'is_active': True,
        }
        if existing is None:
            defaults['publish_time'] = publish_time or timezone.now()
        else:
            if (source != "nga") and publish_time and not getattr(existing, "publish_time", None):
                defaults['publish_time'] = publish_time
        obj, _ = WowArticle.objects.update_or_create(url_hash=url_hash, defaults=defaults)
        return obj

    def _fetch_nga_main_post(self, url):
        """
        抓取可确认的 NGA 主楼，保存完整 HTML 结构供站内阅读。
        不将回复作为主楼，不再将原始事实截成 1800 字预览。
        """
        url = (url or '').strip()
        if not url:
            return ""
        cookies = ''
        try:
            domain = urlparse(url).netloc
            auth = TargetAuth.objects.filter(domain=domain).first()
            if auth and auth.cookie:
                cookies = auth.cookie
        except Exception:
            cookies = ''
        headers = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://bbs.nga.cn/'}
        html_text = ''
        try:
            resp = self.req.get(url, 'Response', 0, cookies, headers=headers)
            if resp and getattr(resp, 'status_code', 0) == 200:
                html_text = (resp.text or '')
        except Exception:
            html_text = ''
        if not html_text:
            return ""
        try:
            from bs4 import BeautifulSoup
        except Exception:
            return ""
        try:
            soup = BeautifulSoup(html_text, 'html.parser')
            # Only floor zero is a confirmed main post. A reply is not a fallback.
            el = soup.find(id='postcontent0')
            if not el:
                return ""
            for tag in el(['script', 'style']):
                tag.decompose()
            return el.decode_contents().strip()
        except Exception:
            return ""

    def _forum_metadata_collector(self):
        if not hasattr(self, '_forum_collector'):
            task = self.task
            owner = getattr(task, '_monitor_task_lease_owner', None) if isinstance(task, MonitorTask) else None
            guard = (lambda: validate_metadata_lease(task.pk, owner)) if isinstance(owner, str) and owner else None
            on_rate_limit = self._defer_bluepost_forum if getattr(task, 'name', None) == BLIZZARD_BLUEPOST_TASK else None
            self._forum_collector = ForumMetadataCollector(self.req, write_guard=guard, on_rate_limit=on_rate_limit)
        return self._forum_collector

    def ensure_article_channel(self, article, force=False):
        """Metadata only: no translation, body extraction, or image upload."""
        return self._forum_metadata_collector().ensure(article, force=force)

    def _blizzard_detail_html(self, url):
        return self._forum_metadata_collector().html_for_url(url)

    def update_blueposts(self):
        failed = [forum for forum in FORUM_URLS if not self._update_bluepost_feed(forum)]
        if failed:
            self.last_error_detail = '暴雪蓝贴抓取失败：' + '、'.join(urlparse(forum).hostname for forum in failed)
        return not failed

    def _bluepost_state(self):
        try:
            state = json.loads(getattr(self.task, 'flag', None) or '{}')
        except (TypeError, ValueError):
            state = {}
        if not isinstance(state, dict):
            state = {}
        if not isinstance(state.get('retry_after'), dict):
            state['retry_after'] = {}
        return state

    def _defer_bluepost_forum(self, forum_url, response):
        # The shared scheduler still runs for the other region during this hold.
        if getattr(self.task, 'name', None) != BLIZZARD_BLUEPOST_TASK:
            return
        header = getattr(response, 'headers', {}).get('Retry-After', '').strip()
        now = timezone.now()
        try:
            if header.isascii() and header.isdecimal():
                retry_at = now + datetime.timedelta(seconds=int(header))
            else:
                retry_at = email.utils.parsedate_to_datetime(header)
                if not retry_at.tzinfo:
                    retry_at = retry_at.replace(tzinfo=datetime.timezone.utc)
        except (TypeError, ValueError, OverflowError):
            return  # Follow the ordinary scheduler in the absence of a usable hint.
        if retry_at <= now:
            return
        state = self._bluepost_state()
        state['retry_after'][forum_url] = retry_at.timestamp()
        self.task.flag = json.dumps(state, separators=(',', ':'))
        if getattr(self.task, '_monitor_task_lease_owner', None):
            self.task.save(update_fields=['flag'])
        logger.info('[PortalPostMonitor] 蓝贴分区 {} 延后至 {}', forum_url, retry_at.isoformat())

    def _update_bluepost_feed(self, forum_url):
        retry_at = self._bluepost_state()['retry_after'].get(forum_url)
        if isinstance(retry_at, (int, float)) and retry_at > timezone.now().timestamp():
            return True
        self._translate_budget = 3
        self._official_budget = 3  # attempts, not successes; do not exhaust the feed on failures
        if hasattr(self, '_forum_collector'):
            del self._forum_collector
        self._forum_metadata_collector().check_lease()
        try:
            feed_url = forum_url + '/g/blizzard-tracker/posts.rss'
            resp = self.req.get(feed_url, 'Response', 0, '', headers={'User-Agent': 'Mozilla/5.0'})
            if getattr(resp, 'status_code', 0) == 429:
                self._defer_bluepost_forum(forum_url, resp)
            if not resp or resp.status_code != 200:
                self.last_error_detail = '暴雪蓝贴 RSS 未返回有效响应'
                return False
            seen = set()
            for _, identity, metadata, dt in tracker_feed_items(resp.text, forum_url):
                if identity in seen:
                    continue
                seen.add(identity)
                # RSS owns metadata, not the last verified body's description.
                with transaction.atomic():
                    self._forum_metadata_collector().check_lease()
                    obj, created = self._upsert_bluepost(identity, metadata, dt)
                    if not created:
                        metadata.pop('url')
                        if dt and obj.publish_time is None:
                            metadata['publish_time'] = dt
                        changed = [field for field, value in metadata.items() if getattr(obj, field) != value]
                        if changed:
                            for field in changed:
                                setattr(obj, field, metadata[field])
                            obj.save(update_fields=changed)
                # Board classification has no translation quota and also repairs complete articles.
                if obj:
                    self.ensure_article_channel(obj)
                if forum_url in self._forum_metadata_collector().rate_limited_forums:
                    return False
                # 1) 仅采集链接指定的楼层（不一定是主楼）
                # 2) 标题/内容分段走 GLM 翻译（title_cn/content_cn）
                if obj:
                    allow_translate = self._translate_budget > 0
                    did = self._ensure_article_filled_and_translated(
                        obj, source='blizzard_tracker', allow_translate=allow_translate, fill_body=True,
                    )
                    if did and allow_translate and (obj.content or '').strip():
                        self._translate_budget -= 1
                if forum_url in self._forum_metadata_collector().rate_limited_forums:
                    return False
                if len(seen) >= 20:
                    break
            return True
        except MonitorTaskLeaseLost:
            raise
        except Exception as e:
            logger.error(f"[PortalPostMonitor] blueposts error: {str(e)}")
            self.last_error_detail = str(e)
            return False

    @staticmethod
    def _upsert_bluepost(identity, metadata, publish_time):
        forum_url, topic, post = identity
        canonical = f'{forum_url}/t/{topic}/{post}'
        rows = WowArticle.objects.select_for_update()
        exact = rows.filter(url_hash__in={_hash_url(metadata['url']), _hash_url(canonical)}).order_by('pk').first()
        if exact:
            return exact, False
        # Reuse legacy slug URLs so edits to a topic title do not fork the site article.
        legacy = rows.filter(source='blizzard_tracker',
                             url__regex=rf'^{re.escape(forum_url)}/t/([^/]+/)?{topic}/{post}/?$').order_by('pk').first()
        if legacy:
            return legacy, False
        return rows.get_or_create(url_hash=_hash_url(canonical),
                                  defaults={**metadata, 'publish_time': publish_time or timezone.now()})

    def _ensure_article_filled_and_translated(self, article: WowArticle, source: str, *,
                                               allow_translate: bool = True, fill_body: bool = False) -> bool:
        """Stage body and translations outside locks; publish only to the unchanged post."""
        if source != 'blizzard_tracker':
            return allow_translate and self.translation_service.translate_article_fields(
                article, logger_prefix='PortalPostMonitor',
            )
        if article.source != source or not article.is_active:
            return False
        collector = self._forum_metadata_collector()
        fields = ('source', 'category', 'is_active', 'url', 'blizzard_topic_id', 'title', 'title_cn', 'description',
                  'content', 'content_blocks', 'content_cn', 'content_blocks_cn', 'content_fetch_retry_at')
        before = {f: getattr(article, f) for f in fields}
        # The translation service saves fields separately. Buffer its mutations so loss
        # during translation (or an editor publishing during HTTP) can't partially write.
        draft = copy(article)  # retain the forum board context used by the glossary
        draft.save = lambda **kwargs: None
        try:
            old_blocks = loads_blocks(article.content_blocks)
            full = old_blocks and official_news_id(old_blocks[0].get('official_article_url'))
            stored_link = '' if full else official_news_link(old_blocks)
            if stored_link is None:  # conflicting/unsafe stored evidence is not an ordinary post
                return False
            content = (article.content or '').strip()
            needs_body = not full and (stored_link or (not old_blocks and (
                len(content) < 200 if allow_translate else not content
            )) or (allow_translate and 0 < len(content) < 200))
            if not allow_translate and (not needs_body or (not fill_body and self._official_budget <= 0)):
                return False
            if needs_body:
                retry_at = article.content_fetch_retry_at
                if retry_at and retry_at > timezone.now():
                    return False  # failed new posts can have no stored CTA (or body) yet
                if stored_link and self._official_budget <= 0:
                    return False
                forum = self._exact_blizzard_post_blocks(article.url)
                link = official_news_link(forum)
                if link is None or (not allow_translate and not fill_body and not link):
                    return False
                if stored_link and official_news_id(link) != official_news_id(stored_link):
                    return False  # cached blocks are only a hint, never an outbound URL
                if link:
                    if self._official_budget <= 0:
                        return False
                    self._official_budget -= 1
                    try:
                        blocks = fetch_official_blocks(self.req, link, check=collector.check_lease)
                    except MonitorTaskLeaseLost:
                        raise
                    except Exception:
                        self._publish_tracker_changes(article, collector, before, {
                            'content_fetch_retry_at': timezone.now() + datetime.timedelta(hours=1),
                        })
                        raise
                    draft.content_fetch_retry_at = None
                else:
                    blocks = self._upload_forum_blocks(forum, article.url)
                body = blocks_to_plain_text(blocks)
                if not blocks or (not body and not any('blizzard-video-link' in block.get('html', '') for block in blocks)):
                    return False
                draft.content_fetch_retry_at = None
                draft.description = body[:1200]
                if (article.content, old_blocks) != (body, blocks):
                    draft.content, draft.content_blocks = body, dumps_blocks(blocks)
                    draft.content_cn = draft.content_blocks_cn = ''

            collector.check_lease()
            if allow_translate and (draft.content or '').strip():
                self.translation_service.translate_article_fields(draft, logger_prefix='PortalPostMonitor')
            changes = {f: getattr(draft, f) for f in fields if before[f] != getattr(draft, f)}
            return self._publish_tracker_changes(article, collector, before, changes)
        except MonitorTaskLeaseLost:
            raise
        except Exception as exc:
            collector.check_lease()
            logger.warning('[PortalPostMonitor] body unavailable article_id={} ({})'.format(article.pk, type(exc).__name__))
            return False

    @staticmethod
    def _publish_tracker_changes(article, collector, before, changes):
        # Both successful publication and failure cooldown use the same lease,
        # post snapshot and original retry clock. Neither can undo newer work.
        with transaction.atomic():
            if collector.write_guard:
                collector.write_guard()
            if not changes:
                return False
            current = WowArticle.objects.select_for_update().filter(pk=article.pk).values(*before).first()
            if current != before:
                return False
            for field, value in changes.items():
                setattr(article, field, value)
            article.save(update_fields=list(changes))
        return True

    def _fetch_blizzard_tracker_body(self, url: str) -> str:
        return blocks_to_plain_text(self._fetch_blizzard_tracker_blocks(url))

    def _fetch_blizzard_tracker_blocks(self, url: str):
        return self._upload_forum_blocks(self._exact_blizzard_post_blocks(url), url)

    def _upload_forum_blocks(self, blocks, url):
        if not blocks:
            return []
        return upload_article_images_in_blocks(blocks, req=self.req, article_url=url, source='blizzard_tracker')

    def _exact_blizzard_post_blocks(self, url):
        from botend.services.blizzard_post_body import extract_post_blocks

        url = (url or "").strip()
        if not url:
            return []
        html_text = ""
        try:
            html_text = self._blizzard_detail_html(url)
        except MonitorTaskLeaseLost:
            raise
        except Exception:
            html_text = ""
        if not html_text:
            return []
        return extract_post_blocks(html_text, url)

    @staticmethod
    def _parse_exwind_datetime(value):
        value = re.sub(r'\s+', ' ', str(value or '')).strip()
        if 'T' in value:
            from django.utils.dateparse import parse_datetime
            try:
                parsed = parse_datetime(value)
            except ValueError:
                return None
            if parsed is not None:
                return timezone.make_aware(parsed) if timezone.is_naive(parsed) else parsed
        match = re.search(
            r'([0-9]{4}-[0-9]{2}-[0-9]{2})\s+([0-9]{2}:[0-9]{2})(?::([0-9]{2}))?',
            value,
        )
        if not match:
            return None
        try:
            raw = f"{match.group(1)} {match.group(2)}:{match.group(3) or '00'}"
            parsed = datetime.datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
            return timezone.make_aware(parsed, timezone.get_current_timezone())
        except (TypeError, ValueError):
            return None

    @classmethod
    def _parse_exwind_latest(cls, html_text):
        """解析 Exwind 首页文章卡片，同时兼容旧版纯链接结构。"""
        base_url = 'https://exwind.net/'
        seen = set()
        items = []

        try:
            from bs4 import BeautifulSoup
            from botend.services.exwind_article_body import exwind_post_key

            soup = BeautifulSoup(html_text or '', 'html.parser')
            for anchor in soup.select('a[href]'):
                href = str(anchor.get('href') or '').strip()
                try:
                    absolute_url = urljoin(base_url, href)
                except ValueError:
                    continue
                key = exwind_post_key(absolute_url)
                if not key or key in seen:
                    continue

                title_node = anchor.select_one(
                    '.lq-line__title, [data-title], .post-title, .entry-title, '
                    '.font-bold.text-lg, h1, h2, h3, h4'
                )
                title = title_node.get_text(' ', strip=True) if title_node else ''
                if not title:
                    title = str(anchor.get('title') or anchor.get('aria-label') or '').strip()
                if not title:
                    title = anchor.get_text(' ', strip=True)
                    title = re.sub(r'\s*阅读全文\s*(?:→|›|»)?\s*$', '', title).strip()
                if not title or title in {'阅读全文', '返回列表'}:
                    continue

                publish_time = None
                for time_node in anchor.select('time, [datetime], [data-time], .text-xs'):
                    candidate = (
                        time_node.get('datetime')
                        or time_node.get('data-time')
                        or time_node.get_text(' ', strip=True)
                    )
                    publish_time = cls._parse_exwind_datetime(candidate)
                    if publish_time:
                        break

                seen.add(key)
                items.append({
                    'title': html.unescape(title).strip(),
                    'url': absolute_url,
                    'publish_time': publish_time,
                })
                if len(items) >= 40:
                    break
        except Exception:
            pass

        return items

    _EXWIND_BODY_FIELDS = ('content', 'content_blocks', 'content_cn', 'content_blocks_cn')

    def _exwind_matches(self, urls, *, lock=False):
        qs = WowArticle.objects.filter(url_hash__in=[_hash_url(u) for u in urls]).order_by('pk')
        return list((qs.select_for_update() if lock else qs)[:2])

    def _upsert_exwind_article(self, title, url, dt, blocks, before):
        from botend.services.exwind_article_body import exwind_post_urls
        urls = exwind_post_urls(url)
        if not urls:
            return
        body = blocks_to_plain_text(blocks)
        with transaction.atomic():
            matches = self._exwind_matches(urls, lock=True)
            if len(matches) > 1 or (matches and (matches[0].source != 'exwind' or matches[0].url not in urls)):
                logger.warning('[Exwind] ambiguous stored post: %s', url)
                return
            if matches:
                obj, created = matches[0], False
            elif before is not None:
                return  # Do not recreate an article removed during the request.
            else:
                obj, created = WowArticle.objects.select_for_update().get_or_create(
                    url_hash=_hash_url(urls[0]), defaults=dict(url=urls[0], title=title, source='exwind',
                                                              category='news', publish_time=dt))
                if obj.source != 'exwind' or obj.url != urls[0]:
                    return
            values = dict(title=title, is_active=True, category='news', source='exwind')
            if obj.publish_time is None and dt:
                values['publish_time'] = dt
            # Compare under the row lock, including a lost insert race. Never attach
            # an image-only fragment over a legacy description used by the reader.
            if blocks and (body or not obj.description):
                unchanged = created if before is None else (
                    before.pk == obj.pk and not created and before.description == obj.description
                    and all(getattr(before, f) == getattr(obj, f) for f in self._EXWIND_BODY_FIELDS))
                if unchanged:
                    values.update(content=body, content_blocks=dumps_blocks(blocks))
                    if not obj.description and body:
                        values['description'] = body[:240]
            changed = [field for field, value in values.items() if getattr(obj, field) != value]
            if changed:
                for field in changed:
                    setattr(obj, field, values[field])
                obj.save(update_fields=changed)
            return obj

    def update_exwind_latest(self):
        from botend.services.exwind_article_body import exwind_article_blocks, exwind_post_urls

        try:
            html_text = self._get_exwind_html('https://exwind.net/zhCN/')
            items = self._parse_exwind_latest(html_text)
            if not items:
                logger.warning('[PortalPostMonitor] exwind listing parsed zero articles')
                return

            enriched = []
            details = {}
            for it in items[:40]:
                urls = exwind_post_urls(it['url'])
                matches = self._exwind_matches(urls)
                if len(matches) > 1 or (matches and (matches[0].source != 'exwind' or matches[0].url not in urls)):
                    logger.warning('[Exwind] ambiguous stored post: %s', it['url'])
                    continue
                existing = matches[0] if matches else None
                dt = it.get('publish_time')
                if not dt:
                    details[it['url']] = self._get_exwind_html(it['url'])
                    dt = self._get_exwind_publish_time(it['url'], details[it['url']])
                enriched.append((dt or timezone.now(), it, existing))
            enriched.sort(key=lambda x: x[0], reverse=True)
            for dt, it, existing in enriched[:20]:
                url = it['url']
                blocks = []
                if not existing or not any(getattr(existing, f) for f in self._EXWIND_BODY_FIELDS):
                    raw = details[url] if url in details else self._get_exwind_html(url)
                    if raw:
                        blocks = exwind_article_blocks(raw, url, mirror_images=True, req=self.req)
                    if not blocks:
                        logger.warning('[Exwind] detail body unavailable: %s', url)
                self._upsert_article(
                    title=it['title'],
                    url=it['url'],
                    source='exwind',
                    category='news',
                    author=None,
                    description=existing.description if existing else None,
                    publish_time=dt,
                    body_blocks=blocks,
                    exwind_before=existing,
                )
        except Exception as e:
            logger.error(f"[PortalPostMonitor] exwind error: {str(e)}")

    def update_blizzard_cn_news(self):
        src = "https://wow.blizzard.cn/news/"
        try:
            resp = self.req.get(src, 'Response', 0, '', headers={'User-Agent': 'Mozilla/5.0'})
            if not resp or resp.status_code != 200:
                return
            html_text = (getattr(resp, 'content', b'') or b'').decode('utf-8', 'ignore')
            seen = set()
            added = 0
            detail_attempts = 0
            parsed_bodies = 0
            for m in re.finditer(
                r'<a[^>]+href="(https?://wow\.blizzard\.cn/news/[^"]+)"[^>]*>([\s\S]*?)</a>',
                html_text,
                flags=re.I
            ):
                if added >= 20:
                    break
                url = (m.group(1) or '').strip()
                block_html = m.group(2) or ''
                if not url or url in seen:
                    continue
                seen.add(url)

                mt = re.search(r'class="list-title"[^>]*>(.*?)</div>', block_html, flags=re.I | re.S)
                title = ''
                if mt:
                    title = re.sub(r'<[^>]+>', '', mt.group(1) or '')
                    title = html.unescape(title)
                    title = re.sub(r'\s+', ' ', title).strip()

                md = re.search(r'class="list-desc"[^>]*>(.*?)</div>', block_html, flags=re.I | re.S)
                desc = ''
                if md:
                    desc = re.sub(r'<[^>]+>', '', md.group(1) or '')
                    desc = html.unescape(desc)
                    desc = re.sub(r'\s+', ' ', desc).strip()

                dt = None
                mday = re.search(r'class="list-time"[^>]*data-time="([0-9]{4}-[0-9]{2}-[0-9]{2})"', block_html, flags=re.I)
                if mday:
                    day = (mday.group(1) or '').strip()
                    if day:
                        try:
                            dt_raw = datetime.datetime.strptime(day, "%Y-%m-%d")
                            dt = timezone.make_aware(dt_raw, timezone.get_current_timezone())
                        except Exception:
                            dt = None

                if not title:
                    continue

                blocks = []
                try:
                    existing = WowArticle.objects.filter(url_hash=_hash_url(url)).only(
                        "id", "content", "content_blocks"
                    ).first()
                except Exception:
                    existing = None
                if not existing or not (getattr(existing, "content_blocks", "") or "").strip():
                    detail_attempts += 1
                    blocks = self._fetch_blizzard_cn_blocks(url)

                obj = self._upsert_article(
                    title=title,
                    url=url,
                    source='blizzard_cn',
                    category='news',
                    author=None,
                    description=desc or None,
                    publish_time=dt or timezone.now(),
                )
                body = blocks_to_plain_text(blocks) or (desc or title)
                if obj and blocks:
                    obj.content = body
                    obj.content_blocks = dumps_blocks(blocks)
                    obj.save(update_fields=["content", "content_blocks"])
                    parsed_bodies += 1
                added += 1

            if detail_attempts and parsed_bodies == 0:
                logger.warning(
                    "[PortalPostMonitor] blizzard_cn parsed zero bodies from %s detail attempts",
                    detail_attempts,
                )
                upsert_system_alert(
                    category='BLIZZARD_CN_ARTICLE_PARSE_FAILED',
                    subject='wow.blizzard.cn',
                    level=3,
                    title='国服官网新闻正文抓取失败',
                    content=f'列表抓取正常，但 {detail_attempts} 篇待补正文均未解析成功；请检查源站详情页结构。',
                )
        except Exception as e:
            logger.error(f"[PortalPostMonitor] blizzard_cn_news error: {str(e)}")

    def _fetch_blizzard_cn_blocks(self, url):
        try:
            resp = self.req.get(url, 'Response', 0, '', headers={'User-Agent': 'Mozilla/5.0'})
            if not resp or resp.status_code != 200:
                return []
            raw_content = getattr(resp, 'content', None)
            if isinstance(raw_content, (bytes, bytearray)):
                html_text = bytes(raw_content).decode('utf-8', 'ignore')
            else:
                html_text = resp.text or ''
            if not html_text:
                return []
            blocks = extract_structured_article(
                html_text,
                base_url=url,
                source='blizzard_cn',
            )
            if not blocks:
                return []
            return upload_article_images_in_blocks(
                blocks,
                req=self.req,
                article_url=url,
                source='blizzard_cn',
            )
        except Exception:
            return []

    def _fetch_full_text(self, url, source=''):
        try:
            if source == 'exwind':
                return self._extract_exwind_body(self._get_exwind_html(url))
            resp = self.req.get(url, 'Response', 0, '', headers={'User-Agent': 'Mozilla/5.0'})
            if not resp or resp.status_code != 200:
                return None
            html_text = resp.text or ''
            if not html_text:
                return None
            if source == 'blizzard_cn':
                return self._extract_blizzard_cn_body(html_text)

            return self._strip_html_text(html_text)
        except Exception:
            return None

    def _strip_html_text(self, raw_html):
        t = raw_html or ""
        t = re.sub(r'<(script|style|noscript)[^>]*>[\s\S]*?</\1>', '', t, flags=re.I)
        t = re.sub(r'(?i)<br\s*/?>', '\n', t)
        t = re.sub(r'(?i)</p\s*>', '\n\n', t)
        t = re.sub(r'(?i)</div\s*>', '\n\n', t)
        t = re.sub(r'(?i)</li\s*>', '\n', t)
        t = re.sub(r'<[^>]+>', '', t)
        t = html.unescape(t)
        t = t.replace('\r\n', '\n').replace('\r', '\n')
        lines = [ln.strip() for ln in t.split('\n')]
        out = []
        blank = 0
        for ln in lines:
            if not ln:
                blank += 1
                if blank <= 1:
                    out.append("")
                continue
            blank = 0
            out.append(ln)
        text = "\n".join(out).strip()
        return text or None

    def _extract_blizzard_cn_body(self, html_text):
        blocks = extract_structured_article(
            html_text or "",
            source="blizzard_cn",
        )
        return blocks_to_plain_text(blocks) or None

    def _extract_exwind_body(self, html_text):
        from botend.services.exwind_article_body import exwind_article_blocks
        return blocks_to_plain_text(exwind_article_blocks(html_text, 'https://exwind.net/')) or None

    def _get_exwind_html(self, url):
        from botend.services.exwind_article_body import exwind_post_key

        try:
            listing = url == 'https://exwind.net/zhCN/'
            key = exwind_post_key(url)
            if not listing and not key:
                return ''
            resp = self.req.get(url, 'Response', 0, '', headers={'User-Agent': 'Mozilla/5.0'})
            if not resp or resp.status_code != 200:
                return ''
            if not listing and exwind_post_key(getattr(resp, 'url', None)) != key:
                return ''
            raw = getattr(resp, 'content', None)
            if isinstance(raw, bytes) and raw:
                return raw.decode('utf-8-sig')
            return resp.text or ''
        except Exception:
            return ''

    def _get_exwind_publish_time(self, url, html_text=None):
        try:
            t = self._get_exwind_html(url) if html_text is None else html_text
            m = re.search(r'<time\b[^>]*\bdatetime=[\'"]([^\'"]+)', t, flags=re.I)
            if m and (dt := self._parse_exwind_datetime(m.group(1))):
                return dt
            m = re.search(r'网站发布\s*[:：]?\s*([0-9]{4}-[0-9]{2}-[0-9]{2})\s+([0-9]{2}:[0-9]{2}:[0-9]{2})', t)
            if m:
                dt = datetime.datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M:%S")
                return timezone.make_aware(dt, timezone.get_current_timezone())

            site_time = None
            m = re.search(r'网站发布\s*[:：]?\s*([0-9]{2}:[0-9]{2}:[0-9]{2})', t)
            if m:
                site_time = m.group(1)

            m = re.search(r'PUBLISHED\s+AT\s+([0-9]{4}-[0-9]{2}-[0-9]{2})\s+([0-9]{2}:[0-9]{2})(?::([0-9]{2}))?', t, flags=re.I)
            if m:
                s = f"{m.group(1)} {m.group(2)}:{m.group(3) or '00'}"
                dt = datetime.datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
                return timezone.make_aware(dt, timezone.get_current_timezone())

            m = re.search(r'蓝贴发布\s*[:：]\s*([0-9]{4}-[0-9]{2}-[0-9]{2})\s+([0-9]{2}:[0-9]{2}:[0-9]{2})', t)
            if m:
                day = m.group(1)
                tm = m.group(2)
                if site_time:
                    tm = site_time
                dt = datetime.datetime.strptime(f"{day} {tm}", "%Y-%m-%d %H:%M:%S")
                return timezone.make_aware(dt, timezone.get_current_timezone())

            m = re.search(r'([0-9]{4}-[0-9]{2}-[0-9]{2})\s+([0-9]{2}:[0-9]{2})(?::([0-9]{2}))?', t)
            if m:
                s = f"{m.group(1)} {m.group(2)}:{m.group(3) or '00'}"
                dt = datetime.datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
                return timezone.make_aware(dt, timezone.get_current_timezone())

            return None
        except Exception:
            return None

    def update_nga_hot(self):
        from botend.services.nga_facts_service import parse_listing, apply_facts, fetch_page, parse_main_post
        auth = TargetAuth.objects.filter(domain='bbs.nga.cn').first()
        try:
            if self.req and getattr(self.req, 'is_chrome', False):
                driver = self.req.get('https://bbs.nga.cn/thread.php?fid=7', 'RespByChrome', 0, '', is_origin=1)
                if not driver:
                    return
                page = driver.html
            else:
                page = fetch_page('https://bbs.nga.cn/thread.php?fid=7', auth.cookie if auth else '')
            rows = parse_listing(page)
            if not rows:
                raise ValueError('NGA listing contained no topic rows')
            added = 0
            failed_main = False
            seen = set()
            for row in rows:
                if added >= 30:
                    break
                if row['url'] in seen or any(word in row['title'] for word in ['公益', '代工', '支持跨服']):
                    continue
                seen.add(row['url'])
                obj = WowArticle.objects.filter(url=row['url']).first()
                if obj is not None and obj.source != 'nga':
                    continue
                if obj is None:
                    obj = WowArticle.objects.create(url=row['url'], title=row['title'], source='nga', category='hot')
                apply_facts(obj, row['facts'])
                if not (obj.content or '').strip():
                    try:
                        facts = parse_main_post(fetch_page(row['url'], auth.cookie if auth else ''))
                        if not facts:
                            raise ValueError('Main post unavailable')
                        apply_facts(obj, facts)
                    except ValueError:
                        failed_main = True
                added += 1
            if failed_main:
                raise ValueError('Some main posts unavailable')
        except ValueError:
            upsert_system_alert(category='NGA_UPSTREAM_ERROR', subject='bbs.nga.cn', level=3,
                                title='NGA 抓取失败', content='页面不可用或结构变化；保留最近成功事实，请检查认证及上游。')

    def _legacy_update_nga_hot(self):
        try:
            if self.req and getattr(self.req, 'is_chrome', False):
                driver = self.req.get('https://bbs.nga.cn/thread.php?fid=7', 'RespByChrome', 0, '', is_origin=1)
                if not driver:
                    return
                time.sleep(3)
                try:
                    driver.run_js("g()")
                except Exception:
                    pass
                try:
                    rows = driver.ele('#topicrows').eles('tag:tbody') or []
                except Exception:
                    rows = []
                seen = set()
                black_list = ["公益", "代工", "支持跨服"]
                added = 0
                for row in rows:
                    try:
                        tds = row.eles('tag:td') or []
                    except Exception:
                        continue
                    if len(tds) < 3:
                        continue
                    try:
                        title_ele = tds[1].ele('.:topic')
                        post_link = self._normalize_nga_url(title_ele.link)
                        post_name = title_ele.text
                    except Exception:
                        continue
                    reply_count = 0
                    try:
                        reply_count = int((tds[0].text or '0').strip() or '0')
                    except Exception:
                        reply_count = 0
                    post_link = (post_link or '').strip()
                    post_name = (post_name or '').strip()
                    if not post_link or not post_name:
                        continue
                    bad = False
                    for b in black_list:
                        if b in post_name:
                            bad = True
                            break
                    if bad:
                        continue
                    if post_link in seen:
                        continue
                    seen.add(post_link)
                    obj = self._upsert_article(
                        title=post_name,
                        url=post_link,
                        source='nga',
                        category='hot',
                        author=None,
                        description=None,
                        publish_time=None,
                        reply_count=reply_count,
                    )
                    # 补抓主楼内容（用于 Portal 悬浮预览）
                    try:
                        if obj and (not (getattr(obj, 'content', '') or '').strip() or len((getattr(obj, 'content', '') or '')) < 80):
                            content = self._fetch_nga_main_post(post_link)
                            if content:
                                obj.content = content
                                obj.save(update_fields=['content'])
                    except Exception:
                        pass
                    added += 1
                    if added >= 30:
                        break
                return

            seen = set()
            black_list = ["公益", "代工", "支持跨服"]
            added = 0

            urls = ['https://bbs.nga.cn/thread.php?fid=7']
            html_text = ''
            had_forbidden = False
            last_domain = 'bbs.nga.cn'
            for u in urls:
                cookies = ''
                try:
                    domain = urlparse(u).netloc
                    last_domain = domain or last_domain
                    auth = TargetAuth.objects.filter(domain=domain).first()
                    if auth and auth.cookie:
                        cookies = auth.cookie
                except Exception:
                    cookies = ''
                headers = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://bbs.nga.cn/'}
                resp = self.req.get(u, 'Response', 0, cookies, headers=headers)
                if resp and resp.status_code == 200 and (resp.text or '').strip():
                    html_text = resp.text
                    break
                if resp and resp.status_code == 403:
                    had_forbidden = True
                    continue
            if not html_text:
                if had_forbidden:
                    upsert_system_alert(
                        category='NGA_COOKIE_REQUIRED',
                        subject=last_domain,
                        level=3,
                        title='NGA Cookie 失效或缺失',
                        content=f"NGA 请求返回 403，可能 cookie 缺失或过期，请更新 TargetAuth(domain={last_domain}) 的 cookie。"
                    )
                return

            for m in re.finditer(r'<a[^>]+href=[\'"]([^\'"]*read\.php\?tid=\d+[^\'"]*)[\'"][^>]*>(.*?)</a>', html_text, flags=re.I | re.S):
                href = (m.group(1) or '').strip()
                title_raw = (m.group(2) or '').strip()
                title = re.sub(r'<[^>]+>', '', title_raw)
                title = html.unescape(title).strip()
                if not href or not title:
                    continue
                post_link = self._normalize_nga_url(href)
                post_name = title
                bad = False
                for b in black_list:
                    if b in post_name:
                        bad = True
                        break
                if bad:
                    continue
                if post_link in seen:
                    continue
                seen.add(post_link)
                obj = self._upsert_article(
                    title=post_name,
                    url=post_link,
                    source='nga',
                    category='hot',
                    author=None,
                    description=None,
                    publish_time=None,
                )
                # 补抓主楼内容（用于 Portal 悬浮预览）
                try:
                    if obj and (not (getattr(obj, 'content', '') or '').strip() or len((getattr(obj, 'content', '') or '')) < 80):
                        content = self._fetch_nga_main_post(post_link)
                        if content:
                            obj.content = content
                            obj.save(update_fields=['content'])
                except Exception:
                    pass
                added += 1
                if added >= 30:
                    break
        except Exception as e:
            logger.error(f"[PortalPostMonitor] nga error: {str(e)}")

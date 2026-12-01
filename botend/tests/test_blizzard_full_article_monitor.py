"""Bounded monitor/transport integration; real floor and official parsers, no live writes or sockets."""
import json
from datetime import timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from requests.adapters import HTTPAdapter
from bs4 import BeautifulSoup
from django.test import TestCase
from django.utils import timezone

from botend.controller.plugins.portal.PortalPostMonitor import PortalPostMonitor
from botend.models import MonitorTaskLeaseLost, WowArticle
from botend.services import blizzard_official_transport as transport
from botend.tests.test_blizzard_post_body import page

FORUM = 'https://us.forums.blizzard.com/en/wow/t/news/2434761/1'
NEWS = 'https://worldofwarcraft.com/en-us/news/24316984'
FINAL = 'https://worldofwarcraft.blizzard.com:443/en-us/news/24316984'
IMG = 'https://bnetcmsus-a.akamaihd.net/cms/content_entry_media/item.png'
CTA = f'<p>Announcement.</p><p><a href="{NEWS}">View Full Article</a></p>'
HTML = (f'<head><link rel="canonical" href="{FINAL}"></head><div id="blog"><div class="Blog"><div class="detail">'
        f'<h2>Rewards</h2><p>First item.</p><a href="{IMG}"><img src="{IMG}"></a><p>Final item.</p></div></div></div>')


def reply(url, body: bytes | str = b'', status=200, mime='text/html', **headers):
    response = requests.Response()
    response.url, response.status_code = url, status
    response.headers.update({'Content-Type': mime, **headers})
    response.raw = BytesIO(body.encode() if isinstance(body, str) else body)
    return response


class FullArticleMonitorTests(TestCase):
    def setUp(self):
        session = self.enterContext(requests.Session())
        session.trust_env = False
        session.proxies = {'https': 'http://proxy.invalid:8080'}
        session.headers['Authorization'] = 'test-only'
        self.monitor = PortalPostMonitor(SimpleNamespace(s=session), None)
        self.translate = Mock(return_value=False)
        self.monitor.translation_service = SimpleNamespace(translate_article_fields=self.translate)
        self.detail = self.enterContext(patch.object(self.monitor, '_blizzard_detail_html',
            return_value=page([(1, CTA)], topic=2434761)))
        self.article = WowArticle.objects.create(url=FORUM, source='blizzard_tracker', category='bluepost')
        self.calls, self.routes = [], {}
        def send(request, **options):
            self.calls.append(request.url)
            self.assertTrue(options['stream'])
            self.assertTrue(options['verify'])
            self.assertEqual(options['proxies'], session.proxies)
            self.assertNotIn('Cookie', request.headers)
            self.assertNotIn('Authorization', request.headers)
            return self.routes[request.url]
        self.enterContext(patch.object(HTTPAdapter, 'send', side_effect=send))
        self.oss = self.enterContext(patch.object(transport, 'ossUploadBytes',
            side_effect=lambda data, object_key: 'https://oss.wowdaily.cn/' + object_key))

    def valid(self):
        self.routes.update({NEWS: reply(NEWS, status=301, Location=FINAL), FINAL: reply(FINAL, HTML),
                            IMG: reply(IMG, b'\x89PNG\r\n\x1a\nfixture', mime='image/png')})

    def fill(self):
        return self.monitor._ensure_article_filled_and_translated(self.article, 'blizzard_tracker')

    def snapshot(self):
        return WowArticle.objects.values().get(pk=self.article.pk)

    def teaser(self):
        self.article.content = self.article.description = 'Release preview ' * 20
        self.article.content_blocks = json.dumps([{'type': 'html', 'html': CTA}])
        self.article.content_cn, self.article.title_cn = '旧正文', '已译标题'
        self.article.save()

    def assert_only_fetch_backoff(self, before):
        row = self.snapshot()
        deadline = row['content_fetch_retry_at']
        self.assertIsNotNone(deadline)
        self.assertLess(timezone.now(), deadline)
        self.assertLessEqual(deadline, timezone.now() + timedelta(hours=1))
        self.assertEqual(row, {**before, 'content_fetch_retry_at': deadline})

    def test_conflicting_and_unsafe_ctas_preserve_body_and_translations(self):
        self.article.content = 'Previous body'
        self.article.content_cn = '原译文'
        self.article.save()
        before = self.snapshot()
        for fragment in (CTA + CTA.replace(NEWS, NEWS + '0'), CTA.replace(NEWS, 'https://other.invalid/')):
            with self.subTest(fragment=fragment):
                self.detail.return_value = page([(1, fragment)], topic=2434761)
                self.assertFalse(self.fill())
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(self.calls, [])
                self.translate.assert_not_called()

    def test_second_rss_scan_skips_three_failed_empty_rows_and_fetches_fourth(self):
        forums = [FORUM[:-1] + str(i) for i in range(1, 5)]
        news = [NEWS + str(i) for i in range(1, 5)]
        feed = ''.join(f'<item><title>News</title><link>{url}</link></item>' for url in forums)
        self.monitor.req.get = Mock(return_value=SimpleNamespace(status_code=200, text=f'<rss><channel>{feed}</channel></rss>'))
        floors = page([(i, CTA.replace(NEWS, url)) for i, url in enumerate(news, 1)], topic=2434761)
        for url in news[:3]:
            self.routes[url] = reply(url, status=503)
        self.routes[news[3]] = reply(news[3], HTML.replace(FINAL, news[3]).replace(f'<a href="{IMG}"><img src="{IMG}"></a>', ''))
        self.detail.return_value = floors
        with patch.object(PortalPostMonitor, 'ensure_article_channel'):
            self.monitor.update_blueposts()
            self.assertEqual(self.calls, news[:3])
            rows = WowArticle.objects.order_by('url')
            self.assertFalse(any(rows.values_list('content_blocks', flat=True)))
            deadlines = list(rows.values_list('content_fetch_retry_at', flat=True))
            restarted = PortalPostMonitor(self.monitor.req, None)
            restarted.translation_service = self.monitor.translation_service
            with patch.object(restarted, '_blizzard_detail_html', return_value=floors) as detail:
                restarted.update_blueposts()
                detail.assert_called_once_with(forums[3])
            self.assertEqual(self.calls, news)
        self.assertEqual(list(rows.values_list('content_fetch_retry_at', flat=True)), deadlines)
        self.assertTrue(all(d and d > timezone.now() for d in deadlines[:3]))
        self.assertIsNone(deadlines[3])
        self.assertTrue(rows.get(url=forums[3]).content.endswith('Final item.'))

    def test_recovery_clears_only_observed_deadline(self):
        expired = timezone.now() - timedelta(minutes=1)
        newer = timezone.now() + timedelta(minutes=45)
        self.article.content_fetch_retry_at = expired
        self.article.save(update_fields=['content_fetch_retry_at'])
        before = self.snapshot()
        self.valid()
        self.translate.side_effect = lambda *a, **kw: WowArticle.objects.filter(pk=self.article.pk).update(content_fetch_retry_at=newer)
        self.assertFalse(self.fill())
        self.assertEqual(self.snapshot(), {**before, 'content_fetch_retry_at': newer})
        self.translate.side_effect = None
        WowArticle.objects.filter(pk=self.article.pk).update(content_fetch_retry_at=expired)
        self.article.refresh_from_db()
        self.valid()
        self.assertTrue(self.fill())
        self.assertIsNone(self.snapshot()['content_fetch_retry_at'])

    def test_official_fetch_failure_never_promotes_forum_teaser(self):
        before = self.snapshot()
        self.routes[NEWS] = reply(NEWS, status=503)
        self.assertFalse(self.fill())
        self.assertEqual(self.calls, [NEWS])
        self.assert_only_fetch_backoff(before)
        self.translate.assert_not_called()

    def test_stale_failure_cannot_set_backoff_after_concurrent_update(self):
        newer = timezone.now() + timedelta(minutes=15)
        for change in ({'content_fetch_retry_at': newer}, {'content': 'Edited body'}, {'source': 'wowhead'}):
            with self.subTest(change=change):
                before = self.snapshot()
                def fail(*args, **kwargs):
                    WowArticle.objects.filter(pk=self.article.pk).update(**change)
                    raise transport.OfficialFetchError('unavailable')
                with patch('botend.controller.plugins.portal.PortalPostMonitor.fetch_official_blocks', side_effect=fail):
                    self.assertFalse(self.fill())
                self.assertEqual(self.snapshot(), {**before, **change})
                WowArticle.objects.filter(pk=self.article.pk).update(**{k: before[k] for k in change})

    def test_loss_before_failure_write_leaves_clock_and_body_untouched(self):
        before = self.snapshot()
        def fail(*args, **kwargs):
            self.monitor._forum_metadata_collector().write_guard = Mock(side_effect=MonitorTaskLeaseLost())
            raise transport.OfficialFetchError('unavailable')
        with patch('botend.controller.plugins.portal.PortalPostMonitor.fetch_official_blocks', side_effect=fail):
            with self.assertRaises(MonitorTaskLeaseLost):
                self.fill()
        self.assertEqual(self.snapshot(), before)

    def test_rss_new_post_keeps_forum_identity_and_skips_history(self):
        self.article.delete()
        historical = WowArticle.objects.create(url=FORUM + '0', source='blizzard_tracker', content='Keep',
            content_blocks=json.dumps([{'type': 'html', 'html': CTA}]))
        feed = f'<rss><channel><item><title>Rewards</title><link>{FORUM}</link></item></channel></rss>'
        self.monitor.req.get = Mock(return_value=SimpleNamespace(status_code=200, text=feed))
        self.valid()
        with patch.object(self.monitor, 'ensure_article_channel'):
            self.monitor.update_blueposts()
        new = WowArticle.objects.get(url=FORUM)
        self.assertEqual((new.source, new.category), ('blizzard_tracker', 'bluepost'))
        self.assertTrue(new.content.endswith('Final item.'))
        historical.refresh_from_db(); self.assertEqual(historical.content, 'Keep')
        self.detail.assert_called_once_with(FORUM)

    def test_loss_during_first_hop_stops_before_next_request(self):
        self.valid(); before = self.snapshot()
        def guard():
            if self.calls:
                raise MonitorTaskLeaseLost()
        self.monitor._forum_metadata_collector().write_guard = guard
        with self.assertRaises(MonitorTaskLeaseLost):
            self.fill()
        self.assertEqual(self.calls, [NEWS]); self.assertEqual(self.snapshot(), before)
        self.oss.assert_not_called(); self.translate.assert_not_called()

    def test_upgrades_long_stored_teaser_once_with_oss_and_trace(self):
        self.teaser(); self.valid()
        self.assertTrue(self.fill())
        row = self.snapshot()
        self.assertEqual((row['source'], row['category'], row['url']), ('blizzard_tracker', 'bluepost', FORUM))
        block, = json.loads(row['content_blocks'])
        self.assertEqual((block['official_article_url'], block['official_article_final_url']), (NEWS, FINAL))
        doc = BeautifulSoup(block['html'], 'html.parser')
        self.assertTrue(doc.img['src'].startswith('https://oss.wowdaily.cn/portal/articles/'))
        self.assertEqual(doc.a['href'], doc.img['src'])
        self.assertNotIn(IMG, block['html'])
        self.assertEqual(row['content'], 'Rewards\nFirst item.\nFinal item.')
        self.assertEqual(row['description'], row['content'])
        self.assertFalse(row['content_cn']); self.assertEqual(row['title_cn'], '已译标题')
        self.article.refresh_from_db()
        self.assertFalse(self.fill())  # verified even though shorter than legacy threshold
        self.assertEqual(self.calls, [NEWS, FINAL, IMG]); self.oss.assert_called_once()
        self.detail.assert_called_once_with(FORUM)

    def test_rejects_redirects_before_any_next_request(self):
        self.teaser(); before = self.snapshot()
        for target in ('https://untrusted.invalid/en-us/news/24316984', '/en-us/news/24316985', NEWS,
                       'http://worldofwarcraft.com/en-us/news/24316984', '/en-us/news/24316984?key=value'):
            with self.subTest(target=target):
                self.article.content_fetch_retry_at = None
                self.article.save(update_fields=['content_fetch_retry_at'])
                self.monitor._official_budget = 1
                self.routes[NEWS] = reply(NEWS, status=302, Location=target)
                self.calls.clear()
                self.assertFalse(self.fill())
                self.assertEqual(self.calls, [NEWS]); self.assert_only_fetch_backoff(before)
        self.translate.assert_not_called()

    def test_budget_counts_failed_attempts_and_each_chain_is_bounded(self):
        for i in range(1, 6):
            self.article = WowArticle.objects.create(url=FORUM + str(i), source='blizzard_tracker', category='bluepost')
            self.detail.return_value = page([(10 + i, CTA)], topic=2434761)
            url = NEWS
            for hop in range(transport.MAX_HOPS):
                target = FINAL + f'/step-{hop}'
                self.routes[url] = reply(url, status=307, Location=target)
                url = target
            self.assertFalse(self.fill())
        self.assertEqual(len(self.calls), 3 * transport.MAX_HOPS)
        self.assertNotIn(url, self.calls)

    def test_invalid_html_media_or_oss_never_replaces_old_fields(self):
        self.teaser(); before = self.snapshot()
        for invalid in ('wrong canonical', 'shell', 'wrong mime', 'size', 'image redirect', 'bad receipt'):
            with self.subTest(invalid=invalid):
                self.article.content_fetch_retry_at = None
                self.article.save(update_fields=['content_fetch_retry_at'])
                self.valid(); self.calls.clear(); self.monitor._official_budget = 1
                if invalid == 'wrong canonical': self.routes[FINAL] = reply(FINAL, HTML.replace('24316984', '24316985'))
                if invalid == 'shell': self.routes[FINAL] = reply(FINAL, '<main>Summary.</main>')
                if invalid == 'wrong mime': self.routes[FINAL] = reply(FINAL, HTML, mime='text/plain')
                if invalid == 'size': self.routes[FINAL] = reply(FINAL, HTML, **{'Content-Length': str(transport.HTML_LIMIT+1)})
                if invalid == 'image redirect': self.routes[IMG] = reply(IMG, status=302, Location='https://untrusted.invalid/x.png')
                if invalid == 'bad receipt': self.oss.side_effect = lambda *a, **kw: IMG
                self.assertFalse(self.fill()); self.assert_only_fetch_backoff(before)
                self.assertEqual(self.calls, [NEWS, FINAL] + ([IMG] if invalid in ('image redirect', 'bad receipt') else []))
        self.translate.assert_not_called()

    def test_only_current_exact_floor_can_trigger_official_fetch(self):
        self.detail.return_value = page([(1, '<p>Ordinary post</p>'), (2, CTA)], topic=2434761)
        self.teaser(); before = self.snapshot()
        self.assertFalse(self.fill()); self.assertEqual(self.snapshot(), before)
        self.article.content_blocks = self.article.content = ''; self.article.save()
        self.assertTrue(self.fill()); self.assertEqual(self.snapshot()['content'], 'Ordinary post')
        self.assertEqual(self.calls, [])

    def test_lease_loss_during_translation_rolls_back_staged_changes(self):
        self.teaser(); self.valid(); before = self.snapshot()
        guard = Mock()
        self.monitor._forum_metadata_collector().write_guard = guard
        def translate(article, **kwargs):
            article.content_cn = '新译'; article.save(update_fields=['content_cn'])
            guard.side_effect = MonitorTaskLeaseLost()
        self.translate.side_effect = translate
        with self.assertRaises(MonitorTaskLeaseLost): self.fill()
        self.assertEqual(self.snapshot(), before)

    def test_concurrent_full_body_wins(self):
        self.teaser(); self.valid()
        self.translate.side_effect = lambda *a, **kw: WowArticle.objects.filter(pk=self.article.pk).update(
            content='Manually verified full article', content_cn='人工译文')
        self.assertFalse(self.fill()); row = self.snapshot()
        self.assertEqual((row['content'], row['content_cn']), ('Manually verified full article', '人工译文'))

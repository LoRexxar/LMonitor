from types import SimpleNamespace
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup
from django.test import TestCase

from botend.controller.plugins.portal.PortalPostMonitor import PortalPostMonitor, _hash_url
from botend.models import WowArticle


class ExwindArticleBodyTests(TestCase):
    url = 'https://exwind.net/zhCN/post/blue/205/'
    listing = '''<a class="lq-line" href="/zhCN/post/blue/205/"><span>正式服</span>
        <span class="lq-line__title">蚀盛概述</span>
        <time datetime="2026-12-01T17:00:09+00:00">1 小时前</time></a>'''

    def scan(self, detail, status=200, *, final_url=None, on_detail=None):
        monitor = PortalPostMonitor.__new__(PortalPostMonitor)
        monitor.req = Mock()
        def get(url, *args, **kwargs):
            is_home = url in ('https://exwind.net/', 'https://exwind.net/zhCN/')
            self.assertTrue(is_home or url == self.url)
            if not is_home and on_detail:
                on_detail()
            raw = (self.listing if is_home else detail).encode()
            return SimpleNamespace(status_code=200 if is_home else status, content=raw,
                                   url=url if is_home or final_url is None else final_url,
                                   text=raw.decode() if is_home else raw.decode('latin1'))
        monitor.req.get.side_effect = get
        monitor.update_exwind_latest()
        return [call.args[0] for call in monitor.req.get.call_args_list]

    def seed(self, **kwargs):
        return WowArticle.objects.create(url=self.url, url_hash=_hash_url(self.url), source='exwind',
                                         category='news', title='旧标题', **kwargs)

    def test_legacy_description_repaired_from_raw_html_through_reader(self):
        old = self.seed(description='旧描述' * 300)
        cdn = 'https://bnetcmsus-a.akamaihd.net/cms/blog_header/m2/cover.png'
        oss = 'https://oss.wowdaily.cn/portal/articles/exwind/205/cover.png'
        detail = f'''<article>导航<div id="article-body"><div class="EXWIND_content">
            <h2>蚀盛概览</h2><ul><li>新区域</li></ul><table><tr><td>数量</td></tr></table>
            <img src="{cdn}" onerror="bad()" srcset="https://evil.invalid/x 2x">
            <img src="http://127.0.0.1/private"><img src="https://[broken">
            <img src="https://oss.wowdaily.cn/portal/articles/private.png?signature=private">
            <script>bad()</script><p>正文末段</p>
            </div></div><p>相关推荐</p></article>'''
        with patch('botend.services.article_image_service.download_and_upload_article_image', return_value=oss) as upload:
            urls = self.scan(detail)
        self.assertEqual(urls.count(self.url), 1)
        data = self.client.get(f'/portal/api/article/{old.pk}/').json()['data']
        self.assertIn('正文末段', data['content'])
        self.assertEqual(data['title'], '蚀盛概述')
        block, = data['content_blocks']
        self.assertEqual(block['type'], 'html')
        soup = BeautifulSoup(block['html'], 'html.parser')
        for selector, expected in [('h2', '蚀盛概览'), ('ul li', '新区域'), ('table td', '数量')]:
            self.assertEqual(soup.select_one(selector).text, expected)
        self.assertEqual([img['src'] for img in soup.select('img')], [oss])
        for unwanted in ('导航', '相关推荐', 'evil.invalid', '127.0.0.1', 'bad()', 'onerror', '旧描述'):
            self.assertNotIn(unwanted, block['html'])
        self.assertEqual(upload.call_count, 1)
        self.assertEqual(upload.call_args.args[0], cdn)
        self.assertNotIn(self.url, self.scan(detail))

    def test_missing_detail_never_promotes_summary_or_erases_old_content(self):
        shell = '<article><div class="content-card">列表摘要不是全文</div></article>'
        self.scan(shell)
        row = WowArticle.objects.get(url=self.url)
        self.assertFalse(row.content or row.content_blocks)
        WowArticle.objects.filter(pk=row.pk).update(description='历史描述', content='已有正文')
        for detail, status in [(shell, 200), ('', 503)]:
            self.scan(detail, status)
            row.refresh_from_db()
            self.assertEqual((row.description, row.content), ('历史描述', '已有正文'))
            self.assertFalse(row.content_blocks)

    def test_legacy_alias_updates_same_article_and_ambiguous_pair_is_not_overwritten(self):
        legacy = 'https://exwind.net/post/blue/205'
        row = WowArticle.objects.create(url=legacy, url_hash=_hash_url(legacy), source='exwind', title='旧标题')
        self.scan('<div id="article-body">完整正文</div>')
        row.refresh_from_db()
        self.assertEqual((WowArticle.objects.count(), row.url, row.content), (1, legacy, '完整正文'))
        duplicate = self.seed(description='保留')
        self.assertNotIn(self.url, self.scan('<div id="article-body">其他内容</div>'))
        duplicate.refresh_from_db()
        self.assertFalse(duplicate.content)
        row.refresh_from_db()
        self.assertEqual(row.content, '完整正文')

    @patch('requests.get')
    def test_exwind_cdn_fetch_does_not_follow_redirects(self, get):
        from botend.services.article_image_service import _fetch_image_response
        get.return_value = SimpleNamespace(status_code=302)
        self.assertIsNone(_fetch_image_response('https://bnetcmsus-a.akamaihd.net/cms/a.png', source='exwind'))
        self.assertIs(get.call_args.kwargs['allow_redirects'], False)
        self.assertEqual(get.call_count, 1)

    def test_missing_image_upload_keeps_text_without_external_fallback(self):
        with patch('botend.services.article_image_service.download_and_upload_article_image', return_value=''):
            self.scan('<div class="EXWIND_content"><picture><source srcset="https://other.invalid/a">'
                      '<img src="https://bnetcmsus-a.akamaihd.net/cms/entry/a.png"></picture><p>保留文字</p></div>')
        row = WowArticle.objects.get(url=self.url)
        self.assertEqual(row.content, '保留文字')
        self.assertNotIn('https://', row.content_blocks)

    def test_wrong_detail_identity_rejected_before_body_time_or_upload(self):
        self.listing = '<a href="/zhCN/post/blue/205/">列表标题</a>'
        raw = ('<time datetime="2010-04-01T00:00:00Z"></time><div id="article-body">错误正文'
               '<img src="https://bnetcmsus-a.akamaihd.net/cms/entry/a.png"></div>')
        with patch('botend.services.article_image_service.download_and_upload_article_image', return_value='') as upload:
            for final in (self.url.replace('205', '206'), self.url.replace('/blue/', '/news/'),
                          self.url.replace('exwind.net', 'other.invalid'), ''):
                with self.subTest(final=final):
                    self.scan(raw, final_url=final)
                    row = WowArticle.objects.get(url=self.url)
                    self.assertEqual(row.title, '列表标题')
                    self.assertFalse(row.content or row.content_blocks or row.description)
                    self.assertNotEqual(row.publish_time.year, 2010)
                    row.delete()
            upload.assert_not_called()
        self.scan(raw.split('<img')[0] + '</div>', final_url='https://www.exwind.net/post/blue/205')
        row = WowArticle.objects.get(url=self.url)
        self.assertEqual((row.content, row.publish_time.year), ('错误正文', 2010))

    def test_single_image_cannot_displace_reader_text_or_translation(self):
        image = '<div id="article-body"><img src="https://oss.wowdaily.cn/portal/articles/exwind/x.png"></div>'
        for fields in ({'description': '历史全文'}, {'content': '已有正文'},
                       {'content_cn': '已有译文', 'content_blocks_cn': '[{"type":"paragraph","text":"译文"}]'}):
            with self.subTest(fields=fields):
                row = self.seed(**fields)
                self.scan(image)
                row.refresh_from_db()
                self.assertFalse(row.content_blocks)
                self.assertEqual({k: getattr(row, k) for k in fields}, fields)
                row.delete()

    def test_concurrent_fill_wins_even_when_detail_is_prefetched_for_time(self):
        self.listing = '<a href="/zhCN/post/blue/205/">列表标题</a>'
        detail = '<div id="article-body">过时的候选</div>'
        for initially_absent in (False, True):
            with self.subTest(initially_absent=initially_absent):
                if not initially_absent:
                    self.seed(description='旧摘要')
                # A description-only fill is still eligible for a later scan;
                # only a snapshot from before the time fetch detects this race.
                winner = dict(description='并发摘要')
                def fill():
                    if initially_absent:
                        self.seed(**winner)
                    else:
                        WowArticle.objects.filter(url=self.url).update(**winner)
                urls = self.scan(detail, on_detail=fill)
                self.assertEqual(urls.count(self.url), 1)
                row = WowArticle.objects.get(url=self.url)
                self.assertEqual({k: getattr(row, k) for k in winner}, winner)
                self.assertFalse(row.content or row.content_blocks)
                self.assertEqual(row.title, '列表标题')
                row.delete()

    def test_candidate_cannot_overwrite_concurrent_plain_text_fill(self):
        row = self.seed()
        def fill():
            WowArticle.objects.filter(pk=row.pk).update(content='并发正文', description='并发摘要')
        self.scan('<div id="article-body">候选</div>', on_detail=fill)
        row.refresh_from_db()
        self.assertEqual((row.content, row.description, row.content_blocks), ('并发正文', '并发摘要', None))

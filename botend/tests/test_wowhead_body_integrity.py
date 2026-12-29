import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup
from django.test import SimpleTestCase, TestCase

from botend.services.article_content_service import extract_structured_article
from botend.services.article_image_service import download_and_upload_article_image
from botend.controller.plugins.wow.wowheadMonitor import wowheadMonitor
from botend.models import WowArticle
from botend.services.wowhead_bbcode_renderer import render_wowhead_bbcode


class WowheadBodyIntegrityTests(SimpleTestCase):
    def test_inline_images_keep_their_sources_and_following_structure(self):
        markup = (
            '[quote][img src="/first.png?a=1&amp;b=2" width=480 alt="A & B" onload=bad]'
            '[img src=//cdn.example/second.png][/img][img]/third.jpg[/img]'
            '[img src=javascript:bad][img src="" width=123][img]'
            '[h2]After images[/h2][table][tr][td]Reward[/td][/tr][/table]Final sentence.[/quote]'
        )
        body = BeautifulSoup(render_wowhead_bbcode(markup), 'html.parser')
        images = body.select('blockquote > img')
        self.assertEqual([img['src'] for img in images], [
            'https://www.wowhead.com/first.png?a=1&b=2', 'https://cdn.example/second.png',
            'https://www.wowhead.com/third.jpg',
        ])
        self.assertEqual(images[0]['alt'], 'A & B')
        self.assertEqual(images[0]['width'], '480')
        self.assertNotIn('onload', images[0].attrs)
        self.assertEqual(body.select_one('blockquote > h2').text, 'After images')
        self.assertEqual(body.select_one('blockquote > table tr td').text, 'Reward')
        self.assertEqual(list(body.stripped_strings), ['After images', 'Reward', 'Final sentence.'])

    def test_keeps_noscript_when_renderer_loses_body_tail_present_in_markup(self):
        intro = ('Testing the seasonal rewards. ' * 20).strip()
        tail = 'The remaining rewards are available for testing until the season ends.'
        # An unclosed video token still produces HTML, but hides all its children.
        markup = f'{intro}[youtube=CMEYax4Yba0][h2]Rewards[/h2]{tail}'
        source = (
            '<article><div id="body"></div>'
            f'<script>WH.markup.printHtml({json.dumps(markup)}, "body");</script>'
            f'<noscript>{intro}<h2>Rewards</h2><p onclick="bad">{tail}</p></noscript></article>'
        )
        blocks = extract_structured_article(source, source='wowhead')
        body = BeautifulSoup(blocks[0]['html'], 'html.parser')
        self.assertEqual(list(body.stripped_strings), [intro, 'Rewards', tail])
        self.assertIsNotNone(body.select_one('h2'))
        self.assertFalse(body.select('[onclick], script, noscript'))

    def test_image_caption_in_fallback_is_not_evidence_of_lost_body_prose(self):
        caption = 'A descriptive caption for this image that is not part of the article body.'
        markup = f'[h2]Rewards[/h2][img src=https://wow.zamimg.com/a.jpg alt="{caption}"]'
        source = (f'<article><script>WH.markup.printHtml({json.dumps(markup)}, "body");</script>'
                  f'<noscript>Rewards {caption}</noscript></article>')
        body = BeautifulSoup(extract_structured_article(source, source='wowhead')[0]['html'], 'html.parser')
        self.assertEqual(body.h2.text, 'Rewards')
        self.assertEqual(body.img['alt'], caption)

    def test_article_image_sources_are_cdn_or_managed_only(self):
        approved = ['https://bnetcmsus-a.akamaihd.net/cms/a.jpg', 'https://wow.zamimg.com/b.jpg',
                    'https://d176jfkp3gfyt8.cloudfront.net/original/1X/forum.png',
                    'https://d2ertrwg9e34np.cloudfront.net/optimized/2X/forum.jpeg',
                    'https://oss.wowdaily.cn/portal/articles/wowhead/c.jpg']
        markup = (f'[img src={approved[0]}][img]{approved[1]}[/img][img src={approved[2]}]'
                  f'[img src={approved[3]}][img src={approved[4]}]'
                  '[url=https://other.invalid/p.jpg][img src=https://other.invalid/p.jpg][/url]'
                  '[img src=http://wow.zamimg.com/d.jpg]After images.')
        source = f'<article><div id="body"></div><script>WH.markup.printHtml({json.dumps(markup)}, "body");</script><noscript>After images.</noscript></article>'
        body = BeautifulSoup(extract_structured_article(source, source='wowhead')[0]['html'], 'html.parser')
        self.assertEqual([img['src'] for img in body.select('img')], approved)
        self.assertIn('After images.', body.text)

    @patch('botend.interface.ossupload.ossUploadObject')
    @patch('requests.get')
    def test_image_transport_rejects_unapproved_urls_and_does_not_follow_redirects(self, direct, upload):
        cdn = 'https://wow.zamimg.com/a.jpg'
        redirect = SimpleNamespace(status_code=302, headers={'Location': 'https://other.invalid/b.jpg'}, content=b'redirect')
        session = Mock(proxies={})
        for req, get in [(None, direct), (SimpleNamespace(s=session), session.get)]:
            get.return_value = redirect
            for url in ('https://other.invalid/x', 'http://wow.zamimg.com/a', 'https://wow.zamimg.com:444/a',
                        'https://user@wow.zamimg.com/a', 'https://oss.wowdaily.cn/portal/articles/a'):
                self.assertFalse(download_and_upload_article_image(url, req=req, source='wowhead'))
            get.assert_not_called()
            self.assertFalse(download_and_upload_article_image(cdn, req=req, source='wowhead'))
            self.assertEqual(get.call_count, 1)
            self.assertIs(get.call_args.kwargs['allow_redirects'], False)
            upload.assert_not_called()


class WowheadExistingRefreshTests(TestCase):
    def setUp(self):
        self.old = ('Seasonal rewards and upcoming changes. ' * 24).strip()
        self.article = WowArticle.objects.create(source='wowhead', url='https://www.wowhead.com/news/rewards-123',
            title='Seasonal rewards', title_cn='已有标题', content=self.old, description='Preview',
            content_blocks=json.dumps([{'type': 'html', 'html': f'<p>{self.old}</p><img src="https://other.invalid/x"/>'}]),
            content_cn='已有正文', content_blocks_cn=json.dumps([{'type': 'html', 'html': '<p>已有正文</p>'}]))
        self.monitor = wowheadMonitor(None, None)
        self.monitor._translate_budget = 0
        self.feed = SimpleNamespace(html=f'<a href="{self.article.url}">Seasonal rewards</a>')

    def refresh(self, html):
        with patch.object(self.monitor, '_fetch_article_html', return_value=html) as fetch, \
                patch('requests.get') as image_get, patch('time.sleep'):
            self.assertEqual(self.monitor.resolve_data(self.feed), (1, 0))
            image_get.assert_not_called()
        self.article.refresh_from_db()
        return fetch.call_count

    def test_corrected_body_and_translation_invalidation_persist_together(self):
        updated = self.old + ' This is the missing tail.'
        self.assertEqual(self.refresh(f'<article><p>{updated}</p></article>'), 1)
        self.assertEqual((self.article.description, self.article.content), (updated, updated))
        self.assertIn(updated, json.loads(self.article.content_blocks)[0]['html'])
        self.assertFalse(self.article.content_cn)
        self.assertFalse(self.article.content_blocks_cn)
        self.assertEqual(self.article.title_cn, '已有标题')
        self.assertEqual(self.refresh(''), 0)

    def test_no_replacement_keeps_last_good_fields(self):
        fields = ('description', 'content', 'content_blocks', 'content_cn', 'content_blocks_cn')
        before = [getattr(self.article, f) for f in fields]
        for html in ('', f'<title>Seasonal rewards</title><main>Short fallback.</main>',
                     f'<article><p>{self.old[:int(len(self.old) * .8)]}</p></article>'):
            self.assertEqual(self.refresh(html), 1)
            self.assertEqual([getattr(self.article, f) for f in fields], before)

        module = 'botend.controller.plugins.wow.wowheadMonitor'
        with patch(module + '.extract_structured_article', return_value=[]):
            self.assertEqual(self.refresh(f'<main>{self.old} unrelated page footer</main>'), 1)
        self.assertEqual([getattr(self.article, f) for f in fields], before)

    def test_unchanged_candidate_keeps_both_translations_and_description(self):
        raw = self.article.content_blocks
        before = (self.article.description, self.article.content_cn, self.article.content_blocks_cn)
        with patch.object(self.monitor, '_fetch_article_blocks', return_value=json.loads(raw)) as fetch:
            self.assertEqual(self.refresh(''), 0)
        fetch.assert_called_once()
        self.assertEqual(self.article.content_blocks, raw)
        self.assertEqual((self.article.description, self.article.content_cn, self.article.content_blocks_cn), before)

    def test_complete_short_body_with_managed_image_needs_no_detail_fetch(self):
        self.article.content = 'Short but complete.'
        self.article.content_blocks = json.dumps([{'type': 'html', 'html':
            '<p>Short but complete.</p><img src="https://oss.wowdaily.cn/portal/articles/wowhead/a.jpg"/>'}])
        self.article.save(update_fields=['content', 'content_blocks'])
        self.assertEqual(self.refresh(''), 0)

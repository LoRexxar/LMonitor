import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import TestCase

from botend.controller.plugins.portal.PortalPostMonitor import PortalPostMonitor
from botend.services.blizzard_forum import FORUM_URL as US_FORUM_URL
from botend.models import WowArticle
from botend.services.article_content_service import blocks_to_plain_text


BASE = 'https://us.forums.blizzard.com/en/wow/t/'
# Reduced excerpts from audit 52972: the URL points to floor 1, not 10.
TOPIC = 2433723
URL = BASE + f'midnight-echoes-of-the-worldcore-content-update-notes/{TOPIC}'
FIRST = '<p>Read all the changes that are coming in the Midnight: Echoes of the Worldcore content update. </p><p><a href="https://worldofwarcraft.com/en-us/news/24317868">View Full Article</a></p>'
REPLY = ('<blockquote><ul><li><strong>Midnight Herbalism</strong><ul><li>Increased the amount of Deftness granted '
         'from the Bountiful Harvests Specialization.</li></ul></li></ul></blockquote>')


def page(posts, *, dom='', topic=TOPIC):
    stream = [{'topic_id': topic, 'post_number': n, 'cooked': html} for n, html in posts]
    data = {f'topic_{topic}': json.dumps({'id': topic, 'post_stream': {'posts': stream}})}
    return f'<script type="application/json" id="data-preloaded">{json.dumps(data)}</script>{dom}'


class BlizzardPostBodyTests(TestCase):
    def setUp(self):
        self.monitor = PortalPostMonitor(Mock(), None)
        self.monitor.translation_service = Mock(translate_article_fields=Mock(return_value=False))
        self.upload = self.enterContext(patch(
            'botend.controller.plugins.portal.PortalPostMonitor.upload_article_images_in_blocks',
            side_effect=lambda blocks, **kwargs: blocks))

    def blocks(self, html, url):
        with patch.object(self.monitor, '_blizzard_detail_html', return_value=html):
            return self.monitor._fetch_blizzard_tracker_blocks(url)

    def test_us_podcast_saves_title_link_and_no_fabricated_text(self):
        topic = 2446059
        url = BASE + f'{topic}/1'
        video_title = 'Design Philosophy | Episode 10 - The WoW: Forever Podcast'
        href = 'https://www.youtube.com/watch?v=7ZpIqLlEYKw'
        card = (f'<div class="youtube-onebox lazy-video-container" data-video-title="{video_title}">'
                f'<a href="{href}"><img src="https://img.youtube.com/thumbnail.jpg"></a></div>')
        article = WowArticle.objects.create(url=url, source='blizzard_tracker', content='')
        with patch.object(self.monitor, '_blizzard_detail_html', return_value=page([(1, card), (2, REPLY)], topic=topic)):
            self.assertTrue(self.monitor._ensure_article_filled_and_translated(article, 'blizzard_tracker'))
            self.assertFalse(self.monitor._ensure_article_filled_and_translated(article, 'blizzard_tracker'))
        article.refresh_from_db()
        self.assertEqual((article.content, article.content_cn, article.content_blocks_cn), ('', '', ''))
        self.assertIn(video_title, article.content_blocks)
        self.assertIn(href, article.content_blocks)
        self.assertNotIn('thumbnail.jpg', article.content_blocks)
        self.assertNotIn('Herbalism', article.content_blocks)
        self.monitor.translation_service.translate_article_fields.assert_not_called()

    def test_preloaded_selects_requested_floor_not_longest_or_array_index(self):
        html = page([(10, REPLY), (1, FIRST)], dom=f'<main>{REPLY}</main>')
        first = self.blocks(html, URL + '/1')
        self.assertIn('View Full Article', blocks_to_plain_text(first))
        self.assertIn('https://worldofwarcraft.com/en-us/news/24317868', first[0]['html'])
        self.assertNotIn('Herbalism', blocks_to_plain_text(first))
        reply = self.blocks(html, BASE + f'{TOPIC}/10/')
        self.assertIn('Midnight Herbalism', blocks_to_plain_text(reply))
        self.assertNotIn('View Full Article', blocks_to_plain_text(reply))

    def test_crawler_only_requires_topic_and_numbered_floor(self):
        canonical = f'<link rel="canonical" href="{URL}">'
        dom = ''.join(f'<div id="post_{n}" class="topic-body crawler-post"><div class="post" itemprop="text">{body}</div></div>'
                      for n, body in [(1, FIRST), (10, REPLY)])
        self.assertIn('Midnight Herbalism', blocks_to_plain_text(self.blocks(canonical + dom, URL + '/10')))
        for html, url in [(dom, URL + '/10'), (canonical + dom, URL + '/2'),
                          (page([(1, FIRST)], topic=2434760), URL + '/1'),
                          (page([(1, FIRST), (1, REPLY)]), URL + '/1')]:
            with self.subTest(html=html[:60], url=url):
                self.assertEqual(self.blocks(html, url), [])

    def test_overview_follows_official_floor_link_not_mannequins_reply(self):
        # Only the designated floor can select the linked official story.
        url = BASE + 'world-of-warcraft-midnight-eclipse%E2%80%9D-overview/2434760/1'
        intro = ('<p>The ultimate showdown with Xal’atath draws near as Light and Void clash deep within the '
                 'Worldcore in an eclipse like no other.</p><p><a href="https://worldofwarcraft.com/en-us/news/24315285">'
                 'View Full Article</a></p>')
        other = '<h3><strong>Missing Mannequins</strong></h3>'
        html = page([(1, intro), (2, other)], topic=2434760, dom=f'<main>{other}</main>')
        article = WowArticle.objects.create(source='blizzard_tracker', url=url, content='Missing Mannequins',
                                            content_blocks='Old blocks', content_cn='旧译文')
        official = 'https://worldofwarcraft.com/en-us/news/24315285'
        full = [{'type': 'html', 'html': '<p>Complete official overview.</p>', 'official_article_url': official}]
        with patch.object(self.monitor, '_blizzard_detail_html', return_value=html), patch(
            'botend.controller.plugins.portal.PortalPostMonitor.fetch_official_blocks', return_value=full
        ) as fetch:
            self.assertTrue(self.monitor._ensure_article_filled_and_translated(article, 'blizzard_tracker'))
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.args[1], official)
        article.refresh_from_db()
        self.assertEqual(article.content, 'Complete official overview.')
        self.assertEqual(article.description, article.content)
        self.assertIn('https://worldofwarcraft.com/en-us/news/24315285', article.content_blocks)
        self.assertNotIn('Mannequins', article.content_blocks)
        self.assertFalse(article.content_cn)

    def test_href_only_refresh_invalidates_translation_even_without_a_translator(self):
        url = URL + '/1'
        old_href = 'https://example.org/obsolete'
        new_href = 'https://example.org/correct'
        label = 'Source notes'  # ordinary inline link, not a Blizzard full-article CTA

        def link(href, text):
            return f'<p><a href="{href}">{text}</a></p>'

        old_blocks = self.blocks(page([(1, link(old_href, label))]), url)
        body = blocks_to_plain_text(old_blocks)
        article = WowArticle.objects.create(
            source='blizzard_tracker', url=url, content=body, description=body,
            content_blocks=json.dumps(old_blocks), title_cn='公告', content_cn='查看全文',
            content_blocks_cn=json.dumps([{'type': 'html', 'html': link(old_href, '查看全文')}]),
        )
        with patch.object(self.monitor, '_blizzard_detail_html', return_value=page([(1, link(new_href, label))])) as detail:
            self.assertTrue(self.monitor._ensure_article_filled_and_translated(article, 'blizzard_tracker'))
        detail.assert_called_once_with(url)
        article.refresh_from_db()
        self.assertEqual(article.content, body)
        self.assertIn(new_href, article.content_blocks)
        self.assertNotIn(old_href, article.content_blocks)
        self.assertFalse(article.content_blocks_cn)
        self.assertFalse(article.content_cn)
        self.assertEqual(article.title_cn, '公告')

    def test_unchanged_short_and_complete_long_bodies_preserve_translations(self):
        for repeats, should_fetch in [(1, True), (20, False)]:
            with self.subTest(repeats=repeats):
                url = URL + f'/{repeats}'
                html = page([(repeats, '<p>' + 'Official update. ' * repeats + '</p>')])
                blocks = self.blocks(html, url)
                body = blocks_to_plain_text(blocks)
                article = WowArticle.objects.create(
                    source='blizzard_tracker', url=url, description=body, content=body,
                    content_blocks=json.dumps(blocks, indent=2), content_cn='官方更新',
                    content_blocks_cn=json.dumps([{'type': 'paragraph', 'text': '官方更新'}]),
                )
                with patch.object(self.monitor, '_blizzard_detail_html', return_value=html) as detail, \
                        patch.object(article, 'save', wraps=article.save) as save:
                    self.assertFalse(self.monitor._ensure_article_filled_and_translated(article, 'blizzard_tracker'))
                if should_fetch:
                    detail.assert_called_once_with(url)
                else:
                    detail.assert_not_called()
                save.assert_not_called()

    def test_rss_missing_floor_preserves_stored_body_fields(self):
        url = URL + '/1'
        old = dict(description='Old summary', content='Old body', content_blocks='Old blocks',
                   content_cn='旧正文', content_blocks_cn='旧结构')
        article = WowArticle.objects.create(source='blizzard_tracker', url=url, **old)
        rss = f'<rss><channel><item><title>News</title><link>{url}</link></item></channel></rss>'
        detail = page([(10, REPLY)], dom=f'<main>{REPLY}</main>')
        self.monitor.req.get.side_effect = [SimpleNamespace(status_code=200, text=rss),
                                            SimpleNamespace(status_code=200, text=detail, url=url)]
        self.monitor._update_bluepost_feed(US_FORUM_URL)
        article.refresh_from_db()
        self.assertEqual(article.title, 'News')
        self.assertEqual({k: getattr(article, k) for k in old}, old)
        self.upload.assert_not_called()
        self.monitor.translation_service.translate_article_fields.assert_not_called()

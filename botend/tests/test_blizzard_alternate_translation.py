"""Ownership and publication through the alternate worker's real scan and field saves."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from django.db import connections
from django.test import TransactionTestCase

from botend.controller.plugins.portal.PortalArticleTranslateMonitor import PortalArticleTranslateMonitor
from botend.models import WowArticle
from botend.services.article_content_service import dumps_blocks
from botend.services.article_translation_service import ArticleTranslationService
from botend.services.wow_news_glossary_service import WowNewsGlossary


class AlternateBlizzardTranslationTests(TransactionTestCase):
    def setUp(self):
        self.monitor = PortalArticleTranslateMonitor.__new__(PortalArticleTranslateMonitor)
        wrong_reply = ('Annonce: a different reply from the same topic. ' * 7)[:284]
        self.fetch = Mock(return_value=f'<main><p>{wrong_reply}</p></main>')
        self.monitor._fetch_html = self.fetch
        self.enterContext(patch('botend.controller.plugins.portal.PortalArticleTranslateMonitor.time.sleep'))
        service = ArticleTranslationService(engine=Mock(), glossary=WowNewsGlossary.empty())
        service._glossary_for_article = Mock(return_value=WowNewsGlossary.empty())
        service.translate_title = Mock(return_value='草稿标题')
        self.translate_content = Mock(return_value='草稿正文')
        service.translate_content = self.translate_content
        service.translate_content_blocks = Mock(return_value=[{'type': 'paragraph', 'text': '草稿正文'}])
        self.monitor.translation_service = service

    def article(self, number, **overrides):
        return WowArticle.objects.create(**{
            'source': 'blizzard_tracker', 'category': 'bluepost', 'title': 'Annonce',
            'url': f'https://us.forums.blizzard.com/en/wow/t/news/{number}/1',
            'content': 'An ordinary forum announcement.', **overrides,
        })

    def test_missing_forum_bodies_do_not_fetch_or_consume_slots(self):
        body = 'An ordinary forum announcement.'
        ordinary = self.article(1)
        full = self.article(2, title_cn='已有标题', content_blocks=dumps_blocks([{
            'type': 'paragraph', 'text': body,
            'official_article_url': 'https://worldofwarcraft.com/en-us/news/24316984',
        }]))
        other = self.article(3, source='wowhead', category='news', url='https://example.test/news')
        missing = [self.article(10 + n, content=(None, '', ' \n\t')[n % 3],
                                category='bluepost' if n % 2 else 'news').pk for n in range(12)]
        before = list(WowArticle.objects.filter(pk__in=missing).order_by('pk').values())
        self.monitor.scan('')
        self.fetch.assert_not_called()
        self.assertEqual(list(WowArticle.objects.filter(pk__in=missing).order_by('pk').values()), before)
        for row in (ordinary, full, other):
            row.refresh_from_db()
            self.assertEqual(row.content_cn, '草稿正文')
        self.assertEqual(ordinary.title_cn, '草稿标题')
        self.assertEqual(full.title_cn, '已有标题')
        self.assertIn('草稿正文', full.content_blocks_cn)

    def test_writer_wins_between_title_and_body_translation(self):
        # Title-only edits (including non-English source titles) and translation-only
        # edits matter even when the original body has not changed.
        for n, edit in enumerate((
            {'content': 'Verified full article', 'content_blocks': '[{"type":"paragraph","text":"Full"}]',
             'description': 'Verified full article', 'title_cn': '正式标题', 'content_cn': '完整译文',
             'content_blocks_cn': '[{"type":"paragraph","text":"完整译文"}]'},
            {'title': 'Ankündigung'}, {'title_cn': '编辑标题'}, {'content_blocks_cn': '编辑段落'},
        )):
            with self.subTest(edit=edit):
                row = self.article(n + 1)
                query = WowArticle.objects.filter(pk=row.pk)
                expected = {**query.values().get(), **edit}
                seen = []

                def publish():
                    try:
                        seen.append(query.values_list('title_cn', flat=True).get())
                        query.update(**edit)
                    finally:
                        connections.close_all()

                def finish_translation(*args, **kwargs):
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        pool.submit(publish).result(timeout=5)
                    return '过时正文'

                self.translate_content.side_effect = finish_translation
                self.monitor.scan('')
                self.assertEqual(seen, [None], 'the title draft leaked before publication')
                self.assertEqual(query.values().get(), expected)
                row.delete()

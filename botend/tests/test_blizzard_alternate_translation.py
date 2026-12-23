"""Ownership and publication through the alternate worker's real scan and field saves."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import Mock, patch

from django.db import connections
from django.test import TransactionTestCase
from django.utils import timezone

from botend.controller.plugins.portal.PortalArticleTranslateMonitor import PortalArticleTranslateMonitor
from botend.models import MonitorTask, WowArticle
from botend.services.article_content_service import dumps_blocks
from botend.services.article_presentation import article_presentation_rows, materialize_presentation, read_presentation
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
            self.assertIn('草稿正文', row.content_cn)
        self.assertEqual(ordinary.content_cn, '草稿正文')
        self.assertEqual(other.content_cn, '草稿正文')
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

    def test_partial_sweep_retries_once_without_delaying_new_articles(self):
        english = 'The 4pc bonus increases damage dealt by 20%.'
        html = f'<p>{english}</p>'
        self.monitor.task = MonitorTask.objects.create(name='PortalArticleTranslateMonitor', target='')
        self.monitor.translation_service.engine.available.return_value = False
        old = self.article(1, title_cn='旧标题', content=english,
                           content_cn=dumps_blocks([{'original': english, 'translated': '4件套使造成的伤害提高20%。'}]),
                           content_blocks=dumps_blocks([{'type': 'html', 'html': html}]),
                           content_blocks_cn=dumps_blocks([{'type': 'html', 'html': html, 'original_html': html}]),
                           publish_time=timezone.now() - timedelta(days=11))
        articles = [self.article(i, title_cn='已有标题', content=old.content,
                                 content_cn=old.content_cn if i != 2 else '[{"original":"ambiguous","translated":"有旧译"}]',
                                 content_blocks=old.content_blocks, content_blocks_cn=old.content_blocks_cn)
                    for i in (2, 3, 4)]
        source = f'{html}<p>Another effect triggers after the main attack lands.</p>'
        articles[1].content_blocks = dumps_blocks([{'type': 'html', 'html': source}])
        articles[1].content_blocks_cn = dumps_blocks([{'type': 'html', 'original_html': source, 'html': source}])
        articles[1].save(update_fields=['content_blocks', 'content_blocks_cn'])
        with patch.object(self.monitor.translation_service, 'repair_missing_blocks', wraps=
                          self.monitor.translation_service.repair_missing_blocks) as repair:
            self.monitor.scan('')
            self.assertEqual([call.args[0].pk for call in repair.call_args_list], [obj.pk for obj in articles[:2]])
            articles[1].refresh_from_db()
            self.assertIn('4件套使造成的伤害提高20%', articles[1].content_blocks_cn)
            self.monitor.task.refresh_from_db()
            engine = self.monitor.translation_service.engine
            engine.available.return_value = True
            engine.send_message.side_effect = lambda prompt, **_: (
                json.dumps(['另一项效果在主要攻击命中后触发。']) if 'Another effect' in prompt else ''
            )
            self.monitor.scan('')
            self.monitor.scan('')
            self.assertEqual([call.args[0].pk for call in repair.call_args_list],
                             [obj.pk for obj in articles] + [obj.pk for obj in articles[:2]])
            self.assertIn('4件套使造成的伤害提高20%', repair.call_args_list[-1].args[0].content_blocks_cn)
            articles[1].refresh_from_db()
            self.assertIn('另一项效果在主要攻击命中后触发。', articles[1].content_blocks_cn)
        self.assertEqual(engine.send_message.call_count, 2)
        self.fetch.assert_not_called()

    def test_late_old_body_reuses_first_pass_translation_below_sweep_cursor(self):
        english = 'The 4pc bonus increases damage dealt by 20%.'
        chinese = '4件套使造成的伤害提高20%。'
        html = f'<p>{english}</p>'
        blocks = [{'type': 'html', 'html': html}]
        old = self.article(1, source='wowhead', category='news', content='', title_cn='已有标题')
        self.monitor.task = MonitorTask.objects.create(name='PortalArticleTranslateMonitor', target='',
                                                       flag=f'article-rich-gap:{old.pk + 1}')
        self.monitor._fetch_content_blocks = Mock(return_value=blocks)
        self.translate_content.return_value = dumps_blocks([{'original': english, 'translated': chinese}])
        service = self.monitor.translation_service
        service.translate_content_blocks.return_value = [{**blocks[0], 'original_html': html}]
        self.monitor.scan('')
        old.refresh_from_db()
        self.assertIn(chinese, old.content_blocks_cn)
        self.assertEqual(old.content_blocks, dumps_blocks(blocks))
        self.assertEqual(materialize_presentation(old.pk), 'published')
        old.refresh_from_db()
        published = article_presentation_rows(WowArticle.objects).get(pk=old.pk)
        self.assertIn(chinese, read_presentation(published)['content_blocks_cn'][0]['html'])
        self.monitor.scan('')
        self.assertEqual(service.translate_content_blocks.call_count, 1)
        service.engine.send_message.assert_not_called()

    def test_partial_sweep_requeues_article_making_progress_across_multiple_passes(self):
        # 超过单次 model_slots(16) 的多段漏译应在取得进展后继续续补，而非一轮重试后永久丢弃。
        paragraphs = [f'<p>Unique sentence number {i} changes class tuning by 10%.</p>' for i in range(20)]
        source_html = ''.join(paragraphs)
        self.monitor.task = MonitorTask.objects.create(name='PortalArticleTranslateMonitor', target='')
        article = self.article(
            50, source='wowhead', category='news', title_cn='已有标题',
            content=' '.join(f'Unique sentence number {i} changes class tuning by 10%.' for i in range(20)),
            content_cn='[{"original":"x","translated":"y"}]',
            content_blocks=dumps_blocks([{'type': 'html', 'html': source_html}]),
            content_blocks_cn=dumps_blocks([{'type': 'html', 'original_html': source_html, 'html': source_html}]),
        )
        engine = self.monitor.translation_service.engine
        engine.available.return_value = True
        engine.send_message.side_effect = lambda prompt, **_: json.dumps(
            [f'第{item.split()[3]}句职业调整10%。' for item in json.loads(prompt.split('输入JSON：\n', 1)[1])],
            ensure_ascii=False,
        )
        # 第一轮修复前 16 段并把剩余 4 段加入 retry_next
        self.monitor.scan('')
        self.monitor.task.refresh_from_db()
        self.assertIn(f':{article.pk}', self.monitor.task.flag)
        # 第二轮重试把剩余 4 段全部修完并清空 retry_next
        self.monitor.scan('')
        article.refresh_from_db()
        repaired_html = json.loads(article.content_blocks_cn)[0]['html']
        self.assertNotIn('Unique sentence number', repaired_html)
        self.assertIn('第19句职业调整10%。', repaired_html)
        self.monitor.task.refresh_from_db()
        self.assertTrue(self.monitor.task.flag.endswith(':'))

    def test_translate_monitor_does_not_require_browser(self):
        self.assertFalse(PortalArticleTranslateMonitor.requires_browser)

from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import connection, transaction, IntegrityError
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone as django_timezone

from botend.services import news_snapshot

from botend.models import PtrSpotlightItem, PtrSpotlightSettings
from botend.services import ptr_spotlight as spotlight


class SpotlightDefaultsTests(TestCase):
    def test_seeded_home_and_no_read_time_resurrection(self):
        context = spotlight.page_context()
        settings = context['settings']
        self.assertEqual((settings.pk, settings.title, settings.news_heading, settings.tools_heading,
                          settings.enabled, settings.auto_news), (1, '12.2 测试服', '测试服新闻', '测试服工具', True, True))
        self.assertIsNone(context['countdown'])
        self.assertEqual([(t.title, t.description, t.icon, t.url) for t in context['tools']], [
            ('冒险手册', '查看首领机制与副本掉落', 'globe', '/portal/adventure-journal/?tier=-122'),
            ('职业配装器', '搭配测试服装备，比较属性', 'tools', '/portal/gear-builder/?branch=ptr'),
            ('天赋模拟器', '编辑与导出测试服天赋', 'chart', '/portal/talents/?version=ptr'),
            ('PTR 大秘境 DPS 榜单', '12.2 测试服 15+ 限时 Top-20 跨副本排名', 'chart', '/portal/ptr/mplus/dps-rankings/'),
            ('PTR 全职业数据', '测试服各专精天赋、属性、装备与日志样本', 'tools', '/portal/ptr/specs/'),
            ('PTR 专精模拟资料', '12.2 测试服 33 专精天赋、380 装备与择优 APL 配置', 'tools', '/portal/simc-reference/?branch=ptr'),
            ('PTR 模拟排行榜', '12.2 测试服全专精单体与五目标 SimC 实测 DPS 排名', 'chart', '/portal/simc-reference/rankings/?branch=ptr'),
            ('PTR 大秘境怪物数据库', '查看测试服副本地图、敌方技能和公开战斗记录', 'tools', '/portal/ptr/mplus/monsters/'),
            ('PTR MDT 路线', '12.2 测试服第三赛季 8 副本路线规划与分享码导入导出', 'globe', '/portal/mythic-planner/?season=midnight-season-3'),
        ])
        PtrSpotlightItem.objects.all().delete()
        self.assertEqual(spotlight.page_context()['tools'], [])
        PtrSpotlightSettings.objects.all().delete()
        self.assertEqual(spotlight.page_context(), {'settings': None, 'tools': [], 'countdown': None})

    def test_simc_links_idempotent_and_trinkets_initially_hidden(self):
        from importlib import import_module
        from types import SimpleNamespace
        from bs4 import BeautifulSoup
        from django.apps import apps

        migration = import_module('botend.migrations.0309_ptr_simc_spotlight_tools')
        migration.add_ptr_simc_tools(apps, SimpleNamespace(connection=connection))
        self.assertEqual(PtrSpotlightItem.objects.filter(kind='tool').count(), 10)
        soup = BeautifulSoup(self.client.get('/').content, 'html.parser')
        urls = [a['href'] for a in soup.select('#home-ptr-spotlight .home-ptr-tool-links a')]
        self.assertIn('/portal/mythic-planner/?season=midnight-season-3', urls)
        for _, _, url, _, enabled in migration.TOOLS:
            self.assertEqual(url in urls, enabled)
            self.assertEqual(PtrSpotlightItem.objects.get(url=url).enabled, enabled)
        PtrSpotlightItem.objects.filter(kind='tool').update(enabled=True)
        page = BeautifulSoup(self.client.get('/').content, 'html.parser')
        subtitles = page.select('#home-ptr-spotlight .home-ptr-tool-links small')
        self.assertEqual(len(subtitles), 10)
        self.assertTrue(all(node.get('title') == node.get_text() for node in subtitles))

    def test_settings_and_tools_reflect_edits(self):
        first, second, third, rankings, specs, *extra = spotlight.page_context()['tools']
        PtrSpotlightItem.objects.filter(pk=first.pk).update(enabled=False)
        PtrSpotlightItem.objects.filter(pk=third.pk).update(position=second.position, url='/edited/')
        PtrSpotlightSettings.objects.update(title='新标题')
        context = spotlight.page_context()
        self.assertEqual(context['settings'].title, '新标题')
        self.assertEqual([(x.pk, x.url) for x in context['tools']], [
            (second.pk, second.url), (third.pk, '/edited/'), (rankings.pk, rankings.url), (specs.pk, specs.url),
            *((x.pk, x.url) for x in extra),
        ])
        PtrSpotlightSettings.objects.update(enabled=False)
        with patch.object(spotlight, 'read_home_ptr_news') as read:
            self.assertEqual(spotlight.page_context(), {'settings': None, 'tools': [], 'countdown': None})
            self.assertEqual(spotlight.news_payload()['data'], [])
            read.assert_not_called()

    def test_countdown_context_uses_beijing_time_and_defaults(self):
        PtrSpotlightSettings.objects.update(
            countdown_target=datetime(2027, 1, 20, 23, tzinfo=timezone.utc),
            countdown_label='  ', countdown_done_text='  ',
        )
        with django_timezone.override('America/Los_Angeles'), self.assertNumQueries(2):
            context = spotlight.page_context()
        self.assertEqual(context['countdown'], {
            'label': '测试服倒计时',
            'target_iso': '2027-01-21T07:00:00+08:00',
            'target_display': '2027-01-21 07:00',
            'done_text': '已开启',
        })
        PtrSpotlightSettings.objects.update(countdown_label='  预计开启  ', countdown_done_text='  测试中 ')
        countdown = spotlight.page_context()['countdown']
        self.assertEqual((countdown['label'], countdown['done_text']), ('预计开启', '测试中'))

    def test_model_validation_and_database_constraints(self):
        base = dict(kind='news', title='Title', url='/news/1/')
        for url in ('https://example.org/a?x=y#z', '/a?x=y', '/'):
            PtrSpotlightItem(**{**base, 'url': url}).full_clean()
        for url in ('//example.org', '///external', 'relative/path', 'http://example.org/',
                    'javascript:a', '/\\outside', '/test\nmore', '/test\x7fmore', ' /leading',
                    'https://u:p@example.org/', 'https://@example.org', 'https://example.org:99999/a'):
            with self.subTest(url=url), self.assertRaises(ValidationError):
                PtrSpotlightItem(**{**base, 'url': url}).full_clean()
        for fields in ({'title': 'x' * 241}, {'description': 'x' * 501}, {'url': '/' + 'x' * 2048},
                       {'icon': '<svg>'}, {'kind': 'auto'}, {'position': -1}, {'source_article_id': 0},
                       {'source_article_id': 1, 'kind': 'tool'}):
            with self.subTest(fields=list(fields)), self.assertRaises(ValidationError):
                PtrSpotlightItem(**{**base, **fields}).full_clean()
        PtrSpotlightItem.objects.create(**base, source_article_id=5)
        for fields in ({'source_article_id': 5}, {'kind': 'tool', 'source_article_id': 2}, {'source_article_id': 0}):
            with self.subTest(fields=fields), self.assertRaises(IntegrityError), transaction.atomic():
                PtrSpotlightItem.objects.create(**{**base, **fields})
        with self.assertRaises(IntegrityError), transaction.atomic():
            PtrSpotlightSettings.objects.create(pk=2)


class SpotlightCompositionTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        override = self.settings(NEWS_SNAPSHOT_ROOT=self.root)
        override.enable()
        self.addCleanup(override.disable)

    def publish(self):
        at = datetime(2026, 12, 1, tzinfo=timezone.utc)
        def article(pk, **extra):
            return {**dict(id=pk, title=f'[PTR] 12.2 News {pk}', title_cn='', source='wowhead', category='news',
                           publish_time=at, url=f'https://example.org/{pk}', author='', reply_count=0,
                           nga_board_id='', content_flag='', translation_flag='', preview=''), **extra}
        rows = [article(8, source='nga'), article(7, title_cn='职业 FeEdBaCk')]
        rows += [article(pk) for pk in range(6, 0, -1)]
        with patch.object(news_snapshot, 'lightweight_rows', return_value=rows), patch.object(news_snapshot, '_ptr_originals', return_value={}):
            self.assertTrue(news_snapshot.refresh_news_snapshot())

    def test_disabled_autofill_and_explicit_source_still_use_two_queries(self):
        self.publish()
        PtrSpotlightSettings.objects.update(auto_news=False)
        PtrSpotlightItem.objects.create(kind='news', title='编辑置顶', url='/portal/article/5/', source_article_id=5)
        with self.assertNumQueries(2):
            payload = spotlight.news_payload()
        self.assertEqual(set(payload), {'status', 'data', 'snapshot'})
        self.assertEqual([(row['id'], row['title']) for row in payload['data']], [(5, '编辑置顶')])

    def news(self, title, url, **fields):
        return PtrSpotlightItem.objects.create(kind='news', title=title, url=url, **fields)

    def test_real_snapshot_preview_and_public_budget(self):
        self.publish()
        with self.assertNumQueries(0):
            before = news_snapshot.read_home_ptr_news()
            preview = spotlight.automatic_rows()
        with CaptureQueriesContext(connection) as captured:
            self.assertEqual(spotlight.news_payload(), before)
        self.assertEqual(len(captured), 2)
        for query, model in zip(captured, (PtrSpotlightSettings, PtrSpotlightItem)):
            self.assertIn(model._meta.db_table, query['sql'])
            self.assertNotIn(' JOIN ', query['sql'].upper())
            self.assertTrue(query['sql'].upper().startswith('SELECT '))
        self.assertEqual([r['source_article_id'] for r in preview], [6, 5, 4, 3, 2, 1])
        self.assertEqual((preview[0]['display_title'], preview[0]['href']), ('[PTR] 12.2 News 6', '/portal/article/6/'))
        self.news('隐藏来源', '/disabled', source_article_id=6, enabled=False)
        self.news('原文已离开候选', '/absent', source_article_id=7)
        self.news('NGA 换标题', '/local', source_article_id=8)
        edited = self.news('改标题', '/new', source_article_id=5, position=1)
        hand = self.news('手工', '/portal/article/3/', position=0)
        self.news('同链接不重复', hand.url, position=0)
        self.news('另一手工', '/distinct', position=0)
        for title, url in [('Filtered FeedBack', '/safe'), ('测试反馈', '/safe-cn'), ('论坛', 'https://bbs.nga.cn/read.php?tid=1'),
                           ('论坛详情', '/portal/nga/8/'), ('同站论坛', 'https://wowdaily.cn/portal/nga/8/')]:
            self.news(title, url)
        rows = spotlight.news_payload()['data']
        self.assertEqual([r['title'] for r in rows], ['手工', '另一手工', '改标题'] + [f'[PTR] 12.2 News {i}' for i in (4, 2, 1)])
        self.assertEqual([r['id'] for r in rows], [None, None, 5, 4, 2, 1])
        self.assertEqual((rows[2]['href'], rows[2]['source'], rows[2]['publish_time']),
                         ('/new', 'wowhead', preview[1]['publish_time']))
        self.assertEqual(spotlight.automatic_rows(), preview)
        edited.enabled = False
        edited.save(update_fields=['enabled'])
        self.assertNotIn(5, [r['id'] for r in spotlight.news_payload()['data']])
        hand.delete()
        self.assertNotIn('手工', [r['title'] for r in spotlight.news_payload()['data']])
        self.assertEqual(news_snapshot.read_home_ptr_news(), before)

    def test_manual_unavailable_pending_and_no_auto(self):
        self.assertEqual(spotlight.news_payload()['snapshot']['state'], 'pending')
        self.news('独立推荐', '/manual')
        self.news('依赖来源', '/pin', source_article_id=9)
        def check_manual(state):
            payload = spotlight.news_payload()
            self.assertEqual((payload['status'], payload['snapshot']['state']), ('success', 'pending'))
            if state == 'error':
                self.assertEqual(payload['snapshot']['auto_state'], 'error')
            self.assertEqual([(r['title'], r['href'], r['id']) for r in payload['data']], [('独立推荐', '/manual', None)])
        check_manual('pending')
        (self.root / 'index.json').write_text('{')
        with self.assertLogs(spotlight.logger, level='WARNING'):
            check_manual('error')
        (self.root / 'index.json').unlink()
        self.publish()
        PtrSpotlightSettings.objects.update(auto_news=False)
        self.assertEqual([r['id'] for r in spotlight.news_payload()['data']], [None])
        self.news('当前来源', '/pin-active', source_article_id=5)
        self.assertEqual([r['id'] for r in spotlight.news_payload()['data']], [None, 5])
        self.assertEqual(len(spotlight.automatic_rows()), 6)
        (self.root / 'index.json').unlink()
        check_manual('pending')
        self.assertEqual(self.client.get('/portal/api/home/ptr-news/').status_code, 202)
        (self.root / 'index.json').write_text('{')
        with self.assertLogs(spotlight.logger, level='WARNING'):
            check_manual('error')
            PtrSpotlightItem.objects.filter(source_article_id__isnull=True).delete()
            self.assertEqual(self.client.get('/portal/api/home/ptr-news/').status_code, 503)

    def test_exact_id_and_href_not_titles(self):
        rows = [dict(id=pk, title='共享标题', title_cn='', href=href, publish_time='', source='wowhead')
                for pk, href in ((9, '/a'), (9, '/b'), (8, '/a'), (7, ''), (6, ''))]
        with patch.object(spotlight, 'read_home_ptr_news', return_value={
                'status': 'success', 'snapshot': {'state': 'ready'}, 'data': rows}):
            self.assertEqual([r['id'] for r in spotlight.news_payload()['data']], [9, 7, 6])

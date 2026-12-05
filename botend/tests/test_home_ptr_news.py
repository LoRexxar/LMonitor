"""Homepage PTR panel: exercise the public route using real immutable snapshot files."""
from datetime import datetime, timedelta, timezone
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase
from django.urls import resolve

from botend.services import news_snapshot as ns


class HomePtrNewsTests(SimpleTestCase):
    url = '/portal/api/home/ptr-news/'
    published = datetime(2026, 12, 4, tzinfo=timezone.utc)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        override = self.settings(NEWS_SNAPSHOT_ROOT=self.root)
        override.enable()
        self.addCleanup(override.disable)

    def row(self, pk, title, source='nga', **extra):
        return dict(dict(id=pk, title=title, title_cn='', source=source, category='news',
                         publish_time=self.published, url='https://example.org/source', author='',
                         reply_count=0, nga_board_id='310', content_flag='', translation_flag=''), **extra)

    def publish(self, rows):
        with patch.object(ns, 'lightweight_rows', return_value=sorted(
                rows, key=lambda r: (r['publish_time'], r['id']), reverse=True)):
            self.assertTrue(ns.refresh_news_snapshot())

    def get(self, **params):
        with patch.object(ns, '_write', side_effect=AssertionError('write on GET')):
            response = resolve(self.url).func(RequestFactory().get(self.url, params))
        return response.status_code, json.loads(response.content)

    def old_home(self):
        index = ns._index()
        assert index is not None
        home = ns._content(index['home'])
        sections = {k: v for k, v in home['sections'].items() if k != 'ptr_12_2'}
        index['home'] = ns._save_content({**home, 'sections': sections})
        index['generation'] = ns._digest({k: v for k, v in index.items() if k not in ('generation', 'generated_at')})
        ns._write(self.root / 'index.json', index)

    def test_latest_six_from_current_and_warm_prior_format(self):
        board = dict(blizzard_topic__category__game_version='test', blizzard_topic__category__external_id=353,
                     blizzard_topic__category__name='Midnight: Eclipse PTR', category='bluepost')
        rows = [self.row(100, 'Patch 12.2 PTR', publish_time=self.published - timedelta(days=30)),
                self.row(2, '[PTR] 12.2 套装', url='javascript:alert(1)'),
                self.row(3, '至暗之夜：临界蚀刻团队副本测试时间表', 'exwind'),
                self.row(4, 'Feedback: The Gearhold (Heroic)', 'blizzard_tracker', **board),
                self.row(5, 'Midnight: Eclipse PTR Development Notes', 'wowhead'),
                self.row(6, '[正式服] Patch 12.2.0 PTR', 'icy_veins'),
                self.row(7, 'Armor sets', 'nga', title_cn='【PTR】12.2职业套装'),
                self.row(8, '12.1.7 PTR notes', 'blizzard_tracker', **board),
                self.row(9, '[PTR] 12.2 Classic beta'), self.row(10, '[PTR] 12.2 Forever Beta'),
                self.row(11, '[PTR] generic changes'), self.row(12, 'Patch 12.2 live notes'),
                self.row(13, '[PTR] 12.2.5 changes'), self.row(14, '[PTR] 12.20 changes'),
                self.row(15, 'Generic feedback', 'blizzard_tracker',
                         **{**board, 'blizzard_topic__category__external_id': 23,
                            'blizzard_topic__category__name': 'In Development'}),
                self.row(16, 'Patch 12.2 PTR comparison with 11.2'),
                self.row(17, 'Patch 12.2 PTR', title_cn='12.1.7测试服'),
                self.row(18, 'PTR buffed by 12.2%'), self.row(20, '[Beta] 12.2 changes'),
                self.row(19, '12.2 PTR feedback', 'blizzard_tracker',
                         **{**board, 'blizzard_topic__category__name': 'Classic PTR'})]
        self.publish(rows)
        for legacy in (False, True):
            if legacy:
                self.old_home()
            with self.subTest(legacy=legacy), patch.object(ns, '_content', wraps=ns._content) as reads:
                code, payload = self.get(start_date='invalid', versions='retail', limit='1')
                self.assertEqual(code, 200)
                self.assertEqual(payload['snapshot']['state'], 'ready')
                result = payload['data']
                self.assertEqual([r['id'] for r in result], [7, 6, 5, 4, 3, 2])
                self.assertEqual([r['href'] for r in result], ['https://example.org/source', '/portal/article/6/',
                    '/portal/article/5/', '/portal/article/4/', 'https://example.org/source', ''])
                self.assertTrue(all(r['home_news_version'] == 'test' for r in result))
                self.assertLessEqual(reads.call_count, 2 if legacy else 1)

    def test_patch_context_and_wowhead_branch_in_both_generations(self):
        title = '[WoW]Patch 12.2 Development Notes'
        self.publish([
            self.row(1, '[PTR] Cooldown reduced to 12.2 seconds'),
            self.row(2, '[PTR] Patch 12.2: cast time reduced to 1.5 seconds'),
            self.row(3, title, 'wowhead', url='https://www.wowhead.com/beta/news/development-notes-12345'),
            self.row(4, title, 'wowhead', url='https://www.wowhead.com/ptr/news/development-notes-12345'),
            self.row(5, '[PTR] 冷却时间缩短至12.2秒'),
            self.row(6, '[PTR] Class changes in 12.2'),
            self.row(7, 'Class changes in 12.2.5', 'blizzard_tracker', category='bluepost',
                     blizzard_topic__category__external_id=353, blizzard_topic__category__game_version='test',
                     blizzard_topic__category__name='Midnight: Eclipse PTR'),
        ])
        for legacy in (False, True):
            if legacy:
                self.old_home()
            with self.subTest(legacy=legacy):
                code, payload = self.get()
                self.assertEqual(code, 200)
                self.assertEqual([r['id'] for r in payload['data']], [6, 4, 2])

    def test_published_result_can_come_from_beyond_the_legacy_read_budget(self):
        with patch.object(ns, 'CHUNK_SIZE', 1):
            self.publish([self.row(i, 'Generic PTR feedback') for i in range(4)] + [
                self.row(10, '[PTR] 12.2 raid', publish_time=self.published - timedelta(days=40))])
        ns._write(self.root / 'failure.json', {'message': 'previous generation'})
        code, payload = self.get(days='1')
        self.assertEqual((code, payload['snapshot']['state'], [r['id'] for r in payload['data']]),
                         (200, 'stale', [10]))
        index = ns._index()
        assert index is not None
        (self.root / index['home']).unlink()
        self.assertEqual(self.get()[0], 503)

    def test_empty_pending_and_bounded_legacy_reads(self):
        self.assertEqual(self.get()[0], 202)
        with patch.object(ns, 'CHUNK_SIZE', 1):
            self.publish([self.row(i, 'Generic PTR feedback') for i in range(20)])
        code, payload = self.get()
        self.assertEqual((code, payload['snapshot']['state'], payload['data']), (200, 'ready', []))
        self.old_home()
        with patch.object(ns, '_content', wraps=ns._content) as reads:
            code, payload = self.get()
        self.assertEqual((code, payload['snapshot']['state']), (202, 'pending'))
        self.assertLessEqual(reads.call_count, 3)

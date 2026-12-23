"""Homepage PTR panel: exercise the public route using real immutable snapshot files."""
from datetime import datetime, timedelta, timezone
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup
from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import resolve

from botend.models import PtrSpotlightItem, PtrSpotlightSettings, WowArticle
from botend.services import news_snapshot as ns
from botend.services.snapshot_cache_gc import Reader, publish_snapshot_index


class HomePtrNewsTests(TestCase):
    url = '/portal/api/home/ptr-news/'
    published = datetime(2026, 12, 4, tzinfo=timezone.utc)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        override = self.settings(NEWS_SNAPSHOT_ROOT=self.root)
        override.enable()
        self.addCleanup(override.disable)

    def row(self, pk, title, source='exwind', **extra):
        return dict(dict(id=pk, title=title, title_cn='', source=source, category='news',
                         publish_time=self.published, url=f'https://example.org/source/{pk}', author='',
                         reply_count=0, nga_board_id='310', content_flag='', translation_flag=''), **extra)

    def publish(self, rows):
        with patch.object(ns, '_ptr_originals', return_value={}), patch.object(ns, 'lightweight_rows', return_value=sorted(
                rows, key=lambda r: (r['publish_time'], r['id']), reverse=True)):
            self.assertTrue(ns.refresh_news_snapshot())

    def get(self, **params):
        with CaptureQueriesContext(connection) as queries, patch.object(ns, '_write', side_effect=AssertionError('write on GET')):
            response = resolve(self.url).func(RequestFactory().get(self.url, params))
        for query in queries:
            self.assertNotIn(WowArticle._meta.db_table, query['sql'])
        return response.status_code, json.loads(response.content)

    def test_spotlight_headings_keep_editorial_configuration(self):
        PtrSpotlightSettings.objects.update(title='编辑专区', news_heading='编辑资讯', tools_heading='编辑工具')
        panel = BeautifulSoup(self.client.get('/').content, 'html.parser').select_one('#home-ptr-spotlight')
        self.assertEqual([heading.get_text(strip=True) for heading in panel.select('h2, .home-ptr-panel h3')],
                         ['编辑专区', '测试日程', '编辑资讯', '开发笔记', '编辑工具', 'PTR 改动挖掘'])

    def test_editorial_response_revalidates_edits_even_without_a_new_snapshot(self):
        def get(tag=''):
            return resolve(self.url).func(RequestFactory().get(self.url, HTTP_IF_NONE_MATCH=tag))

        manual = PtrSpotlightItem.objects.create(kind='news', title='手动推荐', url='/portal/news/', position=1)
        pending = get('*')
        self.assertEqual((pending.status_code, pending['Cache-Control'], pending['Retry-After']),
                         (202, 'no-store', '15'))
        rows = json.loads(pending.content)['data']
        self.assertEqual([(r['title'], r['href']) for r in rows], [(manual.title, manual.url)])

        self.publish([self.row(1, '[PTR] 12.2 update')])
        ready = get()
        self.assertIn('no-cache', ready['Cache-Control'])
        self.assertEqual(get('W/' + ready['ETag']).status_code, 304)
        manual.title = '已编辑'
        manual.save()
        edited = get(ready['ETag'])
        self.assertEqual(edited.status_code, 200)
        self.assertEqual([r['title'] for r in json.loads(edited.content)['data']], [manual.title, '[PTR] 12.2 update'])
        self.assertNotEqual(edited['ETag'], ready['ETag'])

    def old_home(self, old_cards=None, section='ptr_12_2'):
        index = ns._index()
        assert index is not None
        home = ns._content(index['home'])
        sections = {k: v for k, v in home['sections'].items() if k not in ('ptr_12_2', 'ptr_12_2_v2')}
        if old_cards is not None:
            sections[section] = old_cards
        index.pop('ptr_candidates', None)
        index['home'] = ns._save_content({**home, 'sections': sections})
        index['generation'] = ns._digest({k: v for k, v in index.items() if k not in ('generation', 'generated_at')})
        with ns._lock(self.root / 'publish.lock'):
            publish_snapshot_index('news', self.root, index)

    def test_hide_backfills_from_published_candidates_and_unchanged_v2_upgrades(self):
        WowArticle.objects.bulk_create([
            WowArticle(pk=i, source='wowhead', category='news', title=f'[PTR] 12.2 story {i}',
                       url=f'https://example.org/{i}', publish_time=self.published) for i in range(1, 9)])
        self.assertTrue(ns.refresh_news_snapshot())
        latest = ns.read_home_news('ptr_12_2')['data']
        self.assertEqual([r['id'] for r in latest], [8, 7, 6, 5, 4, 3])
        self.assertEqual(self.get()[1]['data'], latest)
        self.assertEqual([r['id'] for r in ns.read_home_ptr_news()['data']], list(range(8, 0, -1)))
        PtrSpotlightItem.objects.create(kind='news', source_article_id=8, enabled=False)
        expected = [7, 6, 5, 4, 3, 2]
        self.assertEqual([r['id'] for r in self.get()[1]['data']], expected)

        self.old_home(latest, section='ptr_12_2_v2')
        self.assertEqual(ns.read_home_ptr_news()['data'], latest)
        code, legacy = self.get()
        self.assertEqual((code, [r['id'] for r in legacy['data']]), (200, expected[:-1]))
        # Ordinary periodic check, with no new article or revision notification.
        with patch.object(ns.time, 'time', return_value=ns.time.time() + 301):
            self.assertTrue(ns.refresh_news_snapshot(poll=True))
        index = ns._index()
        assert index is not None
        self.assertNotEqual(index['generation'], legacy['snapshot']['generation'])
        self.assertIn(index['ptr_candidates'], Reader(self.root, 'news').closure(index))
        with patch.object(ns, '_content', wraps=ns._content) as reads:
            self.assertEqual([r['id'] for r in self.get()[1]['data']], expected)
        reads.assert_called_once_with(index['ptr_candidates'])

    def test_feedback_titles_follow_normal_ptr_order_and_limit(self):
        rows = [self.row(i, f'[PTR] 12.2 update {i}', author='feedback team') for i in range(1, 7)]
        rows.extend([self.row(7, 'Patch 12.2 PTR: Raid FeEdBaCk thread', title_cn='团本测试'),
                     self.row(8, 'Patch 12.2 PTR: notes', title_cn='玩家FEEDBACK汇总'),
                     self.row(9, '[PTR] 12.2 地下城反馈'),
                     self.row(10, '[PTR] 12.2 Dungeon Testing', title_cn='反馈：地下城测试')])
        self.publish(rows)
        expected = [10, 9, 8, 7, 6, 5]
        date_str = self.published.date().isoformat()
        with patch.object(ns.timezone, 'now', return_value=self.published):
            home = ns.read_home_news('exwind', {'start_date': date_str, 'end_date': date_str})
        archive = ns.read_news_page({'source': 'exwind'})
        self.assertEqual([row['id'] for row in self.get()[1]['data']], expected)
        expected = list(range(10, 0, -1))
        for result in (home, archive):
            self.assertEqual([row['id'] for row in result['data']], expected)
            self.assertEqual(result['meta']['total'], len(expected))

    def test_feedback_deduplicates_mirrors_but_keeps_distinct_replies(self):
        title = '[PTR] 12.2 Raid Feedback'
        thread = 'https://us.forums.blizzard.com/en/wow/t/raid-feedback/123/'
        self.publish([
            self.row(1, title, 'blizzard_tracker', category='bluepost', url=thread + '1'),
            self.row(2, title, 'blizzard_tracker', category='bluepost', url=thread + '2'),
            self.row(3, title, 'exwind', url='https://exwind.net/post/blue/123/'),
        ])
        self.assertEqual([row['id'] for row in self.get()[1]['data']], [2, 1])

    def test_development_notes_and_mirrors_do_not_consume_ordinary_news_slots(self):
        board = dict(blizzard_topic__category__game_version='test', blizzard_topic__category__external_id=353,
                     blizzard_topic__category__name='Midnight: Eclipse PTR', category='bluepost')
        rows = [self.row(i, f'[PTR] 12.2 update {i}', source='wowhead') for i in range(1, 7)]
        rows += [self.row(7, 'Midnight: Eclipse PTR Development Notes Summary', 'wowhead'),
                 self.row(8, 'Midnight: Eclipse PTR Development Notes', 'blizzard_tracker', **board),
                 self.row(9, '[PTR] 12.2 changes', title_cn='测试服开发说明', url='https://exwind.net/post/blue/54278'),
                 self.row(10, 'WoW Forever Beta Development Notes', 'blizzard_tracker', **board),
                 self.row(11, 'Classic PTR Development Notes', 'blizzard_tracker', **board)]
        self.publish(rows)
        self.assertEqual([r['id'] for r in self.get()[1]['data']], [7, 6, 5, 4, 3, 2])
        PtrSpotlightItem.objects.create(kind='news', source_article_id=8, title='编辑精选开发笔记',
                                        url='/portal/article/8/')
        self.assertEqual([r['id'] for r in self.get()[1]['data']], [8, 7, 6, 5, 4, 3])

    def test_manual_news_respects_normalized_same_site_destination(self):
        PtrSpotlightSettings.objects.update(auto_news=False)
        for url in ('/portal/nga/8/', 'https://wowdaily.cn/portal/./nga/8/',
                    '/portal/archive/%2e%2e/nga/8/', 'https://wowdaily.cn/portal/article/8/'):
            PtrSpotlightItem.objects.create(kind='news', title='编辑推荐', url=url)
        code, payload = self.get()
        self.assertEqual(code, 200)
        self.assertEqual([r['href'] for r in payload['data']], ['https://wowdaily.cn/portal/article/8/'])

    def test_latest_six_from_published_candidates(self):
        board = dict(blizzard_topic__category__game_version='test', blizzard_topic__category__external_id=353,
                     blizzard_topic__category__name='Midnight: Eclipse PTR', category='bluepost')
        rows = [self.row(100, 'Patch 12.2 PTR', publish_time=self.published - timedelta(days=30)),
                self.row(2, '[PTR] 12.2 套装', url='javascript:alert(1)'),
                self.row(3, '至暗之夜：临界蚀刻团队副本测试时间表', 'exwind'),
                self.row(4, 'Testing: The Gearhold (Heroic)', 'blizzard_tracker', **board),
                self.row(5, 'Midnight: Eclipse PTR Development Notes', 'wowhead'),
                self.row(6, '[正式服] Patch 12.2.0 PTR', 'icy_veins'),
                self.row(7, 'Armor sets', 'nga', title_cn='【PTR】12.2职业套装'),
                self.row(1, 'Armor sets', 'icy_veins', title_cn='【PTR】12.2职业套装'),
                self.row(8, '12.1.7 PTR notes', 'blizzard_tracker', **board),
                self.row(9, '[PTR] 12.2 Classic beta'), self.row(10, '[PTR] 12.2 Forever Beta'),
                self.row(11, '[PTR] generic changes'), self.row(12, 'Patch 12.2 live notes'),
                self.row(13, '[PTR] 12.2.5 changes'), self.row(14, '[PTR] 12.20 changes'),
                self.row(15, 'Generic discussion', 'blizzard_tracker',
                         **{**board, 'blizzard_topic__category__external_id': 23,
                            'blizzard_topic__category__name': 'In Development'}),
                self.row(16, 'Patch 12.2 PTR comparison with 11.2'),
                self.row(17, 'Patch 12.2 PTR', title_cn='12.1.7测试服'),
                self.row(18, 'PTR buffed by 12.2%'), self.row(20, '[Beta] 12.2 changes'),
                self.row(19, '12.2 PTR discussion', 'blizzard_tracker',
                         **{**board, 'blizzard_topic__category__name': 'Classic PTR'})]
        self.publish(rows)
        with patch.object(ns, '_content', wraps=ns._content) as reads:
            code, payload = self.get(start_date='invalid', versions='retail', limit='1')
            self.assertEqual(code, 200)
            self.assertEqual(payload['snapshot']['state'], 'ready')
            result = payload['data']
            self.assertEqual([r['id'] for r in result], [6, 5, 4, 3, 2, 1])
            self.assertEqual([r['href'] for r in result], ['/portal/article/6/', '/portal/article/5/',
                '/portal/article/4/', 'https://example.org/source/3', '', '/portal/article/1/'])
            self.assertTrue(all(r['home_news_version'] == 'test' for r in result))
            self.assertLessEqual(reads.call_count, 1)

    def test_raid_schedule_backfills_current_and_legacy_waits(self):
        title = '至暗之夜：临界蚀刻团队副本测试时间表'
        thread = 'https://us.forums.blizzard.com/en/wow/t/schedule/2434846/'
        rows = [self.row(53794, '[PTR] 12.2 NGA', 'nga')]
        for mirror, post, minute in ((53786, 7, 25), (53781, 6, 8)):
            at = self.published + timedelta(minutes=minute)
            rows.extend([self.row(mirror, title, url=f'https://exwind.net/zhCN/post/blue/{232 + post}/',
                                  publish_time=at),
                         self.row(mirror - 1, 'Midnight: Eclipse Raid Testing Schedule', 'blizzard_tracker',
                                  title_cn=title.replace('团队', ' 团队'), publish_time=at, url=thread + str(post))])
        rows.extend(self.row(i, f'[PTR] 12.2 story {i}') for i in range(10, 15))
        self.publish(rows)
        archive = ns.read_news_page({})['data']
        self.assertEqual(len(archive), len(rows))
        for generation in ('current', 'six-cards', 'pre-panel'):
            if generation != 'current':
                self.old_home(archive[:6] if generation == 'six-cards' else None)
            index = ns._index()
            assert index is not None
            self.assertIn(index['home'], Reader(self.root, 'news').closure(index))
            with self.subTest(generation=generation):
                code, payload = self.get()
                if generation == 'current':
                    self.assertEqual((code, [r['id'] for r in payload['data']]), (200, [53785, 14, 13, 12, 11, 10]))
                else:
                    self.assertEqual((code, payload['snapshot']['state'], payload['data']), (202, 'pending', []))

    def test_same_title_distinct_updates_and_mirror_delay(self):
        notes = 'Midnight: Eclipse PTR Development Notes'
        thread = 'https://us.forums.blizzard.com/en/wow/t/notes/123/'
        blue = 'https://exwind.net/zhCN/post/blue/'
        def update(pk, minutes, source, title, url):
            return self.row(pk, title, source, url=url, publish_time=self.published + timedelta(minutes=minutes))
        rows = [update(1, 0, 'blizzard_tracker', notes, thread + '1'),
                update(2, 1, 'blizzard_tracker', notes, thread + '2'),
                update(3, 2, 'exwind', notes, blue + '3/'),  # ambiguous between two updates
                update(4, 3, 'exwind', notes + '!', blue + '4/'),  # no fuzzy matching
                update(5, -1440, 'exwind', notes, blue + '5/'),  # different edition/day
                update(6, 4, 'blizzard_cn', '[PTR] 12.2 第三赛季套装', 'https://wow.blizzard.cn/news/123/index.html'),
                update(7, 5, 'wowhead', '[PTR] 12.2 第三赛季套装', 'https://www.wowhead.com/ptr/news/story'),
                update(8, 6, 'exwind', '[PTR] 12.2 第三赛季套装', blue + '8/')]
        self.publish(rows)
        self.assertEqual([r['id'] for r in ns.read_home_ptr_news()['data']], [7, 6, 4, 3, 2, 1, 5])
        self.assertEqual([r['id'] for r in self.get()[1]['data']], [7, 6])
        self.publish([rows[0], rows[4]])
        self.assertEqual([r['id'] for r in ns.read_home_ptr_news()['data']], [1, 5])
        self.assertEqual(self.get()[1]['data'], [])

    def test_cn_original_identity_uses_both_collector_urls(self):
        for suffix in ('', '/index.html'):
            self.publish([
                self.row(3, '[PTR] 12.2 mirror', url='https://worldofwarcraft.com/en-us/news/24316984'),
                self.row(2, '[PTR] 12.2 original', 'blizzard_cn', url='https://wow.blizzard.cn/news/24316984' + suffix),
                self.row(1, '[PTR] 12.2 original', 'blizzard_cn', url='https://wow.blizzard.cn/news/24316985' + suffix),
            ])
            with self.subTest(suffix=suffix):
                self.assertEqual([r['id'] for r in self.get()[1]['data']], [2, 1])

    def test_legacy_without_private_originals_waits_for_publisher(self):
        rows = [self.row(i, f'Patch 12.2 PTR {region}', 'blizzard_tracker',
                         url=f'https://{region}.forums.blizzard.com/en/wow/t/announcement/{20+i}/1')
                for i, region in enumerate(('us', 'eu'), 1)]
        with patch.object(ns, '_ptr_originals', return_value={1:'24316984', 2:'24316984'}), patch.object(
                ns, 'lightweight_rows', return_value=rows[::-1]):
            self.assertTrue(ns.refresh_news_snapshot())
        self.assertEqual([r['id'] for r in self.get()[1]['data']], [2])
        for old_cards in (None, ns.read_news_page({})['data']):
            self.old_home(old_cards)
            with self.subTest(previous_panel=old_cards is not None):
                code, payload = self.get()
                self.assertEqual((code, payload['snapshot']['state'], payload['data']), (202, 'pending', []))

    def test_shared_original_without_official_keeps_newest_exwind(self):
        self.publish([self.row(2, 'Patch 12.2 PTR mirror', url='https://worldofwarcraft.com/en-us/news/123'),
                      self.row(3, '[PTR] 12.2 独家', url='https://exwind.net/zhCN/post/patch/99/'),
                      self.row(4, 'Patch 12.2 PTR mirror EU', url='https://worldofwarcraft.com/en-gb/news/123')])
        self.assertEqual([r['id'] for r in self.get()[1]['data']], [4, 3])

    def test_six_legacy_hits_cannot_hide_an_older_official_beyond_read_budget(self):
        original = 'https://worldofwarcraft.com/en-us/news/123'
        rows = [self.row(22, '[PTR] 12.2 mirror', url=original),
                *(self.row(i, f'[PTR] 12.2 story {i}', 'wowhead') for i in range(11, 16)),
                self.row(1, '[PTR] 12.2 original', 'blizzard_cn', url='https://wow.blizzard.cn/news/123/index.html')]
        with patch.object(ns, 'CHUNK_SIZE', 3):
            self.publish(rows)
        self.assertEqual([r['id'] for r in self.get()[1]['data']], [15, 14, 13, 12, 11, 1])
        self.old_home(ns.read_news_page({})['data'][:6])
        with patch.object(ns, '_content', wraps=ns._content) as reads:
            code, payload = self.get()
        self.assertEqual((code, payload['data']), (202, []))
        self.assertEqual(reads.call_count, 1)

    def test_patch_context_and_wowhead_branch_in_published_cards(self):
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
        code, payload = self.get()
        self.assertEqual(code, 200)
        self.assertEqual([r['id'] for r in payload['data']], [6, 4, 2])

    def test_published_result_can_come_from_beyond_the_legacy_read_budget(self):
        with patch.object(ns, 'CHUNK_SIZE', 1):
            self.publish([self.row(i, 'Generic PTR discussion') for i in range(4)] + [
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
            self.publish([self.row(i, 'Generic PTR discussion') for i in range(20)])
        code, payload = self.get()
        self.assertEqual((code, payload['snapshot']['state'], payload['data']), (200, 'ready', []))
        self.old_home()
        with patch.object(ns, '_content', wraps=ns._content) as reads:
            code, payload = self.get()
        self.assertEqual((code, payload['snapshot']['state']), (202, 'pending'))
        self.assertEqual(reads.call_count, 1)

"""验证新闻统一发布、原列表契约、轻量读取与更新边界。"""
from datetime import datetime, timedelta
from io import StringIO
import json
from pathlib import Path
import tempfile
from unittest.mock import patch
from bs4 import BeautifulSoup

from django.conf import settings
from django.core.management import call_command
from django.db import connection, transaction
from django.db.models import Q
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from botend.models import WowArticle
from botend.portal.api import (PortalBluepostsAPIView, PortalExwindLatestAPIView,
                              PortalNgaHotAPIView, PortalNewsIndexAPIView, PortalWowheadLatestAPIView,
                              PortalIcyVeinsLatestAPIView)
from botend.services import news_snapshot as ns


class NewsSnapshotTests(TestCase):
    def setUp(self):
        parent = Path(settings.BASE_DIR) / '.cache/news-tests'
        parent.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=parent))
        self.override = self.settings(NEWS_SNAPSHOT_ROOT=self.root)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.factory = RequestFactory()
        self.now = timezone.now()
        for index in range(36):
            source = ['wowhead', 'nga', 'exwind', 'blizzard_cn'][index % 4]
            WowArticle.objects.create(
                title=f'新闻 Alpha {index}', title_cn=f'中文 测试 {index}', author='作者 LMonitor' if index % 3 else 'LMonitor',
                source=source, category='hot' if source == 'nga' else 'bluepost' if index % 5 == 0 else 'news',
                publish_time=self.now - timedelta(days=index % 12, seconds=index), reply_count=index,
                nga_board_id='310' if source == 'nga' else '',
                url=f'https://example.invalid/news/{index}', content='<p>主楼 [b]内容[/b]</p>' + '大正文' * 1000,
                content_cn='已翻译' if index % 2 else '', content_blocks='大结构正文' * 1000,
            )
        WowArticle.objects.create(title='停用新闻', source='wowhead', is_active=False)
        self.empty = WowArticle.objects.create(title='', source='exwind')
        self.null_time = WowArticle.objects.create(title='没有时间', publish_time=None, source='wowhead', category='news')

    def response(self, view, query=None, headers=None):
        return view.as_view()(self.factory.get('/', query or {}, headers=headers))

    def test_active_news_order_including_equal_times(self):
        WowArticle.objects.filter(is_active=True).update(publish_time=self.now)
        expected = list(WowArticle.objects.filter(is_active=True).order_by('-pk').values_list('pk', flat=True))
        with self.assertNumQueries(1):
            self.assertEqual([row['id'] for row in ns.lightweight_rows()], expected)

    def test_blizzard_feedback_is_in_archive_and_media_has_content(self):
        feedback = WowArticle.objects.create(title='[PTR] 12.2 Feedback: Midnight Season 3 Dungeon Testing December 15th', source='blizzard_tracker',
                                             category='bluepost', publish_time=self.now)
        video = WowArticle.objects.create(title='Podcast', source='blizzard_tracker', category='bluepost',
                                          publish_time=self.now, content='',
                                          content_blocks='[{"type":"html","html":"<a>Video</a>"}]')
        ns.refresh_news_snapshot()
        archived = ns.read_news_page({'source': 'blizzard_tracker', 'q': 'Feedback'})['data']
        self.assertEqual([(row['id'], row['category']) for row in archived], [(feedback.pk, 'bluepost')])
        latest = ns.read_home_news('blueposts', {'days': '7'})['data']
        self.assertIn(feedback.pk, [row['id'] for row in latest])
        response = self.client.get('/portal/api/blueposts/', {'days': '7'})
        self.assertEqual(response.status_code, 200)
        self.assertIn(feedback.pk, [row['id'] for row in response.json()['data']])
        self.assertIn(feedback.pk, [row['id'] for row in ns.read_home_ptr_news()['data']])
        self.assertTrue(next(row for row in latest if row['id'] == video.pk)['has_content'])

    def test_icy_veins_latest_and_source_filter_use_snapshot_without_database(self):
        from django.urls import resolve
        article = WowArticle.objects.create(title='[正式服]Icy Veins 新闻', source='icy_veins', category='news',
                                           publish_time=self.now, content='完整正文', title_cn='[正式服]中文新闻标题', content_cn='中文正文')
        WowArticle.objects.create(title='攻略不进入首页新闻', source='icy_veins', category='guide', publish_time=self.now)
        WowArticle.objects.create(title='过期新闻', source='icy_veins', category='news', publish_time=self.now - timedelta(days=40))
        ns.refresh_news_snapshot()
        self.assertIs(resolve('/portal/api/icy-veins/latest/').func.view_class, PortalIcyVeinsLatestAPIView)
        # Warm the old-format immutable shard; reading the new field must not
        # depend on republication, modify the shared cache, or query articles.
        index = ns._index()
        assert index is not None
        month = self.now.astimezone(ns.NEWS_TIMEZONE).strftime('%Y-%m')
        shard = next(shard for shard in index['home_shards']
                     if shard['month'] == month and shard['sources'].get('icy_veins'))
        cached = next(row for row in ns._content(shard['file'])['items'] if row['id'] == article.pk)
        self.assertNotIn('home_news_version', cached)
        with self.assertNumQueries(0), patch.object(ns, '_write') as write:
            latest = self.payload(self.response(PortalIcyVeinsLatestAPIView, {'days': '7'}))
            archive = ns.read_news_page({'source': 'icy_veins'})
        write.assert_not_called()
        self.assertNotIn('home_news_version', cached)
        self.assertNotIn('home_news_version', archive['data'][0])
        self.assertEqual([row['id'] for row in latest['data']], [article.pk])
        self.assertEqual(latest['data'][0]['home_news_version'], 'retail')
        self.assertEqual(latest['data'][0]['title_cn'], '[正式服]中文新闻标题')
        self.assertEqual(latest['data'][0]['category'], 'news')
        self.assertEqual(latest['data'][0]['source'], 'icy_veins')
        self.assertTrue(latest['data'][0]['has_translation'])
        self.assertEqual(archive['meta']['total'], 3)
        self.assertIn({'key': 'icy_veins', 'label': 'Icy Veins', 'count': 3}, archive['sources'])
        self.assertEqual(self.response(PortalIcyVeinsLatestAPIView, {'days': '0'}).status_code, 400)

    @staticmethod
    def payload(response):
        return json.loads(response.content)

    def public_row(self, row):
        url = (row.url or '').strip()
        if url in ('-', '#'):
            url = ''
        if url.startswith('/static/portal/reports/'):
            url = '/portal/reports/' + url[len('/static/portal/reports/'):]
        author = (row.author or '').strip()
        return {'id': row.id, 'title': row.title or '', 'title_cn': row.title_cn or '', 'url': url,
                'article_url': f'/portal/article/{row.id}/', 'author': '' if author == 'LMonitor' else author,
                'source': row.source or '', 'category': row.category or '',
                'publish_time': timezone.localtime(row.publish_time).strftime('%Y-%m-%d %H:%M:%S') if row.publish_time else '',
                'reply_count': row.reply_count or 0, 'has_content': bool(row.content), 'has_translation': bool(row.content_cn)}

    def test_home_fields_match_database_and_all_public_reads_use_zero_sql(self):
        ns.refresh_news_snapshot()
        _, since, until = ns.home_news_range({})
        since = datetime.fromtimestamp(since, ns.NEWS_TIMEZONE)
        until = datetime.fromtimestamp(until, ns.NEWS_TIMEZONE)
        base = WowArticle.objects.filter(is_active=True)
        dated = base.filter(publish_time__gte=since, publish_time__lt=until)
        examples = [
            (PortalBluepostsAPIView, {}, dated.filter(category='bluepost')),
            (PortalWowheadLatestAPIView, {}, dated.filter(source='wowhead', category='news')),
            (PortalExwindLatestAPIView, {}, dated.filter(source__in=['exwind', 'blizzard_cn'])),
            (PortalExwindLatestAPIView, {'source': 'exwind'}, dated.filter(source='exwind')),
            (PortalExwindLatestAPIView, {'source': 'blizzard_cn'}, dated.filter(source='blizzard_cn')),
            (PortalExwindLatestAPIView, {'source': 'nga_preview'}, dated.filter(source='nga').filter(
                Q(nga_board_id='310') | Q(nga_board_id='', category='nga', author='nga前瞻区'))),
        ]
        for view, params, query in examples:
            expected = [{**self.public_row(row), 'home_news_version': 'other'}
                        for row in query.order_by('-publish_time', '-id')]
            for _ in range(2):
                with self.assertNumQueries(0), patch.object(ns, '_write') as write:
                    response = self.response(view, params)
                    actual = self.payload(response)
                write.assert_not_called()
                self.assertEqual(actual['data'], expected)
                self.assertEqual(actual['snapshot']['state'], 'ready')
        with self.assertNumQueries(0):
            payload = self.payload(self.response(PortalNgaHotAPIView))
        self.assertTrue(payload['data'])
        self.assertTrue(all(row['source'] == 'nga' and row['reply_count'] > 20 for row in payload['data']))
        first = WowArticle.objects.get(pk=payload['data'][0]['id'])
        self.assertEqual(payload['data'][0]['content_preview'],
                         BeautifulSoup(first.content[:600], 'html.parser').get_text(' ', strip=True)[:200])

    def test_history_filters_sources_keywords_and_pagination_match_database(self):
        ns.refresh_news_snapshot()
        base = WowArticle.objects.filter(is_active=True).exclude(title__isnull=True).exclude(title='')
        for params in ({}, {'exclude_source': 'nga', 'page': '2', 'page_size': '10'},
                       {'source': 'nga', 'exclude_source': 'nga'}, {'q': 'alpha 2'},
                       {'q': 'LMonitor'}, {'q': '中文 测试 1'}, {'q': 'missing'},
                       {'page': '999999'}, {'page': 'bad', 'page_size': 'bad'}, {'q': 'bluepost'},
                       {'q': '测试', 'page': '2', 'page_size': '10'}, {'q': '测试', 'page': '999', 'page_size': '10'}):
            query = base
            if params.get('source'):
                query = query.filter(source=params['source'])
            elif params.get('exclude_source'):
                query = query.exclude(source=params['exclude_source'])
            if params.get('q'):
                q = params['q']
                query = query.filter(Q(title__icontains=q) | Q(title_cn__icontains=q) | Q(author__icontains=q)
                                     | Q(source__icontains=q) | Q(category__icontains=q))
            expected = list(query.order_by('-publish_time', '-id'))
            with self.assertNumQueries(0):
                actual = self.payload(self.response(PortalNewsIndexAPIView, params))
            meta = actual['meta']
            offset = (meta['page'] - 1) * meta['page_size']
            self.assertEqual(meta['total'], len(expected))
            self.assertEqual(actual['data'], [self.public_row(row) for row in expected[offset:offset + meta['page_size']]])
            self.assertEqual(sum(row['count'] for row in actual['sources']), base.count())

    def test_ptr_uses_stored_original_in_different_regional_posts_only_on_publish(self):
        origin = 'https://worldofwarcraft.com/en-us/news/24316984'
        cn = WowArticle.objects.create(source='blizzard_cn', title='[PTR] 12.2 国服公告',
            url='https://wow.blizzard.cn/news/24316984/index.html', publish_time=self.now)
        for i, region in enumerate(('us', 'eu')):
            WowArticle.objects.create(source='blizzard_tracker', title=f'Patch 12.2 PTR announcement {region}',
                url=f'https://{region}.forums.blizzard.com/en/wow/t/announcement/{20 + i}/1',
                content_blocks=json.dumps([{'type': 'html', 'html': 'article body' * 5000,
                                            'official_article_url': origin}]),
                publish_time=self.now - timedelta(days=i + 1))
        distinct = WowArticle.objects.create(source='exwind', title='[PTR] 12.2 未知来源',
            url='https://exwind.net/zhCN/post/patch/88/', content_blocks='malformed legacy text',
            publish_time=self.now - timedelta(seconds=1))
        mirror = WowArticle.objects.create(source='exwind', title='[PTR] 12.2 转发',
            url='https://worldofwarcraft.blizzard.com/en-gb/news/24316984/announcement',
            publish_time=self.now + timedelta(seconds=1))
        ns.refresh_news_snapshot()
        with self.assertNumQueries(0):
            rows = ns.read_home_ptr_news()['data']
            self.assertEqual([row['id'] for row in rows], [cn.pk, distinct.pk])
            self.assertIn(mirror.pk, [r['id'] for r in ns.read_home_news('exwind')['data']])
            self.assertEqual(ns.read_news_page({'q': 'announcement'})['meta']['total'], 2)
        self.assertTrue(all(not any(key.startswith('_') for key in row) for row in rows))

    def test_publisher_reads_limited_fields_and_no_body_is_published(self):
        with CaptureQueriesContext(connection) as queries:
            ns.refresh_news_snapshot()
        # 主全表流扫描不读 600 字正文，仅当存在 NGA 热帖时才追加 1 次按主键限界的摘要回读。
        self.assertLessEqual(len(queries), 2)
        sql = queries[0]['sql']
        self.assertIn('SUBSTR("botend_wowarticle"."content_blocks", 1, 2)', sql)
        self.assertNotIn('"content_blocks" AS "content_blocks"', sql)
        self.assertNotIn('"description"', sql)
        self.assertNotIn('SUBSTR("botend_wowarticle"."content", 1, 600)', sql)
        self.assertIn('SUBSTR(', sql)
        if len(queries) == 2:
            self.assertIn('IN (', queries[1]['sql'].upper())
        index = ns._index()
        data = ns._content(index['shards'][0]['file'])
        self.assertNotIn('大结构正文', json.dumps(data, ensure_ascii=False))
        self.assertNotIn('大正文', json.dumps(data, ensure_ascii=False))
        self.assertNotIn('content', data['items'][0])

    def test_archive_shards_skip_unrelated_history_and_source_pages(self):
        WowArticle.objects.bulk_create([WowArticle(title=f'档案 {i}', source='archive', publish_time=self.now - timedelta(days=50))
                                       for i in range(1200)])
        ns.refresh_news_snapshot()
        index = ns._index()
        self.assertEqual(sum(shard['count'] for shard in index['shards']), 1237)
        self.assertTrue(all(shard['count'] <= 500 for shard in index['shards']))
        with patch.object(ns, '_content', wraps=ns._content) as read, self.assertNumQueries(0):
            payload = ns.read_news_page({'page': '37', 'page_size': '30'})
        self.assertEqual(read.call_count, 1)
        self.assertEqual(len(payload['data']), 30)
        with patch.object(ns, '_content', wraps=ns._content) as read:
            payload = ns.read_news_page({'source': 'wowhead'})
        # 跨月和无时间的新闻均需保留，但不应读取只有其他来源的历史片。
        self.assertEqual({call.args[0] for call in read.call_args_list},
                         {shard['file'] for shard in index['shards'] if shard['sources'].get('wowhead')})
        self.assertTrue(all(row['source'] == 'wowhead' for row in payload['data']))

    def test_empty_database_can_publish_a_valid_empty_list(self):
        WowArticle.objects.all().delete()
        ns.refresh_news_snapshot()
        with self.assertNumQueries(0):
            payload = ns.read_news_page({})
        self.assertEqual(payload['snapshot']['state'], 'ready')
        self.assertEqual(payload['data'], [])
        self.assertEqual(payload['meta']['total'], 0)

    def test_new_article_reuses_unchanged_historical_months(self):
        ns.refresh_news_snapshot()
        current_month = timezone.localtime(self.now).strftime('%Y-%m')
        previous = {shard['month']: shard['file'] for shard in ns._index()['shards'] if shard['month'] != current_month}
        self.assertTrue(previous)
        WowArticle.objects.create(title='新增本月新闻', publish_time=self.now)
        ns.refresh_news_snapshot()
        for shard in ns._index()['shards']:
            if shard['month'] != current_month:
                self.assertEqual(shard['file'], previous[shard['month']])

    def test_cold_and_corrupt_reads_do_not_query_enqueue_or_silently_drop_rows(self):
        with self.assertNumQueries(0), patch.object(ns, '_write') as write:
            response = self.response(PortalNewsIndexAPIView)
            home = self.response(PortalBluepostsAPIView)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(home.status_code, 202)
        self.assertEqual(response['Cache-Control'], 'no-store')
        write.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])
        ns.refresh_news_snapshot()
        index = ns._index()
        path = self.root / index['shards'][0]['file']
        path.write_text('{"schema":1,"items":[]}', encoding='utf-8')
        with self.assertNumQueries(0), patch.object(ns, '_write') as write:
            response = self.response(PortalNewsIndexAPIView)
        self.assertEqual(response.status_code, 503)
        write.assert_not_called()
        ns.refresh_news_snapshot()
        self.assertEqual(self.response(PortalNewsIndexAPIView).status_code, 200)
        damaged = ns._index()
        damaged['sources'] = {}
        ns._write(self.root / 'index.json', damaged)
        self.assertEqual(self.response(PortalNewsIndexAPIView).status_code, 503)
        ns.refresh_news_snapshot()
        self.assertEqual(self.response(PortalNewsIndexAPIView).status_code, 200)

    def test_content_reuse_etag_and_time_window_expiry(self):
        ns.refresh_news_snapshot()
        original = ns._index()
        ns.refresh_news_snapshot()
        self.assertEqual(ns._index(), original)
        response = self.response(PortalWowheadLatestAPIView)
        with self.assertNumQueries(0):
            cached = self.response(PortalWowheadLatestAPIView, headers={'If-None-Match': 'W/' + response['ETag']})
        self.assertEqual(cached.status_code, 304)
        with patch.object(ns.timezone, 'now', return_value=self.now + timedelta(days=20)):
            expired = self.response(PortalWowheadLatestAPIView, headers={'If-None-Match': response['ETag']})
        self.assertEqual(expired.status_code, 200)
        self.assertEqual(self.payload(expired)['data'], [])

    def test_failed_publish_preserves_previous_generation_and_recovers(self):
        ns.refresh_news_snapshot()
        previous = ns._index()
        previous_ids = [row['id'] for row in ns.read_news_page({})['data']]
        WowArticle.objects.create(title='新版本', source='wowhead')
        with patch.object(ns, '_write', side_effect=lambda path, body: (_ for _ in ()).throw(OSError('模拟发布中断'))
                               if path.name == 'index.json' else self.real_write(path, body)):
            with self.assertRaises(OSError):
                ns.refresh_news_snapshot()
        self.assertEqual(ns._index(), previous)
        self.assertEqual([row['id'] for row in ns.read_news_page({})['data']], previous_ids)
        self.assertEqual(ns.read_news_page({})['snapshot']['state'], 'stale')
        ns.refresh_news_snapshot()
        self.assertEqual(ns.read_news_page({})['snapshot']['state'], 'ready')
        self.assertNotEqual(ns._index()['generation'], previous['generation'])

    real_write = staticmethod(ns._write)

    def test_commit_notifications_cover_translation_activity_and_deletion(self):
        article = WowArticle.objects.first()
        for change in ('title_cn', 'is_active', 'delete'):
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                if change == 'delete':
                    article.delete()
                else:
                    setattr(article, change, '标题已翻译' if change == 'title_cn' else False)
                    article.save(update_fields=[change])
            self.assertEqual(len(callbacks), 1)
            self.assertTrue(ns._load(self.root / 'revision.json')['revision'])
        before = ns._load(self.root / 'revision.json')
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with self.assertRaises(ValueError), transaction.atomic():
                WowArticle.objects.create(title='回滚')
                raise ValueError('回滚')
        self.assertEqual(callbacks, [])
        self.assertEqual(ns._load(self.root / 'revision.json'), before)

    def test_poll_idle_zero_sql_and_bulk_update_compensation(self):
        ns.refresh_news_snapshot()
        with self.assertNumQueries(0):
            self.assertFalse(ns.refresh_news_snapshot(poll=True))
        article = WowArticle.objects.filter(source='wowhead').first()
        WowArticle.objects.filter(pk=article.pk).update(title_cn='批量翻译')
        before = ns._index()['generation']
        with patch.object(ns.time, 'time', return_value=ns.time.time() + 301):
            self.assertTrue(ns.refresh_news_snapshot(poll=True))
        self.assertNotEqual(ns._index()['generation'], before)

    def test_updates_during_build_abandon_publish_and_keep_pending(self):
        ns.refresh_news_snapshot()
        previous = ns._index()
        actual_rows = list(ns.lightweight_rows())
        def changed():
            yield actual_rows[0]
            ns._write(self.root / 'revision.json', {'revision': '新来源通知'})
            yield from actual_rows[1:]
        with patch.object(ns, 'lightweight_rows', side_effect=changed):
            self.assertFalse(ns.refresh_news_snapshot())
        self.assertEqual(ns._index(), previous)
        self.assertNotEqual(ns._load(self.root / 'checked.json')['revision'], ns._load(self.root / 'revision.json'))
        self.assertTrue(ns.refresh_news_snapshot())

    def test_publish_lock_prevents_duplicate_workers(self):
        with ns._lock(self.root / 'publish.lock'):
            with self.assertNumQueries(0):
                self.assertFalse(ns.refresh_news_snapshot())
        self.assertFalse((self.root / 'index.json').exists())

    def test_committed_event_refreshes_before_periodic_compensation(self):
        ns.refresh_news_snapshot()
        with self.captureOnCommitCallbacks(execute=True):
            article = WowArticle.objects.filter(source='wowhead').first()
            article.title_cn = '即时翻译通知'
            article.save(update_fields=['title_cn'])
        with patch.object(ns.time, 'time', return_value=ns.time.time() + 16):
            self.assertTrue(ns.refresh_news_snapshot(poll=True))
        self.assertEqual(ns.read_news_page({'q': '即时翻译通知'})['meta']['total'], 1)

    def test_nga_hot_fallback_and_legacy_preview_keep_existing_scope(self):
        WowArticle.objects.filter(source='nga').update(category='nga', nga_board_id='', author='nga前瞻区')
        ns.refresh_news_snapshot()
        preview = ns.read_home_news('nga_preview', {'days': '30'})['data']
        hot = ns.read_home_news('nga')['data']
        self.assertEqual(len(preview), 9)
        self.assertTrue(hot)
        self.assertTrue(all(row['category'] == 'nga' and row['reply_count'] > 20 for row in hot))

    def test_home_date_range_keeps_every_item_across_storage_chunks_and_gc_references(self):
        from botend.services.snapshot_cache_gc import Reader
        published = self.now - timedelta(days=1)
        WowArticle.objects.bulk_create([
            WowArticle(title=f'完整列表 {i}', source='wowhead', category='news', publish_time=published)
            for i in range(620)
        ])
        ns.refresh_news_snapshot()
        params = {'start_date': published.astimezone(ns.NEWS_TIMEZONE).date().isoformat(),
                  'end_date': published.astimezone(ns.NEWS_TIMEZONE).date().isoformat()}
        expected = list(WowArticle.objects.filter(source='wowhead', category='news',
                        publish_time__gte=datetime.fromisoformat(params['start_date']).replace(tzinfo=ns.NEWS_TIMEZONE),
                        publish_time__lt=datetime.fromisoformat(params['end_date']).replace(tzinfo=ns.NEWS_TIMEZONE) + timedelta(days=1))
                        .order_by('-publish_time', '-id').values_list('id', flat=True))
        with self.assertNumQueries(0):
            result = self.payload(self.response(PortalWowheadLatestAPIView, {**params, 'limit': '12', 'page_size': '60'}))
        self.assertGreaterEqual(len(result['data']), 620)
        self.assertEqual([row['id'] for row in result['data']], expected)
        self.assertEqual(result['meta']['total'], len(expected))
        index = ns._index()
        references = Reader(self.root, 'news').closure(index)
        self.assertTrue(all(shard['file'] in references for shard in index['home_shards']))
        self.assertTrue(all(not any(key.startswith('_') for key in row) for row in result['data']))

    def test_beijing_calendar_boundaries_month_crossing_and_missing_dates(self):
        start = datetime(2026, 10, 31, tzinfo=ns.NEWS_TIMEZONE)
        end = datetime(2026, 11, 2, tzinfo=ns.NEWS_TIMEZONE)
        created = [WowArticle.objects.create(title=f'日期边界 {i}', source='exwind', category='news', publish_time=at)
                   for i, at in enumerate((start - timedelta(seconds=1), start, end - timedelta(seconds=1), end))]
        ns.refresh_news_snapshot()
        with patch.object(ns.timezone, 'now', return_value=end + timedelta(hours=1)), self.assertNumQueries(0):
            result = ns.read_home_news('exwind', {'source': 'exwind', 'start_date': '2026-10-31', 'end_date': '2026-11-01'})
            # 北京时间11月2日凌晨1点在UTC仍是11月1日，今天必须按北京时间判定。
            today = ns.read_home_news('exwind', {'source': 'exwind', 'days': '1'})
        ids = {row['id'] for row in result['data']}
        self.assertTrue({created[1].id, created[2].id} <= ids)
        self.assertFalse({created[0].id, created[3].id} & ids)
        self.assertEqual(today['meta']['start_date'], '2026-11-02')
        self.assertIn(created[3].id, {row['id'] for row in today['data']})
        self.assertNotIn(self.null_time.id, {row['id'] for row in ns.read_home_news('wowhead', {'days': '30'})['data']})

    def test_invalid_date_ranges_return_400_without_reading_snapshots(self):
        for params in ({'days': '0'}, {'days': '-1'}, {'days': 'abc'}, {'days': '9' * 100},
                       {'start_date': '2026-02-30', 'end_date': '2026-03-01'},
                       {'start_date': '2026-11-02', 'end_date': '2026-11-01'},
                       {'start_date': '2026-11-01'}, {'end_date': '2026-11-01'},
                       {'start_date': '9999-01-01', 'end_date': '9999-01-02'}):
            with self.assertNumQueries(0), patch.object(ns, '_index') as read:
                response = self.response(PortalWowheadLatestAPIView, params)
            self.assertEqual(response.status_code, 400, params)
            read.assert_not_called()

    def test_legacy_home_projection_is_pending_instead_of_silently_truncated(self):
        ns.refresh_news_snapshot()
        index = ns._index()
        del index['home_shards']
        index['generation'] = ns._digest({key: index[key] for key in ('schema', 'shards', 'sources', 'home')})
        ns._write(self.root / 'index.json', index)
        with self.assertNumQueries(0):
            response = self.response(PortalWowheadLatestAPIView, {'days': '3'})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(self.payload(response)['snapshot']['state'], 'pending')
        ns.refresh_news_snapshot()
        self.assertEqual(self.response(PortalWowheadLatestAPIView).status_code, 200)

    def test_snapshot_reader_rejects_replaced_file_handle_before_reading(self):
        from types import SimpleNamespace
        from botend.services import snapshot_cache_gc as gc
        ns.refresh_news_snapshot()
        index = ns._index()
        path = self.root / index['home']
        metadata = path.stat()
        replaced = SimpleNamespace(**{key: getattr(metadata, key) for key in
            ('st_mode', 'st_nlink', 'st_dev', 'st_size', 'st_mtime_ns')}, st_ino=metadata.st_ino + 1)
        with patch.object(gc.os, 'fstat', return_value=replaced), patch.object(gc.json, 'load') as read:
            with self.assertRaisesRegex(gc.UnsafeCache, 'file changed while opening'):
                gc.Reader(self.root, 'news').read(index['home'])
        read.assert_not_called()

    def test_offline_command_uses_same_publisher(self):
        output = StringIO()
        call_command('refresh_news_snapshot', stdout=output)
        self.assertIn('发布完成', output.getvalue())
        self.assertEqual(ns.read_news_page({})['snapshot']['state'], 'ready')

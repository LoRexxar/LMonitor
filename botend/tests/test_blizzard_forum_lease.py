"""SQLite lease logic + real loopback HTTP; not an InnoDB contention proof."""
from datetime import timedelta
from email.utils import format_datetime
from io import StringIO
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

from requests import Response
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from botend.tests import test_blizzard_forum as replay
from botend.models import (BlizzardForumCategory, BlizzardForumTopic, MonitorTask,
                           MonitorTaskLease, MonitorTaskLeaseLost, WowArticle)
from botend.plugin_sync import claim_monitor_task, claim_next_monitor_task, complete_monitor_task_lease
from botend.controller.plugins.portal.PortalPostMonitor import PortalPostMonitor
from botend.plugin_sync import BLIZZARD_BLUEPOST_FEED, BLIZZARD_BLUEPOST_TASK
from botend.services.blizzard_forum import (EU_FORUM_URL, FORUM_URL, ForumMetadataCollector,
    persist_topic_metadata, validate_metadata_lease)
from botend.services.monitor_task_execution import monitor_task_execution


class BlizzardForumLeaseTests(TestCase):
    def setUp(self):
        connect = socket.socket.connect

        def loopback_only(sock, address):
            if address[0] not in ('127.0.0.1', '::1'):
                raise AssertionError('non-loopback network forbidden in lease regression')
            return connect(sock, address)

        network = patch.object(socket.socket, 'connect', loopback_only)
        network.start()
        self.addCleanup(network.stop)

    def article(self, post=1):
        return WowArticle.objects.create(title='Preserve', content='Original', title_cn='保留',
            source='blizzard_tracker', category='bluepost',
            url=FORUM_URL + f'/t/class-tuning/2404092/{post}')

    def configured_task(self, *, bluepost=False):
        from LMonitor.config import Monitor_Type_BaseObject_List
        task_type = next(i for i, cls in enumerate(Monitor_Type_BaseObject_List)
                         if cls.__name__ == 'PortalPostMonitor')
        name, target = (BLIZZARD_BLUEPOST_TASK, BLIZZARD_BLUEPOST_FEED) if bluepost else ('PortalPostMonitor', FORUM_URL)
        return MonitorTask.objects.create(name=name, type=task_type, target=target)

    def claimed(self, *, bluepost=False):
        task = self.configured_task(bluepost=bluepost)
        return claim_monitor_task(task.pk, lease_owner='exact-owner')

    def guard(self, task):
        return lambda: validate_metadata_lease(task.pk, 'exact-owner')

    def test_archive_creates_only_verified_floor_and_queues_news_snapshot_once(self):
        task = self.configured_task(bluepost=True)
        url = EU_FORUM_URL + '/t/example/10023/7'
        guid = 'eu.forums.blizzard.com-post-81126'
        rss = (
            '<rss xmlns:dc="http://purl.org/dc/elements/1.1/"><channel>'
            f'<item><title>Original title</title><link>{url}</link><guid>{guid}</guid>'
            '<dc:creator>@Official-ex Official</dc:creator><pubDate>Fri, 11 Dec 2026 01:37:28 +0000</pubDate></item>'
            f'<item><title>Another floor</title><link>{url[:-1]}8</link></item></channel></rss>'
        )
        floor = {'id': 81126, 'topic_id': 10023, 'post_number': 7, 'username': 'Official-ex', 'name': 'Official',
                 'created_at': '2026-12-11T01:37:28.504Z', 'cooked': '<p>Exact original <strong>text</strong>.</p>'}
        with TemporaryDirectory() as root:
            rss_file, post_file = Path(root, 'tracker.xml'), Path(root, 'topic.json')
            rss_file.write_text(rss, encoding='utf-8')
            archive = {'forum_rss_file': rss_file, 'forum_post_file': post_file,
                       'forum_url': url, 'forum_guid': guid}

            def write_floor(post_id):
                post_file.write_text(json.dumps({'id': 10023, 'post_stream': {'posts': [
                    {**floor, 'id': post_id}, {**floor, 'id': 81127, 'post_number': 8, 'cooked': '<p>Other floor</p>'},
                ]}}), encoding='utf-8')

            write_floor(81127)
            with self.assertRaisesMessage(CommandError, '唯一匹配的指定楼层'):
                call_command('backfill_blizzard_official_articles', **archive)
            write_floor(81126)
            output = StringIO()
            call_command('backfill_blizzard_official_articles', dry_run=True, stdout=output, **archive)
            self.assertEqual(json.loads(output.getvalue())['publish_time'], '2026-12-11T01:37:28+00:00')
            self.assertFalse(WowArticle.objects.exists())
            with override_settings(NEWS_SNAPSHOT_ROOT=Path(root, 'news')), \
                    patch('botend.services.ptr_spotlight_extras.write_ptr_spotlight_revision'), \
                    self.captureOnCommitCallbacks(execute=True) as notifications:
                call_command('backfill_blizzard_official_articles', stdout=StringIO(), **archive)
            self.assertEqual(len(notifications), 1)
            self.assertTrue(Path(root, 'news', 'revision.json').exists())
            saved = WowArticle.objects.get()
            self.assertEqual((saved.url, saved.author), (url, '@Official-ex Official'))
            self.assertEqual(saved.content.splitlines(), ['Exact original', 'text', '.'])
            self.assertEqual(saved.publish_time.isoformat(), '2026-12-11T01:37:28+00:00')
            self.assertIn('<strong>text</strong>', saved.content_blocks)
            with self.captureOnCommitCallbacks(execute=True) as repeats:
                call_command('backfill_blizzard_official_articles', stdout=StringIO(), **archive)
            self.assertEqual(repeats, [])
            self.assertEqual(WowArticle.objects.count(), 1)
        original_scan_time = task.last_scan_time
        task.refresh_from_db()
        self.assertEqual(task.last_scan_time, original_scan_time)
        self.assertFalse(MonitorTaskLease.objects.exists())

    def test_archive_queue_waits_for_periodic_lease_and_recovers_before_ack(self):
        task = self.configured_task(bluepost=True)
        now = timezone.now().replace(microsecond=0)
        task.wait_time = 600
        task.last_scan_time = now - timedelta(seconds=600)
        task.save(update_fields=['wait_time', 'last_scan_time'])
        url = EU_FORUM_URL + '/t/example/10023/7'
        guid = 'eu.forums.blizzard.com-post-81126'
        rss = (f'<item><title>Official</title><link>{url}</link><guid>{guid}</guid>'
               '<creator>Official</creator><pubDate>Fri, 11 Dec 2026 01:37:28 +0000</pubDate></item>')
        post = {'id': 81126, 'topic_id': 10023, 'post_number': 7, 'username': 'Official',
                'created_at': '2026-12-11T01:37:28Z', 'cooked': '<p>Saved official post.</p>'}
        args = {'queue_forum_archive': True, 'forum_url': url, 'forum_guid': guid}
        with TemporaryDirectory() as root, override_settings(BASE_DIR=Path(root)), \
                patch('botend.services.news_snapshot.request_news_refresh', side_effect=lambda: None):
            root = Path(root)
            archive = root / '.cache' / 'bluepost-eu-10023-7'
            archive.mkdir(parents=True)
            (archive / 'official-eu.xml').write_text(rss, encoding='utf-8')
            (archive / 'official-eu-post.json').write_text(
                json.dumps({'id': 10023, 'post_stream': {'posts': [post]}}), encoding='utf-8',
            )
            pending = root / 'var' / 'blizzard-tracker' / 'archive-replay.json'
            with self.assertRaisesMessage(CommandError, '原件必须来自固定留档目录'):
                call_command('backfill_blizzard_official_articles', **args, forum_rss_file=Path('other.xml'))
            output = StringIO()
            call_command('backfill_blizzard_official_articles', dry_run=True, stdout=output, **args)
            self.assertFalse(pending.exists())
            with self.assertRaisesMessage(CommandError, '先预览固定目录留档'):
                call_command('backfill_blizzard_official_articles', **args, forum_archive_sha256='0' * 64)
            fingerprint = json.loads(output.getvalue())['archive_sha256']
            with monitor_task_execution('PortalPostMonitor', preferred_name=BLIZZARD_BLUEPOST_TASK):
                call_command('backfill_blizzard_official_articles', **args, forum_archive_sha256=fingerprint,
                             stdout=StringIO())
                self.assertFalse(WowArticle.objects.exists())
            self.assertEqual(json.loads(pending.read_text(encoding='utf-8'))['state'], 'pending')

            feed_path = '/g/blizzard-tracker/posts.rss'
            feed = {FORUM_URL + feed_path: SimpleNamespace(status_code=200, text='<rss><channel/></rss>'),
                    EU_FORUM_URL + feed_path: SimpleNamespace(status_code=429)}
            transport = MagicMock()

            def fetch(url, *unused_args, **unused_kwargs):
                self.assertTrue(WowArticle.objects.filter(content='Saved official post.').exists())
                return feed[url]

            transport.get.side_effect = fetch
            for first in (True, False):
                with patch('django.utils.timezone.now', return_value=now):
                    claimed = claim_next_monitor_task(task_names={BLIZZARD_BLUEPOST_TASK})
                    self.assertIsNotNone(claimed)
                    if first:
                        with self.captureOnCommitCallbacks(execute=False):
                            self.assertFalse(PortalPostMonitor(transport, claimed).scan(claimed.target))
                        self.assertEqual(json.loads(pending.read_text(encoding='utf-8'))['state'], 'pending')
                    else:
                        with self.captureOnCommitCallbacks(execute=True):
                            self.assertFalse(PortalPostMonitor(transport, claimed).scan(claimed.target))
                    self.assertTrue(complete_monitor_task_lease(claimed.pk, claimed._monitor_task_lease_owner))
                now += timedelta(seconds=600)
            self.assertEqual(WowArticle.objects.count(), 1)
            saved = WowArticle.objects.get()
            done = json.loads(pending.read_text(encoding='utf-8'))
            self.assertEqual((done['state'], done['status'], done['article_id']), ('processed', 'exists', saved.pk))
            self.assertEqual([call.args[0] for call in transport.get.call_args_list], list(feed) * 2)

    def test_tracker_retry_after_survives_another_scan_and_leaves_us_running(self):
        task = self.configured_task(bluepost=True)
        task.flag = '[]'
        task.save(update_fields=['flag'])
        feed_path = '/g/blizzard-tracker/posts.rss'
        feed = '<rss><channel/></rss>'
        routes = {
            FORUM_URL + feed_path: SimpleNamespace(status_code=200, text=feed),
            EU_FORUM_URL + feed_path: SimpleNamespace(status_code=429, headers={'Retry-After': '1200'}),
        }
        transport = MagicMock()
        transport.get.side_effect = lambda url, *args, **kwargs: routes[url]
        before = timezone.now()
        with monitor_task_execution('PortalPostMonitor', preferred_name=BLIZZARD_BLUEPOST_TASK) as claimed:
            self.assertFalse(PortalPostMonitor(transport, claimed).update_blueposts())
        task.refresh_from_db()
        deadline = json.loads(task.flag)['retry_after'][EU_FORUM_URL]
        self.assertGreaterEqual(deadline, (before + timedelta(seconds=1200)).timestamp())
        transport.reset_mock()
        with monitor_task_execution('PortalPostMonitor', preferred_name=BLIZZARD_BLUEPOST_TASK) as claimed:
            self.assertTrue(PortalPostMonitor(transport, claimed).update_blueposts())
        self.assertEqual([call.args[0] for call in transport.get.call_args_list], [FORUM_URL + feed_path])
        routes[EU_FORUM_URL + feed_path] = SimpleNamespace(status_code=200, text=feed)
        transport.reset_mock()
        with patch('django.utils.timezone.now', return_value=before + timedelta(seconds=1205)), \
                monitor_task_execution('PortalPostMonitor', preferred_name=BLIZZARD_BLUEPOST_TASK) as claimed:
            self.assertTrue(PortalPostMonitor(transport, claimed).update_blueposts())
        self.assertEqual([call.args[0] for call in transport.get.call_args_list],
                         [FORUM_URL + feed_path, EU_FORUM_URL + feed_path])

    def test_tracker_floor_rate_limit_stops_remaining_region_requests(self):
        task = self.configured_task(bluepost=True)
        url = EU_FORUM_URL + '/t/example/10023/7'
        feed_path = '/g/blizzard-tracker/posts.rss'
        items = ''.join(f'<item><title>Post</title><link>{link}</link></item>' for link in (url, url[:-1] + '8'))
        resume = (timezone.now() + timedelta(hours=1)).replace(microsecond=0)
        routes = {
            FORUM_URL + feed_path: SimpleNamespace(status_code=200, text='<rss><channel/></rss>'),
            EU_FORUM_URL + feed_path: SimpleNamespace(status_code=200, text=f'<rss><channel>{items}</channel></rss>'),
            url: SimpleNamespace(status_code=429, headers={'Retry-After': format_datetime(resume, usegmt=True)}),
        }
        transport = MagicMock()
        transport.get.side_effect = lambda url, *args, **kwargs: routes[url]
        with monitor_task_execution('PortalPostMonitor', preferred_name=BLIZZARD_BLUEPOST_TASK) as claimed:
            self.assertFalse(PortalPostMonitor(transport, claimed).update_blueposts())
        self.assertEqual([call.args[0] for call in transport.get.call_args_list], list(routes))
        task.refresh_from_db()
        self.assertEqual(json.loads(task.flag)['retry_after'], {EU_FORUM_URL: resume.timestamp()})
        self.assertFalse(WowArticle.objects.filter(url=url[:-1] + '8').exists())

    def test_periodic_tracker_logs_retry_after_and_next_eligible_time(self):
        task = self.configured_task(bluepost=True)
        now = timezone.now().replace(microsecond=0)
        task.wait_time = 600
        task.last_scan_time = now - timedelta(seconds=600)
        task.save(update_fields=['wait_time', 'last_scan_time'])
        feed_path = '/g/blizzard-tracker/posts.rss'
        for header, status, wait in ((None, 'missing', 600), ('bad value', 'invalid', 600),
                                     ('30', 'valid', 600), ('1200', 'valid', 1200)):
            with self.subTest(status=status, wait=wait), patch('django.utils.timezone.now', return_value=now), \
                    self.assertLogs('LSpider', level='INFO') as log:
                rejected = Response()
                rejected.status_code = 429
                if header is not None:
                    rejected.headers['Retry-After'] = header
                transport = MagicMock()
                transport.get.side_effect = [SimpleNamespace(status_code=200, text='<rss><channel/></rss>'),
                                             rejected]
                claimed = claim_next_monitor_task(task_names={BLIZZARD_BLUEPOST_TASK})
                self.assertIsNotNone(claimed)
                self.assertFalse(PortalPostMonitor(transport, claimed).scan(claimed.target))
                self.assertEqual([call.args[0] for call in transport.get.call_args_list],
                                 [FORUM_URL + feed_path, EU_FORUM_URL + feed_path])
                self.assertTrue(complete_monitor_task_lease(claimed.pk, claimed._monitor_task_lease_owner))
            resume = (now + timedelta(seconds=wait)).isoformat()
            self.assertEqual([record.getMessage() for record in log.records if '蓝贴 429' in record.getMessage()],
                             [f'[PortalPostMonitor] 蓝贴 429 region=eu.forums.blizzard.com '
                              f'retry_after={status} next_request_not_before={resume}'])
            now += timedelta(seconds=600)

    def test_loss_during_http_blocks_success_failure_and_new_topic_writes(self):
        task = self.claimed()
        a = self.article()
        with replay.replay_server() as (routes, received, Req):
            class LoseAfterHTTP(Req):
                def get(inner, *args, **kwargs):
                    response = super().get(*args, **kwargs)
                    MonitorTaskLease.objects.filter(task=task).update(owner='replacement')
                    return response
            req = LoseAfterHTTP(is_chrome=False)
            self.addCleanup(req.s.close)
            for status, text in ((200, replay.sample_html()), (403, 'private'), (200, '<html>bad</html>')):
                with self.subTest(status=status, text=text[:12]):
                    MonitorTaskLease.objects.filter(task=task).update(owner='exact-owner')
                    routes[urlsplit(a.url).path] = (status, text)
                    collector = ForumMetadataCollector(req, write_guard=self.guard(task))
                    with self.assertRaises(MonitorTaskLeaseLost):
                        collector.ensure(a, force=True)
                    self.assertEqual(BlizzardForumTopic.objects.count(), 0)
                    self.assertEqual(BlizzardForumCategory.objects.count(), 0)
                    a.refresh_from_db()
                    self.assertIsNone(a.blizzard_topic_id)
            self.assertEqual(len(received), 3)

    def test_expired_owner_and_fresh_ttl_attach_are_fenced(self):
        task = self.claimed()
        a, b = self.article(), self.article(2)
        persist_topic_metadata(a, replay.sample_html(), a.url)
        before = list(BlizzardForumTopic.objects.values())
        with replay.replay_server() as (routes, received, Req):
            req = Req(is_chrome=False)
            self.addCleanup(req.s.close)
            for updates in ({'owner': 'replacement'}, {'owner': 'exact-owner', 'expires_at': timezone.now() - timedelta(seconds=1)}):
                MonitorTaskLease.objects.filter(task=task).update(**updates)
                collector = ForumMetadataCollector(req, write_guard=self.guard(task))
                with self.assertRaises(MonitorTaskLeaseLost):
                    collector.ensure(b)
                b.refresh_from_db()
                self.assertIsNone(b.blizzard_topic_id)
                self.assertEqual(list(BlizzardForumTopic.objects.values()), before)
            self.assertEqual(received, [])

    def test_force_deduplicates_topic_but_body_cache_is_exact_url(self):
        a, b = self.article(), self.article(2)
        with replay.replay_server() as (routes, received, Req):
            routes[urlsplit(a.url).path] = (200, replay.body_html(replay.sample_html(), 'FIRST'))
            routes[urlsplit(b.url).path] = (200, replay.body_html(replay.sample_html(), 'SECOND', post_number=2))
            req = Req(is_chrome=False)
            self.addCleanup(req.s.close)
            collector = ForumMetadataCollector(req)
            self.assertTrue(collector.ensure(a, force=True))
            self.assertTrue(collector.ensure(b, force=True))
            self.assertEqual(a.blizzard_topic_id, b.blizzard_topic_id)
            self.assertEqual(len(received), 1)
            self.assertIn('FIRST', collector.html_for_url(a.url))
            self.assertIn('SECOND', collector.html_for_url(b.url))
            self.assertEqual(received, [urlsplit(a.url).path, urlsplit(b.url).path])
            self.configured_task()
            bluepost = self.configured_task(bluepost=True)
            received.clear()
            with patch('utils.LReq.LReq', Req):
                lease = MonitorTaskLease.objects.create(
                    task=bluepost, owner='rss-running', expires_at=timezone.now() + timedelta(minutes=5),
                )
                with self.assertRaises(CommandError):
                    call_command('refresh_blizzard_forum_metadata', '--apply', stdout=StringIO())
                self.assertEqual(received, [])
                lease.delete()
                out = StringIO()
                call_command('refresh_blizzard_forum_metadata', '--apply', stdout=out)
            self.assertEqual(json.loads(out.getvalue())['count'], 2)
            self.assertEqual(len(received), 1)

    def test_command_pairing_preflight_and_bound_owner(self):
        task = self.claimed()
        a = self.article()
        for args in (('--task-id', str(task.pk)), ('--lease-owner', 'exact-owner')):
            with self.subTest(args=args), self.assertRaises(CommandError):
                call_command('refresh_blizzard_forum_metadata', *args, stdout=StringIO())
        with replay.replay_server() as (routes, received, Req), patch('utils.LReq.LReq', Req):
            routes[urlsplit(a.url).path] = (200, replay.sample_html())
            with self.assertRaises((MonitorTaskLeaseLost, CommandError)):
                call_command('refresh_blizzard_forum_metadata', '--apply', '--task-id', str(task.pk),
                             '--lease-owner', 'wrong', stdout=StringIO())
            self.assertEqual(received, [])
            clock = MonitorTask.objects.get(pk=task.pk).last_scan_time
            out = StringIO()
            call_command('refresh_blizzard_forum_metadata', '--apply', '--task-id', str(task.pk),
                         '--lease-owner', 'exact-owner', stdout=out)
            self.assertEqual(json.loads(out.getvalue())['changed'], 1)
            self.assertEqual(MonitorTask.objects.get(pk=task.pk).last_scan_time, clock)

    def test_command_failure_is_nonzero_safe_json_and_cooldown_survives(self):
        task = self.claimed()
        a = self.article()
        with replay.replay_server() as (routes, received, Req), patch('utils.LReq.LReq', Req):
            routes[urlsplit(a.url).path] = (403, 'private secret')
            out = StringIO()
            with self.assertRaises(CommandError):
                call_command('refresh_blizzard_forum_metadata', '--apply', '--task-id', str(task.pk),
                             '--lease-owner', 'exact-owner', stdout=out)
            report = json.loads(out.getvalue())
            self.assertEqual(report['failed'], 1)
            self.assertNotIn('secret', out.getvalue())
            retry = BlizzardForumTopic.objects.get(external_id=2404092).metadata_retry_at
            out = StringIO()
            call_command('refresh_blizzard_forum_metadata', '--apply', '--task-id', str(task.pk),
                             '--lease-owner', 'exact-owner', stdout=out)
            report = json.loads(out.getvalue())
            self.assertEqual(report['results'][0]['error'], 'metadata_cooldown')
            self.assertEqual(report['skipped'], 1)
            self.assertEqual(len(received), 1)
            self.assertEqual(BlizzardForumTopic.objects.get(external_id=2404092).metadata_retry_at, retry)

    def test_monitor_owner_propagates_and_loss_stops_scan_other_sources(self):
        task = self.claimed(bluepost=True)
        a = self.article()
        with replay.replay_server() as (routes, received, Req):
            rss = '/en/wow/g/blizzard-tracker/posts.rss'
            routes[rss] = (200, f'<rss><channel><item><title>Preserve</title><link>{a.url}</link></item></channel></rss>')
            routes[urlsplit(a.url).path] = (200, replay.sample_html())
            req = Req(is_chrome=False)
            self.addCleanup(req.s.close)
            monitor = PortalPostMonitor(req, task)
            clock = MonitorTask.objects.get(pk=task.pk).last_scan_time
            self.assertTrue(monitor.ensure_article_channel(a))
            original_get = req.get

            def lose_on_rss(*args, **kwargs):
                response = original_get(*args, **kwargs)
                if urlsplit(args[0]).path == rss:
                    MonitorTaskLease.objects.filter(task=task).update(owner='replacement')
                return response

            req.get = lose_on_rss
            with patch.object(monitor, 'update_exwind_latest') as other, \
                    patch.object(monitor, 'update_blizzard_cn_news'), patch.object(monitor, 'update_nga_hot'):
                with self.assertRaises(MonitorTaskLeaseLost):
                    monitor.scan(task.target)
                other.assert_not_called()
            self.assertEqual(received, [urlsplit(a.url).path, rss])
            self.assertEqual(MonitorTask.objects.get(pk=task.pk).last_scan_time, clock)
            offline = PortalPostMonitor(req, MagicMock())
            self.assertIsNone(offline._forum_metadata_collector().write_guard)

    def test_same_scope_other_live_lease_rejects_exact_owner(self):
        task = self.claimed()
        other = self.configured_task()
        MonitorTaskLease.objects.create(task=other, owner='other', expires_at=timezone.now()+timedelta(minutes=5))
        with transaction.atomic(), self.assertRaises(MonitorTaskLeaseLost):
            validate_metadata_lease(task.pk, 'exact-owner')


    def test_fresh_category_ttl_does_not_allow_body_write_after_detail_http_loses_owner(self):
        task = self.claimed(bluepost=True)
        a = self.article()
        persist_topic_metadata(a, replay.sample_html(), a.url)
        before = WowArticle.objects.values().get(pk=a.pk)
        with replay.replay_server() as (routes, received, Req):
            rss = '/en/wow/g/blizzard-tracker/posts.rss'
            routes[rss] = (200, f'<rss><channel><item><title>Preserve</title><link>{a.url}</link></item></channel></rss>')
            routes[urlsplit(a.url).path] = (200, replay.body_html(replay.sample_html()))

            class LoseDuringBody(Req):
                def get(inner, *args, **kwargs):
                    response = super().get(*args, **kwargs)
                    if urlsplit(args[0]).path == urlsplit(a.url).path:
                        MonitorTaskLease.objects.filter(task=task).update(owner='replacement')
                    return response

            req = LoseDuringBody(is_chrome=False)
            self.addCleanup(req.s.close)
            monitor = PortalPostMonitor(req, task)
            with patch.object(monitor, 'update_exwind_latest') as other, \
                    patch.object(monitor, 'update_blizzard_cn_news') as china, patch.object(monitor, 'update_nga_hot') as nga:
                with self.assertRaises(MonitorTaskLeaseLost):
                    monitor.scan(task.target)
                other.assert_not_called();china.assert_not_called();nga.assert_not_called()
            self.assertEqual(WowArticle.objects.values().get(pk=a.pk), before)
            self.assertEqual(received, [rss, urlsplit(a.url).path])

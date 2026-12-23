from datetime import datetime, timedelta
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import resolve

from botend.models import (
    BlizzardForumCategory, BlizzardForumTopic, PtrSpotlightSettings, WowArticle, WowHotfixReport,
    WowInstanceChangeReport, WowSkillDiffReport,
)
from botend.services import news_snapshot, ptr_spotlight_extras as extras
from botend.services.ptr_testing_schedule import CST, article_text, parse_schedule


PUBLISHED = datetime(2026, 12, 2, 2, tzinfo=CST)
SCHEDULE = 'https://us.forums.blizzard.com/en/wow/t/midnight-eclipse-testing-schedule/2434846/1'
# 53081 同时含首领/时间分行、带副本名的首领和 Start/End 跨天开放窗口。
MAIN_BLOCK = """
<h2>Thursday, December 10</h2><h3>Mythic</h3>
<ul><li><strong>Azhemoth</strong> – 11:00 PST (14:00 EST, 20:00 CET)</li>
<li>Keth’rezar, Oblivion’s Grasp – 12:00 PST (15:00 EST, 21:00 CET)</li></ul>
<h2>Friday, December 11</h2><h3>Mythic</h3>
<p>Noctinaxx<br>(The Gearhold)<br>– 14:00 PST (17:00 EST, 23:00 CET)</p>
<h3>The Worldcore - Normal</h3>
<p>Start – 15:00 PST<br>End – Monday, December 14 at 10:00 PST</p>
<h3>The Gearhold - Heroic</h3>
<p>Open – 15:00 PST<br>Close – Monday, December 14 10:00 PST</p>
"""
BLOCKS = json.dumps([{'type': 'html', 'html': MAIN_BLOCK}])


class TestingScheduleParserTests(SimpleTestCase):
    def test_main_topic_lines_and_open_windows(self):
        text = article_text(BLOCKS, '旧正文不能覆盖结构化内容')
        rows = parse_schedule(text, PUBLISHED)
        self.assertEqual([(r['title'], r['difficulty_label'], r['start_at']) for r in rows], [
            ('艾泽巨兽', '史诗', '2026-12-11T03:00:00+08:00'),
            ('凯瑟雷扎尔，遗忘之握', '史诗', '2026-12-11T04:00:00+08:00'),
            ('诺克提纳克斯 （齿轮堡）', '史诗', '2026-12-12T06:00:00+08:00'),
            ('世界之核', '普通', '2026-12-12T07:00:00+08:00'),
            ('齿轮堡', '英雄', '2026-12-12T07:00:00+08:00'),
        ])
        self.assertEqual(rows[0]['end_at'], '2026-12-11T04:00:00+08:00')
        self.assertTrue(all(row['end_at'] == '2026-12-15T02:00:00+08:00' for row in rows[-2:]))
        inline = parse_schedule('The Worldcore (Normal)\nOpen – Friday, December 11 at 15:00 PST\n'
                                'Close – Monday, December 14 10:00 PST', PUBLISHED)
        self.assertEqual(inline, [rows[-2]])

    def test_offsets_clock_formats_and_year_rollover(self):
        cases = (
            ('11:00 AM PST', '03:00:00', '2027-01-05'),
            ('11:00 am PDT', '02:00:00', '2027-01-05'),
            ('02:00 PM EST', '03:00:00', '2027-01-05'),
            ('14:00 EDT', '02:00:00', '2027-01-05'),
            ('13:00 CST (14:00 EST)', '03:00:00', '2027-01-05'),
            ('13:00 CDT', '02:00:00', '2027-01-05'),
            ('20:00 CET', '03:00:00', '2027-01-05'),
            ('20:00 CEST', '02:00:00', '2027-01-05'),
            ('19:00 UTC', '03:00:00', '2027-01-05'),
            ('19:00 GMT', '03:00:00', '2027-01-05'),
            ('3:00 AM UTC+8', '03:00:00', '2027-01-04'),
            ('03:00 北京时间', '03:00:00', '2027-01-04'),
            ('03:00 CST（北京时间）', '03:00:00', '2027-01-04'),
        )
        for clock, stamp, day in cases:
            with self.subTest(clock=clock):
                rows = parse_schedule(f'Monday, January 4\nEcho of Archaedas (LFR) – {clock}', PUBLISHED)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['start_at'], f'{day}T{stamp}+08:00')
                self.assertEqual(rows[0]['difficulty_label'], '随机团')
        rows = parse_schedule('1月4日\n神谕者 – 03:00 CST', PUBLISHED)
        self.assertEqual(rows[0]['start_at'], '2027-01-04T03:00:00+08:00')
        self.assertFalse(parse_schedule('2026-00-01\n无效 – 03:00 UTC', PUBLISHED))


class PtrSpotlightExtrasTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(PTR_SPOTLIGHT_SNAPSHOT_ROOT=self.root/'ptr', NEWS_SNAPSHOT_ROOT=self.root/'news'))
        forum = 'https://us.forums.blizzard.com/en/wow'
        category = BlizzardForumCategory.objects.create(forum_url=forum, external_id=353, name='Midnight: Eclipse PTR',
                                                         slug='eclipse', url=forum+'/c/353', game_version='test')
        self.topic = BlizzardForumTopic.objects.create(forum_url=forum, external_id=2434846, category=category)
        self.factory = RequestFactory()
        self.path = '/portal/api/home/ptr-news/'

    def article(self, title, **fields):
        return WowArticle.objects.create(**{
            'title': title, 'source': 'blizzard_tracker', 'category': 'bluepost', 'blizzard_topic': self.topic,
            'publish_time': PUBLISHED, **fields,
        })

    def test_us_eu_mirrors_before_limit_and_translation_preference(self):
        def note(region, floor, age, **kwargs):
            topic = 2437748 if region == 'us' else 647938
            title = 'Eclipse PTR Development Notes' if region == 'us' else 'Eclipse: PTR  DEVELOPMENT Notes'
            return self.article(title, url=f'https://{region}.forums.blizzard.com/en/wow/t/notes/{topic}/{floor}',
                                publish_time=PUBLISHED - timedelta(seconds=age), **kwargs)

        note('eu', 10, 0)
        ten = note('us', 10, 50)
        nine = note('eu', 9, 3600, content_cn='已翻译')
        note('us', 9, 3609, content='Original')
        rest = [note('us', n, 86400 * (10-n)) for n in (8, 7, 6)]
        note('eu', 5, 86400 * 5)
        five = note('us', 5, 86400 * 5 + 60, content_blocks='[{"text":"notes"}]')
        with self.assertNumQueries(2):
            notes, _ = extras._blueposts(PUBLISHED)
        self.assertEqual([r['id'] for r in notes], [r.pk for r in (ten, nine, *rest, five)])

    def test_same_floor_outside_window_and_same_region_are_distinct(self):
        for region, topic, hours in [('us', 123, 0), ('us', 124, 1), ('eu', 125, 50)]:
            self.article('PTR Development Notes', publish_time=PUBLISHED - timedelta(hours=hours),
                         url=f'https://{region}.forums.blizzard.com/en/wow/t/notes/{topic}/10')
        self.assertEqual(len(extras._blueposts(PUBLISHED)[0]), 3)

    def test_read_time_three_day_window_for_notes_and_reports(self):
        def rows(kind):
            return [dict(id=i, title='模拟', branch='wowxptr', kind=kind, publish_time=extras._published(
                PUBLISHED - timedelta(minutes=minutes))) for i, minutes in enumerate((-1, 0, 4319, 4320, 4321))]
        kinds = ('skill_diff', 'hotfix', 'instance')
        extras._write(self.root/'ptr'/'extras.json', {
            'dev_notes': rows('bluepost'), 'reports': [r for kind in kinds for r in rows(kind)]})
        with self.assertNumQueries(0):
            payload = extras.read_ptr_spotlight_extras(PUBLISHED)
            later = extras.read_ptr_spotlight_extras(PUBLISHED + timedelta(minutes=2))
        for kind in ('bluepost', *kinds):
            key = 'dev_notes' if kind == 'bluepost' else 'reports'
            selected = [r for r in payload[key] if r['kind'] == kind]
            self.assertEqual([r['id'] for r in selected if r['is_new']], [1, 2, 3])
            self.assertEqual([r['id'] for r in selected if r['is_today']], [0, 1])
            self.assertEqual([r['id'] for r in later[key] if r['kind'] == kind and r['is_new']], [0, 1])

    def test_fusion_identity_limit_and_public_midnight_revalidation(self):
        now = datetime(2026,12,10,23,59,tzinfo=CST)
        template = 'https://us.forums.blizzard.com/en/wow/t/dev-notes/25000/1'
        self.article('Midnight: Eclipse PTR Development Notes', url=template, publish_time=now-timedelta(days=1))
        same = self.article('Development Notes', title_cn='测试服开发说明',
                            url=template.replace('dev-notes', 'new-slug'), publish_time=now)
        self.article('WoW Forever Beta Development Notes', publish_time=now)
        self.article('Classic PTR Development Notes', publish_time=now)
        feedback = self.article('Development Notes Feedback', publish_time=now)
        self.article('PTR Development Notes', source='exwind', url='https://exwind.net/post/blue/54321/')
        ptr = WowSkillDiffReport.objects.create(branch='wowxptr', to_build='12.2.0.71269', from_build='12.2.0.71260',
                                               class_count=2, spell_count=8, content_md='# 职业变更')
        hotfix = WowHotfixReport.objects.create(branch='wowt', to_push=3, collection_complete=True,
                                               class_class_count=1, class_spell_count=4, class_content_html_path='class.html')
        beta = WowHotfixReport.objects.create(branch='wow_beta', to_push=5, collection_complete=True,
                                             class_class_count=1, class_spell_count=4, class_content_html_path='class.html')
        WowSkillDiffReport.objects.create(branch='wow', to_build='12.1.7', from_build='12.1.6', class_count=5,
                                          spell_count=20, content_md='# 正式服')
        WowSkillDiffReport.objects.create(branch='wowt', to_build='12.2.0.9', from_build='', class_count=1, spell_count=1)
        WowHotfixReport.objects.create(branch='wowt', to_push=4, class_class_count=1, class_spell_count=2,
                                      class_content_html_path='unverified.html')
        instance_ids = []
        for index, (branch, channel) in enumerate((('wowxptr', 'build'), ('wowt', 'hotfix'), ('wow', 'build'))):
            instance = WowInstanceChangeReport.objects.create(
                branch=branch, channel=channel, source_id=100+index, status='published', published_at=now,
                title='PTR 12.2.0.71269 · 版本更新 · 世界之核（关联 7 个技能）',
                document={'coordinate': {'to_build': '12.2.0.71269'}}, has_raid=channel == 'hotfix',
                has_dungeon=channel == 'build', has_mplus=channel == 'build',
            )
            if branch != 'wow':
                instance_ids.append(instance.pk)
        for i in range(8):
            self.article('PTR 开发笔记 ' + str(i), publish_time=now-timedelta(days=2, hours=i))
        WowSkillDiffReport.objects.filter(pk=ptr.pk).update(created_at=now-timedelta(minutes=3))
        WowHotfixReport.objects.filter(pk=hotfix.pk).update(created_at=now-timedelta(minutes=4))
        PtrSpotlightSettings.objects.update_or_create(pk=1, defaults={'auto_news': False, 'enabled': True})
        with patch.object(extras.timezone, 'now', return_value=now):
            self.assertTrue(extras.refresh_ptr_spotlight_extras(allow_ai=False))
            read = resolve(self.path).func
            with self.assertNumQueries(2), patch.object(extras, 'GLMClient') as ai:
                response = read(self.factory.get(self.path))
            ai.assert_not_called()
            payload = json.loads(response.content)
            self.assertEqual(len(payload['dev_notes']), 6)
            first = payload['dev_notes'][0]
            self.assertEqual((first['id'], first['tag'], first['is_today']), (feedback.pk, '开发笔记', True))
            self.assertEqual(payload['dev_notes'][1]['id'], same.pk)
            self.assertTrue(all(row['kind'] == 'bluepost' for row in payload['dev_notes']))
            instances = [row for row in payload['reports'] if row['kind'] == 'instance']
            diff, fix = payload['reports'][2:]
            self.assertEqual((diff['title'], diff['build_label'], diff['href']),
                             ('PTR X · 职业变更', 'PTR 12.2.0.71269', f'/portal/wow-skill-diff/{ptr.pk}/'))
            self.assertEqual((fix['tag'], fix['href']), ('热修', f'/portal/wow-hotfix-class/{hotfix.pk}/'))
            self.assertNotIn(f'/portal/wow-hotfix-class/{beta.pk}/', {row['href'] for row in payload['reports']})
            self.assertEqual(fix['labels'], [['class', '职业']])
            self.assertEqual([row['labels'] for row in instances], [[['raid', '团队副本']],
                                                                   [['dungeon', '地下城'], ['mplus', '大秘境']]])
            self.assertEqual({row['href'] for row in instances}, {
                f'/portal/wow-instance-change/{ident}/' for ident in instance_ids
            })
            self.assertEqual(sum(item['is_today'] for item in payload['dev_notes']), 2)
            self.assertEqual(payload['schedule'], [])
            tag = response['ETag']
            self.assertEqual(read(self.factory.get(self.path, HTTP_IF_NONE_MATCH=tag)).status_code, 304)
        with patch.object(extras.timezone, 'now', return_value=now+timedelta(minutes=1)):
            response = read(self.factory.get(self.path, HTTP_IF_NONE_MATCH=tag))
            self.assertEqual(response.status_code, 200)
            self.assertFalse(any(item['is_today'] for item in json.loads(response.content)['dev_notes']))
        PtrSpotlightSettings.objects.update(enabled=False)
        with self.assertNumQueries(1):
            response = read(self.factory.get(self.path))
        self.assertNotIn('dev_notes', json.loads(response.content))

    def test_old_snapshot_separates_mixed_notes_without_database_reads(self):
        root = self.root / 'ptr'
        base = {'id': 1, 'title': '原始标题', 'publish_time': '2026-12-10 23:59:00'}
        extras._write(root/'extras.json', {'dev_notes': [dict(base, kind='bluepost'),
            dict(base, kind='hotfix', branch='wow_beta'), dict(base, kind='skill_diff', branch='wowxptr')],
            'instance_reports': [dict(base, id=2)]})
        with self.assertNumQueries(0):
            payload = extras.read_ptr_spotlight_extras()
        self.assertEqual([row['kind'] for row in payload['dev_notes']], ['bluepost'])
        self.assertEqual([row['labels'] for row in payload['reports']],
                         [[('instance', '副本')], [('class', '职业')]])

    def test_refresh_main_topic_and_ignore_empty_and_other_products(self):
        main = self.article('Midnight: Eclipse Testing Schedule', url=SCHEDULE, content_blocks=BLOCKS)
        self.article('Midnight: Eclipse Testing Schedule', url=SCHEDULE[:-1]+'2',
                     content='本楼只有测试服补充。', publish_time=PUBLISHED+timedelta(days=3))
        self.article('Midnight: Eclipse Testing Schedule', url=SCHEDULE[:-1]+'3',
                     publish_time=PUBLISHED+timedelta(days=4))
        self.article('WoW Forever Beta Testing Schedule', content_blocks=BLOCKS)
        self.article('Classic Raid Testing Schedule', content_blocks=BLOCKS)
        when = datetime(2026,12,11,3,1,tzinfo=CST)
        with patch.object(extras.timezone, 'now', return_value=when), patch.object(extras, 'GLMClient') as ai:
            output = StringIO()
            call_command('refresh_ptr_spotlight_extras', '--force', '--no-ai', stdout=output)
        ai.assert_not_called()
        self.assertIn('已发布', output.getvalue())
        self.assertFalse((self.root/'news'/'index.json').exists())
        with self.assertNumQueries(0):
            schedule = extras.read_ptr_spotlight_extras(when)['schedule']
        self.assertEqual(len(schedule), 5)
        self.assertEqual((schedule[0]['status'], schedule[0]['date_label'], schedule[0]['source_url']),
                         ('live', '12-11 周五', f'/portal/article/{main.pk}/'))
        self.assertEqual(schedule[-1]['time_label'], '12-12 07:00 – 12-15 02:00')
        self.assertEqual(len(extras.read_ptr_spotlight_extras(when+timedelta(hours=1))['schedule']), 4)
        self.assertEqual(extras.read_ptr_spotlight_extras(when+timedelta(days=5))['schedule'], [])

    def test_ai_gate_validation_and_content_cache_for_success_and_empty(self):
        text = ('Friday, December 11. The test schedule for the whole raid is recorded in another format. '
                'The first planned slot starts at 11:00 Pacific time after the preparation and safety check.')
        article = self.article('Raid Testing Schedule', content=text)
        self.article('Dungeon Testing Schedule', content='短通知 December 11 11:00 Pacific time')
        self.article('Dungeon Testing Schedule', content='无日期与时间的长正文。'*30)
        valid = dict(title='Azhemoth', difficulty_label='Mythic', start_at='2026-12-12T03:00:00+08:00',
                     end_at='2026-12-12T04:00:00+08:00')
        invalid = [dict(valid, start_at='2026-12-12T03:00:00+07:00'),
                   dict(valid, end_at='2027-12-12T04:00:00+08:00'), dict(valid, title='')]
        with patch.object(extras.timezone, 'now', return_value=PUBLISHED), patch.object(extras, 'GLMClient') as factory:
            client = factory.return_value
            client.available = True
            client.send_message.side_effect = [json.dumps([valid, *invalid]), '[]']
            self.assertTrue(extras.refresh_ptr_spotlight_extras(allow_ai=False))
            factory.assert_not_called()
            self.assertTrue(extras.refresh_ptr_spotlight_extras())
            factory.assert_called_once_with(scope='general')
            self.assertEqual(client.send_message.call_count, 1)
            self.assertEqual([r['title'] for r in extras.read_ptr_spotlight_extras()['schedule']], ['艾泽巨兽'])
            self.assertTrue(extras.refresh_ptr_spotlight_extras())
            self.assertEqual(client.send_message.call_count, 1)
            article.content = text + ' The allocation was edited.'
            article.save()
            self.assertTrue(extras.refresh_ptr_spotlight_extras())
            self.assertEqual(extras.read_ptr_spotlight_extras()['schedule'], [])
            self.assertTrue(extras.refresh_ptr_spotlight_extras())
            self.assertEqual(client.send_message.call_count, 2)
        self.assertEqual(len(extras._document(self.root/'ptr'/'schedule_cache.json')), 2)

    def test_signals_are_deferred_until_commit_for_every_source(self):
        original = extras._write
        with patch.object(extras, '_write', wraps=original) as write:
            with self.captureOnCommitCallbacks(execute=True):
                self.article('PTR Development Notes')
                self.topic.save()
                self.topic.category.save()
                WowSkillDiffReport.objects.create(branch='wowt', from_build='1', to_build='2')
                WowHotfixReport.objects.create(branch='wowt', to_push=7).delete()
                write.assert_not_called()
            self.assertGreaterEqual(write.call_count, 5)
        self.assertTrue((self.root/'ptr'/'revision.json').is_file())

    def test_news_version_filter_counts_and_pagination_leave_default_unchanged(self):
        for n in range(13):
            self.article(f'[PTR] update {n}', source='wowhead' if n < 11 else 'icy_veins', category='news')
        for title in ('[Live] release','[Classic] raid','World of Warcraft: Forever Beta Development Notes'):
            self.article(title, source='wowhead', category='news')
        self.assertTrue(news_snapshot.refresh_news_snapshot())
        index = '/portal/api/news/'
        read = resolve(index).func
        with self.assertNumQueries(0):
            second = json.loads(read(self.factory.get(index, {'version': 'test', 'page_size': '10', 'page': '2'})).content)
            filtered = json.loads(read(self.factory.get(index, {'version': 'test', 'source': 'icy_veins'})).content)
        self.assertEqual((second['meta']['total'], second['meta']['version'], len(second['data'])), (13, 'test', 3))
        self.assertEqual({r['key']: r['count'] for r in second['sources']}, {'wowhead': 11, 'icy_veins': 2})
        self.assertEqual(filtered['meta']['total'], 2)
        default = json.loads(read(self.factory.get(index)).content)
        self.assertEqual(default['meta']['total'], 16)
        self.assertNotIn('version', default['meta'])
        self.assertEqual(self.client.get('/portal/news/', {'version': 'test'}).status_code, 200)

from datetime import datetime, timezone
from unittest.mock import patch
from urllib.parse import urlencode

from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.db import OperationalError
from django.test import Client, SimpleTestCase, TestCase
from django.urls import resolve, reverse
from django.utils import timezone as django_timezone

from botend.models import DashboardUserGroup, PtrSpotlightItem, PtrSpotlightSettings, WowArticle


PATH = '/dashboard/ptr-spotlight/'


class SpotlightRouteTests(SimpleTestCase):
    def test_editor_route(self):
        self.assertEqual(reverse('dashboard_ptr_spotlight'), PATH)
        self.assertEqual(resolve(PATH).url_name, 'dashboard_ptr_spotlight')


class SpotlightEditorTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for username, permission in [('editor', 'portal.navigation'), ('other', 'news.index')]:
            user = get_user_model().objects.create_user(username, password='fixture-only', is_staff=True)
            DashboardUserGroup.objects.create(name=username, permission_codes=[permission]).users.add(user)

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.assertTrue(self.client.login(username='editor', password='fixture-only'))

    def form(self, query):
        response = self.client.get(query)
        self.assertEqual(response.status_code, 200)
        form = BeautifulSoup(response.content, 'html.parser').select_one('form[method="post"]')
        data = {}
        for field in form.select('input[name], textarea[name], select[name]'):
            if field.get('type') == 'checkbox' and not field.has_attr('checked'):
                continue
            value = field.get('value', 'on' if field.get('type') == 'checkbox' else '')
            if field.name == 'select':
                value = (field.select_one('option[selected]') or field.option)['value']
            if field.name == 'textarea':
                value = field.get_text().strip()
            data[field['name']] = value
        return dict(data, action='save')

    def save(self, query, data):
        response = self.client.post(query, data)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['message'].startswith('已删除' if data['action'] == 'delete' else '已保存'))
        return self.client.get(query.split('?')[0])

    def test_legacy_settings_opens_shell(self):
        tool = PtrSpotlightItem.objects.create(kind='tool', title='测试', url='/tools/')
        for selector, area, target in [('', 'settings', ''), ('?settings=1', 'settings', 'settings:1'),
                                       ('?new=tool', 'tools', 'new:tool'), ('?new=news', 'news', 'new:news'),
                                       ('?source=1', 'news', 'source:1'),
                                       (f'?edit={tool.pk}', 'tools', f'edit:{tool.pk}')]:
            with self.subTest(selector=selector):
                params = {'section': 'ptr-spotlight-' + area}
                if target:
                    params['ptr_target'] = target
                self.assertRedirects(self.client.get(PATH + selector), '/dashboard/?' + urlencode(params),
                                     fetch_redirect_response=False)

    def test_legacy_open_form_post(self):
        query = 'settings/?settings=1'
        form = self.form(PATH + query)
        legacy_url = PATH + '?settings=1'
        response = self.client.post(legacy_url, dict(form, title='旧标签页提交'))
        self.assertRedirects(response, '/dashboard/?section=ptr-spotlight-settings', fetch_redirect_response=False)
        self.assertContains(self.client.get(PATH + 'settings/'), '旧标签页提交')
        self.assertEqual(self.client.post(legacy_url, form).status_code, 409)

    def assert_no_editor_in_shell(self):
        shell = self.client.get('/dashboard/')
        self.assertNotContains(shell, 'data-ptr-area=')
        self.assertNotContains(shell, 'data-dashboard-section="ptr-spotlight-')

    def test_access_and_csrf(self):
        query = '?new=news'
        form = self.form(PATH + 'news/' + query)
        form.update(title='禁止写入', url='/denied/')
        cookie = self.client.cookies['csrftoken'].value
        sidebar = BeautifulSoup(self.client.get('/dashboard/').content, 'html.parser')
        for area in ('settings', 'tools', 'news'):
            section = 'ptr-spotlight-' + area
            self.assertEqual(sidebar.select_one(f'#sidebar [data-dashboard-section="{section}"] a')['href'],
                             '/dashboard/?section=' + section)
        for base in (PATH, PATH + 'news/'):
            self.assertEqual(self.client.post(base + query, {k:v for k,v in form.items()
                                                             if k != 'csrfmiddlewaretoken'}).status_code, 403)
        for who in ('other', None):
            with self.subTest(who=who):
                self.client.logout()
                if who:
                    self.assertTrue(self.client.login(username=who, password='fixture-only'))
                    self.assert_no_editor_in_shell()
                self.client.cookies['csrftoken'] = cookie
                for base in (PATH, PATH + 'news/'):
                    self.assertEqual(self.client.get(base).status_code, 403)
                    response = self.client.post(base + query, form)
                    self.assertEqual(response.status_code, 403)
                    self.assertIn('无权', response.json()['message'])
        self.assertFalse(PtrSpotlightItem.objects.filter(title='禁止写入').exists())

    def test_navigation_permission_without_staff_cannot_enter_editor(self):
        form = self.form(PATH + 'tools/?new=tool')
        reader = get_user_model().objects.create_user('group-reader', password='fixture-only')
        DashboardUserGroup.objects.get(name='editor').users.add(reader)
        self.assertTrue(self.client.login(username='group-reader', password='fixture-only'))
        self.assert_no_editor_in_shell()
        form.update(csrfmiddlewaretoken=self.client.cookies['csrftoken'].value, title='禁止写入', url='/denied/')
        for base in (PATH, PATH + 'tools/'):
            self.assertEqual(self.client.get(base).status_code, 403)
            self.assertEqual(self.client.post(base + '?new=tool', form).status_code, 403)
        self.assertFalse(PtrSpotlightItem.objects.filter(title='禁止写入').exists())

    @patch('botend.dashboard.ptr_spotlight.automatic_rows', return_value=[])
    def test_only_news_list_reads_snapshot(self, rows):
        PtrSpotlightItem.objects.all().delete()
        tool = PtrSpotlightItem.objects.create(kind='tool', title='隔离工具', url='/example/',
                                               description='查看测试进度', icon='chart')
        manual = PtrSpotlightItem.objects.create(kind='news', title='隔离新闻', url='/news/')
        PtrSpotlightItem.objects.create(kind='news', title='隐藏新闻', url='/hidden/', enabled=False)
        PtrSpotlightItem.objects.create(kind='tool', title='隐藏工具', url='/hidden/', enabled=False)
        self.client.get('/dashboard/')
        overview = self.client.get(PATH + 'settings/')
        self.assertContains(overview, '共 <strong>2</strong> 条 · <strong>1</strong> 条启用 · <strong>1</strong> 条隐藏')
        self.assertContains(overview, '1</strong> 项启用 · 共 <strong>2</strong> 项')
        self.assertContains(overview, tool.title)
        self.assertNotContains(overview, '隐藏工具')
        tools = self.client.get(PATH + 'tools/')
        self.assertContains(tools, tool.title)
        self.assertContains(tools, '查看测试进度')
        self.assertContains(tools, 'icons.svg#icon-chart')
        self.assertNotContains(tools, manual.title)
        form = self.form(PATH + f'tools/?edit={tool.pk}')
        for bad in ('tools/?source=1', 'tools/?new=tool&new=news', f'news/?edit={tool.pk}'):
            self.assertEqual(self.client.get(PATH + bad).status_code, 404)
            self.assertEqual(self.client.post(PATH + bad, dict(form, action='delete')).status_code, 404)
        self.assertTrue(PtrSpotlightItem.objects.filter(pk=tool.pk).exists())
        rows.assert_not_called()
        news = self.client.get(PATH + 'news/')
        self.assertContains(news, manual.title)
        self.assertNotContains(news, tool.title)
        rows.assert_called_once_with()

    def test_write_failure_is_not_reported_as_success(self):
        query = PATH + 'settings/?settings=1'
        form = dict(self.form(query), title='数据库写入失败')
        with patch.object(PtrSpotlightSettings, 'save', side_effect=OperationalError('test write failure')), \
             self.assertLogs('botend.dashboard.ptr_spotlight', level='ERROR'):
            response = self.client.post(query, form)
        self.assertContains(response, '未保存', status_code=503)
        self.assertNotEqual(PtrSpotlightSettings.objects.get(pk=1).title, form['title'])

    def test_settings_and_stale_edit(self):
        query = PATH + 'settings/?settings=1'
        form = self.form(query)
        form.update(title='测试中', news_heading='快讯', tools_heading='入口')
        form.pop('auto_news'); form.pop('enabled')
        self.assertContains(self.save(query, form), '测试中')
        settings = PtrSpotlightSettings.objects.get(pk=1)
        self.assertEqual((settings.title, settings.news_heading, settings.tools_heading, settings.auto_news, settings.enabled),
                         ('测试中', '快讯', '入口', False, False))
        response = self.client.post(query, dict(form, title='过期修改'))
        self.assertContains(response, '已变化', status_code=409)
        settings.refresh_from_db()
        self.assertEqual(settings.title, '测试中')

    def test_countdown_settings_save_display_validate_and_clear(self):
        query = PATH + 'settings/?settings=1'
        self.assertContains(self.client.get(PATH + 'settings/'), '倒计时：未设置（首页隐藏）')
        field = BeautifulSoup(self.client.get(query).content, 'html.parser').select_one('[name="countdown_target"]')
        self.assertEqual(field['type'], 'datetime-local')
        form = dict(self.form(query), countdown_label='团本测试倒计时',
                    countdown_target='2027-01-21T07:00', countdown_done_text='团本测试已开启')
        with django_timezone.override('America/Los_Angeles'):
            response = self.save(query, form)
            self.assertContains(response, '团本测试倒计时 · 2027-01-21 07:00（北京时间）')
            settings = PtrSpotlightSettings.objects.get(pk=1)
            self.assertEqual(settings.countdown_target, datetime(2027, 1, 20, 23, tzinfo=timezone.utc))
            existing = self.form(query)
            self.assertEqual(existing['countdown_target'], '2027-01-21T07:00')
            self.assertEqual(existing['countdown_done_text'], '团本测试已开启')
            for invalid in ({'countdown_target': '2027-02-31T07:00'}, {'countdown_label': '长' * 81}):
                with self.subTest(invalid=invalid):
                    self.assertEqual(self.client.post(query, {**existing, **invalid}).status_code, 400)
            # 即使浏览器上显示的分钟一致，后台改变秒数也会让旧表单过期。
            PtrSpotlightSettings.objects.update(countdown_target=settings.countdown_target.replace(second=42))
            self.assertEqual(self.client.post(query, dict(existing, countdown_done_text='旧表单')).status_code, 409)
            current = self.form(query)
            self.assertEqual(current['countdown_target'], existing['countdown_target'])
            cleared = self.save(query, dict(current, countdown_target=''))
            self.assertContains(cleared, '倒计时：未设置（首页隐藏）')
            settings.refresh_from_db()
            self.assertIsNone(settings.countdown_target)

    def test_missing_settings_recover_only_on_explicit_save(self):
        PtrSpotlightSettings.objects.all().delete()
        tools = list(PtrSpotlightItem.objects.values_list('pk', flat=True))
        self.assertContains(self.client.get(PATH + 'settings/'), '尚未配置')
        query = PATH + 'settings/?settings=1'
        form = self.form(query)
        self.assertFalse(PtrSpotlightSettings.objects.exists())
        self.save(query, dict(form, title='重新设置', news_heading='快讯', tools_heading='入口'))
        self.assertEqual(PtrSpotlightSettings.objects.get(pk=1).title, '重新设置')
        self.assertEqual(self.client.post(query, dict(form, title='旧表单')).status_code, 409)
        self.assertEqual(list(PtrSpotlightItem.objects.values_list('pk', flat=True)), tools)

    def test_manual_item_lifecycle(self):
        for kind in ('tool', 'news'):
            with self.subTest(kind=kind):
                base = PATH + ('tools/' if kind == 'tool' else 'news/')
                query = base + '?new=' + kind
                form = self.form(query)
                form.update(title='<b>新卡片</b>', url='/reader/', position=0)
                page = self.save(query, form)
                self.assertContains(page, '&lt;b&gt;新卡片&lt;/b&gt;')
                item = PtrSpotlightItem.objects.get(kind=kind, title=form['title'])
                self.assertIsNone(item.source_article_id)
                query = base + f'?edit={item.pk}'
                old = self.form(query)
                form = dict(old, position=7, description='更新', url='https://example.org/ptr/', title='新标题')
                form.pop('enabled')
                self.save(query, form)
                item.refresh_from_db()
                self.assertEqual((item.enabled, item.position, item.title, item.description, item.url),
                                 (False, 7, '新标题', '更新', 'https://example.org/ptr/'))
                self.assertEqual(self.client.post(query, dict(old, action='delete')).status_code, 409)
                self.save(query, dict(self.form(query), enabled='on'))
                item.refresh_from_db(); self.assertTrue(item.enabled)
                self.save(query, dict(self.form(query), action='delete'))
                self.assertFalse(PtrSpotlightItem.objects.filter(pk=item.pk).exists())

    def test_invalid_data_creates_nothing(self):
        query = PATH + 'tools/?new=tool'
        form = dict(self.form(query), title='无效卡片', url='/ok/')
        for change in ({'url': 'javascript:bad'}, {'position': -1}, {'icon': 'invalid'}, {'title': ''}):
            with self.subTest(change=change):
                self.assertContains(self.client.post(query, {**form, **change}), '未保存', status_code=400)
        self.assertFalse(PtrSpotlightItem.objects.filter(title='无效卡片').exists())

    @patch('botend.services.ptr_spotlight.read_home_ptr_news')
    def test_automatic_override_uses_current_snapshot_only(self, snapshot):
        source = WowArticle.objects.create(title='Original', title_cn='档案原题', url='https://example.org/source')
        row = {'id': source.pk, 'title': source.title, 'title_cn': source.title_cn,
               'href': f'/portal/article/{source.pk}/', 'publish_time': '2026-12-01T09:00:00Z'}
        snapshot.return_value = {'status':'success', 'data':[row], 'snapshot':{'state':'ready'}}
        query = PATH + f'news/?source={source.pk}'
        form = self.form(query)
        self.assertEqual((form['title'], form['url']), ('档案原题', row['href']))
        form.update(title='编辑标题', url='/edited/')
        form.pop('enabled')
        self.assertIn(self.client.post(PATH + 'news/?source=99999999', form).status_code, (404, 409))
        snapshot.return_value['data'] = []
        self.assertIn(self.client.post(query, form).status_code, (404, 409))
        self.assertFalse(PtrSpotlightItem.objects.filter(source_article_id__isnull=False).exists())
        snapshot.return_value['data'] = [row]
        self.save(query, form)
        override = PtrSpotlightItem.objects.get(source_article_id=source.pk)
        self.assertEqual((override.kind, override.title, override.url, override.enabled), ('news','编辑标题','/edited/',False))
        self.assertContains(self.client.get(PATH + 'news/'), '已设覆盖（隐藏）')
        self.assertEqual(self.client.post(query, form).status_code, 409)
        edit = PATH + f'news/?edit={override.pk}'
        self.assertContains(self.client.get(edit), '档案原题')
        self.assertContains(self.client.get(edit), '恢复自动')
        self.save(edit, dict(self.form(edit), action='delete'))
        self.assertEqual(self.form(query)['title'], source.title_cn)
        row['href'] = 'http://example.org/legacy'
        self.assertEqual(self.form(query)['url'], reverse('portal_article', args=[source.pk]))
        source.refresh_from_db()
        self.assertEqual((source.title, source.title_cn, source.url), ('Original', '档案原题', 'https://example.org/source'))

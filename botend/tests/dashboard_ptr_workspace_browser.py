"""Loopback Chromium acceptance. Run explicitly (requires the QA browser venv):
python manage.py test botend.tests.dashboard_ptr_workspace_browser --settings=LMonitor.settings_test_sqlite
"""
import re
from datetime import datetime, timezone
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from playwright.sync_api import expect, sync_playwright

from botend.models import DashboardUserGroup, PtrSpotlightSettings


SECTIONS = ('settings', 'news', 'tools')
LEGACY = '/dashboard/ptr-spotlight/'


def key(section):
    return 'ptr-spotlight-' + section


def path(section):
    return '/dashboard/?section=' + key(section)


def action(scope, pattern):
    name = re.compile(pattern)
    return scope.get_by_role('button', name=name).or_(scope.get_by_role('link', name=name))


class PtrWorkspaceBrowserTests(StaticLiveServerTestCase):
    host = '127.0.0.1'

    def setUp(self):
        super().setUp()
        snapshots = TemporaryDirectory()
        self.addCleanup(snapshots.cleanup)
        self.enterContext(self.settings(NEWS_SNAPSHOT_ROOT=snapshots.name))
        self.password = token_urlsafe(20)
        user = get_user_model().objects.create_user('ptr-editor-fixture', password=self.password, is_staff=True)
        DashboardUserGroup.objects.create(name='PTR fixture', permission_codes=['portal.navigation']).users.add(user)
        # LiveServerTestCase flushes migration seeds between cases. Keep the
        # public panel available even when this case is run last or on its own.
        PtrSpotlightSettings.objects.update_or_create(pk=1, defaults={
            'title': '12.2 测试服', 'news_heading': '测试服新闻', 'tools_heading': '测试服工具',
            'enabled': True, 'auto_news': False,
            'countdown_target': datetime(2027, 1, 20, 23, tzinfo=timezone.utc),
        })
        pw = self.enterContext(sync_playwright())
        self.browser = pw.chromium.launch()
        self.addCleanup(self.browser.close)

    def new_page(self, mobile=False):
        ctx = self.browser.new_context(viewport={'width': 390 if mobile else 1440, 'height': 844},
                                       has_touch=mobile, is_mobile=mobile, service_workers='block')
        self.addCleanup(ctx.close)
        origin = urlsplit(self.live_server_url).netloc
        # Never replace a local response, including CSRF, static JS, editor or homepage reads.
        ctx.route('**/*', lambda route: route.continue_() if urlsplit(route.request.url).netloc == origin else route.abort())
        page = ctx.new_page()
        page.set_default_timeout(5000)
        return page

    def login(self, page):
        page.goto(self.live_server_url + '/auth/login/?next=/dashboard/')
        page.get_by_label('用户名').fill('ptr-editor-fixture')
        page.get_by_label('密码', exact=True).fill(self.password)
        page.get_by_role('button', name='登录', exact=True).click()
        page.wait_for_url('**/dashboard/**')
        expect(page.locator('#sidebar')).to_be_attached()

    def panel(self, page, section):
        return page.locator('#' + key(section))

    def entry(self, page, section):
        return page.locator('#sidebar').get_by_role('link').and_(page.locator(f'[href$="?section={key(section)}"]'))

    def assert_active(self, page, section, *, allow_editor_query=False):
        url = self.live_server_url + path(section)
        expect(page).to_have_url(re.compile(re.escape(url) + r'(?:&[^#]*)?$') if allow_editor_query else url)
        for name in SECTIONS:
            panel = self.panel(page, name)
            if name == section:
                expect(panel).to_be_visible()
            else:
                expect(panel).to_be_hidden()

    def test_desktop_sidebar_and_history_keep_one_document(self):
        page = self.new_page()
        self.login(page)
        page.evaluate('window.__ptrDocument = "original"')
        for name in SECTIONS:
            self.entry(page, name).click()
            self.assert_active(page, name)
            self.assertEqual(page.evaluate('window.__ptrDocument'), 'original')
        for move, name in [(page.go_back, 'news'), (page.go_back, 'settings'),
                           (page.go_forward, 'news'), (page.go_forward, 'tools')]:
            move()
            self.assert_active(page, name)
            self.assertEqual(page.evaluate('window.__ptrDocument'), 'original')

    def test_legacy_entry_and_refresh(self):
        page = self.new_page()
        self.login(page)
        for suffix, section in [('', 'settings'), ('?new=tool', 'tools')]:
            with self.subTest(suffix=suffix):
                page.goto(self.live_server_url + LEGACY + suffix)
                self.assert_active(page, section, allow_editor_query=bool(suffix))
                page.reload()
                self.assert_active(page, section, allow_editor_query=bool(suffix))

    def test_mobile_sidebar_can_exit_and_select(self):
        page = self.new_page(mobile=True)
        self.login(page)
        toggle = page.get_by_role('button', name='后台导航', exact=True)
        toggle.tap()
        expect(toggle).to_have_attribute('aria-expanded', 'true')
        page.keyboard.press('Escape')
        expect(toggle).to_have_attribute('aria-expanded', 'false')
        toggle.tap()
        self.entry(page, 'news').tap()
        self.assert_active(page, 'news')
        expect(toggle).to_have_attribute('aria-expanded', 'false')
        expect(page.locator('#sidebar-overlay')).to_be_hidden()

    def test_workspace_tabs_refresh_overview_and_save_settings_and_news(self):
        page = self.new_page(mobile=True)
        self.login(page)
        page.goto(self.live_server_url + path('settings'))
        page.evaluate('window.__ptrDocument = "original"')
        settings, news, tools = (self.panel(page, name) for name in SECTIONS)
        expect(settings.get_by_role('link', name='预览首页')).to_have_attribute('href', '/')
        expect(settings.locator('.ptr-tabs a[aria-current=page]')).to_have_text('专区设置')
        expect(settings.locator('.ptr-overview')).to_have_css('display', 'grid')
        settings.get_by_role('link', name='编辑专区设置').tap()
        form = settings.locator('[data-ptr-form]')
        clock = form.get_by_label('倒计时目标时间（北京时间）')
        expect(clock).to_have_value('2027-01-21T07:00')
        expect(form.locator('.ptr-fields--countdown')).to_have_css('display', 'grid')
        expect(form.get_by_role('button', name='清空时间')).to_have_css('min-height', '40px')
        form.get_by_role('button', name='清空时间').tap()
        expect(clock).to_have_value('')
        form.get_by_role('button', name='保存').tap()
        expect(settings.get_by_text('倒计时：未设置（首页隐藏）')).to_be_visible()
        expect(settings.locator('[data-ptr-status]')).to_have_attribute('data-ptr-tone', 'success')
        settings.get_by_role('link', name='管理新闻').tap()
        self.assert_active(page, 'news')
        expect(news.locator('.ptr-tabs a[aria-current=page]')).to_have_text('新闻管理')
        news.get_by_role('link', name='添加手动新闻').tap()
        form = news.locator('[data-ptr-form]')
        expect(form.locator('[name=icon]')).to_have_attribute('type', 'hidden')
        title = '测试服手动公告'
        form.get_by_label('标题').fill(title)
        form.get_by_label('说明').fill('用于确认异步保存后的列表')
        form.get_by_label('链接地址').fill('/portal/news/?ptr=' + 'field' * 35)
        form.get_by_role('button', name='保存').tap()
        expect(news.locator('[data-ptr-item]').get_by_role('heading', name=title)).to_be_visible()
        expect(news.locator('.ptr-badge').get_by_text('显示', exact=True)).to_be_visible()
        self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))

        news.locator('.ptr-tabs').get_by_role('link', name='工具管理').tap()
        self.assert_active(page, 'tools')
        expect(tools.locator('.ptr-tabs a[aria-current=page]')).to_have_text('工具管理')
        tools.locator('.ptr-tabs').get_by_role('link', name='专区设置').tap()
        self.assert_active(page, 'settings')
        expect(settings.locator('.ptr-overview')).to_contain_text('1 条启用')
        expect(settings.locator('[data-ptr-status]')).to_be_hidden()
        self.assertEqual(page.evaluate('window.__ptrDocument'), 'original')

    def test_failed_load_keeps_list_visible_and_can_retry(self):
        page = self.new_page()
        self.login(page)
        page.goto(self.live_server_url + path('settings'))
        settings = self.panel(page, 'settings')
        edit = settings.get_by_role('link', name='编辑专区设置')
        expect(edit).to_be_visible()
        retained = settings.locator('.ptr-config')
        pending = []
        route_pattern = '**/dashboard/ptr-spotlight/settings/?settings=1'
        page.route(route_pattern, lambda route: pending.append(route))
        with page.expect_request(route_pattern):
            edit.click()
        expect(settings.locator('[data-ptr-content]')).to_have_attribute('data-ptr-loading', 'true')
        expect(retained).to_be_visible()
        expect(settings.locator('[data-ptr-skeleton]')).to_be_hidden()
        pending[0].fulfill(status=503, json={'message': '暂时无法载入'})
        expect(settings.locator('[data-ptr-status]')).to_have_attribute('data-ptr-tone', 'error')
        expect(retained).to_be_visible()
        expect(settings.get_by_role('link', name='返回列表')).to_be_visible()
        page.unroute(route_pattern)
        settings.get_by_role('button', name='重新加载').click()
        expect(settings.locator('[data-ptr-form]')).to_be_visible()
        expect(settings.locator('[data-ptr-status]')).to_be_hidden()

    def tool_form(self, page):
        # Some layouts edit inline, others in a document-level dialog.
        scope = self.panel(page, 'tools').locator('form:visible').or_(page.get_by_role('dialog').locator('form:visible'))
        return scope.filter(has=page.locator('[name="title"]'))

    def open_tool(self, page, title):
        panel = self.panel(page, 'tools')
        named = action(panel, re.escape(title))
        if named.count():
            named.click()
        else:
            row = panel.get_by_role('row').or_(panel.get_by_role('listitem')).filter(has_text=title)
            action(row, '编辑|修改').click()
        expect(self.tool_form(page).locator('[name="title"]')).to_have_value(title)

    def test_tool_lifecycle_visible_on_anonymous_home(self):
        page, reader = self.new_page(), self.new_page()
        self.login(page)
        page.goto(self.live_server_url + path('tools'))
        self.assert_active(page, 'tools')
        panel, form = self.panel(page, 'tools'), self.tool_form(page)
        title, edited = '浏览器验收工具 A', '浏览器验收工具 B'
        url, new_url = '/portal/news/?ptr=before', '/portal/news/?ptr=after'

        def home():
            response = reader.goto(self.live_server_url + '/')
            self.assertEqual(response.status, 200)
            spotlight = reader.locator('#home-ptr-spotlight')
            expect(spotlight).to_be_visible()
            return spotlight

        def save(expected):
            # Hiding does not change the row title. Wait for the actual write,
            # not the already-visible title, before refreshing as a reader.
            with page.expect_response(lambda res: res.request.method == 'POST' and
                                      urlsplit(res.url).netloc == urlsplit(self.live_server_url).netloc) as write:
                form.get_by_role('button', name=re.compile('保存')).click()
            self.assertLess(write.value.status, 400)
            expect(panel.get_by_text(expected, exact=True)).to_be_visible()

        action(panel, r'(添加|新增|新建).*工具').click()
        form.locator('[name="title"]').fill(title)
        form.locator('[name="url"]').fill(url)
        form.locator('[name="enabled"]').check()
        save(title)
        expect(home().get_by_role('link', name=title)).to_have_attribute('href', url)

        self.open_tool(page, title)
        form.locator('[name="title"]').fill(edited)
        form.locator('[name="url"]').fill(new_url)
        save(edited)
        spotlight = home()
        expect(spotlight.get_by_role('link', name=edited)).to_have_attribute('href', new_url)
        expect(spotlight.get_by_role('link', name=title)).to_have_count(0)

        self.open_tool(page, edited)
        form.locator('[name="enabled"]').uncheck()
        save(edited)
        expect(home().get_by_role('link', name=edited)).to_have_count(0)
        page.reload()
        self.open_tool(page, edited)
        expect(form.locator('[name="enabled"]')).not_to_be_checked()
        page.on('dialog', lambda dialog: dialog.accept())
        action(form, '删除').click()
        confirm = action(page.get_by_role('dialog').or_(panel), r'确认删除|确定删除')
        if confirm.count():
            confirm.click()
        expect(panel.get_by_text(edited, exact=True)).to_have_count(0)
        page.reload()
        expect(action(panel, r'(添加|新增|新建).*工具')).to_be_visible()
        expect(panel.get_by_text(edited, exact=True)).to_have_count(0)
        expect(home().get_by_role('link', name=edited)).to_have_count(0)

    def test_leave_invalid_unsaved_tool_without_publishing(self):
        page = self.new_page()
        self.login(page)
        self.entry(page, 'news').click()
        self.entry(page, 'tools').click()
        panel, form = self.panel(page, 'tools'), self.tool_form(page)
        action(panel, r'(添加|新增|新建).*工具').click()
        draft = '不可发布的草稿'
        form.locator('[name="title"]').fill(draft)
        form.locator('[name="url"]').fill('http://example.invalid/not-https')
        form.get_by_role('button', name=re.compile('保存')).click()
        # The normal URL help text also mentions HTTPS; it is not an error.
        error = page.get_by_role('dialog').or_(panel).get_by_text(re.compile(r'请输入站内绝对路径|未保存|链接无效|链接不合法'))
        expect(error.first).to_be_visible()
        expect(form.locator('[name="title"]')).to_have_value(draft)
        page.on('dialog', lambda dialog: dialog.accept())
        # Browser history is reachable even when a modal blocks the sidebar.
        page.go_back()
        self.assert_active(page, 'news')
        expect(form).to_be_hidden()
        expect(page.get_by_role('dialog')).to_have_count(0)
        reader = self.new_page()
        reader.goto(self.live_server_url + '/')
        expect(reader.locator('#home-ptr-spotlight')).to_be_visible()
        expect(reader.locator('#home-ptr-spotlight').get_by_role('link', name=draft)).to_have_count(0)

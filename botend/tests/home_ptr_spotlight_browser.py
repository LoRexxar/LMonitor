"""Offline: python manage.py test botend.tests.home_ptr_spotlight_browser --settings=LMonitor.settings_test_sqlite"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase
from playwright.sync_api import expect, sync_playwright


from botend.models import PtrSpotlightItem, PtrSpotlightSettings


class HomePtrSpotlightTests(TestCase):
    def test_spotlight_is_independent_and_survives_snapshot_failures(self):
        def homepage():
            return self.client.get('/').content.decode()

        target = '/portal/news/?source=wowhead'
        settings = PtrSpotlightSettings.objects.get(pk=1)
        settings.title, settings.news_heading, settings.tools_heading = '编辑推荐', '编辑快讯', '实用入口'
        settings.save()
        primary, hidden, secondary, *other = PtrSpotlightItem.objects.filter(kind='tool').order_by('position')
        PtrSpotlightItem.objects.filter(pk__in=[tool.pk for tool in other]).update(enabled=False)
        primary.title, primary.description, primary.url, primary.icon = '新入口', '编辑说明', target, 'link'
        primary.save()
        secondary.title, secondary.description = '另一个入口', ''
        secondary.save()
        hidden.enabled = False
        hidden.save()
        html = homepage()
        target_time = datetime(2027, 1, 20, 23, tzinfo=timezone.utc)
        settings.countdown_target = target_time
        settings.countdown_label = '距离团本测试'
        settings.countdown_done_text = '测试已开启 <排队>'
        settings.save()
        countdown_html = homepage()
        settings.countdown_target = None
        manual = PtrSpotlightItem.objects.create(kind='news', title='编辑通知', description='版本 <提示>',
                                                 url='/portal/news/?source=icy_veins')
        with TemporaryDirectory() as root, self.settings(NEWS_SNAPSHOT_ROOT=root):
            pending_auto = self.client.get('/portal/api/home/ptr-news/')
        settings.title = '本周精选'
        settings.save()
        PtrSpotlightItem.objects.filter(kind='tool', enabled=True).delete()
        empty = homepage()
        settings.enabled = False
        settings.save()
        disabled = homepage()
        settings.delete()
        missing = homepage()
        static = Path(__file__).resolve().parents[2] / 'static'
        rows = [dict(id=i, title='Original', title_cn=f'PTR <更新> {i}', source='wowhead',
                     href=f'/portal/article/{i}/', publish_time='2026-12-04 23:45:00') for i in range(1, 9)]
        rows[1].update(source='exwind', href='', url='https://unused.test/')
        rows[3]['href'] = 'javascript:alert(1)'
        rows[4]['href'] = 'https://example.test/source'
        rows[2]['title_cn'] = 'VeryLongTitle' * 20
        payload = {'status': 'success', 'data': rows, 'snapshot': {'state': 'ready'}}
        requests = []
        http_status = 200

        def handle(route):
            url = urlsplit(route.request.url)
            if url.hostname != 'home.test':
                return route.abort()
            if url.path == '/':
                return route.fulfill(content_type='text/html', body=html)
            if url.path.startswith('/static/') and url.path.endswith(('.js', '.css', '.svg')):
                return route.fulfill(path=static / url.path.removeprefix('/static/'))
            if url.path == '/portal/api/home/ptr-news/':
                requests.append((route.request.method, url.query))
                return route.fulfill(status=http_status, json=payload)
            if url.path == '/portal/news/':
                return route.fulfill(content_type='text/html', body='<h1>新闻</h1>')
            if url.path.startswith('/portal/api/'):
                return route.fulfill(json={'status': 'success', 'data': []})
            return route.abort()

        with sync_playwright() as pw, pw.chromium.launch() as browser:
            page = browser.new_page(viewport={'width': 1200, 'height': 800})
            page.route('**/*', handle)
            page.goto('http://home.test/')
            panel = page.locator('#portal-topbar + #home-ptr-spotlight:has(+ #section-news)')
            items = panel.get_by_role('listitem')
            countdown = panel.locator('#home-ptr-countdown')
            expect(countdown).to_have_count(0)
            expect(items).to_have_count(6)
            expect(panel.locator('.home-ptr-header')).to_have_css('border-bottom-width', '1px')
            self.assertEqual(panel.evaluate("el => getComputedStyle(el, '::before').height"), '3px')
            page.locator('html').evaluate("el => el.classList.remove('portal-theme-dark')")
            expect(panel).to_have_css('background-color', 'rgba(250, 251, 252, 0.97)')
            page.locator('html').evaluate("el => el.classList.add('portal-theme-dark')")
            expect(panel).to_have_css('background-color', 'rgba(36, 41, 50, 0.97)')
            page.locator('html').evaluate("el => el.classList.remove('portal-theme-dark')")
            expect(items.first.get_by_role('link')).to_have_attribute('href', '/portal/article/1/')
            expect(items.first).to_contain_text('PTR <更新> 1')
            expect(items.first.locator('time')).to_contain_text('12-04 23:45')
            expect(items.first.locator('.home-ptr-source')).to_have_text('Wowhead')
            expect(items.nth(1).get_by_role('link')).to_have_count(0)
            expect(items.nth(3).get_by_role('link')).to_have_count(0)
            expect(items.nth(4).get_by_role('link')).to_have_attribute('href', 'https://example.test/source')
            nav = panel.get_by_role('navigation')
            expect(panel).to_have_accessible_name('编辑推荐')
            expect(panel.get_by_role('heading', name='编辑快讯')).to_be_visible()
            expect(nav).to_have_accessible_name('实用入口')
            expect(nav.get_by_role('link').first).to_have_accessible_name('新入口 编辑说明')
            expect(nav.get_by_role('link').nth(1)).to_have_accessible_name('另一个入口')
            expect(nav.get_by_role('link').first.locator('use')).to_have_attribute('href', '/static/portal/icons/icons.svg#icon-external')
            news_panel = panel.locator('.home-ptr-panel--news')
            self.assertGreater(nav.bounding_box()['x'], items.first.bounding_box()['x'])
            self.assertAlmostEqual(nav.bounding_box()['height'], news_panel.bounding_box()['height'], delta=1)
            page.set_viewport_size({'width': 320, 'height': 700})
            self.assertGreater(nav.bounding_box()['y'], items.last.bounding_box()['y'])
            self.assertTrue(panel.evaluate('el => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= innerWidth'))
            self.assertEqual(page.evaluate('document.documentElement.scrollWidth'), 320)
            page.get_by_role('checkbox', name='测试服', exact=True).uncheck()
            page.get_by_role('button', name='今天', exact=True).click()
            expect(items).to_have_count(6)
            self.assertEqual(requests, [('GET', '')])
            for state, data, http_status, note in [
                ('stale', rows, 200, '上次'), ('ready', [], 200, '暂无'),
                ('pending', [], 202, '准备'), ('error', [], 200, '无法'), ('ready', [], 503, '无法'),
            ]:
                with self.subTest(state=state, http_status=http_status):
                    payload.update(data=data, snapshot={'state': state})
                    page.reload()
                    expect(panel.locator('#home-ptr-status')).to_contain_text(note)
                    expect(items).to_have_count(min(len(data), 6))
                    expect(nav.get_by_role('link')).to_have_count(2)
            http_status, payload = pending_auto.status_code, pending_auto.json()
            page.reload()
            expect(items).to_have_count(1)
            expect(panel.locator('#home-ptr-status')).to_contain_text('准备')
            expect(items.first.locator('.home-ptr-news-desc')).to_have_text('版本 <提示>')
            items.get_by_role('link', name=manual.title).click()
            expect(page).to_have_url('http://home.test' + manual.url)
            page.go_back()
            link = nav.get_by_role('link', name='新入口', exact=False)
            link.focus()
            expect(link).to_be_focused()
            link.click()
            expect(page).to_have_url('http://home.test' + target)

            html = empty
            page.goto('http://home.test/')
            expect(panel).to_have_accessible_name('本周精选')
            expect(nav).to_have_count(0)
            self.assertAlmostEqual(news_panel.bounding_box()['width'], panel.locator('.home-ptr-grid').evaluate(
                "el => el.clientWidth - parseFloat(getComputedStyle(el).paddingLeft)"
                " - parseFloat(getComputedStyle(el).paddingRight)"
            ), delta=1)
            for html in (disabled, missing):
                before = len(requests)
                page.reload()
                expect(panel).to_have_count(0)
                self.assertEqual(len(requests), before)

            html = countdown_html
            snapshot_time = target_time - timedelta(days=12, hours=5, minutes=23, seconds=8)
            page = browser.new_page(viewport={'width': 1200, 'height': 800}, timezone_id='America/Los_Angeles')
            page_errors = []
            page.on('pageerror', lambda error: page_errors.append(str(error)))
            page.route('**/*', handle)
            page.clock.install(time=snapshot_time - timedelta(seconds=1))
            page.clock.pause_at(snapshot_time)
            page.goto('http://home.test/')
            panel = page.locator('#home-ptr-spotlight')
            countdown = panel.locator('#home-ptr-countdown')
            timer = countdown.get_by_role('timer', name='距离团本测试')
            values = timer.locator('strong')
            expect(countdown).to_have_attribute('data-ptr-countdown-target', '2027-01-21T07:00:00+08:00')
            expect(countdown).to_have_attribute('data-state', 'active')
            expect(values).to_have_text(['12', '05', '23', '08'])
            self.assertGreater(countdown.bounding_box()['x'], panel.get_by_role('heading', level=2).bounding_box()['x'])
            page.clock.fast_forward(1000)
            expect(values.last).to_have_text('07')
            page.set_viewport_size({'width': 320, 'height': 700})
            for theme in ('light', 'dark'):
                with self.subTest(countdown_theme=theme):
                    page.locator('html').evaluate("(el, dark) => el.classList.toggle('portal-theme-dark', dark)", theme == 'dark')
                    expect(timer).to_be_visible()
                    self.assertTrue(panel.evaluate('el => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= innerWidth'))
                    self.assertTrue(countdown.evaluate('el => el.scrollWidth <= el.clientWidth'))

            page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true}))")
            page.clock.fast_forward(1000)
            expect(values.last).to_have_text('07')
            page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))")
            expect(values.last).to_have_text('06')
            page.clock.set_system_time(target_time - timedelta(seconds=1))
            page.clock.fast_forward(1000)
            expect(countdown).to_have_attribute('data-state', 'ended')
            expect(timer).to_have_text('测试已开启 <排队>')
            expect(values).to_have_count(0)
            page.clock.fast_forward(3000)
            expect(timer).to_have_text('测试已开启 <排队>')
            page.reload()
            expect(countdown).to_have_attribute('data-state', 'ended')
            self.assertEqual(page_errors, [])

            no_js = browser.new_page(java_script_enabled=False)
            no_js.route('**/*', handle)
            no_js.goto('http://home.test/')
            fallback = no_js.locator('#home-ptr-countdown time')
            expect(fallback).to_have_attribute('datetime', '2027-01-21T07:00:00+08:00')
            expect(fallback).to_have_text('2027-01-21 07:00（北京时间）')

    def test_development_notes_and_schedule_in_both_themes_and_viewports(self):
        html = self.client.get('/').content.decode()
        archive = self.client.get('/portal/news/').content.decode()
        static = Path(__file__).resolve().parents[2] / 'static'
        notes = [
            dict(id=1, title='官方开发说明', is_today=True, kind='bluepost', source_label='暴雪蓝贴',
                 tag='开发笔记', href='/portal/article/1/', publish_time='2026-12-09 10:00:00'),
        ]
        notes += [dict(notes[0], id=i, title=f'历史笔记 {i}', is_today=False) for i in range(2, 9)]
        notes[1].update(is_today=True, is_new=False)
        notes[2].update(is_today=False, is_new=True)
        reports = [dict(id=2, is_new=True, title='职业技能变更', kind='skill_diff', tag='版本挖掘', labels=[['class', '职业']],
                        build_label='PTR 12.2.0.71269', href='/portal/wow-skill-diff/2/',
                        publish_time='2026-12-08 17:00:00')]
        events = [dict(title='艾泽巨兽' if i == 0 else f'首领测试 {i}', difficulty_label='史诗',
                       date_label='12-11 周五' if i < 5 else '12-12 周六',
                       time_label=f'{i+3:02}:00', start_at=f'2026-12-11T{i+3:02}:00:00+08:00',
                       status='live' if i == 0 else 'upcoming', status_label='进行中' if i == 0 else '即将开始',
                       source_url='/portal/article/53081/') for i in range(11)]
        payload = {'status': 'success', 'data': [], 'snapshot': {'state': 'ready'},
                   'dev_notes': notes, 'reports': reports, 'schedule': events}
        versions = []

        def handle(route):
            url = urlsplit(route.request.url)
            if url.hostname != 'home.test':
                return route.abort()
            if url.path == '/':
                return route.fulfill(content_type='text/html', body=html)
            if url.path.startswith('/static/') and url.path.endswith(('.js', '.css', '.svg')):
                return route.fulfill(path=static / url.path.removeprefix('/static/'))
            if url.path == '/portal/api/home/ptr-news/':
                return route.fulfill(json=payload)
            if url.path == '/portal/news/':
                return route.fulfill(content_type='text/html', body=archive)
            if url.path == '/portal/api/news/':
                versions.append(parse_qs(url.query).get('version', []))
                return route.fulfill(json={'status': 'success', 'data': [], 'sources': [], 'meta': {'total': 0}})
            if url.path.startswith('/portal/api/'):
                return route.fulfill(json={'status': 'success', 'data': []})
            return route.abort()

        with sync_playwright() as pw, pw.chromium.launch(channel='msedge') as browser:
            for width, height in ((1280, 800), (320, 700)):
                for theme in ('light', 'dark'):
                    with self.subTest(width=width, theme=theme):
                        page = browser.new_page(viewport={'width': width, 'height': height}, color_scheme=theme)
                        errors = []
                        page.on('pageerror', lambda error: errors.append(str(error)))
                        page.route('**/*', handle)
                        page.goto('http://home.test/')
                        panel = page.locator('#home-ptr-spotlight')
                        section = panel.locator('#home-ptr-schedule')
                        preview = section.locator('#home-ptr-schedule-preview > li')
                        more = section.locator('#home-ptr-schedule-more')
                        dev = panel.locator('#home-ptr-devnotes > li')
                        expect(dev).to_have_count(6)
                        expect(dev.nth(0).get_by_role('link')).to_have_attribute('href', '/portal/article/1/')
                        expect(panel.locator('#home-ptr-reports .wow-report-label')).to_have_text('职业')
                        expect(panel.locator('#home-ptr-reports a')).to_have_attribute('href', '/portal/wow-skill-diff/2/')
                        expect(dev.nth(0).locator('.home-ptr-new-badge')).to_have_text('新！')
                        expect(dev.nth(1).locator('.home-ptr-new-badge')).to_have_count(0)
                        expect(dev.nth(2).locator('.home-ptr-new-badge')).to_have_text('新！')
                        expect(panel.locator('#home-ptr-reports .home-ptr-new-badge')).to_have_attribute(
                            'aria-label', '近3天新发布')
                        expect(panel.locator('.home-ptr-new-badge')).to_have_count(3)
                        expect(preview).to_have_count(3)
                        expect(more).to_be_hidden()
                        expect(section).to_contain_text('UTC+8')
                        expect(section).to_contain_text('进行中 1 · 近期共 11 场')
                        expect(section.get_by_role('link', name='时间表原文')).to_have_attribute('href', '/portal/article/53081/')
                        expect(preview.first.locator('time')).to_have_attribute('datetime', '2026-12-11T03:00:00+08:00')
                        panels = panel.locator('.home-ptr-grid > .home-ptr-panel:not(.home-ptr-panel--wide)')
                        boxes = [p.bounding_box() for p in panels.all()]
                        self.assertEqual(len(boxes), 3)
                        if width == 1280:
                            self.assertTrue(boxes[0]['x'] < boxes[1]['x'] < boxes[2]['x'])
                            self.assertAlmostEqual(boxes[0]['height'], boxes[2]['height'], delta=1)
                            self.assertLessEqual(section.bounding_box()['height'], 96)
                        else:
                            self.assertTrue(boxes[0]['y'] < boxes[1]['y'] < boxes[2]['y'])
                        toggle = section.get_by_role('button', name='展开全部 (11)')
                        toggle.click()
                        expect(more.locator('li')).to_have_count(8)
                        expect(more).to_be_visible()
                        self.assertLessEqual(more.bounding_box()['height'], 204)
                        section.get_by_role('button', name='收起').click()
                        expect(more).to_be_hidden()
                        self.assertTrue(panel.evaluate('el => el.scrollWidth <= el.clientWidth'))
                        self.assertEqual(page.evaluate('document.documentElement.scrollWidth'), width)
                        if width == 1280 and theme == 'light':
                            link = panel.get_by_role('link', name='查看所有测试服新闻')
                            expect(link).to_have_attribute('href', '/portal/news/?version=test')
                            link.click()
                            expect(page.locator('.portal-news-result-title')).to_have_text('测试服新闻')
                            expect(page.locator('#news-result-meta')).to_contain_text('版本：测试服')
                            self.assertEqual(versions[-1], ['test'])
                            page.locator('#news-clear-btn').click()
                            expect(page.locator('.portal-news-result-title')).to_have_text('全部资讯')
                            expect(page.locator('#news-result-meta')).not_to_contain_text('版本：测试服')
                            self.assertEqual(versions[-1], [])
                            page.goto('http://home.test/')
                        payload['schedule'] = []
                        try:
                            page.reload()
                            expect(panel.locator('#home-ptr-devnotes > li')).to_have_count(6)
                            expect(section).to_be_hidden()
                            self.assertIsNone(section.bounding_box())
                        finally:
                            payload['schedule'] = events
                        self.assertEqual(errors, [])
                        page.close()

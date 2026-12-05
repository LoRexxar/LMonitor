"""Run offline: python -m unittest botend.tests.home_news_versions_browser"""
import os
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import django
from django.template.loader import render_to_string
from playwright.sync_api import expect, sync_playwright


class HomeNewsVersionsTests(unittest.TestCase):
    def test_filters_follow_articles_across_refresh(self):
        os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'LMonitor.settings_test_sqlite')
        django.setup()
        html = render_to_string('portal/index.html')
        static = Path(__file__).resolve().parents[2] / 'static'
        keys = ['blueposts', 'blizzard_cn', 'exwind', 'nga_preview', 'wowhead', 'icy_veins']
        versions = {'test': '测试服', 'retail': '正式服', 'forever': '无限服', 'other': '其他'}
        requests = []

        def handle(route):
            url = urlsplit(route.request.url)
            if url.path == '/':
                return route.fulfill(content_type='text/html', body=html)
            if url.path.startswith('/static/') and url.path.endswith(('/main.js', 'home-news.css', 'bluepost-channel.css')):
                return route.fulfill(path=static / url.path.removeprefix('/static/'))
            if url.path.startswith('/portal/api/'):
                requests.append((route.request.method, url))
                query = parse_qs(url.query)
                data = []
                if 'start_date' in query:
                    source = query.get('source', [url.path.split('/')[3]])[0]
                    source = {'blueposts': 'blizzard_tracker', 'icy-veins': 'icy_veins'}.get(source, source)
                    data = [dict(id=i, title=f'{source} 消息 {i}', source=source,
                                 home_news_version=v, game_version='retail', game_version_label='正式服',
                                 forum_category={'name': '论坛板块'}) for i, v in enumerate(versions, 1)]
                elif 'daily-report' in url.path:
                    data = {'url': '/report/', 'title': '独立日报'}
                return route.fulfill(json={'status': 'success', 'data': data})
            return route.abort()

        with sync_playwright() as pw, pw.chromium.launch() as browser:
            page = browser.new_page(viewport={'width': 360, 'height': 800})
            page.route('**/*', handle)
            page.goto('http://home.test/')
            rows = page.locator('.home-news-row')
            expect(rows).to_have_count(24)
            for version, label in versions.items():
                box = page.get_by_role('checkbox', name=label, exact=True)
                expect(box).to_be_checked()
                expect(rows.locator(f'[data-game-version="{version}"]')).to_have_text([f'[{label}]'] * 6)
            expect(rows.locator('.bluepost-channel-badge')).to_have_count(24)
            expect(page.locator('#blueposts-list [data-game-version="test"]')).to_have_attribute('title', '论坛板块')
            strip = page.locator('#portal-today-strip-items')
            expect(strip).to_contain_text('blizzard_tracker 消息 1')
            before = len(requests)
            test = page.get_by_role('checkbox', name='测试服')
            test.focus()
            test.press('Space')
            expect(test).not_to_be_checked()
            expect(rows).to_have_count(18)
            expect(strip).not_to_contain_text('消息 1')
            expect(strip).to_contain_text('blizzard_tracker 消息 2')
            expect(page.locator('#news-count-wowhead')).to_have_text('匹配 3 / 4 条')
            search = page.locator('#portal-search')
            search.fill('icy veins')
            expect(rows).to_have_count(3)
            expect(page.locator('#portal-search-meta')).to_have_text('过滤结果：3/24')
            expect(page.locator('#news-jump-icy_veins')).to_be_visible()
            expect(page.locator('#news-jump-wowhead')).to_be_hidden()
            search.fill('不匹配')
            expect(page.locator('#home-news-empty')).to_contain_text('未找到')
            search.fill('')
            self.assertEqual(len(requests), before, 'local filtering must not fetch or write settings')
            page.reload()
            expect(rows).to_have_count(18)
            expect(test).not_to_be_checked()
            for label in ['正式服', '无限服', '其他']:
                page.get_by_role('checkbox', name=label).uncheck()
            page.reload()
            expect(page.locator('#home-news-empty')).to_contain_text('请至少选择')
            expect(rows).to_have_count(0)
            page.get_by_role('button', name='今天', exact=True).click()
            expect(page.locator('#home-news-empty')).to_contain_text('请至少选择')
            expect(page.locator('#featured-news-card')).to_contain_text('独立日报')
            for key in keys:
                expect(page.locator(f'#news-jump-{key}')).to_be_hidden()
            test.check()
            expect(rows).to_have_count(6)
            self.assertTrue(all(method == 'GET' for method, _ in requests))

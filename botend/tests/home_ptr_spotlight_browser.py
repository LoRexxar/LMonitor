"""Offline browser regression: python -m unittest botend.tests.home_ptr_spotlight_browser"""
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

import django
from django.template.loader import render_to_string
from playwright.sync_api import expect, sync_playwright


class HomePtrSpotlightTests(unittest.TestCase):
    def test_spotlight_is_independent_and_survives_snapshot_failures(self):
        os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'LMonitor.settings_test_sqlite')
        django.setup()
        html = render_to_string('portal/index.html')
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
            if url.path == '/':
                return route.fulfill(content_type='text/html', body=html)
            if url.path.startswith('/static/') and url.path.endswith(('.js', '.css', '.svg')):
                return route.fulfill(path=static / url.path.removeprefix('/static/'))
            if url.path == '/portal/api/home/ptr-news/':
                requests.append((route.request.method, url.query))
                return route.fulfill(status=http_status, json=payload)
            if url.path.startswith('/portal/api/'):
                return route.fulfill(json={'status': 'success', 'data': []})
            return route.abort()

        with sync_playwright() as pw, pw.chromium.launch() as browser:
            page = browser.new_page(viewport={'width': 1200, 'height': 800})
            page.route('**/*', handle)
            page.goto('http://home.test/')
            panel = page.locator('#portal-topbar + #home-ptr-spotlight:has(+ #section-news)')
            items = panel.get_by_role('listitem')
            expect(items).to_have_count(6)
            panel_color = lambda: panel.evaluate('node => getComputedStyle(node).backgroundColor')
            # Both themes distinguish the panel from neutral homepage cards.
            page.locator('html').evaluate("el => el.classList.remove('portal-theme-dark')")
            self.assertEqual(panel_color(), 'rgb(255, 241, 242)')
            page.locator('html').evaluate("el => el.classList.add('portal-theme-dark')")
            self.assertEqual(panel_color(), 'rgb(54, 35, 42)')
            page.locator('html').evaluate("el => el.classList.remove('portal-theme-dark')")
            expect(items.first.get_by_role('link')).to_have_attribute('href', '/portal/article/1/')
            expect(items.first).to_contain_text('PTR <更新> 1')
            expect(items.first.locator('time')).to_contain_text('12-04 23:45')
            expect(items.nth(1).get_by_role('link')).to_have_count(0)
            expect(items.nth(3).get_by_role('link')).to_have_count(0)
            expect(items.nth(4).get_by_role('link')).to_have_attribute('href', 'https://example.test/source')
            nav = panel.get_by_role('navigation')
            self.assertEqual(set(nav.locator('a').evaluate_all('(links) => links.map(a => a.getAttribute("href"))')), {
                '/portal/adventure-journal/?tier=-122', '/portal/gear-builder/?branch=ptr', '/portal/talents/?version=ptr'})
            self.assertGreater(nav.bounding_box()['x'], items.first.bounding_box()['x'])
            page.set_viewport_size({'width': 320, 'height': 700})
            self.assertGreater(nav.bounding_box()['y'], items.last.bounding_box()['y'])
            self.assertTrue(panel.evaluate('el => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= innerWidth'))
            page.get_by_role('checkbox', name='测试服', exact=True).uncheck()
            page.get_by_role('button', name='今天', exact=True).click()
            expect(items).to_have_count(6)
            self.assertEqual(requests, [('GET', '')])
            for state, data, http_status, note in [
                ('stale', rows, 200, '上次'), ('ready', [], 200, '暂无'),
                ('pending', [], 200, '准备'), ('error', [], 200, '无法'), ('ready', [], 503, '无法'),
            ]:
                with self.subTest(state=state, http_status=http_status):
                    payload.update(data=data, snapshot={'state': state})
                    page.reload()
                    expect(panel.get_by_role('status')).to_contain_text(note)
                    expect(items).to_have_count(min(len(data), 6))
                    expect(nav.get_by_role('link')).to_have_count(3)

"""门户公开 API 浏览器同源防枚举保护与 SimC 资料页缓存/单飞回归测试。"""

import threading
import time
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings


@override_settings(ALLOWED_HOSTS=['wowdaily.cn', 'testserver'])
class PortalBrowserOriginGuardTests(TestCase):
    def test_blocks_direct_script_and_cross_site_portal_api_requests(self):
        # 1. 无 Origin/Referer 的脚本直连枚举 -> 403
        resp = self.client.get('/portal/api/navigation/', HTTP_HOST='wowdaily.cn')
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()['status'], 'error')

        # 2. 跨站 Origin -> 403
        resp = self.client.get(
            '/portal/api/navigation/',
            HTTP_HOST='wowdaily.cn',
            HTTP_ORIGIN='https://evil.example',
        )
        self.assertEqual(resp.status_code, 403)

        # 3. 跨站 Referer -> 403
        resp = self.client.get(
            '/portal/api/navigation/',
            HTTP_HOST='wowdaily.cn',
            HTTP_REFERER='https://evil.example/scrape',
        )
        self.assertEqual(resp.status_code, 403)

        # 4. 浏览器地址栏直接导航枚举 (Sec-Fetch-Site: none / Sec-Fetch-Mode: navigate) -> 403
        resp = self.client.get(
            '/portal/api/navigation/',
            HTTP_HOST='wowdaily.cn',
            HTTP_REFERER='https://wowdaily.cn/',
            HTTP_SEC_FETCH_SITE='none',
            HTTP_SEC_FETCH_MODE='navigate',
        )
        self.assertEqual(resp.status_code, 403)

        # 5. 即使同源 Referer，顶层直接 navigate API -> 403
        resp = self.client.get(
            '/portal/api/navigation/',
            HTTP_HOST='wowdaily.cn',
            HTTP_REFERER='https://wowdaily.cn/',
            HTTP_SEC_FETCH_SITE='same-origin',
            HTTP_SEC_FETCH_MODE='navigate',
        )
        self.assertEqual(resp.status_code, 403)

        # 6. SimC 资料页 AJAX workspace 接口同样拒绝外部脚本直连 -> 403
        resp = self.client.get(
            '/portal/simc-reference/',
            HTTP_HOST='wowdaily.cn',
            HTTP_X_SIMC_REFERENCE='workspace',
        )
        self.assertEqual(resp.status_code, 403)

    def test_allows_same_origin_browser_fetch_and_robots_txt(self):
        resp = self.client.get(
            '/portal/api/navigation/',
            HTTP_HOST='wowdaily.cn',
            HTTP_REFERER='https://wowdaily.cn/portal/news/',
            HTTP_SEC_FETCH_SITE='same-origin',
            HTTP_SEC_FETCH_MODE='cors',
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['status'], 'success')

        robots = self.client.get('/robots.txt', HTTP_HOST='wowdaily.cn')
        self.assertEqual(robots.status_code, 200)
        body = robots.content.decode('utf-8')
        self.assertIn('Disallow: /portal/simc-reference/', body)
        self.assertIn('Disallow: /portal/api/', body)


@override_settings(ALLOWED_HOSTS=['wowdaily.cn', 'testserver'])
class SimcReferenceCacheAndSingleflightTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_caches_workspace_and_deduplicates_concurrent_requests(self):
        calls = 0
        calls_lock = threading.Lock()
        entered = threading.Event()
        release = threading.Event()

        def fake_context(params, *, timings=None):
            nonlocal calls
            with calls_lock:
                calls += 1
            entered.set()
            release.wait(timeout=2.0)
            return {
                'combat_slots': 0,
                'average_level': None,
                'use_ptr': False,
                'active_section': 'reference-talents',
                'section_urls': {
                    'reference_talents': '?spec=warrior_arms&view=reference-talents',
                    'reference_equipment': '?spec=warrior_arms&view=reference-equipment',
                    'reference_apl': '?spec=warrior_arms&view=reference-apl',
                },
                'canonical_query': 'spec=warrior_arms&view=reference-talents',
                'spec_groups': [],
                'selected_spec': {
                    'key': 'warrior_arms', 'label': '战士 · 武器', 'icon': '',
                    'profiles': [], 'talents': [], 'apls': [], 'has_data': False,
                },
                'heroes': {'options': [], 'ids': set(), 'label': '', 'apl_id': None, 'apl_value': ''},
                'profile': None, 'talent': None, 'apl': None, 'player_detail': {},
                'equipment_code': '', 'talent_code': '', 'talent_version': '',
                'talent_display': {'trees': []}, 'equipment_rows': [],
                'apl_display': {'groups': [], 'unsupported': [], 'count': 0},
                'apl_missing': False, 'apl_is_default': False,
                'attribute_overrides': [], 'simulation_results': [],
                'scene_switches': [], 'scene_target': '', 'manual_choice': False,
                'scene_restore': '?', 'scene_auto': '?',
                'recommendation': None, 'source_detail': '', 'scene_filtered': False,
            }

        results = []

        def worker(extra_query=''):
            r = self.client.get(
                f'/portal/simc-reference/?spec=warrior_arms&view=reference-talents{extra_query}',
                HTTP_HOST='wowdaily.cn',
                HTTP_REFERER='https://wowdaily.cn/portal/simc-reference/',
                HTTP_SEC_FETCH_SITE='same-origin',
                HTTP_SEC_FETCH_MODE='cors',
                HTTP_X_SIMC_REFERENCE='workspace',
            )
            results.append((r.status_code, r.json()))

        with patch('botend.portal.simc_reference.reference_context', side_effect=fake_context):
            t1 = threading.Thread(target=worker)
            t2 = threading.Thread(target=worker, args=('&utm_bust=9999',))
            t1.start()
            self.assertTrue(entered.wait(timeout=2.0))
            t2.start()
            time.sleep(0.05)
            release.set()
            t1.join(timeout=3.0)
            t2.join(timeout=3.0)

            # 两次并发 + 一次追加无关参数请求应全部命中同一份缓存，只计算 1 次
            r3 = self.client.get(
                '/portal/simc-reference/?spec=warrior_arms&view=reference-talents&noise=abc',
                HTTP_HOST='wowdaily.cn',
            )

        self.assertEqual(calls, 1)
        self.assertEqual(len(results), 2)
        for status, data in results:
            self.assertEqual(status, 200)
            self.assertEqual(data['section'], 'reference-talents')
        self.assertEqual(r3.status_code, 200)
        self.assertIn('战士 · 武器', r3.content.decode('utf-8'))

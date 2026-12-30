"""离线验证检查器本身，不访问业务库或外部网站。"""
import io
import json
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from site_verify import reporting
from site_verify.core import Failure, SiteHttpClient, Status, Suite, WarningResult
from site_verify.run import main
from site_verify.suites import s02_talents as talents, s03_simc as simc
from site_verify.suites import s01_portal_content as portal, s04_gear_builder as gear, s05_specs_mplus as specs_mplus


def fixture(spec, apex=None):
    truth = talents.ANCHORS['Warrior'][spec]
    skills = [{'display_name': name, 'talent_id': i + 1}
              for i, name in enumerate(truth['required_spells'] + ['普通'] * 22)]
    skills.append(dict(display_name=apex or truth['apex_name'], talent_id=25, is_apex_talent=True))
    return dict(hero_subtrees=[{}, {}], render_model={'trees': [
        dict(tree_type='class', nodes=[{'display_name': '职业技能'}] * 20),
        dict(tree_type='spec', nodes=skills)]})


class SemanticTests(unittest.TestCase):
    def test_oracles(self):
        self.assertEqual(talents.ANCHORS['Druid']['Guardian']['required_spells'], ['重殴', '乌索克之怒'])
        self.assertEqual(len(talents.ANCHORS), 13)
        self.assertEqual(sum(map(len, talents.ANCHORS.values())), 40)
        for specs in talents.ANCHORS.values():
            seen = set()
            for item in specs.values():
                names = set(item['required_spells'])
                self.assertTrue(item['apex_name'] and len(names) >= 2 and all(names))
                self.assertTrue(seen.isdisjoint(names))
                seen.update(names)

    def test_article_sources(self):
        client = Mock()
        client.get_text.return_value = '<h1>标题</h1>/portal/api/article/1/'
        article = dict(id=1, title='标题', url='https://example.org/')
        client.get_json.side_effect = lambda path: dict(status='success',
            data=article if path == '/portal/api/article/1/' else [dict(id=1, title='标题')])
        for source in ('nga', 'exwind'):
            article['source'] = source
            portal.drill(client, 'news', 'article')
        for source in ('wowhead/latest', 'blueposts'):
            with self.assertRaisesRegex(Failure, '正文为空'):
                portal.drill(client, source, 'article')
            article['content_blocks'] = ['正文']
            portal.drill(client, source, 'article')
            article['content_blocks'] = []
        article['url'] = ' '
        with self.assertRaisesRegex(Failure, '正文与外链均为空'):
            portal.drill(client, 'news', 'article')
        article.update(title='其他标题', content='正文')
        with self.assertRaisesRegex(Failure, '标题不符'):
            portal.drill(client, 'news', 'article')

    def test_blueposts_fallback_window_and_rio_full_coordinate_params(self):
        client = Mock()
        client.get_text.return_value = '<h1>蓝贴</h1>/portal/api/article/9/'
        seen_paths = []

        def fake_json(path):
            seen_paths.append(path)
            if path == '/portal/api/blueposts/':
                return dict(status='success', data=[])
            if path == '/portal/api/blueposts/?days=30':
                return dict(status='success', data=[dict(id=9, title='蓝贴')])
            if path == '/portal/api/article/9/':
                return dict(status='success', data=dict(id=9, title='蓝贴', content='正文'))
            raise AssertionError(path)

        client.get_json.side_effect = fake_json
        portal.drill(client, 'blueposts', 'article')
        self.assertEqual(seen_paths[:2], ['/portal/api/blueposts/', '/portal/api/blueposts/?days=30'])

        rio_client = Mock()
        rio_paths = []

        def fake_rio(path):
            rio_paths.append(path)
            if path == '/portal/api/rio-statistics/':
                return dict(success=True, data=dict(available=[dict(
                    state='ready',
                    coordinate=dict(
                        module='heatmaps', season='season-mn-2', region='cn', scope='tok',
                        dungeon='windrunner-spire', layer='player_death', level='10-plus',
                        period='last-reset', zero='0', period_id=1094, min_period=1090, max_period=1094,
                        filters=dict(affix='tyrannical'),
                    ),
                )]))
            return dict(success=True, data=dict(points=[1]))

        rio_client.get_json.side_effect = fake_rio
        specs_mplus.rio(rio_client)
        self.assertIn('dungeon=windrunner-spire', rio_paths[1])
        self.assertIn('layer=player_death', rio_paths[1])
        self.assertIn('level=10-plus', rio_paths[1])
        self.assertIn('affix=tyrannical', rio_paths[1])
        for internal in ('scope=', 'period_id=', 'min_period=', 'max_period='):
            self.assertNotIn(internal, rio_paths[1])

    def test_enchantment_severity(self):
        client = Mock()
        for branch, expected in [('retail', Status.FAIL), ('ptr', Status.WARN)]:
            client.get_json.return_value = dict(success=True, groups={'enchants': []},
                catalog=dict(available=True, sync_status='ready', data_branch=branch))
            with ThreadPoolExecutor(1) as pool:
                suite = Suite(gear, client, pool, 'all', ())
                suite.add('L2', branch, gear.check, client, branch, 'enhancements', True)
                self.assertEqual(suite.collect().results[0].status, expected)

    def test_concurrent_drill_down(self):
        with ThreadPoolExecutor(4) as pool:
            suite = Suite(portal, SiteHttpClient('https://example.org'), pool, 'all', ())
            barrier = threading.Barrier(4, timeout=5)

            def discover(index):
                barrier.wait()
                suite.add('L2', f'详情{index}', suite.add, 'L2', f'资源{index}', lambda: None)

            for i in range(4):
                suite.add('L1', f'目录{i}', discover, i)
            results = suite.collect().results
        self.assertEqual(len(results), 12)
        self.assertEqual({r.check_id for r in results if r.status == Status.PASS},
                         {f'{kind}{i}' for kind in ('目录', '详情', '资源') for i in range(4)})

    def test_tree_incidents(self):
        with ThreadPoolExecutor(1) as pool:
            s = Suite(talents, SiteHttpClient('https://example.org'), pool, 'all', ())
            seen, lock = {}, threading.Lock()
            for key, spec, data, group in [
                ('正常', 'Arms', fixture('Arms'), seen),
                ('撞树', 'Fury', fixture('Fury'), seen),
                ('串树', 'Arms', fixture('Protection'), {}),
                ('顶峰', 'Arms', fixture('Arms', '英武方阵'), {}),
            ]:
                s.add('L2', key, talents.verify_tree, data, 'Warrior', spec, group, lock)
            results = {r.check_id: r for r in s.collect().results}
        self.assertEqual(results['正常'].status, Status.PASS)
        for key, message in [('撞树', '物理节点'), ('串树', '错入'), ('顶峰', '顶峰')]:
            self.assertEqual(results[key].status, Status.FAIL)
            self.assertIn(message, results[key].message)

    def test_dps(self):
        with ThreadPoolExecutor(2) as pool:
            s = Suite(simc, SiteHttpClient('https://example.org'), pool, 'all', ())
            for bad in ('inf', '-inf', 'NaN', float('inf'), float('nan'), 0, -1):
                s.add('L2', str(bad), simc.verify_dps, [{'dps': 12}, {'candidates': [{'dps': bad}]}])
            self.assertTrue(all(r.status == Status.FAIL for r in s.collect().results))
        self.assertEqual(simc.verify_dps({'candidates': [{'dps': 10}]}), 1)
        self.assertEqual(simc.verify_dps({'baseline_dps': 10, 'gain_dps': -1}), 1)
        with self.assertRaises(ValueError):
            simc.verify_dps({'gain_dps': 'nan'})


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def send_body(self, data, code=200):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(data.encode())

    def do_GET(self):
        if self.path == '/auth/login/':
            self.send_body('<input name="csrfmiddlewaretoken" value="csrf-secret">')
        elif self.path in ('/dashboard/', '/portal/class-guides/') or self.path.startswith(('/api/', '/portal/api/')):
            if self.headers.get('Cookie') == 'sessionid=private-cookie':
                self.send_body('{"success":true,"data":[{"online":true}]}')
            else:
                self.send_body('', 401)
        elif self.path.partition('?')[0] == '/private':
            self.send_body('{"secret":"private-cookie"}' if self.headers.get('Cookie') else '', 403)
        elif self.path == '/redirect':
            self.send_response(302)
            self.send_header('Location', '/error')
            self.end_headers()
        else:
            self.send_body('TemplateSyntaxError private-cookie')

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        valid = self.headers.get('X-CSRFToken') == 'csrf-secret' and body['password'] == 'test-password'
        self.send_body('{"status":"success"}' if valid else '{"status":"error"}')


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.base = 'http://127.0.0.1:' + str(server.server_port)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)

    def test_login_and_redirect(self):
        client = SiteHttpClient(self.base)
        client.login('test', 'test-password')
        self.assertEqual(client.get_raw('/redirect')[0], 302)
        with self.assertRaisesRegex(ValueError, 'Django'):
            client.get_text('/redirect')

    def test_cli_anonymous_and_authorized_are_separate(self):
        with patch('site_verify.reporting.Path.write_text') as write, redirect_stdout(io.StringIO()):
            code = main(['--suite', 's08', '--base-url', self.base, '--cookie', 'sessionid=private-cookie',
                         '--json-out', 'report.json', '--md-out', 'report.md'])
        self.assertEqual(code, 0)
        payload, markdown = [call.args[0] for call in write.call_args_list]
        self.assertEqual(json.loads(payload)['summary']['PASS'], 10)
        self.assertIn('PASS 10', markdown)
        self.assertNotIn('private-cookie', payload + markdown)

    def test_report_and_exit_codes(self):
        client = SiteHttpClient(self.base, cookie='private-cookie')
        with ThreadPoolExecutor(1) as pool:
            suite = Suite(simc, client, pool, 'all', ('private-cookie', 'test', 'test-password'))
            suite.add('L1', '权限', client.get_text, '/private?password=test-password')
            suite.add('L2', '登录', client.login, 'test', 'wrong-password')
            result = suite.collect()
        data = reporting.report(self.base, '开始', '结束', 10, [result])
        self.assertEqual(data['summary']['FAIL'], 2)
        self.assertEqual(reporting.exit_code(data), 1)
        for text in (json.dumps(data), reporting.markdown(data)):
            for value in ('private-cookie', 'test-password', 'wrong-password', 'csrf-secret'):
                self.assertNotIn(value, text)
        self.assertEqual(data['suites'][0]['results'][0]['details']['requests'][0]['status'], 403)
        with ThreadPoolExecutor(1) as pool:
            suite = Suite(simc, client, pool, 'all', ())
            def warn():
                raise WarningResult('异常波动')
            suite.add('L2', '排行', warn)
            warning = reporting.report(self.base, '开始', '结束', 1, [suite.collect()])
        self.assertEqual(reporting.exit_code(warning), 0)
        self.assertEqual(reporting.exit_code(warning, True), 1)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            main(['--workers', '0'])
        self.assertEqual(caught.exception.code, 2)

"""专精模拟资料的公开访问、现行数据与专精隔离回归。"""

from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from botend.models import (
    SimcApl, SimcProfile, SimcTalentString, SimcTask, SimcTaskArtifact, SimulationRun, WowTalentVersion,
)
from botend.services.simc_reference import reference_catalog
from botend.services.simc_reference_simulations import initialize_settings
from botend.tests import test_simc_reference_rankings as rankings
from botend.tests.simc_reference_test_fixtures import publish_resources


class PortalSimcReferenceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='资料普通账号')
        cls.apl = SimcApl.objects.create(
            name='狂怒默认 APL', spec='warrior_fury', class_name='warrior',
            content='actions=/bloodthirst\nactions+=/rampage', source='simc_upstream',
            is_system=True, is_selectable=True, sync_version='当前提交',
        )
        cls.talent = SimcTalentString.objects.create(
            name='狂怒默认天赋', spec='warrior_fury', talent='测试天赋代码',
            system_key='simc_upstream:warrior_fury', is_system=True,
            hero_talent_names=['山丘领主'], default_apl=cls.apl,
        )
        cls.profile = SimcProfile.objects.create(
            name='狂怒默认装备', spec='warrior_fury', class_name='warrior',
            source='simc_upstream', version='12.1', profile_set='MID2',
            player_config_mode='manual_equipment', gear_crit=0,
            player_equipment='warrior="测试角色"\nspec=fury\n# 测试头盔 (285)\nhead=,id=12345,ilevel=285,enchant_id=777,gem_id=888\n',
        )
        cls.publication = publish_resources('warrior_fury', profiles=[cls.profile], talents=[cls.talent], apls=[cls.apl])
        cls.url = reverse('portal_simc_reference')

    def setUp(self):
        self.client.force_login(self.user)

    def test_anonymous_can_read_shared_resources_without_beta_badge(self):
        self.client.logout()
        response = self.client.get(self.url, {'spec': 'warrior_fury'})
        self.assertContains(response, '<h1>专精模拟资料</h1>', html=True)
        self.assertContains(response, '测试天赋代码')
        self.assertNotContains(response, '内测')
        self.assertNotContains(response, '/dashboard/frontend-simulations/')
        self.assertEqual(self.client.post(self.url).status_code, 405)
        self.assertEqual(self.client.get('/dashboard/frontend-simulations/').status_code, 403)

    def test_request_timing_keeps_stage_costs_without_logging_unrelated_inputs(self):
        from botend.services.simc_reference import ReferenceTimings
        with patch('botend.services.simc_reference.perf_counter', side_effect=[10, 10.25, 12.5, 13]), \
                self.assertLogs('LSpider', level='INFO') as captured:
            timings = ReferenceTimings({'spec': 'warrior_fury', 'talent': '7', 'token': '不可记录的凭据'})
            timings.mark('catalog')
            timings.mark('talent_tree')
            timings.finish(ValueError('不可记录的异常正文'))
        self.assertEqual(timings.stages, {'catalog': 0.25, 'talent_tree': 2.25})
        output = '\n'.join(captured.output)
        for value in ('event=start', 'stage=talent_tree seconds=2.250', 'event=finish seconds=3.000', 'error=ValueError'):
            self.assertIn(value, output)
        self.assertNotIn('不可记录', output)

    def test_failed_page_records_timing_and_preserves_the_exception(self):
        with patch('botend.portal.simc_reference.reference_context', side_effect=ValueError('测试异常')), \
                patch('botend.portal.simc_reference.ReferenceTimings') as timing:
            with self.assertRaisesMessage(ValueError, '测试异常'):
                self.client.get(self.url, {'spec': 'warrior_fury'})
        self.assertIsInstance(timing.return_value.finish.call_args.args[0], ValueError)

    def test_regular_account_can_read_current_shared_resources(self):
        with patch('requests.sessions.Session.request', side_effect=AssertionError('禁止联网')):
            response = self.client.get(self.url, {'spec': 'warrior_fury'})
        self.assertEqual(response.status_code, 200)
        for text in ('测试天赋代码', '山丘领主', '12.1', 'MID2'):
            self.assertContains(response, text)
        self.assertEqual(response.context['profile'].id, self.profile.id)
        self.assertEqual(response.context['talent'].id, self.talent.id)
        self.assertEqual(response.context['apl'].id, self.apl.id)
        self.assertNotContains(response, '玩家块未提供 talents=')
        self.assertIn('no-store', response['Cache-Control'])
        self.assertIn('Cookie', response['Vary'])
        self.assertEqual(response['X-Robots-Tag'], 'noindex, nofollow')

    def test_personal_and_inactive_resources_are_never_exposed(self):
        self.client.logout()
        other = User.objects.create_user(username='另一个账号')
        for owner in (self.user.id, other.id):
            profile = SimcProfile.objects.create(name='私有装备', user_id=owner, spec='warrior_fury')
            talent = SimcTalentString.objects.create(name='私有天赋', owner_user_id=owner, spec='warrior_fury', talent='私密代码')
            apl = SimcApl.objects.create(name='私有 APL', owner_user_id=owner, spec='warrior_fury', content='私密逻辑')
            for key, resource in (('profile', profile), ('talent', talent), ('apl', apl)):
                with self.subTest(owner=owner, kind=key):
                    self.assertEqual(self.client.get(self.url, {'spec': 'warrior_fury', key: resource.id}).status_code, 404)
        self.profile.is_active = False
        self.profile.save()
        self.assertEqual(self.client.get(self.url, {'profile': self.profile.id}).status_code, 404)
        response = self.client.get(self.url, {'spec': 'warrior_fury'})
        self.assertNotContains(response, '私有')
        self.assertNotContains(response, '私密')

    def test_cross_spec_selection_and_malformed_ids_are_rejected(self):
        for params in (
            {'spec': 'mage_fire', 'profile': self.profile.id},
            {'spec': 'mage_fire', 'talent': self.talent.id},
            {'spec': 'mage_fire', 'apl': self.apl.id},
            {'spec': '不存在'}, {'spec': 'warrior_fury', 'profile': '-1'},
            {'spec': 'warrior_fury', 'talent': 'abc'},
        ):
            with self.subTest(params=params):
                self.assertEqual(self.client.get(self.url, params).status_code, 404)

    def test_missing_spec_data_is_an_honest_empty_state(self):
        response = self.client.get(self.url, {'spec': 'monk_mistweaver'})
        self.assertContains(response, '武僧 · 织雾')
        self.assertContains(self.client.get(self.url, {'spec': 'monk_mistweaver', 'view': 'reference-equipment'}), '该专精暂无启用的共享装备配置')
        self.assertContains(response, '该专精暂无可展示的天赋代码')
        self.assertContains(self.client.get(self.url, {'spec': 'monk_mistweaver', 'view': 'reference-apl'}), '该专精暂无可展示的共享 APL')
        self.assertNotContains(response, 'bloodthirst')

    def test_fallback_version_is_kept_and_shared_short_spec_is_disambiguated(self):
        mage = SimcProfile.objects.create(
            name='法师回退配置', class_name='mage', spec='frost', version='12.0', profile_set='MID1',
        )
        dk = SimcProfile.objects.create(name='死亡骑士配置', class_name='deathknight', spec='frost', version='12.1')
        publish_resources('mage_frost', profiles=[mage])
        publish_resources('deathknight_frost', profiles=[dk])
        groups, catalog = reference_catalog()
        self.assertEqual(len(catalog), sum(len(group['specs']) for group in groups))
        self.assertEqual([row['id'] for row in catalog['mage_frost']['profiles']], [mage.id])
        self.assertEqual([row['id'] for row in catalog['deathknight_frost']['profiles']], [dk.id])
        response = self.client.get(self.url, {'spec': 'mage_frost'})
        self.assertContains(response, '12.0')
        self.assertContains(response, 'MID1')
        self.assertNotContains(response, '死亡骑士配置')

    def test_talent_link_selects_its_apl_and_manual_selection_is_labeled(self):
        alternate = SimcApl.objects.create(
            name='另一份 APL', spec='warrior_fury', content='actions=/execute',
            is_system=True, is_selectable=True,
        )
        self.publication.apls.add(alternate)
        response = self.client.get(self.url, {'spec': 'warrior_fury', 'apl': alternate.id, 'view': 'reference-apl'})
        self.assertContains(response, '手动选择的参考 APL')
        self.assertContains(response, 'actions=/execute')
        self.assertNotContains(response, 'actions=/bloodthirst')

    def test_unavailable_default_apl_does_not_silently_fall_back(self):
        self.apl.is_selectable = False
        self.apl.save()
        SimcApl.objects.create(name='可选但非默认', spec='warrior_fury', content='不应自动选中', is_system=True, is_selectable=True)
        response = self.client.get(self.url, {'spec': 'warrior_fury', 'view': 'reference-apl'})
        self.assertContains(response, '默认 APL 当前不可展示')
        self.assertIsNone(response.context['apl'])
        self.assertNotContains(response, '不应自动选中')

    def test_multiple_apls_without_default_require_explicit_selection(self):
        self.talent.default_apl = None
        self.talent.save()
        self.apl.source = 'user'
        self.apl.save()
        alternate = SimcApl.objects.create(name='另一个系统方案', spec='warrior_fury', source='simc_builtin', is_system=True, is_selectable=True)
        self.publication.apls.add(alternate)
        response = self.client.get(self.url, {'spec': 'warrior_fury', 'view': 'reference-apl'})
        self.assertIsNone(response.context['apl'])
        self.assertContains(response, '无法确定唯一默认项')

    def test_updates_are_read_without_a_stale_page_cache(self):
        self.client.get(self.url)
        SimcTalentString.objects.filter(pk=self.talent.pk).update(talent='修改后的天赋')
        self.assertContains(self.client.get(self.url), '修改后的天赋')

    def test_ptr_profile_uses_ptr_talent_metadata(self):
        WowTalentVersion.objects.create(key='内测正式服', branch='retail', is_active=True, is_default_simulator=True)
        WowTalentVersion.objects.create(key='内测PTR', branch='ptr', is_active=True, is_default_simulator=True)
        self.profile.use_ptr = True
        self.profile.save()
        live = self.client.get(self.url, {'spec': 'warrior_fury'})
        self.assertIsNone(live.context['profile'])
        self.assertEqual(live.context['talent_version'], '内测正式服')
        self.publication.use_ptr = True
        self.publication.save()
        response = self.client.get(self.url, {'spec': 'warrior_fury', 'branch': 'ptr'})
        self.assertEqual(response.context['profile'], self.profile)
        self.assertIsNone(response.context['talent'])
        self.assertIsNone(response.context['apl'])
        self.assertEqual(response.context['talent_version'], '内测PTR')

    def test_database_text_is_escaped_and_page_is_read_only(self):
        SimcApl.objects.filter(pk=self.apl.pk).update(content='<script>alert(1)</script>')
        response = self.client.get(self.url, {'view': 'reference-apl'})
        self.assertContains(response, '&lt;script&gt;alert(1)&lt;/script&gt;')
        self.assertNotContains(response, '<script>alert(1)</script>')
        self.assertEqual(self.client.post(self.url, {'name': '禁止写入'}).status_code, 405)

    def test_simulation_reference_is_listed_in_shared_navigation(self):
        self.assertContains(self.client.get('/'), f'href="{self.url}"', count=1)
        items = self.client.get('/portal/api/navigation/').json()['data']['items']
        self.assertEqual([item['category'] for item in items if item['url'] == self.url], ['tools'])


@override_settings(OSS_CONFIG={'base_url': 'https://reports.example'}, ALLOWED_HOSTS=['testserver'])
class PortalReferenceReportTests(TestCase):
    setUp = rankings.ReferenceRankingTests.setUp
    result = rankings.ReferenceRankingTests.result

    def add_report(self, result, sequence=1, status='completed'):
        if not result.task_id:
            result.task = SimcTask.objects.create(user_id=self.user.pk, name='模拟报告', backend=self.backend,
                                                  simc_profile_id=self.profile.pk, current_status=2)
            result.save(update_fields=['task'])
        run = SimulationRun.objects.create(task=result.task, status=status, sequence=sequence)
        path = f'simc_agent_results/simc_task_{result.task_id}_run_{run.pk}.html'
        SimcTaskArtifact.objects.create(task=result.task, run=run, artifact_type='html_report', file_path=path)
        return 'https://reports.example/' + path

    def test_live_scene_reports(self):
        self.check_reports(False)

    def test_ptr_scene_reports(self):
        settings = initialize_settings(use_ptr=True)
        settings.backend, settings.template = self.backend, self.template
        settings.save()
        self.config.settings = settings
        self.apl.source = SimcApl.SOURCE_SIMC_UPSTREAM_PTR
        self.apl.save()
        for row in (self.profile, self.talent, self.config, self.publication):
            row.use_ptr = True
            row.save()
        self.check_reports(True)

    def check_reports(self, ptr):
        single, multi = self.result(100), self.result(200, targets=5)
        self.assertEqual(single.ranking_entries.get().recommended_revision, '')
        self.add_report(single)
        latest = self.add_report(single, 2)
        self.add_report(single, 3, status='failed')
        url = reverse('portal_simc_reference')
        params = {'spec': self.config.spec_key, 'branch': 'ptr' if ptr else 'live'}
        report = reverse('portal_simc_reference_report', args=[single.pk])
        data = reverse('portal_simc_reference_report_data', args=[single.pk])
        link = report + ('?branch=ptr' if ptr else '')
        self.assertContains(self.client.get(link), data)
        board = reverse('portal_simc_reference_rankings', args=[self.config.pk, single.signature, 'overall'])
        self.assertContains(self.client.get(board, params, follow=True), link)
        admin = reverse('simc_reference_report', args=[single.pk])
        private = reverse('simc_reference_report_data', args=[single.pk])
        for endpoint in (admin, private):
            self.assertEqual(self.client.get(endpoint).status_code, 403)
        with patch('botend.services.simc_result_analysis.build_localized_run_report', return_value={'dps': 100}) as parse:
            response = self.client.get(data, params)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['data']['report_summary'], {'dps': 100})
            self.assertEqual(parse.call_args.args[1].run.sequence, 2)
            self.assertNotContains(response, 'simc_agent_results')
            self.client.force_login(self.user)
            self.assertContains(self.client.get(admin), f'Task #{single.task_id}')
            self.assertRedirects(self.client.get(admin, {'raw': 1}), latest, fetch_redirect_response=False)
            response = self.client.get(private)
            self.assertTrue(response.json()['success'])
            self.assertIn('no-store', response['Cache-Control'])
            self.client.logout()
            parse.return_value = None
            self.assertEqual(self.client.get(data, params).status_code, 503)

        def denied(options):
            for endpoint in (report, data):
                self.assertEqual(self.client.get(endpoint, options).status_code, 404)

        denied(dict(params, branch='live' if ptr else 'ptr'))
        for route in ('portal_simc_reference_report', 'portal_simc_reference_report_data'):
            self.assertEqual(self.client.get(reverse(route, args=[multi.pk]), params).status_code, 404)
        page = self.client.get(url, params)
        self.assertEqual({r['desired_targets']: r['has_report'] for r in page.context['simulation_results']},
                         {1: True, 5: False})
        fragment = self.client.get(url, params, HTTP_X_SIMC_REFERENCE='workspace').json()['html']
        for html in (page.content.decode(), fragment):
            self.assertEqual(html.count(f'href="{link}" target="_blank" rel="noopener">查看报告</a>'), 1)
            self.assertNotIn(reverse('portal_simc_reference_report', args=[multi.pk]), html)
        filtered = self.client.get(url, dict(params, targets='1'))
        self.assertEqual(filtered.context['report_id'], single.pk)
        self.assertContains(filtered, f'href="{link}"', count=1)
        query = dict(params, report=single.pk)
        self.assertRedirects(self.client.get(url, query), latest, fetch_redirect_response=False)
        self.assertEqual(self.client.get(url, dict(query, branch='live' if ptr else 'ptr')).status_code, 404)
        self.assertEqual(self.client.get(url, dict(query, report=multi.pk)).status_code, 404)
        self.publication.is_published = False
        self.publication.save()
        self.assertEqual(self.client.get(url, query).status_code, 404)
        denied(params)
        self.publication.is_published = True
        self.publication.save()
        single.selection = {'legacy': True, 'winner': False}
        single.save(update_fields=['selection'])
        self.assertEqual(self.client.get(url, query).status_code, 404)
        self.assertNotContains(self.client.get(url, params), f'href="{link}"')
        denied(params)
        single.selection = None
        single.save(update_fields=['selection'])
        single.ranking_entries.update(is_current=False)
        denied(params)
        self.assertEqual(self.client.get(url, query).status_code, 404)

    def test_cross_worker_disk_cache_survives_locmem_clear_and_reuses_provider_and_apl(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from django.core.cache import cache
        from django.test import override_settings
        from botend.portal.simc_reference import PortalSimcReferenceView
        from botend.services import simc_reference_cache, simc_reference_display

        url = reverse('portal_simc_reference')
        with TemporaryDirectory() as tmpdir, override_settings(BASE_DIR=tmpdir):
            cache.clear()
            with patch.object(
                PortalSimcReferenceView, '_build_workspace_payload',
                wraps=PortalSimcReferenceView._build_workspace_payload, autospec=True,
            ) as build_ws:
                first = self.client.get(
                    url, {'spec': 'warrior_fury'},
                    HTTP_X_ENABLE_REFERENCE_CACHE='1',
                )
                self.assertEqual(first.status_code, 200)
                self.assertEqual(build_ws.call_count, 1)
                # Simulate a Gunicorn worker recycle wiping LocMemCache: L2 disk cache must serve without rebuild.
                cache.clear()
                second = self.client.get(
                    url, {'spec': 'warrior_fury'},
                    HTTP_X_ENABLE_REFERENCE_CACHE='1',
                )
                self.assertEqual(second.status_code, 200)
                self.assertEqual(build_ws.call_count, 1)
                self.assertIn('warrior_fury', second.content.decode('utf-8'))

            # Verify bounded disk pruning keeps file count within limit.
            root = Path(tmpdir) / '.cache' / 'simc-reference-shared'
            root.mkdir(parents=True, exist_ok=True)
            for idx in range(12):
                (root / f'test_{idx}.zlib').write_bytes(b'x' * 32)
            simc_reference_cache._prune_disk(root, max_files=8, max_bytes=1024 * 1024)
            remaining = [p for p in root.iterdir() if p.suffix == '.zlib']
            self.assertLessEqual(len(remaining), 8)

            # Verify reference_trees reuses a single TalentMetadataProvider instead of instantiating two.
            with patch.object(
                simc_reference_display, 'TalentMetadataProvider',
                wraps=simc_reference_display.TalentMetadataProvider,
            ) as provider_cls, patch.object(
                simc_reference_display.TalentBuildCodeDecoder, 'resolve_spec_identity',
                return_value=('Warrior', 'Fury'),
            ), patch.object(
                simc_reference_display.TalentBuildCodeService, 'build_full_payload',
                return_value={'nodes': []},
            ) as build_payload, patch.object(
                simc_reference_display, 'build_talent_view_model',
                return_value={'render_model': {'trees': []}},
            ):
                class DummyVersion:
                    pk = 99
                    current_build = '12.1.7.71586'
                    updated_at = None
                    source_dir = ''

                spec = {'key': 'warrior_fury', 'class_name': 'Warrior', 'spec_name': 'Fury'}
                simc_reference_display.reference_trees('FAKE_CODE', spec, DummyVersion(), use_cache=True)
                self.assertEqual(provider_cls.call_count, 1)
                self.assertIsNotNone(build_payload.call_args.kwargs.get('metadata_provider'))
                # Second call with L1 cleared still hits L2 disk cache and never constructs provider again.
                cache.clear()
                simc_reference_display.reference_trees('FAKE_CODE', spec, DummyVersion(), use_cache=True)
                self.assertEqual(provider_cls.call_count, 1)

    def test_nested_shared_cache_never_deadlocks_and_external_flock_wait_is_bounded(self):
        import tempfile
        import time
        from pathlib import Path
        from types import SimpleNamespace
        from django.core.cache import cache
        from botend.services import simc_reference_cache

        held_paths = set()
        fd_to_path = {}
        flock_calls = []

        class StrictNonReentrantFcntl:
            LOCK_EX = 2
            LOCK_NB = 4
            LOCK_UN = 8

            @staticmethod
            def flock(fd, op):
                path = fd_to_path[fd]
                flock_calls.append((path, op))
                if op & StrictNonReentrantFcntl.LOCK_EX:
                    if path in held_paths:
                        if op & StrictNonReentrantFcntl.LOCK_NB:
                            raise BlockingIOError('already locked')
                        raise AssertionError('blocking re-entrant flock would deadlock')
                    held_paths.add(path)
                elif op & StrictNonReentrantFcntl.LOCK_UN:
                    held_paths.discard(path)

        real_open = simc_reference_cache.os.open
        real_close = simc_reference_cache.os.close

        def tracked_open(path, flags, mode=0o777):
            fd = real_open(path, flags, mode)
            fd_to_path[fd] = str(path)
            return fd

        def tracked_close(fd):
            fd_to_path.pop(fd, None)
            return real_close(fd)

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / '.cache' / 'simc-reference-shared'
            with patch.object(simc_reference_cache, '_disk_root', return_value=root), \
                 patch.object(simc_reference_cache, 'fcntl', StrictNonReentrantFcntl), \
                 patch.object(simc_reference_cache.os, 'open', side_effect=tracked_open), \
                 patch.object(simc_reference_cache.os, 'close', side_effect=tracked_close):
                cache.clear()

                def build_outer():
                    inner_tree, hit_tree = simc_reference_cache.get_or_build_shared(
                        'tree', 'same_digest', lambda: {'nodes': [1, 2]}, ttl=300,
                    )
                    inner_apl, hit_apl = simc_reference_cache.get_or_build_shared(
                        'apl', 'same_digest', lambda: {'lines': ['a']}, ttl=300,
                    )
                    self.assertFalse(hit_tree)
                    self.assertFalse(hit_apl)
                    return {'tree': inner_tree, 'apl': inner_apl}

                result, hit = simc_reference_cache.get_or_build_shared(
                    'page', 'same_digest', build_outer, ttl=300,
                )
                self.assertFalse(hit)
                self.assertEqual(result, {'tree': {'nodes': [1, 2]}, 'apl': {'lines': ['a']}})
                # 外层只持有一把进程锁，内层绝不再抢锁；同时内层结果已落盘 L2。
                lock_acquires = [op for _, op in flock_calls if op & StrictNonReentrantFcntl.LOCK_EX]
                self.assertEqual(len(lock_acquires), 1)
                self.assertEqual(held_paths, set())

                cache.clear()
                cached_tree, hit_tree2 = simc_reference_cache.get_or_build_shared(
                    'tree', 'same_digest', lambda: {'nodes': ['stale']}, ttl=300,
                )
                self.assertTrue(hit_tree2)
                self.assertEqual(cached_tree, {'nodes': [1, 2]})

                # 模拟外部进程永久持锁：必须在 lock_timeout 内超时放行而不是永久卡死线程。
                always_busy = SimpleNamespace(
                    LOCK_EX=2, LOCK_NB=4, LOCK_UN=8,
                    flock=lambda fd, op: (_ for _ in ()).throw(BlockingIOError('busy'))
                    if (op & 2) else None,
                )
                with patch.object(simc_reference_cache, 'fcntl', always_busy):
                    cache.clear()
                    started = time.monotonic()
                    payload, hit_busy = simc_reference_cache.get_or_build_shared(
                        'page', 'contended_digest', lambda: {'ok': True},
                        ttl=300, lock_timeout=0.06,
                    )
                    elapsed = time.monotonic() - started
                    self.assertFalse(hit_busy)
                    self.assertEqual(payload, {'ok': True})
                    self.assertLess(elapsed, 1.0)

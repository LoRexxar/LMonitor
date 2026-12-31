"""方案管理的隔离节点回执和真实模板验证。"""
from unittest.mock import patch
from types import SimpleNamespace
from hashlib import sha256

from django.http import Http404, QueryDict
from django.template.loader import render_to_string
from django.test import Client, TestCase
from botend.services.simc_reference import reference_context

from botend.models import SchemeTrial
from botend.portal.simc_reference import _report_entry
from botend.services import simc_schemes as service, simc_scheme_publication as publication
from . import legacy_reference as cmd
from botend.management.commands.switch_reference_schemes import switch
from . import test_single_reference_apl as legacy


class SchemeTests(TestCase):
    complete = legacy.SingleAplTest.complete

    def setUp(self):
        legacy.SingleAplTest.setUp(self)
        self.user.dashboard_user_groups.create(name='方案测试', permission_codes=['frontend.simulations'])
        self.client.force_login(self.user)
        self.files = patch.object(publication, 'check_file')
        for mock in (patch.object(service.scenes, 'identity', return_value=self.engine),
                     patch.object(service, 'validate_engine', return_value=[]),
                     self.files):
            mock.start()
            self.addCleanup(mock.stop)
        for mock in self.old_projection:
            mock.stop()
        self.config = self.old.config
        self.data = dict(profile=self.old.profile_id, talent=self.old.talent_id, apl=self.old.apl_id,
                         mode='edit', content='actions=auto_attack\nactions+=/rampage', note='首轮')
        self.list_url = '/dashboard/frontend-simulations/schemes/?branch=ptr'

    def test_same_scene_different_engines(self):
        from botend.services import simc_reference_rankings as ranks
        old = self.create(self.old).slots.get(scene=self.old.scenario)
        new = service.create(self.user, self.config.pk, '同场另一方案', [old.scene_id]).slots.get()
        self.engine = dict(self.engine, revision='e'*40, build='12.3.0.72001', patch='b'*64, sha256='d'*64)
        service.scenes.identity.return_value = self.engine
        trial = self.trial(new)
        publication.decide(new, self.user, trial.pk, 'adopt', 0, '跨版本')
        service.index.refresh_configs()
        service.index.Entry.objects.filter(result_id=self.old.pk).update(
            recommended_revision='', recommended_sha256='', recommended_build='')
        expected = {self.old.pk, trial.result_id}
        params, rows = ranks._scene_rows(self.config.settings, old.scene)
        self.assertEqual({r.pk for r in rows}, expected)
        self.assertNotIn('站桩', ranks._scenario_conditions(dict(params, fight_style='HecticAddCleave')))
        for row in rows:
            board = ranks.ranking_page_context(self.config, row.signature, 'spec')
            self.assertEqual({r['result_id'] for r in board['entries']}, expected)
            self.assertEqual(board['current']['result_id'], row.pk)
            self.assertNotIn('构建', board['scenario_conditions'])
        self.old.task.simulation_runs.update(status='failed')
        self.assertEqual([r.pk for r in ranks._scene_rows(self.config.settings, old.scene)[1]], [trial.result_id])

    def test_page_and_security(self):
        page = self.client.get(self.list_url)
        self.assertContains(page, '建立方案')
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)
        self.assertEqual(strict.post(self.list_url, {}).status_code, 403)
        with patch('botend.dashboard.permissions.effective_dashboard_permissions', return_value=set()):
            self.assertEqual(self.client.post(self.list_url, {}).status_code, 403)
        scene = self.old.scenario_id
        response = self.client.post(self.list_url, dict(action='create', title='新方案', scenes=[scene]))
        self.assertEqual(response.status_code, 302)
        url = response.url
        data = dict(self.data, generation=0, action='preview')
        page = self.client.post(url, data)
        self.assertContains(page, '确认试跑')
        token = page.context['plan']['token']
        data.update(action='submit', token=token)
        with patch('botend.dashboard.simc_schemes.acquire_simc_heavy_job_lock'):
            forged = self.client.post(url, dict(data, content='actions=bloodthirst'))
            self.assertEqual(forged.status_code, 400)
            self.assertFalse(SchemeTrial.objects.exists())
            self.assertEqual(self.client.post(url, data).status_code, 302)
        trial = SchemeTrial.objects.get()
        self.assertEqual(trial.result.apl.name, f'{service.hero(trial.result.talent)}·单体 v1')
        self.complete(trial.result)
        self.assertContains(self.client.get(url), '处理候选')
        decision = dict(generation=0, trial=trial.pk, action='adopt', reason='通过')
        self.assertEqual(self.client.post(url, decision).status_code, 302)
        self.assertContains(self.client.get(url), '当前第 1 版')
        self.assertEqual(self.client.post(url, decision).status_code, 400)

    def test_failures_and_independent_slots(self):
        one, eight = self.create(self.old).slots.order_by('pk')
        bad = self.trial(one)
        bad.result.task.simulation_runs.update(input_hash='0'*64)
        with self.assertRaises(ValueError):
            publication.decide(one, self.user, bad.pk, 'adopt', 0, '错误回执')
        a = self.trial(one)
        b = self.trial(eight)
        publication.decide(eight, self.user, b.pk, 'adopt', 0, '八目标')
        publication.decide(one, self.user, a.pk, 'adopt', 0, '单体')
        batch = self.make(scene=self.other.scenario)
        self.complete(batch)
        service.index.refresh_configs()
        self.assertEqual(cmd.visible(), {a.result_id, b.result_id})
        self.assertEqual(_report_entry(self.other.pk, True, service.visible(self.config)).result_id, self.other.pk)
        for t in (a, b):
            context = reference_context(QueryDict('branch=ptr&spec=warrior_fury&view=reference-apl&apl=' +
                                                  str(t.result.apl_id)))
            self.assertEqual(context['simulation_results'][0]['result_id'], t.result_id)
            self.assertIn('方案专用 APL', render_to_string('portal/_simc_reference_workspace.html', context))
        publication.decide(one, self.user, self.old.scheme_trial.pk, 'rollback', 1, '单独回退')
        self.assertEqual(cmd.visible(), {self.old.pk, b.result_id})
        with self.assertRaises(ValueError):
            publication.decide(one, self.user, bad.pk, 'adopt', 2, '旧基线')
        with self.assertRaises(Http404):
            _report_entry(b.result_id, False, service._read_queryset(use_ptr=False))

    def test_attach_and_retry_failed(self):
        scheme = service.create(self.user, self.config.pk, '部分接入', [self.old.scenario_id])
        service.attach(self.user, scheme, [self.other.scenario_id])
        self.assertIsNone(scheme.slots.get(scene=self.other.scenario).current)
        one = scheme.slots.get(scene=self.old.scenario)
        with self.assertRaises(ValueError):
            service.preview(one, self.user, dict(self.data, content='actions=rampage\niterations=1'))
        data = dict(self.data, token=service.preview(one, self.user, self.data)['token'])
        trial = service.submit(one, self.user, data)
        with self.assertRaises(ValueError):
            service.submit(one, self.user, dict(data, token=service.preview(one, self.user, data)['token']))
        trial.result.task.current_status = 3
        trial.result.task.save()
        service.sim.maintain_simulations()
        trial.result.refresh_from_db()
        self.assertEqual(trial.result.status, 'failed')
        self.assertEqual(self.trial(one).version, trial.version)

    def test_live_source_is_scoped(self):
        config = service.index.Config.objects.create(spec_key=self.config.spec_key, use_ptr=False,
                                                     settings=service.sim.initialize_settings(use_ptr=False))
        config.settings.backend = self.config.backend
        config.settings.template = self.config.template
        config.settings.save()
        p, t, a = self.old.profile, self.old.talent, self.old.apl
        p.pk = t.pk = a.pk = None
        a.source = service.SimcApl.SOURCE_SIMC_UPSTREAM
        a.save()
        p.use_ptr = t.use_ptr = False
        t.default_apl = a
        p.save()
        t.save()
        pub = service.index.SimcReferencePublication.objects.create(spec_key=config.spec_key, is_published=True)
        pub.profiles.add(p)
        pub.apls.add(a)
        pub.talents.add(t)
        self.engine.update(ptr=False, build=config.backend.game_build)
        slot = service.create(self.user, config.pk, '正式服', [config.settings.scenarios.first().pk]).slots.get()
        with self.assertRaises(ValueError):
            service.preview(slot, self.user, self.data)
        trial = self.trial(slot, profile=p.pk, talent=t.pk, apl=a.pk)
        self.assertFalse(trial.result.apl.is_selectable)
        self.assertEqual(trial.result.apl.source, 'retail_result')
        self.assertFalse(service.visible(config).exists())
        publication.decide(slot, self.user, trial.pk, 'adopt', 0, '正式服采用')
        self.assertEqual(service.visible(config).get().result_id, trial.result_id)
        query = QueryDict(f'spec=warrior_fury&view=reference-apl&apl={trial.result.apl_id}')
        self.assertEqual(reference_context(query)['apl'].pk, trial.result.apl_id)
        with self.assertRaises(Http404):
            _report_entry(trial.result_id, True, service._read_queryset(use_ptr=True))

    def test_historical_local_storage_and_engine_difference(self):
        from botend.services import simc_warlock9
        from botend.dashboard.simc_schemes import compare
        self.files.stop()
        run = self.old.task.simulation_runs.get()
        task = run.task
        task.execution_owner = 'local'
        task.reference_simulation.selection = dict(batch=simc_warlock9.KEY)
        run.lease_agent_id = None
        artifact = task.artifacts.get()
        body = b'<html>report</html>'
        artifact.content_hash = sha256(body).hexdigest()
        artifact.file_size = len(body)
        artifact.file_path = 'simc_warlock9/test.html'
        with patch.object(simc_warlock9, 'report_path') as path:
            path.return_value.name = 'test.html'
            path.return_value.is_symlink.return_value = False
            path.return_value.read_bytes.return_value = body
            publication.check_file(task, run, artifact)
            path.return_value.read_bytes.return_value = body[::-1]
            with self.assertRaises(ValueError):
                publication.check_file(task, run, artifact)
        self.old.refresh_from_db()
        baseline = service.index.Result.objects.get(pk=self.old.pk)
        baseline.selection['identity']['sha256'] = 'c'*64
        trial = SimpleNamespace(result=self.old, baseline=baseline)
        compare(trial)
        self.assertTrue(trial.comparison.startswith('同条件'))

    def test_agent_object_without_local_file(self):
        self.files.stop()
        one = self.create(self.old).slots.get(scene=self.old.scenario)
        trial = self.trial(one)
        def prepare(t):
            task = t.result.task
            run = task.simulation_runs.get()
            run.lease_token_hash = 'a'*64
            run.save()
            key = publication.storage.object_key_for_run(run)
            task.artifacts.update(file_path=key)
            return key
        key = prepare(trial)
        with patch.object(publication.storage, 'download_report_html') as download:
            download.side_effect = publication.storage.ReportStorageError('故障')
            with self.assertRaises(ValueError):
                publication.decide(one, self.user, trial.pk, 'adopt', 0, '缺件')
            self.assertEqual(cmd.visible(), {self.old.pk, self.other.pk})
            download.side_effect = None
            download.return_value = ('报告', 'e'*64)
            publication.decide(one, self.user, trial.pk, 'adopt', 0, '可信报告')
            download.assert_called_with(key, expected_size=100, expected_sha256='e'*64,
                                        expected_lease_fence='a'*64)
            one.refresh_from_db()
            second = self.trial(one)
            prepare(second)
            publication.decide(one, self.user, second.pk, 'adopt', 1, '第二次')
            one.refresh_from_db()
            download.return_value = ('报告', 'f'*64)
            with self.assertRaises(ValueError):
                publication.decide(one, self.user, trial.pk, 'rollback', 2, '摘要不符')
            download.return_value = ('报告', 'e'*64)
            publication.decide(one, self.user, trial.pk, 'rollback', 2, '恢复上一版')
            self.assertEqual(cmd.visible(), {trial.result_id, self.other.pk})

    def create(self, first):
        switch('apply', self.user, switch('preview', self.user)['confirm'])
        return first.scheme_trial.version.slot.scheme

    def trial(self, slot, **kwargs):
        data = dict(self.data, **kwargs)
        data['token'] = service.preview(slot, self.user, data)['token']
        trial = service.submit(slot, self.user, data)
        self.assertEqual(service.submit(slot, self.user, data), trial)
        self.complete(trial.result)
        return trial

    def test_legacy_and_attempts(self):
        mocks = cmd.legacy_projection(self)
        old = self.old
        history = [self.first.pk, old.pk]
        for spell in ('bloodthirst', 'thunder_clap'):
            args = (old.pk, spell, 'actions=auto_attack\nactions+=/' + spell)
            with patch.object(cmd, 'validate', return_value=[]):
                token = cmd.execute('preview', *args, '')['confirm']
                row = service.index.Result.objects.get(pk=cmd.execute('submit', *args, token)['new'])
            self.complete(row)
            cmd.execute('publish', old.pk, '', '', cmd.execute('verify', old.pk, '', '', '')['confirm'])
            history.append(row.pk)
            old = row
        for mock in mocks:
            mock.stop()
        scheme = self.create(old)
        slot = scheme.slots.get(scene=old.scenario)
        self.assertEqual(slot.versions.count(), 3)
        label = f'{service.hero(old.talent)}·单体 v3'
        self.assertContains(self.client.get(self.list_url), label)
        self.assertEqual(type(old.apl).objects.get(pk=old.apl_id).name, 'thunder_clap')
        trial = self.trial(slot)
        with self.assertRaises(Http404):
            _report_entry(trial.result_id, True, service.visible(self.config))
        publication.decide(slot, self.user, trial.pk, 'keep', 0, '复测')
        trial2 = self.trial(slot)
        self.assertEqual(trial.version_id, trial2.version_id)
        publication.decide(slot, self.user, trial2.pk, 'adopt', 0, '采用')
        slot.refresh_from_db()
        third = self.trial(slot)
        publication.decide(slot, self.user, third.pk, 'adopt', 1, '复验')
        self.assertEqual(cmd.visible(), {third.result_id, self.other.pk})
        service.index.refresh_configs([self.config.pk])
        for pk in history + [trial2.result_id, third.result_id]:
            self.assertEqual(_report_entry(pk, True, service.visible(self.config)).result_id, pk)
        publication.decide(slot, self.user, old.scheme_trial.pk, 'rollback', 2, '撤回')
        self.assertEqual(cmd.visible(), {old.pk, self.other.pk})
        slot.refresh_from_db()
        again = self.trial(slot)
        publication.decide(slot, self.user, again.pk, 'adopt', 3, '再次采用')
        self.assertEqual(cmd.visible(), {again.result_id, self.other.pk})
        service.index.SimcReferencePublication.objects.update(is_published=False)
        self.assertFalse(cmd.visible())
        for pk in history + [again.result_id]:
            with self.assertRaises(Http404):
                _report_entry(pk, True, service.visible(self.config))

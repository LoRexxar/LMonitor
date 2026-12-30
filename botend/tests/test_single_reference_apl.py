"""隔离测试库模拟节点回执，测试单方案切换，不向生产队列投递。"""
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.http import Http404, QueryDict
from django.template.loader import render_to_string
from django.test import TestCase

from botend.management.commands import single_reference_apl as cmd
from botend.models import (SimcAgent, SimcApl, SimcBackendBinary, SimcContentTemplate, SimcProfile,
                           SimcReferencePublication, SimcSceneBatch, SimcTalentString, SimulationRun)
from botend.services import simc_reference_simulations as sim, simc_warlock9
from botend.services.simc_composer import SIMC_RAID_BUFF_VALUES
from botend.services.simc_run_control import build_frozen_run_input, _output_filename


class SingleAplTest(TestCase):
    def complete(self, row):
        task = row.task
        run = SimulationRun.objects.create(task=task, sequence=1, lease_agent=self.agent, status='completed',
            resource_manifest={'scene_strict': True, 'scene_claim': self.engine},
            result_summary=dict(valid=True, scene_sha256=self.engine['sha256'], simc_identity=self.engine, dps=123.0))
        code, _ = build_frozen_run_input(task, run, _output_filename(run), enrich_hero=False, scene_strict=True)
        run.input_hash = sha256(code.encode()).hexdigest()
        run.save()
        task.artifacts.create(run=run, artifact_type='html_report', content_hash='e'*64, file_size=100)
        task.current_status = 2
        task.save()
        sim.maintain_simulations()
        row.refresh_from_db()
        self.assertEqual(row.status, 'completed')

    def setUp(self):
        self.user = User.objects.create_user('测试')
        spec = 'warrior_fury'
        backend, _ = SimcBackendBinary.objects.update_or_create(identifier='production',
            defaults=dict(current_version=cmd.release.REV, game_build='12.1.7.71586', is_active=True))
        self.agent = SimcAgent.objects.create(backend=backend, host_identifier='本机测试')
        self.engine = dict(agent=self.agent.pk, sha256='a'*64, ptr=True, build='12.2.0.71601',
                           revision=cmd.release.REV, backend=cmd.release.REV, patch=cmd.release.PATCH)
        identity = patch.object(sim.tasks, 'current_validation_identity', return_value=(cmd.release.REV, backend.game_build))
        identity.start()
        self.addCleanup(identity.stop)
        template = SimcContentTemplate.objects.create(name='模板', spec='default', is_selectable=True,
            content='{simulation_options}\n{player_identity}\n{equipment}\n{talents}\n{action_list}\n{output_options}')
        apl = SimcApl.objects.create(name='原版', spec=spec, is_system=True, is_selectable=True,
            source=SimcApl.SOURCE_SIMC_UPSTREAM_PTR, content='actions=auto_attack')
        talent = SimcTalentString.objects.create(name='原天赋', spec=spec, use_ptr=True, talent='C'+'A'*52,
                                                is_selectable=True, is_system=True, default_apl=apl,
                                                hero_talent_names=['Slayer'])
        profile = SimcProfile.objects.create(name='原装备', spec=spec, use_ptr=True, class_name='warrior',
            player_config_mode='manual_equipment', player_equipment='warrior="Test"\nlevel=90\nspec=fury\nmain_hand=,id=1')
        pub = SimcReferencePublication.objects.create(use_ptr=True, spec_key=spec, is_published=True)
        pub.profiles.add(profile)
        pub.talents.add(talent)
        pub.apls.add(apl)
        settings = sim.initialize_settings(use_ptr=True)
        settings.backend, settings.template = backend, template
        settings.save()
        config = cmd.index.Config.objects.create(settings=settings, spec_key=spec, use_ptr=True)
        scene = settings.scenarios.order_by('display_order').first()
        scene.simulation_params = dict(desired_targets=1, max_time=300, iterations=10000, raid_buffs=list(SIMC_RAID_BUFF_VALUES))
        scene.save()
        def make(talent=talent, scene=scene):
            snap = sim.snapshot(config, profile, talent, apl, scene)
            task = sim.tasks.create_task(user_id=self.user.pk, name='原方案', profile_id=profile.pk, apl_id=apl.pk,
                talent_string_id=talent.pk, template_id=template.pk, backend_id=backend.pk, is_benchmark_task=True,
                simulation_params=snap['simulation_params'], benchmark_queue_priority=20)
            return cmd.index.Result.objects.create(config=config, scenario=scene, profile=profile, apl=apl,
                requested_by_id=self.user.pk, talent=talent, task=task, snapshot=snap, status='submitted')
        self.first = make()
        self.complete(self.first)
        self.old = make()
        self.old.selection = dict(batch=cmd.release.REFERENCE, identity=self.engine, winner=True,
                                  source=dict(agent_probe=True, original=self.first.pk))
        self.old.signature = cmd.stage.hash_of([self.old.snapshot, self.engine, self.first.pk])
        self.old.save()
        self.complete(self.old)
        scene = settings.scenarios.order_by('display_order').last()
        scene.simulation_params = dict(desired_targets=8, max_time=120, iterations=10000,
                                       raid_buffs=['bloodlust'], use_class_raid_buff=True)
        scene.save()
        self.other = make(scene=scene)
        self.make = make
        self.complete(self.other)
        SimcSceneBatch.objects.create(key=cmd.release.PUBLIC, name='原发布', plan={}, coordinate=dict(active=True,
            ids={str(self.first.pk): self.old.pk}, archive={str(self.first.pk): cmd.release.seal(self.first)}))
        cmd.index.refresh_configs([config.pk])
        self.assertEqual(cmd.visible(), {self.old.pk, self.other.pk})

    def test_multiple_slots(self):
        from botend.services.simc_reference import reference_context
        from botend.portal.simc_reference import _resolve_public_reference_report
        pub = SimcReferencePublication.objects.get(spec_key=self.old.config.spec_key)
        release = SimcSceneBatch.objects.get(key=cmd.release.PUBLIC)
        originals = [self.old]
        for i, scene in enumerate([self.old.scenario, self.other.scenario]):
            talent = SimcTalentString.objects.create(name=f'山丘{i}', spec=self.old.apl.spec,
                use_ptr=True, talent='C' + 'A'*51 + 'BC'[i], is_selectable=True, is_system=True,
                default_apl=self.old.apl, hero_talent_names=['Mountain Thane'])
            pub.talents.add(talent)
            prior = self.make(talent, scene)
            self.complete(prior)
            old = self.make(talent, scene)
            old.selection = dict(batch=cmd.release.REFERENCE8 if i else cmd.release.REFERENCE,
                                 identity=self.engine, winner=True, source=dict(agent_probe=True, original=prior.pk))
            old.signature = cmd.stage.hash_of([old.snapshot, self.engine, prior.pk])
            old.save()
            self.complete(old)
            release.coordinate['ids'][str(prior.pk)] = old.pk
            release.coordinate['archive'][str(prior.pk)] = cmd.release.seal(prior)
            originals.append(old)
        release.save()
        cmd.index.refresh_configs([self.old.config_id])
        rows, tokens = [], []
        for i, old in enumerate(originals):
            args = (old.pk, '同名循环', 'actions=auto_attack\nactions+=/' +
                    ['bloodthirst', 'rampage', 'thunder_clap'][i])
            with patch.object(cmd, 'validate', return_value=[]):
                token = cmd.execute('preview', *args, '')['confirm']
                result = cmd.execute('submit', *args, token)
                self.assertEqual(result, cmd.execute('submit', *args, token))
            row = cmd.index.Result.objects.get(pk=result['new'])
            if not i:
                # 模拟升级前创建的专用循环，没有新报告键标记。
                batch = SimcSceneBatch.objects.get(key=f'{cmd.single.KEY}-{old.pk}')
                batch.coordinate.pop('scoped_key')
                batch.save()
                row.apl.validation_diagnostics = []
                row.apl.save()
                cmd.index.refresh_configs([old.config_id])
                self.assertEqual(row.apl.active_unique_key, 'system:global:ptr_result:warrior_fury')
            else:
                self.assertEqual(row.apl.active_unique_key, SimcApl.result_key(old.pk))
            self.complete(row)
            self.assertIn(old.pk, cmd.visible(), i)
            seal = cmd.execute('verify', old.pk, '', '', '')['confirm']
            cmd.execute('publish', old.pk, '', '', seal)
            rows.append(row)
            tokens.append(seal)

        cmd.index.refresh_configs([self.old.config_id])
        expected = {r.pk for r in rows} | {self.other.pk}
        self.assertEqual(cmd.visible(), expected)
        self.assertEqual(list(pub.apls.all()), [self.old.apl])
        base = 'branch=ptr&spec=warrior_fury&view=reference-apl'
        def page(extra):
            return reference_context(QueryDict(base + extra))
        for i, row in enumerate(rows):
            count = 8 if i == 2 else 1
            query = f'&targets={count}'
            for extra in (query + ('&hero=60' if not i else '&hero=61'),
                          query + f'&talent={row.talent_id}', f'&apl={row.apl_id}'):
                context = page(extra)
                html = render_to_string('portal/_simc_reference_workspace.html', context)
                self.assertEqual(context['apl'].id, row.apl_id)
                self.assertEqual(context['simulation_results'][0]['result_id'], row.pk)
                self.assertIn(row.task.apl_version.payload['content'], html)
                if 'apl=' not in extra:
                    self.assertIn('当前八目标方案使用的 APL' if count == 8 else '当前单体方案使用的 APL', html)
                self.assertTrue(all('apl=' not in x['url'] for x in context['scene_switches']))
            for pk in (originals[i].selection['source']['original'], originals[i].pk, row.pk):
                self.assertEqual(_resolve_public_reference_report(pk, True)[0].result_id, pk)
                with self.assertRaises(Http404):
                    _resolve_public_reference_report(pk, False)
        self.assertEqual(page('')['apl'].id, rows[0].apl_id)
        self.assertEqual(page('&hero=60&targets=8')['apl'].id, self.other.apl_id)
        for bad in ('&targets=8', '&hero=60', f'&talent={rows[0].talent_id}'):
            with self.assertRaises(Http404):
                page(f'&apl={rows[1].apl_id}' + bad)
        state = dict(prior=['原'], current=['新'], others=[x.pk for x in originals], rows={'另一项': {'id': 999}})
        with patch.object(simc_warlock9, 'published', return_value=state):
            entries = [SimpleNamespace(pk=r.pk, recommended=True, revision=('原',)) for r in rows + originals]
            entries.append(SimpleNamespace(pk=999, recommended=True, revision=('新',)))
            self.assertEqual(set(simc_warlock9.group_keys(entries)), {r.pk for r in rows} | {999})
        cmd.execute('rollback', originals[1].pk, '', '', tokens[1])
        cmd.index.refresh_configs([self.old.config_id])
        self.assertEqual(cmd.visible(), expected - {rows[1].pk} | {originals[1].pk})
        self.assertEqual(page('&hero=61&targets=8')['apl'].id, rows[2].apl_id)
        self.assertEqual(page('&hero=61&targets=1')['apl'].id, self.old.apl_id)
        self.assertEqual(cmd.execute('verify', self.old.pk, '', '', '')['confirm'], tokens[0])
        self.assertEqual(cmd.execute('submit', originals[1].pk, '', '', '')['new'], rows[1].pk)
        with self.assertRaises(Http404):
            page(f'&apl={rows[1].apl_id}')
        self.assertEqual(SimcApl.objects.filter(source=SimcApl.SOURCE_PTR_RESULT).count(), 3)

    def test_switch(self):
        def run(action, confirm=''):
            return cmd.execute(action, self.old.pk, '新循环', 'actions=auto_attack\nactions+=/bloodthirst', confirm)
        with patch.object(cmd, 'validate', return_value=[]):
            preview = run('preview')
            result = run('submit', preview['confirm'])
            self.assertEqual(result, run('submit', preview['confirm']))
        row = cmd.index.Result.objects.get(pk=result['new'])
        self.assertNotEqual(row.apl_id, self.old.apl_id)
        self.assertFalse(row.apl.is_selectable)
        from botend.dashboard.api.simc_workbench import SimcWorkbenchAPIView
        from botend.portal.simc_reference import _resolve_public_reference_report
        from botend.services.simc_reference import reference_context
        request = SimpleNamespace(user=self.user)
        view = SimcWorkbenchAPIView()
        self.assertEqual(view.get(request, 'apls', row.apl_id).status_code, 404)
        self.assertNotIn('新循环', view.get(request, 'apls').content.decode('utf8'))
        base = f'branch=ptr&spec={row.config.spec_key}&view=reference-apl'
        with self.assertRaises(Http404):
            reference_context(QueryDict(base + f'&apl={row.apl_id}'))
        self.complete(row)
        self.assertEqual(cmd.visible(), {self.old.pk, self.other.pk})
        report_run = row.task.simulation_runs.get()
        row.task.simulation_runs.update(input_hash='b' * 64)
        with self.assertRaisesRegex(ValueError, '领取输入'):
            run('verify')
        row.task.simulation_runs.update(input_hash=report_run.input_hash)
        token = run('verify')['confirm']
        with self.assertRaises(ValueError):
            run('publish', '错误')
        run('publish', token)
        run('publish', token)
        cmd.index.refresh_configs([row.config_id])
        self.assertEqual(cmd.visible(), {row.pk, self.other.pk})
        self.assertEqual(cmd.release.archived(self.old.pk).result.pk, self.old.pk)
        self.assertEqual(cmd.release.archived(self.first.pk).result.pk, self.first.pk)
        self.assertEqual(sim.public_results(row.config.spec_key, row.profile, row.talent, row.apl)[0]['result_id'], row.pk)
        for record in (self.first, self.old, row):
            entry, report = _resolve_public_reference_report(record.pk, True)
            self.assertEqual(entry.result.apl_id, record.apl_id)
            self.assertEqual(report.task_id, record.task_id)
            with self.assertRaises(Http404):
                _resolve_public_reference_report(record.pk, False)
        workspace = 'portal/_simc_reference_workspace.html'
        for extra in ('', f'&talent={row.talent_id}', f'&talent={row.talent_id}&apl={row.apl_id}'):
            query = QueryDict(base + '&targets=1' + extra)
            page = reference_context(query)
            html = render_to_string(workspace, page)
            self.assertIn('方案专用 APL', html)
            self.assertNotIn('ptr_result', html)
            self.assertEqual('当前单体方案使用的 APL' in html, 'apl' not in query)
            self.assertEqual('手动选择的参考 APL' in html, 'apl' in query)
            self.assertEqual(page['apl'].name, '新循环')
            self.assertEqual(page['apl'].content, row.task.apl_version.payload['content'])
            self.assertEqual(page['simulation_results'][0]['result_id'], row.pk)
            self.assertTrue(all('apl=' not in choice['url'] for choice in page['scene_switches']))
        with self.assertRaises(Http404):
            reference_context(QueryDict(base + f'&apl={row.apl_id}&targets=8'))
        other = reference_context(QueryDict(base + f'&targets=8&talent={row.talent_id}'))
        self.assertEqual(other['apl'].pk, self.old.apl_id)
        other_html = render_to_string(workspace, other)
        self.assertIn('当前天赋关联的默认 APL', other_html)
        self.assertNotIn('方案专用 APL', other_html)
        self.assertEqual(other['simulation_results'][0]['result_id'], self.other.pk)
        state = dict(prior=['原'], current=['新'], others=[self.old.pk], rows={'另一项': {'id': 999}})
        with patch.object(simc_warlock9, 'published', return_value=state):
            entries = [SimpleNamespace(pk=pk, recommended=True, revision=(revision,))
                       for pk, revision in [(self.old.pk, '原'), (row.pk, '原'), (999, '新')]]
            self.assertEqual(set(simc_warlock9.group_keys(entries)), {row.pk, 999})
        pub = SimcReferencePublication.objects.get(spec_key=row.config.spec_key)
        pub.apls.remove(self.old.apl)
        self.assertFalse(cmd.visible())
        self.assertIsNone(cmd.release.archived(self.old.pk))
        pub.apls.add(self.old.apl)
        cmd.index.refresh_configs([row.config_id])
        self.assertEqual(list(SimcReferencePublication.objects.get(spec_key=row.config.spec_key).apls.all()), [self.old.apl])
        run('rollback', token)
        self.assertEqual(cmd.visible(), {self.old.pk, self.other.pk})
        self.assertIsNone(cmd.release.archived(row.pk))
        self.assertEqual(reference_context(QueryDict(base + '&targets=1'))['apl'].pk, self.old.apl_id)

"""隔离任务回放，执行器响应与天赋元数据使用替身。"""
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase

from botend.models import SimcTalentString, WowTalentVersion, SimulationRun, SimcTask
from botend.services import simc_scene_selection as scenes
from botend.tests import test_simc_reference_simulations as fixtures


class SceneSelectionTests(TestCase):
    dispatch = fixtures.ReferenceSimulationTests.dispatch

    def setUp(self):
        fixtures.ReferenceSimulationTests.setUp(self)
        self.backend.game_build = '12.1.7.71423'
        self.backend.save()
        for branch, build in [('retail', self.backend.game_build), ('ptr', '12.2.0.71509')]:
            WowTalentVersion.objects.update_or_create(key=branch, defaults=dict(
                branch=branch, current_build=build, is_active=True, status='active',
                is_default_simulator=branch == 'retail'))
        self.talent.hero_talent_names = ['Slayer']
        self.talent.save()
        self.alt = SimcTalentString.objects.create(name='备选', spec=self.config.spec_key, talent='other',
                                                  is_system=True, default_apl=self.apl, hero_talent_names=['Slayer'])
        self.publication.talents.add(self.alt)
        self.scene = self.config.settings.scenarios.first()
        from django.utils import timezone
        self.agent = scenes.SimcAgent.objects.create(backend=self.backend, host_identifier='scene',
            binary_available=True, status='online', last_seen_at=timezone.now(), current_version='a' * 40,
            capabilities=dict(scene_binary=dict(binary_revision='a' * 40, binary_sha256='b' * 64, binary_identity_status='ok',
                              dbc_build=self.backend.game_build, ptr_dbc_build='12.2.0.71509')))
        self.version = scenes.identity(self.config)

    def step(self, action='run', **kwargs):
        with patch.object(scenes, 'verify_code', return_value=(60, {1: 1})), patch.object(
                scenes.TalentMetadataProvider, 'get_decoder_node_list', return_value=[]):
            return scenes.advance(self.config.pk, self.scene.pk, self.profile.pk, self.apl.pk,
                                  self.talent.pk, user_id=self.user.pk, action=action, **kwargs)


    def test_stage_5ed_reference_uses_original_ids_and_only_blocks_while_pending(self):
        from botend.management.commands import rerun_simc_5ed as stage
        from botend.services import simc_5ed as current
        pub, _ = self.prepare_ptr()
        self.backend.current_version = current.REV
        self.backend.save()
        self.template.content = Path('LMonitor/simc_template.txt').read_text(encoding='utf-8')
        self.template.save()
        version = dict(self.version, agent=13, revision=current.REV, patch=current.PATCH, ptr=True)
        snap = scenes.sim.snapshot(self.config, self.profile, self.talent, self.apl, self.scene)
        src = scenes.Result.objects.create(config=self.config, scenario=self.scene, profile=self.profile,
            talent=self.talent, apl=self.apl, requested_by_id=self.user.pk, signature='0' * 64, snapshot=snap)
        token = current.fingerprint(self.profile, self.talent, self.apl)
        scenes.SimcSceneBatch.objects.create(key=current.KEY, name='凭据', coordinate={'active': True},
            plan=dict(chain=current.CHAIN, bindings={token: []}))
        payload = current.tasks._build_apl_payload(self.apl, self.talent)
        with patch.multiple(stage.src, BACKEND=self.backend.pk, TEMPLATE=self.template.pk), patch.object(
                current.tasks, 'current_validation_identity', return_value=(current.REV, self.backend.game_build)):
            result = stage.submit(src, snap, payload, version)
        self.assertEqual(result.talent_id, src.talent_id)
        self.assertNotEqual(src.signature, result.signature)
        self.assertFalse(result.selection['winner'])
        scenes.SimcSceneBatch.objects.create(key=current.REFERENCE, name='新版', plan=dict(identity=version),
            coordinate=dict(ids={str(src.pk): result.pk}))
        self.assertTrue(current.in_flight(self.backend))
        SimcTask.objects.filter(pk=result.task_id).update(current_status=2)
        self.assertFalse(current.in_flight(self.backend))

    def test_published_tank_lower_row_keeps_its_own_talent(self):
        from types import SimpleNamespace as Obj
        from urllib.parse import parse_qs, urlsplit
        from botend.services import simc_reference_rankings as ranking, simc_5ed
        self.prepare_ptr()
        self.config.spec_key = 'deathknight_blood'

        def row(n):
            return Obj(config=self.config, config_id=self.config.pk, pk=n, signature=str(n)*64,
                       profile=self.profile, profile_id=self.profile.pk, talent_id=n, talent=self.talent,
                       apl=self.apl, apl_id=self.apl.pk, talent_display_name='萨莱因', hero='萨莱因',
                       has_report=True, recommended=True, dps=100*n, revision=(simc_5ed.REV, 'abc', '71601'),
                       current_scenario=self.scene, snapshot={'simulation_params': scenes.sim.scenario_simulation_params(self.scene)})
        low, high = row(1), row(2)
        with patch.object(ranking, '_current_cohorts', return_value=[[high, low]]):
            board = ranking.ranking_page_context(self.config, low.signature, 'spec')
        self.assertEqual(board['current']['dps'], 100)
        self.assertEqual(board['scene_signatures'][self.scene.pk], low.signature)
        for url in [board['return_url'], *board['current']['resource_links'].values()]:
            params = parse_qs(urlsplit(url).query)
            self.assertEqual(params['talent'], ['1'])
            self.assertEqual(params['scenario'], [str(self.scene.pk)])

    def test_publication_final_ids(self):
        from types import SimpleNamespace
        from botend.management.commands.publish_simc_5ed import mapping
        ids = {str(n): 1000+n for n in range(152)}
        prior = {str(n): 1000+n for n in range(75)}
        fresh = {str(n): 2000+n for n in range(75)}
        base = SimpleNamespace(coordinate=dict(ids=ids))
        eight = SimpleNamespace(coordinate=dict(ids=fresh), plan=dict(replaces=prior))
        self.assertEqual(mapping(base, eight), {**ids, **fresh})
        fresh['1'] = ids['1']
        with self.assertRaises(ValueError):
            mapping(base, eight)

    def test_warlock9_mysql_error_projection(self):
        import json
        from unittest.mock import MagicMock
        from botend.management.commands.warlock9 import summaries_match

        native = dict(valid=True, dps=1736241.4263260204, dps_error=1021.1134026465969, samples=9999)
        text = json.dumps(native)
        original = dict(native, receipt='proof')
        stored = dict(original, dps_error=1021.1134026465968)
        db = MagicMock(vendor='mysql', mysql_is_mariadb=False)
        cursor = db.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (json.dumps(stored),)
        self.assertTrue(summaries_match(text, stored, native, 'proof', db))
        cursor.execute.assert_called_once_with('SELECT CAST(CAST(%s AS JSON) AS CHAR)', [json.dumps(original)])
        for change in (dict(dps_error=1021.1134026465967), dict(dps=1736241.4263260206),
                       dict(receipt='other'), dict(samples=9998)):
            self.assertFalse(summaries_match(text, dict(stored, **change), native, 'proof', db))
        self.assertFalse(summaries_match(json.dumps(dict(native, dps_error=stored['dps_error'])),
                                         stored, native, 'proof', db))
        db.vendor = 'sqlite'
        self.assertFalse(summaries_match(text, stored, native, 'proof', db))
        self.assertTrue(summaries_match(text, original, native, 'proof', db))

    def test_warlock9_shared_queue(self):
        from botend.management.commands.warlock9 import check_iterations

        for total in range(10000, 10004):
            sim = dict(options=dict(threads=4, iterations=total),
                       statistics=dict(simulation_length=dict(count=total-4)))
            self.assertEqual(check_iterations(sim, total-4), total)
            with self.assertRaises(ValueError):
                check_iterations(sim, total-1)
        sim['options']['iterations'] = 10004
        sim['statistics']['simulation_length']['count'] = 10000
        with self.assertRaises(ValueError):
            check_iterations(sim, 10000)

    def test_warlock9_release_only_signed_local_and_two_hop_archive(self):
        from types import SimpleNamespace
        from django.http import Http404
        from django.utils import timezone
        from botend.management.commands import warlock9 as cmd, rerun_simc_5ed as stage
        from botend.portal.simc_reference import _resolve_public_reference_report as report
        from botend.services import simc_warlock9 as wl
        from unittest.mock import mock_open

        access, _ = self.prepare_ptr()
        self.template.content = Path('LMonitor/simc_template.txt').read_text(encoding='utf-8')
        self.template.save()
        version = dict(self.version, agent=self.agent.pk, revision=cmd.compat.REV, patch=cmd.compat.PATCH, ptr=True)
        payload = stage.tasks._build_apl_payload(self.apl, self.talent)
        snapshot = scenes.sim.snapshot(self.config, self.profile, self.talent, self.apl, self.scene)
        original = scenes.Result(config=self.config, scenario=self.scene, profile=self.profile, talent=self.talent,
                                 apl=self.apl, requested_by_id=self.user.pk)
        with patch.multiple(stage.src, BACKEND=self.backend.pk, TEMPLATE=self.template.pk), patch.object(
                stage.tasks, 'current_validation_identity', return_value=(self.backend.current_version, self.backend.game_build)):
            first = stage.submit(original, snapshot, payload, version)
            old = stage.submit(first, snapshot, payload, version)
        for row in [first, old]:
            SimcTask.objects.filter(pk=row.task_id).update(current_status=2)
            run = SimulationRun.objects.create(task=row.task, sequence=1, status='completed', lease_agent=self.agent)
            row.task.artifacts.create(run=run, artifact_type='html_report', file_path='old.html')
            row.selection['winner'] = True
            scenes.Result.objects.filter(pk=row.pk).update(status='completed', dps=3000, selection=row.selection)
            row.refresh_from_db()
        cmd.Batch.objects.create(key=cmd.compat.PUBLIC, name='原榜', plan={}, coordinate=dict(active=True,
            ids={str(first.pk): old.pk}, archive={str(first.pk): cmd.compat.seal(first)}))
        engine = dict(version, agent=None, build=cmd.src.BUILD, sha256=wl.BINARY, patch=cmd.variant.PATCH['backend'][1],
                      build_log=wl.BUILD_LOG, ledger=wl.LEDGER, executor='local', chain=cmd.compat.CHAIN)
        now = timezone.now()
        with patch.object(Path, 'mkdir'), patch.object(Path, 'open', mock_open()):
            item = cmd.register(old, engine, (b'html', b'json', now, now, dict(valid=True, dps=2000), 'input'))
        local = scenes.Result.objects.get(pk=item['id'])
        local.selection['winner'] = True
        scenes.Result.objects.filter(pk=local.pk).update(selection=local.selection)
        self.assertEqual(local.task.execution_owner, 'local')
        self.assertIsNone(local.task.simulation_runs.get().lease_agent_id)
        cmd.index.refresh_configs([self.config.pk])
        report(old.pk, True)
        with self.assertRaises(Http404):
            report(local.pk, True)
        slots = {old.pk: (old.talent_id, old.scenario_id, old.profile_id, old.apl_id)}
        state = dict(active=True, identity=engine, rows={str(old.pk): item}, others=list(range(10000, 10144)),
                     prior=[version['revision'], version['sha256'], version['build']],
                     current=[engine['revision'], engine['sha256'], engine['build']])
        state['receipt'] = wl.seal({k: v for k, v in state.items() if k != 'active'})
        record = cmd.Batch.objects.create(key=wl.KEY, name='复算', plan={}, coordinate=state)
        with patch.object(wl, 'SLOTS', slots):
            cmd.index.refresh_configs([self.config.pk])
            self.assertEqual(cmd.src._read_queryset().get(config=self.config).result_id, local.pk)
            for row in (first, old, local):
                self.assertEqual(report(row.pk, True)[0].result.pk, row.pk)
            cohorts = cmd.rankings._comparable_groups([
                SimpleNamespace(pk=pk, revision=tuple(rev), recommended=True)
                for pk, rev in [(10000, state['prior']), (local.pk, state['current']), (99999, state['current'])]])
            self.assertEqual([[r.pk for r in group] for group in cohorts], [[10000, local.pk], [99999]])
            run = local.task.simulation_runs.get()
            SimulationRun.objects.filter(pk=run.pk).update(input_hash='x'*64)
            with self.assertRaises(Http404):
                report(local.pk, True)
            SimulationRun.objects.filter(pk=run.pk).update(input_hash=item['input'])
            access.talents.remove(self.talent)
            for row in (first, old, local):
                with self.assertRaises(Http404):
                    report(row.pk, True)
            access.talents.add(self.talent)
            record.coordinate['active'] = False
            record.save()
            cmd.index.refresh_configs([self.config.pk])
            self.assertEqual(cmd.src._read_queryset().get(config=self.config).result_id, old.pk)
            report(first.pk, True)
            with self.assertRaises(Http404):
                report(local.pk, True)

    def test_publication_switch(self):
        from django.http import Http404
        from django.template.loader import render_to_string
        from botend.management.commands import publish_simc_5ed as pub
        from botend.portal.simc_reference import _resolve_public_reference_report as report
        from botend.services.simc_reference import reference_context
        from botend.services.simc_composer import SIMC_RAID_BUFF_VALUES, PTR_REFERENCE_4PC
        from botend.services.simc_result_analysis import reference_report_context

        self.talent.talent = 'C' * 60
        self.talent.save()
        access, _ = self.prepare_ptr()
        self.template.content = Path('LMonitor/simc_template.txt').read_text(encoding='utf-8')
        self.template.save()
        eight = self.config.settings.scenarios.last()
        before = dict(desired_targets=8, max_time=120, iterations=10000,
                      raid_buffs=list(SIMC_RAID_BUFF_VALUES), use_class_raid_buff=False, extra_options=[PTR_REFERENCE_4PC])
        eight.simulation_params = before
        eight.save()
        version = dict(self.version, agent=self.agent.pk, revision=pub.compat.REV, patch=pub.compat.PATCH, ptr=True)
        payload = pub.stage.tasks._build_apl_payload(self.apl, self.talent)
        changed = dict(payload, content='actions=/bloodthirst\nactions+=/execute\n')
        original = scenes.Result(config=self.config, scenario=eight, profile=self.profile, talent=self.talent,
                                 apl=self.apl, requested_by_id=self.user.pk)
        snap = scenes.sim.snapshot(self.config, self.profile, self.talent, self.apl, eight)
        after = scenes.sim.ptr_combat_params(before)
        from botend.services.simc_run_control import build_frozen_run_input, _output_filename
        from hashlib import sha256

        def finish(row, dps):
            SimcTask.objects.filter(pk=row.task_id).update(current_status=2)
            run = SimulationRun.objects.create(task=row.task, sequence=1, status='completed',
                                                lease_agent=self.agent)
            code, _ = build_frozen_run_input(row.task, run, _output_filename(run), enrich_hero=False, scene_strict=True)
            run.input_hash = sha256(code.encode()).hexdigest()
            run.resource_manifest = dict(scene_claim=version, scene_strict=True)
            run.result_summary = dict(valid=True, dps=dps, scene_sha256=version['sha256'],
                simc_identity=dict(revision=version['revision'], build=version['build'], ptr=True))
            run.save()
            row.task.artifacts.create(run=run, artifact_type='html_report', file_path='example.html',
                                      file_size=10, content_hash='c'*64)
            scenes.Result.objects.filter(pk=row.pk).update(status='completed', dps=dps, selection=row.selection)
            row.refresh_from_db()

        with patch.multiple(pub.src, BACKEND=self.backend.pk, TEMPLATE=self.template.pk), patch.object(
                pub.stage.tasks, 'current_validation_identity', return_value=(self.backend.current_version, self.backend.game_build)):
            old = pub.stage.submit(original, snap, payload, version)
            old.selection = None
            finish(old, 9999)
            revised = dict(snap, simulation_params=scenes.sim.ptr_combat_params(snap['simulation_params']), resources=dict(snap['resources']))
            revised['resources']['apl'] = [self.apl.pk, pub.stage.tasks._compute_content_hash(changed)]
            new = pub.stage.submit(old, revised, changed, version, pub.compat.REFERENCE8)
            finish(new, 8000)
        slots = {str(old.pk): (old, revised, changed)}
        ids = {str(old.pk): new.pk}
        with patch.multiple(pub.src, BACKEND=self.backend.pk, TEMPLATE=self.template.pk):
            self.assertEqual(pub.evidence(slots, ids, version, False)[0], [new])
            with self.assertRaises(ValueError):
                pub.evidence(slots, ids, dict(version, sha256='d'*64), False)
        configs = [self.config.pk]
        pub.index.refresh_configs(configs)
        report(old.pk, True)
        receipt = pub.Batch.objects.create(key=pub.compat.PUBLIC, name='测试', plan=dict(before=before, after=after),
            coordinate=dict(active=False, ids={str(old.pk): new.pk}, archive={str(old.pk): pub.compat.seal(old)}))
        with patch.object(pub.compat, 'revised', return_value=changed):
            pub.switch(receipt, [new], eight, configs, True)
            pub.index.refresh_configs(configs)
            self.assertEqual(pub.src._read_queryset().get(config=self.config).result_id, new.pk)
            for result, label in ((old, '全团队增益'), (new, '嗜血')):
                row = report(result.pk, True)[0].result
                context = reference_report_context(row, '', '')['meta']
                self.assertIn(label, context['conditions'])
                html = render_to_string('portal/simc_reference_report.html', {'meta': context})
                self.assertIn('8 目标 · 120 秒', html)
                self.assertNotIn('8 目标 · 120 秒 · 8 目标', html)
            page = reference_context(dict(branch='ptr', spec=self.config.spec_key, targets='8', view='reference-apl'))
            self.assertTrue(page['recommendation'])
            self.assertEqual(page['apl'].content, changed['content'])
            with self.assertRaises(Http404):
                report(old.pk, False)
            access.talents.remove(self.talent)
            with self.assertRaises(Http404):
                report(old.pk, True)
            access.talents.add(self.talent)
            pub.switch(receipt, [new], eight, configs, False)
        report(old.pk, True)
        with self.assertRaises(Http404):
            report(new.pk, True)
        eight.refresh_from_db()
        self.assertEqual(eight.simulation_params, before)

    def test_ptr_eight_target_policy_and_old_snapshot(self):
        from botend.dashboard.simc_reference_results import ScenarioForm
        from botend.services.simc_composer import SIMC_RAID_BUFF_VALUES, PTR_REFERENCE_4PC
        from botend.services.simc_ptr_reference_refresh import scene_params
        self.prepare_ptr()
        eight = self.config.settings.scenarios.last()
        old = dict(desired_targets=8, max_time=120, iterations=10000, raid_buffs=list(SIMC_RAID_BUFF_VALUES),
                   use_class_raid_buff=False, extra_options=[PTR_REFERENCE_4PC], vary_combat_length=0)
        eight.simulation_params = old
        eight.save()
        expected = dict(old, raid_buffs=['bloodlust'], use_class_raid_buff=True)
        self.assertEqual(scene_params(old), expected)
        self.assertEqual(scenes.sim.ptr_combat_params(dict(old, max_time=90)), dict(old, max_time=90))
        self.assertEqual(scenes.sim.execution_params(self.scene), scenes.sim.scenario_simulation_params(self.scene))
        args = self.config, self.profile, self.talent, self.apl, eight
        before = scenes.sim.snapshot(*args)
        self.assertEqual(before['simulation_params']['raid_buffs'], old['raid_buffs'])
        self.assertEqual(scenes.sim.scenario_for_snapshot(self.config, before), eight)
        self.assertEqual(scenes.sim.execution_snapshot(*args)['simulation_params'], dict(expected, fight_style='Patchwerk'))
        form = ScenarioForm(dict(name='八目标', desired_targets=8, max_time=120, iterations=10000,
                                 is_enabled=True), instance=eight)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.instance.simulation_params, expected)
        eight.refresh_from_db()
        self.assertEqual(eight.simulation_params, old)

    def test_ptr_eight_target_replacement(self):
        from botend.management.commands import rerun_simc_5ed as stage
        from botend.services import simc_5ed as current
        from botend.services.simc_composer import SIMC_RAID_BUFF_VALUES, PTR_REFERENCE_4PC
        from copy import copy
        self.talent.talent = 'C' * 60
        self.talent.save()
        self.prepare_ptr()
        self.template.content = Path('LMonitor/simc_template.txt').read_text(encoding='utf-8')
        self.template.save()
        eight = self.config.settings.scenarios.last()
        eight.simulation_params = dict(desired_targets=8, max_time=120, iterations=10000,
            raid_buffs=list(SIMC_RAID_BUFF_VALUES), use_class_raid_buff=False, extra_options=[PTR_REFERENCE_4PC])
        eight.save()
        version = dict(self.version, agent=13, revision=current.REV, patch=current.PATCH, ptr=True)
        payload = current.tasks._build_apl_payload(self.apl, self.talent)
        args = self.config, self.profile, self.talent, self.apl
        snap = scenes.sim.snapshot(*args, eight)
        self.scene.simulation_params = dict(eight.simulation_params, desired_targets=1, max_time=300)
        single = scenes.sim.snapshot(*args, self.scene)
        src = scenes.Result(config=self.config, profile=self.profile, talent=self.talent,
                            apl=self.apl, requested_by_id=self.user.pk, signature='0' * 64)
        slots, ids = {}, {}
        with patch.multiple(stage.src, BACKEND=self.backend.pk, TEMPLATE=self.template.pk), patch.object(
                current.tasks, 'current_validation_identity', return_value=(self.backend.current_version, self.backend.game_build)):
            for i in range(152):
                r = copy(src)
                r.pk = 10000 + i
                r.scenario = eight if i < 75 else self.scene
                frozen = snap if i < 75 else single
                slots[str(r.pk)] = (r, frozen, payload)
                ids[str(r.pk)] = stage.submit(r, frozen, payload, version).pk
            parent = scenes.SimcSceneBatch.objects.create(pk=312, key=stage.KEY, name='旧批',
                plan=stage.planned(slots, version), coordinate=dict(active=False, ids=ids, retries=[]))
            rows = list(stage.src.originals().filter(pk__in=ids.values()).order_by('pk'))
            SimcTask.objects.filter(pk=rows[0].task_id).update(current_status=1)
            SimulationRun.objects.create(task=rows[1].task, sequence=1, status='pending')
            SimcTask.objects.filter(pk=rows[2].task_id).update(current_status=2)
            with patch.object(stage, 'reference_plan', return_value=slots):
                def run(action, token='', batch=None):
                    return stage.references(action, version, batch, token, replace=True)
                token = run('preview')['confirm']
                with self.assertRaises(ValueError):
                    run('withdraw', 'wrong')
                self.assertEqual(len(run('withdraw', token)['cancelled']), 72)
                self.assertFalse(run('withdraw', token)['cancelled'])
                self.assertEqual(stage.references('retry', version, parent, stage.hash_of(parent.plan))['counts'],
                                 {'submitted': 77})
                queued = run('queue', token)
                self.assertEqual(len(queued['ids']), 75)
                new = scenes.SimcSceneBatch.objects.get(key=current.REFERENCE8)
                self.assertEqual(queued, run('queue', token, new))
                first = stage.src.originals().get(pk=next(iter(queued['ids'].values())))
                self.assertEqual(first.task.simulation_params, scenes.sim.ptr_combat_params(snap['simulation_params']))
                from botend.services.simc_run_control import build_frozen_run_input, _output_filename
                from hashlib import sha256
                single_task = rows[-1].task
                run1 = SimulationRun.objects.create(task=single_task, sequence=1, status='completed')
                code1, _ = build_frozen_run_input(single_task, run1, _output_filename(run1),
                                                  enrich_hero=False, scene_strict=True)
                run1.input_hash = sha256(code1.encode()).hexdigest()
                stage.compose8(single_task, 'warrior_fury', run1, single=True)
                self.assertEqual(sum(line.startswith('override.') and line.endswith('=1')
                                     for line in code1.splitlines()), 11)
                run8 = SimulationRun.objects.create(task=first.task, sequence=1, status='completed')
                code, _ = build_frozen_run_input(first.task, run8, _output_filename(run8),
                                                 enrich_hero=False, scene_strict=True)
                self.assertIn('override.battle_shout=1', code)
                self.assertIn('override.bloodlust=1', code)
                self.assertEqual(code.count('override.'), 11)
                self.assertIn('set_bonus=midnight_season_3_4pc=1', code)
                with self.assertRaises(ValueError):
                    current.check_reference8_input(code, 'warlock_destruction')
                with self.assertRaises(ValueError):
                    stage.compose8(first.task, 'warrior_fury', run8)
                run8.input_hash = sha256(code.encode()).hexdigest()
                stage.compose8(first.task, 'warrior_fury', run8)
                self.assertFalse(set(queued['ids'].values()) & set(ids.values()))
                self.assertEqual(SimcTask.objects.filter(current_status=5).count(), 72)
                self.assertTrue(stage.src.originals().filter(pk=rows[0].pk, snapshot=snap).exists())

    def test_release_71601_manifest(self):
        from botend.services import simc_release_71601 as release
        items = release.manifest()
        self.assertEqual(len({i['code'] for i in items.values()}), 103)
        self.assertEqual(sum(i['before'] != i['after'] for i in items.values()), 12)
        self.assertEqual(sum(i['original'] != release.digest(i['code']) for i in items.values()), 44)
        # 以原报告冻结的显式动作校验，HTML 导出可能省略首个斜杠或整个惩戒循环。
        frozen = "\n".join(f"{n} {items[n]['before']}" for n in sorted(items))
        self.assertEqual(release.digest(frozen), '684c27f48f6ba82ce20f58ace61aa67ab38c36fcbf8f0a6f1cf619dd7ea96c25')
        for item in items.values():
            if item['apl'] in (275, 292, 295, 302):
                self.assertEqual(item['after'], item['before'])
        for n in (5910, 5911, 5997, 6155, 8357):
            self.assertNotEqual(items[n]['original'], release.digest(items[n]['code']))

    def test_release_private_dispatch_publication_and_rebuild(self):
        self._release_flow(owned=False)

    def test_release_owned_public_baseline(self):
        self._release_flow(owned=True)

    def test_release_owned_archive_only_visible_pair(self):
        from botend.services import simc_release_71601 as release
        from botend.services.simc_reference_rankings import _read_queryset
        from botend.portal.simc_reference import _resolve_public_reference_report
        from django.http import Http404

        pub, _ = self.prepare_ptr()
        self.talent.is_system = False
        self.talent.owner_user_id = self.user.pk
        self.talent.use_ptr = True
        self.talent.save()
        pair = {}
        for scene in self.config.settings.scenarios.all()[:2]:
            result = scenes.Result.objects.create(config=self.config, scenario=scene, profile=self.profile,
                talent=self.talent, apl=self.apl, requested_by_id=self.user.pk, signature=str(len(pair)) * 64,
                snapshot=scenes.sim.snapshot(self.config, self.profile, self.talent, self.apl, scene))
            pair[result.pk] = scene.pk
        first, second = pair
        fixtures.ReferenceSimulationTests.complete(self)
        for result in scenes.Result.objects.filter(pk__in=pair):
            result.task.artifacts.create(run=result.task.simulation_runs.get(), artifact_type='html_report', file_path='old')
        scenes.refresh_configs([self.config.pk])
        item = dict(spec=self.config.spec_key, profile=self.profile.pk, apl=self.apl.pk, code=self.talent.talent)
        with patch.multiple(release, OWNED_REPORT=second, OWNED_TALENT=self.talent.pk,
                            OWNER=self.user.pk, OWNED_SCENES=pair), patch.object(
                release, 'manifest', return_value={second: item}):
            self.assertEqual(release._owned_archive(_read_queryset().exclude(result_id=first), item), [second])
            archive = release._owned_archive(_read_queryset(), item)
            self.assertEqual(archive, [first, second])
            _read_queryset().filter(result_id__in=pair).update(is_current=False)
            with patch.object(release, 'published', return_value=dict(archive=archive)):
                for pk in pair:
                    self.assertEqual(_resolve_public_reference_report(pk, True)[0].result_id, pk)
                task_id = scenes.Result.objects.get(pk=first).task_id
                SimcTask.objects.filter(pk=task_id).update(user_id=self.user.pk + 1)
                with self.assertRaises(Http404):
                    _resolve_public_reference_report(first, True)
                SimcTask.objects.filter(pk=task_id).update(user_id=self.user.pk)
                pub.talents.remove(self.talent)
                for pk in pair:
                    with self.assertRaises(Http404):
                        _resolve_public_reference_report(pk, True)

    def _release_flow(self, owned):
        from botend.services import simc_release_71601 as release
        from botend.services.simc_reference_rankings import _read_queryset
        from botend.portal.simc_reference import _resolve_public_reference_report
        from django.http import Http404

        pub, content = self.prepare_ptr()
        if owned:
            self.talent.is_system = False
            self.talent.system_key = None
            self.talent.owner_user_id = self.user.pk
            self.talent.default_apl = None
            self.talent.use_ptr = True
            self.talent.save()
        self.template.content = Path('LMonitor/simc_template.txt').read_text(encoding='utf-8')
        self.template.save()
        self.agent.capabilities['native_patchset_sha256'] = release.PATCH
        self.agent.save()
        old = scenes.Result.objects.create(config=self.config, scenario=self.scene, profile=self.profile,
            talent=self.talent, apl=self.apl, requested_by_id=self.user.pk, signature='0' * 64,
            snapshot=scenes.sim.snapshot(self.config, self.profile, self.talent, self.apl, self.scene))
        fixtures.ReferenceSimulationTests.complete(self, dps=9999999)
        old.refresh_from_db()
        old.task.artifacts.create(run=old.task.simulation_runs.get(), artifact_type='html_report', file_path='old')
        scenes.refresh_configs([self.config.pk])
        self.assertEqual(_read_queryset().get(config=self.config).result_id, old.pk)
        item = dict(spec=self.config.spec_key, tree=60, profile=self.profile.pk, talent=self.talent.pk,
                    original=release.digest(self.talent.talent), code='C' * 45, apl=self.apl.pk,
                    targets=1, scenario=self.scene.pk, before=release.actions(content), after=release.actions(content))
        if owned:
            self.enterContext(patch.object(release, 'OWNED_SCENES', {old.pk: self.scene.pk}))
            item['code'] = self.talent.talent
            with self.assertRaisesRegex(ValueError, '不是无归属系统资源'):
                release.inputs(old, item)
            for key, value in [('OWNED_REPORT', old.pk), ('OWNED_TALENT', self.talent.pk), ('OWNER', self.user.pk)]:
                self.enterContext(patch.object(release, key, value))
        with patch.multiple(release, AGENT=self.agent.pk, SETTINGS=self.config.settings_id,
                            TEMPLATE=self.template.pk, BACKEND=self.backend.pk, REV=self.backend.current_version,
                            BUILD=self.version['build']), patch.object(release, 'manifest', return_value={old.pk: item}), \
                patch.object(release, 'check_codes'):
            with self.assertRaisesRegex(ValueError, '原循环或修订循环不一致'):
                release.inputs(old, dict(item, before=release.actions('')))
            if owned:
                pub.talents.remove(old.talent)
                with self.assertRaisesRegex(ValueError, '原公开天赋'):
                    release.execute('precheck')
                pub.talents.add(old.talent)
                scenes.refresh_configs([self.config.pk])
                with patch.object(release, 'OWNER', self.user.pk + 1):
                    with self.assertRaisesRegex(ValueError, '原公开天赋'):
                        release.execute('precheck')
            self.assertIsNone(release.execute('precheck')['identity'])
            version = release.execute()['identity']
            self.assertFalse(scenes.SimcSceneBatch.objects.exists())
            with self.assertRaises(ValueError):
                release.execute('queue', self.user.pk, 'f' * 64)
            args = (self.user.pk, version['sha256'])
            ids = release.execute('queue', *args)['reports']
            self.assertEqual(release.execute('queue', *args)['reports'], ids)
            scenes.Result.objects.filter(pk=ids[0]).update(status='failed', error='模拟失败')
            retried = release.execute('retry', *args)['reports']
            self.assertNotEqual(ids, retried)
            self.assertEqual(retried, release.execute('retry', *args)['reports'])
            self.assertEqual(scenes.Result.objects.get(pk=ids[0]).status, 'failed')
            ids = retried
            if owned:
                pub.apls.remove(self.apl)
                with self.assertRaisesRegex(ValueError, '原公开天赋'):
                    release.release_snapshot(scenes.Result.objects.get(pk=ids[0]), self.scene)
                pub.apls.add(self.apl)
                scenes.refresh_configs([self.config.pk])
            self.dispatch()
            row = scenes.Result.objects.get(pk=ids[0])
            self.assertEqual(row.status, 'submitted', row.error)
            self.assertEqual(row.task.talent_version.payload['talent'], item['code'])
            self.assertEqual(row.task.apl_version.payload['content'], content)
            self.assertFalse(row.talent.is_selectable)
            self.assertEqual(row.snapshot['simulation_params']['iterations'], 10000)
            with self.assertRaisesRegex(ValueError, '缺少合格'):
                release.execute('publish', *args)
            SimcTask.objects.filter(pk=row.task_id).update(current_status=2)
            claim = scenes.measured_claim(self.agent, True)
            run = SimulationRun.objects.create(task=row.task, sequence=1, status='completed', lease_agent=self.agent,
                resource_manifest=dict(scene_claim=claim, scene_strict=True), result_summary=dict(
                    valid=True, dps=100, scene_sha256=version['sha256'], simc_identity=scenes.observed_version(version)))
            row.task.artifacts.create(run=run, artifact_type='html_report', file_size=100,
                                      content_hash='c' * 64, file_path='new')
            scenes.sim.maintain_simulations()
            with self.assertRaises(Http404):
                _resolve_public_reference_report(row.pk, True)
            self.assertFalse(scenes.verified_run(dict(claim, patch='d' * 64), self.agent.pk, run.result_summary, version))
            self.assertTrue(release.execute('verify', *args)['verified'])
            self.assertFalse(pub.talents.filter(pk=row.talent_id).exists())
            release.execute('publish', *args)
            release.execute('publish', *args)
            scenes.refresh_configs([self.config.pk])
            self.assertEqual(_read_queryset().get(config=self.config).result_id, row.pk)
            from botend.services.simc_reference_rankings import leaderboard
            from botend.services.simc_reference import reference_context
            for scope in ('overall', 'spec'):
                board = leaderboard(self.config, row.signature, scope)
                self.assertEqual([e['dps'] for e in board['entries']], [100])
            ctx = reference_context(dict(spec=self.config.spec_key, branch='ptr', targets='1',
                                         view='reference-equipment'))
            self.assertEqual(ctx['talent'].pk, row.talent_id)
            self.assertEqual(ctx['simulation_results'][0]['result_id'], row.pk)
            if owned:
                self.assertNotEqual(row.talent_id, old.talent_id)
                self.assertTrue(row.talent.is_system)
                self.assertIsNone(row.talent.owner_user_id)
                self.assertEqual(row.talent.default_apl_id, self.apl.pk)
                self.talent.refresh_from_db()
                self.assertFalse(self.talent.is_system)
                self.assertIsNone(self.talent.default_apl_id)
                self.assertEqual(self.talent.owner_user_id, self.user.pk)
                for owner in (None, self.user.pk + 1):
                    SimcTalentString.objects.filter(pk=old.talent_id).update(owner_user_id=owner)
                    with self.assertRaises(Http404):
                        _resolve_public_reference_report(old.pk, True)
                SimcTalentString.objects.filter(pk=old.talent_id).update(owner_user_id=self.user.pk)
            self.assertEqual(_resolve_public_reference_report(old.pk, True)[0].result_id, old.pk)
            from copy import copy, deepcopy
            late = copy(old)
            late.snapshot = deepcopy(old.snapshot)
            self.assertTrue(release.previous_engine(late, self.scene, {}))
            self.assertFalse(release.previous_engine(late, self.config.settings.scenarios.last(), {}))
            late.pk = row.pk + 1
            late.selection = dict(winner=True, identity=dict(version, patch='d' * 64))
            self.assertTrue(release.previous_engine(late, self.scene, {}))
            late.selection['identity'] = dict(version, revision='c' * 40)
            self.assertFalse(release.previous_engine(late, self.scene, {}))
            late.pk = old.pk
            late.snapshot['resources']['template'][1] = 'new'
            self.assertFalse(release.previous_engine(late, self.scene, {}))
            pub.talents.remove(old.talent)
            with self.assertRaises(Http404):
                _resolve_public_reference_report(old.pk, True)
            pub.talents.add(old.talent)
            release.execute('rollback')
            self.assertEqual(_read_queryset().get(config=self.config).result_id, old.pk)
            self.assertFalse(pub.talents.filter(pk=row.talent_id).exists())

    def test_eight_target_screen(self):
        self.scene.simulation_params.update(desired_targets=8, max_time=120)
        self.scene.save()
        self.assertEqual(len(self.step()['queued']), 2)
        for row in scenes.Result.objects.filter(scenario=self.scene):
            params = row.snapshot['simulation_params']
            self.assertEqual((params['desired_targets'], params['max_time']), (8, 120))

    def finish(self, fail=False):
        self.dispatch()
        rows = scenes.Result.objects.filter(status='submitted')
        self.assertTrue(rows.exists(), list(scenes.Result.objects.values_list('error', flat=True)))
        for row in rows:
            if fail and row.talent_id == self.alt.pk:
                SimcTask.objects.filter(pk=row.task_id).update(current_status=3)
                continue
            SimcTask.objects.filter(pk=row.task_id).update(current_status=2)
            SimulationRun.objects.create(task=row.task, status='completed', lease_agent=self.agent,
                resource_manifest={'scene_claim': scenes.measured_claim(self.agent, self.config.use_ptr)},
                result_summary=dict(scene_sha256=self.version['sha256'],
                valid=True, dps=150 if row.talent_id == self.alt.pk else 100, simc_identity=scenes.observed_version(self.version)))
        scenes.sim.maintain_simulations()

    def test_active_branch_slots_do_not_fall_back_to_other_builds(self):
        self.assertEqual(WowTalentVersion.objects.get(is_default_simulator=True).key, 'retail')
        self.assertEqual(scenes.talent_version(False).current_build, self.backend.game_build)
        ptr = scenes.talent_version(True)
        self.assertFalse(ptr.is_default_simulator)
        self.assertEqual(ptr.current_build, '12.2.0.71509')
        WowTalentVersion.objects.create(key='ptr-staging', branch='ptr', is_active=True,
                                        status='active', current_build=ptr.current_build)
        for change in (dict(branch='retail'), dict(status='draft'), dict(is_active=False)):
            with self.subTest(change=change):
                WowTalentVersion.objects.filter(pk=ptr.pk).update(**change)
                with self.assertRaises(ValueError):
                    scenes.talent_version(True)
                ptr.save()

    def test_resume_and_publish(self):
        self.assertEqual(len(self.step('preview')['queued']), 2)
        self.assertFalse(scenes.Result.objects.exists())
        self.assertEqual(len(self.step()['queued']), 2)
        self.assertFalse(self.step()['queued'])
        self.finish(fail=True)
        self.assertFalse(self.step()['queued'])
        self.assertEqual(len(self.step(retry=True)['queued']), 1)
        self.finish()
        self.assertEqual(len(self.step()['queued']), 2)
        self.finish()
        self.assertFalse(self.config.ranking_entries.filter(is_current=True).exists())
        self.assertEqual(self.step('publish')['dps'], 150)
        self.assertEqual(self.step('publish')['status'], '已发布')
        self.assertEqual(self.config.ranking_entries.get(is_current=True).talent_id, self.alt.pk)
        self.assertEqual(scenes.Result.objects.count(), 5)
        from botend.services.simc_reference import reference_context
        params = dict(spec=self.config.spec_key, scenario=str(self.scene.pk))
        self.assertEqual(reference_context(params)['talent'], self.alt)
        self.assertEqual(reference_context(dict(params, talent=str(self.talent.pk)))['talent'], self.talent)
        self.backend.current_version = 'b' * 40
        self.backend.save()
        self.assertTrue(scenes.sim.public_results(self.config.spec_key, self.profile, self.alt, self.apl))
        self.step('rollback')
        self.assertFalse(self.config.ranking_entries.filter(is_current=True).exists())

    def test_short_names_keep_frozen_inputs_but_not_content_changes(self):
        from botend.services.simc_reference import _recommendation_caption
        from botend.services.simc_resource_names import scene_title, unique_title
        args = (self.config, self.profile, self.talent, self.apl, self.scene)
        original = scenes.sim.snapshot(*args)
        for resource in (self.profile, self.talent, self.apl):
            resource.snapshot_name = resource.name
            resource.name = '新短名'
        self.assertEqual(original, scenes.sim.snapshot(*args))
        self.apl.content += '\nactions+=/wait'
        self.assertNotEqual(original, scenes.sim.snapshot(*args))
        title = scene_title('天神御师', True, 1)
        self.assertEqual(unique_title(title, {title}), '天神御师 · PTR 单体 2')
        for label, short in [('世界之核 PTR · 首领 · 日志构建未知', '世界之核'),
                             ('站内统计 · 乌拉特克 · 5 个场地合计 18 份样本', '站内统计'),
                             ('PTR 限时 +16 · 全榜第 1 · 1 场', 'PTR 限时 +16')]:
            pick = dict(result__selection=dict(hero='天神御师', source=dict(label=label)))
            self.assertEqual(_recommendation_caption(pick, 'monk_windwalker'), '天神御师 · ' + short)

    def test_public_caption_uses_only_winner_source(self):
        from django.template.loader import render_to_string
        from botend.services.simc_reference import _recommendation_caption

        decision = dict(hero='艾露恩钦选者', baseline=1, finalists=[10],
                        source=dict(label='原方案 · [PTR 12.2] druid_balance 艾露恩钦选者 · 构建未知'),
                        warnings=['执行节点 1 使用 ' + 'e' * 40, '其他候选原生验证失败'])
        pick = dict(talent_id=1, result__selection=decision)
        html = render_to_string('portal/_simc_reference_workspace.html', dict(
            scene_filtered=True, recommendation=_recommendation_caption(pick, 'druid_balance')))
        self.assertIn('艾露恩钦选者 · [PTR 12.2] · 构建未知 · 仅原方案可用', html)
        for hidden in ('执行节点', 'e' * 40, '原生验证失败', 'druid_balance'):
            self.assertNotIn(hidden, html)
        decision.update(source=dict(label='[Icy Veins] 艾露恩钦选者 · 单体目标 - 艾露恩'), finalists=[10, 11])
        self.assertEqual(_recommendation_caption(pick, 'druid_balance'), '艾露恩钦选者 · [Icy Veins] · 单体目标')

    def test_caption_projects_frozen_guide_titles_without_queries(self):
        from copy import deepcopy
        from botend.services.simc_reference import _recommendation_caption

        cases = [
            ('deathknight_frost', '天启骑士',
             '[Icy Veins] 天启骑士 · ![](<https://static.icy-veins.com/images/wow/tools/hero-talents/'
             'rider-of-the-apocalypse.webp>) Rider of the Apocalypse Mythic+ Build · 27b0c44f',
             '[Icy Veins] · 大秘境'),
            ('rogue_outlaw', '命缚者', '[Icy Veins] 命缚者 · Fatebound AoE · 2da30df6', '[Icy Veins] · 范围伤害'),
            ('monk_windwalker', '天神御师',
             '[Icy Veins] 天神御师 · Windwalker Mythic+ - Conduit of the Celestials · db1bf95c',
             '[Icy Veins] · 大秘境'),
            ('hunter_marksmanship', '哨兵', '[Maxroll] 哨兵 · 团本 · 烈毒之渊 / 陵寝哨兵',
             '[Maxroll] · 团本 · 烈毒之渊 / 陵寝哨兵'),
            ('monk_brewmaster', '影踪派', '[Icy Veins] 影踪派 · 影踪派范围天赋 · 快速入门',
             '[Icy Veins] · 范围天赋 · 快速入门'),
            ('monk_brewmaster', '祥和宗师', '[Icy Veins] 祥和宗师 · Master of Harmony Single-Target/Raid Talents',
             '[Icy Veins] · 单体/团本'),
            ('monk_brewmaster', '影踪派', '[Icy Veins] 影踪派 · Shado-Pan Mythic+/AoE Talents',
             '[Icy Veins] · 大秘境/范围伤害'),
            ('demonhunter_devourer', '歼灭者', '[Icy Veins] 歼灭者 · Annihilator Assist · 快速入门',
             '[Icy Veins] · 战斗助手 · 快速入门'),
            ('rogue_outlaw', '命缚者', '原方案 · [Maxroll] 命缚者 · Fatebound Beginner Build · ' + 'f' * 64,
             '[Maxroll] · 入门 · 仅原方案可用'),
            ('monk_windwalker', '天神御师', '原方案 · [PTR 12.2] monk_windwalker 天神御师',
             '[PTR 12.2] · 仅原方案可用'),
            ('monk_windwalker', '天神御师', '站内统计 · 黑鸦堡垒 · 构建未知，限时未逐场核实',
             '站内统计 · 黑鸦堡垒 · 构建未知，限时未逐场核实'),
            ('rogue_outlaw', '命缚者', 'PTR 观测 · 难度 5 · 2 场', 'PTR 观测 · 难度 5 · 2 场'),
            ('rogue_outlaw', '命缚者', '[Icy Veins] 命缚者 · Fatebound Raid Build · 2da30df6 · 构建未知',
             '[Icy Veins] · 团本 · 构建未知'),
        ]
        for spec, hero, label, expected in cases:
            decision = dict(hero=hero, source=dict(label=label), baseline=1,
                            finalists=[1] if label.startswith('原方案') else [1, 2])
            pick = dict(talent_id=1, result__selection=decision)
            original = deepcopy(pick)
            with self.subTest(label=label), self.assertNumQueries(0):
                self.assertEqual(_recommendation_caption(pick, spec), hero + ' · ' + expected)
                self.assertEqual(pick, original)

        # 地名中的英雄同名词不是构筑标签。
        pick = dict(talent_id=2, result__selection=dict(hero='哨兵', source=dict(
            label='站内统计 · 哨兵山 · 构建未知', statistical=True)))
        self.assertEqual(_recommendation_caption(pick, 'hunter_marksmanship'), '哨兵 · 站内统计 · 哨兵山 · 构建未知')

    def test_latest_node_independent_from_metadata_and_previous_publication(self):
        from botend.services.simc_reference_rankings import _read_queryset
        for talent, code in ((self.talent, 'A' * 40), (self.alt, 'B' * 40)):
            talent.talent = code
            talent.save()
        self.step()
        self.finish()
        self.step()
        self.finish()
        result = self.step('publish')['result']
        # 同一节点在维护窗口内自动升级。旧报告继续按原版本展示，新任务必须实测。
        self.agent.current_version = 'c' * 40
        self.agent.capabilities['scene_binary'].update(binary_revision='c' * 40, binary_sha256='d' * 64,
                                                       dbc_build='12.1.7.71535')
        self.agent.save()
        self.version = scenes.identity(self.config)
        self.assertEqual(self.version['build'], '12.1.7.71535')
        self.assertEqual(self.version['talent_build'], '12.1.7.71423')
        q = _read_queryset().filter(result_id=result)
        self.assertEqual(q.get().recommended_build, '12.1.7.71423')
        with self.assertRaisesRegex(ValueError, '版本已变化'):
            self.step()
        with self.assertRaisesRegex(ValueError, '严格节点'):
            self.step(batch='新构建')
        run = self.step(batch='新构建', agent_id=self.agent.pk, agent_validation=True)
        self.assertEqual(len(run['queued']), 2)
        self.assertFalse(run['reused'])
        self.assertTrue(all(item['agent_probe'] for item in run['candidates']))
        self.assertTrue(q.exists())
        SimulationRun.objects.filter(task_id=scenes.Result.objects.get(pk=result).task_id).update(lease_agent=None)
        self.assertFalse(q.exists())

    def test_banner(self):
        from botend.controller.plugins.simc.SimcMonitor import SimcMonitor
        banner = 'SimulationCraft 1210-01 for World of Warcraft 12.1.7.71423 Live (git build midnight ' + 'a' * 40 + ')'
        self.assertEqual(SimcMonitor.validate_simulation_semantics(banner)['simc_identity'], scenes.observed_version(self.version))
        self.assertNotIn('simc_identity', SimcMonitor.validate_simulation_semantics(banner + '\n' + banner))

    def test_public_evidence_filters_and_ptr_separation(self):
        from botend.models import SpecRaidRanking, SpecDungeonRanking
        from botend.services.simc_scene_sources import sources
        code = 'A' * 40
        common = dict(season_id=7, class_name='Warrior', spec_name='Fury', character_name='回放',
                      dps=1, report_code='public', fight_id=3, talent_build_code=code)
        SpecRaidRanking.objects.create(**common, kill_time=1000, boss_id=2, boss_name='首领', difficulty=5)
        SpecDungeonRanking.objects.create(**common, dungeon_id=1, dungeon_name='副本', keystone_level=18)
        fight = dict(public=True, character='回放', report='public', fight=3, targets=1, kill=True, difficulty=5,
                     boss=2, primary_share=0.98)
        evidence = dict(spec=self.config.spec_key, build=self.version['build'], season=7, branch='live',
                        fights=[fight, dict(fight, targets=5, timed=True)])
        def read(n):
            return list(sources(self.config, n, evidence, self.version, []))
        self.assertEqual(read(1)[0][0], code)
        self.assertIn('+18', read(5)[0][1]['label'])
        fight['primary_share'] = 0.3
        self.assertFalse(read(1))
        self.config.use_ptr = True
        with self.assertRaises(ValueError):
            read(1)
        evidence['branch'] = 'ptr'
        self.version.update(ptr=True, build='12.2.0.71509')
        with self.assertRaises(ValueError):
            read(1)
        evidence['build'] = self.version['build']
        fight.update(primary_share=1, code='B' * 40)
        self.assertEqual(read(1)[0][0], fight['code'])
        fight['public'] = False
        self.assertFalse(read(1))
        batch = [None, None, type('Provider', (), {'resolved_version': WowTalentVersion(
            current_build=self.version['build'])})()]
        with patch('botend.services.simc_scene_sources.ranking_batch', return_value=batch), patch(
                'botend.services.simc_scene_sources.ranked_logs', return_value=[
                    dict(code=code, level=17, report='ptr', fight=7, rank=3)]):
            self.assertIn('第 3', read(5)[0][1]['label'])

    def test_complete_formal_results_reused_and_tie_keeps_baseline(self):
        self.step()
        self.finish()
        self.step()
        self.finish()
        row = scenes.Result.objects.get(talent=self.alt, selection__stage='final')
        run = row.task.simulation_runs.get()
        run.result_summary.update(dps=100.01, dps_error=0.2)
        run.save()
        row.dps = 100.01
        row.save()
        self.assertEqual(self.step('publish')['dps'], 100)
        self.assertFalse(self.step()['queued'])
        run.result_summary.pop('simc_identity')
        run.save()
        self.assertEqual(self.step('publish')['status'], '正式比较')

    def prepare_ptr(self):
        from hashlib import sha256
        from botend.models import SimcApl, SimcReferencePublication
        st = scenes.sim.initialize_settings(use_ptr=True)
        st.backend, st.template = self.backend, self.template
        st.save()
        self.config = scenes.Config.objects.create(settings=st, spec_key='warrior_fury', use_ptr=True)
        self.scene = st.scenarios.first()
        self.profile.use_ptr = True
        self.profile.save()
        self.apl.source = SimcApl.SOURCE_PTR_PREPARED
        self.apl.sync_version = self.backend.current_version
        old = sha256(self.talent.talent.encode()).hexdigest()
        variant = 'actions=/bloodthirst'
        self.apl.validation_diagnostics = [dict(code=SimcApl.PTR_HERO_COVERAGE,
            verified_talent_hashes=[old], talent_content_variants={old: variant})]
        self.apl.save()
        self.talent.system_key = 'wcl_ptr:old'
        self.talent.save()
        pub = SimcReferencePublication.objects.create(use_ptr=True, is_published=True, spec_key='warrior_fury')
        pub.talents.add(self.talent)
        pub.profiles.add(self.profile)
        pub.apls.add(self.apl)
        self.agent.capabilities['scene_binary']['ptr_dbc_build'] = self.backend.game_build
        self.agent.save()
        with self.assertRaisesRegex(ValueError, '没有可执行'):
            scenes.identity(self.config)
        self.agent.capabilities['scene_binary']['ptr_dbc_build'] = '12.2.0.71509'
        self.agent.save()
        self.version = scenes.identity(self.config)
        return pub, variant

    def test_ptr_invalid_baseline_can_only_supply_identity(self):
        self.prepare_ptr()
        code = 'C' * 40
        evidence = dict(branch='ptr', build=self.version['build'], spec='warrior_fury', fights=[
            dict(public=True, kill=True, boss=3, difficulty=5, primary_share=1, report='public', fight=1,
                 targets=1, code=code)])
        nodes = [dict(talent_id=110169, node_id=136694),
                 dict(talent_id=110174, node_id=136699, parents=[136694])]

        def decode(spec, value, metadata):
            return 60, {136699: 1, (136694 if value == code else 42): 1}

        with patch.object(scenes, 'verify_code', side_effect=decode), patch.object(
                scenes.TalentMetadataProvider, 'get_decoder_node_list', return_value=nodes), patch.object(
                scenes, 'native_check'):
            result = scenes.advance(self.config.pk, self.scene.pk, self.profile.pk, self.apl.pk, self.talent.pk,
                                    user_id=self.user.pk, action='run', evidence=evidence, binary='回放')
        self.assertEqual(len(result['queued']), 1)
        self.assertEqual([c['id'] for c in result['candidates']], [SimcTalentString.objects.get(talent=code).pk])
        self.assertIn('110169', ' '.join(result['warnings']))

    def test_ptr_supplement_binds_only_the_same_verified_variant(self):
        pub, variant = self.prepare_ptr()
        code = 'C' * 40
        evidence = dict(branch='ptr', build=self.version['build'], spec='warrior_fury', fights=[
            dict(public=True, kill=True, boss=3, difficulty=5, primary_share=1, report='public', fight=1,
                 targets=1, code=code)])
        with patch.object(scenes, 'native_check') as native:
            self.assertEqual(self.step('preview', evidence=evidence)['status'], '待校验')
            native.assert_not_called()
            self.assertEqual(len(self.step(evidence=evidence, binary='回放')['queued']), 2)
            native.assert_called_once()
        self.alt = SimcTalentString.objects.get(talent=code)
        self.apl.refresh_from_db()
        self.assertEqual(self.apl.content_for_talent(code), variant)
        self.assertEqual(self.apl.content_for_talent(self.talent.talent), variant)
        self.assertFalse(pub.talents.filter(pk=self.alt.pk).exists())
        self.finish()
        self.assertEqual(len(self.step(evidence=evidence)['queued']), 2)
        self.finish()
        self.assertEqual(self.step('publish', evidence=evidence)['dps'], 150)
        self.assertTrue(pub.talents.filter(pk=self.alt.pk).exists())
        self.assertEqual(self.config.ranking_entries.get(is_current=True).result.task.apl_version.payload['content'], variant)
        from botend.services.simc_reference_rankings import _read_queryset
        visible = _read_queryset().filter(config=self.config, scenario=self.scene)
        self.assertEqual(visible.get().talent_id, self.alt.pk)
        WowTalentVersion.objects.filter(key='ptr').update(current_build=self.backend.game_build)
        self.assertTrue(visible.exists())
        WowTalentVersion.objects.filter(key='ptr').update(current_build=self.version['build'], status='draft')
        WowTalentVersion.objects.filter(key='retail').update(current_build=self.version['build'])
        self.assertTrue(visible.exists())

    def test_granted_other_tree_and_single_visible_alias(self):
        from botend.services.simc_ptr_native import TalentBuildCodeDecoder
        purchased = dict(purchased=True, points=1, is_choice_node=False)
        for active, inactive, gift in [(126, 124, 135667), (32, 33, 117659), (64, 65, 125069), (52, 51, 117737)]:
            nodes = [dict(tree_type='hero', db2_subtree_id=active, node_id=125052,
                          choice_options=[dict(node_id=i, talent_id=101235) for i in (125051, 125052)]),
                     dict(tree_type='hero', db2_subtree_id=inactive, node_id=gift),
                     dict(tree_type='spec', node_id=125003,
                          choice_options=[dict(node_id=i, talent_id=101198) for i in (136150, 125003)])]
            states = {'hero:125052': purchased, 'spec:125003': purchased, f'hero:{gift}': dict(purchased, purchased=False)}
            with self.subTest(active=active), patch.object(TalentBuildCodeDecoder, 'matches_spec', return_value=True), \
                    patch.object(TalentBuildCodeDecoder, 'decode_node_states', return_value=states):
                def read():
                    return scenes.observed_selection(self.config.spec_key, 'fixture', nodes)
                self.assertEqual(read(), (active, {125052: 1, 125003: 1}))
                states[f'hero:{gift}']['purchased'] = True
                with self.assertRaisesRegex(ValueError, '唯一英雄'):
                    read()
                states[f'hero:{gift}']['purchased'] = False
                nodes[0]['choice_options'][0]['talent_id'] = 999
                with self.assertRaisesRegex(ValueError, '缺少选择'):
                    read()

    def test_monk_choice_roundtrip(self):
        # 保留 71423 两份实码的完整位序，其他节点用同长度占位，完整元数据另行离线回放。
        cases = [
            ('monk_brewmaster', 66, '祥和宗师', 155, 101198, 125003, 136150,
             'CwQAAAAAAAAAAAAAAAAAAAAAAAAAAgZbzYGzwyM2wMjBAAAAAAYZBjYmBmhxmhxMzMDz2wMmZZYZz22sNLmFAAYZWmZZ2mZZAAAAmhNwMDYaMAAgB',
             'CwQAAAAAAAAAAAAAAAAAAAAAAAAAAgZbzYGzwyM2wMjBAAAAAAYZBjYmBmhxmhxMzMDz2wMmZZYZz22sNjZBAAWmlZWmtZWGAAAgZYDMzAmGDAAYA'),
            ('monk_windwalker', 64, '天神御师', 191, 101235, 125052, 125051,
             'C0QAAAAAAAAAAAAAAAAAAAAAAMzYM2GGsMzMbzAAAAAAAAAAAAsMMaGzwwAmxMmZmZY2GmBLmAAWMz2MzYMzMAAWMLLzyYGAAgxAYGgxyMAzMzmLA',
             'C0QAAAAAAAAAAAAAAAAAAAAAAMzYM2GGsMzMbzAAAAAAAAAAAAsMMaGzwwAmxMmZmZY2GmBLmAAWMz2MzYMzMAAWMzysMmBAAYMAmBYsMDwMzs5CA'),
        ]
        for spec, hero, label, position, trait, entry, hidden, code, fixed in cases:
            nodes = [dict(node_id=i+1, talent_id=trait+i-position, tree_type='spec',
                          choice_options=[dict(node_id=10000+4*i+j) for j in range(4)]) for i in range(253)]
            for i in ((36, 126, 129, 139, 144) if hero == 66 else (0, 126, 129, 139)):
                nodes[i]['max_points'] = 2
            nodes[251 if hero == 66 else 252]['max_points'] = 4
            for i in (176, 190):
                nodes[i].update(tree_type='hero', db2_subtree_id=hero)
            node = nodes[position]
            node.update(node_id=entry, choice_options=[dict(node_id=e, talent_id=trait) for e in (entry, hidden)])
            if position == 191:
                node.update(tree_type='hero', db2_subtree_id=hero)
            states = scenes.TalentBuildCodeDecoder.decode_node_states(code, nodes, strict=True)
            for item in nodes:
                if not states.get(scenes._build_node_key(item), {}).get('is_choice_node'):
                    item['choice_options'] = []

            def correct():
                return scenes.corrected_choice(spec, nodes, code, trait, label, fixed, [fixed])[0]
            self.assertEqual(correct(), fixed)
            for wrong in (hero, '影踪派'):
                with self.assertRaisesRegex(ValueError, '英雄树不一致'):
                    scenes.corrected_choice(spec, nodes, code, trait, wrong, fixed, [fixed])
            with self.assertRaises(ValueError):
                scenes.corrected_choice(spec, nodes, code, trait, label, fixed, [code])
            node['choice_options'].reverse()
            with self.assertRaises(ValueError):
                correct()
            node['choice_options'].reverse()
            node['choice_options'][1]['talent_id'] += 1
            with self.assertRaises(ValueError):
                correct()

    def test_agent_validation_is_private_until_strict_ptr_success(self):
        self.run_ptr_validation()

    def test_ptr_frozen_choice_failure_adds_only_replacement(self):
        self.run_ptr_validation(repair=True)

    def test_ptr_matching_corrected_states_reuse_baseline(self):
        self.run_ptr_validation(repair=True, duplicate=True)

    def run_ptr_validation(self, repair=False, duplicate=False):
        from hashlib import sha256
        from pathlib import Path
        from botend.services.simc_agent_control import _issue_token
        from botend.services.simc_run_control import claim_run, complete_run
        from botend.services.simc_reference_rankings import _read_queryset
        step = self.step
        good, bad = 'C' * 40, 'D' * 40
        if repair:
            nodes = [
                dict(tree_type='hero', node_id=1, talent_id=1, db2_subtree_id=60),
                dict(tree_type='hero', node_id=2, talent_id=2, db2_subtree_id=61),
                dict(tree_type='spec', node_id=3, talent_id=3),
                dict(tree_type='spec', node_id=4, talent_id=4),
                dict(tree_type='spec', node_id=5, talent_id=101235, is_choice_node=True,
                     choice_options=[dict(node_id=i, talent_id=101235) for i in (5, 6)]),
            ]

            def encode(tree=0, purchased=True, choice=False, slot=2):
                return scenes.TalentBuildCodeEncoder.encode_for_spec(72, nodes, [
                    dict(nodes[tree], points=1), dict(nodes[slot], points=1, purchased=purchased),
                    dict(nodes[4], points=1, is_choice_node=choice, choice_selection=0)])

            self.talent.talent = encode(purchased=duplicate)
            good, bad, fixed = encode(slot=3), encode(choice=True), encode()
            other = encode(tree=1)
            with self.assertRaisesRegex(ValueError, '英雄树不一致'):
                scenes.corrected_choice('warrior_fury', nodes, bad, 101235, '屠戮者', other, [fixed])
            with self.assertRaisesRegex(ValueError, '缺少同树'):
                scenes.corrected_choice('warrior_fury', nodes, bad, 101235, '屠戮者', fixed, [other])

            def step(action='run', **kwargs):
                with patch.object(scenes.TalentMetadataProvider, 'get_decoder_node_list', return_value=nodes):
                    return scenes.advance(self.config.pk, self.scene.pk, self.profile.pk, self.apl.pk,
                                          self.talent.pk, user_id=self.user.pk, action=action, **kwargs)

        pub, variant = self.prepare_ptr()
        self.template.content = Path('LMonitor/simc_template.txt').read_text(encoding='utf-8')
        self.template.save()
        self.agent.agent_revision = 'a' * 40
        auth = 'Bearer ' + _issue_token(self.agent)
        self.agent.save()
        preview = scenes.validation_input(self.config, self.profile, good, variant, self.scene)
        self.assertIn('talents=' + good, preview)
        self.assertIn('iterations=2', preview)
        self.assertEqual(preview.count('strict_parsing=1'), 1)
        with patch.object(scenes, 'sources', return_value=[(code, dict(label='PTR 观测')) for code in (good, bad)]):
            with self.assertRaisesRegex(ValueError, '指定执行节点'):
                step(agent_validation=True)
            self.assertEqual(len(step(agent_id=self.agent.pk, agent_validation=True)['queued']), 3)
        frozen = scenes.SimcSceneBatch.objects.get().plan
        candidate = SimcTalentString.objects.get(talent=good)

        def private():
            self.apl.refresh_from_db()
            candidate.refresh_from_db()
            self.assertFalse(candidate.is_selectable)
            self.assertFalse(pub.talents.filter(pk=candidate.pk).exists())
            self.assertFalse(self.apl.ptr_prepared_allows_talent(good))
            self.assertFalse(_read_queryset().filter(config=self.config).exists())

        def execute(count, iterations, timeout=False):
            self.dispatch()
            for _ in range(count):
                job = claim_run(dict(instance_id='fixture', agent_revision='a' * 40), auth)
                self.assertIsNotNone(job, list(scenes.Result.objects.values_list('error', flat=True)))
                run = SimulationRun.objects.get(pk=job['run_id'])
                from botend.services.simc_run_control import build_frozen_run_input
                replay, _ = build_frozen_run_input(run.task, run, job['output_filename'])
                self.assertEqual(sha256(replay.encode()).hexdigest(), run.input_hash)
                self.assertEqual(replay, job['input'])
                code = run.task.talent_version.payload['talent']
                self.assertIn('talents=' + code, job['input'])
                self.assertIn(variant, job['input'])
                self.assertIn(f'iterations={iterations}', job['input'])
                self.assertEqual(job['scene_sha256'], self.version['sha256'])
                if code != self.talent.talent:
                    self.assertTrue(job['input'].startswith('strict_parsing=1\n'))
                    self.assertEqual(replay.count('strict_parsing=1'), 1)
                    self.assertTrue(run.resource_manifest['scene_strict'])
                meta = dict(lease_token=job['lease_token'], instance_id='fixture', completion_id='done',
                            report=None, status='failed', stderr='', stdout='')
                if code == bad or (timeout and code == good):
                    reason = ('Node 101235 is not a choice node but has index selection.' if repair
                              else 'Wrong specialization.')
                    meta['stderr'] = (f"Error: Initialization error: Hash '{code}': {reason}"
                                      if code == bad else 'SimC execution timed out')
                    complete_run(run.pk, meta, auth)
                    continue
                dps = 200 if code == (fixed if repair else good) else 100
                report = f'<html>DPS={dps}</html>'
                digest = sha256(report.encode()).hexdigest()
                meta.update(status='completed', scene_sha256=job['scene_sha256'],
                    stdout='SimulationCraft 1220-01 for World of Warcraft 12.2.0.71509 PTR (git build midnight '
                           + 'a' * 7 + f')\nPlayer: Agent\nDPS={dps} DPS-Error=1/0.1%\n  bloodthirst Count=10 pDPS= {dps}',
                    report=dict(object_key=f'simc_agent_results/simc_task_{run.task_id}_run_{run.pk}.html',
                                size=len(report), sha256=digest))
                with patch('botend.services.simc_agent_oss.verify_uploaded_report'), patch(
                        'botend.services.simc_agent_oss.download_report_html', return_value=(report, digest)):
                    complete_run(run.pk, meta, auth)
            scenes.sim.maintain_simulations()

        with self.settings(SIMC_AGENT_REQUIRED_REVISION='a' * 40, ALLOWED_HOSTS=['testserver'],
                           OSS_CONFIG={'base_url': 'https://reports.example'}):
            private()
            execute(3, 1500, timeout=not repair)
            if repair:
                failed = SimulationRun.objects.get(status='failed')
                original_error = failed.error_detail
                for change in [dict(error_detail=original_error.replace(bad, 'X' * 40)),
                               dict(error_detail=original_error + '\ntimeout'), dict(input_hash='0' * 64),
                               dict(completion_id='')]:
                    runs = SimulationRun.objects.filter(pk=failed.pk)
                    runs.update(**change)
                    self.assertFalse(step()['rejected'])
                    runs.update(**{field: getattr(failed, field) for field in change})
                self.assertEqual(frozen['hero'], '屠戮者')
                batch = scenes.SimcSceneBatch.objects.get()
                scenes.SimcSceneBatch.objects.filter(pk=batch.pk).update(plan=dict(frozen, hero='山丘领主'))
                with self.assertRaisesRegex(ValueError, '英雄树不一致'):
                    step('preview')
                scenes.SimcSceneBatch.objects.filter(pk=batch.pk).update(plan=frozen)
                preview = step('preview')
                if duplicate:
                    self.assertEqual(preview['rejected'][0]['equivalent'], self.talent.pk)
                    self.assertEqual([stage for _, stage in preview['queued']], ['final', 'final'])
                    return
                self.assertEqual(preview['status'], '待补选')
                self.assertEqual(step('publish')['status'], '待补选')
                result = step()
                good = fixed
                candidate = SimcTalentString.objects.get(talent=good)
                self.assertEqual(result['rejected'][0]['replacement'], candidate.pk)
                source = scenes.Result.objects.get(talent=candidate).selection['source']
                self.assertEqual(source['label'], 'PTR 观测')
                self.assertEqual(source['correction_run'], failed.pk)
                self.assertEqual(scenes.SimcSceneBatch.objects.get().plan, frozen)
                self.assertEqual(scenes.Result.objects.filter(status='failed', talent__talent=bad).count(), 1)
                private()
            else:
                self.assertFalse(step()['queued'])
                result = step(retry=True)
                self.assertIn('Wrong specialization', result['rejected'][0]['reason'])
            self.assertEqual(result['queued'], [[candidate.pk, 'screen']])
            self.assertFalse(step(retry=True)['queued'])
            execute(1, 1500)
            private()
            self.assertEqual(len(step()['queued']), 2)
            execute(2, 10000)
            private()
            self.assertEqual(step('publish')['dps'], 200)
            self.assertEqual(step('publish')['status'], '已发布')
            self.apl.refresh_from_db()
            self.assertTrue(self.apl.ptr_prepared_allows_talent(good))
            self.assertFalse(self.apl.ptr_prepared_allows_talent(bad))
            self.assertEqual(self.apl.content_for_talent(good), variant)
            self.assertEqual(_read_queryset().get(config=self.config).talent_id, candidate.pk)

    def test_batch_freezes_four_coordinates_and_top_two_even_if_statistics_change(self):
        from botend.management.commands.select_simc_scene import coordinates
        from botend.services.simc_reference import reference_context
        from botend.services.simc_reference_rankings import ranking_page_context
        from django.http import QueryDict
        from urllib.parse import urlsplit
        rows = [self.talent, self.alt]
        for i in range(2, 6):
            t = SimcTalentString.objects.create(name=f'分树 {i}', spec=self.config.spec_key, talent=str(i),
                 is_system=True, default_apl=self.apl, hero_talent_names=['Slayer' if i == 2 else 'Mountain Thane'])
            self.publication.talents.add(t)
            rows.append(t)
        codes = {r.talent: (60 if i < 3 else 61, {1: 1}) for i, r in enumerate(rows)}
        coords = list(coordinates('live', ['warrior_fury']))
        self.assertEqual(len(coords), 4)

        def step(coord, action='run'):
            return scenes.advance(*coord, action=action, user_id=self.user.pk, batch='四组')

        def complete(stage):
            with patch('botend.services.simc_task_service.current_validation_identity',
                       return_value=('a' * 40, self.backend.game_build)):
                scenes.sim.maintain_simulations(batch_size=20)
            for row in scenes.Result.objects.filter(status='submitted'):
                self.assertEqual(row.selection['stage'], stage)
                index = rows.index(row.talent) % 3
                points = [100, 200, 300] if row.snapshot["simulation_params"]["desired_targets"] == 1 else [300, 200, 100]
                SimcTask.objects.filter(pk=row.task_id).update(current_status=2)
                SimulationRun.objects.create(task=row.task, status='completed', lease_agent=self.agent,
                    resource_manifest={'scene_claim': scenes.measured_claim(self.agent, False)},
                    result_summary=dict(valid=True, dps=points[index], scene_sha256=self.version['sha256'],
                                        simc_identity=dict(scenes.observed_version(self.version), revision='a' * 7)))
            scenes.sim.maintain_simulations()

        with patch.object(scenes, 'verify_code', side_effect=lambda spec, code, nodes: codes[code]), patch.object(
                scenes.TalentMetadataProvider, 'get_decoder_node_list', return_value=[]):
            for coord in coords:
                self.assertEqual(len(step(coord)['queued']), 3)
        with patch.object(scenes, 'sources', side_effect=AssertionError('续办不得重读排名')):
            complete('screen')
            for coord in coords:
                self.assertEqual(len(step(coord)['queued']), 2)
                self.assertFalse(step(coord)['queued'])
            complete('final')
            for coord in coords:
                self.assertEqual(step(coord, 'publish')['dps'], 300)
        self.assertEqual(scenes.Result.objects.count(), 20)
        self.assertEqual(self.config.ranking_entries.filter(is_current=True).count(), 4)
        for hero, offset in [(60, 0), (61, 3)]:
            params = dict(spec=self.config.spec_key, hero=str(hero), targets='1')
            context = reference_context(params)
            self.assertEqual(context['talent'], rows[offset + 2])
            board = ranking_page_context(self.config, context['simulation_results'][0]['signature'], 'overall')
            query = QueryDict(urlsplit(board['return_url']).query)
            self.assertNotIn('talent', query)
            self.assertEqual(query['hero'], str(hero))
            other = reference_context(QueryDict(urlsplit(reference_context(query)['scene_switches'][1]['url']).query))
            self.assertEqual(other['talent'], rows[offset])
            manual = reference_context(dict(params, targets='5', talent=str(rows[offset + 2].pk)))
            self.assertEqual(manual['talent'], rows[offset + 2])
            self.assertEqual(manual['simulation_results'], [])
        self.agent.current_version = 'c' * 40
        self.agent.save()
        with self.assertRaisesRegex(ValueError, '已核验节点'):
            step(coords[0])

    def test_old_results_survive_partial_publication_report_access_and_rollback(self):
        from botend.services.simc_reference import reference_context
        from botend.services.simc_reference_rankings import leaderboard
        from botend.models import SimcTaskArtifact
        self.client.force_login(self.user)
        scenes.sim.enqueue_configs([self.config.pk], self.user.pk)
        self.finish()
        params = dict(spec=self.config.spec_key, hero='60')
        self.assertEqual(reference_context(dict(params, targets='1'))['simulation_results'][0]['dps'], 100)
        self.assertEqual(reference_context(dict(params, scenario=str(self.scene.pk)))['simulation_results'][0]['dps'], 100)
        self.assertEqual(self.step()['queued'], [])
        result = self.step('publish')
        row = scenes.Result.objects.get(pk=result['result'])
        run = row.task.simulation_runs.get()
        SimcTaskArtifact.objects.create(task=row.task, run=run, artifact_type='html_report', file_size=20,
            file_path=f'simc_agent_results/simc_task_{row.task_id}_run_{run.pk}.html')
        self.assertEqual(reference_context(dict(params, targets='5'))['simulation_results'][0]['dps'], 100)
        self.assertEqual(len(leaderboard(self.config, row.signature, 'spec')['entries']), 2)
        url = f'/portal/simc-reference/?report={row.pk}'
        with self.settings(OSS_CONFIG={'base_url': 'https://reports.example'}, ALLOWED_HOSTS=['testserver']):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response['Location'].startswith('https://reports.example/simc_agent_results/'))
            self.assertEqual(self.client.get(url + '&branch=ptr').status_code, 404)
            self.publication.is_published = False
            self.publication.save()
            self.assertEqual(self.client.get(url).status_code, 404)
            self.publication.is_published = True
            self.publication.save()
            self.step('rollback')
            self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(reference_context(dict(params, targets='1'))['simulation_results'][0]['dps'], 100)

    def test_bounded_agent_output_and_missing_identity(self):
        from simc_agent_consumer import _completion_output
        from botend.controller.plugins.simc.SimcMonitor import SimcMonitor
        banner = 'SimulationCraft 1210-01 for World of Warcraft 12.1.7.71423 Live (git build midnight abcdef0)'
        output = _completion_output(banner + chr(10) + '输出' * 60000 + ' DPS=10', 256 * 1024)
        self.assertLessEqual(len(output.encode()), 256 * 1024)
        self.assertEqual(SimcMonitor.validate_simulation_semantics(output)['simc_identity']['revision'], 'abcdef0')
        self.assertTrue(output.endswith('DPS=10'))
        self.agent.capabilities = {}
        self.agent.save()
        with self.assertRaisesRegex(ValueError, '已核验节点'):
            self.step('preview')

    def test_published_statistics_without_evidence_keep_consensus_and_player_scope(self):
        from types import SimpleNamespace
        from botend.services.simc_scene_sources import sources
        first, other = 'Z' * 40, 'A' * 40

        def projection(path, key=None):
            details = []
            for number in (1, 2):
                codes = [dict(code=first, top_players=[dict(dps=800)], count=2)]
                if number == 1:
                    codes.append(dict(code=other, top_players=[dict(dps=700)], count=2))
                group = dict(template_family=dict(builds=codes))
                detail = dict(boss_id=number, dungeon_id=number, boss_name='首领', dungeon_name='副本',
                              talent_build_popularity=dict(hero_groups=[group]))
                details.append(detail)
            return dict(generated_at='批次', dungeons=details, difficulties=[
                dict(difficulty=5, zone_groups=[dict(bosses=details)])])

        with patch('botend.services.spec_stats_service.SpecStatsService.get_active_season',
                   return_value=SimpleNamespace(pk=8)), patch(
                   'botend.services.spec_stats_snapshot.read_log_projection', side_effect=projection):
            for targets in (1, 5):
                rows = list(sources(self.config, targets, None, self.version, []))
                self.assertEqual([code for code, _ in rows], [first, other])
                self.assertIn('构建未知', rows[0][1]['label'])
                self.assertEqual(len(rows[0][1]['details']), 2)
                self.assertTrue(rows[0][1]['statistical'])

    def test_frozen_candidates_reject_input_changes_and_verified_node_can_differ(self):
        self.agent.current_version = 'c' * 40
        self.agent.capabilities['scene_binary'].update(binary_revision='c' * 40)
        self.agent.save()
        start = self.step()
        self.assertEqual(start['identity']['revision'], 'c' * 40)
        self.assertEqual(start['identity']['backend'], 'a' * 40)
        self.assertTrue(scenes.matches_agent(self.agent, start['identity']))
        self.alt.talent = 'changed'
        self.alt.save()
        with self.assertRaisesRegex(ValueError, '冻结资源'):
            self.step()

    def test_unknown_history_is_not_proof_and_new_binary_is_not_old_winner(self):
        from botend.services.simc_reference_rankings import _read_queryset
        scenes.sim.enqueue_configs([self.config.pk], self.user.pk)
        self.finish()
        original = scenes.Result.objects.get(scenario=self.scene, talent=self.alt)
        for run in SimulationRun.objects.all():
            run.lease_agent = None
            run.resource_manifest = {}
            run.result_summary.pop('scene_sha256')
            run.save()
        self.assertEqual(len(self.step()['queued']), 2)
        self.finish()
        self.assertEqual(len(self.step()['queued']), 2)
        self.finish()
        result = self.step('publish')['result']
        self.assertNotEqual(result, original.pk)
        self.assertTrue(_read_queryset().filter(result_id=result).exists())
        self.assertEqual(_read_queryset().exclude(scenario=self.scene).count(), 2)
        scenes.sim.enqueue_configs([self.config.pk], self.user.pk, force=True)
        self.finish()
        scenes.refresh_configs([self.config.pk])
        self.assertTrue(_read_queryset().filter(result_id=result).exists())
        latest = scenes.Result.objects.filter(scenario=self.scene, talent=self.alt, selection__isnull=True).latest('pk')
        self.agent.capabilities['scene_binary']['binary_sha256'] = 'c' * 64
        self.agent.save()
        self.assertTrue(_read_queryset().filter(result_id=result).exists())
        with self.assertRaisesRegex(ValueError, '版本已变化'):
            self.step()
        self.step('rollback')
        self.assertTrue(_read_queryset().filter(result=latest).exists())
        self.assertTrue(scenes.Result.objects.filter(pk=original.pk).exists())
        self.assertEqual(len(self.step(batch='换版')['queued']), 2)

    def test_fenced_agent_claim_to_completion_and_drift(self):
        from hashlib import sha256
        from botend.services.simc_agent_control import _issue_token, AgentAPIError
        from botend.services.simc_run_control import claim_run, complete_run
        from django.utils import timezone
        other = scenes.SimcAgent.objects.create(backend=self.backend, host_identifier='other',
            binary_available=True, status='online', last_seen_at=timezone.now(), current_version='a' * 40,
            capabilities=self.agent.capabilities)
        def token(agent):
            agent.agent_revision = 'a' * 40
            key = _issue_token(agent)
            agent.save()
            return 'Bearer ' + key

        from pathlib import Path
        self.template.content = Path('LMonitor/simc_template.txt').read_text(encoding='utf-8')
        self.template.save()
        auth, foreign = token(self.agent), token(other)
        payload = dict(instance_id='fixture', agent_revision='a' * 40)
        self.alt.talent = 'A' * 40
        self.alt.save()
        with patch.object(scenes, 'sources', return_value=[(self.alt.talent, dict(label='站内统计', statistical=True))]):
            self.step(agent_id=self.agent.pk, agent_validation=True)
        self.dispatch()
        with self.settings(SIMC_AGENT_REQUIRED_REVISION='a' * 40, ALLOWED_HOSTS=['testserver'],
                           OSS_CONFIG={'base_url': 'https://reports.example'}):
            with self.assertRaises(AgentAPIError):
                claim_run(payload, foreign)
            for length in (7, 40):
                job = claim_run(payload, auth)
                self.assertIsNotNone(job, list(SimulationRun.objects.values('status', 'error_detail')))
                self.assertEqual(job['scene_sha256'], 'b' * 64)
                run = SimulationRun.objects.get(pk=job['run_id'])
                if run.task.talent_string_id == self.alt.pk:
                    self.assertTrue(run.resource_manifest['scene_strict'])
                    self.assertIn('talents=' + self.alt.talent, job['input'])
                claim = run.resource_manifest['scene_claim']
                self.assertEqual(claim, scenes.measured_claim(self.agent, False))
                report = '<html>DPS=1234</html>'
                digest = sha256(report.encode()).hexdigest()
                metadata = dict(lease_token=job['lease_token'], instance_id='fixture', completion_id='done',
                    status='completed', scene_sha256='b' * 64, stderr='',
                    stdout='SimulationCraft 1210-01 for World of Warcraft 12.1.7.71423 Live (git build midnight '
                           + 'a' * length + ')\nPlayer: Agent\nDPS=1234 DPS-Error=1/0.1%\n  bloodthirst Count=10 pDPS= 1234',
                    report=dict(object_key=f'simc_agent_results/simc_task_{run.task_id}_run_{run.pk}.html',
                                size=len(report), sha256=digest))
                with patch('botend.services.simc_agent_oss.verify_uploaded_report'), patch(
                        'botend.services.simc_agent_oss.download_report_html', return_value=(report, digest)):
                    with self.assertRaises(AgentAPIError):
                        complete_run(run.pk, metadata, foreign)
                    complete_run(run.pk, metadata, auth)
                run.refresh_from_db()
                self.assertEqual(run.status, 'completed', run.error_detail)
                self.assertTrue(scenes.verified_run(claim, run.lease_agent_id, run.result_summary, self.version))
                self.assertFalse(scenes.verified_run(claim, run.lease_agent_id,
                    dict(run.result_summary, scene_sha256='f' * 64), self.version))
            scenes.sim.maintain_simulations()
            self.assertEqual(len(self.step()['queued']), 2)
            self.dispatch()
            self.agent.capabilities['scene_binary']['binary_sha256'] = 'c' * 64
            self.agent.save()
            self.assertIsNone(claim_run(payload, auth))
            scenes.sim.maintain_simulations()
            self.assertTrue(scenes.Result.objects.filter(status='failed', selection__stage='final').exists())

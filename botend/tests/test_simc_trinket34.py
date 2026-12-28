import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from botend.models import SimcBenchmarkPanel, SimcSceneBatch
from botend.services import simc_trinket34 as batch
from botend.tests.simc_benchmark_test_fixtures import BenchmarkExecutionFixtureMixin

bench = batch.bench


class TrinketStageTests(BenchmarkExecutionFixtureMixin, TestCase):
    def setUp(self):
        create = SimcBenchmarkPanel.objects.create
        with patch.object(SimcBenchmarkPanel.objects, 'create', side_effect=lambda **kw: create(pk=34, **kw)):
            super().setUp()

    def test_new_stage_hides_previous_and_expires_window(self):
        from botend.services import simc_5ed as current
        from botend.management.commands.rerun_simc_5ed import tanks
        self.assertEqual(len(tanks()), 44)
        self.assertEqual(sum(x[-1] == 4 for x in tanks().values()), 21)
        old = self._published_success()
        previous = self._create(execution_mode='full')
        previous.status = 'partial'
        previous.completed_at = timezone.now()
        previous.save()
        self.panel.active_execution = None
        self.panel.save(update_fields=['active_execution'])
        SimcSceneBatch.objects.create(key=batch.KEY, name='310', plan={},
            coordinate=dict(phase='staging', active=False, ids=[previous.pk]))
        with self.assertRaises(bench.BenchmarkExecutionConflict):
            self._create(execution_mode='full')
        token = batch.hash_of(batch.build_execution_plan(self.panel, lock=False))
        ex = self._create(execution_mode='full', _stage_5ed=True, expected_plan_hash=token)
        version = dict(agent=13, revision=current.REV, patch=current.PATCH, ptr=True,
                       build=batch.release.BUILD, sha256='f' * 64)
        ex.config_snapshot['trinket34'] = version
        ex.config_hash = batch.hash_of(ex.config_snapshot)
        ex.save()
        batch.pin(ex, version)
        SimcSceneBatch.objects.create(key=batch.NEXT, name='新批次', plan=dict(identity=version),
            coordinate=dict(phase='staging', active=False, ids=[ex.pk]))
        task = ex.cases.get().task
        self.assertNotEqual(task.pk, previous.cases.get().task_id)
        self.assertEqual(set(batch.hidden()), {previous.pk, ex.pk})
        self.assertEqual(self.scores(), {'baseline': 1234, 'trinket': 1300})
        backend = task.backend
        self.assertFalse(current.in_flight(backend))
        backend.current_version = current.REV
        self.assertTrue(current.in_flight(backend))
        task.current_status = 3
        task.save()
        self.assertFalse(current.in_flight(backend))
        self.panel.refresh_from_db()
        self.assertEqual(self.panel.published_execution_id, old.pk)
        with self.assertRaises(bench.BenchmarkExecutionConflict):
            self._create(execution_mode='full', _stage_5ed=True)

    def scores(self):
        result = bench.serialize_incremental_panel_results(self.panel, include_details=False)
        return {row['key']: row['dps'] for row in result['coordinates'][0]['candidates']}

    def test_failed_then_retry_visibility_and_rollback(self):
        old = self._published_success()
        ex = self._create(execution_mode='full')
        version = dict(agent=13, sha256=batch.BINARY, revision=batch.release.REV, ptr=True,
                       build=batch.release.BUILD, patch=batch.release.PATCH)
        ex.config_snapshot['trinket34'] = version
        ex.config_hash = batch.hash_of(ex.config_snapshot)
        ex.save()
        stage = SimcSceneBatch.objects.create(key=batch.KEY, name='测试', plan={},
            coordinate=dict(phase='staging', active=False, ids=[ex.pk]))
        batch.pin(ex, version)
        task = ex.cases.get().task
        self.assertEqual(batch.task_identity(task), version)
        plan = batch.build_execution_plan(self.panel, lock=False)
        batch.validate_tasks(ex, plan, version, complete=True)
        task.current_status = 3
        task.save()
        base = self._run(task, 1, 'completed', 'baseline', dps=1000)
        failed = self._run(task, 2, 'failed', 'trinket')
        failed.candidate_params = task.mode_params['initial_candidates'][1]['candidate_params']
        failed.save()
        bench.reconcile_execution(ex)
        self.assertEqual(self.scores(), {'baseline': 1234, 'trinket': 1300})
        with self.assertRaises(bench.BenchmarkExecutionConflict):
            self._create(execution_mode='full')
        with self.assertRaises(bench.BenchmarkExecutionConflict):
            bench.rerun_failed_cases(ex, requested_by=self.user_id)
        retry = bench.rerun_failed_cases(ex, requested_by=self.user_id, staged_retry=True)
        stage.coordinate['ids'].append(retry.pk)
        stage.save()
        child = retry.cases.get().task
        self.assertEqual(batch.task_identity(child), version)
        self.assertEqual(child.execution_owner, 'agent')
        batch.validate_tasks(retry, plan, version)
        run = child.simulation_runs.get()
        self.assertEqual(run.candidate_key, 'trinket')
        run.status = 'completed'
        run.result_summary = {'dps': 1050}
        run.save()
        child.current_status = 2
        child.save()
        bench.reconcile_execution(retry)
        self.panel.refresh_from_db()
        self.assertEqual(self.panel.published_execution_id, old.pk)
        self.assertEqual(self.scores(), {'baseline': 1234, 'trinket': 1300})
        from botend.models import SimcTaskArtifact
        from botend.services import simc_benchmark_result_snapshot as snapshots
        for r in (base, run):
            r.input_hash = 'b' * 64
            r.candidate_params = r.task.mode_params['initial_candidates'][0]['candidate_params']
            r.resource_manifest = dict(scene_required=True, scene_claim=version)
            r.result_summary.update(scene_sha256=batch.BINARY, trinket34_agent=13,
                simc_identity=dict(revision=batch.release.REV, build=batch.release.BUILD, ptr=True))
            r.save()
            SimcTaskArtifact.objects.create(task=r.task, run=r, artifact_type='html_report',
                file_size=100, content_hash='c' * 64, file_path=f'reports/{r.pk}.html')
        slots = {('warrior_fury', 'patchwerk', r.candidate_key): batch.hash_of(r.candidate_params)
                 for r in (base, run)}
        with patch.object(batch, 'surface', return_value=slots):
            batch.verify_results([ex.pk, retry.pk], plan, version)
            run.result_summary['trinket34_agent'] = 12
            run.save()
            with self.assertRaises(ValueError):
                batch.verify_results([ex.pk, retry.pk], plan, version)
        run.result_summary['trinket34_agent'] = 13
        run.save()
        self.panel.published_execution = None
        self.panel.aggregate_baseline_execution_id = ex.pk
        self.panel.save()
        stage.coordinate.update(active=True, phase='published')
        stage.save()
        self.assertEqual(self.scores(), {'baseline': 1000, 'trinket': 1050})
        self.assertEqual(bench.serialize_public_execution(self.panel)['status'], 'not_ready')
        self.assertEqual(bench.summarize_panel_coverage_counts([self.panel])[34]['available_results'], 2)
        with self.settings(SIMC_BENCHMARK_RESULT_SNAPSHOT_ROOT=tempfile.mkdtemp()):
            self.assertTrue(snapshots.rebuild_panel_result_snapshot(34))
            snapshot = snapshots.read_panel_result_snapshot(self.panel)
            self.assertEqual([r['dps'] for r in snapshot['coordinates'][0]['candidates']], [1000, 1050])
            self.panel.published_execution_id = old.pk
            self.assertEqual(snapshots.read_panel_result_snapshot(self.panel)['coordinates'], [])
        stage.coordinate.update(active=False, phase='rolled_back')
        stage.save()
        self.assertEqual(self.scores(), {'baseline': 1234, 'trinket': 1300})

    def test_preview_and_switch_leave_old_execution_frozen(self):
        self.panel.scenarios.update(id=392, key='castingpatchwerk')
        self.panel.scenarios.create(pk=393, key='castingpatchwerk5', name='五目标',
            simulation_params=dict(iterations=10000, desired_targets=5, max_time=60, fight_style='Patchwerk',
                                   use_class_raid_buff=True))
        before = batch.build_execution_plan(self.panel, lock=False)
        old, new = batch.scenario_changes(self.panel)
        for state in (old, new):
            state.update(items={}, profiles={str(b.pk): [b.talent_string_id, b.apl_id]
                for b in batch.SimcBenchmarkProfile.objects.filter(panel_spec__panel=self.panel)})
        preview = batch.build_execution_plan(self.panel, lock=False,
            _preview=lambda *args: batch.apply_to_snapshot(*args, new))
        self.assertEqual(batch.build_execution_plan(self.panel, lock=False), before)
        batch.install(new)
        self.assertEqual(batch.build_execution_plan(self.panel, lock=False), preview)
        scene = self.panel.scenarios.get(pk=393)
        self.assertEqual((scene.key, scene.simulation_params['max_time'], scene.simulation_params['desired_targets']),
                         ('castingpatchwerk8', 120, 8))
        batch.install(old)
        self.assertEqual(batch.build_execution_plan(self.panel, lock=False), before)

    def test_old_cancelled_batch_stays_hidden(self):
        ex = self._create(execution_mode='full')
        stage = SimcSceneBatch.objects.create(pk=309, key=batch.OLD_KEY, name='历史', plan={},
            coordinate=dict(phase='staging', active=False, ids=[321]))
        self.assertIn(321, batch.hidden())
        with self.assertRaises(ValueError):
            batch.sealed()
        payload = {'scenarios': [dict(key='castingpatchwerk8',
            simulation_params=dict(desired_targets=8, max_time=120))]}
        with self.assertRaises(ValueError):
            batch.guard_sync(self.panel, payload)
        stage.coordinate['phase'] = 'rolled_back'
        stage.save()
        ex.pk = 321
        ex.status = 'cancelled'
        ex.completed_at = timezone.now()
        ex.save(force_insert=True)
        batch.sealed()
        self.panel.scenarios.update(key='castingpatchwerk8')
        batch.guard_sync(self.panel, payload)
        payload['scenarios'][0]['key'] = 'castingpatchwerk5'
        with self.assertRaises(ValueError):
            batch.guard_sync(self.panel, payload)
        with self.assertRaises(bench.BenchmarkExecutionConflict):
            batch.guard(ex)
        SimcSceneBatch.objects.create(key=batch.KEY, name='新批', plan={},
            coordinate=dict(phase='staging', active=False, ids=[322]))
        self.assertCountEqual(batch.hidden(), [321, 322])

    def test_stale_scene_never_displays_another_result(self):
        from botend.portal import simc_benchmark_api as api
        self.panel.is_ptr = True
        options = [dict(spec_key='hunter_survival', profile_key='new', scenario_key=k) for k in batch.SCENES]

        def read(panel, coordinate_filter, scenario_filter, include_details):
            request = coordinate_filter or dict(scenario_key=scenario_filter)
            return {'coordinates': [bench._selected_plan_coordinate(options, request)]}

        with patch.object(api, 'read_panel_result_snapshot', side_effect=read):
            for kwargs in (dict(scenario_filter='castingpatchwerk5'),
                           dict(coordinate_filter={'scenario_key': 'castingpatchwerk5'})):
                self.assertEqual(api._public_result_payload(self.panel, **kwargs), {'status': 'scenario_unavailable'})
            for detail in (True, False):
                result = api._public_result_payload(self.panel, include_details=detail, coordinate_filter=dict(
                    spec_key='hunter_survival', profile_key='old', scenario_key='castingpatchwerk8'))
                self.assertEqual(result['results']['coordinates'], [options[1]])
            self.assertEqual(api._public_result_payload(self.panel)['results']['coordinates'], [options[0]])

    def test_exact_scene(self):
        from botend.services.simc_composer import SIMC_RAID_BUFF_VALUES, SIMC_CLASS_RAID_BUFFS
        buffs = SIMC_CLASS_RAID_BUFFS['hunter']
        text = ('talents=ABC\niterations=10000\nmax_time=120\nfight_style=Patchwerk\ndesired_targets=8\n'
                'optimal_raid=0\ntrinket1=\ntrinket2=,id=142506,ilevel=380,bonus_id=607\nactions=/attack\n')
        text += ''.join(f'override.{b}={int(b in buffs)}\n' for b in SIMC_RAID_BUFF_VALUES)
        resolved = SimpleNamespace(profile_payload={'spec': 'hunter_survival'}, simulation_params={'max_time': 120, 'desired_targets': 8},
                                   talent_payload={'talent': 'ABC'}, apl_content='actions=/attack')
        run = SimpleNamespace(task=SimpleNamespace(benchmark_case=SimpleNamespace(spec_key='hunter_survival')),
            candidate_params={'equipment_preset': {'trinket2': 'id=142506,ilevel=380,bonus_id=607'}})
        batch.check_input(text, resolved, run)
        for change in ('talents=bad', 'actions+=/wait', 'set_bonus=x', 'trinket1=,id=1'):
            with self.assertRaises(ValueError):
                batch.check_input(text + change, resolved, run)

    def test_wrong_node_cannot_initialize(self):
        from botend.models import SimcAgent
        from botend.services import simc_run_control as control
        rev = batch.release.REV
        proof = dict(agent=13, revision=rev, ptr=True, sha256=batch.BINARY,
                     build=batch.release.BUILD, patch=batch.release.PATCH)
        caps = dict(native_patchset_sha256=proof['patch'], scene_binary=dict(
            binary_identity_status='ok', binary_revision=rev, binary_sha256=batch.BINARY,
            ptr_dbc_build=proof['build']))
        for pk in (11, 13):
            SimcAgent.objects.create(pk=pk, name=str(pk), host_identifier=str(pk) * 32,
                backend=self.backend, binary_available=True, capabilities=caps, current_version=rev,
                is_active=True, last_seen_at=timezone.now())
        ex = self._create(execution_mode='full')
        batch.pin(ex, proof)
        task = ex.cases.get().task
        wrong = SimcAgent.objects.get(pk=11)
        with patch.object(control, 'authenticate_bearer', return_value=wrong), patch.object(
                control, '_check_agent_ready'), self.assertRaises(control._ConditionalIncompatible):
            control._claim_task(task.pk, wrong, '', 'test')
        self.assertFalse(task.simulation_runs.exists())

    def test_full_grid_and_wrong_baseline(self):
        specs = list(batch.TANKS) + [batch.release.manifest()[n]['spec'] for n in batch.SOURCES]
        rows = []
        for i, spec in enumerate(specs):
            preset = batch._freeze_trinket_benchmark_preset(spec, {'item_level': 380})
            for key, (targets, duration) in batch.SCENES.items():
                candidates = [dict(candidate_key='baseline' if not j else str(j),
                    candidate_params={'equipment_preset': dict(preset)}) for j in range(33 + int(i < 18))]
                rows.append(dict(spec_key=spec, scenario_key=key, backend_id=1, template_id=3,
                    talent_string_id=123, candidates=candidates, simulation_params=dict(
                        iterations=10000, max_time=duration, desired_targets=targets,
                        fight_style='Patchwerk', use_class_raid_buff=True)))
        plan = dict(cases=rows, candidates=list(range(74)), run_count=2148)
        self.assertEqual(len(batch.surface(plan, 2148)), 2148)
        candidates[0]['candidate_params']['equipment_preset']['trinket2'] = ''
        with self.assertRaises(ValueError):
            batch.surface(plan, 2148)

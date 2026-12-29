from botend.tests.simc_api_worker_fixtures import independent_talent
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from botend.models import SimcApl, SimcContentTemplate, SimcProfile, SimcTask


DEFAULT_PLAYER = '''warrior="Default Fury"
level=90
race=orc
spec=fury
talents=DEFAULT_BUILD
head=,id=212048,ilevel=639
neck=,id=212049,ilevel=639
shoulders=,id=212050,ilevel=639
back=,id=212051,ilevel=639
chest=,id=212052,ilevel=639
wrists=,id=212053,ilevel=639
hands=,id=212054,ilevel=639
waist=,id=212055,ilevel=639
legs=,id=212056,ilevel=639
feet=,id=212057,ilevel=639
finger1=,id=212058,ilevel=639
finger2=,id=212059,ilevel=639
trinket1=,id=212060,ilevel=639
trinket2=,id=212061,ilevel=639
main_hand=,id=222222,ilevel=639
'''


REVISION = 'a' * 40
BUILD = '12.0.1.70000'


@override_settings(SIMC_APL_CURRENT_IDENTITY=(REVISION, BUILD))
class SimcHomeCreationResourceContractTests(TestCase):
    def test_staff_submission_passes_product_admin_policy_to_task_service(self):
        owner = User.objects.create_user(username='foreign-owner', password='pwd')
        staff = User.objects.create_user(username='product-admin', password='pwd', is_staff=True)
        profile = SimcProfile.objects.create(
            user_id=owner.id, name='Foreign Fury', spec='warrior_fury',
            player_config_mode='manual_equipment', player_equipment=DEFAULT_PLAYER,
            is_active=True,
        )
        template, apl = self._task_resources()
        self.client.force_login(staff)
        created = SimpleNamespace(
            id=987, name='Admin task', simc_profile_id=profile.id,
            current_status=0, mode='normal', create_time=None, modified_time=None,
        )

        with patch('botend.dashboard.api.create_task', return_value=created) as create:
            response = self.client.post('/api/simc-task/', data=json.dumps({
                'name': 'Admin task', 'spec': 'warrior_fury',
                'simc_profile_id': profile.id,
                'player_source': {'type': 'saved_profile', 'profile_id': profile.id},
                'base_template_id': template.id, 'selected_apl_id': apl.id,
            'talent_string_id': self.talent.id,
            }), content_type='application/json')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['success'], response.json())
        self.assertIs(create.call_args.kwargs['is_admin'], True)
        self.assertEqual(create.call_args.kwargs['profile_id'], profile.id)

    def setUp(self):
        self.user = User.objects.create_user(username='home-flow', password='pwd')
        self.client.force_login(self.user)
        self.talent = independent_talent(self.user.id)
        identity = patch(
            'botend.services.simc_task_service.current_validation_identity',
            return_value=(REVISION, BUILD),
        )
        identity.start()
        self.addCleanup(identity.stop)
        validator = patch('botend.services.simc_task_service.validate_apl_for_profile')
        self.validate_apl = validator.start()
        self.addCleanup(validator.stop)
        self.validate_apl.side_effect = lambda _profile, apl: {
            'valid': True,
            'content_hash': hashlib.sha256(apl.content.encode('utf-8')).hexdigest(),
            'revision': REVISION,
            'game_build': BUILD,
            'diagnostics': [],
        }

    def _apl(self, name='Default', **overrides):
        values = {
            'name': name, 'spec': 'warrior_fury', 'class_name': 'warrior',
            'content': 'actions=/bloodthirst', 'source': SimcApl.SOURCE_SIMC_UPSTREAM,
            'is_system': True, 'owner_user_id': None, 'is_active': True, 'is_selectable': True,
            'validation_status': SimcApl.VALIDATION_VALID,
            'validated_content_hash': hashlib.sha256(b'actions=/bloodthirst').hexdigest(),
            'validation_revision': REVISION, 'validation_game_build': BUILD,
        }
        values.update(overrides)
        return SimcApl.objects.create(**values)

    def _template(self, name='Base', **overrides):
        values = {
            'name': name,
            'source': SimcContentTemplate.SOURCE_SIMC_UPSTREAM, 'spec': 'warrior_fury',
            'class_name': 'warrior', 'content': '{player_config}\n{apl}\n',
            'is_active': True, 'is_selectable': True, 'owner_user_id': None,
        }
        values.update(overrides)
        return SimcContentTemplate.objects.create(**values)

    def test_candidates_mark_only_the_unique_system_default_and_resolve_template(self):
        default = self._apl()
        personal = self._apl(
            name='Personal', source=SimcApl.SOURCE_USER, is_system=False,
            owner_user_id=self.user.id,
        )
        template = self._template()
        response = self.client.get('/api/simc-apl-candidates/?spec=fury&class_name=warrior')
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['default_template_id'], template.id)
        by_id = {row['id']: row for row in payload['data']}
        self.assertTrue(by_id[default.id]['is_default'])
        self.assertFalse(by_id[personal.id]['is_default'])

    def test_candidates_fail_when_default_apl_is_missing(self):
        self._template()
        response = self.client.get('/api/simc-apl-candidates/?spec=fury&class_name=warrior')
        self.assertEqual(response.status_code, 409)
        self.assertIn('默认 APL', response.json()['error'])

    def test_candidates_fail_when_default_template_is_missing(self):
        self._apl()
        response = self.client.get('/api/simc-apl-candidates/?spec=fury&class_name=warrior')
        self.assertEqual(response.status_code, 409)
        self.assertIn('基础模板', response.json()['error'])

    def test_candidates_fail_when_multiple_matching_templates_exist(self):
        self._apl()
        self._template(spec='default')
        self._template(name='All', spec='all')
        response = self.client.get('/api/simc-apl-candidates/?spec=fury&class_name=warrior')
        self.assertEqual(response.status_code, 409)
        self.assertIn('多个', response.json()['error'])

    def _task_resources(self):
        template = self._template(content='{player_config}\n{apl}\n')
        apl = self._apl()
        SimcProfile.objects.create(
            user_id=None, name='Default Fury player',
            source=SimcProfile.SOURCE_SIMC_UPSTREAM,
            system_key='simc_upstream:warrior_fury',
            spec='warrior_fury', class_name='warrior',
            player_config_mode='manual_equipment', player_equipment=DEFAULT_PLAYER,
            is_active=True,
        )
        return template, apl

    def test_cast_plan_multiple_defaults_require_explicit_choice(self):
        self.user.dashboard_user_groups.create(name='编排', permission_codes=['simc.workflow'])
        template, upstream = self._task_resources()
        url = '/api/simc-apl-candidates/?spec=warrior_fury&class_name=warrior'
        opener = url + '&opener=1'
        self.assertEqual(self.client.get(opener).json()['default_apl_id'], upstream.pk)
        local = self._apl('维护', source=SimcApl.SOURCE_USER)
        self._apl('他人', source=SimcApl.SOURCE_USER, is_system=False, owner_user_id=self.user.pk + 1)
        self.assertEqual(self.client.get(url).status_code, 409)
        data = self.client.get(opener).json()
        self.assertIsNone(data['default_apl_id'])
        self.assertEqual(data['default_template_id'], template.pk)
        self.assertEqual({row['id'] for row in data['data']}, {upstream.pk, local.pk})
        self.assertFalse(any(row['is_default'] for row in data['data']))
        self._template('冲突', source=SimcContentTemplate.SOURCE_USER, owner_user_id=self.user.pk)
        self.assertEqual(self.client.get(opener).status_code, 409)

    def test_cast_plan_branch_choices_and_empty_pool(self):
        self.user.dashboard_user_groups.create(name='起手', permission_codes=['simc.workflow'])
        self._template()
        url = '/api/simc-apl-candidates/?spec=warrior_fury&class_name=warrior'
        live = url + '&opener=1'
        ptr = live + '&use_ptr=1'

        def check(path, rows, default=None):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertEqual({row['id'] for row in data['data']}, {obj.pk for obj in rows})
            self.assertEqual(data['default_apl_id'], default.pk if default else None)

        prepared = self._apl('预设', source=SimcApl.SOURCE_PTR_PREPARED)
        check(live, [])
        self.assertEqual(self.client.get(url).status_code, 409)
        own = self._apl('个人', source=SimcApl.SOURCE_USER, is_system=False, owner_user_id=self.user.pk)
        check(live, [own])
        check(ptr, [own, prepared])
        upstream = self._apl()
        other = self._apl('测试服', source=SimcApl.SOURCE_SIMC_UPSTREAM_PTR)
        check(live, [own, upstream], upstream)
        check(ptr, [own, prepared, other], other)
        check(ptr + '&prepared=1', [own, prepared, other], prepared)
        local = self._apl('维护', source=SimcApl.SOURCE_USER)
        builtin = self._apl('内置', source=SimcApl.SOURCE_SIMC_BUILTIN)
        check(live, [own, upstream, local, builtin])
        check(ptr, [own, prepared, other, local, builtin], other)

    def test_cast_plan_matches_authorized_branch_and_exact_talent(self):
        from botend.models import SimcTalentString
        from botend.tests.simc_api_worker_fixtures import execution_backend
        self.user.dashboard_user_groups.create(name='编排', permission_codes=['simc.workflow'])
        self._task_resources()
        backend = execution_backend()
        apl = self._apl('测试服', source=SimcApl.SOURCE_SIMC_UPSTREAM_PTR)
        profile = SimcProfile.objects.create(user_id=self.user.pk, name='测试服战士', use_ptr=True,
                                             spec='warrior_fury', class_name='warrior', is_active=True)
        talent = SimcTalentString.objects.create(owner_user_id=self.user.pk, name='通用',
            spec='warrior_fury', talent='SHARED', is_active=True, is_selectable=True)
        url = '/api/simc-talent-string-candidates/'
        query = dict(spec='warrior_fury', use_ptr=1, backend=backend.pk, match=talent.pk)
        self.assertEqual(self.client.get(url, query).json(),
                         dict(success=True, profile=profile.pk, apl=apl.pk, state='matched', compatible_apls=[apl.pk]))
        preset = self._apl('预设', source=SimcApl.SOURCE_PTR_PREPARED, sync_version=backend.current_version)
        profile.source = SimcProfile.SOURCE_PTR_PREPARED
        profile.sync_version = backend.current_version
        profile.save()
        talent.default_apl_id = preset.pk
        talent.save()
        self.assertEqual(preset.content_for_talent(talent.talent), preset.content)
        partial = self.client.get(url, query).json()
        self.assertEqual((partial['state'], partial['apl'], partial['compatible_apls']), ('manual', None, [apl.pk]))
        apl.is_active = False
        apl.save()
        missing = self.client.get(url, query).json()
        self.assertEqual((missing['state'], missing['compatible_apls']), ('unavailable', []))
        private = self._apl('我的', is_system=False, owner_user_id=self.user.pk, source='user')
        self.assertEqual(self.client.get(url, query).json()['compatible_apls'], [private.pk])
        preset.is_active = False
        preset.save()
        self.assertEqual(self.client.get(url, query).json()['state'], 'unavailable')
        preset.is_active = True
        apl.is_active = True
        apl.save()
        preset.validation_diagnostics = [dict(code=SimcApl.PTR_HERO_COVERAGE,
            verified_talent_hashes=[hashlib.sha256(b'SHARED').hexdigest()])]
        preset.save()
        self.assertEqual(self.client.get(url, query).json()['apl'], preset.pk)
        keep = dict(query, profile=profile.pk, apl=apl.pk)
        self.assertEqual(self.client.get(url, keep).json()['apl'], apl.pk)
        for change in (dict(is_active=False), dict(system_key='scene:test'), dict(owner_user_id=self.user.pk+1)):
            SimcTalentString.objects.filter(pk=talent.pk).update(**change)
            self.assertFalse(self.client.get(url, query).json()['success'])
            talent.save()
        profile.use_ptr = False
        profile.save()
        self.assertFalse(self.client.get(url, query).json()['success'])

    def test_cast_plan_refuses_ambiguous_opener_and_preserves_precombat(self):
        from botend.services.simc_cast_plan import compile_plan
        plan = dict(mode='opener', steps=[{'skill': 'bloodthirst'}])
        for apl in ('', 'actions.foo=bloodthirst', 'actions=x\nactions=y',
                    'actions=variable,name=lm_cursor', 'default_actions=1\nactions=x'):
            with self.assertRaises(ValueError):
                compile_plan(plan, apl)
        source = 'actions.precombat=shout\nactions=/bloodthirst'
        result = compile_plan(plan, source)
        self.assertTrue(result.startswith('actions.precombat=shout\nactions=call_action_list'))
        self.assertTrue(result.endswith('actions+=/bloodthirst'))
        self.assertNotIn('shout', compile_plan(dict(plan, mode='only'), source))

    def test_cast_plan_auto_start_keeps_conditions_and_no_extra_rotation(self):
        from botend.services.simc_cast_plan import compile_plan
        plan = dict(mode='only', steps=[{'skill': 'shred'}])
        auto = 'auto_attack,if=!buff.prowl.up&!buff.shadowmeld.up'
        source = ('actions.precombat=cat_form,if=buff.cat_form.down\nactions.precombat+=/prowl\n'
                  'actions=tigers_fury\nactions+=/' + auto + '\nactions.extra=auto_shot')
        result = compile_plan(plan, source)
        self.assertIn('actions.precombat=cat_form,if=buff.cat_form.down', result)
        self.assertIn('actions=' + auto + '\nactions+=/call_action_list', result)
        for token in ('=prowl', '/prowl', 'tigers_fury', 'auto_shot'):
            self.assertNotIn(token, result)
        result = compile_plan(dict(plan, mode='opener'), source)
        self.assertEqual(result.count(auto), 1)
        self.assertLess(result.index(auto), result.index('lm_cast_01'))
        self.assertIn('actions+=/tigers_fury', result)
        self.assertIn('actions.precombat+=/prowl', result)
        self.assertIn('actions.extra=auto_shot', result)
        hunter = compile_plan(plan, 'actions.precombat=summon_pet,if=talent.unbreakable_bond\nactions=auto_shot')
        self.assertIn('actions.precombat=summon_pet,if=talent.unbreakable_bond\nactions=auto_shot\n', hunter)
        self.assertNotIn('auto_attack', compile_plan(plan, 'actions=frostbolt'))
        with self.assertRaises(ValueError):
            compile_plan(plan, 'actions=auto_attack/tigers_fury')

    def test_private_cast_plan_uses_frozen_resources(self):
        from botend.services.simc_run_control import build_frozen_run_input
        from botend.tests.simc_api_worker_fixtures import execution_backend
        self.user.dashboard_user_groups.create(name='模拟', permission_codes=['simc.workflow'])
        backend = execution_backend()
        template, apl = self._task_resources()
        template.content = '{simulation_options}\n{player_identity}\n{equipment}\n{talents}\n{action_list}\n{output_options}'
        template.save()
        self._apl(name='个人', content='actions=/execute', is_system=False, owner_user_id=self.user.pk,
                  source=SimcApl.SOURCE_USER)
        self._apl(name='PTR', content='actions=/rampage', source=SimcApl.SOURCE_PTR_PREPARED,
                  validated_content_hash=hashlib.sha256(b'actions=/rampage').hexdigest())
        url = '/api/simc-apl-candidates/?spec=warrior_fury&cast_skills=1'
        self.assertEqual([r['skill'] for r in self.client.get(url).json()['data']], ['bloodthirst'])
        self.assertEqual([r['skill'] for r in self.client.get(url+'&use_ptr=1').json()['data']], ['rampage'])

        def submit(**changes):
            data = dict(name='起手测试', spec='fury', backend_id=backend.pk, player_source={'type': 'default'},
                        base_template_id=template.id, selected_apl_id=apl.id, talent_string_id=self.talent.id,
                        fight_style='Patchwerk', time=30, target_count=1)
            return self.client.post('/api/simc-task/', data=dict(data, **changes), content_type='application/json').json()

        cast = {'skill': 'bloodthirst'}
        for bad in [None, {}, [], [{'wait': 100}], [cast, {'wait': True}], [cast, {'wait': -1}],
                    [cast, {'wait': 101}], [{'skill': 'execute'}], [{'skill': 'rampage'}],
                    [{'skill': 'bloodthirst:wait'}], [{'skill': 'bloodthirst\niterations=1'}], [dict(cast, extra=1)]]:
            with self.subTest(bad=bad):
                self.assertFalse(submit(cast_plan=dict(mode='only', steps=bad))['success'])
        plan = dict(mode='opener', steps=[cast, {'wait': 1500}, cast])
        self.assertFalse(submit(cast_plan=plan, additional_simc_input='iterations=1')['success'])
        self.assertFalse(SimcTask.objects.filter(user_id=self.user.pk).exists())
        for mode in ('opener', 'only', None):
            response = submit(**({'cast_plan': dict(plan, mode=mode)} if mode else {}))
            self.assertTrue(response['success'], response)
            task = SimcTask.objects.get(pk=response['data']['id'])
            self.assertEqual(task.apl_version.payload['content'], 'actions=/bloodthirst')
            code, _ = build_frozen_run_input(task, SimpleNamespace(candidate_params={}), enrich_hero=False)
            if not mode:
                self.assertNotIn('lm_cast_', code)
                self.assertIn('actions=/bloodthirst', code)
                continue
            self.assertEqual(code.count('+=/bloodthirst'), 3 if mode == 'opener' else 2)
            self.assertIn('lm_pause_02:wait,sec=1.5', code)
            self.assertIn('max_time=30', code)
            self.assertIn('vary_combat_length=0', code)
            self.assertEqual('actions+=/wait,sec=1' in code, mode == 'only')

        from botend.services.simc_sequence import REVISION
        from botend.services.task_rerun import create_rerun, TaskRerunError
        backend, _ = type(backend).objects.get_or_create(identifier='production', defaults={'name': '本地验证'})
        backend.is_active = True
        backend.current_version = REVISION
        backend.local_worker_enabled = False
        backend.save()
        long_plan = dict(mode='sequence', steps=[cast] * 102)
        with patch('botend.services.simc_sequence.ready', return_value={}):
            self.assertFalse(submit(cast_plan=long_plan)['success'])
        available = {'backend': backend.pk, 'sha256': 'a' * 64}
        with patch('botend.services.simc_sequence.ready', return_value=available):
            response = submit(cast_plan=long_plan)
            self.assertTrue(response['success'], response)
            task = SimcTask.objects.get(pk=response['data']['id'])
            self.assertEqual(task.execution_owner, SimcTask.EXECUTION_OWNER_LOCAL)
            self.assertGreater(task.simulation_params['max_time'], 30)
            code, _ = build_frozen_run_input(task, SimpleNamespace(candidate_params={}), enrich_hero=False)
            self.assertIn('lm_cast_102', code)
            self.assertIn('actions+=/lm_finish_v1', code)
            copy = create_rerun(task.id, self.user.id)
            self.assertEqual(copy.mode_params, task.mode_params)
            self.assertEqual(copy.execution_owner, task.execution_owner)
        for receipt in ({}, dict(available, sha256='b' * 64)):
            with patch('botend.services.simc_sequence.ready', return_value=receipt), self.assertRaises(TaskRerunError):
                create_rerun(task.id, self.user.id)

    def test_cast_plan_long_single_pass_and_terminal(self):
        from botend.services.simc_cast_plan import compile_plan
        source = 'actions.precombat=snapshot_stats\nactions=auto_attack\nactions+=/bloodthirst'
        for length in (41, 105, 500):
            steps = [{'wait': 100}] * (length - 1) + [{'skill': 'raging_blow'}]
            for mode in ('timed', 'sequence', 'opener', 'only'):
                code = compile_plan(dict(mode=mode, steps=steps), source, {'raging_blow'})
                self.assertEqual(code.count('sequence,name=lm_cast_'), length)
                self.assertIn(f'lm_cast_{length},if=variable.lm_cursor={length}:raging_blow', code)
                self.assertEqual(code.count('auto_attack'), 1)
                self.assertNotIn('actions.lm_cast_', code)
                self.assertEqual(code.endswith('actions+=/lm_finish_v1'), mode == 'sequence')
                self.assertEqual('actions+=/bloodthirst' in code, mode in ('opener', 'timed'))

    def test_sequence_page_private_results_and_identical_rerun(self):
        from botend.tests.simc_api_worker_fixtures import execution_backend
        page = '/dashboard/openers/'
        self.assertEqual(self.client.get('/dashboard/?section=simc-workflow&cast=1').url, page)
        self.assertEqual(self.client.get(page).status_code, 403)
        self.user.dashboard_user_groups.create(name='编排', permission_codes=['simc.workflow'])
        template, apl = self._task_resources()
        backend = execution_backend()
        opened = self.client.get(page)
        self.assertContains(opened, 'data-opener-link', count=1)
        self.assertContains(opened, 'class="submenu-item" data-dashboard-section="openers"')
        self.assertContains(opened, 'id="cast-tabs"')
        self.assertContains(opened, '模拟技能编排器')
        self.assertContains(opened, 'id="cast-editor"')
        self.assertTemplateUsed(opened, 'dashboard/index.html')
        self.assertContains(opened, 'id="sidebar"', count=1)
        self.assertContains(opened, 'id="sidebar-toggle"')
        self.assertContains(opened, 'dashboard/js/dashboard_shell.js')
        self.assertContains(opened, 'window.DASHBOARD_DEFAULT_SECTION = "openers"')
        self.assertContains(opened, 'href="/dashboard/openers/" aria-current="page"')
        self.assertContains(opened, 'id="simc-workbench-import-panel"', count=1)
        self.assertContains(opened, 'value="30,1" selected')
        self.assertContains(opened, 'id="simc-sim-time" type="number" min="1" value="30"')
        self.assertContains(opened, '本页暂停提交')
        self.assertContains(opened, 'id="cast-base" disabled')
        self.assertNotContains(self.client.get(page), 'id="simc-workbench"')
        normal = self.client.get('/dashboard/?section=simc-workflow')
        self.assertContains(normal, 'id="cast-entry"')
        self.assertNotContains(normal, 'id="cast-editor"')
        self.assertNotContains(normal, 'value="30,1"')
        self.assertContains(normal, 'id="simc-sim-time" type="number" min="1" value="300"')
        payload = dict(name='连续模拟', spec='fury', backend_id=backend.pk,
                       player_source={'type': 'default'}, base_template_id=template.id,
                       selected_apl_id=apl.id, talent_string_id=self.talent.id,
                       fight_style='Patchwerk', time=30, target_count=1)
        api = '/api/simc-task/'
        plan = {'mode': 'only', 'steps': [{'skill': 'bloodthirst'}]}
        def submit(body):
            res = self.client.post(api, data=body, content_type='application/json').json()
            self.assertTrue(res['success'], res)
            return SimcTask.objects.get(pk=res['data']['id'])
        from botend.services.simc_cast_plan import compile_plan
        original = 'actions=bloodthirst,if=rage<80'
        default = {'mode': 'default', 'steps': []}
        self.assertEqual(compile_plan(default, original), original)
        with self.assertRaises(ValueError):
            compile_plan(dict(default, steps=plan['steps']), original)
        baseline = submit(dict(payload, cast_plan=default))
        self.assertEqual(baseline.simulation_params['vary_combat_length'], 0)
        first = submit(dict(payload, cast_plan=plan))
        endpoint = f'/api/simc-workbench/tasks/{first.pk}/?cast_result=1'
        self.assertEqual(self.client.get(endpoint).status_code, 403)
        self.user.dashboard_user_groups.create(name='查看', permission_codes=['simc.history'])
        self.assertNotContains(self.client.get(page), '本页暂停提交')
        self.assertEqual(self.client.get(endpoint).json()['data']['simulation_params']['cast_plan'], plan)
        other = submit(payload)
        self.assertEqual(self.client.get(f'/api/simc-workbench/tasks/{other.pk}/?cast_result=1').status_code, 404)
        repeat = submit({'action': 'rerun', 'id': first.pk})
        self.assertEqual(repeat.source_task_id, first.pk)
        self.assertNotEqual(repeat.pk, first.pk)
        self.assertEqual(repeat.simulation_params, first.simulation_params)
        self.assertEqual(repeat.apl_version_id, first.apl_version_id)
        stranger = User.objects.create_user(username='other-reader')
        stranger.dashboard_user_groups.create(name='独立历史', permission_codes=['simc.history'])
        self.client.force_login(stranger)
        self.assertEqual(self.client.get(endpoint).status_code, 404)
        self.assertEqual(self.client.get(f'/api/simc-workbench/tasks/{baseline.pk}/?cast_result=1').status_code, 404)
        self.assertEqual(self.client.get(endpoint.replace('cast_result', 'rerun_form')).status_code, 404)
        run = first.simulation_runs.create(sequence=1)
        artifact = first.artifacts.create(run=run, artifact_type='html_report', file_path='private.html')
        for path in (endpoint.split('?')[0], f'/dashboard/simc/tasks/{first.pk}/',
                     f'/api/simc-workbench/tasks/{first.pk}/runs/{run.pk}/input/',
                     f'/api/simc-workbench/artifacts/{artifact.pk}/',
                     f'/api/simc-workbench/artifacts/{artifact.pk}/preview/'):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)

    def test_task_default_source_is_frozen_without_preexisting_profile(self):
        template, apl = self._task_resources()
        response = self.client.post('/api/simc-task/', data=json.dumps({
            'name': 'Default source task', 'spec': 'fury',
            'player_source': {'type': 'default'},
            'base_template_id': template.id, 'selected_apl_id': apl.id,
            'talent_string_id': self.talent.id,
            'fight_style': 'Patchwerk', 'time': 300, 'target_count': 1,
        }), content_type='application/json')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['success'], response.json())
        task = SimcTask.objects.select_related('profile', 'profile_version').get(id=response.json()['data']['id'])
        self.assertEqual(task.profile.player_config_mode, 'manual_equipment')
        self.assertEqual(task.profile.spec, 'fury')
        self.assertIn('warrior="Default Fury"', task.profile_version.payload['player_equipment'])
        self.assertEqual(SimcProfile.objects.filter(user_id=self.user.id).count(), 1)

    def test_task_addon_source_accepts_standard_profile_source_and_freezes_player_block(self):
        template, apl = self._task_resources()
        addon = 'source=default\n' + DEFAULT_PLAYER + '\nactions=/malicious_override\n'
        response = self.client.post('/api/simc-task/', data=json.dumps({
            'name': 'Addon source task', 'spec': 'fury',
            'player_source': {'type': 'simc_addon', 'simc_code': addon},
            'base_template_id': template.id, 'selected_apl_id': apl.id,
            'talent_string_id': self.talent.id,
            'use_ptr': True,
        }), content_type='application/json')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['success'], response.json())
        task = SimcTask.objects.select_related('profile_version', 'apl_version').get(id=response.json()['data']['id'])
        self.assertIs(task.profile_version.payload['use_ptr'], True)
        self.assertIn('source=default', task.profile_version.payload['player_equipment'])
        self.assertNotIn('actions=', task.profile_version.payload['player_equipment'])
        self.assertEqual(task.apl_version.payload['content'], 'actions=/bloodthirst')

    def test_task_rejects_source_spec_conflict_without_persisting_profile(self):
        template, apl = self._task_resources()
        response = self.client.post('/api/simc-task/', data=json.dumps({
            'name': 'Conflicting source', 'spec': 'arms',
            'player_source': {'type': 'simc_addon', 'simc_code': DEFAULT_PLAYER},
            'base_template_id': template.id, 'selected_apl_id': apl.id,
            'talent_string_id': self.talent.id,
        }), content_type='application/json')

        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('专精', response.json()['error'])
        self.assertFalse(SimcProfile.objects.filter(user_id=self.user.id).exists())
        self.assertFalse(SimcTask.objects.exists())

    def test_task_battlenet_source_is_frozen_without_preexisting_profile(self):
        template, apl = self._task_resources()
        preflight = {
            'simc_ready': True, 'warnings': [],
            'simc_config': {
                'player_config_mode': 'battlenet',
                'battlenet_region': 'eu', 'battlenet_realm': 'Kazzak',
                'battlenet_character': 'Bloodmastêr', 'spec': 'fury', 'talent': 'BN_BUILD',
                'player_equipment': 'warrior="Bloodmastêr"\nspec=fury\nhead=,id=212048',
                'gear_strength': 5000, 'gear_crit': 1000, 'gear_haste': 2000,
                'gear_mastery': 3000, 'gear_versatility': 4000,
            },
        }
        with patch('botend.dashboard.api.fetch_battlenet_character_preflight', return_value=preflight):
            response = self.client.post('/api/simc-task/', data=json.dumps({
                'name': 'Battle.net source task', 'spec': 'fury',
                'player_source': {'type': 'battlenet', 'region': 'eu', 'realm': 'Kazzak', 'character': 'Bloodmastêr'},
                'base_template_id': template.id, 'selected_apl_id': apl.id,
            'talent_string_id': self.talent.id,
            }), content_type='application/json')

        self.assertEqual(response.status_code, 200, response.content)
        task = SimcTask.objects.select_related('profile_version').get(id=response.json()['data']['id'])
        self.assertEqual(task.profile_version.payload['battlenet_character'], 'Bloodmastêr')
        self.assertIn('warrior="Bloodmastêr"', task.profile_version.payload['player_equipment'])
        self.assertIsNone(task.profile_version.payload['gear_crit'])
        self.assertEqual(task.talent_version.payload['talent'], self.talent.talent)

    def test_generic_base_template_is_valid_for_target_spec_task(self):
        template, apl = self._task_resources()
        template.spec = 'default'
        template.save(update_fields=['spec'])
        response = self.client.post('/api/simc-task/', data=json.dumps({
            'name': 'Generic base template task', 'spec': 'fury',
            'player_source': {'type': 'default'},
            'base_template_id': template.id, 'selected_apl_id': apl.id,
            'talent_string_id': self.talent.id,
        }), content_type='application/json')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['success'], response.json())
        self.assertTrue(SimcTask.objects.filter(id=response.json()['data']['id']).exists())

    def test_instant_profile_rolls_back_when_task_resource_validation_fails(self):
        self._task_resources()
        response = self.client.post('/api/simc-task/', data=json.dumps({
            'name': 'Atomic rollback', 'spec': 'fury',
            'player_source': {'type': 'default'},
            'base_template_id': 999999, 'selected_apl_id': 999999,
        }), content_type='application/json')

        self.assertFalse(response.json()['success'])
        self.assertFalse(SimcProfile.objects.filter(user_id=self.user.id).exists())
        self.assertFalse(SimcTask.objects.exists())

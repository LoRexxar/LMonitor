"""双分支公开范围、跨版本回读及三路 Agent 对比的隔离库回归。"""

from hashlib import sha256
from io import StringIO
import json
from types import SimpleNamespace
from unittest.mock import patch

from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from botend.constants.hero_talents import spec_hero_subtree_ids
from botend.models import (
    SimcApl, SimcBackendBinary, SimcContentTemplate, SimcProfile, SimcReferencePublication,
    SimcReferenceSimulation, SimcReferenceSimulationConfig, SimcReferenceSimulationSettings,
    SimcTalentString, SimcTask,
)
from botend.services import simc_ptr_apl_selection as selection
from botend.services.simc_ptr_inputs import (
    _equipment_slots, normalize_equipment_ilevel, prepare_ptr_apl_refresh, prepare_ptr_inputs,
    publish_ptr_apl_refresh, publish_ptr_inputs,
)
from botend.services.simc_reference_ranking_index import refresh_configs
from botend.services.simc_reference_simulations import initialize_configs, maintain_simulations, snapshot
from botend.services.simc_run_control import build_frozen_run_input
from botend.services.simc_task_service import initialize_task_runs
from botend.tests.simc_apl_symbol_test_utils import get_or_create_symbol_scope
from botend.tests import test_simc_ptr_inputs as fixtures
from botend.tests.test_simc_ptr_inputs import BASE_TEMPLATE, BUILD, EQUIPMENT, REVISION, SPEC


class PtrPanelTests(TestCase):
    def setUp(self):
        fixtures.PtrInputPreparationTests.setUp(self)
        self.user = get_user_model().objects.create_superuser('模拟管理员', password='test')
        self.backend, _ = SimcBackendBinary.objects.update_or_create(
            identifier='production', defaults=dict(current_version=REVISION, game_build=BUILD, is_active=True))
        self.template = SimcContentTemplate.objects.create(name='共享', spec='all', content=BASE_TEMPLATE)
        get_or_create_symbol_scope(simc_revision=REVISION, wow_build=BUILD, symbol_kind='action',
                                   token='execute', defaults={'is_active': True})
        self.gear = SimcProfile.objects.create(
            system_key=f'ptr_prepared:{SPEC}', source='ptr_prepared', use_ptr=True, name='准备装备',
            spec=SPEC, class_name='warrior', player_config_mode='manual_equipment',
            player_equipment=EQUIPMENT, sync_version=REVISION)
        for hero, letter in ((60, 'A'), (61, 'B')):
            SimcTalentString.objects.create(
                name=f'配点{hero}', spec=SPEC, system_key=f'ptr_prepared:{REVISION}:{SPEC}:{hero}',
                is_system=True, talent=letter * 32, hero_talent_names=['屠戮者' if hero == 60 else '山丘领主'])
        report = prepare_ptr_apl_refresh(self.snapshot, specs=[SPEC], validate=lambda *a, **k: None)
        publish_ptr_apl_refresh(report)
        self.apl = SimcApl.objects.get(source='ptr_prepared')
        self.talents = list(SimcTalentString.objects.order_by('pk'))
        self.live = SimcApl.objects.create(
            name='正式服上游', spec=SPEC, class_name='warrior', source='simc_upstream',
            content='actions=/execute', is_system=True, is_selectable=True)
        SimcApl.objects.create(name='用户默认', spec=SPEC, class_name='warrior', source='user',
                               content='actions=/wait', is_system=True, is_selectable=True)

    def command(self, name, *args):
        out = StringIO()
        call_command(name, *args, '--spec', SPEC, stdout=out)
        return json.loads(out.getvalue())

    def test_uniform_preserves_other_options_and_normal_preparation(self):
        raw = ('warrior="名字"\r\nshirt=,id=1,ilevel=22\r\ntabard=x,id=2\r\n'
               'off_hand=x,id=4,bonus_id=1/3  # 注释\r\nhead=,id=6,ilevel=5,gem_id=2,enchant_id=8\r\nrace=orc')
        expected = raw.replace('ilevel=5', 'ilevel=380').replace('1/3  ', '1/3,ilevel=380  ')
        self.assertEqual(normalize_equipment_ilevel(raw), expected)
        self.assertEqual(normalize_equipment_ilevel(expected), expected)
        report = prepare_ptr_inputs(self.snapshot, specs=[SPEC], uniform_ilevel=380)
        gear = report['specializations'][0]['profile']['content']
        self.assertEqual({lv for _, lv in _equipment_slots(gear).values()}, {380})
        with self.assertRaises(CommandError):
            call_command('prepare_ptr_simc_inputs', '--snapshot-id', str(self.snapshot.pk), '--uniform-ilevel', '0')

    def test_refresh_revision_and_reference_preserve_codes_and_fail_closed(self):
        new = 'b' * 40
        healer = 'priest_holy'
        refs = [{'hero_id': hero, 'hero_name': str(hero), 'code': str(hero) * 22, 'validation': 'reference'}
                for hero in spec_hero_subtree_ids('Priest', 'Holy')]
        publish_ptr_inputs({'game_build': BUILD, 'simc_revision': REVISION, 'specializations': [
            dict(spec=healer, profile=dict(validation='reference', content=EQUIPMENT, source='mplus_support'),
                 hero_talents=refs, apl=dict(validation='missing'))]})
        self.snapshot.simc_revision = new
        self.snapshot.game_build = '12.2.0.71371'
        self.ptr_apl.sync_version = new
        self.ptr_apl.save()
        seen = []

        def gear(content, role):
            if role == 'healer':
                raise ValueError('No active players in sim!')
            return dict(slots={k: dict(id=i, ilevel=lv) for k, (i, lv) in _equipment_slots(content).items()})

        def talent(spec, equipment, code):
            seen.append(code)
            if spec == healer:
                raise ValueError('仅资料')
            return dict(hero_id=60 if code.startswith('A') else 61, ranks={1: 1})

        inspector = SimpleNamespace(inspect_gear=gear, inspect_talent=talent, catalog={})
        opts = dict(specs=[SPEC, healer], inspector=inspector, validate=lambda *a, **k: None, uniform_ilevel=380)
        with patch.object(inspector, 'inspect_talent', side_effect=ValueError('英雄树不符')):
            with self.assertRaises(ValueError):
                publish_ptr_apl_refresh(prepare_ptr_apl_refresh(self.snapshot, **opts))
        self.gear.refresh_from_db()
        self.assertEqual(self.gear.sync_version, REVISION)
        publish_ptr_apl_refresh(prepare_ptr_apl_refresh(self.snapshot, **opts))
        self.assertEqual(len(seen), 4)
        self.assertEqual(SimcTalentString.objects.filter(system_key__contains=new).count(), 4)
        self.assertFalse(SimcTalentString.objects.filter(system_key__contains=REVISION, is_active=True).exists())
        self.assertEqual(set(SimcTalentString.objects.filter(is_selectable=False).values_list('talent', flat=True)),
                         {row['code'] for row in refs})
        self.assertFalse(SimcProfile.objects.get(spec=healer).is_active)
        for row in SimcProfile.objects.filter(source='ptr_prepared'):
            self.assertEqual(row.sync_version, new)
            self.assertEqual({lv for _, lv in _equipment_slots(row.player_equipment).values()}, {380})
        self.assertEqual(SimcTalentString.objects.filter(default_apl=self.apl).count(), 2)

    def test_comparison_agent_tasks_two_batches_and_partial_failure(self):
        scope = self.apl.validation_diagnostics[0]
        scope['talent_content_variants'] = {sha256(('A' * 32).encode()).hexdigest(): 'actions=/variant'}
        self.apl.save()
        batches = [self.command('select_ptr_best_apls', '--submit', '--snapshot-id', str(self.snapshot.pk),
                                '--user-id', str(self.user.pk), '--batch-targets', str(count)) for count in (1, 5)]
        self.assertEqual(SimcTask.objects.count(), 4)
        self.assertIsNone(selection.collect(batches)['specs'][SPEC]['winner'])
        for task in SimcTask.objects.all():
            self.assertEqual(task.execution_owner, 'agent')
            self.assertEqual(task.mode, 'comparison')
            self.assertEqual(task.simulation_params['target_error'], 0.5)
            self.assertEqual(task.simulation_params['iterations'], 500)
            runs = initialize_task_runs(task)
            self.assertEqual(len(runs), 3)
            self.assertEqual([r.candidate_key for r in runs if r.candidate_params['is_base']], [selection.MID3])
            self.assertEqual(runs[2].candidate_params['apl_override'], self.live.content)
            if task.talent_string.talent.startswith('A'):
                self.assertEqual(runs[0].candidate_params['apl_override'], 'actions=/variant')
            for run, dps in zip(runs, [98, 100, 180]):
                run.status = 'failed' if dps == 180 and task.simulation_params['desired_targets'] == 5 else 'completed'
                run.result_summary = dict(dps=dps)
                run.save()
            task.current_status = 2
            task.save()
        self.assertIsNone(selection.collect(batches[:1], apply=True)['specs'][SPEC]['winner'])
        with self.assertRaises(ValueError):
            selection.collect([batches[0], batches[0]], apply=True)
        with patch('pathlib.Path.read_text', side_effect=[json.dumps(row) for row in batches]):
            output = StringIO()
            call_command('select_ptr_best_apls', '--collect', 'one.json', 'five.json', '--apply', stdout=output)
        result = json.loads(output.getvalue())['specs'][SPEC]
        self.assertEqual(result['winner'], selection.MID3)
        self.assertEqual(result['scores'][selection.MID2]['passed'], 2)
        self.apl.refresh_from_db()
        self.assertEqual(self.apl.content_for_talent('A' * 32), self.ptr_apl.content)
        self.assertEqual(self.apl.validated_content_hash, sha256(self.ptr_apl.content.encode()).hexdigest())
        self.assertEqual(self.apl.validation_diagnostics[-1]['results'], result['results'])
        self.assertEqual(SimcTalentString.objects.filter(default_apl=self.apl).count(), 2)

    def test_score_requires_four_successful_coordinates_and_uses_relative_dps(self):
        rows = [{'dps': {selection.NORMALIZED: a, selection.MID3: b}}
                for a, b in ((120, 100), (110, 100), (1000, 1100), (1000, 1100))]
        self.assertIsNone(selection.score(rows[:3])[1])
        scores, winner = selection.score(rows)
        self.assertEqual(winner, selection.NORMALIZED)
        self.assertAlmostEqual(scores[winner]['score'], (1 / 1.1 ** 2) ** 0.25)

    def test_agent_queue_uses_frozen_inputs_and_never_claims_live_slots(self):
        self.command('publish_ptr_reference_panel', '--enqueue', '--user-id', str(self.user.pk))
        maintain_simulations(batch_size=4)
        self.assertEqual(SimcReferenceSimulation.objects.filter(status='submitted', task__execution_owner='agent',
                                                                config__use_ptr=True).count(), 4)
        manifest = selection.submit(self.snapshot.pk, self.user.pk, specs=[SPEC])
        task = SimcTask.objects.get(pk=manifest['tasks'][0]['task_id'])
        for run in initialize_task_runs(task):
            code, _ = build_frozen_run_input(task, run, enrich_hero=False)
            for option in ('ptr=1', 'target_error=0.5', 'iterations=500', 'max_time=300'):
                self.assertIn(option, code.splitlines())
            self.assertIn(run.candidate_params['apl_override'].strip(), code)

    def test_internal_mid3_is_compared_but_unselectable_mid2_is_not(self):
        for row in (self.ptr_apl, self.live):
            row.is_selectable = False
            row.save()
        manifest = selection.submit(self.snapshot.pk, self.user.pk, specs=[SPEC], targets=(1,))
        self.assertIn(selection.MID2, manifest['skipped'][SPEC])
        for task in SimcTask.objects.all():
            self.assertEqual(task.apl_id, self.apl.pk)
            runs = initialize_task_runs(task)
            self.assertEqual([r.candidate_key for r in runs], [selection.NORMALIZED, selection.MID3])
            self.assertTrue(runs[1].candidate_params['is_base'])
            self.assertEqual(runs[1].candidate_params['apl_override'], self.ptr_apl.content)
        self.ptr_apl.refresh_from_db()
        self.assertFalse(self.ptr_apl.is_selectable)

    def test_no_live_candidate_and_drift(self):
        self.live.is_active = False
        self.live.save()
        report = selection.submit(self.snapshot.pk, self.user.pk, specs=[SPEC])
        self.assertIn(selection.MID2, report['skipped'][SPEC])
        self.gear.player_equipment = normalize_equipment_ilevel(EQUIPMENT)
        self.gear.save()
        with self.assertRaisesMessage(ValueError, '冻结资源'):
            selection.collect([report], apply=True)

    def assert_navigation(self, html, branch, section=None):
        root = BeautifulSoup(html, 'html.parser').select_one('div.simc-module-navigation')
        self.assertIsNotNone(root)
        groups = root.find_all('nav', recursive=False)
        expected = [('simc-branch-switcher', '游戏版本', ['正式服', 'PTR 12.2'], branch)]
        if section:
            expected.append(('simc-module-tabs', '模拟资料页面导航', ['专精模拟资料', '模拟排行榜'], section))
        self.assertEqual(len(groups), len(expected))
        for nav, (css, label, links, current) in zip(groups, expected):
            self.assertIn(css, nav['class'])
            self.assertEqual(nav['aria-label'], label)
            self.assertEqual([a.text for a in nav.select('a')], links)
            self.assertEqual([a.text for a in nav.select('[aria-current="page"]')], [current])

    def test_publication_and_index_branch_routes_and_workspace(self):
        self.gear.player_equipment = normalize_equipment_ilevel(EQUIPMENT)
        self.gear.save(update_fields=['player_equipment'])
        self.command('publish_ptr_reference_panel', '--dry-run')
        self.assertFalse(SimcReferencePublication.objects.exists())
        live = SimcReferencePublication.objects.create(spec_key=SPEC, is_published=True)
        live.apls.add(self.live)
        live.profiles.add(self.gear)
        live.talents.add(*self.talents)
        settings, _ = SimcReferenceSimulationSettings.objects.update_or_create(
            use_ptr=True, defaults={'backend': None, 'template': self.template})
        if not settings.scenarios.exists():
            for count in (1, 5):
                settings.scenarios.create(name=str(count), simulation_params=dict(desired_targets=count, max_time=300, iterations=500))
        report = self.command('publish_ptr_reference_panel', '--enqueue', '--user-id', str(self.user.pk))
        self.assertEqual(report['queue']['created'], 4)
        self.assertEqual(self.command('publish_ptr_reference_panel', '--enqueue', '--user-id', str(self.user.pk))['queue']['skipped'], 4)
        self.assertEqual(list(live.apls.all()), [self.live])
        self.assertFalse(SimcReferenceSimulationConfig.objects.filter(use_ptr=False).exists())
        config = SimcReferenceSimulationConfig.objects.get(use_ptr=True)
        self.assertEqual(config.backend_id, self.backend.pk)
        public = SimcReferencePublication.objects.get(use_ptr=True)
        public.apls.add(self.live)
        wrong = SimcTalentString.objects.create(name='未验证', talent='未验证', system_key='wcl_ptr:x', spec=SPEC, is_system=True)
        public.talents.add(wrong)
        with self.assertRaises(ValueError):
            snapshot(config, self.gear, wrong, self.apl, 1)
        public.talents.remove(wrong)
        SimcReferenceSimulation.objects.update(status='completed', dps=110)
        refresh_configs()
        entry = reverse('portal_simc_reference_rankings_entry')
        self.assertEqual(self.client.get(entry).status_code, 200)
        board = self.client.get(entry, {'branch': 'ptr'}, follow=True)
        self.assertEqual(board.status_code, 200)
        self.assertTrue(board.context['entries'])
        self.assert_navigation(board.content.decode(), 'PTR 12.2', '模拟排行榜')
        self.assertIn('branch=ptr', board.context['return_url'])
        self.assertTrue(all('branch=ptr' in row['detail_url'] for row in board.context['entries']))
        self.assertEqual(self.client.get(board.request['PATH_INFO']).status_code, 404)
        url = reverse('portal_simc_reference')
        live_page = self.client.get(url, {'spec': SPEC})
        self.assertIsNone(live_page.context['profile'])
        self.assert_navigation(live_page.content.decode(), '正式服', '专精模拟资料')
        self.assertIsNone(live_page.context['talent'])
        self.assertEqual(live_page.context['apl'], self.live)
        from botend.services.simc_apl.readable import display_symbols
        with patch('botend.services.simc_reference.display_symbols', wraps=display_symbols) as symbols:
            response = self.client.get(url, {'spec': SPEC, 'branch': 'ptr', 'view': 'reference-apl'})
        self.assertEqual(symbols.call_args.kwargs, dict(branch='ptr', game_build=BUILD,
                                                      simc_revision=REVISION, source=self.apl.content))
        self.assertEqual(response.context['average_level'], 380)
        self.assertEqual(response.context['apl'], self.apl)
        self.assertEqual(response.context['profile'], self.gear)
        self.assertEqual(len(response.context['simulation_results']), 2)
        self.assertIn('branch=ptr', response.context['module_rankings_url'])
        self.assert_navigation(response.content.decode(), 'PTR 12.2', '专精模拟资料')
        partial = self.client.get(url, {'branch': 'ptr', 'spec': SPEC, 'hero': '60'},
                                  HTTP_X_SIMC_REFERENCE='workspace').json()
        self.assertIn('branch=ptr', partial['url'])
        self.assert_navigation(partial['navigation'], 'PTR 12.2', '专精模拟资料')
        self.assertIn('name="branch" value="ptr"', partial['html'])
        self.assertEqual(self.client.get(url, {'branch': 'ptr', 'spec': SPEC, 'apl': self.live.pk}).status_code, 404)
        self.client.force_login(self.user)
        for route in ('publication', 'settings', 'results', 'rankings_entry'):
            page = self.client.get(reverse('simc_reference_' + route), {'branch': 'ptr'}, follow=True)
            self.assertContains(page, 'PTR 12.2')
            self.assertTrue(page.context['use_ptr'])
            self.assert_navigation(page.content.decode(), 'PTR 12.2')
        initialize_configs()
        self.assertEqual(SimcReferencePublication.objects.filter(spec_key=SPEC).count(), 2)


class PtrPublicationMigrationTests(TransactionTestCase):
    def test_existing_publication_and_links_stay_live(self):
        previous = [('botend', '0307_wow_article_presentation')]
        executor = MigrationExecutor(connection)
        executor.migrate(previous)
        try:
            apps = executor.loader.project_state(previous).apps
            # 事务测试清空数据后，恢复 0311 导航迁移要求的初始分组。
            apps.get_model('botend', 'PortalNavigationGroup').objects.get_or_create(
                key='mythic', defaults={'name': '大秘境'})
            publication = apps.get_model('botend', 'SimcReferencePublication').objects.create(
                spec_key=SPEC, is_published=True)
            profile = apps.get_model('botend', 'SimcProfile').objects.create(spec=SPEC, name='既有正式服装备')
            publication.profiles.add(profile)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())
        live = SimcReferencePublication.objects.get(pk=publication.pk, use_ptr=False, is_published=True)
        self.assertEqual(live.profiles.get().pk, profile.pk)
        ptr = SimcReferencePublication.objects.create(spec_key=SPEC, use_ptr=True)
        self.assertFalse(ptr.profiles.exists())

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
    def test_empty_ptr_ranking_same_instant_allows_supplement(self):
        from botend.services import simc_ptr_reference_refresh as refresh

        index = dict(branch='ptr', zone_id=64, generated_at='2026-12-17T13:17:26+00:00')
        summary = dict(zone_id=64, generated_at='2026-12-17T21:17:26+08:00', selected_runs=[])
        provider = SimpleNamespace(resolved_version=SimpleNamespace(branch='ptr', current_build=BUILD))
        with (patch.object(refresh, 'load_ptr_spec_index', return_value=index),
              patch.object(refresh, 'load_ptr_spec_summary', return_value=summary),
              patch.object(refresh, 'resolve_ptr_talent_provider', return_value=provider),
              patch.object(refresh.selection, 'get_ptr_mplus_config',
                           return_value=SimpleNamespace(zone_id=64, sample_cap_per_spec=20)),
              patch.object(refresh.selection, 'rank_ptr_spec_samples_from_db', return_value={})):
            self.assertEqual(list(refresh.ranked_logs(SPEC, refresh.ranking_batch([SPEC]))), [])
            summary['generated_at'] = '2026-12-17T21:17:27+08:00'
            with self.assertRaisesRegex(ValueError, '不同批'):
                refresh.ranking_batch([SPEC])

    def test_refresh_rejects_wrong_actor_and_selects_first_valid_rank_per_tree(self):
        from botend.services import simc_ptr_reference_refresh as refresh

        _, talents, apl = selection.ptr_resources(SPEC, REVISION)
        provider = SimpleNamespace(get_decoder_node_list=lambda cls: [], resolved_version=SimpleNamespace(
            current_build=BUILD, granted_entries_json={'build': BUILD, 'specs': {'71': [1, 2]}}))
        rows = [dict(report_code='r', fight_id=i, actor_id=i, role='dps',
                     keystone_level=17, effective_level=17) for i in range(1, 5)]
        batch = None, None, provider, {('Warrior', 'Arms'): rows}
        facts = [dict(r, wcl_actor_id=r['actor_id'], talents_json=[dict(entry_id=1, points=1)]) for r in rows]
        facts[0]['wcl_actor_id'] = 99
        parsed = [dict(_log_talent_status='ok', talent_build_code=c * 32) for c in 'ABCD']
        ranks = dict.fromkeys(range(1, 85), 1)
        inspector = SimpleNamespace(inspect_talent=lambda s, e, c: dict(
            hero_id=61 if c.startswith('D') else 60, ranks=ranks, grants=set()))
        with (patch.object(refresh, '_log_record', side_effect=lambda r, cfg: r),
              patch.object(refresh, 'enrich_dungeon_records', return_value=facts),
              patch.object(refresh, 'prepare_log_talents', return_value=parsed),
              patch.object(refresh, 'observed_selection', side_effect=[ValueError('选项错位'), (60, ranks), (61, ranks)]),
              patch.object(refresh, 'verify_entries'), patch.object(refresh, 'validate_execution', return_value={})):
            picks, audit = refresh.choose_talents(SPEC, EQUIPMENT, talents, apl, [], batch, inspector)
        self.assertEqual([audit[0]['reason'], audit[1]['reason']], ['同场角色或职责不符', '选项错位'])
        self.assertEqual({h: v['rank'] for h, v in picks.items()}, {60: 3, 61: 4})

    def test_ptr_five_targets_merge_only_bloodlust(self):
        from botend.services.simc_ptr_reference_refresh import scene_params
        self.assertEqual(scene_params({'desired_targets': 5})['raid_buffs'], ['bloodlust'])
        original = ['bloodlust', 'skyfury', 'battle_shout', 'skyfury']
        self.assertEqual(scene_params({'desired_targets': 5, 'raid_buffs': original})['raid_buffs'],
                         ['battle_shout', 'skyfury', 'bloodlust'])

    def test_refresh_preserves_per_tree_apl_and_freezes_ptr_scenes(self):
        from botend.management.commands.refresh_ptr_reference import apply_plan, read_panel, state
        from botend.services.simc_composer import SIMC_RAID_BUFF_VALUES, render_simc_extra_option_lines
        from botend.services.simc_ptr_reference_refresh import bind_verified, digest, scene_params

        self.command('publish_ptr_reference_panel')
        from botend.models import SimcReferenceSimulationSettings
        multi = SimcReferenceSimulationSettings.objects.get(use_ptr=True).scenarios.get(
            simulation_params__desired_targets=5)
        multi.simulation_params.update(desired_targets=8, max_time=120)
        multi.save()
        panel = read_panel(self.snapshot, [SPEC])
        profile, talents, apl = panel[-1][SPEC]
        variant = 'actions=/execute\n'
        apl._ptr_hero_coverage()['talent_content_variants'] = {digest(talents[60].talent): variant}
        apl.save(update_fields=['validation_diagnostics'])
        plan = dict(before=state(panel), variant_hash=digest('[]'))
        for scene in panel[2]:
            scene.simulation_params = scene_params(scene.simulation_params)
        picks = {h: dict(code=t.talent, apl_sha256=digest(apl.content_for_talent(t.talent)))
                 for h, t in talents.items()}
        picks[60]['code'] = 'C' * 32
        bind_verified(apl, talents, picks)
        talents[60].talent = picks[60]['code']
        plan['after'] = state(panel)
        args = self.snapshot, [SPEC], json.loads(json.dumps(plan)), self.user.pk
        SimcProfile.objects.filter(pk=profile.pk).update(player_equipment=EQUIPMENT + '\n# 已变化')
        with self.assertRaisesRegex(ValueError, '漂移'):
            apply_plan(*args, False)
        SimcProfile.objects.filter(pk=profile.pk).update(player_equipment=EQUIPMENT)
        self.assertEqual(apply_plan(*args, False)['created'], 4)
        self.assertEqual(apply_plan(*args, False)['skipped'], 4)
        first = SimcReferenceSimulation.objects.first()
        first.status = 'failed'
        first.save(update_fields=['status'])
        self.assertEqual(apply_plan(*args, False)['created'], 1)
        maintain_simulations(batch_size=4)
        for row in SimcReferenceSimulation.objects.exclude(pk=first.pk):
            self.assertEqual(row.status, 'submitted', row.error)
            code, _ = build_frozen_run_input(row.task, initialize_task_runs(row.task)[0], enrich_hero=False)
            self.assertIn('set_bonus=midnight_season_3_4pc=1', code.splitlines())
            self.assertNotIn('midnight_season_2', code)
            params = row.snapshot['simulation_params']
            if params['desired_targets'] != 1:
                self.assertEqual((params['desired_targets'], params['max_time']), (8, 120))
            for buff in SIMC_RAID_BUFF_VALUES:
                enabled = params['desired_targets'] == 1 or buff in ('bloodlust', 'battle_shout')
                self.assertIn(f"override.{buff}={int(enabled)}", code.splitlines())
            if row.talent_id != talents[61].pk:
                self.assertNotEqual(row.talent_id, talents[60].pk)
                self.assertEqual(row.talent.talent, picks[60]['code'])
                self.assertEqual(row.task.apl_version.payload['content'], variant)
        self.assertEqual(render_simc_extra_option_lines('force_current_tier_4pc', {}),
                         ('set_bonus=midnight_season_2_4pc=1',))
        self.assertEqual(SimcTalentString.objects.get(pk=talents[60].pk).talent, plan['before']['specs'][SPEC]['talents']['60']['code'])
        apply_plan(*args, True)
        self.assertEqual(state(read_panel(self.snapshot, [SPEC])), plan['before'])
        self.assertEqual(SimcReferenceSimulation.objects.count(), 5)

    def test_refresh_variant_and_form_evidence(self):
        from botend.services.simc_ptr_reference_refresh import item_level, upgrade_bonuses

        def level(item, bonuses, rows=()):
            return item_level(item, upgrade_bonuses(item, bonuses, rows), rows, 380)[0]

        row = dict(variant_key='ptr-fabled:284155:389', upgrade_track='fabled',
                   item_level=389, bonus_ids=[13955, 14052, 13964, 13959, 13974])
        self.assertEqual(level(284155, row['bonus_ids'][::-1], [row]), 389)
        with self.assertRaises(ValueError):
            level(284155, [13955], [row])
        self.assertEqual(level(282502, [13955], [dict(row, variant_key='ptr2-tooltip:389', upgrade_track='')]), 389)
        self.assertEqual(level(281775, [12902, 13933]), 380)
        old = [12214, 13667, 13852, 12497, 13751, 14004, 13771, 8960, 8795, 13836]
        new = [12214, 13667, 12497, 14087, 14096, 13771, 8960, 8795, 14089]
        self.assertEqual(upgrade_bonuses(237847, old, []), new)
        self.assertEqual(level(237847, old), 376)
        self.assertEqual(level(237917, [12497, 14088]), 337)
        self.assertEqual(level(268265, [13334, 12854]), 344)
        self.assertEqual(level(281215, [12856]), 341)
        self.assertEqual(level(286483, [12889]), 380)
        self.assertEqual(item_level(159388, [12846], [], 380)[::2], (380, False))

    def test_internal_4pc_is_private_and_not_a_counted_set(self):
        from botend.services.simc_composer import PTR_REFERENCE_4PC, validate_simulation_options
        from botend.services.simc_ptr_native import NativePtrInspector

        for params in ({}, {'use_ptr': True}, {'use_ptr': False}):
            self.assertTrue(validate_simulation_options(dict(params, extra_options=[PTR_REFERENCE_4PC])))
        inspector = object.__new__(NativePtrInspector)
        with (patch.object(inspector, '_input', return_value=[]) as inputs,
              patch.object(inspector, '_run', side_effect=['', 'variable=ptr_set_0 value=0']),
              patch('pathlib.Path.read_text', return_value='# set_bonus=midnight_season_2_4pc=1'),
              patch.object(inspector, '_read_json', return_value={}),
              patch('botend.services.simc_ptr_native._select_json_gear_actor', return_value={})):
            gear = inspector.inspect_gear(EQUIPMENT, force_s3=True)
        self.assertNotIn('set_bonus=', inputs.call_args_list[0].args[2])
        self.assertIn('set_bonus=midnight_season_3_4pc=1', inputs.call_args_list[1].args[2])
        self.assertEqual(gear['counted_4pc_tokens'], ['midnight_season_2'])
        self.assertEqual(gear['forced_4pc_tokens'], ['midnight_season_3'])
        self.assertEqual(gear['active_4pc_tokens'], [])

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

    def test_explicit_ptr_alias_survives_scene_switch_without_changing_defaults(self):
        settings, _ = SimcReferenceSimulationSettings.objects.update_or_create(
            use_ptr=True, defaults={'backend': None, 'template': self.template})
        self.command('publish_ptr_reference_panel')
        public = SimcReferencePublication.objects.get(use_ptr=True)
        original = self.talents[0]
        alias = SimcTalentString.objects.create(
            name='手选方案', spec=SPEC, use_ptr=True, talent=original.talent,
            hero_talent_names=original.hero_talent_names, owner_user_id=self.user.pk)
        public.talents.add(alias)
        settings = SimcReferenceSimulationSettings.objects.get(use_ptr=True)
        if not settings.scenarios.exists():
            for count in (1, 5):
                settings.scenarios.create(name=str(count), simulation_params=dict(
                    desired_targets=count, max_time=300, iterations=500))
        multi = settings.scenarios.get(simulation_params__desired_targets=5)
        multi.simulation_params = dict(desired_targets=8, iterations=10000, max_time=120)
        multi.save()
        batch = self.command('publish_ptr_reference_panel', '--enqueue', '--user-id', str(self.user.pk))
        self.assertEqual(batch['queue']['created'], 4)
        from botend.management.commands.select_simc_scene import coordinates
        coords = list(coordinates('ptr', [SPEC]))
        self.assertEqual(len(coords), 4)
        self.assertEqual(sum(row[1] == multi.pk for row in coords), 2)
        self.assertIn(alias, public.talents.all())
        url = reverse('portal_simc_reference')
        params = dict(spec=SPEC, branch='ptr', view='reference-talents')
        page = self.client.get(url, params)
        self.assertNotEqual(page.context['talent'], alias)
        selected = self.client.get(url, dict(params, talent=alias.pk))
        self.assertEqual(selected.context['talent'], alias)
        options = BeautifulSoup(selected.content, 'html.parser').select('#reference-talent option')
        self.assertEqual(len(options), 2)
        for switch in selected.context['scene_switches']:
            self.assertIn(f'talent={alias.pk}', switch['url'])
            self.assertEqual(self.client.get(url + switch['url']).context['talent'], alias)
        public.talents.remove(alias)
        self.assertEqual(self.client.get(url, dict(params, talent=alias.pk)).status_code, 404)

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
        from botend.services.simc_composer import SIMC_RAID_BUFF_VALUES
        single = settings.scenarios.get(simulation_params__desired_targets=1)
        single.simulation_params['raid_buffs'] = list(SIMC_RAID_BUFF_VALUES)
        single.save(update_fields=['simulation_params'])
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
        self.assertEqual(snapshot(config, self.gear, wrong, self.apl, 1)['resources']['talent'][0], wrong.pk)
        public.talents.remove(wrong)
        with self.assertRaisesRegex(ValueError, '公开范围'):
            snapshot(config, self.gear, wrong, self.apl, 1)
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
        self.assertFalse(board.redirect_chain)
        self.assertIsNone(board.context['current'])
        self.assertEqual(self.client.get(entry, {'scenario': board.context['scenario_id']}).status_code, 404)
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
        cards = BeautifulSoup(response.content, 'html.parser').select('.reference-results dt')
        self.assertEqual({card.b.text: card.span.text for card in cards},
                         {'1T': '固定时长站桩 · 全团队增益', '5T': '固定时长站桩 · 无团队增益'})
        self.assertContains(board, '固定时长站桩 · 全团队增益')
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

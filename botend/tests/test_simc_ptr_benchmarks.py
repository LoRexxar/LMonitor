from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse

from botend.models import (
    SeasonMeta, SimcApl, SimcAplSymbol, SimcBackendBinary, SimcBenchmarkPanel,
    SimcContentTemplate, SimcProfile, SimcTalentString, WowItemVariantSnapshot,
)
from botend.services.simc_benchmark_config import build_execution_plan, resolve_default_benchmark_resources
from botend.services.simc_benchmark_execution import create_execution, rerun_failed_cases
from botend.services.simc_ptr_benchmarks import (
    DPS_SLUG, TRINKET_SLUG, build_ptr_dps_benchmark_payload, build_ptr_trinket_benchmark_payload,
)
from botend.services.simc_run_control import build_frozen_run_input
from botend.services.simc_task_service import TaskCreationError, initialize_task_runs, prepare_task_creation
from botend.tests.simc_benchmark_test_fixtures import benchmark_trinket
from botend.tests.test_simc_default_player_templates import APL_CONTENT, BASE_TEMPLATE, DEFAULT_PLAYER


SPEC = 'warrior_fury'


class PtrBenchmarkTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username='ptr-benchmark', is_superuser=True)
        self.backend, _ = SimcBackendBinary.objects.update_or_create(identifier='production', defaults={
            'name': '正式服与 PTR', 'is_active': True, 'current_version': 'a' * 40, 'game_build': '12.1.7.71263',
        })
        SimcAplSymbol.objects.get_or_create(token='auto_attack', symbol_kind=SimcAplSymbol.KIND_ACTION)
        self.template = SimcContentTemplate.objects.create(
            name='公共基础模板', spec='default', content=BASE_TEMPLATE, is_selectable=True,
        )
        self.live = self.create_profile(False)
        self.ptr = self.create_profile(True)
        self.live_apl = self.create_apl(False)
        self.ptr_apl = self.create_apl(True)
        self.live_talent = self.create_talent(self.live.system_key, 'LIVE_BUILD')
        self.ptr_talent = self.create_talent(self.ptr.system_key, 'PTR_BUILD')

    def create_profile(self, use_ptr, source=SimcProfile.SOURCE_SIMC_UPSTREAM, system_key=None):
        return SimcProfile.objects.create(
            name='测试服玩家' if use_ptr else '正式服玩家', use_ptr=use_ptr, class_name='warrior',
            spec=SPEC, source=source, system_key=system_key,
            player_config_mode='manual_equipment',
            player_equipment=DEFAULT_PLAYER.replace('talents=UPSTREAM_BUILD\n', ''),
        )

    def create_apl(self, use_ptr):
        source = SimcApl.SOURCE_SIMC_UPSTREAM_PTR if use_ptr else SimcApl.SOURCE_SIMC_UPSTREAM
        return SimcApl.objects.create(
            name=source, spec=SPEC, class_name='warrior', source=source, content=APL_CONTENT,
            is_active=True, is_system=True, is_selectable=True,
        )

    def create_talent(self, key, code, *, selectable=True):
        return SimcTalentString.objects.create(
            name=key, system_key=key, spec=SPEC, talent=code, is_system=True, is_selectable=selectable,
        )

    def sync(self, kind='dps', *, specs=SPEC, **options):
        out = StringIO()
        call_command('sync_ptr_benchmark_panels', kind=kind, specs=specs, stdout=out, **options)
        return json.loads(out.getvalue())['panels'][0]

    def test_resources_prefer_same_branch_and_dedupe_upstream_and_log_talents(self):
        prefix = f'wcl_ptr:{SPEC}'
        wcl_profile = self.create_profile(True, source=SimcProfile.SOURCE_WCL, system_key=prefix)
        duplicate = self.create_talent(f'{prefix}:1', 'PTR_BUILD')
        popular = self.create_talent(f'{prefix}:2', 'LOG_BUILD')
        self.create_talent(f'{prefix}:3', 'UNSELECTABLE', selectable=False)
        selected = resolve_default_benchmark_resources(
            [SPEC], self.owner.pk, use_ptr=True, include_wcl_talents=True,
        )[SPEC]
        self.assertEqual((selected['backend'], selected['profile'], selected['apl'], selected['talent']),
                         (self.backend, self.ptr, self.ptr_apl, self.ptr_talent))
        self.assertEqual(selected['talents'], [self.ptr_talent, popular])
        live = resolve_default_benchmark_resources([SPEC], self.owner.pk)[SPEC]
        self.assertEqual((live['profile'], live['apl'], live['talent']), (self.live, self.live_apl, self.live_talent))
        SimcProfile.objects.filter(pk=self.ptr.pk).update(is_active=False)
        SimcTalentString.objects.filter(pk=self.ptr_talent.pk).update(is_active=False)
        SimcApl.objects.filter(pk=self.ptr_apl.pk).update(is_selectable=False)
        with self.assertRaisesMessage(ValidationError, 'PTR APL'):
            resolve_default_benchmark_resources([SPEC], self.owner.pk, use_ptr=True)
        selected = resolve_default_benchmark_resources(
            [SPEC], self.owner.pk, use_ptr=True, include_wcl_talents=True, allow_live_apl_fallback=True,
        )[SPEC]
        self.assertEqual((selected['profile'], selected['apl'], selected['talent']),
                         (wcl_profile, self.live_apl, duplicate))

    def create_live_panel(self):
        panel = SimcBenchmarkPanel.objects.create(
            name='正式服基准', slug='retail-fixture', created_by_id=self.owner.pk, is_public=True,
        )
        spec = panel.specs.create(
            class_name='warrior', spec_key=SPEC, label='狂怒', apl=self.live_apl,
            template=self.template, backend=self.backend,
        )
        spec.profiles.create(profile=self.live, talent_string=self.live_talent)
        panel.scenarios.create(key='retail', name='正式服单体', simulation_params={'desired_targets': 1})
        return panel

    def test_dps_preview_and_execution_freeze_ptr_and_preserve_live_panel(self):
        live = self.create_live_panel()
        self.create_talent(f'wcl_ptr:{SPEC}:1', 'LOG_BUILD')
        preview = self.sync(dry_run=True, specs=f'{SPEC},mage_fire')
        self.assertEqual((preview['spec_count'], preview['case_count'], preview['run_count']), (1, 4, 4))
        self.assertIn('mage_fire', preview['skipped_specs'])
        self.assertFalse(SimcBenchmarkPanel.objects.filter(slug=DPS_SLUG).exists())
        result = self.sync()
        panel = SimcBenchmarkPanel.objects.get(pk=result['panel_id'])
        self.assertTrue(panel.name.startswith('[PTR]'))
        self.assertFalse(panel.is_public)
        self.assertEqual(list(panel.scenarios.values_list('key', flat=True)), ['st_patchwerk', 'aoe_5t'])
        self.assertFalse(panel.candidates.exists())
        self.assertEqual(live.scenarios.get().key, 'retail')
        with self.assertRaisesMessage(CommandError, '拒绝覆盖'):
            self.sync(dps_slug=live.slug)

        execution = create_execution(panel, requested_by=self.owner.pk)
        self.assertEqual(execution.cases.count(), 4)
        for case in execution.cases.select_related('task__profile_version'):
            self.assertTrue(case.task.profile_version.payload['use_ptr'])
            self.assertEqual(case.task.backend_id, self.backend.pk)
            self.assertEqual(case.task.apl_id, self.ptr_apl.pk)
            run = initialize_task_runs(case.task)[0]
            content, _ = build_frozen_run_input(case.task, run, enrich_hero=False)
            self.assertIn('\nptr=1\n', '\n' + content)
        extended = self.sync(include_20t=True, include_wcl_talents=False, dps_slug='ptr-dps-extended')
        self.assertEqual((extended['case_count'], extended['run_count']), (3, 3))

    def test_explicit_apl_fallback_executes_only_in_benchmark(self):
        SimcApl.objects.filter(pk=self.ptr_apl.pk).update(is_selectable=False)
        skipped = self.sync(dry_run=True)
        self.assertEqual(skipped['spec_count'], 0)
        with self.assertRaisesMessage(TaskCreationError, '分支不一致'):
            prepare_task_creation(
                self.owner.pk, self.ptr.pk, self.template.pk, self.live_apl.pk,
                talent_string_id=self.ptr_talent.pk, is_admin=True,
            )
        result = self.sync(allow_live_apl_fallback=True)
        panel = SimcBenchmarkPanel.objects.get(pk=result['panel_id'])
        payload, _ = build_ptr_dps_benchmark_payload(self.owner.pk, specs=[SPEC], allow_live_apl_fallback=True)
        self.client.force_login(self.owner)
        response = self.client.put(
            reverse('simc_benchmark_panel_detail', args=[panel.pk]),
            payload | {'comparison_config': {}}, content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['data']['comparison_config']['allow_live_apl_fallback'])
        execution = create_execution(panel, requested_by=self.owner.pk)
        for case in execution.cases.select_related('task__profile_version'):
            self.assertEqual(case.task.apl_id, self.live_apl.pk)
            self.assertTrue(case.task.profile_version.payload['use_ptr'])

        retry_panel = self.sync(allow_live_apl_fallback=True, dps_slug='ptr-retry')
        SimcApl.objects.filter(pk=self.live_apl.pk).update(is_selectable=False)
        failed = create_execution(SimcBenchmarkPanel.objects.get(pk=retry_panel['panel_id']),
                                  execution_mode='full', requested_by=self.owner.pk)
        self.assertEqual(failed.cases.filter(task__isnull=True, status='failed').count(), 2)
        SimcApl.objects.filter(pk=self.live_apl.pk).update(is_selectable=True)
        retried = rerun_failed_cases(failed, requested_by=self.owner.pk)
        self.assertEqual(retried.cases.filter(task__apl_id=self.live_apl.pk,
                                               task__profile_version__payload__use_ptr=True).count(), 2)

    def test_db_trinkets_dedupe_and_freeze_reference_per_item_level(self):
        item = benchmark_trinket(281643)
        retail_item = benchmark_trinket(281644)
        central_ptr = benchmark_trinket(281645, source='wago-ptr-db2',
                                       metadata={'primary_stat_options': ['strength'], 'ptr_preview': True})
        season = SeasonMeta.objects.create(
            season_key='benchmark-ptr-fixture', season_name='测试服', mplus_zone_id=64, raid_zone_id=1,
        )
        for ident, level, branch, index in (
            (item, 321, 'ptr', 1), (item, 334, 'ptr', 2),
            (item, 334, 'ptr', 3), (retail_item, 340, 'retail', 4),
        ):
            WowItemVariantSnapshot.objects.create(
                item=ident, season=season, batch_key='benchmark-ptr', data_branch=branch,
                game_build='12.2.0.71330', variant_key=f'var-{index}',
                variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT, item_level=level,
                source_json=[{'instance': '斯雷加坚守之地'}],
            )
        summary = self.sync('trinket', dry_run=True)
        self.assertEqual((summary['case_count'], summary['run_count'], summary['candidate_count']), (3, 9, 2))
        self.sync('trinket')
        panel = SimcBenchmarkPanel.objects.get(slug=TRINKET_SLUG)
        self.assertCountEqual(
            [row.simulation_params['desired_targets'] for row in panel.scenarios.all()], [1, 5, 20],
        )
        for candidate in panel.candidates.all():
            self.assertTrue(candidate.params['gear_swap']['is_ptr'])
            self.assertEqual(candidate.source_label, '斯雷加坚守之地')
            self.assertEqual(candidate.params['benchmark_profile']['kind'], 'trinket_standard_reference')
        plan = build_execution_plan(panel)
        self.assertEqual((plan['case_count'], plan['run_count']), (3, 9))
        for row in plan['cases'][0]['candidates'][1:]:
            swap = row['candidate_params']['gear_swap']
            self.assertIn(swap['raw_value'].split(',')[-1], row['candidate_params']['equipment_preset']['trinket2'])
        task = create_execution(panel, requested_by=self.owner.pk).cases.first().task
        for run in initialize_task_runs(task):
            if run.candidate_key != 'baseline':
                level = run.candidate_key.split('-')[-1]
                text, _ = build_frozen_run_input(task, run, enrich_hero=False)
                self.assertRegex(text, rf'(?m)^trinket1=.*\bid=281643,ilevel={level}\b')
                self.assertRegex(text, rf'(?m)^trinket2=.*\bilevel={level}\b')
        forced = self.sync('trinket', trinket_item_levels='334,334', trinket_slug='ptr-with-central')
        self.assertEqual((forced['candidate_count'], forced['run_count']), (2, 9))
        self.assertTrue(SimcBenchmarkPanel.objects.get(pk=forced['panel_id']).candidates.filter(
            key=f'trinket-{central_ptr.item_id}-334',
        ).exists())

    def test_fixture_sources_and_ptr_flags_in_existing_apis(self):
        live = self.create_live_panel()
        benchmark_trinket(281646)
        with TemporaryDirectory() as directory:
            fixture = Path(directory, 'fixtures.json')
            fixture.write_text(json.dumps({'items': [{
                'item_id': 281646, 'name': '饰品', 'item_levels': [345],
                'source_label': '夹具来源',
            }]}), encoding='utf-8')
            result = self.sync('trinket', trinket_source='fixture', fixture=str(fixture),
                               public=True, trinket_slug='custom-trinkets')
        ptr = SimcBenchmarkPanel.objects.get(pk=result['panel_id'])
        self.assertEqual(ptr.candidates.get().source_label, '夹具来源')
        self.assertEqual((result['case_count'], result['run_count']), (3, 6))
        historical_fixture = Path(__file__).parent / 'fixtures' / 'ptr_12_1_trinkets.json'
        historical = json.loads(historical_fixture.read_text(encoding='utf-8'))
        payload, skipped = build_ptr_trinket_benchmark_payload(
            self.owner.pk, specs=[SPEC], source='fixture', fixture=historical,
        )
        self.assertFalse(skipped)
        self.assertGreater(len(payload['candidates']), 40)
        by_slug = SimcBenchmarkPanel.objects.create(
            name='仅有 PTR 标识', slug='ptr-example', created_by_id=self.owner.pk, is_public=True,
        )
        self.client.force_login(self.owner)
        dashboard_list = self.client.get('/api/simc-benchmarks/panels/').json()['data']
        defaults = self.client.get('/api/simc-benchmarks/options/').json()['data']['create_defaults'][SPEC]
        self.assertEqual((defaults['apl_id'], defaults['profile_id']), (self.live_apl.pk, self.live.pk))
        with self.assertNumQueries(1):
            portal_list = self.client.get('/portal/api/simc-benchmarks/panels/').json()['panels']
        flags = {live.pk: False, ptr.pk: True, by_slug.pk: True}
        for rows in (dashboard_list, portal_list):
            self.assertEqual({row['id']: row['is_ptr'] for row in rows}, flags)
        for panel in (live, ptr):
            dashboard = self.client.get(reverse('simc_benchmark_panel_detail', args=[panel.pk])).json()['data']
            portal = self.client.get(reverse('portal_simc_benchmark_panel_detail_by_id', args=[panel.pk])).json()['panel']
            self.assertIs(dashboard['is_ptr'], flags[panel.pk])
            self.assertIs(portal['is_ptr'], flags[panel.pk])

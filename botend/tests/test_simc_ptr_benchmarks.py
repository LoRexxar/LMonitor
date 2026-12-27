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

from botend.constants.wow import SPEC_IDENTITY_MAP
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
    def test_ptr_incomplete_detail_requires_verified_level_for_numeric_fallback(self):
        from unittest.mock import patch
        from botend.services.simc_benchmark_config import benchmark_item_displays
        from botend.services.simc_benchmark_execution import _candidate_display_tooltip
        current = dict(display_name='新饰品', icon_url='ptr', tooltip='物品等级 380')
        old = dict(variant_id=1, item_level=367, tooltip='装备：急速提高 20')
        with patch('botend.services.simc_benchmark_config.load_item_tooltip_metadata',
                   side_effect=[[current, current], [old, dict(old, item_level=380)]]):
            first, second = benchmark_item_displays([dict(item_id=i, is_ptr=True, item_level=380) for i in (1, 2)])
        self.assertNotIn('急速', first['tooltip'])
        self.assertIn('正式服同物品参考', second['tooltip'])
        self.assertIn('急速提高 20', second['tooltip'])
        self.assertIn('装备：原特效', _candidate_display_tooltip(first, {'effect': '装备：原特效'}))

    def test_mixed_display_and_old_trinket_fallback(self):
        from unittest.mock import patch
        from botend.services.simc_benchmark_config import benchmark_item_displays, _benchmark_item_display_metadata
        def load(requests, *, aggregate_branch=''):
            for req in requests:
                self.assertEqual(bool(req.get('is_ptr')), aggregate_branch == 'ptr')
            if aggregate_branch:
                return [dict(display_name='Hook', tooltip='装备：测试服特效', icon_url='') if req['item_id'] == 110002
                        else dict(display_name='新饰品', tooltip='使用：PTR', icon_url='ptr') for req in requests]
            return [dict(display_name='血肉撕裂者的肉钩', tooltip='装备：旧版 300', icon_url='old') for req in requests]
        with patch('botend.services.simc_benchmark_config.load_item_tooltip_metadata', side_effect=load):
            rows = benchmark_item_displays([dict(item_id=1, is_ptr=True), dict(item_id=2),
                                            dict(item_id=110002, item_level=380, is_ptr=True)])
            self.assertEqual([row['icon_url'] for row in rows], ['ptr', 'old', 'old'])
            self.assertEqual(_benchmark_item_display_metadata(110002, 380, swap={'is_ptr': True}),
                             ('血肉撕裂者的肉钩', '装备：测试服特效', 'old'))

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

    def test_public_slug_redirect(self):
        panel = self.create_live_panel()
        url = reverse('portal_simc_benchmark_slug', args=[panel.slug])
        query = '?spec=warrior_fury&scenario=castingpatchwerk&a=%2B&a=1'
        response = self.client.get(url + query)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, f'/portal/simc-benchmarks/{panel.pk}/' + query)
        panel.is_public = False
        panel.save()
        self.assertEqual(self.client.get(url).status_code, 404)

    def seed_reference(self, specs, *, full_pool=False, journal=False, multi_targets=8):
        from hashlib import sha256
        from botend.models import (SimcReferencePublication, SimcReferenceSimulationSettings,
                                   SimcReferenceRankingEntry, SimcReferenceSimulation)
        revision = self.backend.current_version
        settings, _ = SimcReferenceSimulationSettings.objects.update_or_create(
            use_ptr=True, defaults=dict(backend=self.backend, template=self.template, is_enabled=True))
        scenes = [settings.scenarios.create(name=str(n), simulation_params={'desired_targets': n}) for n in (1, multi_targets)]
        for key in specs:
            actor, specialization = key.split('_', 1)
            profile = SimcProfile.objects.create(
                spec=key, class_name=actor, name=key, source='ptr_prepared', use_ptr=True, sync_version=revision,
                player_config_mode='manual_equipment', player_equipment=self.ptr.player_equipment.replace(
                    'warrior=', actor + '=').replace('spec=fury', 'spec=' + specialization).replace('639', '389'))
            talents = [SimcTalentString.objects.create(
                name=f'英雄{hero}', system_key=f'ptr_prepared:{revision}:{key}:{hero}', spec=key,
                talent=letter * 32, is_system=True, is_selectable=True) for hero, letter in enumerate('AB', 1)]
            hashes = [sha256(t.talent.encode()).hexdigest() for t in talents]
            apl = SimcApl.objects.create(
                name=key, spec=key, class_name=actor, source='ptr_prepared', content='actions=/auto_attack',
                sync_version=revision, is_system=True, is_selectable=True, validation_revision=revision,
                validation_game_build='12.2.0.71371', validation_status=SimcApl.VALIDATION_VALID,
                validated_content_hash=sha256(b'actions=/auto_attack').hexdigest(), validation_diagnostics=[
                    dict(code=SimcApl.PTR_HERO_COVERAGE, verified_talent_hashes=hashes,
                         talent_content_variants={hashes[0]: APL_CONTENT}),
                    dict(code='ptr_apl_selection', winner='ptr_normalized', revision=revision, snapshot_id=60)])
            publication = SimcReferencePublication.objects.create(spec_key=key, use_ptr=True, is_published=True)
            publication.profiles.add(profile)
            publication.talents.add(*talents)
            publication.apls.add(apl)
            config = settings.configs.create(spec_key=key, use_ptr=True)
            for talent, pair in zip(talents, ((100, 200), (110, 100))):
                for scene, dps in zip(scenes, pair):
                    common = dict(config=config, profile=profile, apl=apl, talent=talent, scenario=scene)
                    result = SimcReferenceSimulation.objects.create(
                        **common, requested_by_id=self.owner.pk, status='completed', dps=dps)
                    SimcReferenceRankingEntry.objects.create(**common, result=result, class_key=actor, spec_key=key)
        season = SeasonMeta.objects.create(
            season_key='midnight-ptr-12-2', season_name='测试服', mplus_zone_id=64, raid_zone_id=1,
            gear_batch_key='ptr-12.2:12.2.0.71330:test', gear_sync_report={'preview_digest': 'test'},
            game_build='12.2.0.71330', gear_sync_status='ready', is_active=False)
        if journal:
            self.seed_drops(season)
            return
        pool = ([('mythic_plus', 367)] * 26 + [('raid', 380)] * 10 + [('raid', 389)] * 5
                if full_pool else [('mythic_plus', 367), ('raid', 380), ('raid', 389)])
        for i, (kind, level) in enumerate(pool + [('mythic_plus', 53), ('dungeon', 367), ('fabled', 389)]):
            WowItemVariantSnapshot.objects.create(
                item=benchmark_trinket(281660 + i, metadata={
                    'primary_stat_options': ['strength', 'agility', 'intellect'],
                    'branch_display': {'ptr': {'loot_spec_ids': list(SPEC_IDENTITY_MAP)}}}),
                season=season, batch_key=season.gear_batch_key,
                data_branch='ptr', game_build=season.game_build, variant_key=f'item-{i}',
                variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT, item_level=level,
                upgrade_track='hero', track_rank=6, track_max_rank=6,
                source_json=[dict(type=kind, instance='Instance', instance_id=i+1)],
                metadata={'ptr_localization': {'sources': [
                    dict(instance_id=i+1, instance_zh='团本' if kind == 'raid' else '地下城')]}})

    def seed_drops(self, season):
        # 手册 #13 的 49 件掉落与 71330 拾取专精记录。变体、说明和角色为隔离测试数据。
        from botend.journal_models import JournalState, JournalRelease
        release = JournalRelease.objects.create(build='12.2.0.71269')
        JournalState.objects.update_or_create(pk='wow-zhCN', defaults={'active_release': release})
        fixture = Path(__file__).parent / 'fixtures' / 'ptr_122_trinket_drops.json'
        for ident, name, source, level, ids in json.loads(fixture.read_text('utf8')):
            raid = source in ('世界之核', '齿轮堡')
            instance = release.instances.create(journal_id=ident, name=source,
                kind='raid' if raid else 'dungeon', payload={'tier_ids': [-122]})
            instance.encounters.create(journal_id=ident, name='首领', payload={'loot': [
                dict(slot=12, item_id=ident, name=name, loot_spec_ids=ids)]})
            ptr = dict(name_zh=name, loot_spec_ids=ids, icon='inv_helmet_03')
            if ident == 282519:
                del ptr['loot_spec_ids']  # 单独验证手册专精和纯特效变体，不依赖中央拾取名单。
            if level < 300:
                ptr['stat_types'] = [{'key': 'haste', 'weight': 10}]
            item = benchmark_trinket(ident, name=name, name_zh=name, metadata={'branch_display': {'ptr': ptr}})
            WowItemVariantSnapshot.objects.create(
                item=item, season=season, batch_key=season.gear_batch_key,
                data_branch='ptr', game_build=season.game_build, variant_key=f'ptr-{ident}',
                variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT, item_level=level,
                upgrade_track='myth' if level >= 300 else '', track_rank=6, track_max_rank=6,
                source_json=[dict(type='raid' if raid else 'dungeon' if level < 300 else 'mythic_plus',
                                  instance=source, instance_id=ident)],
                stats_json={} if level < 300 or ident == 282519 else {'haste': 50},
                effects_json=[{'description_zh': '装备：测试特效。'}] if ident == 282519 or level < 300 else [])

    def test_journal_matrix_and_reference_levels(self):
        from botend.constants.simc_specs import SIMC_REQUIRED_PROFILE_SPECS
        from botend.services.simc_benchmark_config import benchmark_item_displays
        keys = {f'{actor}_{spec}' for actor, spec in SIMC_REQUIRED_PROFILE_SPECS} | {'evoker_augmentation'}
        self.seed_reference(keys, journal=True)
        options = dict(from_reference_publication=True, trinket_source='journal', specs='', public=True)
        preview = self.sync('trinket', dry_run=True, **options)
        saved = self.sync('trinket', **options)
        panel = SimcBenchmarkPanel.objects.get(pk=saved['panel_id'])
        self.assertTrue(panel.is_public)
        self.assertEqual(preview['run_count'], saved['run_count'])
        self.assertEqual((saved['candidate_count'], saved['case_count']), (76, 66))
        self.assertEqual(saved['run_count'], 2246)
        plan = build_execution_plan(panel)
        self.assertFalse(plan['excluded_candidates'])
        scoped = {}
        for case in plan['cases']:
            scoped[case['spec_key']] = {int(c['candidate_key'].split('-')[1]) for c in case['candidates'][1:]}
        pool = set.union(*scoped.values())
        self.assertFalse(pool & {56328, 56339, 56345, 56347, 56351, 133227, 178850, 250246, 282507, 282508, 287549})
        self.assertEqual(sum(len(items & {282519, 133222, 133224, 193815}) for items in scoped.values()) * 4, 156)
        for spec in ('warrior_fury', 'warrior_arms'):
            self.assertEqual(len(scoped[spec]), 16)
            self.assertTrue({282519, 133222, 193815} <= scoped[spec])
            self.assertFalse(scoped[spec] & {193791, 282514, 133206, 282507, 133224})
        tank = scoped['warrior_protection']
        self.assertEqual(len(tank), 20)
        self.assertIn(133224, tank)
        self.assertNotIn(282506, tank)
        for spec in ('mage_arcane', 'evoker_augmentation', 'demonhunter_devourer'):
            self.assertEqual(len(scoped[spec]), 16)
            self.assertFalse(scoped[spec] & {133222, 133224, 282519, 193815, 133206})
        for row in benchmark_item_displays([dict(item_id=i, item_level=lv, is_ptr=True)
                for i in (133222, 133224, 193815) for lv in (367, 380)]):
            self.assertTrue(row['icon_url'])
            self.assertIn('参考属性', row['tooltip'])
            self.assertIn('模拟装等', row['tooltip'])
            self.assertIn('测试特效', row['tooltip'])
            self.assertIn(row['display_name'], ('磁力之镜', '沉重绝望', '家园劫掠号角'))
            self.assertFalse(row['tooltip_complete'])

    def test_supplement_after_narrowing(self):
        from botend.services.simc_ptr_benchmarks import sync_ptr_benchmark_panel
        from botend.services.simc_benchmark_execution import reconcile_execution
        from botend.tests.simc_benchmark_test_fixtures import BenchmarkExecutionFixtureMixin
        specs = [SPEC, 'warrior_protection']
        self.seed_reference(specs, journal=True)
        payload, _ = build_ptr_trinket_benchmark_payload(
            self.owner.pk, specs=specs, source='journal', from_reference_publication=True, is_public=True)
        added = {SPEC: {282519, 133222, 193815}, 'warrior_protection': {133224}}
        payload['candidates'] = [dict(row, spec_keys=[]) for row in payload['candidates']
                                 if int(row['key'].split('-')[1]) not in set.union(*added.values())]
        scene = payload['scenarios'][0]
        payload['scenarios'].append(dict(scene, key='castingpatchwerk20', name='20 目标',
            simulation_params=dict(scene['simulation_params'], desired_targets=20, max_time=40)))
        saved = sync_ptr_benchmark_panel(payload, self.owner.pk)
        panel = SimcBenchmarkPanel.objects.get(pk=saved['panel_id'])
        old = create_execution(panel, requested_by=self.owner.pk)
        for case in old.cases.all():
            task = case.task
            task.current_status = 2
            task.save(update_fields=['current_status'])
            for seq, row in enumerate(task.mode_params['initial_candidates'], 1):
                BenchmarkExecutionFixtureMixin._run(self, task, seq, 'completed', row['candidate_key'], dps=1300)
        reconcile_execution(old)
        result = self.sync('trinket', specs=','.join(specs), public=True, from_reference_publication=True,
                           trinket_source='journal', enqueue=True, execution_mode='supplement')
        panel.refresh_from_db()
        self.assertTrue(panel.is_public)
        new = panel.executions.get(pk=result['execution_id'])
        self.assertNotEqual(old.pk, new.pk)
        self.assertEqual(new.cases.count(), 4)
        for case in new.cases.all():
            self.assertCountEqual([row['candidate_key'] for row in case.task.mode_params['initial_candidates']],
                                  [f'trinket-{i}-{lv}' for i in added[case.spec_key] for lv in (367, 380)])

    def test_missing_journal_spec_ids_fail_closed(self):
        self.seed_reference([SPEC])
        from botend.models import WowItemSnapshot
        WowItemSnapshot.objects.filter(item_id=281660).update(metadata={})
        with self.assertRaisesMessage(CommandError, '281660 缺少有效的 loot_spec_ids'):
            self.sync('trinket', dry_run=True, from_reference_publication=True, trinket_source='journal')

    def test_reference_journal_preview_replace_and_enqueue_variant(self):
        from botend.constants.simc_specs import SIMC_REQUIRED_PROFILE_SPECS
        from botend.models import SimcReferenceRankingEntry
        keys = {f'{actor}_{spec}' for actor, spec in SIMC_REQUIRED_PROFILE_SPECS} | {'evoker_augmentation'}
        self.assertEqual(len(keys), 33)
        from botend.models import SimcSkillDamageSnapshot
        SimcSkillDamageSnapshot.objects.create(
            pk=60, data_branch='ptr', game_build='12.2.0.71371', simc_revision=self.backend.current_version,
            status='succeeded')
        self.seed_reference(keys, full_pool=True)
        panel = SimcBenchmarkPanel.objects.create(name='空面板', slug=TRINKET_SLUG, created_by_id=self.owner.pk)
        options = dict(from_reference_publication=True, trinket_source='journal')
        options['snapshot_id'] = 60
        preview = self.sync('trinket', specs='', dry_run=True, enqueue=True, **options)
        self.assertFalse(panel.specs.exists() or panel.executions.exists())
        self.assertEqual([preview[k] for k in ('spec_count', 'case_count', 'candidate_count', 'run_count')],
                         [33, 66, 82, 5478])
        self.assertEqual(preview, self.sync('trinket', specs='', **options))
        self.assertEqual(panel.specs.count(), 33)
        for spec in panel.specs.all():
            selected = spec.profiles.get()
            self.assertEqual(selected.talent_string.talent, 'A' * 32)
            self.assertEqual(selected.profile.source, 'ptr_prepared')
            self.assertEqual(spec.apl.source, 'ptr_prepared')
        self.assertEqual(list(panel.scenarios.values_list('key', flat=True)),
                         ['castingpatchwerk', 'castingpatchwerk8'])
        self.assertEqual([s.simulation_params for s in panel.scenarios.all()], [
            dict(fight_style='Patchwerk', desired_targets=n, max_time=duration, iterations=10000,
                 use_class_raid_buff=True) for n, duration in ((1, 300), (8, 120))])
        self.assertCountEqual(panel.candidates.values_list('key', flat=True), [
            f'trinket-{281660+i}-{lv}' for i in range(41) for lv in ((380, 389) if i >= 36 else (367, 380))])
        self.assertEqual(set(panel.candidates.values_list('source_label', flat=True)), {'团本', '地下城'})
        for case in build_execution_plan(panel)['cases']:
            self.assertIn('ilevel=380', case['candidates'][0]['candidate_params']['equipment_preset']['trinket2'])
            for candidate in case['candidates'][1:]:
                preset = candidate['candidate_params']['equipment_preset']['trinket2']
                self.assertIn('ilevel=380', preset)
                if case['spec_key'] in ('demonhunter_devourer', 'evoker_augmentation'):
                    self.assertIn('id=142507', preset)
        result = self.sync('trinket', enqueue=True, trinket_item_levels='380', **options)
        self.assertEqual(result['candidate_count'], 41)
        execution = panel.executions.get(pk=result['execution_id'])
        self.assertEqual(execution.cases.count(), 2)
        for case in execution.cases.all():
            self.assertIsNotNone(case.task_id, str(case.__dict__)[:700])
            self.assertEqual(case.task.apl_version.payload['content'], APL_CONTENT)
        SimcReferenceRankingEntry.objects.filter(spec_key=SPEC, talent__talent='B' * 32).update(is_current=False)
        with self.assertRaisesMessage(CommandError, '缺少当前公开配置'):
            self.sync('trinket', dry_run=True, **options)

    def test_published_personal_ptr_talent_uses_main_apl_without_hash(self):
        from urllib.parse import urlencode
        from botend.models import SimcReferenceSimulationConfig, SimcReferencePublication
        from botend.services.simc_benchmark_config import _resource, _validate_prepared_combination
        from botend.services.simc_reference import reference_context
        from botend.services.simc_reference_simulations import snapshot

        self.seed_reference([SPEC])
        config = SimcReferenceSimulationConfig.objects.get(spec_key=SPEC, use_ptr=True)
        publication = SimcReferencePublication.objects.get(spec_key=SPEC, use_ptr=True)
        profile, apl = publication.profiles.get(), publication.apls.get()
        talent = SimcTalentString.objects.create(spec=SPEC, name='个人测试', talent='C' * 32,
            owner_user_id=self.owner.pk, use_ptr=True, is_system=False, is_selectable=True)
        self.assertFalse(apl.ptr_prepared_allows_talent(talent.talent))
        scene = config.settings.scenarios.first()
        with self.assertRaisesRegex(ValueError, '公开范围'):
            snapshot(config, profile, talent, apl, scene)
        publication.talents.add(talent)
        loaded = _resource(SimcTalentString, talent.pk, 'talent', self.owner.pk)
        _validate_prepared_combination(SPEC, profile, loaded, apl)
        self.assertEqual(snapshot(config, profile, loaded, apl, scene)['resources']['talent'][0], talent.pk)
        self.client.force_login(self.owner)
        for selected, content in [(talent, apl.content), (publication.talents.get(talent='A' * 32), APL_CONTENT)]:
            params = dict(branch='ptr', spec=SPEC, talent=str(selected.pk), apl=str(apl.pk),
                          profile=str(profile.pk), config=str(config.pk))
            context = reference_context(params)
            self.assertEqual(context['talent'], selected)
            self.assertEqual(context['apl'].content, content)
            url = reverse('simc_reference_resource_preview', args=[SPEC, 'apl', apl.pk])
            self.assertEqual(self.client.get(url + '?' + urlencode(params)).status_code, 200)

    def test_prepared_pair_requires_published_selectable_ptr_talent(self):
        from botend.models import SimcReferencePublication
        from botend.services.simc_benchmark_config import _resource, _validate_prepared_combination

        self.seed_reference([SPEC])
        publication = SimcReferencePublication.objects.get(spec_key=SPEC, use_ptr=True)
        profile = publication.profiles.get()
        apl = publication.apls.get()
        talent = publication.talents.get(talent='A' * 32)
        talent.system_key = f'wcl_ptr:{SPEC}:hero'
        talent.save(update_fields=['system_key'])
        loaded = _resource(SimcTalentString, talent.pk, 'talent', self.owner.pk)
        _validate_prepared_combination(SPEC, profile, loaded, apl)
        publication.talents.remove(talent)
        with self.assertRaisesRegex(ValidationError, '公开范围'):
            _validate_prepared_combination(SPEC, profile, loaded, apl)
        publication.talents.add(talent)
        for changes, message in [
            ({'is_active': False}, '不再公开'),
            ({'system_key': 'simc_upstream:live:warrior_fury'}, '分支'),
            ({'is_selectable': False}, '不再公开'),
            ({'spec': 'warrior_arms'}, '同一专精'),
        ]:
            with self.subTest(changes=changes), self.assertRaisesRegex(ValidationError, message):
                loaded.refresh_from_db()
                for key, value in changes.items():
                    setattr(loaded, key, value)
                _validate_prepared_combination(SPEC, profile, loaded, apl)
        for mixed in ((self.ptr, talent, apl), (profile, talent, self.ptr_apl),
                      (self.ptr, publication.talents.get(talent='B' * 32), self.ptr_apl)):
            with self.assertRaisesRegex(ValidationError, '预备资源'):
                _validate_prepared_combination(SPEC, *mixed)

    def test_five_targets_cannot_stand_in_for_eight(self):
        self.seed_reference([SPEC], multi_targets=5)
        with self.assertRaisesMessage(CommandError, '缺少当前公开配置'):
            self.sync('trinket', dry_run=True, from_reference_publication=True, trinket_source='journal')

    def test_reference_rejects_wrong_level_and_unpublished_and_breaks_tie_by_single_target(self):
        from botend.models import SimcReferencePublication, SimcReferenceSimulation
        self.seed_reference([SPEC], multi_targets=8)
        SimcReferenceSimulation.objects.filter(talent__talent='B' * 32, dps=110).update(dps=200)
        options = dict(from_reference_publication=True, trinket_source='journal')
        result = self.sync('trinket', **options)
        panel = SimcBenchmarkPanel.objects.get(pk=result['panel_id'])
        self.assertEqual(panel.specs.get().profiles.get().talent_string.talent, 'B' * 32)
        SimcReferencePublication.objects.filter(use_ptr=True).update(is_published=False)
        with self.assertRaisesMessage(CommandError, '缺少当前公开配置'):
            self.sync('trinket', dry_run=True, **options)
        SimcProfile.objects.filter(source='ptr_prepared').update(player_equipment=self.ptr.player_equipment)
        with self.assertRaisesMessage(CommandError, '主装 389'):
            self.sync('trinket', dry_run=True, **options)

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

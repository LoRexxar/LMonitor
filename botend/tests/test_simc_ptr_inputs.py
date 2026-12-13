"""覆盖 PTR 输入预览、真实快照生成及独立资源边界。"""

from io import StringIO
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import RequestFactory, TestCase
from django.utils import timezone

from botend.dashboard.api.simc_resources import (
    SimcTalentStringAPIView, SimcTalentStringCandidatesAPIView, _list_selectable_apl_for_spec,
    _resolve_home_creation_defaults,
)
from botend.models import (PtrMplusConfig, PtrMplusFight, PtrMplusSample, SimcApl, SimcContentTemplate,
                           SimcProfile, SimcSkillDamageSnapshot, SimcTalentString, WowTalentVersion)
from botend.services.simc_benchmark_config import benchmark_resource_querysets
from botend.services.simc_ptr_inputs import ALL_SPECS, prepare_ptr_inputs, publish_ptr_inputs, read_raid_observations
from botend.services.simc_skill_damage import SimcSkillDamageSnapshotService
from botend.services.simc_skill_snapshot_storage import SkillSnapshotActorStorage
from botend.services.simc_task_service import TaskCreationError, _check_resource_specs
from botend.tests.test_simc_default_player_templates import BASE_TEMPLATE, DEFAULT_PLAYER
from botend.tests.test_simc_skill_apl import DEFAULT, TREES, sample


SPEC = 'warrior_arms'
BUILD = '12.2.0.71269'
REVISION = 'a' * 40
EQUIPMENT = DEFAULT_PLAYER.replace('spec=fury', 'spec=arms')


class PtrInputPreparationTests(TestCase):
    def setUp(self):
        self.snapshot = SimcSkillDamageSnapshot.objects.create(
            simc_revision=REVISION, game_build=BUILD, data_branch='ptr', status='succeeded', schema_revision=61,
        )
        SkillSnapshotActorStorage.create_actor(snapshot=self.snapshot, ordinal=0, class_name='warrior',
            specialization='arms', actor_payload={'hero_talent_trees': TREES, 'actions': [
                sample('execute', [1] * 5), sample('whirlwind', [4] * 5),
            ]})
        self.ptr_apl = SimcApl.objects.create(
            name='PTR 原生', class_name='warrior', spec=SPEC, is_system=True, is_selectable=True,
            source=SimcApl.SOURCE_SIMC_UPSTREAM_PTR, content=DEFAULT, sync_version=REVISION,
        )
        self.native = SimcProfile.objects.create(
            name='PTR 原生', class_name='warrior', spec=SPEC, use_ptr=True, profile_set='MID3',
            source=SimcProfile.SOURCE_SIMC_UPSTREAM, sync_version=REVISION, player_equipment=EQUIPMENT,
        )

    def test_preview_covers_all_specs_and_only_accepts_ptr_identity(self):
        output = StringIO()
        call_command('prepare_ptr_simc_inputs', snapshot_id=self.snapshot.pk, stdout=output)
        self.assertEqual(len(ALL_SPECS), 40)
        for spec in ALL_SPECS:
            self.assertIn(f'{spec}｜', output.getvalue())
        self.assertIn('druid_restoration｜', output.getvalue())
        self.assertFalse(SimcProfile.objects.filter(source='ptr_prepared').exists())
        self.assertFalse(SimcApl.objects.filter(source='ptr_prepared').exists())
        with self.assertRaisesMessage(CommandError, '需要 --validate'):
            call_command('prepare_ptr_simc_inputs', snapshot_id=self.snapshot.pk, apply=True)
        self.snapshot.data_branch = 'retail'
        self.snapshot.save(update_fields=['data_branch'])
        with self.assertRaisesMessage(CommandError, '12.2 PTR 快照'):
            call_command('prepare_ptr_simc_inputs', snapshot_id=self.snapshot.pk)

    def test_season_observation_uses_roles_and_never_copies_unknown_build_item_level(self):
        tank_equipment = EQUIPMENT.replace('spec=arms', 'spec=protection')
        rows = [dict(spec='warrior_protection', equipment=tank_equipment, encounter_id=2904, difficulty_id=16,
                     single_target=True, role='tank', sample_key=str(i), role_percentile=None) for i in range(3)]
        observations = {'branch': 'ptr', 'season': '12.2', 'rows': rows}
        parsed = read_raid_observations(observations, BUILD)
        report = prepare_ptr_inputs(self.snapshot, raid=parsed, specs=('warrior_protection',))
        profile = report['specializations'][0]['profile']
        self.assertEqual((profile['validation'], profile['samples'], profile['exact_build_samples']), ('pending', 3, 0))
        self.assertIn('装备支持度', profile['decision'])
        self.assertNotIn('ilevel=', profile['content'])
        with self.assertRaisesMessage(ValueError, '构建不匹配'):
            read_raid_observations({**observations, 'game_build': '12.2.0.99999'}, BUILD)

    def test_mplus_healer_samples_do_not_require_damage(self):
        PtrMplusConfig.objects.create()
        fight = PtrMplusFight.objects.create(report_code='ptr-test', fight_id=1, encounter_id=1252,
                                             keystone_level=17, fight_started_at=timezone.now(), fetch_status='fetched')
        PtrMplusSample.objects.create(fight=fight, actor_id=1, character_name='甲', role='healer',
                                      class_name='Priest', spec_name='Holy', dps=0, has_combatant_info=True)
        with patch('botend.services.simc_ptr_inputs._enrich_ptr_logs', side_effect=lambda rows, *_: rows):
            entry = prepare_ptr_inputs(self.snapshot, specs=('priest_holy',), include_mplus=True)['specializations'][0]
        self.assertEqual(entry['mplus_samples'], 1)
        self.assertEqual(entry['raid_samples'], 0)
        self.assertEqual(entry['profile']['validation'], 'missing')

    def test_normalized_apl_and_hero_resources_validate_and_remain_separate(self):
        version = WowTalentVersion.objects.create(key='ptr-test', branch='ptr', current_build=BUILD, is_active=True)
        codes = ('A' * 32, 'B' * 32)
        raid = {SPEC: [{'talent': code} for code in codes]}
        calls = []

        def validate(equipment, talent='', *, apl='', targets=1):
            self.assertIn('warrior="PTR_warrior_arms"', equipment)
            self.assertNotIn('UPSTREAM_BUILD', equipment)
            calls.append((talent, bool(apl), targets))

        with patch('botend.services.simc_ptr_inputs._hero_details', side_effect=[60, 61]) as resolve:
            report = prepare_ptr_inputs(self.snapshot, raid=raid, specs=(SPEC,), validate=validate)
        self.assertEqual(resolve.call_args_list[0].args[0], version)
        entry = report['specializations'][0]
        self.assertEqual(entry['apl']['validation'], 'passed')
        self.assertIn('snapshot_stats', entry['apl']['content'])
        self.assertIn('hero_tree.', entry['apl']['content'])
        self.assertCountEqual([call for call in calls if call[1]], [(code, True, count) for code in codes for count in (1, 5)])

        template = SimcContentTemplate.objects.create(spec=SPEC, content=BASE_TEMPLATE)
        live_apl = SimcApl.objects.create(name='正式服默认', spec=SPEC, is_system=True, is_selectable=True,
                                         source=SimcApl.SOURCE_SIMC_UPSTREAM, content=DEFAULT)
        live = SimcProfile.objects.create(name='正式服', spec=SPEC, class_name='warrior', use_ptr=False)
        publish_ptr_inputs(report)
        profile = SimcProfile.objects.get(source='ptr_prepared')
        apl = SimcApl.objects.get(source='ptr_prepared')
        talent = SimcTalentString.objects.get(system_key__endswith=f':{SPEC}:60')
        publish_ptr_inputs(report)
        self.assertEqual(SimcProfile.objects.get(source='ptr_prepared').pk, profile.pk)
        self.assertEqual(SimcApl.objects.get(source='ptr_prepared').updated_at, apl.updated_at)
        self.assertEqual(SimcTalentString.objects.get(pk=talent.pk).modified_at, talent.modified_at)
        _check_resource_specs(profile, apl, template, talent)
        with self.assertRaisesMessage(TaskCreationError, '分支不一致'):
            _check_resource_specs(live, apl, template, talent)
        with self.assertRaisesMessage(TaskCreationError, '分支不一致'):
            _check_resource_specs(live, live_apl, template, talent)
        with self.assertRaisesMessage(TaskCreationError, '分支不一致'):
            _check_resource_specs(profile, live_apl, template, talent)

        self.assertIn(apl.pk, [row['id'] for row in _list_selectable_apl_for_spec(SPEC, owner_user_id=1, use_ptr=True)])
        self.assertNotIn(apl.pk, [row['id'] for row in _list_selectable_apl_for_spec(SPEC, owner_user_id=1)])
        for ptr, expected in ((False, live_apl), (True, self.ptr_apl)):
            self.assertEqual(_resolve_home_creation_defaults(SPEC, use_ptr=ptr)[0], expected)
        request = RequestFactory().get('/', {'spec': SPEC, 'use_ptr': '1'})
        request.user = SimpleNamespace(id=1, is_staff=False, is_superuser=False)
        self.assertIn(talent.pk, [row['id'] for row in json.loads(SimcTalentStringCandidatesAPIView().get(request).content)['data']])
        self.assertIn('version=ptr', SimcTalentStringAPIView._row(talent, request)['talent_simulator_url'])
        resources = benchmark_resource_querysets()
        for kind, row in (('profiles', profile), ('apls', apl), ('talent_strings', talent)):
            self.assertFalse(resources[kind].filter(pk=row.pk).exists())
        with patch('botend.services.simc_skill_damage._validate_required_profile_identities'):
            self.assertIn(self.native, SimcSkillDamageSnapshotService(self.snapshot)._profiles())
            self.assertNotIn(profile, SimcSkillDamageSnapshotService(self.snapshot)._profiles())

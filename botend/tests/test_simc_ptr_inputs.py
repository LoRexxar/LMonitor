"""覆盖 PTR 输入预览、真实快照生成及独立资源边界。"""

from collections import Counter
from io import StringIO
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.utils import timezone

from botend.dashboard.api.simc_resources import (
    SimcProfileAPIView, SimcTalentStringAPIView, SimcTalentStringCandidatesAPIView, _list_selectable_apl_for_spec,
    _resolve_home_creation_defaults,
)
from botend.dashboard.api.simc_tasks import SimcPlayerConfigDetailAPIView
from botend.models import (PtrMplusConfig, PtrMplusFight, PtrMplusSample, SimcApl, SimcContentTemplate,
                           SimcProfile, SimcSkillDamageSnapshot, SimcTalentString, WowTalentVersion)
from botend.services.simc_benchmark_config import benchmark_resource_querysets
from botend.services.simc_ptr_inputs import (
    ALL_SPECS, _equipment_slots, _native_gear_choice, _native_talent_picks, _observed_profiles, _profile_choices, _weapon_layout,
    prepare_ptr_inputs, publish_ptr_inputs, read_raid_observations,
)
from botend.services.simc_ptr_native import _actual_ranks, resolve_absent_talent_conditions
from botend.services.simc_skill_damage import SimcSkillDamageSnapshotService
from botend.services.simc_skill_snapshot_storage import SkillSnapshotActorStorage
from botend.services.simc_task_service import TaskCreationError, _check_resource_specs, _validate_executable_resource_state
from botend.tests.test_simc_default_player_templates import BASE_TEMPLATE, DEFAULT_PLAYER
from botend.tests.test_simc_skill_apl import DEFAULT, TREES, sample
from botend.wow.talents.build_code import TalentBuildCodeEncoder


SPEC = 'warrior_arms'
BUILD = '12.2.0.71269'
REVISION = 'a' * 40
EQUIPMENT = DEFAULT_PLAYER.replace('spec=fury', 'spec=arms')


class PtrNativeInputEvidenceTests(SimpleTestCase):
    def test_absent_talents_keep_boolean_rank_and_action_semantics(self):
        catalog = {
            1: {'class_id': 1, 'tree_index': 2, 'spec_ids': [71], 'name': 'Massacre'},
            2: {'class_id': 1, 'tree_index': 2, 'spec_ids': [73], 'name': 'Unstoppable Force'},
            3: {'class_id': 1, 'tree_index': 3, 'spec_ids': [72], 'name': 'Immovable Object'},
        }
        content = ('# talent.massacre\n'
                   'actions.variables=variable,name=execute_phase,value=(talent.massacre.enabled&target.health.pct<35)|target.health.pct<20\n'
                   'actions+=/execute,if=talent.massacre.disabled&!talent.massacre&talent.massacre.rank=0\n'
                   'actions+=/shield_slam,if=talent.unstoppable_force|talent.immovable_object')
        output, substitutions = resolve_absent_talent_conditions('warrior_protection', content, catalog)
        self.assertEqual(substitutions, {'talent.massacre.enabled': 0, 'talent.massacre.disabled': 1,
                                         'talent.massacre': 0, 'talent.massacre.rank': 0})
        self.assertEqual(output, content.replace('talent.massacre.enabled', '0').replace('talent.massacre.disabled', '1')
                         .replace('!talent.massacre', '!0').replace('talent.massacre.rank', '0'))
        self.assertEqual(resolve_absent_talent_conditions(SPEC, 'actions=execute,if=talent.massacre', catalog)[1], {})

    def test_cross_build_remaps_entries_preserves_rank_and_derives_other_tree(self):
        class_node = dict(talent_id=100, node_id=101, max_points=2, tree_type='class')
        left = dict(talent_id=200, node_id=201, max_points=1, tree_type='hero', db2_subtree_id=60)
        right = dict(talent_id=300, node_id=301, max_points=1, tree_type='hero', db2_subtree_id=61,
                     choice_options=[{'node_id': 301}, {'node_id': 302}])
        nodes = [class_node, left, right]
        catalog = {101: dict(tree_index=1), **{entry: dict(tree_index=3, subtree_id=61, spec_ids=[71], max_ranks=1)
                                              for entry in (301, 302)}, 201: dict(tree_index=3)}
        observed = TalentBuildCodeEncoder.encode_for_spec(71, nodes, [dict(class_node, points=1), dict(left, points=1)])
        provider = SimpleNamespace(get_decoder_node_list=lambda _: nodes, get_full_tree_nodes=lambda *_: nodes,
                                   resolved_version=SimpleNamespace(current_build='12.2.0.71330'))
        direct = {'hero_id': 60, 'ranks': {101: 2, 201: 1}, 'grants': set(), 'valid_hero_ids': [60, 61]}
        correct = dict(direct, ranks={101: 1, 201: 1})
        other = dict(correct, hero_id=61, ranks={101: 1, 301: 1})
        checks = {observed: direct, 'remapped': correct, 'derived': other}
        encoded = []

        def encode(_equipment, ranks):
            encoded.append(ranks)
            return 'remapped' if 201 in ranks else 'derived'

        inspector = SimpleNamespace(inspect_talent=lambda _spec, _equipment, code: checks[code], encode=encode,
                                    catalog=catalog, node_entries={301: 300, 302: 300})
        picks, rejected = _native_talent_picks(SPEC, EQUIPMENT, provider, (
            ('mplus_support', [{'talent': observed, 'talent_count': 4, 'observed_hero_id': 60}]),
        ), {60, 61}, inspector)
        self.assertFalse(rejected)
        self.assertEqual(encoded, [{101: 1, 201: 1}, {101: 1, 301: 1}])
        self.assertEqual((picks[60]['method'], picks[60]['samples']), ('entry_rank_remap', 4))
        self.assertEqual((picks[61]['source'], picks[61]['samples']), ('inferred_hero_swap', 0))
        checks['remapped'] = direct
        picks, rejected = _native_talent_picks(SPEC, EQUIPMENT, provider, (
            ('mplus_support', [{'talent': observed, 'observed_hero_id': 60}]),
        ), {60, 61}, inspector)
        self.assertFalse(picks)
        self.assertIn('目标二进制实际选点与观察的条目或阶数不符', rejected[60])

    def test_rank_evidence_uses_apex_effect_rank_and_fails_when_absent(self):
        catalog = {101: {'max_ranks': 1}, 102: {'max_ranks': 2}}
        log = ('actor adding specialization talent Apex (node=17 entry=101 rank=0/1)\n'
               'actor setting talent Apex (spell_id=45, trait_node_entry_id=102) rank 2 effect id 99')
        self.assertEqual(_actual_ranks({101, 102}, log, catalog, {101: 17, 102: 17})[0], {101: 1, 102: 2})
        with self.assertRaisesMessage(ValueError, 'Entry 102'):
            _actual_ranks({101, 102}, log.splitlines()[0], catalog, {101: 17, 102: 17})

    def test_native_gear_keeps_observed_level_and_prefers_active_four_piece(self):
        weaker = EQUIPMENT.replace('212055', '290555')
        stripped = EQUIPMENT.replace(',ilevel=639', '')
        observed = _equipment_slots(EQUIPMENT)

        def readback(content, *, role):
            slots = {slot: {'id': item, 'ilevel': level or 300} for slot, (item, level) in _equipment_slots(content).items()}
            return {'slots': slots, 'active_4pc_tokens': ['midnight_season_3'] if content == EQUIPMENT else []}

        inspector = SimpleNamespace(inspect_gear=readback)
        result = _native_gear_choice([{'content': weaker}, {'content': stripped, 'frozen_content': EQUIPMENT,
                                                            'frozen_slots': observed}], 'dps', inspector)
        self.assertEqual(result['content'], EQUIPMENT)
        self.assertTrue(result['observed_ilevel_override'])
        self.assertTrue(result['s3_4pc_active'])
        self.assertEqual(result['native_readback']['slots']['head']['ilevel'], 639)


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

    def test_unavailable_healer_is_visible_as_reference_and_never_selectable(self):
        spec = 'priest_holy'
        name = '神圣牧师'
        equipment = EQUIPMENT.replace('warrior=', 'priest=').replace('spec=arms', 'spec=holy').replace('role=attack', 'role=heal')
        slots = _equipment_slots(equipment)
        code = TalentBuildCodeEncoder.encode_for_spec(257, [{'talent_id': 10, 'node_id': 11}], [{'node_id': 11, 'points': 1}])
        personal = SimcProfile.objects.create(name='既有私人配置', spec=spec, user_id=42, is_active=True)
        def refuse_healing(*args, **kwargs):
            raise ValueError('No active players in sim!')

        inspector = SimpleNamespace(inspect_gear=refuse_healing)
        report = prepare_ptr_inputs(self.snapshot, specs=(spec,), inspector=inspector, observation_build='12.2.0.71330',
                                    frozen={spec: {'heroes': {19: name}, 'rows': [
                                        {'equipment': equipment, 'exact_build': False, 'frozen_slots': slots},
                                        {'talent': code, 'talent_count': 2, 'observed_hero_id': 19},
                                    ]}})
        entry = report['specializations'][0]
        self.assertEqual([entry['profile']['validation'], entry['hero_talents'][0]['validation'], entry['apl']['validation']],
                         ['reference', 'reference', 'missing'])
        publish_ptr_inputs(report)
        publish_ptr_inputs(report)
        profile = SimcProfile.objects.get(system_key__startswith=SimcProfile.PTR_REFERENCE_PREFIX)
        talent = SimcTalentString.objects.get(system_key__startswith=SimcTalentString.PTR_REFERENCE_PREFIX)
        personal.refresh_from_db()
        self.assertTrue(personal.is_active)
        self.assertFalse(profile.is_active or talent.is_selectable or SimcApl.objects.filter(source='ptr_prepared').exists())
        admin = RequestFactory().get('/?view=summary')
        admin.user = SimpleNamespace(id=42, is_staff=True, is_superuser=True)
        rows = json.loads(SimcProfileAPIView().get(admin).content)['data']
        self.assertTrue(next(row for row in rows if row['id'] == profile.id)['is_ptr_reference'])
        admin.GET = {'profile_id': str(profile.id)}
        data = json.loads(SimcPlayerConfigDetailAPIView().get(admin).content)['data']['profile']
        self.assertTrue(data['is_ptr_reference'])
        self.assertEqual(data['raw_player_equipment'], profile.player_equipment)
        self.assertTrue(SimcTalentStringAPIView._row(talent, admin)['is_ptr_reference'])
        for resource, kind in ((profile, 'profile'), (talent, 'talent')):
            resource.is_active = True
            with self.assertRaisesMessage(TaskCreationError, '仅供查阅'):
                _validate_executable_resource_state(resource, kind)
        request = RequestFactory().get('/', {'spec': spec, 'use_ptr': '1'})
        request.user = admin.user
        self.assertEqual(json.loads(SimcTalentStringCandidatesAPIView().get(request).content)['data'], [])

    def test_season_observation_uses_roles_and_never_copies_unknown_build_item_level(self):
        tank_equipment = EQUIPMENT.replace('spec=arms', 'spec=protection')
        rows = [dict(spec='warrior_protection', equipment=tank_equipment, encounter_id=2904, difficulty_id=16,
                     single_target=True, role='tank', sample_key=str(i), role_percentile=None) for i in range(3)]
        observations = {'branch': 'ptr', 'season': '12.2', 'rows': rows}
        parsed = read_raid_observations(observations, BUILD)
        report = prepare_ptr_inputs(self.snapshot, raid=parsed, specs=('warrior_protection',))
        profile = report['specializations'][0]['profile']
        self.assertEqual((profile['validation'], profile['samples'], profile['exact_build_samples']), ('pending', 3, 0))
        self.assertIn('槽位共识', profile['decision'])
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

    def test_unique_observed_sets_use_slot_consensus_then_item_level_and_key(self):
        first = EQUIPMENT.replace('212055', '290555')
        second = EQUIPMENT.replace('id=212054,ilevel=639', 'id=290554,ilevel=639,enchant_id=1234')
        outlier = (EQUIPMENT.replace('race=orc', 'race=blood_elf').replace('212049', '290549')
                   .replace('212054', '290551').replace('212055', '290550').replace('212056', '290556'))
        rows = [dict(equipment=gear, sample_key=key, exact_build=False, role_percentile=None,
                     item_level=level, keystone_level=keystone) for gear, key, level, keystone in (
                         (outlier, 'outlier', 340, 22), (first, 'first', 330, 16), (second, 'second', 330, 18),
                     )]
        choices = list(_observed_profiles(SPEC, rows, 'mplus_support', BUILD, Counter()))
        self.assertEqual([row['samples'] for row in choices], [1, 1, 1])
        self.assertEqual(choices[0]['comparison']['sample_key'], 'second')
        self.assertGreater(choices[0]['comparison']['slot_consensus'], choices[2]['comparison']['slot_consensus'])
        self.assertIn('enchant_id=1234', choices[0]['content'])
        self.assertNotIn('ilevel=', choices[0]['content'])
        rows[1]['item_level'] = 331
        self.assertEqual(next(_observed_profiles(SPEC, rows, 'mplus_support', BUILD, Counter()))['comparison']['sample_key'], 'first')

    def test_unordered_jewelry_and_small_cohort_keep_one_complete_observation(self):
        swapped = (EQUIPMENT.replace('finger1=,id=212058', 'finger2=,id=212058')
                   .replace('finger2=,id=212059', 'finger1=,id=212059')
                   .replace('trinket1=,id=212060', 'trinket2=,id=212060')
                   .replace('trinket2=,id=212061', 'trinket1=,id=212061')
                   .replace('race=orc', 'race=human'))
        rows = [dict(equipment=gear, sample_key=key, exact_build=True, role_percentile=90, item_level=level,
                     encounter_id=2904, difficulty_id=16) for gear, key, level in (
                         (EQUIPMENT, 'first', 330), (swapped, 'second', 331),
                     )]
        incomplete = EQUIPMENT.replace('chest=,id=212052,ilevel=639', 'off_hand=,id=212052,ilevel=639')
        rows.append({**rows[0], 'equipment': incomplete, 'sample_key': 'missing-chest', 'item_level': 350})
        rejected = Counter()
        chosen = next(_profile_choices(SPEC, BUILD, rows, None, (), (), rejected))
        self.assertTrue(chosen['low_sample'])
        self.assertEqual((chosen['samples'], chosen['comparable_samples']), (2, 2))
        self.assertEqual(chosen['comparison']['sample_key'], 'second')
        self.assertIn('finger2=,id=212058', chosen['content'])
        self.assertIn('trinket2=,id=212060', chosen['content'])
        self.assertEqual(rejected['缺少必要装备槽位：胸甲'], 1)
        other_boss = {**rows[0], 'encounter_id': 2908, 'sample_key': 'other-boss', 'role_percentile': 99}
        chosen = next(_profile_choices(SPEC, BUILD, [other_boss, *rows], None, (), (), Counter()))
        self.assertEqual((chosen['comparison']['encounter_id'], chosen['comparable_samples']), (2904, 2))
        chosen = next(_profile_choices(SPEC, BUILD, rows, self.native, (), (), Counter()))
        self.assertEqual(chosen['source'], 'simc_ptr_mid3')

    def test_weapon_pair_rejects_known_illegal_layout_without_swapping_slots(self):
        slots = _equipment_slots(EQUIPMENT + 'off_hand=,id=333333\n')
        with self.assertRaisesMessage(ValueError, '不允许此主副手组合'):
            _weapon_layout(SPEC, slots, {222222: 17, 333333: 17})
        fury = _weapon_layout('warrior_fury', slots, {222222: 17, 333333: 17})
        self.assertEqual((fury['main_hand'], fury['off_hand']), (222222, 333333))
        with self.assertRaisesMessage(ValueError, '观察缺少副手'):
            _weapon_layout(SPEC, _equipment_slots(EQUIPMENT), {222222: 13})
        with self.assertRaisesMessage(ValueError, '无法双持'):
            _weapon_layout('mage_arcane', slots, {222222: 13, 333333: 22})

    def test_partial_apl_publishes_only_verified_talent_scope(self):
        WowTalentVersion.objects.create(key='ptr-test', branch='ptr', current_build=BUILD, is_active=True)
        codes = ('A' * 32, 'B' * 32)

        def validate(equipment, talent='', *, apl='', targets=1):
            if apl and talent == codes[1] and targets == 5:
                raise ValueError('第二棵英雄树 5 目标校验失败')

        for observed, heroes in ((codes[:1], [60]), (codes, [60, 61])):
            with self.subTest(heroes=heroes), patch('botend.services.simc_ptr_inputs._hero_details', side_effect=heroes):
                report = prepare_ptr_inputs(self.snapshot, raid={SPEC: [{'talent': code} for code in observed]},
                                            specs=(SPEC,), validate=validate)
                apl = report['specializations'][0]['apl']
                self.assertEqual((apl['validation'], apl['coverage'], apl['verified_hero_ids']), ('passed', 'partial', [60]))
                self.assertEqual(apl['hero_checks'][0]['verified_targets'], [1, 5])
                self.assertEqual(apl['hero_checks'][1]['verified_targets'], [1] if len(heroes) == 2 else [])

        publish_ptr_inputs(report)
        profile = SimcProfile.objects.get(source='ptr_prepared')
        apl = SimcApl.objects.get(source='ptr_prepared')
        verified = SimcTalentString.objects.get(talent=codes[0])
        unverified = SimcTalentString.objects.get(talent=codes[1])
        template = SimcContentTemplate(spec=SPEC)
        self.assertIn(f'已验 {report["specializations"][0]["apl"]["hero_checks"][0]["hero_name"]}', apl.name)
        self.assertEqual(verified.default_apl_id, apl.pk)
        self.assertIsNone(unverified.default_apl_id)
        _check_resource_specs(profile, apl, template, verified)
        with self.assertRaisesMessage(TaskCreationError, '尚未验证所选天赋'):
            _check_resource_specs(profile, apl, template, unverified)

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

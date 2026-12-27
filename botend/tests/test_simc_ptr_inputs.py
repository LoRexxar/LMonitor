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
from botend.models import (PtrMplusConfig, PtrMplusFight, PtrMplusSample, SimcApl, SimcBackendBinary, SimcContentTemplate,
                           SimcProfile, SimcSkillDamageSnapshot, SimcTalentString, WowTalentVersion)
from botend.services.simc_benchmark_config import benchmark_resource_querysets
from botend.services.simc_ptr_inputs import (
    ALL_SPECS, _equipment_slots, _native_gear_choice, _native_talent_picks, _observed_profiles, _profile_choices, _weapon_layout,
    _apl_content, _ptr_template, _verify_native_apl, _write_apl, prepare_ptr_inputs, publish_ptr_inputs, read_raid_observations, replay_native_apls,
)
from botend.services.simc_ptr_native import (
    NativePtrInspector, _actual_ranks, check_native_parents, check_observed_parents, _select_json_gear_actor, derive_hero_entries,
    incompatible_choice_node, read_native_talent_selection, resolve_absent_talent_conditions, resolve_inactive_hero_buff,
)
from botend.services.simc_skill_damage import SimcSkillDamageSnapshotService
from botend.services.simc_skill_snapshot_storage import SkillSnapshotActorStorage
from botend.services.simc_task_service import TaskCreationError, _check_resource_specs, _validate_executable_resource_state, create_task
from botend.tests.simc_apl_symbol_test_utils import get_or_create_symbol_scope
from botend.tests.test_simc_default_player_templates import BASE_TEMPLATE, DEFAULT_PLAYER
from botend.tests.test_simc_skill_apl import DEFAULT, TREES, sample
from botend.wow.talents.build_code import TalentBuildCodeEncoder


SPEC = 'warrior_arms'
BUILD = '12.2.0.71269'
REVISION = 'a' * 40
EQUIPMENT = DEFAULT_PLAYER.replace('spec=fury', 'spec=arms')


class PtrNativeInputEvidenceTests(SimpleTestCase):
    def test_reviewed_ptr_template_only_updates_exact_upstream_lines(self):
        snapshot = SimpleNamespace(game_build='12.2.0.71601',
                                   simc_revision='6555dfdacb616da4e57ae7e8e7b064d7cb4e3362')
        cases = [
            ('deathknight_unholy', 'actions.aoe+=/soul_reaper,target_if=is_boss,if=buff.dark_transformation.up'
             '&cooldown.dark_transformation.remains<38|target.health.pct<35', 'target_if=target.is_boss'),
            ('warlock_destruction', 'actions.aoe_dia+=/soul_fire,target_if=min:(dot.immolate.remains+100*debuff.havoc.remains),'
             'if=soul_shard<4&(talent.avatar_of_destruction&active_enemies<=10|active_enemies<=5)', 'set_bonus.mid3_2pc'),
            ('druid_feral', 'actions.builder=prowl,if=!buff.shadowmeld.up&(action.rake.pmultiplier<1.6|dot.rake.refreshable)',
             'swipe_cat,if=buff.void_slash.up'),
        ]
        for spec, original, token in cases:
            source = original + '\r\n' + original + '&custom'
            changed = _ptr_template(snapshot, spec, source)
            self.assertIn(token, changed)
            self.assertTrue(changed.endswith('\r\n' + original + '&custom'))
            self.assertEqual(_ptr_template(snapshot, spec, changed), changed)
            self.assertEqual(_ptr_template(snapshot, 'hunter_marksmanship', source), source)
            for attr, other in [('game_build', '12.1.7.71586'), ('simc_revision', 'f' * 40)]:
                with patch.object(snapshot, attr, other):
                    self.assertEqual(_ptr_template(snapshot, spec, source), source)

    def test_ptr_feral_builder_survives_normalized_apl_generation(self):
        snapshot = SimpleNamespace(pk=1, game_build='12.2.0.71601',
                                   simc_revision='6555dfdacb616da4e57ae7e8e7b064d7cb4e3362')
        row = {'actor_payload': {'hero_talent_trees': [{'id': 21}, {'id': 22}],
                                 'actions': [sample('swipe_cat', [1] * 5), sample('shred', [2] * 5)]}}
        template = SimpleNamespace(content=(
            'actions=call_action_list,name=builder,if=spell_targets=1&combo_points<=4\n'
            'actions.builder=prowl,if=!buff.shadowmeld.up&(action.rake.pmultiplier<1.6|dot.rake.refreshable)\n'
            'actions.builder+=/shred\n'))
        apl = _apl_content(snapshot, row, template, 'druid_feral')
        self.assertIn('actions.builder=swipe_cat,if=buff.void_slash.up\nactions.builder+=/prowl', apl)
        self.assertNotIn('void_slash', template.content)

    def test_native_parent_requires_full_rank_and_grant_can_start_path(self):
        nodes = {11: 1, 12: 2, 13: 3}
        edges = {1: {99}, 2: {1}, 3: {2}}
        catalog = {11: dict(max_ranks=1), 12: dict(max_ranks=2), 13: dict(max_ranks=1)}
        with self.assertRaisesRegex(ValueError, '节点 3 缺少前置'):
            check_native_parents({11: 1, 12: 1, 13: 1}, {11}, catalog, nodes, edges)
        check_native_parents({11: 1, 12: 2, 13: 1}, {11}, catalog, nodes, edges)
        check_native_parents({11: 1, 12: 1}, {11}, catalog, nodes, edges)

    def test_ptr_prerequisite_uses_physical_choice_and_completed_parent(self):
        nodes = [dict(talent_id=110169, node_id=136694, choice_options=[
            dict(node_id=136694), dict(node_id=2, max_points=2)]),
            dict(talent_id=110174, node_id=136699, parents=[136694])]
        for ranks in ({136699: 1}, {136699: 1, 2: 1}):
            with self.assertRaisesRegex(ValueError, '110174.*110169'):
                check_observed_parents(ranks, nodes)
        check_observed_parents({136699: 1, 2: 2}, nodes)
        check_observed_parents({136699: 1, 136694: 1}, nodes)

    def test_augmentation_disables_simulated_teammates_and_selects_exact_actor(self):
        equipment = 'evoker="PTR_evoker_augmentation"\nspec=augmentation\nlevel=90'
        inspector = object.__new__(NativePtrInspector)
        with patch('pathlib.Path.write_text') as write:
            inspector._input('scratch', equipment, '', 'actions=wait')
        self.assertIn('spec=augmentation\nlevel=90\nevoker.make_simplified_if_alone=0\n', write.call_args.args[0])
        target = {'name': 'PTR_evoker_augmentation', 'specialization': 'Augmentation Evoker', 'gear': {'head': {}}}
        wrong_spec = {**target, 'specialization': 'Preservation Evoker'}
        other_actor = {**target, 'name': 'Bob Shadow1'}
        self.assertEqual(_select_json_gear_actor(equipment, [wrong_spec, other_actor, target]), target)
        with self.assertRaisesMessage(ValueError, '唯一玩家'):
            _select_json_gear_actor(equipment, [target, target])

    def test_brewmaster_buff_only_binds_guarded_unreachable_harmony_conditions(self):
        owner = {125043: {'tree_index': 3, 'subtree_id': 66, 'spell_id': 450889}}
        content = ('actions=call_action_list,name=shado_pan\n'
                   'actions.shado_pan+=/keg_smash,if=(hero_tree.master_of_harmony&active_enemies<2&'
                   'buff.balanced_stratagem_physical.stack>=2&talent.balanced_stratagem|'
                   'hero_tree.shadopan&active_enemies>=5&talent.efficient_training)')
        token = 'balanced_stratagem_physical'
        repaired, changes = resolve_inactive_hero_buff('monk_brewmaster', content, owner, token, [65])
        self.assertEqual(repaired, content.replace('buff.balanced_stratagem_physical.stack', '0'))
        self.assertEqual(changes, {'buff.balanced_stratagem_physical.stack': 0})
        self.assertEqual(resolve_inactive_hero_buff('monk_brewmaster', content, owner, token, [65, 66]), (content, {}))
        unsafe = content + '\nactions+=/tiger_palm,if=buff.balanced_stratagem_physical.up'
        self.assertEqual(resolve_inactive_hero_buff('monk_brewmaster', unsafe, owner, token, [65]), (unsafe, {}))
        nested = ('actions=run_action_list,name=master_of_harmony,if=hero_tree.master_of_harmony\n'
                  'actions.master_of_harmony=call_action_list,name=wd_master_of_harmony_t2_10,if=active_enemies>=2\n'
                  'actions.wd_master_of_harmony_t2_10=/keg_smash,if=buff.balanced_stratagem_physical.stack>=2&talent.balanced_stratagem')
        repaired_nested, nested_changes = resolve_inactive_hero_buff('monk_brewmaster', nested, owner, token, [65])
        self.assertEqual(repaired_nested, nested.replace('buff.balanced_stratagem_physical.stack', '0'))
        self.assertEqual(nested_changes, {'buff.balanced_stratagem_physical.stack': 0})
        self.assertEqual(incompatible_choice_node('Node 101093 is not a choice node but has index selection.'), 101093)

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
        output, substitutions = resolve_absent_talent_conditions('warrior_protection', content, catalog, 'massacre')
        self.assertEqual(substitutions, {'talent.massacre.enabled': 0, 'talent.massacre.disabled': 1,
                                         'talent.massacre': 0, 'talent.massacre.rank': 0})
        self.assertEqual(output, content.replace('talent.massacre.enabled', '0').replace('talent.massacre.disabled', '1')
                         .replace('!talent.massacre', '!0').replace('talent.massacre.rank', '0'))
        self.assertEqual(resolve_absent_talent_conditions(SPEC, 'actions=execute,if=talent.massacre', catalog, 'massacre')[1], {})

    def test_apl_keeps_same_build_alias_if_native_accepts_any_hero(self):
        contents = 'actions=execute,if=talent.engine_alias|!talent.removed.enabled'
        profile = {'validation': 'passed', 'content': EQUIPMENT}
        talents = [{'validation': 'passed', 'hero_id': hero, 'hero_name': str(hero), 'code': str(hero)} for hero in (60, 61)]
        catalog = {1: {'class_id': 1, 'tree_index': 2, 'spec_ids': [71], 'name': 'Current Name'}}

        def parse_hero_alias(_gear, code, *, apl, targets):
            if code == '61':
                raise ValueError("Talent 'engine_alias' not found.")

        kept = _verify_native_apl(SPEC, contents, profile, talents, parse_hero_alias, catalog)
        self.assertEqual((kept['coverage'], kept['content'], kept['verified_hero_ids']), ('partial', contents, [60]))
        self.assertNotIn('unavailable_talent_conditions', kept)

        def parse_other_alias(_gear, code, *, apl, targets):
            if 'talent.removed.enabled' in apl:
                raise ValueError("Talent 'removed' not found.")

        repaired = _verify_native_apl(SPEC, contents, profile, talents, parse_other_alias, catalog)
        self.assertEqual(repaired['content'], 'actions=execute,if=talent.engine_alias|!0')
        self.assertEqual(repaired['unavailable_talent_conditions'], {'talent.removed.enabled': 0})

    def test_cross_build_remaps_entries_preserves_rank_and_derives_other_tree(self):
        class_node = dict(talent_id=100, node_id=101, max_points=2, tree_type='class')
        left = dict(talent_id=200, node_id=201, max_points=1, tree_type='hero', db2_subtree_id=60)
        right = dict(talent_id=300, node_id=301, max_points=1, tree_type='hero', db2_subtree_id=61,
                     choice_options=[{'node_id': 301}, {'node_id': 302}])
        nodes = [class_node, left, right]
        catalog = {101: dict(tree_index=1), **{entry: dict(tree_index=3, subtree_id=61, spec_ids=[71], max_ranks=1)
                                              for entry in (301, 302)}, 201: dict(tree_index=3)}
        observed = TalentBuildCodeEncoder.encode_for_spec(71, nodes, [dict(class_node, points=1), dict(left, points=1)])
        peer_code = TalentBuildCodeEncoder.encode_for_spec(73, nodes, [dict(class_node, points=2),
                                                                      dict(right, points=1, choice_selection=1)])
        provider = SimpleNamespace(get_decoder_node_list=lambda _: nodes, get_full_tree_nodes=lambda *_: nodes,
                                   resolved_version=SimpleNamespace(current_build='12.2.0.71330'))
        direct = {'hero_id': 60, 'ranks': {101: 2, 201: 1}, 'grants': set(), 'valid_hero_ids': [60, 61]}
        correct = dict(direct, ranks={101: 1, 201: 1})
        other = dict(correct, hero_id=61, ranks={101: 1, 302: 1})
        checks = {observed: direct, 'remapped': correct, 'derived': other}
        encoded = []

        def encode(_equipment, ranks):
            encoded.append(ranks)
            return 'remapped' if 201 in ranks else 'derived'

        inspector = SimpleNamespace(inspect_talent=lambda _spec, _equipment, code: checks[code], encode=encode,
                                    catalog=catalog, node_entries={301: 300, 302: 300},
                                    hero_constraints=lambda *_: {'grants': set(), 'hidden': set(), 'parents': {},
                                                                 'edge_build': '12.2.0.71330'})
        picks, rejected = _native_talent_picks(SPEC, EQUIPMENT, provider, (
            ('mplus_support', [{'talent': observed, 'talent_count': 4, 'observed_hero_id': 60}]),
        ), {60, 61}, inspector, peer_rows=[('warrior_protection', {'talent': peer_code, 'observed_hero_id': 61})])
        self.assertFalse(rejected)
        self.assertEqual(encoded, [{101: 1, 201: 1}, {101: 1, 302: 1}])
        self.assertEqual((picks[60]['method'], picks[60]['samples']), ('entry_rank_remap', 4))
        self.assertEqual((picks[61]['source'], picks[61]['samples']), ('inferred_hero_swap', 0))
        self.assertEqual((picks[61]['peer_spec'], picks[61]['hero_points_spent'], picks[61]['hero_prerequisite_build']),
                         ('warrior_protection', 1, '12.2.0.71330'))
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
        self.assertEqual(_actual_ranks({101, 102}, log, catalog, {101: 17, 102: 17}, {17})[0], {101: 1, 102: 2})
        with self.assertRaisesMessage(ValueError, 'Entry 102'):
            _actual_ranks({101, 102}, log.splitlines()[0], catalog, {101: 17, 102: 17}, {17})

    def test_native_active_hero_ignores_inactive_free_rank_and_tiered_remainder(self):
        catalog = {entry: {'tree_index': tree, 'subtree_id': hero, 'max_ranks': rank}
                   for entry, tree, hero, rank in ((117648, 3, 31, 1), (117659, 3, 33, 1), (136915, 2, 0, 1),
                                                  (136916, 2, 0, 2), (136917, 2, 0, 1), (123325, 4, 31, 1))}
        output = ("Player 'actor' activating sub tree San'layn (id=31)\n"
                  "Player 'actor' adding hero talent Vampiric Strike (node=95051 entry=117648 rank=1/1)\n"
                  "Player 'actor' adding spec talent Dance of Midnight (node=110353 entry=136917 rank=0/1)\n"
                  "Player 'actor' granted free hero talent Reaper's Mark (node=95062 entry=117659)\n"
                  'actor setting talent Dance of Midnight (spell_id=1264405, trait_node_entry_id=136916) rank 2 effect id 1275733')
        actor = {'actors': [{'spec_id': 250, 'selected_trait_ids': list(catalog), 'valid_hero_subtree_ids': [33, 31]}]}
        result = read_native_talent_selection('deathknight_blood', actor, output, catalog,
                                             {entry: 110353 for entry in (136915, 136916, 136917)}, {110353})
        self.assertEqual(result['hero_id'], 31)
        self.assertEqual(result['inactive_hero_grants'], [117659])
        self.assertEqual(result['ranks'], {117648: 1, 136915: 1, 136916: 2, 136917: 1})

    def test_hero_plan_requires_links_and_counts_only_paid_points(self):
        catalog = {100: {'tree_index': 1}}
        for entry, hero in ((201, 60), (202, 60), (301, 61), (302, 61), (303, 61), (304, 61)):
            catalog[entry] = {'tree_index': 3, 'subtree_id': hero, 'max_ranks': 1, 'spec_ids': [71]}
        nodes = [{'talent_id': entry + 1000, 'node_id': entry, 'tree_type': 'hero', 'db2_subtree_id': 61}
                 for entry in (301, 302, 303, 304)]
        entries = {node['node_id']: node['talent_id'] for node in nodes}
        source = {'hero_id': 60, 'ranks': {100: 1, 201: 1, 202: 1}, 'valid_hero_ids': [60, 61]}
        constraints = {'grants': {201, 301}, 'parents': {1302: {1301}, 1303: {1302}, 1304: {1301}},
                       'hidden': {1302}, 'edge_build': BUILD}
        plan, evidence = derive_hero_entries(SPEC, source, 61, nodes, catalog, entries, constraints, {303: 1})
        self.assertEqual(plan, {100: 1, 301: 1, 304: 1})
        self.assertEqual((evidence['hero_points_spent'], evidence['hero_granted_entries']), (1, [301]))

    def test_native_gear_keeps_observed_level_and_prefers_active_four_piece(self):
        weaker = EQUIPMENT.replace('212055', '290555')
        stripped = EQUIPMENT.replace(',ilevel=639', '')
        observed = _equipment_slots(EQUIPMENT)

        def readback(content, *, role):
            slots = {slot: {'id': item, 'ilevel': level or 300} for slot, (item, level) in _equipment_slots(content).items()}
            return {'slots': slots, 'active_4pc_tokens': ['midnight_season_3'] if content == EQUIPMENT else []}

        inspector = SimpleNamespace(inspect_gear=readback)
        candidate = {'content': stripped, 'observed_content': EQUIPMENT, 'observed_slots': observed,
                     'allow_observed_ilevel': True}
        result = _native_gear_choice([{'content': weaker}, candidate], 'dps', inspector)
        self.assertEqual(result['content'], EQUIPMENT)
        self.assertTrue(result['observed_ilevel_override'])
        self.assertTrue(result['s3_4pc_active'])
        self.assertEqual(result['native_readback']['slots']['head']['ilevel'], 639)
        self.assertEqual([row['native_readback']['slots']['head']['ilevel'] for row in candidate['native_attempts']], [300, 639])
        frozen = {**candidate, 'observation_origin': 'frozen_mplus'}
        retained = _native_gear_choice([{'content': weaker}, frozen], 'dps', inspector)
        self.assertEqual(retained['content'], weaker)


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

        inspector = SimpleNamespace(inspect_gear=refuse_healing, replay_initialization=refuse_healing)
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
                                      class_name='Priest', spec_name='Holy', dps=0, item_level=380,
                                      has_combatant_info=True)
        def consumables_only(rows, *_):
            return [{**row, 'consumables': {'flask': [1235057]}} for row in rows]

        with patch('botend.services.simc_ptr_inputs._enrich_ptr_logs', side_effect=consumables_only):
            entry = prepare_ptr_inputs(self.snapshot, specs=('priest_holy',), include_mplus=True)['specializations'][0]
        self.assertEqual((entry['mplus_selected_samples'], entry['mplus_samples']), (1, 0))
        self.assertEqual(entry['raid_samples'], 0)
        self.assertEqual(entry['profile']['validation'], 'missing')

    def test_live_pool_without_race_keeps_gear_and_talents_ahead_of_frozen_candidates(self):
        PtrMplusConfig.objects.create()
        WowTalentVersion.objects.create(key='ptr-test', branch='ptr', current_build='12.2.0.71330', is_active=True,
                                        is_default_simulator=True)
        for index in range(4):
            fight = PtrMplusFight.objects.create(report_code=f'PTR{index}', fight_id=1, encounter_id=1252,
                                                 keystone_level=15 + index, fight_started_at=timezone.now(), fetch_status='fetched')
            PtrMplusSample.objects.create(fight=fight, actor_id=1, character_name=f'角色{index}', role='dps',
                                          class_name='Warrior', spec_name='Arms', dps=10, item_level=380)
        node = [{'talent_id': 10, 'node_id': 11, 'max_points': 2}]
        live_code = TalentBuildCodeEncoder.encode_for_spec(71, node, [dict(node[0], points=1)])
        frozen_code = TalentBuildCodeEncoder.encode_for_spec(71, node, [dict(node[0], points=2)])

        def facts(rows, *_):
            for row in rows:
                index = int(row['report_code'][-1])
                gear = [{'slot': slot, 'id': item, 'itemLevel': 324 + index}
                        for slot, (item, _level) in _equipment_slots(EQUIPMENT).items()]
                yield {**row, 'item_level': 380 if index == 1 else 300, 'gear_json': gear if index else [],
                       'talent_build_code': live_code if index else '', 'consumables': {'flask': [1235057]}}

        retained = {SPEC: {'heroes': {60: '英雄甲', 61: '英雄乙'}, 'rows': [
            {'equipment': EQUIPMENT, 'exact_build': False, 'frozen_slots': _equipment_slots(EQUIPMENT)},
            {'talent': frozen_code, 'talent_count': 12, 'observed_hero_id': 61},
        ]}}
        with (patch('botend.services.simc_ptr_inputs._enrich_ptr_logs', side_effect=lambda *args: list(facts(*args))),
              patch('botend.services.simc_ptr_inputs.prepare_log_talents', side_effect=lambda rows, *_args, **_kwargs: rows),
              patch('botend.services.simc_ptr_inputs._hero_details', return_value=60)):
            report = prepare_ptr_inputs(self.snapshot, specs=(SPEC,), include_mplus=True, frozen=retained)
        entry = report['specializations'][0]
        self.assertEqual(report['talent_metadata_build'], '12.2.0.71330')
        self.assertEqual((entry['mplus_selected_samples'], entry['mplus_samples'], entry['mplus_gear_and_talent_samples']), (4, 3, 3))
        self.assertEqual((entry['profile']['observation_origin'], entry['profile']['race_origin']), ('live_mplus', 'same_spec_ptr_baseline'))
        self.assertEqual(entry['profile']['comparison']['equipped_slot_mean'], 327)
        self.assertEqual([candidate['observation_origin'] for candidate in entry['observed_loadouts']],
                         ['live_mplus'] * 3 + ['frozen_mplus'])
        self.assertEqual([talent['code'] for talent in entry['hero_talents']], [live_code, frozen_code])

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
        rows[1]['item_level'] = 380
        self.assertEqual(next(_observed_profiles(SPEC, rows, 'mplus_support', BUILD, Counter()))['comparison']['sample_key'], 'second')
        rows[1]['equipment'] = rows[1]['equipment'].replace('ilevel=639', 'ilevel=640')
        self.assertEqual(next(_observed_profiles(SPEC, rows, 'mplus_support', BUILD, Counter()))['comparison']['sample_key'], 'first')

    def test_unordered_jewelry_and_small_cohort_keep_one_complete_observation(self):
        swapped = (EQUIPMENT.replace('finger1=,id=212058', 'finger2=,id=212058')
                   .replace('finger2=,id=212059', 'finger1=,id=212059')
                   .replace('trinket1=,id=212060', 'trinket2=,id=212060')
                   .replace('trinket2=,id=212061', 'trinket1=,id=212061')
                   .replace('race=orc', 'race=human').replace('ilevel=639', 'ilevel=640'))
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
        self.assertFalse(apl.ptr_prepared_allows_talent(unverified.talent))
        _check_resource_specs(profile, apl, template, unverified)

    def test_windwalker_retired_buffs_require_native_consensus_and_keep_main_buff(self):
        revision = 'ad4ae62e518c48fa2f7306c58f968a4d9bbb2eec'
        build = '12.2.0.71371'
        spec = 'monk_windwalker'
        avatar = 'heart_of_the_jade_serpent_yulons_avatar'
        unity = 'heart_of_the_jade_serpent_unity_within'
        content = (f'actions=tiger_palm,if=!buff.{avatar}.remains&(buff.{avatar}.down|buff.{avatar}.stack>1)\n'
                   f'actions+=/fists_of_fury,if=buff.{avatar}.up|buff.{avatar}.react|buff.{unity}.up|'
                   'buff.heart_of_the_jade_serpent.up')
        expected = ('actions=tiger_palm,if=!0&(1|0>1)\n'
                    'actions+=/fists_of_fury,if=0|0|0|buff.heart_of_the_jade_serpent.up')
        talents = [dict(hero_id=h, hero_name=str(h), code=str(h), validation='passed') for h in (64, 65)]
        profile = dict(content=EQUIPMENT, validation='passed')
        calls = []

        def validate(gear, code, *, apl, targets):
            calls.append((code, targets, apl))
            for token in (avatar, unity):
                if token in apl:
                    raise ValueError(f"Buff '{token}' not found.")

        def verify(check, rev=revision, rows=talents):
            return _verify_native_apl(spec, content, profile, rows, check, {}, revision=rev, build=build)

        result = verify(validate)
        self.assertEqual((result['coverage'], result['content']), ('full', expected))
        self.assertEqual(len(calls), 12)
        self.assertEqual(calls[-4:], [(str(h), count, expected) for h in (64, 65) for count in (1, 5)])
        saved = _write_apl(spec, result, revision, build, '踏风')
        changes = saved.validation_diagnostics[0]['unavailable_buff_conditions']
        self.assertEqual(changes, {**{f'buff.{avatar}.{key}': int(key == 'down')
                                      for key in ('remains', 'up', 'down', 'stack', 'react')},
                                   f'buff.{unity}.up': 0})

        def disagree(gear, code, *, apl, targets):
            raise ValueError(f"Buff '{avatar if targets == 1 else unity}' not found.")

        def partial(gear, code, **kwargs):
            if code == '64':
                validate(gear, code, **kwargs)

        for kept in (verify(disagree), verify(partial), verify(validate, 'a' * 40), verify(validate, rows=talents[:1])):
            self.assertEqual(kept['content'], content)
            self.assertNotIn('unavailable_buff_conditions', kept)

        def replay(gear, code, apl):
            validate(gear, code, apl=apl, targets=1)
            return {'slots': {}, 'talent_text_equal': True}

        inspector = SimpleNamespace(catalog={}, revision=revision, build=build, replay_initialization=replay)
        samples = {'inputs': [dict(spec=spec, hero=h, talents=str(h), items={}, profile='') for h in (64, 65)]}
        baseline = {'results': [dict(spec=spec, hero=h, mode='derived_apl', status='init_rejected') for h in (64, 65)]}
        with patch('botend.services.simc_ptr_inputs._equipment', return_value=('', {})), patch(
            'botend.services.simc_ptr_inputs.TalentBuildCodeDecoder.matches_spec', return_value=True,
        ):
            results = replay_native_apls([], {'derived': {spec: {'actions': content.splitlines()}}},
                                         samples, baseline, inspector)
        self.assertEqual([r['status'] for r in results], ['init_pass', 'init_pass'])
        self.assertTrue(all(r['unavailable_buff_conditions'] == changes for r in results))

    def test_brewmaster_retries_shado_pan_and_freezes_the_apl_matched_to_each_talent(self):
        spec = 'monk_brewmaster'
        original = ('actions=keg_smash,if=(hero_tree.master_of_harmony&'
                    '(talent.stormstouts_last_keg|buff.balanced_stratagem_physical.up&talent.balanced_stratagem)|'
                    'hero_tree.shadopan&talent.efficient_training)')
        variant = original.replace('buff.balanced_stratagem_physical.up', '0')
        profile = {'validation': 'passed', 'source': 'mplus_support', 'content':
                   EQUIPMENT.replace('warrior=', 'monk=').replace('spec=arms', 'spec=brewmaster')}
        talents = [{'validation': 'passed', 'hero_id': hero, 'hero_name': name, 'code': code}
                   for hero, name, code in ((65, '影踪派', 'A' * 32), (66, '祥和宗师', 'B' * 32))]
        calls = []

        def validate(_equipment, code, *, apl, targets):
            calls.append((code, apl, targets))
            if code == talents[0]['code'] and apl == original:
                raise ValueError("Buff 'balanced_stratagem_physical' not found.")

        owner = {125043: {'tree_index': 3, 'subtree_id': 66, 'spell_id': 450889}}
        result = _verify_native_apl(spec, original, profile, talents, validate, owner)
        self.assertEqual((result['coverage'], result['verified_hero_ids'], result['content']), ('full', [65, 66], original))
        self.assertEqual(calls, [(row['code'], content, count) for row, content in
                                 ((talents[0], original), (talents[1], original), (talents[0], variant)) for count in (1, 5)])

        publish_ptr_inputs({'game_build': BUILD, 'simc_revision': REVISION, 'specializations': [
            {'spec': spec, 'profile': profile, 'hero_talents': talents, 'apl': result},
        ]})
        apl = SimcApl.objects.get(source='ptr_prepared')
        saved_profile = SimcProfile.objects.get(source='ptr_prepared')
        template = SimcContentTemplate.objects.create(spec=spec, content=BASE_TEMPLATE)
        backend = SimcBackendBinary.objects.create(identifier='ptr-test', name='测试后端', platform='linux64',
                                                  current_version=REVISION, game_build=BUILD)
        get_or_create_symbol_scope(simc_revision=REVISION, wow_build=BUILD, symbol_kind='action',
                                   token='keg_smash', defaults={'is_active': True})
        foreign = SimcTalentString.objects.create(spec=spec, name='未验证', talent='C' * 32, use_ptr=True,
                                                  owner_user_id=1, is_selectable=True)
        for row, content in zip(talents, (variant, original)):
            with self.subTest(hero=row['hero_id']):
                talent = SimcTalentString.objects.get(talent=row['code'])
                self.assertEqual(talent.default_apl_id, apl.pk)
                task = create_task(user_id=1, name='酒仙测试', profile_id=saved_profile.pk, template_id=template.pk,
                                   apl_id=apl.pk, talent_string_id=talent.pk, backend_id=backend.pk)
                self.assertEqual(task.apl_version.payload['content'], content)
        task = create_task(user_id=1, name='个人天赋', profile_id=saved_profile.pk, template_id=template.pk,
                           apl_id=apl.pk, talent_string_id=foreign.pk, backend_id=backend.pk)
        self.assertEqual(task.apl_version.payload['content'], apl.content)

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
        self.assertLess(entry['apl']['content'].index('/whirlwind'), entry['apl']['content'].index('/execute'))
        self.assertCountEqual([call for call in calls if call[1]], [(code, True, count) for code in codes for count in (1, 5)])

        template = SimcContentTemplate.objects.create(spec=SPEC, content=BASE_TEMPLATE)
        live_apl = SimcApl.objects.create(name='正式服默认', spec=SPEC, is_system=True, is_selectable=True,
                                         source=SimcApl.SOURCE_SIMC_UPSTREAM, content=DEFAULT)
        live = SimcProfile.objects.create(name='正式服', spec=SPEC, class_name='warrior', use_ptr=False)
        publish_ptr_inputs(report)
        profile = SimcProfile.objects.get(source='ptr_prepared')
        apl = SimcApl.objects.get(source='ptr_prepared')
        talent = SimcTalentString.objects.get(system_key__endswith=f':{SPEC}:60')
        self.assertEqual(profile.name, 'PTR 武器战士')
        self.assertEqual(profile.profile_set, 'PTR_PREPARED')
        self.assertEqual(apl.name, 'PTR 武器战士 · 标准')
        self.assertEqual(talent.name, '屠戮者 · WCL 团本 · 单体')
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

    def test_refresh_apls_only_preserves_existing_gear_and_talents_while_renaming(self):
        from botend.services.simc_ptr_inputs import prepare_ptr_apl_refresh, publish_ptr_apl_refresh

        old_profile = SimcProfile.objects.create(
            system_key=f'ptr_prepared:{SPEC}', source=SimcProfile.SOURCE_PTR_PREPARED, user_id=None, use_ptr=True,
            name=f'[PTR 12.2 单体] {SPEC} 配装（大秘境观察）', class_name='warrior', spec=SPEC, version='12.2',
            profile_set='PTR_RAID', player_equipment=EQUIPMENT, sync_version=REVISION,
            player_config_mode='manual_equipment', is_active=True,
        )
        old_apl = SimcApl.objects.create(
            active_unique_key=f'system:global:ptr_prepared:{SPEC}', source=SimcApl.SOURCE_PTR_PREPARED,
            owner_user_id=None, is_system=True, is_active=True, is_selectable=True, sync_version=REVISION,
            name=f'[PTR 12.2 单体] {SPEC} 归一化 APL', class_name='warrior', spec=SPEC, content=DEFAULT,
        )
        t60 = SimcTalentString.objects.create(
            system_key=f'ptr_prepared:{REVISION}:{SPEC}:60', owner_user_id=None, is_system=True, is_active=True,
            is_selectable=True, name=f'[PTR 12.2 单体] {SPEC} 屠戮者', spec=SPEC, talent='A' * 32,
            hero_talent_names=['屠戮者'], default_apl=old_apl,
        )
        t61 = SimcTalentString.objects.create(
            system_key=f'ptr_prepared:{REVISION}:{SPEC}:61', owner_user_id=None, is_system=True, is_active=True,
            is_selectable=True, name=f'[PTR 12.2 单体] {SPEC} 山丘领主', spec=SPEC, talent='B' * 32,
            hero_talent_names=['山丘领主'], default_apl=old_apl,
        )
        report = prepare_ptr_apl_refresh(self.snapshot, specs=(SPEC,), validate=lambda *args, **kwargs: None)
        publish_ptr_apl_refresh(report)
        old_profile.refresh_from_db()
        old_apl.refresh_from_db()
        t60.refresh_from_db()
        t61.refresh_from_db()
        self.assertEqual(old_profile.player_equipment, EQUIPMENT)
        self.assertEqual(old_profile.name, 'PTR 武器战士')
        self.assertEqual(old_profile.profile_set, 'PTR_PREPARED')
        self.assertEqual(old_apl.name, 'PTR 武器战士 · 标准')
        self.assertLess(old_apl.content.index('/whirlwind'), old_apl.content.index('/execute'))
        self.assertEqual((t60.talent, t61.talent), ('A' * 32, 'B' * 32))
        self.assertEqual((t60.name, t61.name), (f'[PTR 12.2 单体] {SPEC} 屠戮者', f'[PTR 12.2 单体] {SPEC} 山丘领主'))
        self.assertEqual((t60.default_apl_id, t61.default_apl_id), (old_apl.pk, old_apl.pk))

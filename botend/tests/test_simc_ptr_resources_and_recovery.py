from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from botend.management.commands.update_simc_binary import Command as UpdateBinary
from botend.models import (
    DashboardUserGroup, PtrMplusConfig, PtrMplusFight, PtrMplusSample, SimcApl, SimcBackendBinary,
    SimcAplSymbol, SimcContentTemplate, SimcProfile, SimcTalentString, SimcTask, WclCombatantFact,
    WclConsumableObservation,
)
from botend.services.log_talent_analysis import prepare_log_talents
from botend.services.simc_composer import SimcComposer
from botend.services.simc_player_config import resolve_attribute_player_baseline
from botend.services.simc_task_service import (
    TaskCreationError, create_task_from_request, validate_resource_ownership,
)
from botend.services.wcl_combatant_snapshot import WCL_SLOTS
from botend.services.wcl_combatant_store import persist_events
from botend.tests.test_simc_default_player_templates import APL_CONTENT, BASE_TEMPLATE, DEFAULT_PLAYER
from botend.wow.talents.build_code import TalentBuildCodeDecoder


REVISION = 'a' * 40
PTR_BUILD = '12.2.0.71330'
LIVE_BUILD = '12.1.7.71263'
SPEC = 'warrior_fury'


def upstream_defaults(use_ptr, *, spec=SPEC, equipment=DEFAULT_PLAYER):
    return SimcProfile.objects.create(
        spec=spec, source=SimcProfile.SOURCE_SIMC_UPSTREAM, class_name='warrior', name='默认',
        use_ptr=use_ptr, player_config_mode='manual_equipment', player_equipment=equipment,
        sync_version=REVISION,
    )


def upstream_apl(use_ptr, *, spec=SPEC, **overrides):
    return SimcApl.objects.create(**({
        'spec': spec, 'class_name': 'warrior', 'content': APL_CONTENT,
        'name': ('[PTR] ' if use_ptr else '') + spec, 'is_system': True,
        'source': SimcApl.SOURCE_SIMC_UPSTREAM_PTR if use_ptr else SimcApl.SOURCE_SIMC_UPSTREAM,
        'sync_version': REVISION,
    } | overrides))


class PtrImporterTests(TestCase):
    @patch('botend.management.commands.import_simc_player_templates.REQUIRED_PROFILE_SPECS', {('warrior', 'fury')})
    @patch('botend.management.commands.import_simc_player_templates.resolve_hero_talent_names', return_value=[])
    def test_profile_talent_and_apl_imports_isolate_branch_and_retirement(self, _):
        old = []
        for use_ptr in (False, True):
            baseline = upstream_defaults(use_ptr, spec='warrior_arms')
            talent = SimcTalentString.objects.create(
                name='旧天赋', spec='warrior_arms', talent='OLD', is_system=True,
                system_key=baseline.system_key,
            )
            old.append((baseline, talent, upstream_apl(use_ptr, spec='warrior_arms')))
        with TemporaryDirectory() as directory:
            mid2 = Path(directory, 'MID2')
            mid2.mkdir()
            Path(mid2, 'MID2_Warrior_Fury.simc').write_text(DEFAULT_PLAYER, encoding='utf-8')
            mid3 = Path(directory, 'MID3')
            Path(directory, 'warrior_fury.simc').write_text(APL_CONTENT, encoding='utf-8')
            call_command('import_simc_player_templates', source_dir=str(mid2), profile_set='MID2', stdout=StringIO())
            call_command('import_simc_apl', source_dir=directory, strict=True, sync_version=REVISION, stdout=StringIO())
            for resource in old[0]:
                resource.refresh_from_db()
                self.assertFalse(resource.is_active)
            for resource in old[1]:
                resource.refresh_from_db()
                self.assertTrue(resource.is_active)
            options = dict(source_dir=str(mid3), profile_set='MID3', fallback_source_dir=str(mid2),
                           fallback_profile_set='MID2', use_ptr=True, stdout=StringIO(), stderr=StringIO())
            call_command('import_simc_player_templates', **options)
            ptr_profile = SimcProfile.objects.get(system_key=f'simc_upstream:ptr:{SPEC}')
            self.assertEqual((ptr_profile.profile_set, ptr_profile.version), ('MID2', '12.1'))
            mid3.mkdir()
            Path(mid3, 'MID3_Warrior_Fury.simc').write_text(
                DEFAULT_PLAYER.replace('UPSTREAM_BUILD', 'PTR_BUILD').replace('222222', '333333'),
                encoding='utf-8',
            )
            call_command('import_simc_player_templates', **options)
            call_command('import_simc_apl', source_dir=directory, strict=True, use_ptr=True,
                         sync_version=REVISION, stdout=StringIO())

        ptr_profile.refresh_from_db()
        self.assertEqual((ptr_profile.profile_set, ptr_profile.version), ('MID3', '12.2'))
        self.assertEqual(ptr_profile.name, 'PTR 狂怒战士 · MID3')
        self.assertIn('id=333333', resolve_attribute_player_baseline(SPEC, use_ptr=True))
        self.assertIn('id=222222', resolve_attribute_player_baseline(SPEC))
        self.assertEqual(SimcTalentString.objects.get(system_key=ptr_profile.system_key).talent, 'PTR_BUILD')
        self.assertEqual(SimcTalentString.objects.get(system_key=f'simc_upstream:{SPEC}').talent, 'UPSTREAM_BUILD')
        self.assertCountEqual(
            SimcApl.objects.filter(spec=SPEC, is_active=True).values_list('source', flat=True),
            [SimcApl.SOURCE_SIMC_UPSTREAM, SimcApl.SOURCE_SIMC_UPSTREAM_PTR],
        )
        for resource in old[1]:
            resource.refresh_from_db()
            self.assertFalse(resource.is_active)

    @patch('botend.management.commands.import_simc_player_templates.resolve_hero_talent_names', return_value=[])
    def test_sync_ptr_fills_missing_mid2_baselines_before_publishing_apls(self, _):
        from botend.constants.simc_specs import SIMC_REQUIRED_PROFILE_SPECS

        missing = {('druid', 'balance'), ('druid', 'guardian'), ('evoker', 'devastation')}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            apl_dir = root / 'ActionPriorityLists' / 'default'
            apl_dir.mkdir(parents=True)
            for tier in ('MID1', 'MID2'):
                folder = root / 'profiles' / tier
                folder.mkdir(parents=True)
                for actor, spec in SIMC_REQUIRED_PROFILE_SPECS:
                    if tier == 'MID2' and (actor, spec) in missing:
                        continue
                    token = {'deathknight': 'death_knight', 'demonhunter': 'demon_hunter'}.get(actor, actor)
                    content = DEFAULT_PLAYER.replace('warrior=', actor + '=').replace('spec=fury', f'spec={spec}')
                    (folder / f'{tier}_{token}_{spec}.simc').write_text(
                        content.replace('UPSTREAM_BUILD', tier + '_BUILD'), encoding='utf-8',
                    )
            for actor, spec in SIMC_REQUIRED_PROFILE_SPECS | {('evoker', 'augmentation'), ('druid', 'restoration')}:
                (apl_dir / f'{actor}_{spec}.simc').write_text(APL_CONTENT, encoding='utf-8')

            command = UpdateBinary(stderr=StringIO())
            command.simc_source_dir = directory
            with patch.object(command, '_validate_system_apl', return_value={
                'structural_valid': True, 'authoritative_valid': True,
            }) as validate:
                command._sync_ptr_generated_inputs(REVISION, PTR_BUILD, '/simc', REVISION)

        profiles = SimcProfile.objects.filter(use_ptr=True, sync_version=REVISION)
        self.assertEqual(profiles.count(), 32)
        self.assertEqual(profiles.filter(profile_set='MID2', version='12.1').count(), 29)
        self.assertCountEqual(
            profiles.filter(profile_set='MID1', version='12.0').values_list('spec', flat=True),
            [f'{actor}_{spec}' for actor, spec in missing],
        )
        talents = SimcTalentString.objects.filter(system_key__startswith='simc_upstream:ptr:')
        self.assertEqual(talents.filter(talent='MID1_BUILD').count(), 3)
        self.assertEqual(talents.filter(talent='MID2_BUILD').count(), 29)
        apls = SimcApl.objects.filter(source=SimcApl.SOURCE_SIMC_UPSTREAM_PTR, sync_version=REVISION, is_active=True)
        self.assertEqual(apls.count(), 34)
        self.assertEqual(validate.call_count, 32)
        self.assertEqual(apls.filter(validation_game_build=PTR_BUILD, is_selectable=True).count(), 32)
        self.assertCountEqual(apls.filter(is_selectable=False).values_list('spec', flat=True),
                              ['evoker_augmentation', 'druid_restoration'])

    @patch('botend.management.commands.import_simc_player_templates.REQUIRED_PROFILE_SPECS', {('warrior', 'fury')})
    @patch('botend.management.commands.import_simc_player_templates.resolve_hero_talent_names', return_value=[])
    def test_repeated_cli_skips_missing_ptr_tier_but_live_requires_fallback(self, _):
        with TemporaryDirectory() as directory:
            mid1, mid2, mid3 = (Path(directory, tier) for tier in ('MID1', 'MID2', 'MID3'))
            mid1.mkdir()
            (mid1 / 'MID1_Warrior_Fury.simc').write_text(DEFAULT_PLAYER, encoding='utf-8')
            args = ['--source-dir', str(mid3), '--profile-set', 'MID3', '--use-ptr',
                    '--fallback-source-dir', str(mid2), '--fallback-profile-set', 'MID2']
            with self.assertRaisesRegex(CommandError, '逐一对应'):
                call_command('import_simc_player_templates', *args, '--fallback-source-dir', str(mid1))
            call_command('import_simc_player_templates', *args, '--fallback-source-dir', str(mid1),
                         '--fallback-profile-set', 'MID1')
            mid2.mkdir()
            live = dict(source_dir=str(mid2), profile_set='MID2', fallback_source_dir=str(mid1),
                        fallback_profile_set='MID1')
            call_command('import_simc_player_templates', **live)
            (mid2 / 'MID2_Warrior_Fury.simc').write_text(DEFAULT_PLAYER, encoding='utf-8')
            with self.assertRaisesRegex(CommandError, '回退 Profile 目录不存在'):
                call_command('import_simc_player_templates', **dict(live, fallback_source_dir=str(mid3)))
            self.assertEqual(SimcProfile.objects.get(system_key='simc_upstream:warrior_fury').profile_set, 'MID1')
            self.assertEqual(SimcProfile.objects.get(system_key='simc_upstream:ptr:warrior_fury').profile_set, 'MID1')

    def test_publisher_passes_ptr_input_and_does_not_publish_a_rejected_spec(self):
        live = upstream_apl(False, is_selectable=False)
        ptr = upstream_apl(True, is_selectable=False)
        rejected = upstream_apl(True, spec='warrior_arms', is_selectable=False)
        upstream_defaults(False, equipment=DEFAULT_PLAYER.replace('222222', '111111'))
        upstream_defaults(True)
        upstream_defaults(True, spec='warrior_arms', equipment=DEFAULT_PLAYER.replace('spec=fury', 'spec=arms'))
        errors = StringIO()
        command = UpdateBinary(stderr=errors)
        actual_inputs = []

        def validate(content, *, validation_context, **_):
            text = validation_context['validation_input']
            actual_inputs.append(text)
            if 'spec=arms' in text:
                return {'structural_valid': True, 'authoritative_valid': False,
                        'authoritative_error': {'code': 'ptr_not_ready'}}
            return {'structural_valid': True, 'authoritative_valid': True}

        with patch('botend.management.commands.update_simc_binary.RestrictedSimcValidator'), patch(
            'botend.management.commands.update_simc_binary.validate_payload', side_effect=validate,
        ):
            command._publish_system_apl_corpus(REVISION, LIVE_BUILD, '/simc', REVISION)
            command._publish_system_apl_corpus(REVISION, PTR_BUILD, '/simc', REVISION, use_ptr=True)
        self.assertNotIn('ptr=1', actual_inputs[0])
        self.assertIn('id=111111', actual_inputs[0])
        self.assertTrue(all('ptr=1' in value for value in actual_inputs[1:]))
        for apl, build in ((live, LIVE_BUILD), (ptr, PTR_BUILD)):
            apl.refresh_from_db()
            self.assertTrue(apl.is_selectable)
            self.assertEqual(apl.validation_game_build, build)
        rejected.refresh_from_db()
        self.assertFalse(rejected.is_selectable)
        self.assertIn('warrior_arms: ptr_not_ready', errors.getvalue())


class WclRecoveryTests(TestCase):
    def add_log(self, index, *, choice, gear, keystone_level=18, race=None):
        code = f'ptr{index}'
        fight = PtrMplusFight.objects.create(
            report_code=code, fight_id=1, encounter_id=162811, keystone_level=keystone_level,
            fight_started_at=timezone.now(), fetch_status='fetched',
        )
        name = f'战士{index}'
        PtrMplusSample.objects.create(
            fight=fight, actor_id=2, class_name='Warrior', spec_name='Fury',
            role='dps', character_name=name, realm='测试服', dps=1000, item_level=380,
        )
        event = {
            'sourceID': 2, 'source': {'id': 2, 'name': name, 'server': '测试服'},
            'specID': 72, 'gear': gear,
            'talentTree': [{'id': entry_id, 'rank': 1} for entry_id in (100 + choice, 201, 301)],
        }
        if race:
            event['race'] = race
        persist_events(code, {1: [event]})
        WclConsumableObservation.objects.create(
            report_code=code, fight_id=1, actor_id=2,
            payload={'potion': [1236994], 'flask': [1235108], 'augmentation': [1264426]},
            fetched_at=timezone.now(),
        )

    def create_log_fixtures(self):
        ptr_equipment = DEFAULT_PLAYER.replace('race=orc', 'race=tauren') + 'food=royal_roast\n'
        upstream_defaults(True, equipment=ptr_equipment)
        gear = [{'id': 200000 + index, 'itemLevel': 390} for index in range(len(WCL_SLOTS))]
        gear[0].update(bonusIDs=[1200, '1201', -1], permanentEnchant=500, gems=[{'id': 400}, 401])
        gear[15]['temporaryEnchant'] = 8052
        self.add_log(1, choice=1, gear=[{'slot': 15, 'id': 222222}, gear[0]], keystone_level=23, race='Orc')
        self.add_log(2, choice=1, gear=gear)
        shorter = [dict(item) for item in gear]
        shorter[16]['id'] = 0
        self.add_log(3, choice=2, gear=shorter)

    def run_recovery(self, **options):
        nodes = [dict(node_id=entry_id, talent_id=entry_id, spell_id=entry_id,
                      tree_type=tree, max_points=1, db2_subtree_id=subtree)
                 for entry_id, tree, subtree in (
                     (101, 'class', 0), (102, 'class', 0), (201, 'spec', 0), (301, 'hero', 60),
                 )]
        provider = Mock()
        provider.get_decoder_node_list.return_value = nodes
        out, errors = StringIO(), StringIO()
        with TemporaryDirectory() as directory:
            for filename in ('TraitNode.csv', 'TraitNodeXTraitNodeEntry.csv'):
                Path(directory, filename).touch()
            provider.resolved_version = SimpleNamespace(
                source_dir=directory, granted_entries_json={}, current_build=PTR_BUILD, branch='ptr',
            )

            def prepare(rows, class_name, spec_name, *, provider, encode_builds):
                return prepare_log_talents(rows, class_name, spec_name, provider=provider,
                                           metadata=nodes, encode_builds=encode_builds)

            path = 'botend.services.simc_wcl_profile_recovery.'
            with patch(path + 'resolve_ptr_talent_provider', return_value=provider), patch(
                path + 'prepare_log_talents', side_effect=prepare,
            ), patch(path + 'resolve_hero_talent_names', return_value=['屠戮者']) as hero:
                call_command('sync_ptr_simc_profiles_from_logs', specs=SPEC, stdout=out, stderr=errors, **options)
                self.assertTrue(hero.call_args.kwargs['use_ptr'])
        return out.getvalue(), errors.getvalue(), nodes

    def test_fact_selection_restores_two_real_codes_and_all_actor_slots(self):
        self.create_log_fixtures()
        self.assertEqual(WclCombatantFact.objects.count(), 3)
        before = PtrMplusConfig.objects.count()
        out, _, _ = self.run_recovery(dry_run=True)
        self.assertIn('玩家配置 1 项，天赋 2 项', out)
        self.assertFalse(SimcProfile.objects.filter(source=SimcProfile.SOURCE_WCL).exists())
        self.assertFalse(SimcTalentString.objects.exists())
        self.assertEqual(PtrMplusConfig.objects.count(), before)

        _, _, nodes = self.run_recovery()
        profile = SimcProfile.objects.get(system_key=f'wcl_ptr:{SPEC}')
        self.assertTrue(profile.use_ptr)
        lines = dict(line.split('=', 1) for line in profile.player_equipment.splitlines())
        self.assertEqual(lines['race'], 'tauren')
        self.assertEqual(lines['level'], '90')
        self.assertEqual(lines['role'], 'attack')
        self.assertEqual(lines['head'], ',id=200000,ilevel=390,enchant_id=500,bonus_id=1200/1201,gem_id=400/401')
        for index, slot in enumerate(WCL_SLOTS):
            slot = {'shoulder': 'shoulders', 'wrist': 'wrists'}.get(slot, slot)
            self.assertTrue(lines[slot].startswith(f',id={200000 + index},ilevel=390'))
        self.assertEqual(lines['potion'], 'potion_of_recklessness_2')
        self.assertEqual(lines['flask'], 'flask_of_the_magisters_2')
        self.assertEqual(lines['food'], 'royal_roast')
        self.assertEqual(lines['augmentation'], 'void_touched')
        self.assertEqual(lines['temporary_enchant'], 'main_hand:thalassian_phoenix_oil_2')
        self.assertNotIn('talents', lines)
        saved = list(SimcTalentString.objects.filter(system_key__startswith=f'wcl_ptr:{SPEC}:').order_by('pk'))
        self.assertEqual(len(saved), 2)
        for talent, entry in zip(saved, (101, 102)):
            decoded = TalentBuildCodeDecoder.decode_node_states(talent.talent, nodes)
            self.assertEqual(decoded[f'class:{entry}']['points'], 1)
            self.assertEqual(talent.name, '屠戮者 · WCL 实战 · 通用')
        self.run_recovery(max_talents_per_spec=1)
        self.assertEqual(SimcProfile.objects.get(system_key=profile.system_key).pk, profile.pk)
        self.assertEqual(list(SimcTalentString.objects.filter(is_active=True).order_by('pk').values_list('pk', 'talent')),
                         [(t.pk, t.talent) for t in saved])

    def test_simc_validation_failure_leaves_all_published_resources_untouched(self):
        self.create_log_fixtures()
        self.run_recovery(max_talents_per_spec=1)
        original = SimcProfile.objects.get(system_key=f'wcl_ptr:{SPEC}')
        original.player_equipment = '原有发布'
        original.save(update_fields=['player_equipment'])

        def run(args, **kwargs):
            document = Path(args[1].split('=', 1)[1]).read_text(encoding='utf-8')
            for directive in ('ptr=1', 'strict_parsing=1', 'iterations=1', 'threads=1', 'talents='):
                self.assertIn(directive, document)
            return SimpleNamespace(returncode=1, stdout='', stderr='PTR 校验未通过')

        with patch('botend.services.simc_wcl_profile_recovery.subprocess.run', side_effect=run), patch(
            'botend.management.commands.sync_ptr_simc_profiles_from_logs.acquire_simc_heavy_job_lock',
        ):
            out, errors, _ = self.run_recovery(validate=True, simc_binary='simc')
        self.assertIn('玩家配置 0 项，天赋 0 项', out)
        self.assertIn('PTR 校验未通过', errors)
        original.refresh_from_db()
        self.assertEqual(original.player_equipment, '原有发布')
        self.assertEqual(SimcTalentString.objects.count(), 1)

    def test_system_wcl_profile_is_visible_and_immutable_in_task_creation(self):
        user = User.objects.create_user('ptr_reader')
        DashboardUserGroup.objects.create(
            name='模拟工作流与历史', permission_codes=['simc.workflow', 'simc.history'],
        ).users.add(user)
        self.client.force_login(user)
        SimcBackendBinary.objects.update_or_create(identifier='production', defaults={
            'current_version': REVISION, 'game_build': LIVE_BUILD, 'is_active': True,
        })
        SimcAplSymbol.objects.get_or_create(token='auto_attack', symbol_kind=SimcAplSymbol.KIND_ACTION)
        player = SimcProfile.objects.create(
            system_key=f'wcl_ptr:{SPEC}', name='PTR 实战配装', spec=SPEC, class_name='warrior',
            source=SimcProfile.SOURCE_WCL, use_ptr=True, player_config_mode='manual_equipment',
            player_equipment=DEFAULT_PLAYER.replace('talents=UPSTREAM_BUILD\n', ''),
        )
        template = SimcContentTemplate.objects.create(name='基础', spec=SPEC, content=BASE_TEMPLATE,
                                                       owner_user_id=user.pk, is_selectable=True)
        apl = upstream_apl(True, is_selectable=True)
        live_apl = upstream_apl(False, is_selectable=True)
        talent = SimcTalentString.objects.create(spec=SPEC, talent='PTR_BUILD', name='PTR 天赋',
                                                 system_key=f'wcl_ptr:{SPEC}:1', is_system=True)
        validate_resource_ownership('profile', player, user.pk)
        profiles = self.client.get('/api/simc-profile/?view=summary').json()
        self.assertIn(player.pk, [row['id'] for row in profiles['data'] if row['use_ptr'] and row['is_system']])
        request = {
            'name': 'PTR 任务', 'simc_profile_id': player.pk,
            'base_template_id': template.pk, 'selected_apl_id': apl.pk, 'talent_string_id': talent.pk,
        }
        response = self.client.post('/api/simc-task/', request, content_type='application/json').json()
        self.assertTrue(response['success'], response)
        self.assertTrue(response['data']['use_ptr'])
        task = SimcTask.objects.get(pk=response['data']['id'])
        self.assertTrue(task.profile_version.payload['use_ptr'])
        self.assertIn('ptr=1', SimcComposer(user.pk).compose_validation_input(player, apl.content))
        self.assertTrue(self.client.get('/api/simc-task/').json()['data'][0]['use_ptr'])
        self.assertTrue(self.client.get(f'/api/simc-workbench/tasks/{task.pk}/').json()['data']['use_ptr'])
        self.assertTrue(self.client.get(f'/api/simc-workbench/profiles/{player.pk}/').json()['data']['is_system'])

        upstream_defaults(False, equipment=DEFAULT_PLAYER.replace('222222', '111111'))
        upstream_defaults(True)
        for query, expected_id in (('', live_apl.pk), ('&use_ptr=1', apl.pk)):
            payload = self.client.get(f'/api/simc-apl-candidates/?spec={SPEC}{query}').json()
            self.assertEqual(payload['default_apl_id'], expected_id)
            self.assertCountEqual([row['id'] for row in payload['data']], [live_apl.pk, apl.pk])
        request.pop('simc_profile_id')
        response = self.client.post(
            '/api/simc-task/', request | {'player_source': {'type': 'default'}, 'spec': SPEC},
            content_type='application/json',
        ).json()
        self.assertTrue(response['success'], response)
        baseline_task = SimcTask.objects.get(pk=response['data']['id'])
        self.assertTrue(baseline_task.profile_version.payload['use_ptr'])
        self.assertIn('id=222222', baseline_task.profile_version.payload['player_equipment'])

        updates = dict(simc_profile_id=player.pk, name='不应覆盖', use_ptr=False)
        create_task_from_request(user_id=user.pk, profile_fields=updates, base_template_id=template.pk,
                                 selected_apl_id=apl.pk, talent_string_id=talent.pk)
        player.refresh_from_db()
        self.assertEqual(player.name, 'PTR 实战配装')
        self.assertTrue(player.use_ptr)
        with self.assertRaisesMessage(TaskCreationError, '分支不一致'):
            create_task_from_request(user_id=user.pk, profile_fields=updates, base_template_id=template.pk,
                                     selected_apl_id=live_apl.pk, talent_string_id=talent.pk)

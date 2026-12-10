import json
import subprocess
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from botend.models import (
    SimcApl,
    SimcBackendBinary,
    SimcProfile,
    SimcSkillDamageSnapshot,
    WowSpellSnapshot,
    WowTalentVersion,
)
from botend.services.simc_skill_damage import (
    SimcSkillDamageSnapshotService as Snapshots,
    _read_apl_guards,
    localize_skill_damage_payload,
)
from botend.services.simc_skill_snapshot_storage import SkillSnapshotActorStorage as Storage


REVISION = 'a' * 40
LIVE_BUILD = '12.1.7.71263'
PTR_BUILD = '12.2.0.71269'
SKILL_SERVICE = 'botend.services.simc_skill_damage'


def published_snapshot(branch, *, revision=REVISION, build=PTR_BUILD):
    snapshot = SimcSkillDamageSnapshot.objects.create(
        data_branch=branch, simc_revision=revision, game_build=build,
        schema_revision=Snapshots.DATASET_SCHEMA_REVISION,
        status=SimcSkillDamageSnapshot.STATUS_SUCCEEDED, generated_spec_count=1,
        payload={'payload_format': Snapshots.PAYLOAD_FORMAT, 'storage_format': Snapshots.STORAGE_FORMAT,
                 'wire_schema_revision': Snapshots.WIRE_SCHEMA_REVISION, 'total_spec_count': 1},
    )
    actor = Storage.create_actor(
        snapshot=snapshot, ordinal=0, class_name='warrior', specialization='arms',
        actor_payload={
            'class': 'warrior', 'specialization': 'arms', 'hero_talent_trees': [{'id': 60}, {'id': 61}],
            'apl_talent_guards': {'123': 'talent.frozen'},
            'actions': [{'token': token, 'spell_id': spell_id, 'player_skill': True,
                         'product': {'supported': True, 'final_normalized_damage': damage,
                                     'final_normalized_damage_by_target': dict.fromkeys(('1', '2', '5', '10', '20'), damage)}}
                        for token, spell_id, damage in [('execute', 163201, 100), ('whirlwind', 1680, 150)]],
        },
        unresolved_payload=[{'reason': branch}], raw_action_count=2, display_action_count=2,
    )
    return snapshot, actor


@override_settings(SIMC_CONFIG={'simc_path': __file__})
class PtrSkillSnapshotServiceTests(TestCase):
    def test_identity_and_retention_are_independent_per_branch(self):
        retail, _ = published_snapshot('retail')
        published_snapshot('ptr', revision='b' * 40)
        published_snapshot('ptr', revision='c' * 40)
        ptr, _ = published_snapshot('ptr')

        self.assertEqual(Snapshots.latest_display_snapshot(), retail)
        self.assertEqual(Snapshots.latest_display_snapshot(data_branch='ptr'), ptr)
        self.assertEqual(SimcSkillDamageSnapshot.latest_success('retail'), retail)
        self.assertEqual(SimcSkillDamageSnapshot.latest_success(), ptr)
        Snapshots.prune_obsolete_snapshots(data_branch='ptr')
        self.assertEqual(SimcSkillDamageSnapshot.objects.filter(data_branch='ptr').count(), 2)
        self.assertTrue(SimcSkillDamageSnapshot.objects.filter(pk=retail.pk).exists())

    def test_uses_native_ptr_build_and_rejects_live_only_binary(self):
        backend, _ = SimcBackendBinary.objects.update_or_create(
            identifier='production', defaults={'current_version': REVISION, 'game_build': LIVE_BUILD,
                                               'simc_path': __file__, 'is_active': True},
        )
        with patch(f'{SKILL_SERVICE}.subprocess.run') as run:
            run.return_value = subprocess.CompletedProcess([], 0, f'World of Warcraft {LIVE_BUILD} Live', '')
            with self.assertRaisesRegex(ValueError, '未确认载入 PTR DBC'):
                Snapshots.create_for_current_backend(data_branch='ptr')
            self.assertFalse(SimcSkillDamageSnapshot.objects.exists())

            run.return_value.stdout = f'World of Warcraft {PTR_BUILD} PTR'
            service = Snapshots.create_for_current_backend(data_branch='ptr')
            run.assert_called_with([__file__, 'ptr=1', 'display_build=2'],
                                   capture_output=True, text=True, timeout=10)
        self.assertEqual(service.backend, backend)
        self.assertEqual(service.snapshot.game_build, PTR_BUILD)
        self.assertEqual(service.snapshot.payload['identity']['data_branch'], 'ptr')
        with self.assertRaisesRegex(ValueError, '分支'):
            Snapshots(service.snapshot, data_branch='retail')
        with self.assertRaisesRegex(ValueError, '分支'):
            Snapshots.create_for_current_backend(data_branch='beta')
        with self.assertRaisesMessage(CommandError, '--branch 与快照记录不一致'):
            call_command('generate_simc_skill_damage_snapshot', snapshot_id=service.snapshot.pk,
                         branch='retail', stdout=StringIO())
        service.snapshot.refresh_from_db()
        self.assertEqual(service.snapshot.status, SimcSkillDamageSnapshot.STATUS_PENDING)
        with patch.object(Snapshots, 'generate', return_value={}) as generate:
            published_snapshot('retail', build=LIVE_BUILD)
            with patch(f'{SKILL_SERVICE}._probe_ptr_game_build', return_value=PTR_BUILD):
                refreshed = Snapshots.refresh_after_dbc_update(data_branch='ptr')
            self.assertEqual(refreshed.pk, service.snapshot.pk)
            generate.assert_called_once_with(isolate_profiles=True, materialize_result=False)

    def test_profile_preference_and_talent_version(self):
        def profile(spec, key, *, source=SimcProfile.SOURCE_SIMC_UPSTREAM, ptr=True):
            return SimcProfile.objects.create(class_name=spec.split('_')[0], spec=spec, name=key,
                                              source=source, use_ptr=ptr, system_key=key)

        live = profile('warrior_arms', 'simc_upstream:live:warrior_arms', ptr=False)
        upstream = profile('warrior_arms', 'simc_upstream:ptr:warrior_arms')
        profile('warrior_arms', 'wcl_ptr:warrior_arms', source=SimcProfile.SOURCE_WCL)
        wcl = profile('mage_fire', 'wcl_ptr:mage_fire', source=SimcProfile.SOURCE_WCL)
        profile('druid_restoration', 'wcl_ptr:druid_restoration', source=SimcProfile.SOURCE_WCL)
        profile('mage_frost', 'simc_upstream:live:mage_frost', ptr=False)
        version, _ = WowTalentVersion.objects.update_or_create(
            key='ptr', defaults={'branch': 'ptr', 'is_active': True, 'status': 'active',
                                 'current_build': PTR_BUILD},
        )
        service = Snapshots(SimpleNamespace(data_branch='ptr', schema_revision=60), backend=SimpleNamespace())
        required = {('warrior', 'arms'), ('mage', 'fire')}
        with patch(f'{SKILL_SERVICE}.SIMC_REQUIRED_PROFILE_SPECS', required):
            arms, fire, augmentation = service._profiles()
        self.assertEqual((arms, fire), (upstream, wcl))
        self.assertTrue(augmentation.use_ptr)
        self.assertEqual(service._talent_version(), version)
        live_service = Snapshots(SimpleNamespace(data_branch='retail', schema_revision=60), backend=SimpleNamespace())
        with patch(f'{SKILL_SERVICE}.SIMC_REQUIRED_PROFILE_SPECS', {('warrior', 'arms'), ('mage', 'frost')}):
            _frost, retail, probe = live_service._profiles()
        self.assertEqual(retail, live)
        self.assertFalse(probe.use_ptr)

    def test_all_three_export_invocations_use_ptr_and_non_default_binary(self):
        binary = str(Path(__file__).with_name('test_simc_skill_damage_snapshot.py'))
        service = Snapshots(
            SimpleNamespace(data_branch='ptr', simc_revision=REVISION, game_build=PTR_BUILD),
            backend=SimpleNamespace(identifier='ptr', simc_path=binary),
        )
        self.assertEqual(service._binary_path(), binary)
        stat = Path(binary).stat()
        fingerprint = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
        _read_apl_guards.cache_clear()
        self.addCleanup(_read_apl_guards.cache_clear)

        def run(command, **kwargs):
            self.assertEqual(command[0], binary)
            self.assertIn('ptr=1', command)
            if 'display_build=2' in command:
                return subprocess.CompletedProcess(command, 0, f'World of Warcraft {PTR_BUILD} PTR', '')
            output, = (option.split('=', 1)[1] for option in command if '_export=' in option)
            Path(output).write_text(json.dumps({
                'schema_version': Snapshots.EXPORTER_SCHEMA_REVISION, 'simc_revision': REVISION,
                'game_build': PTR_BUILD, 'talents': [], 'actors': [], 'talent_catalog': [],
            }), encoding='utf-8')
            return subprocess.CompletedProcess(command, 0, '', '')

        profile = SimcProfile(class_name='warrior', spec='warrior_arms')
        with (
            patch(f'{SKILL_SERVICE}.subprocess.run', side_effect=run) as calls,
            patch(f'{SKILL_SERVICE}.SimcComposer') as composer,
            patch(f'{SKILL_SERVICE}.build_single_talent_actor_input', return_value=''),
            patch.object(service, '_validate_export'),
            patch(f'{SKILL_SERVICE}.collect_skill_damage_unresolved', return_value=[]),
        ):
            self.assertEqual(service._global_damage_talent_catalog(), {})
            service._run_profile_export(profile, ())
            self.assertTrue(composer.return_value.compose_validation_input.call_args.args[0].use_ptr)
            self.assertEqual(_read_apl_guards(binary, fingerprint, 'ptr'), {})
        self.assertEqual(calls.call_count, 4)
        self.assertFalse(profile.use_ptr)


class PtrSkillSnapshotAPITests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='ptr-skill-admin', is_superuser=True, is_staff=True,
        )
        self.client.force_login(self.user)
        self.url = reverse('simc_skill_damage_snapshot')

    def test_index_summary_actor_and_fragments_stay_in_requested_branch(self):
        retail, _ = published_snapshot('retail', build=LIVE_BUILD)
        ptr, actor = published_snapshot('ptr')
        SimcBackendBinary.objects.update_or_create(
            identifier='production', defaults={'current_version': REVISION, 'game_build': LIVE_BUILD,
                                               'is_active': True},
        )
        for row in (retail, ptr):
            params = {'branch': row.data_branch}
            index = self.client.get(self.url, {**params, 'index': 1}).json()['data']
            summary = self.client.get(self.url, {**params, 'summary': 1}).json()['data']
            self.assertEqual((index['snapshot']['id'], summary['job']['id']), (row.pk, row.pk))
            self.assertEqual(index['snapshot']['identity']['data_branch'], row.data_branch)
            self.assertEqual(summary['job']['identity']['data_branch'], row.data_branch)
        self.assertEqual(self.client.get(self.url, {'index': 1}).json()['data']['snapshot']['id'], retail.pk)
        self.assertEqual(self.client.get(self.url, {'branch': 'beta'}).status_code, 400)
        for branch, description in [('wow', '正式服数值描述'), ('wowxptr', '测试服数值描述')]:
            WowSpellSnapshot.objects.create(
                branch=branch, locale='zhCN', spell_id=163201, name='Execute',
                name_zh='斩杀', description=description,
            )
        actor_query = {'snapshot_id': ptr.pk, 'actor_id': actor.pk}
        for view in ('actor_page', 'unresolved_fragment'):
            self.assertEqual(self.client.get(self.url, {**actor_query, 'view': view}).status_code, 404)
        response = self.client.get(self.url, {**actor_query, 'branch': 'ptr', 'view': 'actor_page'})
        self.assertEqual(response.status_code, 200, response.content)
        snapshot = response.json()['data']['snapshot']
        self.assertEqual(snapshot['identity']['data_branch'], 'ptr')
        execute = next(action for action in snapshot['actors'][0]['actions'] if action['spell_id'] == 163201)
        self.assertEqual(execute['description_zh'], '测试服数值描述')
        fragment = self.client.get(self.url, {**actor_query, 'branch': 'ptr', 'view': 'unresolved_fragment'})
        self.assertIn('ptr', fragment.json()['data']['fragment']['text'])
        for branch, expected in [('ptr', '测试服数值描述'), ('retail', '正式服数值描述')]:
            payload = {'actors': [{'actions': [{'spell_id': 163201}]}]}
            localized = localize_skill_damage_payload(payload, data_branch=branch)
            self.assertEqual(localized['actors'][0]['actions'][0]['description_zh'], expected)

    def test_post_passes_branch_to_child_and_returns_ptr_progress(self):
        ptr, _ = published_snapshot('ptr')
        ptr.status = SimcSkillDamageSnapshot.STATUS_RUNNING
        ptr.save(update_fields=['status'])

        def start(command, **kwargs):
            self.assertEqual(command[command.index('--branch') + 1], 'ptr')
            Path(command[command.index('--ready-file') + 1]).write_text(str(ptr.pk), encoding='utf-8')
            return SimpleNamespace()

        with patch.object(Snapshots, 'create_for_current_backend', return_value=SimpleNamespace(
            snapshot=ptr, backend=None,
        )) as claim, patch('botend.dashboard.api.simc_workbench.subprocess.Popen', side_effect=start):
            response = self.client.post(self.url, {'branch': 'ptr'}, content_type='application/json')
            self.assertEqual(response.status_code, 202, response.content)
            self.assertEqual(response.json()['data']['job']['identity']['data_branch'], 'ptr')
            claim.assert_called_once_with(self.user.pk, claim=True, data_branch='ptr')
        self.assertEqual(self.client.post(self.url, {'branch': 'beta'}, content_type='application/json').status_code, 400)

    def test_apl_from_latest_ptr_prefers_ptr_template_then_falls_back(self):
        ptr, actor = published_snapshot('ptr')
        published_snapshot('retail', build=LIVE_BUILD)
        base = 'actions=auto_attack\nactions+=/execute\nactions+=/whirlwind\n'
        for source, content in [(SimcApl.SOURCE_SIMC_UPSTREAM, base),
                                (SimcApl.SOURCE_SIMC_UPSTREAM_PTR, f'# PTR APL\n{base}')]:
            SimcApl.objects.create(spec='warrior_arms', class_name='warrior', name=source,
                                   source=source, content=content, is_system=True)
        url = reverse('simc_skill_damage_apl')
        query = {'snapshot_id': ptr.pk, 'actor_id': actor.pk}
        response = self.client.post(url, {**query, 'branch': 'retail'}, content_type='application/json')
        self.assertEqual(response.status_code, 409)
        for title, expected in [('测试服草稿', True), ('后备草稿', False)]:
            response = self.client.post(url, {**query, 'title': title}, content_type='application/json')
            self.assertEqual(response.status_code, 201, response.content)
            draft = SimcApl.objects.get(pk=response.json()['data']['id'])
            self.assertEqual('# PTR APL' in draft.content, expected)
            SimcApl.objects.filter(source=SimcApl.SOURCE_SIMC_UPSTREAM_PTR).update(is_active=False)

    def test_existing_dashboard_contains_branch_tabs(self):
        response = self.client.get(reverse('dashboard'))
        self.assertEqual(response.status_code, 200)
        doc = BeautifulSoup(response.content, 'html.parser')
        tabs = doc.select('#simc-skill-damage-panel #simc-skill-damage-branch-tabs[role=tablist] [role=tab]')
        self.assertEqual([(tab['data-branch'], tab.get_text(strip=True), tab['aria-selected']) for tab in tabs],
                         [('retail', '正式服', 'true'), ('ptr', 'PTR', 'false')])
        self.assertEqual(self.url, '/api/simc-skill-damage/')

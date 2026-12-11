import csv
import hashlib
import json
import sqlite3
import subprocess
import tempfile
from contextlib import closing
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
from botend.services.simc_ptr_spell_tooltips import PTR_71269_SPELL_SOURCE, _SCALING
from botend.services.simc_skill_snapshot_storage import SkillSnapshotActorStorage as Storage
from botend.services.wow_spell_display import SpellDisplayReader, ptr_spell_name_source


REVISION = 'a' * 40
LIVE_BUILD = '12.1.7.71263'
PTR_BUILD = '12.2.0.71269'
SKILL_SERVICE = 'botend.services.simc_skill_damage'


def cache_wago_table(directory, table, locale, headers, rows):
    suffix = '' if locale == 'zhCN' else f'.{locale}'
    path = directory / f'{table}{suffix}.csv'
    with path.open('w', encoding='utf-8', newline='') as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        writer.writerows(rows)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = {'identity': {'branch': 'ptr', 'build': PTR_BUILD, 'table': table, 'locale': locale},
                'sha256': digest, 'url': f'https://wago.tools/db2/{table}/csv?build={PTR_BUILD}&locale={locale}',
                'rows': len(rows), 'headers': headers}
    path.with_suffix('.csv.manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    return digest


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
        ptr.schema_revision = Snapshots.PTR_DATASET_SCHEMA_REVISION
        ptr.save(update_fields=['status', 'schema_revision'])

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

    def test_frozen_ptr_tooltips_restore_only_verified_display_text(self):
        from botend.services.wow_spell_display import _ptr_spell_name_index

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cached = root / PTR_BUILD / 'zhCN'
            cached.mkdir(parents=True)
            digest = cache_wago_table(cached, 'Spell', 'zhCN',
                ('ID', 'Name_lang', 'Description_lang', 'AuraDescription_lang'), [
                    (49998, '灵界打击', '$?s137006[两把武器造成$s1点物理伤害][武器造成$s1点物理伤害]，'
                     '并为你恢复之前$s4秒内所受伤害的${$s2}.2%。', ''),
                    (1268917, '邪恶光环', '$spelldesc377440', '急速提高${$W1}.1%。'),
                    (377440, '亡者魔导师', '亡者魔导师使你获得${$s1}.1%急速，持续$1268917d。', ''),
                    (912001, '英文技能', 'A real English tooltip.', ''),
                    (912002, '缺资料技能', '$spelldesc912003', ''),
                    (53600, '正义盾击', '盾击目标，造成$s1点神圣伤害。', ''),
                    (386652, '正义之怒壁垒', '$@spelldesc386653', '你的下一个正义盾击的伤害提高$w1%，且范围扩大$s3~码。'),
                    (386653, '正义之怒壁垒', '每击中一个目标，正义盾击的伤害就会提高$386652s1%，'
                     '最多可叠加$386652u次，范围扩大$386652s3码。', ''),
                ])
            scale = (0,) * len(_SCALING) + (1,)
            cache_wago_table(cached, 'SpellEffect', 'enUS',
                ('ID', 'SpellID', 'DifficultyID', 'EffectIndex', 'EffectBasePointsF', 'EffectAuraPeriod',
                 *_SCALING, 'GroupSizeBasePointsCoefficient'), [
                    (1, 49998, 0, 0, 999, 0, 1.761, *scale[1:]), (2, 49998, 0, 1, 20, 0, *scale),
                    (3, 49998, 0, 3, 5, 0, *scale), (4, 377440, 0, 0, 1, 0, *scale),
                    (5, 49998, 16, 0, 5000, 0, *scale),
                    (6, 386652, 0, 0, 10, 0, *scale), (7, 386652, 0, 2, 6, 0, *scale),
                ])
            cache_wago_table(cached, 'SpellDuration', 'enUS',
                ('ID', 'Duration', 'DurationPerLevel', 'DurationPerResource'), [(8, 8000, 0, 0)])
            cache_wago_table(cached, 'SpellMisc', 'enUS', ('ID', 'SpellID', 'DifficultyID', 'DurationIndex'),
                             [(1, 1268917, 0, 8)])
            cache_wago_table(cached, 'SpellAuraOptions', 'enUS', ('ID', 'SpellID', 'DifficultyID', 'CumulativeAura'),
                             [(1, 386652, 0, 5)])
            cache_wago_table(cached, 'TraitDefinition', 'zhCN', ('ID', 'SpellID'), [(1, 386653)])
            cache_wago_table(cached, 'TraitNodeEntry', 'enUS', ('ID', 'TraitDefinitionID'), [(103164, 1)])
            target = root / _ptr_spell_name_index(PTR_BUILD).name
            options = {'branch': 'ptr', 'ptr_tooltip_build': PTR_BUILD, 'wago_cache_root': root, 'stdout': StringIO()}
            with patch.dict(PTR_71269_SPELL_SOURCE, source_sha256=digest), \
                    patch('botend.services.wow_spell_display._ptr_spell_name_index', return_value=target), \
                    patch('botend.services.journal_source.http_session', side_effect=AssertionError('verified cache only')):
                with self.assertNumQueries(0):
                    call_command('sync_central_spell_display', **options)
                    self.assertFalse(target.with_suffix('.tooltips.sqlite3').exists())
                    call_command('sync_central_spell_display', apply=True, **options)

                snapshot, _ = published_snapshot('ptr')

                def create_actor(ordinal, spec, sha):
                    return Storage.create_actor(snapshot=snapshot, ordinal=ordinal, class_name='death_knight',
                        specialization=spec, raw_action_count=4, display_action_count=4,
                        actor_payload={'class': 'death_knight', 'specialization': spec,
                            'ptr_skill_localization': {'game_build': PTR_BUILD, 'source_sha256': sha},
                            'actions': [
                                {'token': token, 'spell_id': sid, 'player_skill': True, **fields,
                                 'product': {'supported': True, 'final_normalized_damage': damage}}
                                for token, sid, damage, fields in [
                                    ('death_strike', 49998, 10, {}), ('english', 912001, 9, {}),
                                    ('missing', 912002, 8, {}),
                                    ('preserved', 49998, 7, {'description_zh': '已有同构建说明。'}),
                                ]],
                            'global_skill_effects': [
                                {'source_spell_ids': [1268917], 'source_kind': 'talent',
                                 'description_zh': '2pelldesc377440'},
                                {'source_spell_ids': [1268917], 'source_type': 'runtime_state',
                                 'display_name': '邪恶光环',
                                 'runtime_conditions': [{'token': 'buff.unholy_aura', 'spell_id': 1268917,
                                                         'scope': 'self', 'name_zh': '邪恶光环'}],
                                 'effect_details': [{'source_spell_id': 1268917, 'base_value': 2,
                                                     'value_kind': 'percentage_points', 'label': '公共急速'}]},
                            ]},
                        unresolved_payload=[{'reason': '原始诊断'}])

                actor = create_actor(1, 'blood', digest)
                other_proof = create_actor(2, 'frost', 'b' * 64)
                snapshot.payload['total_spec_count'] = snapshot.generated_spec_count = 3
                snapshot.save(update_fields=['payload', 'generated_spec_count'])
                frozen = Storage.read_document(actor, 'actor_payload')
                args = {'branch': 'ptr', 'view': 'actor_page', 'snapshot_id': snapshot.pk, 'actor_id': actor.pk}

                def get_page(**extra):
                    response = self.client.get(self.url, {**args, **extra})
                    self.assertEqual(response.status_code, 200, response.content)
                    return response.json()['data']['snapshot']['actors'][0]

                page = get_page()
                action, english, missing, preserved = page['actions']
                self.assertIn('武器造成物理伤害', action['description_zh'])
                self.assertIn('5秒内所受伤害的20%', action['description_zh'])
                for invalid in ('两把', '999', '5000', '1.761', '$'):
                    self.assertNotIn(invalid, action['description_zh'])
                self.assertEqual(action['product'], frozen['actions'][0]['product'])
                self.assertEqual(english['description'], 'A real English tooltip.')
                self.assertNotIn('description_zh', missing)
                self.assertEqual(preserved['description_zh'], '已有同构建说明。')
                self.assertIn('获得1%急速，持续8秒', page['global_skill_effects'][0]['description_zh'])
                aura = page['global_skill_effects'][1]
                self.assertIn('急速提高一定比例', aura['description_zh'])
                self.assertEqual(aura['runtime_conditions'][0]['description_zh'], aura['description_zh'])
                self.assertEqual(aura['effect_details'], frozen['global_skill_effects'][1]['effect_details'])
                self.assertNotIn('description_zh', get_page(actor_id=other_proof.pk)['actions'][0])
                self.assertEqual(Storage.read_document(actor, 'actor_payload'), frozen)

                candidate, _ = published_snapshot('ptr', revision='b' * 40)
                correct_proof = {'game_build': PTR_BUILD, 'source_sha256': digest}
                candidate.schema_revision = Snapshots.PTR_DATASET_SCHEMA_REVISION
                candidate.payload.update(ptr_skill_localization=correct_proof, total_spec_count=2)
                candidate.generated_spec_count = 2
                candidate.save(update_fields=['payload', 'schema_revision', 'generated_spec_count'])
                state = {'spell_id': 386652, 'token': 'buff.bulwark_of_righteous_fury', 'name_zh': '正义之怒壁垒'}
                variant = {'runtime_conditions': [state], 'talent_id': 27, 'trait_entry_id': 103164}
                action = {'token': 'shield_of_the_righteous', 'spell_id': 53600, 'player_skill': True,
                          'variant': variant, 'product': {'supported': True, 'final_normalized_damage': 50}}
                size = 1491
                paladin = Storage.create_actor(snapshot=candidate, ordinal=1, class_name='paladin',
                    specialization='retribution', raw_action_count=size, display_action_count=size,
                    actor_payload={'class': 'paladin', 'specialization': 'retribution',
                        'ptr_skill_localization': correct_proof, 'actions': [action] * size,
                        'global_skill_effects': [{'source_spell_ids': [386652], 'runtime_conditions': [state]}]},
                    unresolved_payload=[])
                params = {**args, 'snapshot_id': candidate.pk, 'actor_id': paladin.pk, 'limit': 100}
                response = self.client.get(self.url, params)
                self.assertEqual(response.status_code, 200, response.content)
                result = response.json()['data']['snapshot']
                self.assertEqual(result['actor_page']['counts']['matched'], size)
                returned = result['actors'][0]
                expected = '最多可叠加5次，范围扩大6码。'
                self.assertIn(expected, returned['actions'][0]['variant']['runtime_conditions'][0]['description_zh'])
                self.assertIn(expected, returned['global_skill_effects'][0]['runtime_conditions'][0]['description_zh'])
                self.assertIn(expected, result['actor_page']['facets']['buffs'][0]['description'])
                self.assertIn(expected, result['actor_page']['facets']['talents'][0]['description'])
                self.assertEqual(Storage.read_document(paladin, 'actor_payload')['actions'][0], action)
                follow = self.client.get(self.url, {**params, 'cursor': result['actor_page']['page']['next_cursor']})
                self.assertEqual(follow.status_code, 200, follow.content)
                self.assertLess(len(response.content), 512 * 1024)

    def test_reviewed_ptr_titles_match_card_and_trait_identities(self):
        snapshot, _ = published_snapshot('ptr')
        snapshot.schema_revision = Snapshots.PTR_DATASET_SCHEMA_REVISION
        snapshot.payload['ptr_skill_localization'] = PTR_71269_SPELL_SOURCE
        cases = [
            ('shaman', 'enhancement', 114051, 'Ascendance', '升腾', 'wago_zhCN'),
            ('rogue', 'assassination', 1250036, 'Inspiring Strike', '鼓舞打击', 'wago_zhCN'),
            ('monk', 'brewmaster', 346104, 'Windwalker Monk Two-Hand Adjustment', '踏风武僧双手武器调整', 'project_translation'),
            ('monk', 'windwalker', 346104, 'Windwalker Monk Two-Hand Adjustment', '踏风武僧双手武器调整', 'project_translation'),
        ]
        snapshot.payload['total_spec_count'] = snapshot.generated_spec_count = len(cases) + 2
        snapshot.save(update_fields=['payload', 'generated_spec_count', 'schema_revision'])

        def create_actor(ordinal, klass, spec, actions, effects):
            return Storage.create_actor(snapshot=snapshot, ordinal=ordinal, class_name=klass, specialization=spec,
                raw_action_count=len(actions), display_action_count=len(actions), actor_payload={
                    'class': klass, 'specialization': spec, 'actions': actions, 'global_skill_effects': effects,
                    'ptr_skill_localization': PTR_71269_SPELL_SOURCE,
                }, unresolved_payload=[])

        def page(actor, **extra):
            response = self.client.get(self.url, {'branch': 'ptr', 'view': 'actor_page', 'snapshot_id': snapshot.pk,
                                                'actor_id': actor.pk, **extra})
            self.assertEqual(response.status_code, 200, response.content)
            return response.json()['data']['snapshot']

        # 标题本身的核证无需重生成。此处不读取开发工作树外部的真实缓存。
        from botend.services.wow_spell_display import _ptr_spell_name_index

        with tempfile.TemporaryDirectory() as tmp, patch(
                'botend.services.wow_spell_display._ptr_spell_name_index',
                return_value=Path(tmp) / _ptr_spell_name_index(PTR_BUILD).name):
            action = {'token': 'rake', 'spell_id': 1822, 'player_skill': True,
                      'product': {'supported': True, 'final_normalized_damage': 12},
                      'variant': {'talent_name': 'Infected Wound', 'trait_entry_id': 103164, 'talent_id': 901,
                                  'runtime_condition': '点出Infected Wound天赋',
                                  'runtime_conditions': [{'spell_id': 103164, 'name_zh': '醉鬼'}]}}
            periodic = {**action, 'token': 'rake_bleed', 'spell_id': 155722}
            actor = create_actor(5, 'druid', 'feral', [action, periodic], [])
            cards = []
            for ordinal, (klass, spec, sid, original, title, source) in enumerate(cases, start=1):
                effects = [{'display_name': original, 'source_spell_ids': [sid], 'source_name': original,
                            'effect_details': [{'base_value': 2.5}]},
                           {'display_name': original, 'source_spell_ids': [92131]}]
                if sid == 1250036:
                    del effects[0]['source_spell_ids']
                    state = {'spell_id': sid, 'token': 'buff.inspiring_strike', 'scope': 'self'}
                    effects[0].update(source_type='talent', talent_id=92131, talent_name=original,
                                      runtime_conditions=[state])
                    effects[1].update(source_type='talent', talent_id=92131, talent_name=original,
                                      runtime_conditions=[{**state, 'scope': 'target'}])
                if spec in ('windwalker', 'brewmaster'):
                    effects.append({'effect_id': 'mastery_aura:115636:269', 'source_spell_ids': [115636],
                        'source_class': 'monk', 'specializations': ['windwalker'],
                        'scope_evidence': 'reviewed_dbc_native_effect_scope',
                        'effect_details': [{'source_spell_id': 115636, 'effect_index': 1, 'value_kind': 'mastery',
                            'evidence': 'dbc_native',
                            'coefficient': 0.0232875, 'normalized_mastery_percent': 50,
                            'runtime_condition': '须精通效果有效、动作启用 ww_mastery 且 combo_strikes 增益有效；'
                            '首次或更换可连击动作触发，重复可连击动作结束连击'}]})
                cards.append((create_actor(ordinal, klass, spec, [], effects), effects, original, title, source))
            for card_actor, effects, original, title, source in cards:
                with self.subTest(specialization=card_actor.specialization):
                    card, unrelated, *remaining = page(card_actor)['actors'][0]['global_skill_effects']
                    self.assertEqual(card['display_name'], title)
                    self.assertEqual(card['display_name_evidence']['source'], source)
                    self.assertEqual(card['source_name'], original)
                    self.assertEqual(card['effect_details'], effects[0]['effect_details'])
                    self.assertEqual(unrelated['display_name'], original)
                    if card_actor.specialization == 'assassination':
                        self.assertEqual(card['talent_name_zh'], '鼓舞打击')
                    if remaining:
                        detail, = remaining[0]['effect_details']
                        if card_actor.specialization == 'windwalker':
                            self.assertIn('「连击」增益', detail.pop('runtime_condition_display'))
                            self.assertEqual(detail.pop('runtime_condition_display_source'), 'simc_reviewed_condition')
                        self.assertEqual(detail, effects[2]['effect_details'][0])
            result = page(actor, q='感染伤口')
            matched = result['actors'][0]['actions']
            self.assertEqual({row['spell_id'] for row in matched}, {1822, 155722})
            facet, = result['actor_page']['facets']['talents']
            self.assertEqual(facet['label'], '感染伤口')
            for row in matched:
                self.assertEqual(row['variant']['runtime_condition_display'], '点出感染伤口天赋')
                self.assertEqual(row['variant']['runtime_conditions'][0]['name_zh'], '醉鬼')
                self.assertEqual(row['product']['final_normalized_damage'], 12)
            self.assertEqual(page(actor, q='感染伤口', exclude=json.dumps([facet['key']]))['actors'][0]['actions'], [])
            self.assertEqual(Storage.read_document(actor, 'actor_payload')['actions'][0], action)

    def test_same_build_trait_templates_use_native_specialization_in_rows_and_facets(self):
        from botend.services.wow_spell_display import _ptr_spell_name_index

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cached = root / PTR_BUILD / 'zhCN'
        cached.mkdir(parents=True)
        spells = [
            (316916, '顺劈打击', '$?a137006[冷酷严冬期间，冰霜之镰额外造成$s3%的伤害。][]'
             '$?a137008[当你在枯萎凋零中时，心脏打击可击中最多$s1][]'
             '$?a137007[天灾打击和脓疮打击的伤害提高$s4%。][]'
             '$?a137008[名额外的敌人。\n\n离开枯萎凋零后，其增益效果可持续${$s2/1000}秒。][]', ''),
            (441829, '加深伤口', '你每次施放$?a137010[重殴、摧折、裂伤、痛击或横扫]$?a137011[消耗能量的攻击]'
             '都会使你的恐惧创痕的持续时间延长$?a137010[${$s1/1000}.1][${$s2/1000}.1]秒，至多$s3秒。', ''),
            (900001, '带未确认状态的天赋', '$?(a137008&!a900002)[只在状态未激活时成立][]', ''),
            *[(sid, '专精光环', '', '') for sid in (137006, 137007, 137008, 137010, 137011, 137013)],
        ]
        digest = cache_wago_table(cached, 'Spell', 'zhCN', ('ID', 'Name_lang', 'Description_lang', 'AuraDescription_lang'), spells)
        scale = (0,) * len(_SCALING) + (1,)
        cache_wago_table(cached, 'SpellEffect', 'enUS',
                         ('ID', 'SpellID', 'DifficultyID', 'EffectIndex', 'EffectBasePointsF', 'EffectAuraPeriod',
                          *_SCALING, 'GroupSizeBasePointsCoefficient'),
                         [(sid * 10 + idx, sid, 0, idx, value, 0, *scale)
                          for sid, values in ((316916, (3, 4000, 20, 10)), (441829, (600, 600, 8)))
                          for idx, value in enumerate(values)])
        cache_wago_table(cached, 'SpellDuration', 'enUS',
                         ('ID', 'Duration', 'DurationPerLevel', 'DurationPerResource'), [(1, 1000, 0, 0)])
        cache_wago_table(cached, 'SpellMisc', 'enUS', ('ID', 'SpellID', 'DifficultyID', 'DurationIndex'), [(1, 1, 0, 1)])
        cache_wago_table(cached, 'SpellAuraOptions', 'enUS', ('ID', 'SpellID', 'DifficultyID', 'CumulativeAura'), [(1, 1, 0, 1)])
        cache_wago_table(cached, 'TraitDefinition', 'zhCN', ('ID', 'SpellID'), [(101204, 316916), (122228, 441829), (1, 900001)])
        cache_wago_table(cached, 'TraitNodeEntry', 'enUS', ('ID', 'TraitDefinitionID'), [(96202, 101204), (117216, 122228), (12345, 1)])
        target = root / _ptr_spell_name_index(PTR_BUILD).name
        index_path = patch('botend.services.wow_spell_display._ptr_spell_name_index', return_value=target)
        index_path.start()
        self.addCleanup(index_path.stop)
        with patch('botend.services.journal_source.http_session', side_effect=AssertionError('verified cache only')):
            call_command('sync_central_spell_display', branch='ptr', ptr_tooltip_build=PTR_BUILD, wago_cache_root=root,
                         apply=True, stdout=StringIO())

        proof = {'game_build': PTR_BUILD, 'source_sha256': digest}
        from botend.services.simc_ptr_spell_tooltips import open_ptr_spell_tooltips

        with open_ptr_spell_tooltips(proof) as reader:
            self.assertTrue(reader.specialization_tooltips)
            self.assertEqual(reader.specialization_text(441829, 102), '')
        snapshot, _ = published_snapshot('ptr')
        snapshot.schema_revision = Snapshots.PTR_DATASET_SCHEMA_REVISION
        snapshot.payload.update(ptr_skill_localization=proof, total_spec_count=7)
        snapshot.generated_spec_count = 7
        snapshot.save(update_fields=['payload', 'generated_spec_count', 'schema_revision'])
        broken = ('冷酷严冬期间，冰霜之镰额外造成20%的伤害。'
                  '当你在枯萎凋零中时，心脏打击可击中最多3天灾打击和脓疮打击的伤害提高10%。名额外的敌人。')
        variant = {'talent_id': 87348, 'trait_entry_id': 96202, 'talent_name_zh': '顺劈打击',
                   'talent_description_zh': broken}
        action = {'spell_id': 206930, 'token': 'heart_strike', 'player_skill': True,
                  'product': {'supported': True, 'final_normalized_damage': 20.5}, 'variant': variant}
        cases = {
            'blood': '当你在枯萎凋零中时，心脏打击可击中最多3名额外的敌人。 离开枯萎凋零后，其增益效果可持续4秒。',
            'frost': '冷酷严冬期间，冰霜之镰额外造成20%的伤害。',
            'unholy': '天灾打击和脓疮打击的伤害提高10%。',
            'unknown': '',
            'guardian': '你每次施放重殴、摧折、裂伤、痛击或横扫都会使你的恐惧创痕的持续时间延长0.6秒，至多8秒。',
            'feral': '你每次施放消耗能量的攻击都会使你的恐惧创痕的持续时间延长0.6秒，至多8秒。',
        }
        druid_action = {**action, 'spell_id': 155722, 'token': 'rake_bleed',
                        'variant': {**variant, 'trait_entry_id': 117216, 'talent_name_zh': '加深伤口'}}
        preserved = {**action, 'variant': {**variant, 'talent_id': 92345, 'trait_entry_id': 12345,
                                           'talent_description_zh': '已有正确的上下文说明。'}}
        rows = {}
        for ordinal, spec in enumerate(cases, start=1):
            druid = spec in ('feral', 'guardian')
            klass = 'druid' if druid else 'death_knight'
            actions = [action, preserved] if spec == 'blood' else [druid_action if druid else action]
            rows[spec] = Storage.create_actor(snapshot=snapshot, ordinal=ordinal, class_name=klass,
                specialization=spec, raw_action_count=len(actions), display_action_count=len(actions),
                actor_payload={'class': klass, 'specialization': spec, 'actions': actions,
                               'ptr_skill_localization': proof}, unresolved_payload=[])

        def check_page(spec, expected):
            response = self.client.get(self.url, {'branch': 'ptr', 'view': 'actor_page',
                                                 'snapshot_id': snapshot.pk, 'actor_id': rows[spec].pk})
            self.assertEqual(response.status_code, 200, response.content)
            page = response.json()['data']['snapshot']
            rows_by_talent = {item['variant']['talent_id']: item for item in page['actors'][0]['actions']}
            facet = next(item for item in page['actor_page']['facets']['talents'] if item['key'] == 'talent:87348')
            self.assertEqual(rows_by_talent[87348]['variant'].get('talent_description_zh', ''), expected)
            self.assertEqual(facet['description'], expected)
            self.assertEqual(rows_by_talent[87348]['product'], action['product'])
            frozen = druid_action if spec in ('guardian', 'feral') else action
            self.assertEqual(Storage.read_document(rows[spec], 'actor_payload')['actions'][0], frozen)
            if spec == 'blood':
                self.assertEqual(rows_by_talent[92345]['variant']['talent_description_zh'], '已有正确的上下文说明。')

        legacy = root / 'legacy.sqlite3'
        with closing(sqlite3.connect(target.with_suffix('.tooltips.sqlite3'))) as prepared, \
                closing(sqlite3.connect(legacy.with_suffix('.tooltips.sqlite3'))) as legacy_db:
            prepared.backup(legacy_db)
            legacy_db.execute('DROP TABLE specialization_tooltip')
            legacy_db.commit()

        with patch.dict(PTR_71269_SPELL_SOURCE, proof):
            with patch('botend.services.simc_skill_descriptions._restore_legacy_cleaving_strikes',
                       side_effect=AssertionError('带附表时须走共用解析')):
                for spec, expected in cases.items():
                    with self.subTest(spec=spec, scoped=True):
                        check_page(spec, expected)
            with patch('botend.services.wow_spell_display._ptr_spell_name_index', return_value=legacy):
                with open_ptr_spell_tooltips(proof) as reader:
                    self.assertFalse(reader.specialization_tooltips)
                    self.assertEqual(reader.spell(316916)[2], 'missing')
                for spec in ('blood', 'unholy'):
                    with self.subTest(spec=spec, scoped=False):
                        check_page(spec, cases[spec])

    def test_blood_reference_build_names_are_frozen_through_generation_and_paging(self):
        previous, _ = published_snapshot('ptr')
        retail, _ = published_snapshot('retail', build=LIVE_BUILD)
        SimcBackendBinary.objects.update_or_create(identifier='production', defaults={
            'current_version': REVISION, 'game_build': LIVE_BUILD, 'is_active': True, 'simc_path': __file__,
        })
        for branch, build, name in [('wow', LIVE_BUILD, '正式服专用名'),
                                    ('wowxptr', '12.2.0.71330', '另一构建名称'),
                                    ('wowxptr', PTR_BUILD, '旧中央昵称')]:
            WowSpellSnapshot.objects.create(branch=branch, snapshot_build=build, locale='zhCN',
                spell_id=195292 if build != '12.2.0.71330' else 991, name_zh=name)
        WowSpellSnapshot.objects.create(branch='wowxptr', snapshot_build=PTR_BUILD, locale='zhCN',
            spell_id=999, name='Exporter Internal', description='Raw technical description.')
        names = {195292: '死神的抚摩', 55078: '血之疫病', 49998: '灵界打击', 206930: '心脏打击',
                 273947: '鲜血禁闭', 1264568: '午夜舞步', 391481: '凝血', 115175: '抚慰之雾',
                 999: 'Exporter Internal'}
        blood = {'class': 'death_knight', 'specialization': 'blood',
                 'hero_talent_trees': [{'id': 31, 'name_zh': '萨莱因'}], 'actions': [],
                 'reviewed_global_effects': [],
                 'specialization_passive_diagnostics': {'evidence': '证' * Storage.PART_CHARACTERS},
                 'global_skill_effects': [{'source_spell_ids': [391481], 'source_token': 'buff.coagulopathy'}]}

        def action(token, sid, damage, **fields):
            return {'token': token, 'spell_id': sid, 'name': token, 'player_skill': True,
                    'product': {'supported': True, 'final_normalized_damage': damage}, **fields}

        blood['actions'] = [
            action('deaths_caress', 195292, 6),
            action('blood_plague', 55078, 5, parent_token='deaths_caress', reporting_root_token='deaths_caress',
                   reporting_root_spell_id=195292, reporting_root_component=True),
            action('death_strike', 49998, 4, variant={'talent_name': 'Hemostasis', 'trait_entry_id': 10,
                   'talent_id': 77, 'talent_name_zh': 'Hemostasis天赋', 'runtime_condition': '点出Hemostasis天赋，且血量低于35%',
                   'runtime_conditions': [{'token': 'buff.hemostasis', 'spell_id': 273947, 'scope': 'self', 'stacks': 2}]}),
            action('heart_strike', 206930, 3, variant={'runtime_conditions': [
                {'token': 'buff.dance_of_midnight_1', 'spell_id': 1264568, 'scope': 'self', 'stacks': 1}]}),
            action('exporter_internal', 999, 2, display_name='exporter_internal效果'),
            action('other_build_only', 991, 1),
            action('verified_existing', 992, 0.5, display_name='已审显示名'),
        ]
        blood['actions'][2]['product']['formula_components'] = [{'runtime_factor_sources': [
            {'source_spell_id': 273947, 'source_name': 'Hemostasis', 'factor': 1.22}]}]
        native = {10: {'spell_id': 273947, 'class_id': 6, 'spec_ids': [250], 'subtree_id': 0}}
        from botend.services.wow_spell_display import _ptr_spell_name_index

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cached = root / PTR_BUILD / 'zhCN'
            cached.mkdir(parents=True)
            csv = cached / 'Spell.csv'
            text = 'ID,Name_lang\n' + ''.join(f'{i},{name}\n' for i, name in names.items())
            csv.write_bytes(text.encode())
            digest = hashlib.sha256(csv.read_bytes()).hexdigest()
            manifest = {'identity': {'branch': 'ptr', 'build': PTR_BUILD, 'table': 'Spell', 'locale': 'zhCN'},
                        'sha256': digest, 'url': f'https://wago.tools/db2/Spell/csv?build={PTR_BUILD}&locale=zhCN',
                        'rows': len(names), 'headers': ['ID', 'Name_lang']}
            csv.with_suffix('.csv.manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            stale = root / 'stale-talent-source'
            stale.mkdir()
            (stale / 'manifest.json').write_text(json.dumps({'Spell': {'identity': {
                'build': '12.1.5.70077', 'branch': 'ptr'}}}), encoding='utf-8')
            WowTalentVersion.objects.update_or_create(key='ptr', defaults={
                'branch': 'ptr', 'current_build': PTR_BUILD, 'is_active': True, 'source_dir': str(stale),
            })
            target = root / _ptr_spell_name_index(PTR_BUILD).name
            with patch('botend.services.wow_spell_display._ptr_spell_name_index', return_value=target), \
                    patch('botend.services.journal_source.http_session', side_effect=AssertionError('verified cache only')), \
                    patch.object(Snapshots, '_resolve_binary_path', return_value=__file__), \
                    patch(f'{SKILL_SERVICE}._probe_ptr_game_build', return_value=PTR_BUILD):
                options = {'branch': 'ptr', 'ptr_name_build': PTR_BUILD, 'wago_cache_root': root, 'stdout': StringIO()}
                call_command('sync_central_spell_display', **options)
                self.assertFalse(target.exists())
                with self.assertRaisesMessage(ValueError, '尚未准备 PTR'):
                    ptr_spell_name_source(PTR_BUILD)
                with self.assertNumQueries(0):
                    call_command('sync_central_spell_display', apply=True, **options)
                proof = ptr_spell_name_source(PTR_BUILD)
                self.assertEqual(proof['source_sha256'], digest)
                with self.assertRaisesMessage(ValueError, '缺少同构建来源凭据'):
                    ptr_spell_name_source('12.2.0.71330')
                self.assertEqual(SpellDisplayReader('retail').get(195292)['name_zh'], '正式服专用名')
                self.assertEqual(SpellDisplayReader('ptr', game_build=PTR_BUILD).get(115175)['name_zh'], '抚慰之雾')
                service = Snapshots.create_for_current_backend(data_branch='ptr')
                self.assertEqual(service.snapshot.schema_revision, Snapshots.PTR_DATASET_SCHEMA_REVISION)
                self.assertEqual(Snapshots.latest_display_snapshot(data_branch='ptr'), previous)

                identity = service.snapshot.payload['identity']

                def generate_actor(profile):
                    localized = localize_skill_damage_payload({'identity': identity,
                        'actors': [blood]}, native_talents=native)['actors'][0]
                    return localized, [], len(localized['actions'])

                profile = SimcProfile(class_name='death_knight', spec='death_knight_blood', use_ptr=True)
                with patch.object(service, '_profiles', return_value=[profile]), \
                        patch.object(service, '_generate_profile_product_actor', return_value=({}, [], 0)):
                    with self.assertRaisesMessage(ValueError, '不同的 PTR 中文名称来源'):
                        service.generate(materialize_result=False)
                self.assertEqual(Snapshots.latest_display_snapshot(data_branch='ptr'), previous)
                service = Snapshots.create_for_current_backend(data_branch='ptr')
                with patch.object(service, '_profiles', return_value=[profile]), \
                        patch.object(service, '_generate_profile_product_actor', side_effect=generate_actor):
                    service.generate(materialize_result=False)

        published = Snapshots.latest_display_snapshot(data_branch='ptr')
        self.assertEqual(published.pk, service.snapshot.pk)
        self.assertEqual(Snapshots.latest_display_snapshot(data_branch='retail'), retail)
        self.assertEqual(published.payload['ptr_skill_localization'], proof)
        row = published.actor_rows.get()
        self.assertIn('actor_payload', row.payload_storage['documents'])
        args = {'branch': 'ptr', 'view': 'actor_page', 'snapshot_id': published.pk, 'actor_id': row.pk, 'limit': 2}
        with patch('botend.services.simc_skill_actor_page._QueryPresentation', side_effect=AssertionError('stored text')):
            def page(**extra):
                response = self.client.get(self.url, {**args, **extra})
                self.assertEqual(response.status_code, 200, response.content)
                return response.json()['data']['snapshot']

            first = page()
            self.assertEqual([a['display_name'] for a in first['actors'][0]['actions']], ['死神的抚摩', '血之疫病'])
            self.assertIn('死神的抚摩', first['actors'][0]['actions'][1]['source_context']['display_label'])
            second = page(cursor=first['actor_page']['page']['next_cursor'])
            self.assertEqual([a['display_name'] for a in second['actors'][0]['actions']], ['灵界打击', '心脏打击'])
            self.assertEqual(second['actors'][0]['global_skill_effects'][0]['display_name'], '凝血')
            query = page(q='鲜血禁闭')
            strike, = query['actors'][0]['actions']
            self.assertEqual(strike['variant']['runtime_condition'], '点出Hemostasis天赋，且血量低于35%')
            self.assertEqual(strike['variant']['runtime_condition_display'], '点出鲜血禁闭天赋，且血量低于35%')
            self.assertEqual(strike['variant']['runtime_conditions'][0]['name_zh'], '鲜血禁闭')
            factor, = strike['product']['formula_components'][0]['runtime_factor_sources']
            self.assertEqual((factor['display_name'], factor['source_name'], factor['factor']), ('鲜血禁闭', 'Hemostasis', 1.22))
            buff = next(item for item in query['actor_page']['facets']['buffs'] if '鲜血禁闭' in item['label'])
            excluded = page(q='鲜血禁闭', exclude=json.dumps([buff['key']]))
            self.assertEqual(excluded['actors'][0]['actions'], [])
            self.assertEqual(page(q='午夜舞步')['actors'][0]['actions'][0]['token'], 'heart_strike')
            tail = page(cursor=second['actor_page']['page']['next_cursor'], limit=2)
            self.assertEqual([a['display_name'] for a in tail['actors'][0]['actions']], ['exporter_internal', 'other_build_only'])
            self.assertEqual(tail['actors'][0]['actions'][0]['description'], 'Raw technical description.')
            self.assertFalse(tail['actors'][0]['actions'][0].get('description_zh'))
            self.assertEqual(page(q='已审显示名')['actors'][0]['actions'][0]['name'], 'verified_existing')

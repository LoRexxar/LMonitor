"""The ranking HTTP read model never resolves simulation inputs."""
from contextlib import ExitStack
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from botend.models import SimcReferenceRankingEntry, SimcReferenceSimulationConfig
from botend.services.simc_reference_rankings import current_rankings, ranking_entry
from botend.tests import test_simc_reference_rankings as ranking_tests


class ReferenceRankingReadTests(TestCase):
    setUp = ranking_tests.ReferenceRankingTests.setUp
    result = ranking_tests.ReferenceRankingTests.result
    alternate_talent = ranking_tests.ReferenceRankingTests.alternate_talent

    def test_published_versions_do_not_join_mutable_maintenance_fields(self):
        from botend.services.simc_reference_rankings import _read_queryset

        # 避免强绑运行环境和元数据槽位，也不再跨排序规则比较版本字符串。
        with patch.object(connection, 'vendor', 'mysql'):
            sql, _ = _read_queryset().values('result__selection').query.sql_with_params()
        for field in ('current_version', 'scene_digest', 'wow_talent_version'):
            self.assertNotIn(field, sql)
        self.assertIn('lease_agent_id', sql)
        self.assertIn('recommended_agent_id', sql)

    def test_reference_reuses_indexed_talent_title_without_guide_projection(self):
        self.result(200)
        SimcReferenceRankingEntry.objects.update(talent_display_name='已维护的天赋标题')
        self.client.force_login(self.user)
        with patch('botend.services.simc_reference.apply_talent_display_names') as project:
            response = self.client.get('/portal/simc-reference/',
                {'spec': 'warrior_fury'}, HTTP_X_SIMC_REFERENCE='workspace')
        self.assertEqual(response.status_code, 200)
        self.assertIn('已维护的天赋标题', response.json()['html'])
        project.assert_called_once_with([])

    def test_configuration_results_share_index_and_never_scan_history_or_rebuild_inputs(self):
        from botend.services import simc_reference_simulations as source
        single, aoe = self.result(200), self.result(600, 5)
        self.result(300, talent=self.alternate_talent())
        with ExitStack() as stack:
            for target in ('snapshot', 'matching_simulations', 'tasks._build_profile_payload'):
                stack.enter_context(patch('botend.services.simc_reference_simulations.' + target,
                    side_effect=AssertionError('配置页读取不得重建输入或扫描历史')))
            with CaptureQueriesContext(connection) as queries:
                results = source.public_results('warrior_fury', self.profile, self.talent, self.apl)
        self.assertEqual([row['signature'] for row in results], [single.signature, aoe.signature])
        self.assertEqual([row['dps'] for row in results], [200, 600])
        self.assertIsNone(results[0]['ranking']['overall_rank'])
        self.assertEqual(results[0]['ranking']['spec_rank'], 2)
        self.assertEqual(results[1]['ranking']['overall_rank'], 1)
        self.assertEqual(len(queries), 3)
        for query in queries:
            self.assertNotIn('JSON_EXTRACT', query['sql'])
            self.assertNotIn('"snapshot"', query['sql'])
            self.assertFalse(query['sql'].lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE')))
        SimcReferenceRankingEntry.objects.filter(result=single).update(is_current=False)
        self.assertEqual([row['signature'] for row in source.public_results(
            'warrior_fury', self.profile, self.talent, self.apl)], [aoe.signature])

    def test_admin_queries_do_not_grow_with_combinations_or_parse_titles(self):
        """冷读和重复读均不得逐行查询天赋字段或解析攻略。"""
        from botend.services.simc_reference_rankings import admin_ranking_page_context
        anchor = self.result(100)
        with CaptureQueriesContext(connection) as single:
            admin_ranking_page_context(self.config.settings_id)
        # 仅构造读取端投影夹具，覆盖线上实测的 415 行规模，不执行模拟。
        from botend.models import SimcTalentString, SimcReferenceSimulation
        talents = SimcTalentString.objects.bulk_create([
            SimcTalentString(name=f'规模测试天赋 {number}', spec=self.talent.spec,
                            talent=self.talent.talent, hero_talent_names=['Slayer'], is_system=True, default_apl=self.apl)
            for number in range(414)
        ])
        self.publication.talents.add(*talents)
        entry = SimcReferenceRankingEntry.objects.get(result=anchor)
        results = SimcReferenceSimulation.objects.bulk_create([
            SimcReferenceSimulation(config=self.config, scenario_id=entry.scenario_id,
                profile=self.profile, talent=talent, apl=self.apl, requested_by_id=self.user.pk,
                status='completed', dps=200 + number, snapshot={}, signature=f'{number + 1:064x}')
            for number, talent in enumerate(talents)
        ])
        SimcReferenceRankingEntry.objects.bulk_create([
            SimcReferenceRankingEntry(config=self.config, scenario_id=entry.scenario_id,
                profile=self.profile, talent=talent, apl=self.apl, result=result,
                class_key=entry.class_key, spec_key=entry.spec_key,
                comparison_key=entry.comparison_key, input_signature=result.signature,
                talent_display_name=talent.name)
            for talent, result in zip(talents, results)
        ])
        SimcReferenceRankingEntry.objects.filter(pk=entry.pk).update(is_current=True)
        self.client.force_login(self.user)
        with patch('botend.services.simc_talent_titles.apply_talent_display_names',
                   side_effect=AssertionError('榜单读取不得解析天赋标题')):
            with CaptureQueriesContext(connection) as many:
                board = admin_ranking_page_context(self.config.settings_id)
            self.assertEqual(len(board['entries']), 1)
            self.assertEqual(board['entries'][0]['dps'], 613)
            self.assertEqual(len(many), len(single))
            self.assertLessEqual(len(many), 3)
            from time import perf_counter
            for attempt in range(2):
                start = perf_counter()
                with CaptureQueriesContext(connection) as http:
                    response = self.client.get(reverse('simc_reference_rankings_entry'))
                print(f'本地榜单规模核验：415 行，第 {attempt + 1} 次请求，{len(http)} 次查询，{perf_counter() - start:.3f} 秒')
                self.assertEqual(response.status_code, 200)
                self.assertLessEqual(len(http), 12)
                selected = ' '.join(q['sql'].split(' FROM ')[0] for q in http)
                for forbidden in ('"snapshot"', '"source_markdown"', '"content_markdown"', '"talent"'):
                    self.assertNotIn(forbidden, selected)

    def test_unfilled_title_uses_stored_name_without_lazy_rebuild(self):
        from botend.services.simc_reference_rankings import admin_ranking_page_context
        self.result(100)
        SimcReferenceRankingEntry.objects.update(talent_display_name='')
        with patch('botend.services.simc_talent_titles.apply_talent_display_names',
                   side_effect=AssertionError('不得在访问时回填')):
            board = admin_ranking_page_context(self.config.settings_id)
        self.assertEqual(board['entries'][0]['talent'], self.talent.name)
        self.assertEqual(SimcReferenceRankingEntry.objects.get().talent_display_name, '')

    def test_index_only_http_reads_and_payload_projection(self):
        anchor = self.result(100)
        for number in range(8):
            self.result(200 + number, talent=self.alternate_talent())
        self.result(500, 5)
        config = SimcReferenceSimulationConfig.objects.select_related('settings__template').get(pk=self.config.pk)
        self.client.force_login(self.user)
        with ExitStack() as stack:
            for target in (
                'botend.services.simc_reference_simulations.snapshot',
                'botend.services.simc_reference_rankings.snapshot',
                'botend.services.simc_reference_simulations.validate_config',
                'botend.services.simc_player_config.parse_manual_player_config',
                'botend.services.simc_player_config.load_item_tooltip_metadata',
            ):
                stack.enter_context(patch(target, create=True, side_effect=AssertionError('heavy ranking GET: ' + target)))
            with CaptureQueriesContext(connection) as queries:
                rankings = current_rankings(config)
            self.assertLessEqual(len(queries), 3)
            self.assertEqual(rankings[(anchor.config_id, anchor.signature)]['overall_total'], 1)
            self.assertEqual(rankings[(anchor.config_id, anchor.signature)]['spec_total'], 9)
            with CaptureQueriesContext(connection) as entry_queries:
                entry = ranking_entry(self.config.pk)
            self.assertLessEqual(len(entry_queries), 1)
            self.assertEqual(entry, (self.config.pk, anchor.signature, 'overall'))
            entry_url = reverse('portal_simc_reference_rankings_entry')
            with CaptureQueriesContext(connection) as http_queries:
                response = self.client.get(entry_url, {'config': self.config.pk}, follow=True)
            self.assertLessEqual(len(http_queries), 12)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(response.redirect_chain), 1)
            self.assertEqual(len(response.context['entries']), 1)
            self.assertNotContains(response, 'data-ranking-current')
            self.assertIsNone(response.context['current'])
        selected = ' '.join(query['sql'].split(' FROM ')[0] for query in queries)
        for forbidden in ('"snapshot"', '"player_equipment"', '"content"', '"talent"', '"current_version"'):
            self.assertNotIn(forbidden, selected)

    def test_stored_legacy_signature_remains_the_public_ranking_identity(self):
        from botend.services import simc_reference_simulations as source
        from botend.services.simc_reference_ranking_index import sync_result
        anchor = self.result(100)
        anchor.snapshot['backend'] += ['old-binary-version', 'old-game-build']
        anchor.signature = source.tasks._compute_content_hash(anchor.snapshot)
        anchor.save(update_fields=['signature', 'snapshot'])
        sync_result(anchor.pk)
        stored_signature = anchor.signature
        self.assertIn((anchor.config_id, stored_signature), current_rankings(self.config))
        self.assertEqual(ranking_entry(self.config.pk), (self.config.pk, stored_signature, 'overall'))
        self.client.force_login(self.user)
        url = reverse('portal_simc_reference_rankings', args=[self.config.pk, stored_signature, 'overall'])
        self.assertContains(self.client.get(url, follow=True), 'data-ranking-current', count=1)
        anchor.refresh_from_db()
        self.assertEqual(anchor.signature, stored_signature)
        self.assertEqual(anchor.snapshot['backend'][-2:], ['old-binary-version', 'old-game-build'])

    def test_no_index_is_empty_without_lazy_rebuild(self):
        self.result(100)
        SimcReferenceRankingEntry.objects.all().delete()
        self.client.force_login(self.user)
        with patch('botend.services.simc_reference_ranking_index.sync_result', side_effect=AssertionError('lazy write')):
            self.assertEqual(current_rankings(self.config), {})
            self.assertIsNone(ranking_entry())
            self.assertContains(self.client.get(reverse('portal_simc_reference_rankings_entry')), '暂无可展示的模拟结果')
        self.assertFalse(SimcReferenceRankingEntry.objects.exists())


class SchemeRankingCacheTests(TestCase):
    from .test_reference_schemes import SchemeTests as _fixture
    setUp = _fixture.setUp
    complete = _fixture.complete
    trial = _fixture.trial
    create = _fixture.create

    def test_ranking_scene_cohort_cache_shared_across_highlights_roles_and_worker_recycles(self):
        from tempfile import TemporaryDirectory
        from django.core.cache import cache
        from django.test import override_settings
        from botend.services import simc_reference_rankings as rankings_svc

        from . import legacy_reference
        mocks = legacy_reference.legacy_projection(self)
        anchor = self.other
        self.profile, self.talent, self.apl = anchor.profile, anchor.talent, anchor.apl
        alt_talent = type(self.talent).objects.get(pk=self.talent.pk)
        alt_talent.pk = None
        alt_talent.talent = 'C'+'A'*51+'B'
        alt_talent.save()
        self.config_publication = legacy_reference.index.SimcReferencePublication.objects.get(use_ptr=True)
        self.config_publication.talents.add(alt_talent)
        # 两条普通成绩按同一场景分组，测试不同高亮命中同一场景缓存。
        alt = self.make(alt_talent, anchor.scenario)
        self.complete(alt)
        legacy_reference.index.refresh_configs()
        for mock in mocks:
            mock.stop()
        self.create(anchor)
        entry_url = reverse('portal_simc_reference_rankings_entry')
        scenario_id = alt.scenario_id
        with TemporaryDirectory() as tmpdir, override_settings(BASE_DIR=tmpdir):
            cache.clear()
            with patch.object(rankings_svc, '_scene_rows', wraps=rankings_svc._scene_rows) as scene_rows:
                r1 = self.client.get(
                    entry_url,
                    {'branch': 'ptr', 'scenario': scenario_id, 'spec': self.config.spec_key, 'scope': 'overall',
                     'profile': self.profile.pk, 'talent': self.talent.pk, 'apl': self.apl.pk},
                    HTTP_X_ENABLE_REFERENCE_CACHE='1',
                )
                self.assertEqual(r1.status_code, 200)
                self.assertEqual(scene_rows.call_count, 1)
                # Different highlight & scope & role on same scenario must reuse cached scene snapshot without DB query.
                r2 = self.client.get(
                    entry_url,
                    {'branch': 'ptr', 'scenario': scenario_id, 'spec': self.config.spec_key, 'scope': 'spec',
                     'profile': self.profile.pk, 'talent': alt_talent.pk, 'apl': self.apl.pk, 'role': 'dps'},
                    HTTP_X_ENABLE_REFERENCE_CACHE='1',
                )
                self.assertEqual(r2.status_code, 200)
                self.assertEqual(scene_rows.call_count, 1)
                self.assertContains(r2, 'data-ranking-current', count=1)
                # Wipe LocMemCache (worker recycle) -> L2 disk snapshot still serves without hitting _scene_rows.
                cache.clear()
                r3 = self.client.get(
                    entry_url,
                    {'branch': 'ptr', 'scenario': scenario_id, 'spec': self.config.spec_key, 'scope': 'spec',
                     'profile': self.profile.pk, 'talent': self.talent.pk, 'apl': self.apl.pk},
                    HTTP_X_ENABLE_REFERENCE_CACHE='1',
                )
                self.assertEqual(r3.status_code, 200)
                self.assertEqual(scene_rows.call_count, 1)
                self.assertContains(r3, 'data-ranking-current', count=1)
                self.assertTrue(alt.pk)

    def test_shared_cache_obeys_current_pointer_and_authorization(self):
        from tempfile import TemporaryDirectory
        from django.core.cache import cache
        from django.test import override_settings
        from botend.services import simc_scheme_publication as pub
        from botend.services import simc_reference_rankings as rankings
        from botend.portal.simc_reference import _reference_cache_version

        slot = self.create(self.old).slots.get(scene=self.old.scenario)
        attempt = self.trial(slot)
        query = dict(branch='ptr', scenario=slot.scene_id, spec=self.config.spec_key)
        def board():
            return self.client.get(reverse('portal_simc_reference_rankings_entry'),
                                   dict(query, scope='spec'), HTTP_X_ENABLE_REFERENCE_CACHE='1')

        def workspace():
            return self.client.get(reverse('portal_simc_reference'), dict(query, view='reference-apl'),
                                   HTTP_X_ENABLE_REFERENCE_CACHE='1')

        def check(current, missing):
            for response in (board(), workspace()):
                self.assertContains(response, reverse('portal_simc_reference_report', args=[current]))
                self.assertNotContains(response, reverse('portal_simc_reference_report', args=[missing]))

        with TemporaryDirectory() as root, override_settings(BASE_DIR=root):
            cache.clear()
            check(self.old.pk, attempt.result_id)
            with CaptureQueriesContext(connection) as hit:
                check(self.old.pk, attempt.result_id)
            sql = ' '.join(q['sql'].lower() for q in hit)
            self.assertEqual(sum('simcreferencerankingentry' in q['sql'].lower() for q in hit), 2)
            for table in ('schemetrial', 'schemescene', 'simcreferencesimulation"', 'simulationrun',
                          'simcscenebatch', 'simcreferencepublication_', 'simctask'):
                self.assertNotIn(table, sql)
            before = _reference_cache_version(True)
            pub.decide(slot, self.user, attempt.pk, 'adopt', 0, '采用')
            self.assertNotEqual(_reference_cache_version(True), before)
            check(attempt.result_id, self.old.pk)
            self.assertContains(board(), f'>v{attempt.version.number}</span>')
            self.assertContains(workspace(), attempt.result.apl.name)
            cache.clear()
            check(attempt.result_id, self.old.pk)
            link = reverse('portal_simc_reference_rankings', args=[self.config.pk, self.old.signature, 'spec'])
            self.assertNotIn('scenario=', self.client.get(link, {'branch': 'ptr'}).url)
            slot.refresh_from_db()
            pub.decide(slot, self.user, self.old.scheme_trial.pk, 'rollback', 1, '回退')
            check(self.old.pk, attempt.result_id)
            self.assertIn('scenario=', self.client.get(link, {'branch': 'ptr'}).url)
            pub.index.SimcReferencePublication.objects.filter(use_ptr=True).update(is_published=False)
            self.assertFalse(rankings._read_queryset(use_ptr=True).exists())
            self.assertNotContains(board(), reverse('portal_simc_reference_report', args=[self.old.pk]))
            self.assertNotIn(reverse('portal_simc_reference_report', args=[self.old.pk]).encode(), workspace().content)

    def test_version_reads_only_directory_and_index_and_tracks_unranked_resources(self):
        from django.db import transaction
        from django.test import RequestFactory, override_settings
        from botend.models import SimcReferencePublication
        from botend.portal.simc_reference import _reference_cache_version, _reference_cache_enabled

        self.create(self.old)
        with CaptureQueriesContext(connection) as queries:
            initial = _reference_cache_version(True)
        self.assertEqual(len(queries), 2)
        for query in queries:
            sql = query['sql'].upper()
            self.assertTrue(sql.startswith('SELECT '))
            self.assertEqual(sql.count('SELECT '), 1)
            self.assertLessEqual(sql.count(' JOIN '), 1)
            if ' JOIN ' in sql:
                self.assertIn('SIMCREFERENCESIMULATIONCONFIG', sql)
        publication = SimcReferencePublication.objects.get(use_ptr=True, spec_key=self.config.spec_key)
        other = self.old.talent
        other.pk = None
        other.talent = 'C'+'A'*51+'X'
        other.save()
        publication.talents.add(other)
        added = _reference_cache_version(True)
        self.assertNotEqual(initial, added)
        with transaction.atomic(), override_settings(ALLOWED_HOSTS=['localhost']):
            request = RequestFactory().get('/', HTTP_HOST='localhost')
            self.assertFalse(_reference_cache_enabled(request))
            other.name = '仅改目录名称'
            other.save(update_fields=['name'])
            self.assertNotEqual(added, _reference_cache_version(True))
            transaction.set_rollback(True)
        self.assertEqual(added, _reference_cache_version(True))
        publication.talents.remove(other)
        self.assertNotEqual(added, _reference_cache_version(True))

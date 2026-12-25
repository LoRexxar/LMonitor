"""公开组合的跨职业、专精内排名及条件隔离回归。"""

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.test import TestCase
from django.urls import reverse

from botend.models import SimcApl, SimcProfile, SimcTalentString, SimcReferenceSimulation, SimcReferenceSimulationConfig
from botend.services import simc_reference_simulations as service
from botend.services.simc_reference_management import scheme_results
from botend.services.simc_reference_rankings import current_rankings, leaderboard
from botend.services.simc_reference_ranking_index import sync_result, refresh_configs
from botend.tests.simc_reference_test_fixtures import (
    publish_resources, update_scenario_params,
)
from botend.tests import test_simc_reference_simulations as simulation_tests


class ReferenceRankingTests(TestCase):
    def setUp(self):
        simulation_tests.ReferenceSimulationTests.setUp(self)
        self.talent.hero_talent_names = ['Slayer']
        self.talent.save(update_fields=['hero_talent_names'])

    def result(self, dps, targets=1, *, config=None, profile=None, talent=None, apl=None, status='completed'):
        config = config or self.config
        scene = config.settings.scenarios.get(simulation_params__desired_targets=targets)
        frozen = service.snapshot(config, profile or self.profile, talent or self.talent, apl or self.apl, scene)
        row = SimcReferenceSimulation.objects.create(
            requested_by_id=self.user.pk,
            config=config, scenario=scene, profile=profile or self.profile, talent=talent or self.talent, apl=apl or self.apl,
            signature=service.tasks._compute_content_hash(frozen), snapshot=frozen, dps=dps, status=status,
        )
        # TestCase does not commit writer callbacks; publish the complete fixture.
        refresh_configs([config.pk])
        return row

    def test_personal_talent_ranks_only_while_published(self):
        self.talent.is_system = False
        self.talent.owner_user_id = self.user.pk
        self.talent.save(update_fields=['is_system', 'owner_user_id'])
        row = self.result(100)
        self.assertIsNotNone(self.rank(row))
        self.publication.talents.remove(self.talent)
        self.assertIsNone(self.rank(row))

    def test_bloodlust_only_conditions(self):
        from botend.services.simc_reference_rankings import _scenario_conditions
        params = dict(fight_style='DungeonSlice', raid_buffs=['bloodlust'], use_class_raid_buff=False)
        self.assertEqual(_scenario_conditions(params), '嗜血 / 英勇')
        self.assertEqual(_scenario_conditions(dict(params, use_class_raid_buff=True)), '嗜血 / 英勇及职业默认增益')

    def test_reference_conditions_follow_verified_scene_not_target_count(self):
        scene = self.config.settings.scenarios.get(simulation_params__desired_targets=5)
        scene.simulation_params.update(raid_buffs=['battle_shout'], use_class_raid_buff=False)
        scene.save(update_fields=['simulation_params'])
        self.result(100)
        multi = self.result(250, targets=5)
        response = self.client.get(reverse('portal_simc_reference'), {'spec': self.config.spec_key})
        self.assertContains(response, '无团队增益', count=1)
        self.assertContains(response, '部分团队增益', count=1)
        board = self.client.get(reverse('portal_simc_reference_rankings',
                                        args=[self.config.pk, multi.signature, 'overall']), follow=True)
        self.assertContains(board, '部分团队增益')
        self.assertNotContains(board, 'battle_shout')

    def other_spec(self, spec_key='mage_fire', hero='Sunfury'):
        apl = SimcApl.objects.create(name='法师优先级', spec=spec_key, class_name='mage', is_system=True,
                                     is_selectable=True, content='actions=/fireball', source='user')
        talent = SimcTalentString.objects.create(name='法师天赋', spec=spec_key, talent='demo', hero_talent_names=[hero], is_system=True, default_apl=apl)
        profile = SimcProfile.objects.create(name='法师装备', spec=spec_key, class_name='mage', player_config_mode='manual_equipment')
        config = SimcReferenceSimulationConfig.objects.create(spec_key=spec_key, settings_id=self.config.settings_id)
        publish_resources(spec_key, profiles=[profile], talents=[talent], apls=[apl])
        return dict(config=config, profile=profile, talent=talent, apl=apl)

    def alternate_talent(self):
        talent = SimcTalentString.objects.create(name='另一份天赋', spec='warrior_fury', talent='other', hero_talent_names=['屠戮者'], is_system=True, default_apl=self.apl)
        self.publication.talents.add(talent)
        return talent

    def rank(self, row):
        return current_rankings(self.config).get((row.config_id, row.signature))

    def test_scheme_results_exclude_losing_probes_before_grouping(self):
        official = self.result(100)
        probe_only = self.alternate_talent()

        def record(talent, selection):
            return SimcReferenceSimulation.objects.create(
                config=self.config, scenario=official.scenario, profile=self.profile,
                talent=talent, apl=self.apl, requested_by_id=self.user.pk,
                selection=selection, status='failed', signature=official.signature,
            )

        expected = {self.talent.pk: (True, 1), probe_only.pk: (True, 0)}
        for stage in ('screen', 'final'):
            candidate = SimcTalentString.objects.create(
                name=stage, spec=self.config.spec_key, talent=stage, is_selectable=False)
            for talent in (candidate, self.talent, probe_only):
                record(talent, {'stage': stage, 'winner': False})
        for name, selection in [('普通', None), ('中选', {'winner': True}), ('旧版', {'legacy': True})]:
            historical = SimcTalentString.objects.create(name=name, spec=self.config.spec_key, talent=name)
            record(historical, selection)
            expected[historical.pk] = (False, 1)

        groups = {row['talent_id']: row for row in scheme_results(self.config, 1)}
        self.assertEqual({pk: (row['is_public'], row['record_count']) for pk, row in groups.items()}, expected)
        self.assertEqual(groups[self.talent.pk]['latest_id'], official.pk)
        self.assertIsNone(groups[probe_only.pk]['latest_id'])
        self.assertFalse(any(scene['latest'] for scene in groups[probe_only.pk]['scenes']))

    def test_hero_winners_and_full_spec_ranks_agree_across_pages_and_scenes(self):
        """同树的装备、天赋和 APL 组合只占一席，专精内仍保留所有名次。"""
        from botend.services.simc_reference_rankings import admin_ranking_page_context
        rival = self.alternate_talent()
        second_hero = SimcTalentString.objects.create(
            name='山丘领主天赋', spec='warrior_fury', talent='thane',
            hero_talent_names=['Mountain Thane'], is_system=True, default_apl=self.apl)
        profile = SimcProfile.objects.create(name='另一套装备', spec='warrior_fury',
            class_name='warrior', player_config_mode='manual_equipment')
        apl = SimcApl.objects.create(name='另一套 APL', spec='warrior_fury', class_name='warrior',
            is_system=True, is_selectable=True, content='actions=/bloodthirst', source='simc_upstream')
        self.publication.talents.add(second_hero)
        self.publication.profiles.add(profile)
        self.publication.apls.add(apl)
        other = self.other_spec()
        anchors = {}
        for targets, scores in ((1, (200, 400, 300, 350)), (5, (800, 700, 600, 900))):
            anchors[targets] = self.result(scores[0], targets)
            self.result(scores[1], targets, talent=rival, profile=profile, apl=apl)
            self.result(scores[2], targets, talent=second_hero)
            self.result(scores[3], targets, **other)
        self.client.force_login(self.user)
        for targets, anchor in anchors.items():
            with self.subTest(targets=targets):
                ranks = self.rank(anchor)
                self.assertEqual(ranks, dict(overall_rank=None if targets == 1 else 2,
                    overall_total=3, spec_rank=3 if targets == 1 else 1, spec_total=3))
                overall = leaderboard(self.config, anchor.signature, 'overall')
                spec = leaderboard(self.config, anchor.signature, 'spec')
                self.assertEqual([entry['rank'] for entry in overall['entries']], [1, 2, 3])
                self.assertEqual([entry['rank'] for entry in spec['entries']], [1, 2, 3])
                self.assertEqual(overall['current']['rank'], ranks['overall_rank'])
                self.assertEqual(spec['current']['rank'], ranks['spec_rank'])
                self.assertEqual(len({(entry['spec'], entry['hero']) for entry in overall['entries']}), 3)
                admin = admin_ranking_page_context(self.config.settings_id, anchor.scenario_id)
                self.assertEqual([(r['talent'], r['dps'], r['rank']) for r in admin['entries']],
                                 [(r['talent'], r['dps'], r['rank']) for r in overall['entries']])
                response = self.client.get(reverse('portal_simc_reference_rankings',
                    args=[self.config.pk, anchor.signature, 'overall']), follow=True)
                self.assertEqual(response.context['current_in_ranking'], targets == 5)
                if targets == 1:
                    self.assertContains(response, '当前配置未上榜')
                    self.assertNotContains(response, 'data-ranking-locate')
                    self.assertNotContains(response, 'data-ranking-current')
                else:
                    self.assertContains(response, 'data-ranking-current', count=1)
        results = service.public_results('warrior_fury', self.profile, self.talent, self.apl)
        self.assertEqual([row['ranking'] for row in results], [self.rank(anchors[1]), self.rank(anchors[5])])

    def test_tied_hero_winner_is_stable_after_rerun_and_spec_keeps_ties(self):
        anchor = self.result(200)
        rival = self.result(200, talent=self.alternate_talent())
        other = self.other_spec()
        mage = self.result(200, **other)
        self.assertEqual(self.rank(anchor)['overall_rank'], 1)
        self.assertIsNone(self.rank(rival)['overall_rank'])
        self.assertEqual(self.rank(mage)['overall_rank'], 1)
        self.assertEqual(self.rank(rival)['spec_rank'], 1)
        replacement = self.result(200)
        self.assertEqual(self.rank(replacement)['overall_rank'], 1)
        self.assertIsNone(self.rank(rival)['overall_rank'])
        self.assertEqual(len(leaderboard(self.config, replacement.signature, 'overall')['entries']), 2)

    def test_shared_hero_tree_keeps_a_winner_for_each_specialization(self):
        anchor = self.result(100)
        fire = self.result(200, **self.other_spec(hero='Frostfire'))
        frost = self.result(300, **self.other_spec(spec_key='mage_frost', hero='霜火'))
        self.assertEqual(self.rank(fire)['overall_rank'], 2)
        self.assertEqual(self.rank(frost)['overall_rank'], 1)
        board = leaderboard(self.config, anchor.signature, 'overall')
        self.assertEqual(len(board['entries']), 3)
        self.assertEqual([entry['hero'] for entry in board['entries'][:2]], ['霜火', '霜火'])

    def test_missing_or_ambiguous_hero_stays_in_spec_without_a_false_global_rank(self):
        for heroes in ([], ['未知英雄树'], ['Slayer', 'Mountain Thane']):
            with self.subTest(heroes=heroes):
                self.talent.hero_talent_names = heroes
                self.talent.save(update_fields=['hero_talent_names'])
                anchor = self.result(200)
                self.assertEqual(self.rank(anchor), dict(overall_rank=None, overall_total=0,
                                                       spec_rank=1, spec_total=1))
                self.client.force_login(self.user)
                response = self.client.get(reverse('portal_simc_reference_rankings',
                    args=[self.config.pk, anchor.signature, 'overall']), follow=True)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, '英雄天赋树尚未明确')
                self.assertFalse(response.context['current_in_ranking'])
                self.assertTrue(response.context['empty_ranking'])
                self.assertEqual(leaderboard(self.config, anchor.signature, 'spec')['current']['rank'], 1)

    def test_two_dimensions_and_targets_rank_independently(self):
        row = self.result(200)
        aoe = self.result(600, 5)
        talent = self.alternate_talent()
        self.result(100, talent=talent)
        self.result(800, 5, talent=talent)
        other = self.other_spec()
        self.result(300, **other)
        self.result(400, 5, **other)
        self.assertEqual(self.rank(row), dict(overall_rank=2, overall_total=2, spec_rank=1, spec_total=2))
        self.assertEqual(self.rank(aoe), dict(overall_rank=None, overall_total=2, spec_rank=2, spec_total=2))
        projected = service.public_results('warrior_fury', self.profile, self.talent, self.apl)
        self.assertEqual([r['ranking'] for r in projected], [self.rank(row), self.rank(aoe)])
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertContains(response, '排行榜 <strong>2</strong> / 2')
        self.assertContains(response, '排行榜 <strong>未上榜</strong>')
        self.assertNotContains(response, '本专精 <strong>')

    def test_ties_latest_success_and_pending_rerun(self):
        row = self.result(200)
        self.result(200, talent=self.alternate_talent())
        other = self.other_spec()
        low = self.result(100, **other)
        self.assertEqual(self.rank(low)['overall_rank'], 2)
        self.result(None, status='queued')
        self.assertEqual(self.rank(row)['overall_rank'], 1)
        self.result(150)
        self.assertEqual(self.rank(row), dict(overall_rank=None, overall_total=2, spec_rank=2, spec_total=2))

    def test_current_public_valid_results_only(self):
        row = self.result(200)
        talent = self.alternate_talent()
        rival = self.result(300, talent=talent)
        other = self.other_spec()
        self.result(400, **other)
        # 编辑输入、撤下公开资料后立即排除，不能继续展示旧排名。
        talent.talent = 'changed'
        talent.save()
        refresh_configs()
        other['profile'].is_active = False
        other['profile'].save()
        refresh_configs()
        self.assertEqual(self.rank(row)['overall_total'], 1)
        self.assertIsNone(self.rank(rival))
        self.publication.talents.remove(self.talent)
        refresh_configs()
        self.assertIsNone(self.rank(row))

    def test_distinct_simulation_conditions_are_not_compared(self):
        row = self.result(200)
        other = self.other_spec()
        self.result(400, **other)
        settings = self.config.settings
        for field, value in (('max_time', 240), ('iterations', 2000)):
            with self.subTest(field=field):
                update_scenario_params(settings, **{field: value})
                self.config.refresh_from_db()
                other['config'].refresh_from_db()
                current = self.result(500, **other)
                self.assertIsNone(self.rank(row))
                self.assertEqual(self.rank(current)['overall_total'], 1)

    def test_backend_route_template_and_branch_are_isolated(self):
        from botend.models import SimcBackendBinary, SimcContentTemplate
        row = self.result(200)
        other = self.other_spec()
        settings = self.config.settings
        settings.backend = SimcBackendBinary.objects.create(identifier='ranking-other', name='不同后端路由', current_version='b' * 40)
        settings.save()
        refresh_configs()
        self.config.refresh_from_db()
        other['config'].refresh_from_db()
        current = self.result(400, **other)
        self.assertIsNone(self.rank(row))
        self.assertEqual(self.rank(current)['overall_total'], 1)
        settings.backend = self.backend
        settings.template = SimcContentTemplate.objects.create(name='不同条件', spec='all', content='optimal_raid=1')
        settings.save()
        refresh_configs()
        self.config.refresh_from_db()
        other['config'].refresh_from_db()
        current = self.result(400, **other)
        self.assertIsNone(self.rank(row))
        self.assertEqual(self.rank(current)['overall_total'], 1)
        anchor = self.result(300)
        # PTR owns a different central settings row; never compare across environments.
        ptr = service.initialize_settings(use_ptr=True)
        ptr.backend, ptr.template = self.backend, self.template
        ptr.save()
        refresh_configs()
        other['config'].use_ptr = True
        other['config'].settings = ptr
        other['config'].save()
        refresh_configs()
        other['profile'].use_ptr = True
        other['profile'].save()
        refresh_configs()
        with self.assertRaises(ValueError):
            self.result(600, **other)
        other['talent'].system_key = 'simc_upstream:ptr:mage_fire'
        other['talent'].save()
        other['apl'].source = SimcApl.SOURCE_SIMC_UPSTREAM_PTR
        other['apl'].save()
        publication = service.SimcReferencePublication.objects.create(spec_key='mage_fire', use_ptr=True, is_published=True)
        for key in ('profile', 'talent', 'apl'):
            getattr(publication, key + 's').add(other[key])
        self.result(600, **other)
        self.assertEqual(self.rank(anchor)['overall_total'], 1)

    def test_invalid_and_unrun_combinations_have_no_rank(self):
        row = self.result(200)
        talent = self.alternate_talent()
        for dps, status in ((0, 'completed'), (float('inf'), 'completed'), (500, 'failed'), (None, 'queued')):
            self.result(dps, talent=talent, status=status)
        self.assertEqual(self.rank(row)['overall_total'], 1)
        self.assertTrue(all(not scene['ranking'] for group in scheme_results(self.config, 1)
                            if group['talent_id'] == talent.pk for scene in group['scenes']))

    def test_pagination_does_not_limit_ranking_and_queries_are_batched(self):
        row = self.result(100)
        for index in range(22):
            profile = SimcProfile.objects.create(name=f'装备 {index:02}', spec='warrior_fury', class_name='warrior',
                                                player_config_mode='manual_equipment')
            self.publication.profiles.add(profile)
            self.result(200 + index, profile=profile)
        config = SimcReferenceSimulationConfig.objects.select_related('settings__backend', 'settings__template').get(pk=self.config.pk)
        with CaptureQueriesContext(connection) as queries:
            ranks = current_rankings(config)
        self.assertLessEqual(len(queries), 4)
        self.assertIsNone(ranks[(row.config_id, row.signature)]['overall_rank'])
        self.assertEqual(ranks[(row.config_id, row.signature)]['spec_rank'], 23)
        page = scheme_results(config, 2)
        self.assertEqual(page.paginator.count, 23)
        for group in page:
            self.assertEqual(group['scenes'][0]['ranking']['spec_total'], 23)

    def test_full_leaderboard_matches_summary_and_marks_current_combination(self):
        anchor = self.result(100)
        self.result(200, talent=self.alternate_talent())
        other = self.other_spec()
        self.result(300, **other)
        self.result(900, 5, **other)
        for scope, total, rank in (('overall', 2, None), ('spec', 2, 2)):
            board = leaderboard(self.config, anchor.signature, scope)
            self.assertEqual(len(board['entries']), total)
            current = [r for r in board['entries'] if r['is_current']]
            self.assertEqual(len(current), int(scope == 'spec'))
            self.assertEqual(board['current']['rank'], rank)
            self.assertEqual(board['current']['profile'], self.profile.name)
            self.assertEqual(board['current']['talent'], self.talent.name)
            self.assertEqual(board['current']['apl'], self.apl.name)
            self.assertEqual(board['current']['dps'], 100)
        self.assertIsNone(leaderboard(self.config, '0' * 64, 'overall'))
        self.assertIsNone(leaderboard(self.config, anchor.signature, 'invalid'))

    def test_anonymous_leaderboard_escapes_names_and_only_reads_published_results(self):
        self.client.logout()
        self.profile.name = '<script>alert(1)</script>'
        self.profile.save()
        refresh_configs()
        anchor = self.result(100)
        url = reverse('portal_simc_reference_rankings', args=[self.config.pk, anchor.signature, 'overall'])
        response = self.client.get(url, follow=True)
        self.assertContains(response, '<!DOCTYPE html>')
        self.assertContains(response, '<title>全职业模拟排行榜 · WowDaily</title>')
        self.assertNotContains(response, 'data-ranking-close')
        self.assertContains(response, '&lt;script&gt;alert(1)&lt;/script&gt;')
        self.assertContains(response, 'data-ranking-current', count=1)
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(response['X-Robots-Tag'], 'noindex, nofollow')
        self.assertEqual(self.client.post(url).status_code, 405)
        self.publication.profiles.clear()
        refresh_configs()
        redirected = self.client.get(url)
        self.assertEqual(redirected.status_code, 302)
        for field in ('profile=', 'talent=', 'apl='):
            self.assertNotIn(field, redirected.url)

    def test_full_leaderboard_is_not_limited_to_management_page(self):
        anchor = self.result(50)
        for index in range(22):
            talent = SimcTalentString.objects.create(name=f'天赋 {index}', spec='warrior_fury', talent=f'code{index}',
                                                     is_system=True, default_apl=self.apl)
            self.publication.talents.add(talent)
            self.result(100 + index, talent=talent)
        board = leaderboard(self.config, anchor.signature, 'spec')
        self.assertEqual(len(board['entries']), 23)
        self.assertEqual(board['entries'][-1]['rank'], 23)
        self.assertTrue(board['entries'][-1]['is_current'])
        self.apl.content = 'changed'
        self.apl.save()
        refresh_configs()
        self.assertIsNone(leaderboard(self.config, anchor.signature, 'overall'))

    def test_standard_entry_does_not_depend_on_anchor(self):
        from unittest.mock import patch
        root = reverse('portal_simc_reference_rankings_entry')
        anchor = self.result(100)
        other = self.result(500, 5, **self.other_spec())
        with patch('botend.services.simc_reference_rankings.ranking_entry', side_effect=AssertionError):
            plain = self.client.get(root)
            self.assertNotContains(plain, 'aria-label="排名范围"')
            self.assertIsNone(plain.context['current'])
            self.assertEqual(self.client.post(root).status_code, 405)
            for params in ({'role': ''}, {'scope': 'spec'}, {'scope': 'other'}, {'spec': 'bad'},
                           {'scenario': ''}, {'scenario': '0'}, {'scenario': '999999'}, {'profile': '-1'}):
                self.assertEqual(self.client.get(root, params).status_code, 404)
            response = self.client.get(root, dict(spec=self.config.spec_key, scenario=anchor.scenario_id,
                profile=anchor.profile_id, talent=anchor.talent_id, apl=anchor.apl_id))
            self.assertIsNotNone(response.context['current'])
            url = next(item['url'] for item in response.context['scene_options']
                       if item['scenario_id'] == other.scenario_id)
            switched = self.client.get(url)
            self.assertEqual(switched.status_code, 200)
            self.assertIsNone(switched.context['current'])
            self.assertEqual([r['dps'] for r in switched.context['entries']], [500])
            other.scenario.is_enabled = False
            other.scenario.save(update_fields=['is_enabled'])
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_standalone_page_switches_scope_and_scene_and_returns_to_configuration(self):
        anchor = self.result(100)
        aoe = self.result(500, 5)
        self.client.force_login(self.user)
        url = reverse('portal_simc_reference_rankings', args=[self.config.pk, anchor.signature, 'overall'])
        response = self.client.get(url, follow=True)
        spec_url = reverse('portal_simc_reference_rankings', args=[self.config.pk, anchor.signature, 'spec'])
        aoe_url = reverse('portal_simc_reference_rankings', args=[self.config.pk, aoe.signature, 'overall'])
        for option in response.context['scene_options'] + response.context['scope_options']:
            self.assertTrue(option['url'].startswith(reverse('portal_simc_reference_rankings_entry') + '?'))
            self.assertNotIn(anchor.signature, option['url'])
        self.assertEqual(self.client.get(aoe_url, follow=True).context['targets'], 5)
        self.assertEqual(self.client.get(spec_url, follow=True).context['scope_label'], '本专精')
        from urllib.parse import parse_qs, urlsplit
        query = parse_qs(urlsplit(response.context['return_url']).query)
        self.assertEqual(query, {'spec': ['warrior_fury'], 'profile': [str(self.profile.pk)],
                                 'talent': [str(self.talent.pk)], 'apl': [str(self.apl.pk)]})
        source = self.client.get(reverse('portal_simc_reference'), {'spec': 'warrior_fury'})
        self.assertContains(source, reverse('portal_simc_reference_rankings_entry') + '?scenario=')
        self.assertNotContains(source, 'data-ranking-panel')
        self.assertNotContains(source, 'data-ranking-url')

    def test_admin_ranking_page_keeps_shell_and_permissions(self):
        from django.contrib.auth.models import User
        anchor = self.result(100)
        url = reverse('simc_reference_rankings', args=[self.config.pk, anchor.signature, 'overall'])
        self.client.force_login(User.objects.create_user('榜单内测用户'))
        self.assertEqual(self.client.get(url).status_code, 403)
        portal_url = reverse('portal_simc_reference_rankings', args=[self.config.pk, anchor.signature, 'overall'])
        self.assertEqual(self.client.get(portal_url).status_code, 302)
        self.client.force_login(self.user)
        response = self.client.get(url, follow=True)
        self.assertContains(response, 'dashboard-primary-nav')
        self.assertContains(response, '返回模拟结果管理')
        self.assertContains(response, '5 目标')
        self.assertContains(response, '300 秒')
        self.assertTrue(all(option['url'] for option in response.context['scene_options']))
        self.assertNotContains(response, '当前专精')
        self.assertNotContains(response, '当前配置')
        self.assertIn('no-store', response['Cache-Control'])
        result_page = self.client.get(self.url)
        self.assertContains(result_page, '查看同职责、同配置与场景的排行榜')
        self.assertContains(result_page, f'?settings={self.config.settings_id}&amp;scenario={anchor.scenario_id}')
        self.assertNotContains(self.client.get(self.url), 'data-ranking-panel')

    def test_navigation_exists_without_selected_simulation_and_empty_entry_is_read_only(self):
        entry_url = reverse('portal_simc_reference_rankings_entry')
        source = self.client.get(reverse('portal_simc_reference'), {'spec': 'warrior_fury'})
        self.assertContains(source, '模拟资料页面导航', count=1)
        self.assertContains(source, f'href="{entry_url}"')
        empty = self.client.get(entry_url)
        self.assertContains(empty, '暂无可展示的模拟结果')
        self.assertNotContains(empty, 'class="simc-leaderboard"')
        self.client.force_login(self.user)
        admin_empty = self.client.get(reverse('simc_reference_rankings_entry'))
        self.assertContains(admin_empty, '前往模拟结果管理')
        self.assertContains(admin_empty, 'dashboard-primary-nav')
        results = self.client.get(self.url)
        self.assertNotContains(results, '模拟资料页面导航')
        self.assertNotContains(results, 'class="simc-ranking-panel"')
        self.assertNotContains(results, 'href=""')
        self.assertEqual(SimcReferenceSimulation.objects.count(), 0)

    def test_entry_only_redirects_to_current_public_results_and_prefers_selected_config(self):
        anchor = self.result(100)
        other = self.other_spec()
        other_row = self.result(200, **other)
        self.client.logout()
        entry_url = reverse('portal_simc_reference_rankings_entry')
        response = self.client.get(entry_url, {'config': self.config.pk})
        self.assertRedirects(response, entry_url + '?spec=' + self.config.spec_key)
        self.apl.content = 'changed'
        self.apl.save()
        refresh_configs()
        response = self.client.get(entry_url, {'config': self.config.pk})
        self.assertRedirects(response, entry_url + '?spec=' + self.config.spec_key)
        from botend.models import SimcReferencePublication
        SimcReferencePublication.objects.update(is_published=False)
        refresh_configs()
        self.assertContains(self.client.get(entry_url), '暂无可展示的模拟结果')

    def test_ranking_resource_links_preserve_whole_combination_and_open_correct_section(self):
        from urllib.parse import parse_qs, urlsplit
        from django.utils.html import escape
        anchor = self.result(100)
        other = self.other_spec()
        other_row = self.result(300, **other)
        board = leaderboard(self.config, anchor.signature, 'overall')
        row = board['entries'][0]
        self.client.force_login(self.user)
        portal = self.client.get(reverse('portal_simc_reference_rankings', args=[self.config.pk, anchor.signature, 'overall']), follow=True)
        for kind, fragment in (('profile', 'reference-equipment'), ('talent', 'reference-talents'), ('apl', 'reference-apl')):
            parsed = urlsplit(row['resource_links'][kind])
            self.assertEqual(parsed.fragment, fragment)
            self.assertEqual(parse_qs(parsed.query), {'spec': ['mage_fire'], 'profile': [str(other['profile'].pk)],
                                                     'talent': [str(other['talent'].pk)], 'apl': [str(other['apl'].pk)],
                                                     'scenario': [str(other_row.scenario_id)]})
            self.assertContains(portal, f'href="{escape(row["resource_links"][kind])}"')
        admin = self.client.get(reverse('simc_reference_rankings', args=[self.config.pk, anchor.signature, 'overall']), follow=True)
        self.assertContains(admin, f'data-wow-item-tooltip-url="{escape(row["preview_links"]["talent"])}"')
        self.assertContains(admin, 'talent_tree_thumbnail.js')
        self.assertContains(admin, '前台配置')
        self.assertNotContains(portal, 'data-wow-item-tooltip-url=')


from botend.tests import test_simc_reference_simulations as fixtures


class RankingPublicationTests(TestCase):
    setUp = ReferenceRankingTests.setUp
    enqueue = fixtures.ReferenceSimulationTests.enqueue
    dispatch = fixtures.ReferenceSimulationTests.dispatch

    def test_completed_runs_publish_current_index_without_extra_simulations(self):
        from unittest.mock import patch
        from botend.models import SimcReferenceRankingEntry, SimcReferenceSimulation
        from botend.services.simc_reference_rankings import current_rankings
        self.enqueue()
        fixtures.ReferenceSimulationTests.complete(self)
        refs = list(SimcReferenceSimulation.objects.filter(status='completed'))
        self.assertEqual(len(refs), 2)
        self.assertEqual(SimcReferenceRankingEntry.objects.filter(is_current=True).count(), 2)
        self.assertEqual(set(SimcReferenceRankingEntry.objects.values_list('result_id', flat=True)), {r.pk for r in refs})
        with patch('botend.services.simc_reference_simulations.snapshot', side_effect=AssertionError('HTTP read must not reparse a profile')):
            ranks = current_rankings(self.config)
        self.assertEqual(len(ranks), 2)
        self.assertEqual({r['overall_rank'] for r in ranks.values()}, {1})

    def test_binary_version_only_full_save_never_invalidates_or_rebuilds(self):
        from unittest.mock import patch
        from botend.models import SimcReferenceRankingEntry
        self.enqueue()
        fixtures.ReferenceSimulationTests.complete(self)
        with patch('botend.services.simc_reference_ranking_index.refresh_configs', side_effect=AssertionError('binary metadata must not rebuild rankings')), self.captureOnCommitCallbacks(execute=True):
            self.backend.current_version = 'b' * 40
            self.backend.game_build = '99.9.99999'
            self.backend.save()
        self.assertEqual(SimcReferenceRankingEntry.objects.filter(is_current=True).count(), 2)

    def test_index_failure_rolls_back_reference_completion_for_normal_retry(self):
        from unittest.mock import patch
        from botend.models import SimcReferenceRankingEntry, SimcReferenceSimulation
        from botend.services import simc_reference_simulations as sim_service
        self.enqueue()
        with patch('botend.services.simc_reference_ranking_index.sync_result', side_effect=RuntimeError('index write failed')):
            with self.assertRaisesRegex(RuntimeError, 'index write failed'):
                fixtures.ReferenceSimulationTests.complete(self)
        self.assertEqual(SimcReferenceSimulation.objects.filter(status='completed').count(), 0)
        self.assertEqual(SimcReferenceSimulation.objects.filter(status='submitted').count(), 2)
        self.assertEqual(SimcReferenceRankingEntry.objects.count(), 0)
        sim_service.maintain_simulations()
        self.assertEqual(SimcReferenceSimulation.objects.filter(status='completed').count(), 2)
        self.assertEqual(SimcReferenceRankingEntry.objects.filter(is_current=True).count(), 2)


class RankingBulkRetirementTests(TestCase):
    setUp = fixtures.ReferenceSimulationTests.setUp
    enqueue = fixtures.ReferenceSimulationTests.enqueue
    dispatch = fixtures.ReferenceSimulationTests.dispatch

    def publish_existing(self):
        from botend.models import SimcReferenceRankingEntry, SimcReferenceSimulation
        self.enqueue()
        fixtures.ReferenceSimulationTests.complete(self)
        self.assertEqual(SimcReferenceRankingEntry.objects.filter(is_current=True).count(), 2)
        return list(SimcReferenceSimulation.objects.order_by('pk').values_list('pk', 'signature', 'snapshot'))

    def assert_retired_without_new_tasks(self, frozen):
        from botend.models import SimcReferenceRankingEntry, SimcReferenceSimulation, SimcTask
        self.assertFalse(SimcReferenceRankingEntry.objects.filter(is_current=True).exists())
        self.assertEqual(SimcTask.objects.count(), 2)
        self.assertEqual(list(SimcReferenceSimulation.objects.order_by('pk').values_list('pk', 'signature', 'snapshot')), frozen)

    def test_upstream_import_retires_excluded_profile_and_talent(self):
        import tempfile
        from io import StringIO
        from pathlib import Path
        from unittest.mock import patch
        from django.core.management import call_command
        from botend.models import SimcProfile
        from botend.tests import test_simc_default_player_templates as upstream_fixtures
        self.profile.source = SimcProfile.SOURCE_SIMC_UPSTREAM
        self.profile.system_key = 'simc_upstream:warrior_fury'
        self.profile.save(update_fields=['source', 'system_key'])
        self.talent.system_key = 'simc_upstream:warrior_fury'
        self.talent.save(update_fields=['system_key'])
        frozen = self.publish_existing()
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'MID1_Warrior_Arms.simc').write_text(upstream_fixtures.DEFAULT_PLAYER.replace('spec=fury', 'spec=arms'))
            with patch('botend.management.commands.import_simc_player_templates.REQUIRED_PROFILE_SPECS', {('warrior', 'arms')}), patch('botend.management.commands.import_simc_player_templates.resolve_hero_talent_names', return_value=[]), self.captureOnCommitCallbacks(execute=True):
                call_command('import_simc_player_templates', source_dir=tmp, stdout=StringIO(), stderr=StringIO())
        self.profile.refresh_from_db()
        self.talent.refresh_from_db()
        self.assertFalse(self.profile.is_active)
        self.assertFalse(self.talent.is_active)
        self.assert_retired_without_new_tasks(frozen)

    def test_default_template_sync_retires_still_referenced_old_template(self):
        import tempfile
        from io import StringIO
        from pathlib import Path
        from django.test import override_settings
        from botend.management.commands.update_simc_binary import Command
        self.template.source = self.template.SOURCE_SIMC_UPSTREAM
        self.template.spec = 'all'
        self.template.save()
        frozen = self.publish_existing()
        command = Command(stdout=StringIO(), stderr=StringIO())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, 'default.simc')
            path.write_text('optimal_raid=0\n')
            with override_settings(SIMC_CONFIG={'simc_template': str(path)}), self.captureOnCommitCallbacks(execute=True):
                command._sync_default_template()
        self.template.refresh_from_db()
        self.assertFalse(self.template.is_active)
        self.assertFalse(self.template.is_selectable)
        self.assert_retired_without_new_tasks(frozen)

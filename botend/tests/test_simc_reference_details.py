"""组合资料提示及共享资料访问边界回归。"""
from urllib.parse import urlencode

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from botend.models import DashboardUserGroup, SimcReferenceSimulation, SimcReferenceSimulationConfig, SimcApl
from botend.tests import test_simc_reference_simulations as fixtures


class ReferenceDetailsTests(TestCase):
    setUp = fixtures.ReferenceSimulationTests.setUp
    enqueue = fixtures.ReferenceSimulationTests.enqueue

    def test_tasks_history_filters_and_execution_details(self):
        from botend.models import SimcAgent, SimcTaskArtifact, SimulationRun
        self.enqueue()
        fixtures.ReferenceSimulationTests.dispatch(self)
        row, probe = SimcReferenceSimulation.objects.order_by('pk')
        probe.selection = {'winner': False}
        probe.save()
        row.status = 'failed'
        row.error = '模拟任务失败或已停用，请查看任务记录后重新生成'
        row.save()
        row.task.error_detail = '天赋分流错误'
        row.task.save()
        agent = SimcAgent.objects.create(backend=self.backend, host_identifier='历史节点')
        run = SimulationRun.objects.create(task=row.task, status='completed', lease_agent=agent)
        SimcTaskArtifact.objects.create(task=row.task, run=run, artifact_type='html_report', file_path='test.html')
        url = reverse('simc_reference_tasks')
        self.assertNotEqual(self.client.get(url).status_code, 200)
        self.client.force_login(self.user)
        response = self.client.get(url, {'status': 'failed', 'spec': self.config.spec_key})
        for value in (f'Task #{row.task_id}', f'Agent #{agent.pk}', '天赋分流错误',
                      reverse('simc_reference_report', args=[row.pk])):
            self.assertContains(response, value)
        self.assertNotContains(self.client.get(url), f'Task #{probe.task_id}')
        for query in ({'status': 'active'}, {'branch': 'ptr'}, {'spec': 'mage_fire'}):
            self.assertNotContains(self.client.get(url, query), f'Task #{row.task_id}')

    def test_tasks_cancel_and_retry_one_public_scene(self):
        self.enqueue()
        url = reverse('simc_reference_tasks')
        row = SimcReferenceSimulation.objects.first()
        data = dict(action='cancel', simulation=row.pk)
        self.client.force_login(User.objects.create_user('无权限'))
        self.client.post(url, data)
        row.refresh_from_db()
        self.assertEqual(row.status, 'queued')
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(url, data).status_code, 302)
        row.refresh_from_db()
        self.assertEqual(row.status, 'cancelled')
        SimcReferenceSimulation.objects.exclude(pk=row.pk).update(status='failed')
        data['action'] = 'retry'
        self.assertContains(self.client.get(url), '重新排队')
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(SimcReferenceSimulation.objects.get(status='queued').scenario_id, row.scenario_id)
        self.publication.talents.clear()
        self.assertEqual(self.client.post(url, data).status_code, 404)

    def detail_url(self, kind, **overrides):
        query = {'config': self.config.pk, 'page': 2, 'profile': self.profile.pk,
                 'talent': self.talent.pk, 'apl': self.apl.pk}
        query.update(overrides)
        return reverse('simc_reference_resource_preview', kwargs={
            'spec_key': self.config.spec_key, 'kind': kind, 'resource_id': getattr(self, kind).pk,
        }) + '?' + urlencode(query)

    def test_personal_talent_requires_publication_on_its_own_branch(self):
        from botend.dashboard.simc_reference_results import PublicationForm
        from botend.models import SimcReferencePublication, SimcTalentString
        from botend.services.simc_reference import reference_catalog

        key = self.config.spec_key
        for ptr in (False, True):
            with self.subTest(ptr=ptr):
                talent = SimcTalentString.objects.create(
                    name=f'个人方案{ptr}', talent='demo', owner_user_id=self.user.pk,
                    spec=key, is_system=False, use_ptr=ptr, is_active=True, is_selectable=True)
                publication, _ = SimcReferencePublication.objects.get_or_create(spec_key=key, use_ptr=ptr)

                def ids(branch, public):
                    catalog = reference_catalog(use_ptr=branch, public_only=public)[1]
                    return {row['id'] for row in catalog[key]['talents']}

                self.assertIn(talent.pk, ids(ptr, False))
                self.assertNotIn(talent.pk, ids(not ptr, False))
                self.assertIn(talent, PublicationForm(instance=publication).fields['talents'].queryset)
                self.assertNotIn(talent.pk, ids(ptr, True))
                publication.is_published = True
                publication.save()
                publication.talents.add(talent)
                self.assertIn(talent.pk, ids(ptr, True))
                talent.is_selectable = False
                talent.save(update_fields=['is_selectable'])
                self.assertNotIn(talent.pk, ids(ptr, True))

    def test_hero_filter_decodes_published_personal_talent_without_cached_names(self):
        from unittest.mock import patch
        from botend.services.simc_reference_heroes import filter_talent_rows

        self.talent.is_system = False
        self.talent.owner_user_id = self.user.pk
        self.talent.save(update_fields=['is_system', 'owner_user_id'])
        rows = [{'id': self.talent.pk}]
        display = {'trees': [{'tree_type': 'hero', 'nodes': [{'selected': True, 'db2_subtree_id': 42}]}]}
        with patch('botend.services.simc_reference_heroes.reference_trees', return_value=display):
            self.assertEqual(filter_talent_rows(rows, {42}, self.config.spec_key, 'retail'),
                             (rows, {self.talent.pk: display}))

    def test_table_previews_are_lazy_and_do_not_open_detail_pages(self):
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        links = response.context['scheme_page'][0]['preview_links']
        self.assertEqual(set(links), {'profile', 'talent', 'apl'})
        self.assertContains(response, 'data-wow-item-tooltip-url=', count=3)
        self.assertNotContains(response, '/resources/')
        for kind in links:
            response = self.client.get(self.detail_url(kind))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(set(response.json()), {'name', 'description', 'talent_render_model'} if kind == 'talent' else {'name', 'description'})
            self.assertIn('当前资源版本', response.json()['description'])
            self.assertEqual(response['Cache-Control'], 'private, no-store')
        self.assertEqual(SimcReferenceSimulation.objects.count(), 0)
        self.assertEqual(self.client.get(
            f'/dashboard/frontend-simulations/results/warrior_fury/resources/profile/{self.profile.pk}/'
        ).status_code, 404)

    def test_requires_independent_management_permission(self):
        url = self.detail_url('apl')
        self.assertEqual(self.client.get(url).status_code, 403)
        user = User.objects.create_user('资料管理员')
        self.client.force_login(user)
        self.assertEqual(self.client.get(url).status_code, 403)
        group = DashboardUserGroup.objects.create(name='资料权限', permission_codes=['frontend.simulations'])
        group.users.add(user)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_rejects_mismatched_ids_and_invalid_query(self):
        self.client.force_login(self.user)
        other = SimcApl.objects.create(name='未授权优先级', spec='warrior_fury', is_system=True, source='simc_upstream')
        for query in ({'apl': other.pk}, {'config': 'bad'}, {'talent': '1e2'}, {'profile': 0}):
            self.assertEqual(self.client.get(self.detail_url('apl', **query)).status_code, 404)
        url = self.detail_url('profile').replace('/warrior_fury/', '/mage_frost/')
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_unpublished_without_history_is_inaccessible(self):
        self.client.force_login(self.user)
        self.publication.profiles.clear()
        self.assertEqual(self.client.get(self.detail_url('profile')).status_code, 404)

    def test_history_preserves_profile_and_apl_rules_and_requires_selectable_talent(self):
        self.enqueue()
        self.publication.profiles.clear()
        self.client.force_login(self.user)
        response = self.client.get(self.detail_url('profile'))
        self.assertIn('已不在当前公开范围', response.json()['description'])
        self.profile.user_id = self.user.pk
        self.profile.save(update_fields=['user_id'])
        self.assertEqual(self.client.get(self.detail_url('profile')).status_code, 404)
        self.apl.spec = 'mage_frost'
        self.apl.class_name = 'mage'
        self.apl.save(update_fields=['spec', 'class_name'])
        self.assertEqual(self.client.get(self.detail_url('apl')).status_code, 404)
        self.talent.owner_user_id = self.user.pk
        self.talent.save(update_fields=['owner_user_id'])
        self.assertEqual(self.client.get(self.detail_url('talent')).status_code, 200)
        self.talent.is_selectable = False
        self.talent.save(update_fields=['is_selectable'])
        self.assertEqual(self.client.get(self.detail_url('talent')).status_code, 404)

    def test_missing_default_apl_still_allows_gear_and_talent_details(self):
        self.publication.apls.clear()
        self.client.force_login(self.user)
        response = self.client.get(self.detail_url('talent', apl=0))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('apl', self.client.get(self.url).context['scheme_page'][0]['preview_links'])

    def test_equipment_code_excludes_embedded_apl_and_talent(self):
        self.profile.player_equipment += '\ntalents=不展示内嵌天赋\nactions=/不展示内嵌优先级'
        self.profile.save(update_fields=['player_equipment'])
        self.client.force_login(self.user)
        response = self.client.get(self.detail_url('profile'))
        self.assertNotContains(response, '不展示内嵌天赋')
        self.assertNotContains(response, '不展示内嵌优先级')


class ReferenceDetailsPresentationTests(TestCase):
    def test_real_display_builders_render_equipment_trees_and_readable_apl(self):
        from botend.tests.test_simc_reference_presentation import presentation_fixture
        user, version, profile, talent, apl = presentation_fixture()
        user.is_superuser = True
        user.save(update_fields=['is_superuser'])
        from botend.services.simc_reference_simulations import initialize_settings
        config = SimcReferenceSimulationConfig.objects.create(spec_key='warrior_fury', settings=initialize_settings())
        self.client.force_login(user)
        for kind, resource, expected in [('profile', profile, '勇士的战盔'),
                                         ('talent', talent, '职业天赋'),
                                         ('apl', apl, '暴怒')]:
            url = reverse('simc_reference_resource_preview', kwargs={
                'spec_key': config.spec_key, 'kind': kind, 'resource_id': resource.pk,
            }) + '?' + urlencode({'config': config.pk, 'profile': profile.pk,
                                   'talent': talent.pk, 'apl': apl.pk})
            response = self.client.get(url)
            if kind == 'talent':
                model = response.json()['talent_render_model']
                self.assertEqual({t['tree_type'] for t in model['trees']}, {'class', 'spec', 'hero'})
                self.assertTrue(any(n['selected'] for t in model['trees'] for n in t['nodes']))
                for tree in model['trees']:
                    self.assertEqual(set(tree), {'tree_type', 'nodes', 'paths'})
                    self.assertTrue(all({'node_key', 'x', 'y'} <= node.keys() for node in tree['nodes']))
            else:
                self.assertIn(expected, response.json()['description'])

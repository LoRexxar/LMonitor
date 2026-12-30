from datetime import timedelta
from tempfile import TemporaryDirectory

from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from botend.dashboard.simc_issues import IssueForm
from botend.models import SimcKnownIssue, SimulationRun
from botend.templatetags.simc_issues import issue_map
from . import test_reference_schemes as fixtures


class IssueTests(TestCase):
    setUp = fixtures.SchemeTests.setUp
    complete = fixtures.SchemeTests.complete
    create = fixtures.SchemeTests.create

    def payload(self):
        return dict(kind='simc', title='短时触发', source='隔离回执', impact='频率偏差',
                    spec='shaman_enhancement', hero=55, targets=1, build='71601', revision='5ed15ac',
                    digest='a'*8, visible=True, checked=timezone.localdate(),
                    review=timezone.localdate(), state='confirmed', note='内部记录')

    def test_management(self):
        path = reverse('simc_issues') + '?branch=ptr'
        new = path + '&edit=new'
        self.assertEqual(Client().post(new, self.payload()).status_code, 403)
        secure = Client(enforce_csrf_checks=True)
        secure.force_login(self.user)
        self.assertEqual(secure.post(new, self.payload()).status_code, 403)
        self.assertFalse(IssueForm(dict(self.payload(), hero=61)).is_valid())
        self.assertFalse(IssueForm(dict(self.payload(), digest='abc')).is_valid())
        self.assertFalse(IssueForm(dict(self.payload(), state='fixed')).is_valid())
        self.assertEqual(self.client.post(new, self.payload()).status_code, 302)
        issue = SimcKnownIssue.objects.get()
        self.assertTrue(issue.due)
        self.assertContains(self.client.get(path + '&status=due'), issue.title)
        self.assertNotContains(self.client.get(reverse('simc_issues')), issue.title)
        edit = path + '&edit=' + str(issue.pk)
        self.assertEqual(self.client.post(edit, dict(self.payload(), state='fixed', fixed_in='新构建',
                                                    fix_url='https://example.org/proof')).status_code, 302)
        issue.refresh_from_db()
        self.assertFalse(issue.due)
        self.assertIsNone(issue.review)
        self.assertEqual(len(issue.history), 2)
        self.assertNotContains(self.client.get(path + '&status=due'), issue.title)
        self.assertEqual(IssueForm().fields['review'].initial, timezone.localdate()+timedelta(days=7))

    def test_scope_and_queries(self):
        form = IssueForm(self.payload(), instance=SimcKnownIssue(use_ptr=True))
        self.assertTrue(form.is_valid(), form.errors)
        issue = form.save()
        scope = [1, 'shaman_enhancement', True, '风暴使者', 1, '12.2.0.71601', '5ed15ac'+'b'*33, 'a'*64]
        with self.assertNumQueries(1):
            matches = issue_map([dict(issue_scope=[i, *scope[1:]]) for i in range(200)])
            self.assertEqual(sum(len(v) for v in matches.values()), 200)
        for index, wrong in enumerate(['wrong', False, '图腾祭司', 8, '71602', 'abcd123', 'b'*64,], 1):
            changed = scope.copy()
            changed[index] = wrong
            self.assertFalse(issue_map([dict(issue_scope=changed)])[1])
        scope[0] = self.old.pk
        scope[6] = self.engine['revision']
        scope[-1] = ''
        row = dict(issue_scope=scope)
        with self.assertNumQueries(2):
            self.assertEqual(issue_map([row])[self.old.pk], [issue])
        SimulationRun.objects.filter(task_id=self.old.task_id).update(result_summary={})
        self.assertFalse(issue_map([row])[self.old.pk])

    def test_public_cached_pages(self):
        self.create(self.old)
        query = dict(branch='ptr', scenario=self.old.scenario_id, spec=self.config.spec_key, scope='spec')
        def check(title):
            for name in ('portal_simc_reference_rankings_entry', 'portal_simc_reference'):
                resp = self.client.get(reverse(name), query, HTTP_X_ENABLE_REFERENCE_CACHE='1')
                self.assertEqual(resp.status_code, 200)
                if title:
                    self.assertContains(resp, title)
                else:
                    self.assertNotContains(resp, 'class="simc-flag"')
                self.assertNotContains(resp, '内部记录')
        with TemporaryDirectory() as root, override_settings(BASE_DIR=root):
            cache.clear()
            check(None)
            data = self.payload()
            data.pop('note')
            issue = SimcKnownIssue.objects.create(**dict(data, spec=self.config.spec_key, hero=None,
                use_ptr=True, revision=self.engine['revision'], history=[{'note':'内部记录'}]))
            check(issue.title)
            issue.title = '更新后的说明'
            issue.save()
            check(issue.title)
            issue.digest = 'b'*8
            issue.save()
            check(None)
            issue.digest = 'a'*8
            issue.state = 'fixed'
            issue.fixed_in = '后续引擎'
            issue.fix_url = 'https://example.org/fixed'
            issue.save()
            check('此处仍为受影响版本的成绩')
            issue.visible = False
            issue.save()
            check(None)

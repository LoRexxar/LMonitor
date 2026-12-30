import hashlib
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.cache import cache
from django.core.management import call_command, CommandError
from django.template.loader import render_to_string
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from botend.dashboard.simc_issues import IssueForm
from botend.models import SimcKnownIssue, SimulationRun
from botend.templatetags.simc_issues import issue_catalog, issue_map
from . import test_reference_schemes as fixtures


class IssueTests(TestCase):
    setUp = fixtures.SchemeTests.setUp
    complete = fixtures.SchemeTests.complete
    create = fixtures.SchemeTests.create

    def payload(self):
        return dict(kind='simc', title='短时触发', source='隔离回执', impact='频率偏差',
                    spec='shaman_enhancement', hero=55, targets=1, build='71601', revision='5ed15ac',
                    digest='a'*8, visible=True, checked=timezone.localdate(),
                    review=timezone.localdate(), game_state='correct', game_version='71601', game_url='https://example.org/game',
                    simc_state='affected', direction='unknown', note='内部记录')

    def test_management(self):
        path = reverse('simc_issues') + '?branch=ptr'
        new = path + '&edit=new'
        self.assertEqual(Client().post(new, self.payload()).status_code, 403)
        secure = Client(enforce_csrf_checks=True)
        secure.force_login(self.user)
        self.assertEqual(secure.post(new, self.payload()).status_code, 403)
        self.assertFalse(IssueForm(dict(self.payload(), hero=61)).is_valid())
        self.assertFalse(IssueForm(dict(self.payload(), digest='abc')).is_valid())
        self.assertFalse(IssueForm(dict(self.payload(), simc_state='fixed')).is_valid())
        self.assertEqual(self.client.post(new, self.payload()).status_code, 302)
        issue = SimcKnownIssue.objects.get()
        self.assertTrue(issue.due)
        self.assertContains(self.client.get(path + '&status=due'), issue.title)
        self.assertNotContains(self.client.get(reverse('simc_issues')), issue.title)
        edit = path + '&edit=' + str(issue.pk)
        self.assertEqual(self.client.post(edit, dict(self.payload(), simc_state='fixed', simc_version='新构建',
                                                    simc_url='https://example.org/proof')).status_code, 302)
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
                    self.assertContains(resp, 'class="simc-flag"')
                else:
                    self.assertNotContains(resp, 'class="simc-flag"')
                    self.assertNotContains(resp, '游戏已修复 · SimC 已修复')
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
            issue.game_state = 'fixed'
            issue.save()
            check('游戏已修复 · SimC 未修')
            issue.simc_state = 'fixed'
            issue.simc_version = '后续引擎'
            issue.simc_url = 'https://example.org/fixed'
            issue.save()
            check(None)
            cache.clear()
            check(None)
            issue.simc_state = 'affected'
            issue.visible = False
            issue.save()
            check(None)

    def test_import_and_boundary(self):
        source = Path(__file__).resolve().parents[2] / 'docs/simc-issues-71601.json'
        def run(**options):
            call_command('import_simc_issues', str(source), actor=self.user.pk, stdout=StringIO(), **options)
        run()
        self.assertFalse(SimcKnownIssue.objects.exists())
        with self.assertRaises(CommandError):
            run(apply=True, confirm='错版')
        confirm = hashlib.sha256(source.read_bytes()).hexdigest()
        run(apply=True, confirm=confirm)
        self.assertEqual(len(issue_catalog(True)), 17)
        self.assertFalse(issue_catalog(False))
        scope = [9, 'warlock_affliction', True, '地狱召唤者', 1, '12.2.0.71601', '5ed15ac', 'f0b75234']
        matches = issue_map([dict(issue_scope=scope)])[9]
        self.assertEqual(len(matches), 5)
        self.assertEqual({item.public_kind for item in matches}, {'wow', 'simc'})
        self.assertEqual(SimcKnownIssue.objects.filter(visible=False, game_state='unknown', simc_state='unknown').count(), 8)
        self.assertEqual(sum(item.public_kind == 'wow' for item in issue_catalog(True)), 4)
        scope[-1] = '0e552b62'
        game, = issue_map([dict(issue_scope=scope)])[9]
        self.assertEqual(game.public_kind, 'wow')
        self.assertTrue(game.import_key.endswith('-020'))
        scope[3:5] = ['灵魂收割者', 8]
        self.assertEqual({item.import_key[-3:] for item in issue_map([dict(issue_scope=scope)])[9]}, {'020', '024'})
        scope[1:4] = ['shaman_enhancement', True, '风暴使者']
        scope[-1] = 'f0b75234'
        issue, = issue_map([dict(issue_scope=scope)])[9]
        self.assertEqual(issue.game_state, 'correct')
        self.assertIn('12146', issue.url)
        issue.visible = False
        issue.save()
        run(apply=True, confirm=confirm)
        self.assertEqual(len(issue_catalog(True)), 16)
        self.assertEqual(SimcKnownIssue.objects.count(), 25)
        self.assertEqual(len(SimcKnownIssue.objects.get(pk=issue.pk).history), 1)

    def test_review_evidence(self):
        self.assertFalse(IssueForm(dict(self.payload(), magnitude='1%')).is_valid())
        form = IssueForm(dict(self.payload(), game_state='unknown', simc_state='unknown'))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertIn('待核实', form.instance.status_label)
        self.assertNotIn('仍存在', form.instance.status_label)

    def test_metric_scope(self):
        from botend.templatetags.simc_issues import impact_rows, issue_amount, metric_width
        self.assertFalse(impact_rows('数据待核，不能直接套用 +5%'))
        metrics = impact_rows('单体 / 八目标分别为灵魂收割者 −1.51% / −0.90%，地狱召唤者 −1.09% / −1.34%。')
        bug = SimcKnownIssue()
        bug.metrics, bug.peak = metrics, 1.51
        self.assertEqual(issue_amount(bug, [1, '', True, '灵魂收割者', 8]), '−0.90%')
        self.assertEqual(issue_amount(bug, [1, '', True, '其他', 8]), '待量化')
        self.assertEqual(metric_width(bug, '−0.90%'), 60)
        self.assertEqual(metric_width(bug, '误差内'), 0)

    def test_live_classification(self):
        data = self.payload()
        data.pop('note')
        issue = SimcKnownIssue.objects.create(**dict(data, kind='wow', game_state='affected'))
        def badge():
            return render_to_string('shared/simc_issue_badge.html', {'bugs': issue_catalog(False)}).strip()
        self.assertIn('魔兽世界 Bug', badge())
        self.assertNotIn('SimC Bug', badge())
        issue.game_state = 'fixed'
        issue.save()
        self.assertIn('SimC Bug', badge())
        self.assertNotIn('魔兽世界 Bug', badge())
        # Tailwind 的 fixed 工具类会使任意一列脱离文档流。
        self.assertIn('class="issue-state" data-issue-state="fixed"><i>游戏', badge())
        issue.game_state, issue.simc_state = 'affected', 'fixed'
        issue.save()
        self.assertIn('class="issue-state" data-issue-state="fixed"><i>SimC', badge())
        issue.game_state, issue.simc_state = 'fixed', 'affected'
        issue.save()
        other = SimcKnownIssue.objects.create(**dict(data, game_state='affected'))
        self.assertEqual(badge().count('<svg'), 2)
        other.game_state = other.simc_state = 'unknown'
        other.save()
        issue.simc_state = 'fixed'
        issue.save()
        self.assertFalse(badge())
        issue.game_state = 'unknown'
        issue.save()
        self.assertFalse(badge())

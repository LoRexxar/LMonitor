"""PTR 方案身份、授权边界与历史快照。"""
import json
from types import SimpleNamespace as NS

from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext

from botend.dashboard.api.simc_resources import SimcTalentStringCandidatesAPIView
from botend.dashboard.simc_reference_results import PublicationForm
from botend.models import SimcReferencePublication, SimcTalentString
from botend.services import simc_ptr_plans as plans
from botend.services.simc_benchmark_config import _resource_display_snapshot
from botend.services.simc_ptr_inputs import publish_ptr_inputs
from botend.services.simc_release_71601 import _trial_talent, manifest
from botend.services.simc_talent_titles import talent_display_name
from botend.services.simc_task_service import _build_talent_payload


class PtrPlansTests(TestCase):
    def setUp(self):
        self.code = manifest()[8462]['code']
        self.spec = 'shaman_enhancement'
        self.pub = SimcReferencePublication.objects.create(spec_key=self.spec, use_ptr=True, is_published=True)

    def row(self, key, code=None, owner=None):
        return SimcTalentString.objects.create(
            name='风暴使者 · PTR 单体 · 71601', system_key=key, talent=code or self.code,
            is_system=not owner, owner_user_id=owner, use_ptr=True, spec=self.spec,
            hero_talent_names=['风暴使者'])

    def test_republish_and_restore_slot(self):
        def publish(rev, code):
            publish_ptr_inputs(dict(simc_revision=rev, game_build='12.2.0.71601', specializations=[dict(
                spec=self.spec, profile=dict(validation='missing'), apl=dict(validation='missing'),
                hero_talents=[dict(validation='passed', hero_id=1, hero_name='风暴使者', code=code)])]))
            return SimcTalentString.objects.get(system_key=f'ptr_prepared:{rev}:{self.spec}:1')

        first = publish('a', self.code)
        self.pub.talents.add(first)
        self.assertEqual(first.pk, publish('a', self.code).pk)
        self.assertEqual(first.pk, publish('b', self.code).pk)
        other = publish('b', 'other')
        first.refresh_from_db()
        self.assertNotEqual(first.pk, other.pk)
        self.assertIn(':archive:', first.system_key)
        self.assertTrue(first.is_selectable)
        self.assertEqual(self.pub.talents.get().talent, self.code)
        self.assertEqual(first.pk, publish('b', self.code).pk)
        self.assertEqual(SimcTalentString.objects.count(), 2)

    def test_snapshot_and_selection(self):
        current = self.row(plans.LEGACY + plans.digest(self.code))
        old = self.row('ptr_prepared:abc:shaman_enhancement:1')
        private = self.row(None, owner=3)
        stub = NS(name='原配置', spec=self.spec, source='', current_version='', platform='', identifier='',
                  sync_version='', validation_revision='', validation_game_build='', class_name='',
                  pk=1, use_ptr=True, system_key='')
        def snapshot():
            return _resource_display_snapshot(NS(backend=stub, template=stub, backend_id=1, template_id=1),
                NS(profile=stub, profile_id=1, talent_string_id=current.pk, talent_string=current), stub)
        frozen = snapshot(), _build_talent_payload(current)
        self.assertIn('单体', talent_display_name(current))
        self.assertNotIn('71601', talent_display_name(current))
        self.assertEqual(plans.choices([old, current, private]), [current, private])
        self.assertEqual(plans.choices([old, current], old.pk), [old])
        self.assertEqual((snapshot(), _build_talent_payload(current)), frozen)
        self.assertEqual(frozen[0]['talent_string']['name'], current.name)

    def test_public_alias_does_not_publish_unbound_or_leak_to_workbench(self):
        current = self.row(plans.LEGACY + plans.digest(self.code))
        old = self.row(None, owner=3)
        unbound = self.row(None, owner=4)
        self.pub.talents.add(old, current)
        form = PublicationForm(instance=self.pub, data={'is_published': 'on', 'talents': [current.pk]})
        self.assertNotIn(old.pk, form.visible_talents)
        self.assertIn(unbound.pk, form.visible_talents)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.assertEqual(set(self.pub.talents.all()), {old, current})
        request = RequestFactory().get('/', {'spec': self.spec, 'use_ptr': '1'})
        request.user = NS(id=5)
        def candidates():
            return json.loads(SimcTalentStringCandidatesAPIView().get(request).content)['data']
        self.assertEqual([x['id'] for x in candidates()], [current.pk])
        self.assertNotIn('alias_ids', candidates()[0])
        self.pub.talents.remove(current)
        self.assertFalse(candidates())

    def test_workbench_checks_each_public_talent_spec_pair(self):
        other = SimcReferencePublication.objects.create(
            spec_key='shaman_elemental', use_ptr=True, is_published=True)
        first = self.row('wcl_ptr:scene:1:first')
        second = self.row('wcl_ptr:scene:2:second', 'second')
        second.spec = other.spec_key
        second.save(update_fields=['spec'])
        wrong = self.row('wcl_ptr:scene:3:wrong')
        self.pub.talents.add(first)
        other.talents.add(first, second, wrong)

        def candidates(spec=''):
            request = RequestFactory().get('/', {'spec': spec, 'use_ptr': '1'})
            request.user = NS(id=5)
            rows = json.loads(SimcTalentStringCandidatesAPIView().get(request).content)['data']
            self.assertFalse(any(row.get('alias_ids') for row in rows))
            return [row['id'] for row in rows]

        with CaptureQueriesContext(connection) as queries:
            self.assertCountEqual(candidates(), [first.pk, second.pk])
        sql = next(q['sql'] for q in queries if 'published_spec' in q['sql'])
        self.assertNotRegex(sql, r'spec_key.\s*=\s*\(?[\w."`]+\.["`]spec["`]')
        self.assertEqual(candidates(self.spec), [first.pk])
        self.assertEqual(candidates(other.spec_key), [second.pk])
        self.pub.is_published = False
        self.pub.save(update_fields=['is_published'])
        self.assertEqual(candidates(), [second.pk])

    def test_trial_never_takes_a_public_or_owned_slot(self):
        base = NS(config=NS(spec_key=self.spec), apl_id=None, talent=NS(hero_talent_names=['风暴使者']))
        key = plans.plan_key(self.spec, 92, self.code)
        draft = _trial_talent(key, '站内择优', base, self.code)
        self.assertEqual(_trial_talent(key, '新名称', base, self.code), draft)
        self.pub.talents.add(draft)
        with self.assertRaises(ValueError):
            _trial_talent(key, '站内择优', base, self.code)

    def test_old_scene_names_and_eight_target_observations(self):
        from unittest.mock import patch
        from botend.services.simc_scene_sources import observations
        from botend.services.simc_talent_titles import apply_talent_display_names
        rows = [self.row(f'wcl_ptr:scene:17:{plans.digest(c)}', c) for c in ['first', 'second']]
        for row in rows:
            row.name = '风暴使者 · PTR 单体'
        visible = plans.choices(apply_talent_display_names(rows))
        self.assertEqual(len({r.display_name for r in visible}), 2)
        self.assertTrue(all('单体' in r.display_name and '大秘境' not in r.display_name for r in visible))
        version = NS(resolved_version=NS(current_build='12.2.0.71601'))
        with patch('botend.services.simc_scene_sources.ranking_batch', return_value=(None, None, version)), \
                patch('botend.services.simc_scene_sources.ranked_logs', return_value=[
                    dict(code=self.code, report='public', fight=3, level=17, rank=1)]):
            for targets in (5, 8):
                logs = list(observations(NS(use_ptr=True, spec_key=self.spec), targets, None,
                                         dict(build='12.2.0.71601'), []))
                self.assertEqual(logs[0][0], self.code)

    def test_four_verified_pairs_are_build_scoped(self):
        left = self.row('ptr_prepared:r:shaman_enhancement:1')
        right = self.row('wcl_ptr:mid2_aoe:x', manifest()[8465]['code'])
        self.assertEqual(len(plans.choices([left, right])), 2)
        self.assertEqual(len(plans.choices([left, right], version=NS(current_build='12.2.0.71601', key='test', pk=None))), 1)

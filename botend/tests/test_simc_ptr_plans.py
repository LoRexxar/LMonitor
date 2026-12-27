"""PTR 方案身份、授权边界与历史快照。"""
import json
from types import SimpleNamespace as NS

from django.test import RequestFactory, TestCase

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
        self.assertFalse(candidates())
        self.pub.talents.remove(current)
        self.assertFalse(candidates())

    def test_workbench_excludes_scenes_and_only_confirmed_invalid_system_code(self):
        spec = 'demonhunter_devourer'
        code = 'CgcBAAAAAAAAAAAAAAAAAAAAAAAWmxMzMzMzMwMAAAAAAAMmthZGAAAAAAAAmxMMzMzMzMzMDzsYGjFZhZmZmtZbmZGADDAAzYwYGA'
        self.assertEqual(plans.digest(code), manifest()[5910]['original'])
        bad = SimcTalentString.objects.create(pk=816, name='歼灭者', spec=spec, talent=code,
            use_ptr=True, is_system=True, system_key='ptr_prepared:r:demonhunter_devourer:1')
        other = SimcReferencePublication.objects.create(spec_key=spec, use_ptr=True, is_published=True)
        other.talents.add(bad)
        scene = self.row('wcl_ptr:scene:1:first')
        self.pub.talents.add(scene)
        other.talents.add(scene)
        allowed = self.row('ptr_prepared:r:shaman_enhancement:1')
        own = self.row(None, owner=5)
        self.row(None, owner=6)

        def candidates(key=''):
            request = RequestFactory().get('/', {'spec': key, 'use_ptr': '1'})
            request.user = NS(id=5)
            rows = json.loads(SimcTalentStringCandidatesAPIView().get(request).content)['data']
            self.assertFalse(any(row.get('alias_ids') for row in rows))
            return [row['id'] for row in rows]

        self.assertCountEqual(candidates(), [allowed.pk, own.pk])
        self.assertFalse(candidates(spec))
        self.assertTrue(other.talents.filter(pk=816).exists())
        bad.talent = code.swapcase()
        bad.save(update_fields=['talent'])
        self.assertEqual(candidates(spec), [816])
        bad.spec, bad.talent = self.spec, code
        bad.save(update_fields=['spec', 'talent'])
        self.assertIn(816, candidates(self.spec))

    def test_workbench_exact_code_first_and_flattened_aliases(self):
        spec = 'deathknight_blood'
        left = 'CoPAAAAAAAAAAAAAAAAAAAAAAwMzyMzwMmZmhZbmZmmZZmZMzMAAAAAmhZmZmZMzYAAzMzMzAAAYgBmxiZssBYbAbAmxAAAMzAYA'
        right = 'CoPAAAAAAAAAAAAAAAAAAAAAAwMzyYGmxMzMMbzMz0MLzMjZmBAAAAwMMzMzMjZGDAYmZmZGAAADMwMWMjlNAbDYDwMGAAgZGwYA'

        def candidate(pk, code, key, apl=None):
            return SimcTalentString(pk=pk, spec=spec, talent=code, system_key=key,
                is_system=True, default_apl_id=apl, hero_talent_names=['萨莱因'])

        rows = [candidate(702, left, 'wcl_ptr:mid2_aoe:a'),
                candidate(810, left, 'ptr_prepared:now:b', 272),
                candidate(894, right, 'wcl_ptr:mid2_aoe:c', 272),
                candidate(900, right, 'generic'), candidate(701, left, 'ptr_prepared:old:b', 272)]

        def check(build='12.2.0.71601'):
            version = NS(current_build=build, key='test', pk=None)
            return {r.pk: r.alias_ids for r in plans.workbench_choices(rows, ptr=True,
                    revision='now', version=version)}

        self.assertEqual(check(), {810: [701, 702, 894, 900]})
        separate = {810: [701, 702], 894: [900]}
        self.assertEqual(check('other'), separate)
        rows[2].default_apl_id = 273
        self.assertEqual(check(), separate)
        rows[2].default_apl_id = 272
        rows[2].system_key = 'ptr_prepared:old:c'
        self.assertEqual(check(), {810: [701, 702], 900: [894]})

    def test_workbench_mixed_and_live_preserve_personal_and_exact_aliases(self):
        first = self.row('common:first')
        second = self.row('common:second')
        personal = self.row(None, owner=5)
        self.row(None, owner=6)
        SimcTalentString.objects.filter(pk__in=[first.pk, second.pk, personal.pk]).update(use_ptr=False)
        ptr = self.row('wcl_ptr:mid2_aoe:x')
        other = self.row('common:other')
        other.spec, other.use_ptr = 'shaman_elemental', False
        other.save()

        def candidates(flag):
            request = RequestFactory().get('/', {'use_ptr': flag})
            request.user = NS(id=5)
            rows = json.loads(SimcTalentStringCandidatesAPIView().get(request).content)['data']
            return {r['id']: r.get('alias_ids', []) for r in rows}

        self.assertEqual(candidates('1'), {ptr.pk: [first.pk, second.pk], personal.pk: [], other.pk: []})
        self.assertEqual(candidates('0'), {first.pk: [second.pk], personal.pk: [], other.pk: []})

    def test_zone_sample_does_not_imply_simulation_target(self):
        for hero, targets in [('邪痕枭雄', 8), ('鳞长', 8), ('祥和宗师', 8), ('山丘领主', 5)]:
            row = self.row('wcl_ptr:scene:17:' + plans.digest(hero), hero)
            row.name = f'{hero} · PTR Zone 66 {targets}T'
            row.hero_talent_names = [hero]
            row.save()
            self.pub.talents.add(row)
            self.assertEqual(talent_display_name(row), f'{hero} · WCL 区域 66（{targets} 目标） · 多目标参考')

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

    def test_report_and_panel_use_only_matching_published_scene_purpose(self):
        from botend.services.simc_benchmark_execution import _project_profile_labels
        from botend.services.simc_result_analysis import reference_report_context

        code = 'sample'
        row = self.row(f'wcl_ptr:scene:17:{plans.digest(code)}', code)
        self.pub.talents.add(row)
        for stale, usage in [('日志构建未知', '单体'), ('1场', '大秘境'), ('2场', '大秘境')]:
            row.name = '风暴使者 · PTR ' + usage
            row.snapshot_name = '风暴使者 · ' + stale
            row.save()
            payload = _build_talent_payload(row)
            self.assertIn(stale, payload['name'])
            task = NS(talent_version=NS(payload=payload), talent_string_id=row.pk)
            result = NS(task=task, talent_id=row.pk, talent=row, config=self.pub,
                        snapshot={}, scenario=None, profile=None, apl=None, dps=1)
            for targets in (1, 8):
                result.snapshot = {'simulation_params': {'desired_targets': targets}}
                context = reference_report_context(result, '', '')
                self.assertEqual(context['talent_code'], code)
                self.assertEqual(context['meta']['talent'], talent_display_name(row))
                self.assertIn(usage, context['meta']['talent'])
            self.assertEqual(_project_profile_labels([payload['name']], [dict(payload, _talent_id=row.pk)]),
                             [talent_display_name(row)])
            self.assertEqual(payload, _build_talent_payload(row))
        for key, value in [('spec', 'other'), ('talent', 'Sample')]:
            task.talent_version.payload = dict(payload, **{key: value})
            self.assertNotIn('大秘境', reference_report_context(result, '', '')['meta']['talent'])
        task.talent_version.payload = payload
        task.talent_string_id = row.pk + 1
        self.assertNotIn('大秘境', reference_report_context(result, '', '')['meta']['talent'])
        task.talent_string_id = row.pk
        self.pub.talents.remove(row)
        self.assertEqual(reference_report_context(result, '', '')['meta']['talent'], '风暴使者 · WCL · 场景模拟')
        self.assertNotIn('2场', _project_profile_labels([payload['name']], [dict(payload, _talent_id=row.pk)])[0])

    def test_log_source_is_not_the_simulation_target(self):
        for report, code, expected in [
            (8385, 'CcGAAAAAAAAAAAAAAAAAAAAAAAAAAAAgZmZ2YmZmZG2M2mZbGzMmZAAAAYJY2MMmZUzYWMzMzsMmhBAAAAAwADAAAAAwsNzyMLzssBmZAWYwAAYmBAD',
             'WCL 区域 66（5 目标） · 八目标'),
            (6000, 'C4PAAAAAAAAAAAAAAAAAAAAAAYzsNwAGwMsNgZBAAAAAAAAMjZmZsZMzMmhtx0MmZMLbmZGzMMzYMWGmZAAAmxYmZmBAYA2YmlZMA',
             'WCL 大秘境 · 单体'),
        ]:
            row = manifest()[report]
            self.assertEqual(plans.digest(code), row['original'])
            key = 'wcl_ptr:scene:17:' + row['original']
            self.assertEqual(plans.title(row['spec'], code, [], key, '日志 · 1场'), expected)
        singles = [r for r in manifest().values() if r['report'] in plans.LOG_REPORTS and r['targets'] == 1]
        self.assertEqual(len(singles), 4)
        for row in singles:
            key = plans.LEGACY + plans.digest(row['code'])
            self.assertEqual(plans.title(row['spec'], row['code'], [], key), 'WCL 大秘境 · 站内择优 · 单体')

    def test_four_verified_pairs_are_build_scoped(self):
        left = self.row('ptr_prepared:r:shaman_enhancement:1')
        right = self.row('wcl_ptr:mid2_aoe:x', manifest()[8465]['code'])
        self.assertEqual(len(plans.choices([left, right])), 2)
        self.assertEqual(len(plans.choices([left, right], version=NS(current_build='12.2.0.71601', key='test', pk=None))), 1)

"""隔离两服切换，复用真实结果索引和第一期试跑回执夹具。"""
from django.test import TestCase
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from botend.management.commands.switch_reference_schemes import switch, public_entries, originals
from botend.models import ReferenceScheme, SchemeScene, SchemeTrial
from botend.services import simc_schemes as svc, simc_scheme_publication as publication
from . import test_reference_schemes as base


class SchemeSwitchTest(TestCase):
    setUp = base.SchemeTests.setUp
    complete = base.SchemeTests.complete
    trial = base.SchemeTests.trial

    def apply(self):
        plan = switch('preview', self.user)
        return switch('apply', self.user, plan['confirm'])

    def test_exact_group_and_restore(self):
        before = originals()
        self.assertEqual(len(before), 2)
        with self.assertRaises(ValueError):
            switch('apply', self.user, '错误凭据')
        done = self.apply()
        self.assertEqual(ReferenceScheme.objects.get().slots.count(), 2)
        self.assertEqual(SchemeTrial.objects.count(), 2)
        self.assertTrue(switch('apply', self.user, done['confirm'])['active'])
        from unittest.mock import patch
        with (patch('django.db.models.query.QuerySet.select_for_update', side_effect=AssertionError('只读命令不能加写锁')),
              patch('django.core.cache.cache.set', side_effect=AssertionError('不允许写缓存')),
              patch('botend.services.simc_reference_cache._write_disk', side_effect=AssertionError('不允许写磁盘缓存'))):
            with CaptureQueriesContext(connection) as statements:
                self.assertTrue(switch('preview', self.user)['active'])
                self.assertTrue(switch('verify', self.user)['active'])
        for item in statements:
            self.assertIn(item['sql'].split()[0].upper(), {'SELECT', 'SAVEPOINT', 'RELEASE'})
        svc.index.refresh_configs()
        self.assertEqual(public_entries(), before)
        page = self.client.get(self.list_url)
        self.assertContains(page, '原装备')
        self.assertNotContains(page, 'take_')
        self.assertEqual(self.client.get(reverse('simc_reference_results')).status_code, 302)
        self.assertEqual(self.client.post(reverse('simc_reference_results'), {'action': 'generate'}).status_code, 405)
        with self.assertRaises(ValueError):
            svc.sim.enqueue_configs([self.config.pk], self.user.pk)
        switch('restore', self.user, done['restore'])
        self.assertFalse(ReferenceScheme.objects.exists())
        self.assertEqual(originals(), before)
        self.assertFalse(public_entries())

    def test_v1_and_changes(self):
        from botend.management.commands.switch_reference_schemes import inspect, insert
        _, groups = inspect(self.user)
        next(iter(groups.values()))[0].pop(self.other.scenario_id)
        first = ReferenceScheme.objects.get(pk=insert(self.user, groups)[0])
        done = self.apply()
        self.assertEqual(first.slots.get().current_id, self.old.pk)
        slot = SchemeScene.objects.get(current=self.other)
        attempt = self.trial(slot)
        publication.decide(slot, self.user, attempt.pk, 'adopt', 0, '采用')
        svc.index.refresh_configs()
        self.assertEqual(base.cmd.visible(), {self.old.pk, attempt.result_id})
        with self.assertRaises(ValueError):
            switch('restore', self.user, done['restore'])
        slot.refresh_from_db()
        publication.decide(slot, self.user, self.other.scheme_trial.pk, 'rollback', 1, '回退')
        self.assertEqual(base.cmd.visible(), {self.old.pk, self.other.pk})

    def test_retail_and_ptr(self):
        base.SchemeTests.test_live_source_is_scoped(self)
        before = originals()
        self.assertEqual(len(before), 3)
        self.apply()
        svc.index.refresh_configs()
        self.assertEqual(public_entries(), before)


    def test_shared_retail_source_and_query_budget(self):
        config = svc.index.Config.objects.create(spec_key=self.config.spec_key, use_ptr=False,
            settings=svc.sim.initialize_settings(use_ptr=False))
        config.settings.backend = self.config.backend
        config.settings.template = self.config.template
        config.settings.save()
        p, t, a = self.old.profile, self.old.talent, self.old.apl
        p.pk = t.pk = a.pk = None
        p.source = a.source = 'user'
        a.save()
        p.use_ptr = t.use_ptr = False
        t.default_apl = a
        p.save()
        t.save()
        pub = svc.index.SimcReferencePublication.objects.create(spec_key=config.spec_key, is_published=True)
        pub.profiles.add(p)
        pub.apls.add(a)
        pub.talents.add(t)
        scene = config.settings.scenarios.first()
        mocks = base.cmd.legacy_projection(self)
        for n in range(8):
            t.pk = None
            t.talent = 'C' + 'A'*51 + 'BCDEFGHI'[n]
            t.save()
            pub.talents.add(t)
            snap = svc.sim.snapshot(config, p, t, a, scene)
            task = svc.tasks.create_task(user_id=self.user.pk, name='同名', profile_id=p.pk, apl_id=a.pk,
                talent_string_id=t.pk, template_id=config.template_id, backend_id=config.backend_id,
                is_benchmark_task=True, benchmark_queue_priority=20, simulation_params=snap['simulation_params'])
            row = svc.index.Result.objects.create(config=config, scenario=scene, profile=p, talent=t, apl=a,
                requested_by_id=self.user.pk, task=task, snapshot=snap, status='submitted')
            self.complete(row)
        svc.index.refresh_configs()
        for mock in mocks:
            mock.stop()
        before = originals()
        with CaptureQueriesContext(connection) as queries:
            plan = switch('preview', self.user)
        self.assertEqual(plan['counts']['正式服新增方案'], 8)
        self.assertEqual(plan['counts']['新增双场方案'], 1)
        switch('apply', self.user, plan['confirm'])
        with CaptureQueriesContext(connection) as reads:
            self.assertEqual(public_entries(), before)
        with CaptureQueriesContext(connection) as refresh:
            svc.index.refresh_configs()
        print('两服十条，预演、读取、重建查询数', len(queries), len(reads), len(refresh))
        self.assertLess(len(queries), 55)
        self.assertLess(len(reads), 10)
        self.assertEqual(public_entries(), before)
        self.assertEqual(svc.visible(config).count(), 8)
        self.assertContains(self.client.get(reverse('simc_schemes')), '原装备')

    def test_missing_pointer_or_entry_fails_verification(self):
        self.assertFalse(public_entries())
        self.apply()
        slot = SchemeScene.objects.get(current=self.old)
        SchemeScene.objects.filter(pk=slot.pk).update(current=None)
        self.assertEqual(len(public_entries()), 1)
        with self.assertRaises(ValueError):
            switch('verify', self.user)
        SchemeScene.objects.filter(pk=slot.pk).update(current=self.old)
        svc.index.Entry.objects.filter(result=self.old).update(is_current=False)
        with self.assertRaises(ValueError):
            switch('verify', self.user)


class MissingHeroSwitchTest(TestCase):
    setUp = base.SchemeTests.setUp
    complete = base.SchemeTests.complete
    original_heroes = []

    def test_legacy_only_for_migration(self):
        from django.core.management import call_command, CommandError
        from django.contrib.auth.models import User
        with self.assertRaises(CommandError):
            call_command('single_reference_apl')
        actor = User.objects.create_superuser('操作员')
        plan = switch('preview', actor)
        self.assertEqual(plan['counts']['无英雄树记录'], 2)
        switch('apply', actor, plan['confirm'])
        slot = SchemeScene.objects.get(current=self.old)
        self.assertEqual(slot.scheme.author_id, self.user.pk)
        self.assertEqual(slot.versions.get().author_id, self.user.pk)
        self.assertEqual(slot.events.get().actor_id, actor.pk)
        self.assertContains(self.client.get(reverse('simc_scheme', args=[slot.scheme_id])), '原天赋缺少英雄树记录')
        svc.SimcSceneBatch.objects.filter(key='reference-schemes-cutover').update(coordinate={})
        self.assertEqual(len(public_entries()), 2)
        SchemeScene.objects.filter(pk=slot.pk).update(current=None)
        self.assertEqual(len(public_entries()), 1)


class ManifestPairTest(TestCase):
    def test_exact_manifest_only(self):
        from types import SimpleNamespace as Item
        from botend.management.commands.switch_reference_schemes import preset, group_histories
        rows = []
        for item in preset.manifest().values():
            if item['spec'] != 'warrior_fury':
                continue
            spec, tree, code = item['spec'], item['tree'], item['code']
            talent = Item(talent=code, system_key=preset.plan_key(spec, tree, code), owner_user_id=None,
                is_system=True, default_apl_id=item['apl'],
                hero_talent_names=[preset.scenes.HERO_SUBTREE_ID_TO_NAME[tree]])
            row = Item(pk=item['report'], config_id=1, config=Item(spec_key=spec, use_ptr=True),
                profile_id=item['profile'], profile=Item(source='ptr_prepared', SOURCE_PTR_PREPARED='ptr_prepared'),
                apl_id=item['apl'], apl=Item(source='ptr_prepared'), requested_by_id=1,
                scenario_id=item['scenario'], talent=talent, talent_id=item['talent'],
                selection=dict(batch=svc.release.REFERENCE, winner=True),
                snapshot=dict(simulation_params=dict(desired_targets=item['targets']), resources={'talent': code}))
            rows.append([(row, '正文')])
        groups, pairs = group_histories(rows)
        self.assertEqual((len(groups), len(pairs)), (2, 2))
        first = rows[0][0][0]
        first.requested_by_id = 2
        self.assertEqual(len(group_histories(rows)[1]), 1)
        first.requested_by_id = 1
        first.talent.talent += 'A'
        self.assertEqual(len(group_histories(rows)[1]), 1)
        first.talent.talent = first.talent.talent[:-1]
        first.talent.system_key = ''
        self.assertEqual(len(group_histories(rows)[1]), 1)

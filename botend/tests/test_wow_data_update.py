"""验证原位更新、分支隔离、旧 build 展示、失败回滚和持久化补偿。"""
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from html import escape
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch, Mock
from urllib.parse import parse_qs, urlsplit

import requests

from botend.tests.aggregation_cache_helpers import isolate_work_cache
from django.test import TestCase
from django.utils import timezone
from botend.models import (SeasonMeta, WowItemSnapshot, WowItemVariantSnapshot, WowTalentVersion,
                           WowTalentNodeMetadata, WowDataUpdateState, WowDataUpdateRun)
from botend.services import wow_data_update as update
from botend.services.wow_item_display import load_item_tooltip_metadata
from botend.wow.talents.default_versions import ensure_default_talent_versions
from botend.wow.talents.service import TalentBuildCodeService

OLD, NEW = '12.1.0.100', '12.1.0.101'


class UpdateSchedulingTests(TestCase):
    def setUp(self):
        isolate_work_cache(self)
        from botend.models import MonitorTask
        MonitorTask.objects.update(is_active=False)
        self.task = update.get_monitor_task()
        self.task.is_active = True
        self.task.last_scan_time = timezone.now()
        self.task.save()

    def test_default_is_daily_and_normal_worker_claims_update_at_midnight(self):
        from botend.plugin_sync import claim_next_monitor_task, monitor_default_wait_time
        self.assertEqual(monitor_default_wait_time(update.TASK_NAME), 86400)
        # Migration-created rows retain their operator interval; automatic
        # eligibility now follows the fixed midnight schedule instead.
        self.assertEqual(self.task.wait_time, 43200)
        from zoneinfo import ZoneInfo
        after = self.task.last_scan_time.astimezone(ZoneInfo('Asia/Shanghai')).replace(
            hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        before = after - timedelta(seconds=1)
        self.assertIsNone(claim_next_monitor_task(now=before, task_names=[update.TASK_NAME]))
        claimed = claim_next_monitor_task(now=after)
        self.assertEqual(claimed.pk, self.task.pk)
        self.assertTrue(claimed._monitor_task_is_long)
        self.assertIsNone(claim_next_monitor_task(now=after, task_names=[update.TASK_NAME]))

    def test_new_task_uses_central_nightly_default(self):
        self.task.delete()
        task = update.get_monitor_task()
        self.assertEqual(task.wait_time, 86400)
        self.assertIn('00:00', task.notes)

    def test_normal_task_can_run_while_update_is_leased(self):
        from botend.models import MonitorTask
        from botend.plugin_sync import claim_next_monitor_task
        now = self.task.last_scan_time + timedelta(days=1)
        normal = MonitorTask.objects.create(name='OtherMonitor', type=500, target='',
            is_active=True, wait_time=60, last_scan_time=now - timedelta(hours=1))
        claimed = claim_next_monitor_task(now=now, task_names=[update.TASK_NAME])
        self.assertEqual(claimed.pk, self.task.pk)
        self.assertEqual(claim_next_monitor_task(now=now).pk, normal.pk)

    def test_restart_preserves_administrator_interval(self):
        from botend.plugin_sync import sync_monitortasks_from_plugin_list
        from botend.controller.plugins.wow.WowDataVersionMonitor import WowDataVersionMonitor
        self.task.wait_time = 86400
        self.task.save(update_fields=['wait_time'])
        plugins = [None] * 37 + [WowDataVersionMonitor]
        sync_monitortasks_from_plugin_list(plugins, skip_indexes=set(range(37)))
        self.task.refresh_from_db()
        self.assertEqual(self.task.wait_time, 86400)

    def test_source_download_concurrency_is_bounded(self):
        from botend.services.journal_source import WagoJournalSource
        catalog = update.BranchCatalogSource('retail', NEW, Mock(), '.cache/unused-fixture')
        self.assertEqual(catalog.workers, 2)
        db2 = WagoJournalSource(NEW, '.cache/unused-fixture', max_workers=2)
        self.assertEqual(db2.max_workers, 2)

    def test_latest_xptr_product_uses_the_same_raidbots_directory_for_discovery_and_download(self):
        ptr, xptr = '12.1.7.71238', '12.2.0.71371'
        api = 'https://wago.tools/api/builds/latest'
        root = 'https://www.raidbots.com/static/data/xptr'
        responses = {api: {'wowt': {'product': 'wowt', 'version': ptr},
                           'wowxptr': {'product': 'wowxptr', 'version': xptr}},
                     f'{root}/metadata.json': {'environment': 'xptr', 'game': 'modern', 'wowBuild': xptr},
                     f'{root}/seasons.json': [{'active': True, 'shortName': 'mid3'}]}
        requested = []

        def get_json(_source, url):
            requested.append(url)
            return responses[url]

        with patch.object(update.CurrentGearCatalogSource, '_get_json', autospec=True, side_effect=get_json):
            observation = update.UpdateSource().discover('ptr')
            source = update.BranchCatalogSource('ptr', observation['build'], Mock(), '.cache/unused-fixture',
                                                product=observation['product'])
            source._get_json(f'{update.RAIDBOTS_LIVE_ROOT}/metadata.json')
            source._get_json(f'{update.RAIDBOTS_LIVE_ROOT}/seasons.json')
        self.assertEqual(observation['catalog_build'], xptr)
        self.assertEqual(requested, [api, f'{root}/metadata.json', f'{root}/metadata.json', f'{root}/seasons.json'])

    def test_mid3_catalog_levels(self):
        source = update.BranchCatalogSource('ptr', '12.2.0.71509', Mock(), '.cache/unused-fixture', product='wowxptr')

        def data(url):
            return {
                'metadata.json': {'wowBuild': '12.2.0.71509'},
                'seasons.json': [dict(active=True, shortName='mid3', id=40, name='Midnight Season 3')],
                'instances.json': [
                    dict(id=-1, type='mplus-chest'), dict(id=-2, type='delve-mid3'),
                    dict(id=-3, type='professionMidnightEpic'),
                    dict(id=-4, type='raid', name='Season 3 Raids', encounters=[dict(sourceInstanceId=5, id=6)]),
                ],
                'encounter-items.json': [
                    dict(id=237828, inventoryType=1, sources=[dict(instanceId=5, veryRare=True)]),
                    dict(id=18, inventoryType=1, sources=[dict(instanceId=-3)]),
                    dict(id=19, inventoryType=1, sources=[dict(instanceId=-2)]),
                ],
                'crafting.json': {},
            }.get(url.rsplit('/', 1)[-1], [])

        with patch.object(source, '_get_json', side_effect=data):
            crafted, delve, raid = source.build(include_wowhead=False)['items']
        self.assertEqual([v['item_level'] for v in raid['variants'] + crafted['variants']], [
            337, 341, 344, 347, 350, 354, 350, 354, 357, 360, 363, 367, 363, 367, 370, 373, 376, 380,
            350, 353, 356, 359, 363, 363, 366, 369, 372, 376])
        self.assertEqual(len(delve['variants']), 12)

    def test_daily_restart_waits_for_expiry_and_does_not_consume_another_daily_slot(self):
        from botend.models import MonitorTaskLease
        from botend.plugin_sync import claim_next_monitor_task, complete_monitor_task_lease

        begin = self.task.last_scan_time + timedelta(days=1)
        initial = claim_next_monitor_task(now=begin, lease_owner='old', lease_seconds=600)
        run = WowDataUpdateRun.objects.create(branch='retail', build=NEW, started_at=begin + timedelta(seconds=1))
        self.assertIsNone(claim_next_monitor_task(now=begin + timedelta(minutes=9), lease_owner='waiting'))
        replacement = claim_next_monitor_task(now=begin + timedelta(minutes=10), lease_owner='new')
        self.assertEqual(replacement.pk, initial.pk)
        self.assertEqual(replacement._wow_data_resume_since, begin)
        self.assertEqual(replacement.last_scan_time, begin)
        self.assertEqual(MonitorTaskLease.objects.get(task=initial).owner, 'new')
        self.assertFalse(complete_monitor_task_lease(initial.pk, 'old', now=begin + timedelta(minutes=11)))
        run.status = 'published'
        run.save(update_fields=['status'])
        self.assertTrue(complete_monitor_task_lease(initial.pk, 'new', now=begin + timedelta(minutes=11)))
        self.assertIsNone(claim_next_monitor_task(now=begin + timedelta(hours=1)))

    def test_update_waits_for_shared_capacity_without_a_dedicated_worker(self):
        from botend.models import MonitorTask, MonitorTaskLease
        from botend.plugin_sync import claim_next_monitor_task, claim_monitor_task, release_monitor_task_lease
        now = self.task.last_scan_time + timedelta(days=1)
        shorts = [MonitorTask.objects.create(name='PortalPostMonitor', type=500+i,
            target=str(i), is_active=True, wait_time=60,
            last_scan_time=now-timedelta(hours=1)) for i in range(3)]
        for task in shorts:
            MonitorTaskLease.objects.create(task=task, owner='short', claimed_at=now,
                expires_at=now+timedelta(hours=1))
        self.assertIsNone(claim_next_monitor_task(now=now))
        self.assertIsNone(claim_monitor_task(self.task.pk, now=now))
        self.assertTrue(release_monitor_task_lease(shorts[0].pk, 'short'))
        MonitorTask.objects.filter(pk=shorts[0].pk).update(last_scan_time=now)
        claimed = claim_next_monitor_task(now=now)
        self.assertEqual(claimed.pk, self.task.pk)
        self.assertTrue(claimed._monitor_task_is_long)
        self.assertEqual(MonitorTaskLease.objects.count(), 3)


class IncrementalUpdateTests(TestCase):
    def setUp(self):
        isolate_work_cache(self)
        self.season = SeasonMeta.objects.create(season_key='增量测试', season_name='测试',
            is_active=True, mplus_zone_id=1, raid_zone_id=2, game_build=OLD,
            gear_batch_key='stable', gear_sync_status='ready')
        self.item = WowItemSnapshot.objects.create(item_id=123, name='测试装备', name_zh='原装备',
            icon='inv_helmet_01', catalog_type='equipment', inventory_type=1,
            item_class_id=4, item_subclass_id=4, slot_key='head', allowable_class_mask=-1)
        self.variant = WowItemVariantSnapshot.objects.create(item=self.item, season=self.season,
            batch_key='stable', game_build=OLD, variant_key='raid-hero-1', variant_type='drop_equipment',
            item_level=300, upgrade_track='hero', compatible_slots=['head'], stats_json={'strength': 20})
        self.ptr = WowItemVariantSnapshot.objects.create(item=self.item, season=self.season,
            batch_key='stable', game_build=OLD, variant_key='ptr:raid-hero-1', variant_type='drop_equipment',
            item_level=300, upgrade_track='hero', compatible_slots=['head'], stats_json={'strength': 90},
            data_branch='ptr', metadata={'ptr_preview': True})
        self.talent, _ = WowTalentVersion.objects.update_or_create(key='retail', defaults={
            'branch': 'retail', 'current_build': OLD, 'is_active': True, 'status': 'active',
            'is_default_simulator': True, 'label': '原天赋'})
        self.node = WowTalentNodeMetadata.objects.create(talent_version=self.talent,
            class_name='Warrior', spec_name='Fury', tree_type='spec', node_id=10, spell_id=20,
            name_zh='原天赋', description_zh='原描述', icon='spell_01', source='db2_backfill')
        self.source = Mock()
        self.source.discover.return_value = NEW
        self.source.prepare.side_effect = self.bundle
        self.stage = patch.object(update, 'prepare_talent_version', side_effect=self.candidate)
        self.stage.start()
        self.addCleanup(self.stage.stop)
        self.projections = patch.object(update, 'refresh_projections', side_effect=lambda state:
            WowDataUpdateState.objects.filter(pk=state.pk).update(projections_pending=False))
        self.projections.start()
        self.addCleanup(self.projections.stop)

    def bundle(self, branch, build, run, heartbeat):
        item = update.item_payload(self.item)
        item['name_zh'] = '新装备' if branch == 'retail' else '测试服装备'
        row = update.variant_payload(self.variant)
        row['metadata'] = {'data_branch': branch, 'ptr_preview': branch == 'ptr'}
        row['stats'] = {'strength': 30}
        if branch != 'retail':
            row['key'] = branch + ':' + row['key']
        item['variants'] = [row]
        return {'catalog': {'game_build': build, 'items': [item], 'rules': {}}, 'season_id': self.season.pk,
                'previous_batch': 'stable', 'dump_dir': '.cache/test', 'identities': [], 'activations': []}

    def candidate(self, bundle, branch, build, heartbeat):
        node = WowTalentNodeMetadata(class_name='Warrior', spec_name='Fury', tree_type='spec',
            node_id=10, spell_id=20, name_zh='新天赋', description_zh='新描述', icon='spell_02', source='db2_backfill')
        return SimpleNamespace(branch=branch, label='新天赋版本', major_version='.'.join(build.split('.')[:3]), current_build=build,
            source_dir=bundle['dump_dir'], granted_entries_json={'build': build, 'specs': {}}, _prepared_nodes=[node])

    def run_update(self, branches=('retail',)):
        return update.sync_game_data(branches=branches, source=self.source)

    def test_real_source_excludes_benchmark_supplement_but_still_rejects_invalid_drop(self):
        from contextlib import ExitStack
        from tempfile import TemporaryDirectory
        benchmark = WowItemVariantSnapshot.objects.create(
            item=self.item, season=self.season, batch_key='stable', game_build=OLD,
            variant_key='benchmark-123-298', variant_type='drop_equipment', item_level=298,
            compatible_slots=['head'], stats_json={'strength': 15},
            source_json=[{'type': 'benchmark'}], metadata={'benchmark_candidate': True})
        # Match an already-published catalog: central effect references are
        # initialized independently of the source-selection behavior under test.
        from botend.services.wow_item_effects import sync_central_effects
        sync_central_effects(season=self.season, item_ids=[self.item.item_id], notify=False)
        before = WowItemVariantSnapshot.objects.filter(pk=benchmark.pk).values().get()
        source = update.UpdateSource()
        with TemporaryDirectory() as root, ExitStack() as stack:
            stack.enter_context(self.settings(BASE_DIR=root))
            build_source = stack.enter_context(patch.object(update.BranchCatalogSource, 'build',
                side_effect=lambda **kwargs: deepcopy(self.bundle('retail', NEW, None, None)['catalog'])))
            enrich = stack.enter_context(patch.object(update.BranchCatalogSource, '_enrich_wowhead'))
            stack.enter_context(patch.object(source, 'facts', return_value=([], [])))
            stack.enter_context(patch.object(source, 'talents', return_value=root))
            stack.enter_context(patch.object(source, 'talent_display'))
            stack.enter_context(patch('botend.services.item_loot_specializations.prepare_specializations', return_value={}))
            run = WowDataUpdateRun.objects.create(branch='retail', build=NEW)
            bundle = source.prepare('retail', NEW, run, lambda: None)
            keys = {v['key'] for item in bundle['catalog']['items'] for v in item['variants']}
            self.assertNotIn(benchmark.variant_key, keys)
            self.assertEqual(enrich.call_args.args[0], [])
            self.assertEqual(update.validate_catalog(bundle, 'retail', NEW)['blocking_errors'], [])
            self.source.prepare.side_effect = lambda *args: bundle
            self.run_update()
            self.assertEqual(WowItemVariantSnapshot.objects.filter(pk=benchmark.pk).values().get(), before)
            # A benchmark-looking key is not provenance; genuine invalid drops still fail.
            self.variant.upgrade_track = ''
            self.variant.variant_key = 'benchmark-looking-real-drop'
            for metadata in ({}, {'benchmark_candidate': False},
                             {'benchmark_candidate': 'true'}, {'benchmark_candidate': 1}):
                with self.subTest(metadata=metadata):
                    self.variant.metadata = metadata
                    self.variant.save()
                    bundle = source.prepare('retail', NEW, run, lambda: None)
                    with self.assertRaisesMessage(ValueError, '不属于勇士、英雄或神话轨道'):
                        update.validate_catalog(bundle, 'retail', NEW)
            build_source.assert_called_once_with(season_key=self.season.season_key)

    def test_restart_reconciles_running_only_after_exclusive_claim(self):
        from botend.models import MonitorTaskLease, MonitorTaskLeaseLost
        task = update.get_monitor_task()
        state = WowDataUpdateState.objects.create(branch='ptr', published_build=OLD,
            revision=3, status='preparing', report={'last_good': True}, projections_pending=True)
        stale = WowDataUpdateRun.objects.create(branch='ptr', build=NEW)
        published = WowDataUpdateRun.objects.create(branch='ptr', build=OLD, status='published')
        MonitorTaskLease.objects.update_or_create(task=task, defaults={
            'owner': 'active-worker', 'claimed_at': timezone.now(),
            'expires_at': timezone.now() + timedelta(hours=1)})
        with self.assertRaises(MonitorTaskLeaseLost):
            self.run_update()
        stale.refresh_from_db()
        self.assertEqual(stale.status, 'running')
        # Expiration, not the run's age, makes takeover possible.
        MonitorTaskLease.objects.filter(task=task).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.run_update()
        stale.refresh_from_db()
        published.refresh_from_db()
        state.refresh_from_db()
        self.assertEqual(stale.status, 'interrupted')
        self.assertIsNotNone(stale.finished_at)
        self.assertEqual(published.status, 'published')
        self.assertEqual((state.published_build, state.revision, state.report), (OLD, 3, {'last_good': True}))
        self.assertTrue(state.projections_pending)
        self.assertEqual(state.status, 'interrupted')
        self.assertFalse(WowDataUpdateRun.objects.filter(status='running').exists())
        self.assertEqual(self.run_update()['retail']['status'], 'unchanged')

    def test_lost_owner_cannot_rewrite_reconciled_run(self):
        from botend.models import MonitorTaskLease, MonitorTaskLeaseLost
        def stolen(*args):
            task = update.get_monitor_task()
            MonitorTaskLease.objects.filter(task=task).update(owner='replacement')
            WowDataUpdateRun.objects.filter(status='running').update(status='interrupted', error='reconciled')
            raise ValueError('old worker failed late')
        self.source.prepare.side_effect = stolen
        with self.assertRaises(MonitorTaskLeaseLost):
            self.run_update()
        run = WowDataUpdateRun.objects.get()
        self.assertEqual((run.status, run.error), ('interrupted', 'reconciled'))

    def test_lost_owner_after_source_return_cannot_write_control_state(self):
        from botend.models import MonitorTaskLease, MonitorTaskLeaseLost
        for phase in ('discover', 'prepare'):
            with self.subTest(phase=phase):
                WowDataUpdateRun.objects.all().delete()
                WowDataUpdateState.objects.all().delete()
                MonitorTaskLease.objects.all().delete()
                state = WowDataUpdateState.objects.create(branch='retail', published_build=OLD)
                expected = {}
                def stolen(*args):
                    result = NEW if phase == 'discover' else self.bundle(*args)
                    MonitorTaskLease.objects.filter(task=update.get_monitor_task()).update(owner='replacement')
                    WowDataUpdateState.objects.filter(pk=state.pk).update(status='ready', revision=9)
                    WowDataUpdateRun.objects.filter(status='running').update(
                        status='interrupted', report={'replacement': True}, error='reconciled')
                    expected['state'] = WowDataUpdateState.objects.filter(pk=state.pk).values().get()
                    expected['runs'] = list(WowDataUpdateRun.objects.values())
                    return result
                self.source.discover.side_effect = stolen if phase == 'discover' else None
                self.source.prepare.side_effect = stolen if phase == 'prepare' else self.bundle
                with self.assertRaises(MonitorTaskLeaseLost):
                    self.run_update()
                self.assertEqual(WowDataUpdateState.objects.filter(pk=state.pk).values().get(), expected['state'])
                self.assertEqual(list(WowDataUpdateRun.objects.values()), expected['runs'])
                self.assertEqual(MonitorTaskLease.objects.get().owner, 'replacement')

    def test_reconciliation_requires_live_owner_and_preserves_published_state(self):
        from botend.models import MonitorTaskLease, MonitorTaskLeaseLost
        task = update.claim_monitor_task(update.get_monitor_task().pk)
        state = WowDataUpdateState.objects.create(branch='ptr', published_build=OLD,
            status='ready', revision=3, report={'last_good': True}, projections_pending=True)
        stale = WowDataUpdateRun.objects.create(branch='ptr', build=NEW, report={'stage': 'download'})
        before = WowDataUpdateState.objects.filter(pk=state.pk).values().get()
        lease = MonitorTaskLease.objects.get(task=task)
        for owner, expires in (('other-owner', lease.expires_at),
                               (task._monitor_task_lease_owner, timezone.now() - timedelta(seconds=1))):
            MonitorTaskLease.objects.filter(pk=lease.pk).update(owner=owner, expires_at=expires)
            with self.assertRaises(MonitorTaskLeaseLost):
                update.reconcile_interrupted_runs(task)
            stale.refresh_from_db()
            self.assertEqual(stale.status, 'running')
        MonitorTaskLease.objects.filter(pk=lease.pk).update(owner=task._monitor_task_lease_owner,
                                                           expires_at=lease.expires_at)
        update.reconcile_interrupted_runs(task)
        stale.refresh_from_db()
        self.assertEqual((stale.status, stale.report), ('interrupted', {'stage': 'download'}))
        finished = stale.finished_at
        update.reconcile_interrupted_runs(task)
        stale.refresh_from_db()
        self.assertEqual(stale.finished_at, finished)
        self.assertEqual(WowDataUpdateState.objects.filter(pk=state.pk).values().get(), before)

    def test_replaces_rows_in_place_and_keeps_other_branch(self):
        old_node_id, old_version_id = self.node.pk, self.talent.pk
        self.run_update()
        self.variant.refresh_from_db()
        self.ptr.refresh_from_db()
        self.node.refresh_from_db()
        self.talent.refresh_from_db()
        self.season.refresh_from_db()
        self.assertEqual((self.variant.stats_json, self.variant.game_build), ({'strength': 30}, NEW))
        self.assertEqual(self.ptr.stats_json, {'strength': 90})
        self.assertEqual(WowItemVariantSnapshot.objects.count(), 2)
        self.assertEqual(self.season.gear_batch_key, 'stable')
        self.assertEqual((self.node.pk, self.node.description_zh), (old_node_id, '新描述'))
        self.assertEqual((self.talent.pk, self.talent.current_build), (old_version_id, NEW))
        self.assertFalse(WowTalentVersion.objects.filter(status='staging').exists())

    def test_removed_node_is_deleted_and_returning_node_is_current(self):
        stale = WowTalentNodeMetadata.objects.create(talent_version=self.talent,
            class_name='Warrior', spec_name='Fury', tree_type='spec', node_id=9991,
            spell_id=9992, name_zh='旧节点', source='db2_backfill')
        self.run_update()
        self.assertFalse(WowTalentNodeMetadata.objects.filter(pk=stale.pk).exists())
        self.assertFalse(WowTalentNodeMetadata.all_objects.filter(pk=stale.pk).exists())
        original = self.candidate
        def restored(*args):
            version = original(*args)
            returning = WowTalentNodeMetadata(class_name='Warrior', spec_name='Fury', tree_type='spec',
                node_id=9991, spell_id=9992, name_zh='恢复节点', source='db2_backfill')
            version._prepared_nodes.append(returning)
            return version
        self.source.discover.return_value = '12.1.0.99999'
        with patch.object(update, 'prepare_talent_version', side_effect=restored):
            self.run_update()
        self.assertTrue(WowTalentNodeMetadata.objects.get(node_id=9991).is_current)

    def test_real_central_publish_invalidates_changed_identity_without_history(self):
        import tempfile
        from pathlib import Path
        from botend.services import spec_stats_snapshot as snapshot, spec_aggregation_cache as cache
        from botend.services.stats_talent_references import _catalog
        from botend.services.simc_benchmark_result_snapshot import _write
        _, catalog = _catalog('Warrior', 'Fury', self.talent.pk, ids=[self.node.pk])
        detail = {'dungeon_id': 1, 'boss_id': 1, 'sample_size': 100, 'talent_popularity_tree': {
            'metadata_version_id': self.talent.pk, 'render_model': {
                'tree_set': {'class_name': 'Warrior', 'spec_name': 'Fury'},
                'selection': {**catalog[0][1], 'count': 100, 'points': 1}}}}
        # 提供可引用的真实资料，确保用例确实跨越文件到中央数据库的边界。
        self.node.description_zh = '更新前属于旧技能的说明。' * 30
        self.node.save(update_fields=['description_zh'])
        detail['talent_popularity_tree']['render_model']['selection']['description_zh'] = self.node.description_zh
        original_candidate = self.candidate
        def replacement(*args):
            version = original_candidate(*args)
            version._prepared_nodes[0].talent_id = 9001
            version._prepared_nodes[0].spell_id = 9002
            return version
        update.prepare_talent_version.side_effect = replacement
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / '1/Warrior/Fury'
            for module, payload in [('dungeon', {'dungeons': [detail]}),
                                    ('raid', {'zone_groups': [{'bosses': [detail]}]})]:
                snapshot.publish_projection(root / f'{module}.json', payload, _write)
            cache.save_work(1, 'identity:central', 'v1', detail)
            self.assertEqual(self.run_update()['retail']['status'], 'published')
            self.node.refresh_from_db()
            self.assertEqual(self.node.spell_id, 9002)
            self.assertTrue(self.node.is_current)
            current = WowTalentNodeMetadata.objects.get(talent_version=self.talent, node_id=10)
            self.assertEqual(current.pk, self.node.pk)
            self.assertEqual((current.talent_id, current.spell_id), (9001, 9002))
            self.assertTrue(snapshot.read_projection(root / 'dungeon.json', 'dungeon-1')['_stats_refresh_required'])
            self.assertTrue(snapshot.read_projection(root / 'raid.json', 'raid-5-1')['_stats_refresh_required'])
            self.assertIsNone(cache.load_work(1, 'identity:central', 'v1'))
            # 再发布同一身份不得挑到旧退役行，也不能按每日更新重复复制资料。
            self.source.discover.return_value = '12.1.0.99999'
            from django.db import connection
            from django.test.utils import CaptureQueriesContext
            with CaptureQueriesContext(connection) as queries:
                self.run_update()
            writes = [q['sql'] for q in queries if 'wow_talent_node_metadata' in q['sql']
                      and q['sql'].lstrip().upper().startswith(('UPDATE', 'DELETE', 'INSERT'))]
            self.assertEqual(writes, [])
            self.assertEqual(WowTalentNodeMetadata.objects.get(talent_version=self.talent, node_id=10).pk, current.pk)
            self.assertEqual(WowTalentNodeMetadata.all_objects.filter(talent_version=self.talent, node_id=10).count(), 1)

    def test_unchanged_does_not_download_or_write_again(self):
        self.run_update()
        self.source.prepare.reset_mock()
        self.assertEqual(self.run_update()['retail']['status'], 'unchanged')
        self.source.prepare.assert_not_called()
        self.assertEqual(WowDataUpdateRun.objects.count(), 1)

    def test_successful_publish_remembers_previous_source_without_losing_it_on_retry(self):
        self.talent.source_dir = '.cache/原来源'
        self.talent.save(update_fields=['source_dir'])
        self.run_update()
        state = WowDataUpdateState.objects.get(branch='retail')
        self.assertEqual(state.report['talent_sources'], {
            'current': '.cache/test', 'previous': '.cache/原来源'})
        self.source.discover.return_value = {'build': NEW, 'data_schema': '补采'}
        self.run_update()
        state.refresh_from_db()
        self.assertEqual(state.report['talent_sources']['previous'], '.cache/原来源')

    def test_failed_publish_never_replaces_previous_source_history(self):
        self.run_update()
        state = WowDataUpdateState.objects.get(branch='retail')
        before = state.report['talent_sources']
        self.source.discover.return_value = '12.1.0.99999'
        with patch.object(WowTalentVersion, 'save', side_effect=ValueError('发布中断')):
            with self.assertRaisesMessage(ValueError, '发布中断'):
                self.run_update()
        state.refresh_from_db()
        self.assertEqual(state.report['talent_sources'], before)

    def test_incomplete_update_retains_all_current_data_and_retries(self):
        self.source.prepare.side_effect = ValueError('上游装备仍未更新')
        with self.assertRaisesMessage(ValueError, '上游装备仍未更新'):
            self.run_update()
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.game_build, OLD)
        self.assertEqual(WowDataUpdateState.objects.get(branch='retail').published_build, '')
        self.source.prepare.side_effect = self.bundle
        self.run_update()
        self.assertEqual(WowDataUpdateState.objects.get(branch='retail').published_build, NEW)

    def test_new_collection_fields_refresh_same_build_once(self):
        self.source.discover.return_value = {'build': NEW, 'catalog_build': NEW}
        self.run_update()
        self.source.prepare.reset_mock()
        self.source.discover.return_value = {'build': NEW, 'catalog_build': NEW,
                                             'data_schema': 'loot-specializations-1'}
        self.run_update()
        self.source.prepare.assert_called_once()
        self.assertEqual(WowItemSnapshot.objects.filter(item_id=123).count(), 1)
        self.source.prepare.reset_mock()
        self.assertEqual(self.run_update()['retail']['status'], 'unchanged')
        self.source.prepare.assert_not_called()

    def test_failure_after_equipment_write_rolls_back_equipment_and_talents(self):
        with patch.object(WowTalentVersion, 'save', side_effect=ValueError('发布失败')):
            with self.assertRaisesMessage(ValueError, '发布失败'):
                self.run_update()
        self.variant.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(self.variant.stats_json, {'strength': 20})
        self.assertEqual(self.item.name_zh, '原装备')
        self.assertEqual(WowDataUpdateState.objects.get(branch='retail').revision, 0)

    def test_ptr_does_not_overwrite_retail_fields_or_version(self):
        self.run_update(('ptr',))
        self.item.refresh_from_db()
        self.variant.refresh_from_db()
        self.ptr.refresh_from_db()
        self.assertEqual(self.item.name_zh, '原装备')
        self.assertEqual(self.item.metadata['branch_display']['ptr']['name_zh'], '测试服装备')
        self.assertEqual(self.variant.stats_json, {'strength': 20})
        self.assertEqual(self.ptr.stats_json, {'strength': 30})
        self.assertEqual(WowTalentVersion.objects.get(key='retail').current_build, OLD)

    def test_old_display_build_reads_current_branch_after_update(self):
        self.run_update()
        item = load_item_tooltip_metadata([{'item_id': 123, 'item_level': 300, 'game_build': OLD}])[0]
        self.assertEqual(item['stats_game_build'], NEW)
        self.assertEqual(item['variant_id'], self.variant.pk)

    def test_queue_failure_is_retried_without_republishing(self):
        with patch.object(update, 'refresh_projections', side_effect=OSError('队列暂不可用')):
            with self.assertRaisesMessage(ValueError, '队列暂不可用'):
                self.run_update()
        self.assertEqual(WowDataUpdateRun.objects.get().status, 'published')
        self.assertTrue(WowDataUpdateState.objects.get(branch='retail').projections_pending)
        self.source.prepare.reset_mock()
        self.run_update()
        self.source.prepare.assert_not_called()
        self.assertFalse(WowDataUpdateState.objects.get(branch='retail').projections_pending)

    def test_bootstrap_does_not_reset_current_version(self):
        self.run_update()
        ensure_default_talent_versions(WowTalentVersion)
        self.talent.refresh_from_db()
        self.assertEqual(self.talent.label, '新天赋版本')
        self.assertEqual(self.talent.current_build, NEW)

    def test_cache_key_changes_without_changing_stable_key(self):
        before = TalentBuildCodeService._version_cache_key(version_key='retail')
        self.run_update()
        after = TalentBuildCodeService._version_cache_key(version_key='retail')
        self.assertNotEqual(before, after)
        self.assertEqual(before[0], after[0])

    def test_candidate_requires_matching_catalog_build(self):
        with self.assertRaisesMessage(ValueError, '与目标构建'):
            update.BranchCatalogSource._resolve_catalog_build(NEW, OLD)
        self.assertEqual(update.BranchCatalogSource._resolve_catalog_build(NEW, NEW), (NEW, 'aligned'))

    def test_catalog_lag_keeps_retail_publication_and_reaches_ptr(self):
        old, retail_build, ptr_build = '12.1.7.71319', '12.1.7.71401', '12.2.0.71371'
        state = WowDataUpdateState.objects.create(branch='retail', published_build=old, status='ready',
                                                  revision=6, report={'current': True})
        self.source.discover.side_effect = [{'build': retail_build, 'catalog_build': old, 'product': 'wow'},
                                            {'build': ptr_build, 'catalog_build': ptr_build, 'product': 'wowxptr'}]
        result = self.run_update(('retail', 'ptr'))
        self.assertEqual(result['retail']['status'], 'catalog_pending')
        self.assertEqual(result['ptr']['status'], 'published')
        self.source.prepare.assert_called_once()
        self.assertEqual(self.source.prepare.call_args.args[:2], ('ptr', ptr_build))
        self.assertEqual(self.source.prepare.call_args.args[2]._source_product, 'wowxptr')
        self.assertFalse(WowDataUpdateRun.objects.filter(branch='retail').exists())
        state.refresh_from_db()
        self.assertEqual((state.published_build, state.revision, state.report), (old, 6, {'current': True}))

    def test_resume_processes_unfinished_branch_without_repeating_terminal_runs(self):
        from botend.models import MonitorTask
        from botend.plugin_sync import claim_next_monitor_task, complete_monitor_task_lease
        from zoneinfo import ZoneInfo

        MonitorTask.objects.update(is_active=False)
        task = update.get_monitor_task()
        begin = timezone.now().astimezone(ZoneInfo('Asia/Shanghai')).replace(hour=1, minute=13, second=0, microsecond=0)
        task.is_active = True
        task.last_scan_time = begin - timedelta(days=1)
        task.save(update_fields=['last_scan_time', 'is_active'])
        claim_next_monitor_task(now=begin, lease_owner='old', lease_seconds=600)
        row = WowDataUpdateRun.objects.create(branch='ptr', build=NEW, started_at=begin + timedelta(minutes=1))
        for branch, status in (('retail', 'published'), ('beta', 'failed')):
            WowDataUpdateRun.objects.create(branch=branch, build=NEW, status=status,
                                            started_at=begin + timedelta(seconds=5))
        resume_at = begin + timedelta(minutes=11)
        with patch.object(update.timezone, 'now', return_value=resume_at):
            recovered = claim_next_monitor_task(now=resume_at, lease_owner='new')
            result = update.sync_game_data(monitor_task=recovered, branches=('retail', 'ptr', 'beta'),
                                         source=self.source)
            self.assertTrue(complete_monitor_task_lease(task.pk, 'new'))
        row.refresh_from_db()
        self.assertEqual(row.status, 'interrupted')
        self.assertEqual(set(result), {'ptr'})
        self.source.discover.assert_called_once_with('ptr')

    def test_missing_fields_preserve_current_values_and_retry(self):
        def partial(*args):
            bundle = self.bundle(*args)
            bundle['catalog']['items'][0]['variants'][0].update(stats={}, effects=[])
            return bundle
        self.source.prepare.side_effect = partial
        self.run_update()
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stats_json, {'strength': 20})
        self.assertEqual(WowDataUpdateState.objects.get(branch='retail').status, 'partial')
        self.source.prepare.side_effect = self.bundle
        self.run_update()
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stats_json, {'strength': 30})

    def test_old_build_does_not_hide_data_even_before_first_sync(self):
        result = load_item_tooltip_metadata([{'item_id': 123, 'item_level': 300, 'game_build': '1.0.0.1'}])[0]
        self.assertEqual(result['variant_id'], self.variant.pk)

    def test_loot_specialization_updates_are_scoped_to_branch(self):
        from botend.services.journal_loot import enrich_loot_specializations
        def with_specs(*args):
            bundle = self.bundle(*args)
            bundle['catalog']['items'][0]['loot_spec_ids'] = [65]
            return bundle
        self.source.prepare.side_effect = with_specs
        self.run_update(('ptr',))
        ptr = enrich_loot_specializations([{'item_id': 123}], 'ptr')[0]
        retail = enrich_loot_specializations([{'item_id': 123}], 'retail')[0]
        self.assertEqual(ptr['eligible_specs'], ['Paladin:Holy'])
        self.assertFalse(retail['eligible_specs'])

    def test_three_slots_cross_release_updates_and_stale_source(self):
        from botend.wow.talents.versioning import TalentVersionResolver
        ensure_default_talent_versions(WowTalentVersion)
        ids = dict(WowTalentVersion.objects.filter(key__in=update.BRANCHES).values_list('key', 'pk'))
        for branch, build in [('retail', '12.2.0.80000'), ('ptr', '12.3.0.81000'),
                              ('beta', '13.0.0.90000'), ('retail', '13.0.0.90001'),
                              ('retail', '12.9.0.90002')]:
            with self.subTest(branch=branch, build=build):
                before = dict(WowTalentVersion.objects.exclude(key=branch).values_list('key', 'current_build'))
                self.source.discover.return_value = build
                self.run_update((branch,))
                self.assertEqual(WowTalentVersion.objects.get(key=branch).current_build, build)
                self.assertEqual(dict(WowTalentVersion.objects.exclude(key=branch).values_list('key', 'current_build')), before)
        self.assertEqual(dict(WowTalentVersion.objects.filter(key__in=update.BRANCHES).values_list('key', 'pk')), ids)
        self.assertEqual([v.key for v in TalentVersionResolver.list_active()], ['retail', 'ptr', 'beta'])
        self.assertEqual(TalentVersionResolver.resolve('beta').branch, 'beta')
        self.assertEqual(TalentVersionResolver.resolve().key, 'retail')
        ensure_default_talent_versions(WowTalentVersion)
        ensure_default_talent_versions(WowTalentVersion)
        self.assertEqual(WowTalentVersion.objects.get(key='retail').current_build, '12.9.0.90002')
        self.source.discover.return_value = OLD
        self.source.prepare.reset_mock()
        with self.assertRaisesMessage(ValueError, '旧构建'):
            self.run_update()
        self.source.prepare.assert_not_called()
        self.assertEqual(WowTalentVersion.objects.get(key='retail').current_build, '12.9.0.90002')

    def test_mismatched_candidate_branch_fails_without_publication(self):
        def wrong(*args):
            version = self.candidate(*args)
            version.branch = 'beta'
            return version
        update.prepare_talent_version.side_effect = wrong
        with self.assertRaisesMessage(ValueError, '分支'):
            self.run_update()
        self.talent.refresh_from_db()
        self.assertEqual(self.talent.current_build, OLD)
        self.assertEqual(WowDataUpdateState.objects.get(branch='retail').revision, 0)

    def test_beta_is_separate_from_retail_and_ptr(self):
        self.run_update(('beta',))
        beta = WowItemVariantSnapshot.objects.get(data_branch='beta')
        self.assertEqual(beta.item_id, self.variant.item_id)
        self.assertNotIn(beta.pk, (self.variant.pk, self.ptr.pk))
        self.assertEqual(WowItemVariantSnapshot.objects.count(), 3)

    def test_lost_lease_cannot_publish(self):
        from botend.models import MonitorTaskLease, MonitorTaskLeaseLost
        publish = update.publish
        def stolen(bundle, version, state, run, task):
            MonitorTaskLease.objects.filter(task=task).update(owner='replacement')
            return publish(bundle, version, state, run, task)
        with patch.object(update, 'publish', side_effect=stolen) as attempted:
            with self.assertRaises(MonitorTaskLeaseLost):
                self.run_update()
        attempted.assert_called_once()
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stats_json, {'strength': 20})
        self.assertEqual(WowDataUpdateState.objects.get(branch='retail').revision, 0)
        self.assertEqual(MonitorTaskLease.objects.get().owner, 'replacement')

    def test_publish_defers_exclusive_lease_lock_until_final_fence_and_rolls_back_on_mid_publish_loss(self):
        from botend.models import MonitorTaskLease, MonitorTaskLeaseLost
        from botend.services import wow_spell_display

        events = []
        original_assert = update.assert_lease
        original_apply = update.apply_prepared_talent_version
        original_sync = wow_spell_display.sync_spell_display

        def traced_assert(task, *, lock=True):
            events.append(('assert_lease', lock))
            return original_assert(task, lock=lock)

        def traced_apply(*args, **kwargs):
            events.append(('apply_talents', None))
            return original_apply(*args, **kwargs)

        def traced_sync(*args, **kwargs):
            events.append(('sync_spell_display', kwargs.get('notify_aggregation')))
            return original_sync(*args, **kwargs)

        with patch.object(update, 'assert_lease', side_effect=traced_assert), \
             patch.object(update, 'apply_prepared_talent_version', side_effect=traced_apply), \
             patch.object(wow_spell_display, 'sync_spell_display', side_effect=traced_sync):
            self.run_update(('retail',))

        # 事务入口无锁校验，真正写完装备/天赋/技能展示后再做最终排他租约锁，且事务内不更新聚合任务行。
        apply_idx = events.index(('apply_talents', None))
        sync_idx = events.index(('sync_spell_display', False))
        publish_events = events[apply_idx - 1:]
        self.assertEqual(publish_events[0], ('assert_lease', False))
        self.assertGreater(sync_idx, apply_idx)
        self.assertIn(('assert_lease', True), events[sync_idx + 1:])

        # 发布中途租约被抢占时，尾部排他围栏必须拒绝提交并完整回滚所有表写入。
        self.talent.refresh_from_db()
        before_build = self.talent.current_build
        before_rev = WowDataUpdateState.objects.get(branch='retail').revision
        stolen_build = '12.1.5.70699'
        self.source.discover.return_value = stolen_build

        def steal_mid_publish(*args, **kwargs):
            MonitorTaskLease.objects.filter(task=update.get_monitor_task()).update(owner='replacement-mid')
            return original_apply(*args, **kwargs)

        with patch.object(update, 'apply_prepared_talent_version', side_effect=steal_mid_publish):
            with self.assertRaises(MonitorTaskLeaseLost):
                self.run_update(('retail',))

        self.talent.refresh_from_db()
        self.assertEqual(self.talent.current_build, before_build)
        self.assertEqual(WowDataUpdateState.objects.get(branch='retail').revision, before_rev)

    def test_missing_talent_text_does_not_erase_existing_description(self):
        def missing(*args):
            version = self.candidate(*args)
            version._prepared_nodes[0].description_zh = ''
            return version
        with patch.object(update, 'prepare_talent_version', side_effect=missing):
            self.run_update()
        self.node.refresh_from_db()
        self.assertEqual(self.node.description_zh, '原描述')

    def test_cached_talent_statistics_read_current_text_by_id(self):
        from botend.services.wow_talent_display import refresh_aggregate_talents
        self.run_update()
        payload = {'talent_usage': {'nodes': [{'node_id': 10, 'tree_type': 'spec', 'name': '旧名称', 'count': 42}]},
                   'equipment': [{'node_id': 10, 'name': '装备名称'}]}
        refresh_aggregate_talents(payload, class_name='Warrior', spec_name='Fury')
        self.assertEqual(payload['talent_usage']['nodes'][0]['name'], '新天赋')
        self.assertEqual(payload['talent_usage']['nodes'][0]['count'], 42)
        self.assertEqual(payload['equipment'][0]['name'], '装备名称')

    def test_legacy_talent_key_resolves_to_current_branch(self):
        from botend.wow.talents.versioning import TalentVersionResolver
        legacy = WowTalentVersion.objects.create(key='retail-old', branch='retail',
            status='active', is_active=True, activated_at=timezone.now())
        self.assertEqual(TalentVersionResolver.get_active_by_key(legacy.key).pk, self.talent.pk)
        self.assertEqual(TalentVersionResolver.get_active_by_key('retail').pk, self.talent.pk)
        versions = [row for row in TalentVersionResolver.list_active() if row.branch == 'retail']
        self.assertEqual([row.pk for row in versions], [self.talent.pk])

    def test_omnium_same_id_never_uses_other_branch(self):
        from botend.services.simc_player_config import _enrich_omnium_talents
        ptr, _ = WowTalentVersion.objects.update_or_create(key='ptr', defaults={
            'branch': 'ptr', 'is_active': True, 'status': 'active'})
        for version, text in ((self.talent, '正式服节点'), (ptr, 'PTR 节点')):
            WowTalentNodeMetadata.objects.create(talent_version=version,
                tree_type='omnium', node_id=999999, name_zh=text)
        for is_ptr, expected in ((False, '正式服节点'), (True, 'PTR 节点')):
            detail = {'is_ptr': is_ptr, 'omnium_talents': [{'id': 999999, 'rank': 1}]}
            _enrich_omnium_talents(detail)
            self.assertEqual(detail['omnium_talents'][0]['display_name'], expected)


class TalentPreparationTests(TestCase):
    def test_db2_ownership_gate_checks_every_spec_and_rejects_collisions_without_tables(self):
        from io import StringIO
        from django.core.management import call_command
        from botend.constants.wow import SPEC_IDENTITY_MAP
        from botend.tests.test_talent_grants import write_spec_fixture

        with TemporaryDirectory() as directory:
            write_spec_fixture(directory)
            version = WowTalentVersion.objects.create(
                key='ownership', branch='retail', current_build=NEW, status='staging', source_dir=directory,
                granted_entries_json={'build': NEW, 'specs': {str(sid): [] for sid in SPEC_IDENTITY_MAP}})
            call_command('backfill_db2_talent_nodes', version_key=version.key, allow_inactive=True,
                         dump_dir=directory, stdout=StringIO())
            rows = WowTalentNodeMetadata.objects.filter(talent_version=version)
            self.assertEqual(update.validate_talents(version), rows.count())
            arms = rows.filter(class_name='Warrior', tree_type='spec', spec_name='Arms')
            extra = WowTalentNodeMetadata.objects.create(talent_version=version, class_name='Warrior',
                spec_name='Arms', tree_type='spec', talent_id=10010, node_id=100100, source='db2_backfill')
            with self.assertRaisesRegex(ValueError, 'Warrior/Arms.*错入 1.*漏入 0'):
                update.validate_talents(version)
            extra.delete()
            arms.filter(talent_id=10022).delete()
            with self.assertRaisesRegex(ValueError, 'Warrior/Arms.*错入 0.*漏入 1'):
                update.validate_talents(version)
            version.source_dir = ''
            version.save(update_fields=['source_dir'])
            arms.delete()
            for row in rows.filter(class_name='Warrior', spec_name='Fury', tree_type='spec'):
                row.pk, row.spec_name = None, 'Arms'
                row.save(force_insert=True)
            with self.assertRaisesRegex(ValueError, '撞树'):
                update.validate_talents(version)

    def test_apply_prepared_replaces_wrong_tree_and_preserves_same_node_text(self):
        target = WowTalentVersion.objects.create(key='refresh-target', branch='retail', current_build=OLD)
        identity = dict(class_name='Warrior', spec_name='Arms', tree_type='spec', source='db2_backfill')
        old = WowTalentNodeMetadata.objects.create(talent_version=target, **identity,
            node_id=11, talent_id=101, spell_id=21, name_zh='原名', description_zh='说明', icon='old')
        wrong = WowTalentNodeMetadata.objects.create(talent_version=target, **identity, node_id=12, talent_id=102)
        version = WowTalentVersion(branch='retail', current_build=NEW)
        version._prepared_nodes = [
            WowTalentNodeMetadata(**identity, node_id=11, talent_id=101, spell_id=21),
            WowTalentNodeMetadata(**identity, node_id=13, talent_id=103),
        ]
        update.apply_prepared_talent_version(target, version)
        old.refresh_from_db()
        self.assertEqual((old.name_zh, old.description_zh, old.icon), ('原名', '说明', 'old'))
        self.assertFalse(WowTalentNodeMetadata.all_objects.filter(pk=wrong.pk).exists())
        self.assertEqual(set(target.nodes.values_list('talent_id', flat=True)), {101, 103})
        self.assertTrue(target.is_default_simulator)
        version.current_build = 'failed'
        with patch.object(WowTalentNodeMetadata.all_objects, 'bulk_update', side_effect=ValueError('中断')):
            version._prepared_nodes[0].name_zh = '更新'
            with self.assertRaisesRegex(ValueError, '中断'):
                update.apply_prepared_talent_version(target, version)
        target.refresh_from_db()
        self.assertEqual(target.current_build, NEW)

    def test_122_talent_source_publishes_both_locales_with_derived_spell_names(self):
        build = '12.2.0.71269'
        csv_requests = []
        expected = {'enUS': 'Fire Breath', 'zhCN': '火焰吐息'}

        def get(url, *, params=None, timeout):
            route = urlsplit(url)
            table = route.path.split('/')[2]
            response = requests.Response()
            response.status_code = 200
            response.url = url
            if route.path.endswith('/csv'):
                query = parse_qs(route.query)
                self.assertEqual(query['build'], [build])
                locale = query['locale'][0]
                csv_requests.append((table, locale))
                if table == 'SpellName':
                    response.status_code = 400
                    body = '{"errors":"Table not found."}'
                elif table == 'Spell':
                    body = f'ID,Name_lang,Description_lang\n10,{expected[locale]},\n'
                else:
                    self.assertEqual(table, 'TraitDefinition')
                    body = 'ID,SpellID\n100,10\n'
            else:
                self.assertEqual(params['build'], build)
                props = {'props': {'currentVersion': build, 'data': {'total': 1}}}
                body = f'<div data-page="{escape(json.dumps(props))}"></div>'
            response._content = body.encode('utf-8')
            return response

        with TemporaryDirectory() as directory, self.settings(BASE_DIR=Path(directory)), \
                patch.object(update, 'TALENT_TABLES', ('TraitDefinition',)), \
                patch.object(update, 'fsync_directory'), patch('botend.services.download_checkpoint.fsync_directory'), \
                patch('botend.services.journal_source.http_session') as session:
            session.return_value.__enter__.return_value.get.side_effect = get
            output = update.UpdateSource.talents(Path(directory), build, Mock(), branch='ptr')
            manifest = json.loads((output / 'manifest.json').read_bytes())
            for locale, name in expected.items():
                with self.subTest(locale=locale):
                    spell = (output / f'Spell_{locale}.csv').read_bytes()
                    names = (output / f'SpellName_{locale}.csv').read_bytes()
                    self.assertEqual(spell.decode(), f'ID,Name_lang,Description_lang\n10,{name},\n')
                    self.assertEqual(names.decode().splitlines(), ['ID,Name_lang', f'10,{name}'])
                    key = 'SpellName' if locale == 'zhCN' else 'SpellName.enUS'
                    self.assertEqual(manifest[key]['identity'], {
                        'branch': 'ptr', 'build': build, 'table': 'SpellName', 'locale': locale,
                    })
                    self.assertEqual(manifest[key]['sha256'], sha256(names).hexdigest())
                    self.assertEqual(manifest[key]['source_sha256'], sha256(spell).hexdigest())
                    self.assertEqual(manifest[key]['derived_from'], 'Spell')
            self.assertEqual([entry for entry in csv_requests if entry[0].startswith('Spell')], [
                ('Spell', 'enUS'), ('Spell', 'zhCN'), ('SpellName', 'enUS'), ('SpellName', 'zhCN'),
            ])
            self.assertEqual((Path(directory) / 'source_build.txt').read_text(), build)

    def test_staging_import_is_rolled_back_but_prepared_nodes_remain_available(self):
        # 真实 ORM 事务配合受控导入数据，验证候选永不变成构建历史副本。
        def import_fixture(command, **kwargs):
            if command == 'backfill_db2_talent_nodes':
                version = WowTalentVersion.objects.get(key=kwargs['version_key'])
                WowTalentNodeMetadata.objects.create(talent_version=version,
                    class_name='Warrior', spec_name='Fury', tree_type='spec', node_id=77,
                    name_zh='候选节点', description_zh='候选描述', icon='spell_01')
        before = (WowTalentVersion.objects.count(), WowTalentNodeMetadata.objects.count())
        with patch.object(update, 'call_command', side_effect=import_fixture), \
             patch.object(update, 'validate_talents') as validate:
            candidate = update.prepare_talent_version({'dump_dir': '.cache/unused-fixture'},
                'retail', NEW, Mock())
        validate.assert_called_once()
        self.assertEqual(candidate._prepared_nodes[0].node_id, 77)
        self.assertEqual((WowTalentVersion.objects.count(), WowTalentNodeMetadata.objects.count()), before)
        self.assertFalse(WowTalentVersion.objects.filter(key=candidate.key).exists())

    def test_release_process_memory_clears_bounded_db2_dump_caches(self):
        from botend.wow import spell_text
        from utils.LReq import LReq

        self.assertLessEqual(spell_text._cached_dump_effect_index.cache_info().maxsize, 2)
        self.assertLessEqual(spell_text._cached_misc_index.cache_info().maxsize, 2)
        self.assertLessEqual(spell_text._cached_dump_spell_text.cache_info().maxsize, 4)

        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'Spell_zhCN.csv').write_text('ID,Description_lang\n1001,测试技能描述\n', encoding='utf-8')
            (root / 'SpellMisc.csv').write_text('SpellID,DurationIndex,RangeIndex\n1001,1,2\n', encoding='utf-8')
            (root / 'SpellEffect.csv').write_text(
                'DifficultyID,SpellID,EffectIndex,EffectBasePointsF,Coefficient,PvpMultiplier,EffectPointsPerResource\n'
                '0,1001,0,10,0.5,1,0\n', encoding='utf-8')
            spell_text._cached_dump_spell_text(*spell_text._file_cache_key(root / 'Spell_zhCN.csv'), 'description')
            spell_text._cached_misc_index(
                *spell_text._file_cache_key(root / 'missing.csv'),
                *spell_text._file_cache_key(root / 'SpellMisc.csv'),
            )
            spell_text._cached_dump_effect_index(*spell_text._file_cache_key(root / 'SpellEffect.csv'))
            self.assertGreater(spell_text._cached_dump_effect_index.cache_info().currsize, 0)

            update._release_process_memory()
            self.assertEqual(spell_text._cached_dump_effect_index.cache_info().currsize, 0)
            self.assertEqual(spell_text._cached_misc_index.cache_info().currsize, 0)
            self.assertEqual(spell_text._cached_dump_spell_text.cache_info().currsize, 0)

        req = LReq(is_chrome=False)
        with patch.object(req.s, 'close', wraps=req.s.close) as closed:
            req.close_driver()
        closed.assert_called_once()

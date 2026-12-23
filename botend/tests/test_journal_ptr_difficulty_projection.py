from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase

from botend.models import SeasonMeta, WowItemSnapshot, WowItemVariantSnapshot
from botend.services import ptr_journal_difficulty as central
from botend.services.journal_loot_snapshot import coordinate


class ResidualProjectionTests(TestCase):
    source = dict(key='ptr', data_branch='ptr', build=central.BUILD, label='12.2 PTR')

    def test_worldcore_track_is_a_reference_only_for_the_reviewed_drops(self):
        from botend.portal.adventure_journal import _published_item_details
        source = dict(self.source, build='12.2.0.71601', base_release_id=12, drop_catalog=central.OVERLAY)
        for diff, levels in [(16, [363, 367, 370, 373, 376, 380]), (17, [324, 328, 331, 334, 337, 341])]:
            shard = central._residual_index()[f'1327:{diff}'][2]
            self.assertEqual(len(shard), 26)
            for boss, _, item in shard:
                details = dict(status='unconfirmed', complete=False, difficulty_id=diff, item_level=None,
                               lines=['初始装等未确认'], note='', icon='', stats=[], effects=[])
                row = dict(item_id=item, sources=[{'id': boss}], details=details)
                with patch('botend.portal.adventure_journal._ptr_drop_icon', return_value=''):
                    view = _published_item_details(row, {'snapshot': {'state': 'ready'}}, source, 1327)
                self.assertEqual(view['upgrade_reference']['levels'], levels)
                self.assertIsNone(view['item_level'])
                self.assertFalse(view['complete'])
                self.assertNotIn('upgrade_reference', details)
                self.assertEqual(details['note'], '')
                self.assertIsNone(central.upgrade_reference(1327, source, dict(row, sources=[{'id': 0}])))
            self.assertIsNone(central.upgrade_reference(1328, source, row))
            self.assertIsNone(central.upgrade_reference(1327, dict(source, build=central.BUILD), row))
            self.assertIsNone(central.upgrade_reference(1327, dict(source, key='retail'), row))
            self.assertIsNone(central.upgrade_reference(1327, dict(source, drop_catalog=''), row))
            self.assertIsNone(central.upgrade_reference(1327, source, dict(row, item_id=0)))
            self.assertIsNone(central.upgrade_reference(1327, source, dict(row, details=dict(details, status='complete'))))

    def project(self, native, difficulty, drops, **overrides):
        from botend.portal.adventure_journal import build_loot_projection
        instance = 1220000 + native
        release = SimpleNamespace(pk=overrides.get('release', 12), manifest={'ptr_overlays': {str(instance): {
            'source_build': central.BUILD, 'artifact_sha256': central.OVERLAY,
            'source_journal_id': overrides.get('source_native', native), **overrides.get('overlay', {})}}})
        bosses = [SimpleNamespace(journal_id=owner, name=str(owner), payload={'loot': [dict(
            id=drop, item_id=item, difficulty_ids=[difficulty], class_id=4, slot=11, faction=0,
            condition_id=condition, display_season_id=0, name='测试', quality=3)]})
            for owner, drop, item, condition in drops]
        reference = dict(status='reference', complete=True, variant_scope='ptr-2-default', quality=3,
                         item_level=999, stats=['+999 耐力'], effects=[], lines=['PTR-2 默认装等 999'], note='默认')
        fixture = {
            '1221022:2': ('test-seal', 1022, {(2131, 47538, 159134): 'event_ineligible'}),
            '1220067:1': ('test-seal', 67, {(110, 36853, 56331): 'legacy_normal'}),
        }
        with patch.object(central, '_residual_index', return_value=fixture), patch.object(central, 'exact_rows', return_value={}), patch(
                'botend.services.ptr_item_reference.reference_rows', return_value={d[2]: reference for d in drops}):
            return build_loot_projection(release, instance, bosses, difficulty, {**self.source, **overrides.get('source', {})})['loot']

    def test_only_gated_coordinate_removed_before_owner_and_condition_union(self):
        rows = self.project(1022, 2, [(2131, 47538, 159134, 50427), (2132, 47538, 159134, 0)])
        self.assertEqual(([s['id'] for s in rows[0]['sources']], rows[0]['condition_id']), ([2132], 0))
        for diff, drop, item, opts in [(1, 47538, 159134, {}), (2, 47538, 159134, {'release': 13}),
                (2, 47538, 159134, {'source': {'build': '12.2.0.71270'}}),
                (2, 47538, 159134, {'source': {'data_branch': 'retail'}})]:
            self.assertEqual(len(self.project(1022, diff, [(2131, drop, item, 50427)], **opts)), 1)

    def test_reviewed_residual_shard_rejects_drift_before_projection(self):
        for drops, changes in [([(110, 36853, 56331, 0)], {'source_native': 68}),
                               ([(110, 36854, 56331, 0)], {}), ([], {}),
                               ([(110, 36853, 56331, 0), (111, 36900, 56331, 0)], {})]:
            with self.subTest(drops=drops, changes=changes), self.assertRaisesMessage(ValueError, 'residual selector mismatch'):
                self.project(67, 1, drops, **changes)

    def test_reviewed_residual_shard_requires_matching_derived_overlay(self):
        drops = [(2131, 47538, 159134, 50427), (2132, 47538, 159134, 0)]
        source = {'base_release_id': 12}
        overlay = {'base_release_id': 12, 'localization_sha256': 'a' * 64}
        rows = self.project(1022, 2, drops, release=13, source=source, overlay=overlay)
        self.assertEqual([boss['id'] for boss in rows[0]['sources']], [2132])
        for changed in ({'base_release_id': 14}, {'base_release_id': 12.0}, {'localization_sha256': ''},
                        {'source_journal_id': 1023}, {'artifact_sha256': 'b' * 64}):
            with self.subTest(changed=changed), self.assertRaisesMessage(ValueError, 'residual selector mismatch'):
                self.project(1022, 2, drops, release=13, source=source, overlay={**overlay, **changed})

    def test_reviewed_normal_separates_default_from_selected_difficulty(self):
        details = self.project(67, 1, [(110, 36853, 56331, 0)])[0]['details']
        self.assertIsNone(details['item_level'])
        self.assertFalse(details['complete'])
        self.assertEqual((details['stats'], details['effects']), ([], []))
        self.assertIn('随等级', details['lines'][0])
        self.assertNotIn('999', repr(details['lines']) + details['note'])
        self.assertEqual(details['default_reference']['item_level'], 999)


class PtrDropCoordinateTests(TestCase):
    def setUp(self):
        self.season = SeasonMeta.objects.create(season_key=central.PTR_SEASON, gear_batch_key=central.BATCH,
            game_build=central.BUILD, is_active=False, gear_sync_status='ready',
            gear_sync_report={'preview_digest': central.OVERLAY}, mplus_zone_id=1, raid_zone_id=2)
        self.item = WowItemSnapshot.objects.create(item_id=100, name_zh='测试')
        self.source = dict(key='ptr', data_branch='ptr', build=central.BUILD)
        self.release = SimpleNamespace(pk=12, manifest={'ptr_overlays': {'1329': {'source_build': central.BUILD,
            'artifact_sha256': central.OVERLAY, 'source_journal_id': 1329}}})
        fields = dict(variant_key=central.prefix(1329,23)+'23:88:99', variant_type='drop_equipment', game_build='',
            data_branch='ptr', item_level=337, stats_json={'versatility':145}, effects_json=[{'description':'Use: 36667'}],
            bonus_ids=[1001], metadata={'primary_stat_values': {}, 'difficulty_drop': {'quality':4, 'item_id':100,
                'reward_scope':'initial', 'difficulty_id':23, 'item_context':23, 'native_instance_id':1329,
                'encounter_id':88,'drop_id':99}})
        self.variant = WowItemVariantSnapshot.objects.create(item=self.item, season=self.season, batch_key=central.BATCH, **fields)
        seal = central.digest([[100,central.variant_fields(self.variant)]])
        self.index = patch.object(central, 'shard_index', return_value={'1329:23':seal}); self.index.start(); self.addCleanup(self.index.stop)

    def read(self, **changes):
        args = dict(release=self.release, instance=1329, difficulty=23, context=23, owners={100:{(88,99)}}, source=self.source)
        return central.exact_rows(**{**args, **changes})

    def test_key_pool_requires_same_branch_major_and_owner(self):
        owners = {100: {(88, 99)}}
        source = dict(self.source, build='12.2.0.71509')
        for iid in (1220067, 1220558, 1329):
            self.assertTrue(central.keystone_source(iid, 8, source))
        self.assertFalse(central.keystone_source(1327, 8, source))
        self.assertFalse(central.keystone_source(1329, 8, dict(source, data_branch='retail')))
        self.assertFalse(central.keystone_source(1329, 8, dict(source, build='12.1.0.71509')))
        self.assertEqual(central.mythic_rows(1329, owners)[100]['item_level'], 337)
        self.assertFalse(central.mythic_rows(1329, {100: {(87, 99)}}))
        self.assertFalse(central.mythic_rows(1220067, owners))
        for fields in (dict(data_branch='retail'), dict(game_build='12.1.0.71509'), dict(batch_key='old')):
            with self.subTest(fields=fields):
                query = WowItemVariantSnapshot.objects.filter(pk=self.variant.pk)
                query.update(**fields)
                self.assertFalse(central.mythic_rows(1329, owners))
                self.variant.save()

    def test_approved_upgrade_is_only_a_reference(self):
        from botend.services.ptr_item_reference import reference_rows
        from botend.services.ptr_keystone import REVIEWED_SHA256
        self.variant.variant_key = 'ptr-mplus:test:hero:1:350'
        self.variant.game_build = central.BUILD
        self.variant.item_level = 350
        self.variant.upgrade_track = 'hero'
        self.variant.track_rank = 1
        self.variant.track_max_rank = 6
        self.variant.source_json = [{'type': 'mythic_plus'}]
        self.variant.metadata = dict(variant_scope='ptr-keystone', ptr_item={'quality': 4},
                                     keystone={'package': REVIEWED_SHA256})
        self.variant.save()
        source = dict(self.source, build='12.2.0.71509')
        row = reference_rows(self.release, 1329, source, [100], difficulty=8)[100]
        self.assertEqual((row['status'], row['item_level'], row['variant_scope']), ('reference', 350, 'ptr-keystone'))
        self.assertNotIn(100, reference_rows(self.release, 1327, source, [100], difficulty=8))

    def test_exact_native_owner_or_no_match(self):
        details = self.read()[100]
        self.assertEqual(details['lines'], ['装等 337', '+145 全能', 'Use: 36667'])
        self.assertEqual(details['effect_text_sources'], ['enUS'])
        for change in ({'owners':{}}, {'owners':{100:{(89,99)}}}, {'owners':{100:{(88,98)}}},
                       {'owners':{100:{(88,99),(88,98)}}}, {'context':16}):
            with self.subTest(change=change), self.assertRaisesMessage(ValueError, 'selector mismatch'):
                self.read(**change)
        for change in ({'difficulty':8}, {'source':{**self.source,'data_branch':'retail'}},
                       {'source':{**self.source,'build':'12.2.0.71270'}}):
            self.assertEqual(self.read(**change), {})
        self.release.pk += 1
        self.assertEqual(self.read(), {})
        self.release.pk -= 1
        self.release.manifest['ptr_overlays']['1329']['artifact_sha256'] = 'a'*64
        with self.assertRaisesMessage(ValueError, 'selector mismatch'):
            self.read()

    def test_reviewed_seal_cannot_bless_missing_or_mutated_rows(self):
        self.assertIn('ptr_difficulty_sha256',coordinate(12,1329,23,self.source))
        for field,wrong in [('batch_key','foreign'),('data_branch','retail'),('game_build',central.BUILD),
                            ('item_level',999),('effects_json',[]),('bonus_ids',[2])]:
            old=getattr(self.variant,field);rows=WowItemVariantSnapshot.objects.filter(pk=self.variant.pk)
            rows.update(**{field:wrong})
            with self.assertRaisesMessage(ValueError,'missing or changed'):
                self.read()
            rows.update(**{field:old})
        self.season.is_active=True;self.season.save(update_fields=['is_active'])
        with self.assertRaisesMessage(ValueError,'missing or changed'):
            self.read()

    def test_exact_drops_reuse_reviewed_batch_only_with_confirmed_localization(self):
        expected = self.read()
        self.release.pk = 13
        overlay = self.release.manifest['ptr_overlays']['1329']
        original = {**overlay, 'base_release_id': 12, 'localization_sha256': 'a' * 64}
        source = {**self.source, 'base_release_id': 12}
        overlay.update(original)
        self.assertEqual(self.read(source=source), expected)
        self.assertEqual(self.read(), {})
        for changed in ({'base_release_id': 14}, {'base_release_id': 12.0}, {'localization_sha256': ''},
                        {'source_journal_id': 1328}, {'source_build': '12.2.0.71270'}, {'artifact_sha256': 'b' * 64}):
            overlay.update({**original, **changed})
            with self.subTest(changed=changed), self.assertRaisesMessage(ValueError, 'selector mismatch'):
                self.read(source=source)
        overlay.update(original)
        with self.assertRaisesMessage(ValueError, 'selector mismatch'):
            self.read(source=source, owners={100: {(88, 101)}})

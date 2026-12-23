import json
from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.core.management import call_command, CommandError
from django.db import connection
from django.db.models import QuerySet
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from botend.controller.plugins.portal.SpecDetailPlayerMonitor import SpecDetailPlayerMonitor
from botend.models import (PlayerObservationAnalysis, PlayerSpecTopPlayer, RaiderIOCharacterActivity,
                           SeasonMeta, UserCharacterBinding)
from botend.services.player_profile_storage import compact_player_talents, maintain_top_player_storage
from botend.wow.talents.service import TalentBuildCodeService


class SpecDetailPlayerMonitorIdentityTests(SimpleTestCase):
    def test_profile_identity_key_ignores_case_and_accents(self):
        self.assertEqual(
            SpecDetailPlayerMonitor._profile_identity_key('EU', 'Kazzak', 'Bloodmäster'),
            SpecDetailPlayerMonitor._profile_identity_key('eu', 'kazzak', 'Bloodmastêr'),
        )

    def test_profile_identity_key_rejects_incomplete_identity(self):
        self.assertIsNone(SpecDetailPlayerMonitor._profile_identity_key('eu', '', 'Bloodmäster'))


class SpecDetailPlayerMonitorDifferentialUpdateTests(SimpleTestCase):
    def test_save_changed_profile_skips_unchanged_payload_and_timestamp(self):
        profile = SimpleNamespace(
            pk=1,
            class_name='Warrior',
            score=3000,
            gear_json=[{'item_id': 1}],
            last_updated='old-time',
            save=Mock(),
        )

        changed = SpecDetailPlayerMonitor._save_changed_profile(profile, {
            'class_name': 'Warrior',
            'score': 3000,
            'gear_json': [{'item_id': 1}],
            'last_updated': 'new-time',
        })

        self.assertFalse(changed)
        self.assertEqual(profile.last_updated, 'old-time')
        profile.save.assert_not_called()

    def test_save_changed_profile_updates_only_changed_fields_and_timestamp(self):
        profile = SimpleNamespace(
            pk=1,
            class_name='Warrior',
            score=3000,
            gear_json=[{'item_id': 1}],
            last_updated='old-time',
            save=Mock(),
        )

        changed = SpecDetailPlayerMonitor._save_changed_profile(profile, {
            'class_name': 'Warrior',
            'score': 3100,
            'gear_json': [{'item_id': 1}],
            'last_updated': 'new-time',
        })

        self.assertTrue(changed)
        self.assertEqual(profile.score, 3100)
        self.assertEqual(profile.last_updated, 'new-time')
        profile.save.assert_called_once_with(update_fields=['score', 'last_updated'])


class SpecDetailPlayerMonitorTalentPreserveTests(SimpleTestCase):
    @patch('botend.controller.plugins.portal.SpecDetailPlayerMonitor.TalentBuildCodeService.build_full_payload')
    def test_preserves_existing_apex_talents_when_refresh_payload_loses_apex(self, mock_build_payload):
        old_talents = [{'node_id': 137002, 'talent_id': 110412, 'points': 4}]
        new_talents = [{'node_id': 112292, 'talent_id': 112292, 'points': 2}]
        existing = SimpleNamespace(talents_json=old_talents)
        defaults = {
            'talents_json': new_talents,
            'talent_build_code': 'new-build-code',
        }

        def fake_payload(class_name, spec_name, talent_build_code, talents_json):
            if talents_json is old_talents:
                return [{'is_apex_talent': True, 'points': 4}]
            if talents_json is new_talents:
                return [{'is_apex_talent': True, 'points': 0}]
            return []

        mock_build_payload.side_effect = fake_payload

        preserved = SpecDetailPlayerMonitor._preserve_complete_talents_when_new_payload_is_downgrade(
            existing,
            defaults,
            'Warrior',
            'Fury',
        )

        self.assertTrue(preserved)
        self.assertIs(defaults['talents_json'], old_talents)
        self.assertEqual(defaults['talent_build_code'], 'new-build-code')

    @patch('botend.controller.plugins.portal.SpecDetailPlayerMonitor.TalentBuildCodeService.build_full_payload')
    def test_keeps_refresh_payload_when_it_already_has_apex_points(self, mock_build_payload):
        old_talents = [{'node_id': 137002, 'talent_id': 110412, 'points': 4}]
        new_talents = [{'node_id': 137002, 'talent_id': 110412, 'points': 4}]
        existing = SimpleNamespace(talents_json=old_talents)
        defaults = {'talents_json': new_talents}
        mock_build_payload.return_value = [{'is_apex_talent': True, 'points': 4}]

        preserved = SpecDetailPlayerMonitor._preserve_complete_talents_when_new_payload_is_downgrade(
            existing,
            defaults,
            'Warrior',
            'Fury',
        )

        self.assertFalse(preserved)
        self.assertIs(defaults['talents_json'], new_talents)


class PlayerProfileStorageTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.old = self.now - timedelta(days=31)
        self.apex = dict(tree_type='spec', node_id=137002, talent_id=110412, spell_id=1269310,
                         points=4, name='顶峰天赋', max_points=4, row=1, column=1, icon='icon',
                         selected=True, is_apex_talent=True, source='monitor', description='说明')

    def test_compact_facts_and_ready_threshold(self):
        nodes = [None, 'code', {'tree_type': 'build_code', 'selected': True}, {'points': 0}, self.apex,
                 dict(tree_type='class', talentID=101, granted=True, points=0, purchased=False),
                 dict(talentID=102, spellID=103, is_choice_node=True, choice_selection=0, points=1,
                      choice_options=[{}], parents=[1], purchased=True)]
        compact = compact_player_talents(nodes)
        self.assertEqual(compact, [
            dict(tree_type='spec', node_id=137002, talent_id=110412, spell_id=1269310, points=4),
            dict(tree_type='class', talent_id=101, granted=True, points=1, purchased=False),
            dict(tree_type='spec', talent_id=102, spell_id=103, points=1, is_choice_node=True,
                 choice_selection=0, purchased=True)])
        self.assertEqual(compact_player_talents(compact), compact)
        ready = SpecDetailPlayerMonitor._has_display_ready_talents
        self.assertFalse(ready(nodes + [{'node_id': 123, 'points': 0, 'name': '未选', 'icon': 'x'}]))
        self.assertTrue(ready(compact + [{'node_id': 1, 'points': 1}, {'talentID': 2, 'selected': True}]))
        granted = SpecDetailPlayerMonitor._normalize_talent_nodes(
            [dict(tree_type='class', node_id=101, talent_id=101, granted=True, points=0)], 'Warrior', 'Fury')
        self.assertTrue(granted[0]['granted'])
        self.assertFalse(granted[0]['purchased'])
        self.assertEqual(granted[0]['points'], 1)

    def test_normalization_and_metadata_render_parity(self):
        from botend.wow.talents.metadata import TalentMetadataProvider
        full = [self.apex] + [dict(tree_type='spec', node_id=i, talent_id=i+10, spell_id=i+20,
                                   points=1, max_points=1, name=f'天赋{i}', row=i, column=1,
                                   selected=True, icon='icon') for i in range(2, 6)]
        metadata = [dict(n, points=0, selected=False) for n in full]
        by_id = {n['node_id']: n for n in metadata}
        args = dict(class_name='Warrior', spec_name='Fury')
        with patch.object(TalentMetadataProvider, 'get_full_tree_nodes', return_value=metadata), \
                patch.object(TalentMetadataProvider, 'get_node_metadata',
                             side_effect=lambda **kw: by_id.get(kw['node_id'])), \
                patch.object(TalentBuildCodeService, 'encode_build_code_from_nodes', return_value=''):
            compact = SpecDetailPlayerMonitor._normalize_talent_nodes(full, **args)
            self.assertTrue(SpecDetailPlayerMonitor._has_display_ready_talents(compact))
            self.assertNotIn('name', compact[0])
            def selected(nodes):
                payload = TalentBuildCodeService.build_full_payload(talents_json=nodes, **args)
                return {n['node_id']: n['points'] for n in payload if n.get('selected')}
            self.assertEqual(selected(full), selected(compact))
            self.assertEqual(selected(compact)[137002], 4)
            before = TalentBuildCodeService.build_api_view(talents_json=full, **args)
            after = TalentBuildCodeService.build_api_view(talents_json=compact, **args)
            self.assertTrue(before['talent_view_model']['nodes'])
            self.assertEqual(before['talent_view_model'], after['talent_view_model'])

    def player(self, name, **values):
        fields = dict(season_id=3, character_name=name, region='eu', realm='realm', class_name='Warrior',
                      spec_name='Fury', score=2345, race='Human', stats_json={'crit': 101},
                      gear_json=[{'id': 42}], talents_json=[self.apex], talent_build_code='原始码',
                      last_updated=self.old)
        return PlayerSpecTopPlayer.objects.create(**{**fields, **values})

    def bind(self, player):
        UserCharacterBinding.objects.create(player=player, user=get_user_model().objects.create(username='玩家'),
                                            identity_digest='binding', is_active=False)

    def analyze(self, player):
        season = SeasonMeta.objects.create(season_key='资料测试', mplus_zone_id=1, raid_zone_id=2)
        activity = RaiderIOCharacterActivity.objects.create(
            season=season, region='eu', realm_slug='realm', character_name=player.character_name)
        PlayerObservationAnalysis.objects.create(player=player, activity=activity)

    def test_preview_and_pruning_keep_identity_and_protected_gear(self):
        expired = [self.player('过期'), self.player('未知', last_updated=None)]
        self.player('榜首', rank=1)
        self.player('保护边界', last_updated=self.now - timedelta(days=30))
        self.bind(self.player('绑定'))
        self.analyze(self.player('分析'))
        before = list(PlayerSpecTopPlayer.objects.order_by('pk').values())
        with CaptureQueriesContext(connection) as queries:
            preview = maintain_top_player_storage(now=self.now)
        self.assertTrue(all(q['sql'].startswith('SELECT') for q in queries))
        self.assertEqual((preview['scanned'], preview['pruned_unranked_rows'],
                          preview['compacted_active_rows'], preview['deleted']), (6, 2, 4, 0))
        self.assertGreater(preview['deleted_bytes'], 0)
        self.assertEqual(maintain_top_player_storage(now=self.now, apply=True), dict(preview, apply=True))
        for row in before:
            if row['id'] in [p.pk for p in expired]:
                row.update(gear_json=[], talents_json=[])
            else:
                row['talents_json'] = compact_player_talents(row['talents_json'])
        self.assertEqual(list(PlayerSpecTopPlayer.objects.order_by('pk').values()), before)
        self.assertEqual(maintain_top_player_storage(now=self.now, apply=True)['deleted_bytes'], 0)

    def test_concurrent_updates_and_new_references(self):
        ranked, bound, analyzed, refreshed, changed = [self.player(str(i)) for i in range(5)]
        lock = QuerySet.select_for_update

        def refresh(query, **kwargs):
            PlayerSpecTopPlayer.objects.filter(pk=ranked.pk).update(rank=5)
            PlayerSpecTopPlayer.objects.filter(pk=refreshed.pk).update(last_updated=self.now)
            PlayerSpecTopPlayer.objects.filter(pk=changed.pk).update(gear_json=[{'id': 999}])
            self.bind(bound)
            self.analyze(analyzed)
            return lock(query, **kwargs)

        with patch.object(QuerySet, 'select_for_update', refresh):
            result = maintain_top_player_storage(now=self.now, apply=True)
        self.assertEqual(result['pruned_unranked_rows'], 0)
        self.assertEqual(PlayerSpecTopPlayer.objects.exclude(gear_json=[]).count(), 5)

    def test_command_preview_and_resume(self):
        def run(*args):
            stream = StringIO()
            call_command('maintain_top_player_storage', *args, stdout=stream)
            return json.loads(stream.getvalue())

        players = [self.player(str(i)) for i in range(3)]
        preview = run('--limit', '1', '--max-batches', '2')
        self.assertEqual((preview['apply'], preview['batches'], preview['next_cursor'], preview['has_more']),
                         (False, 2, players[1].pk, True))
        first = run('--limit', '2', '--apply')
        self.assertEqual(first['pruned_unranked_rows'], 2)
        last = run('--after', str(first['next_cursor']), '--apply')
        self.assertEqual((last['scanned'], last['has_more']), (1, False))
        for option, value in (('--stale-days', '6'), ('--limit', '0'), ('--limit', '2001'),
                              ('--max-batches', '0'), ('--max-batches', '501'), ('--after', '-1')):
            with self.assertRaises(CommandError):
                run(option, value)

    @override_settings(SPEC_AGGREGATION_WORK_GC_ENABLED=False, VARIANT_TEXT_MAINTENANCE_ENABLED=False,
                       RAIDERIO_PROFILE_CACHE_GC_ENABLED=False)
    def test_worker_switches_and_error_isolation(self):
        from botend.services import snapshot_cache_maintenance as worker
        self.player('旧角色')
        with patch.object(worker, 'maintain_snapshot_caches', side_effect=lambda **kw: []), \
                patch('botend.services.combat_log_archive.maintain_archives', return_value=0), \
                patch('botend.services.storage_lifecycle_maintenance.run_extended_maintenance', return_value=[]) as other, \
                patch.object(worker, '_player_cursor', 0):
            with self.settings(TOP_PLAYER_STORAGE_GC_ENABLED=False):
                self.assertFalse(any(r['kind'] == 'top_player_storage' for r in worker.run_maintenance_once()))
            with self.settings(TOP_PLAYER_STORAGE_GC_AUTO_APPLY=False):
                self.assertFalse(worker.run_maintenance_once()[-1]['apply'])
            with patch.object(worker, 'maintain_top_player_storage', side_effect=RuntimeError('维护失败')):
                self.assertEqual(worker.run_maintenance_once()[-1]['status'], 'error')
            self.assertEqual(worker.run_maintenance_once()[-1]['pruned_unranked_rows'], 1)
            self.assertEqual(other.call_count, 4)

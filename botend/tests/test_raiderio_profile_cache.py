"""验证重复运行请求量、变更失效、失败退避及活动刷新独立性。"""
from datetime import timedelta
from io import StringIO
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.models import QuerySet
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from botend.models import RaiderIOProfileCache, SeasonMeta, PlayerSpecTopPlayer
from botend.services.raiderio_profile_cache import ProfileCache, maintain_profile_cache, ranking_signal
from botend.controller.plugins.portal.SpecDetailPlayerMonitor import SpecDetailPlayerMonitor


class ProfileCacheTests(TestCase):
    def setUp(self):
        self.season = SeasonMeta.objects.create(season_key='缓存验证', season_name='测试',
            is_active=True, rio_season='season-test', mplus_zone_id=1, raid_zone_id=2)
        self.player = SimpleNamespace(season_id=self.season.pk, region='eu', realm='test-realm',
            character_name='Tester', profile_url='https://raider.io/characters/eu/test-realm/Tester')
        self.payload = {'name': 'Tester', 'region': 'eu', 'realm': 'test-realm',
            'profile_url': self.player.profile_url, 'gear': {'items': {'head': {'item_id': 1}}}}
        self.fetch = Mock(return_value=self.payload)

    def get(self, signal=''):
        return ProfileCache().get(self.player, self.season, self.fetch, signal=signal)

    def age(self, **kwargs):
        RaiderIOProfileCache.objects.update(fetched_at=timezone.now() - timedelta(**kwargs))

    def test_new_monitor_reuses_persisted_cache_across_specializations(self):
        self.assertEqual(self.get(), self.payload)
        self.player.spec_name = 'Frost'
        self.assertEqual(self.get(), self.payload)
        self.fetch.assert_called_once()

    def test_compact_fetch_and_legacy_hit_keep_monitor_fields(self):
        expected = dict(self.payload, talentLoadout={'loadout_text': 'code'}, talentLoadoutText='old',
                        talents=[{'id': 1}], thumbnail_url='avatar', race='Human')
        full = dict(expected, mythic_plus_best_runs=[1], mythic_plus_new_field=[2],
                    raid_progression={'raid': 1}, profile_banner='banner', last_crawled_at=1, last_updated_at=2)
        self.fetch.return_value = full
        self.assertEqual(self.get(), expected)
        self.assertIn('raid_progression', full)
        self.assertEqual(RaiderIOProfileCache.objects.get().payload, expected)
        RaiderIOProfileCache.objects.update(payload=full)
        hit = self.get()
        self.assertEqual(hit, expected)
        self.fetch.assert_called_once()
        monitor = SpecDetailPlayerMonitor(None, None)
        profile = PlayerSpecTopPlayer(class_name='Mage', spec_name='Fire')
        with patch('botend.controller.plugins.portal.SpecDetailPlayerMonitor.TalentBuildCodeDecoder.matches_spec',
                   return_value=True):
            self.assertTrue(monitor._apply_raiderio_profile(profile, hit))
        self.assertEqual((profile.gear_json[0]['id'], profile.avatar_url, profile.talent_build_code), (1, 'avatar', 'code'))
        self.age(days=2)
        self.fetch.return_value = dict(full, profile_banner='changed')
        self.get()
        self.assertEqual(RaiderIOProfileCache.objects.get().unchanged_count, 1)

    def test_expired_owner_cannot_republish_after_collection(self):
        def slow_fetch():
            maintain_profile_cache(apply=True, now=timezone.now() + timedelta(days=15))
            return self.payload
        self.fetch.side_effect = slow_fetch
        self.assertIsNone(self.get())
        self.assertFalse(RaiderIOProfileCache.objects.exists())

    def test_different_specialization_signals_do_not_invalidate_each_other(self):
        for scope, signal in [('Mage/Fire', '火法装备'), ('Mage/Frost', '冰法装备'),
                              ('Mage/Fire', '火法装备'), ('Mage/Frost', '冰法装备')]:
            ProfileCache().get(self.player, self.season, self.fetch, signal=signal, signal_scope=scope)
        self.fetch.assert_called_once()
        ProfileCache().get(self.player, self.season, self.fetch, signal='火法装备变化', signal_scope='Mage/Fire')
        self.assertEqual(self.fetch.call_count, 2)

    def test_unchanged_signal_does_not_extend_daily_freshness(self):
        self.get('same')
        self.age(hours=12)
        self.get('same')
        self.assertEqual(self.fetch.call_count, 1)
        self.age(days=1, seconds=1)
        self.get('same')
        self.assertEqual(self.fetch.call_count, 2)

    def test_unknown_signal_refreshes_daily_and_changed_signal_immediately(self):
        self.get('old')
        self.get('new')
        self.assertEqual(self.fetch.call_count, 2)
        self.age(days=1, seconds=1)
        self.get()
        self.assertEqual(self.fetch.call_count, 3)

    def test_unchanged_response_advances_success_clock(self):
        self.get()
        self.age(days=2)
        old = RaiderIOProfileCache.objects.get().fetched_at
        self.get()
        self.assertGreater(RaiderIOProfileCache.objects.get().fetched_at, old)

    def test_failure_keeps_old_payload_and_backs_off_even_if_signal_changes(self):
        self.get('old')
        self.age(days=8)
        old = RaiderIOProfileCache.objects.get().fetched_at
        self.fetch.return_value = None
        self.assertIsNone(self.get('new'))
        self.assertIsNone(self.get('another'))
        self.assertEqual(self.fetch.call_count, 2)
        row = RaiderIOProfileCache.objects.get()
        self.assertEqual(row.payload, self.payload)
        self.assertEqual(row.fetched_at, old)
        self.assertEqual(row.failure_count, 1)
        RaiderIOProfileCache.objects.update(next_attempt_at=timezone.now() - timedelta(seconds=1))
        self.fetch.return_value = self.payload
        self.get('another')
        self.assertEqual(RaiderIOProfileCache.objects.get().failure_count, 0)

    def test_identity_mismatch_is_not_cached_as_success(self):
        self.fetch.return_value = {**self.payload, 'name': 'Other'}
        self.assertIsNone(self.get())
        self.assertIsNone(RaiderIOProfileCache.objects.get().fetched_at)

    def test_unexpected_validation_error_releases_lease_without_certifying_payload(self):
        with patch('botend.services.raiderio_profile_cache.validate_profile_identity',
                   side_effect=RuntimeError('验证中断')):
            with self.assertRaises(RuntimeError):
                self.get()
        row = RaiderIOProfileCache.objects.get()
        self.assertIsNone(row.fetched_at)
        self.assertEqual(row.payload, {})
        self.assertEqual(row.lease_owner, '')
        self.assertGreater(row.next_attempt_at, timezone.now())

    def test_busy_lease_and_lost_ownership_do_not_publish(self):
        self.get()
        self.age(days=2)
        RaiderIOProfileCache.objects.update(lease_owner='other',
            lease_expires_at=timezone.now() + timedelta(minutes=1))
        self.assertIsNone(self.get())
        self.assertEqual(self.fetch.call_count, 1)
        RaiderIOProfileCache.objects.update(lease_expires_at=timezone.now() - timedelta(seconds=1))
        def superseded():
            RaiderIOProfileCache.objects.update(lease_owner='replacement')
            return self.payload
        self.fetch.side_effect = superseded
        self.assertIsNone(self.get())
        self.assertEqual(RaiderIOProfileCache.objects.get().lease_owner, 'replacement')

    def test_wrong_season_and_anonymous_never_fetch(self):
        self.player.season_id += 1
        self.assertIsNone(self.get())
        self.player.season_id = self.season.pk
        self.player.realm = 'anonymous'
        self.assertIsNone(self.get())
        self.fetch.assert_not_called()

    def test_profile_hit_still_refreshes_activity_independently(self):
        monitor = SpecDetailPlayerMonitor(None, None)
        collector = Mock()
        collector.refresh.return_value = {'status': 'ready', 'profile_payload': self.payload}
        monitor._activity_collector = collector
        self.player._ranking_signal = ranking_signal({'score': 3000})
        self.assertEqual(monitor._fetch_profile_with_activity(self.player, self.season), self.payload)
        self.player._ranking_signal = ranking_signal({'score': 3010})
        self.assertEqual(monitor._fetch_profile_with_activity(self.player, self.season), self.payload)
        self.assertTrue(collector.refresh.call_args_list[0].kwargs['include_profile'])
        self.assertEqual(collector.refresh.call_args_list[1].kwargs, {})

    def test_twenty_players_with_new_scores_same_day_make_zero_detail_requests(self):
        for index in range(20):
            self.player.character_name = f'Tester{index}'
            self.player.profile_url = f'https://raider.io/characters/eu/test-realm/Tester{index}'
            self.fetch.return_value = {**self.payload, 'name': self.player.character_name,
                'profile_url': self.player.profile_url}
            self.get(ranking_signal({'score': 3000, 'rank': index + 1}))
        self.assertEqual(self.fetch.call_count, 20)
        self.age(hours=12)
        self.fetch.reset_mock()
        for index in range(20):
            self.player.character_name = f'Tester{index}'
            self.player.profile_url = f'https://raider.io/characters/eu/test-realm/Tester{index}'
            self.get(ranking_signal({'score': 3010, 'rank': 20 - index}))
        self.fetch.assert_not_called()

    def test_signal_ignores_score_and_position_but_tracks_profile_changes(self):
        data = {'gear': [{'id': 1}], 'talent_build_code': 'code', 'item_level': 200,
                'score': 10, 'rank': 1}
        original = ranking_signal(data)
        self.assertEqual(original, ranking_signal({**data, 'rank': 2, 'score': 11}))
        for key, value in [('gear', [{'id': 2}]), ('talent_build_code', 'new'), ('item_level', 201)]:
            self.assertNotEqual(original, ranking_signal({**data, key: value}))
        self.assertNotEqual(ranking_signal({**data, 'gear': []}), '')

    def test_legacy_scores_are_ignored_without_resetting_freshness(self):
        data = {'gear': [{'id': 1}], 'talent_build_code': 'code', 'item_level': 200}
        self.get(ranking_signal(data))
        self.age(hours=12)
        before = RaiderIOProfileCache.objects.get().fetched_at
        for fields in ({'score': 3000}, {**data, 'score': 3000}):
            with self.subTest(fields=fields):
                old = json.dumps({'v': 2, 'fields': fields})
                RaiderIOProfileCache.objects.update(ranking_signals={'': old})
                # 旧格式调用方与新格式调用方都不能因评分变化触发回源。
                self.get(json.dumps({'v': 2, 'fields': {**fields, 'score': 3010}}))
                self.get(ranking_signal({**fields, 'score': 3020}))
                self.assertEqual(RaiderIOProfileCache.objects.get().fetched_at, before)
        self.fetch.assert_called_once()

    def test_score_only_changes_do_not_extend_the_daily_recheck(self):
        now = timezone.now()
        with patch('botend.services.raiderio_profile_cache.timezone.now', return_value=now):
            self.get(ranking_signal({'score': 3000}))
        for hours in (1, 12, 23):
            with patch('botend.services.raiderio_profile_cache.timezone.now',
                       return_value=now + timedelta(hours=hours)):
                self.get(ranking_signal({'score': 3000 + hours}))
        self.fetch.assert_called_once()
        self.assertEqual(RaiderIOProfileCache.objects.get().fetched_at, now)
        with patch('botend.services.raiderio_profile_cache.timezone.now',
                   return_value=now + timedelta(hours=24)):
            self.get(ranking_signal({'score': 3100}))
        self.assertEqual(self.fetch.call_count, 2)

    def test_profile_changes_still_refresh_immediately_with_legacy_scores(self):
        data = {'gear': [{'id': 1}], 'talent_build_code': 'code', 'item_level': 200}
        self.get(ranking_signal(data))
        for index, (key, value) in enumerate((('gear', [{'id': 2}]),
                ('talent_build_code', 'new'), ('item_level', 201)), start=2):
            with self.subTest(field=key):
                RaiderIOProfileCache.objects.update(ranking_signals={
                    '': json.dumps({'v': 2, 'fields': {**data, 'score': 3000}})})
                self.get(ranking_signal({**data, key: value, 'score': 3010}))
                self.assertEqual(self.fetch.call_count, index)

    def test_daily_stats_collection_excludes_historical_sample_players(self):
        for rank, name in [(1, 'Current'), (None, 'Historical'), (21, 'Beyond')]:
            PlayerSpecTopPlayer.objects.create(season_id=self.season.pk, region='eu', realm='test',
                character_name=name, class_name='Mage', spec_name='Fire', rank=rank)
        monitor = SpecDetailPlayerMonitor(None, None)
        with patch.object(monitor, '_get_battlenet_token', return_value='token'), patch.object(
                monitor, 'fetch_battlenet_stats', return_value={}) as fetch, patch(
                'botend.controller.plugins.portal.SpecDetailPlayerMonitor.time.sleep'):
            monitor._crawl_battlenet_stats(self.season.pk, ranked_only=True)
        fetch.assert_called_once_with('test', 'Current', 'eu')

    def test_verified_stability_extends_recheck_but_caps_at_three_days(self):
        signal = ranking_signal({'gear': [{'id': 1}], 'talent_build_code': 'code'})
        self.get(signal)
        self.age(hours=25)
        self.get(signal)
        self.assertEqual(self.fetch.call_count, 2)
        self.age(hours=47)
        self.get(signal)
        self.assertEqual(self.fetch.call_count, 2)
        self.age(hours=49)
        self.get(signal)
        self.assertEqual(self.fetch.call_count, 3)
        self.age(hours=71)
        self.get(signal)
        self.assertEqual(self.fetch.call_count, 3)
        self.age(hours=73)
        self.get(signal)
        self.assertEqual(self.fetch.call_count, 4)

    def test_partial_signal_still_invalidates_available_changes_and_has_daily_ceiling(self):
        signal = ranking_signal({'item_level': 200})
        for _ in range(3):
            self.get(signal)
            self.age(hours=25)
        self.get(signal)
        self.assertEqual(self.fetch.call_count, 4)
        self.get(ranking_signal({'item_level': 201}))
        self.assertEqual(self.fetch.call_count, 5)
        self.assertEqual(ranking_signal({'score': None, 'item_level': 0, 'gear': []}), '')

    def test_build_changes_invalidate_even_recent_payload(self):
        self.get()
        self.season.game_build = 'new-build'
        self.get()
        self.assertEqual(self.fetch.call_count, 2)


class ProfileMaintenanceTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.old = self.now - timedelta(days=15)
        self.future = self.now + timedelta(minutes=1)
        self.season = SeasonMeta.objects.create(season_key='active', mplus_zone_id=1, raid_zone_id=2)
        self.inactive = SeasonMeta.objects.create(season_key='old', is_active=False, mplus_zone_id=3, raid_zone_id=4)
        self.full = {'name': '法师', 'mythic_plus_recent_runs': [1]}

    def row(self, key, **fields):
        fields.setdefault('season', self.season)
        return RaiderIOProfileCache.objects.create(identity_digest=key, **fields)

    def test_preview_and_locked_collection(self):
        self.row('stale', fetched_at=self.old, payload=self.full)
        self.row('inactive', season=self.inactive, fetched_at=self.now)
        self.row('failed', next_attempt_at=self.old)
        self.row('abandoned', lease_expires_at=self.old)
        self.row('empty')
        for key, fields in (
            ('leased', dict(lease_expires_at=self.future, fetched_at=self.old)),
            ('backoff', dict(next_attempt_at=self.future, season=self.inactive)),
            ('busy', dict(fetched_at=self.now, lease_expires_at=self.future)),
        ):
            self.row(key, payload=self.full, **fields)
        self.row('recent_failure', next_attempt_at=self.now, lease_expires_at=self.old)
        self.row('unknown', payload={'name': '保留'})
        kept = self.row('cutoff', fetched_at=self.now - timedelta(days=14), payload=self.full,
                        ranking_signals={'Mage': 'signal'}, unchanged_count=2)
        with CaptureQueriesContext(connection) as queries:
            preview = maintain_profile_cache(now=self.now)
        self.assertTrue(all(q['sql'].startswith('SELECT') for q in queries))
        self.assertEqual((preview['deleted'], preview['compacted']), (5, 1))
        self.assertGreater(preview['deleted_bytes'], 0)
        self.assertGreater(preview['compacted_bytes_saved'], 0)
        self.assertEqual(maintain_profile_cache(now=self.now, apply=True), dict(preview, apply=True))
        self.assertEqual(dict(RaiderIOProfileCache.objects.values_list('identity_digest', 'payload')),
                         dict(leased=self.full, backoff=self.full, busy=self.full, recent_failure={},
                              unknown={'name': '保留'}, cutoff={'name': '法师'}))
        kept.refresh_from_db()
        self.assertEqual((kept.ranking_signals, kept.unchanged_count), ({'Mage': 'signal'}, 2))

    def test_recheck_changes_between_selection_and_lock(self):
        for key in ('leased', 'retry', 'refreshed'):
            self.row(key, fetched_at=self.old, payload=self.full)
        rows = RaiderIOProfileCache.objects
        lock = QuerySet.select_for_update

        def before_lock(query, **kwargs):
            rows.filter(identity_digest='leased').update(lease_expires_at=self.future)
            rows.filter(identity_digest='retry').update(next_attempt_at=self.future)
            rows.filter(identity_digest='refreshed').update(fetched_at=self.now, payload={'name': '新'})
            return lock(query, **kwargs)

        with patch.object(QuerySet, 'select_for_update', before_lock):
            result = maintain_profile_cache(now=self.now, apply=True)
        self.assertEqual((result['deleted'], result['compacted'], rows.count()), (0, 0, 3))

    def test_command_batches_and_bounds(self):
        def run(*args):
            output = StringIO()
            call_command('maintain_raiderio_profile_cache', *args, stdout=output)
            return json.loads(output.getvalue())

        kept = self.row('keep', fetched_at=self.now, payload=self.full)
        for key in ('a', 'b', 'c'):
            self.row(key, fetched_at=self.old)
        self.assertFalse(run()['apply'])
        first = run('--limit', '1', '--max-batches', '2')
        self.assertEqual((first['compacted'], first['deleted'], first['has_more']), (1, 1, True))
        self.assertEqual(RaiderIOProfileCache.objects.count(), 4)
        done = run('--limit', '1', '--max-batches', '3', '--apply', '--no-compact')
        self.assertEqual((done['deleted'], done['batches'], done['has_more']), (3, 3, False))
        self.assertEqual(RaiderIOProfileCache.objects.get(pk=kept.pk).payload, self.full)
        for option, value in (('--stale-days', '3'), ('--limit', '0'), ('--limit', '5001'),
                              ('--max-batches', '0'), ('--max-batches', '201')):
            with self.assertRaises(CommandError):
                run(option, value)

    @override_settings(SPEC_AGGREGATION_WORK_GC_ENABLED=False, VARIANT_TEXT_MAINTENANCE_ENABLED=False)
    def test_worker_switches_and_error_isolation(self):
        from botend.services import snapshot_cache_maintenance as worker
        self.row('old', fetched_at=self.old)
        with patch.object(worker, 'maintain_snapshot_caches', side_effect=lambda **kwargs: []), \
                patch('botend.services.combat_log_archive.maintain_archives', return_value=0), \
                patch('botend.services.storage_lifecycle_maintenance.run_extended_maintenance', return_value=[]) as other, \
                patch.object(worker, '_profile_cursor', 0):
            with self.settings(RAIDERIO_PROFILE_CACHE_GC_ENABLED=False):
                self.assertEqual(len(worker.run_maintenance_once()), 1)
            with self.settings(RAIDERIO_PROFILE_CACHE_GC_AUTO_APPLY=False):
                self.assertFalse(worker.run_maintenance_once()[-1]['apply'])
            with patch.object(worker, 'maintain_profile_cache', side_effect=RuntimeError('维护失败')):
                self.assertEqual(worker.run_maintenance_once()[-1]['status'], 'error')
            self.assertEqual(worker.run_maintenance_once()[-1]['deleted'], 1)
            self.assertEqual(other.call_count, 4)
        self.assertFalse(RaiderIOProfileCache.objects.exists())

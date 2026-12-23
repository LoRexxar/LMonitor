"""轻量榜单选样、按需翻页和详情复用的回归。"""
import json
from copy import deepcopy
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.models import QuerySet
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from botend.controller.plugins.portal.SpecDetailRankingMonitor import SpecDetailRankingMonitor
from botend.models import SeasonMeta, SpecDungeonRanking, SpecRaidRanking, WclCollectionCycle
from botend.services.wcl_collection_cycle import freeze_samples, frozen_combatant_records
from botend.services import wcl_combatant_snapshot as snapshot
from botend.services.wcl_combatant_store import persist_events
from botend.tests.aggregation_cache_helpers import isolate_work_cache


class LightweightRankingTests(TestCase):
    def setUp(self):
        isolate_work_cache(self)
        self.monitor = SpecDetailRankingMonitor(None, None)
        self.season = SeasonMeta.objects.create(season_key='轻量榜单', season_name='轻量榜单',
            mplus_zone_id=1, raid_zone_id=2, mplus_encounters=[{'id': 1, 'name': '副本'}],
            raid_encounters=[{'id': 2, 'name': '首领'}])
        self.enterContext(patch('botend.controller.plugins.portal.SpecDetailRankingMonitor.time.sleep'))
        self.enterContext(patch('botend.controller.plugins.portal.SpecDetailRankingMonitor.CLASS_SPEC_MAP',
                                {'Mage': ['Fire']}))

    @staticmethod
    def row(index):
        return {'name': f'角色{index}', 'server': {'name': 'Realm', 'region': 'eu'},
                'report': {'code': 'Report', 'fightID': index + 1}, 'amount': 1000 - index,
                'hardModeLevel': 20 - index % 10}

    def test_graphql_uses_lightweight_mode_and_page_cache_has_no_details(self):
        now = timezone.now()
        cycle = WclCollectionCycle.objects.create(season=self.season, slot=now,
            started_at=now, last_attempt_at=now, owner='轻量测试')
        self.monitor._cycle = cycle
        row = {**self.row(0), 'gear': [{'large': '装备' * 1000}], 'talents': [{'large': '天赋' * 1000}]}
        payload = {'worldData': {'encounter': {'characterRankings':
            {'rankings': [row], 'hasMorePages': False}}}}
        with patch.object(self.monitor, '_wcl_graphql', return_value=payload) as transport:
            first = self.monitor._fetch_rankings_with_retry(1, 'Mage', 'Fire')
            second = self.monitor._fetch_rankings_with_retry(1, 'Mage', 'Fire')
        self.assertEqual(transport.call_count, 1)
        self.assertIn('includeCombatantInfo: false', transport.call_args.args[0])
        self.assertEqual(first, second)
        self.assertNotIn('gear', first['rankings'][0])
        self.assertNotIn('talents', first['rankings'][0])
        self.assertIn('gear', payload['worldData']['encounter']['characterRankings']['rankings'][0])

    def test_hundred_valid_rows_stop_before_next_page_and_never_read_details(self):
        payload = {'rankings': [self.row(i) for i in range(150)], 'hasMorePages': True}
        with patch.object(self.monitor, 'fetch_wcl_rankings', return_value=payload) as fetch, \
             patch.object(self.monitor, 'fetch_wcl_combatant_info', side_effect=AssertionError('榜单阶段请求详情')):
            rows = self.monitor._select_ranking_headers(1, 'Mage', 'Fire')
        self.assertEqual([r['name'] for r in rows], [f'角色{i}' for i in range(100)])
        self.assertEqual(fetch.call_count, 1)
        self.assertFalse(fetch.call_args.kwargs['include_combatant_info'])

    def test_invalid_references_and_duplicates_are_replaced_in_source_order(self):
        duplicate = deepcopy(self.row(0))
        duplicate['name'] = ' 角色0 '
        duplicate['server']['name'] = 'Re-alm'
        first = [self.row(i) for i in range(97)] + [duplicate,
            {**self.row(97), 'report': {}}, {**self.row(98), 'name': 'Anonymous'}]
        second = [self.row(0), {**self.row(99), 'server': {}}, *[self.row(i) for i in range(100, 110)]]
        pages = [{'rankings': first, 'hasMorePages': True}, {'rankings': second, 'hasMorePages': True}]
        for difficulty in (None, 4, 5):
            with self.subTest(difficulty=difficulty), \
                 patch.object(self.monitor, 'fetch_wcl_rankings', side_effect=deepcopy(pages)) as fetch:
                rows = self.monitor._select_ranking_headers(1, 'Mage', 'Fire', difficulty=difficulty)
                self.assertEqual([r['name'] for r in rows], [f'角色{i}' for i in range(97)] +
                                 ['角色100', '角色101', '角色102'])
                self.assertEqual([c.kwargs['page'] for c in fetch.call_args_list], [1, 2])

    def test_no_fixed_three_hundred_candidate_ceiling(self):
        pages = [{'rankings': [{**self.row(i), 'report': {}}
                               for i in range(page * 100, (page + 1) * 100)],
                  'hasMorePages': True} for page in range(4)] + [
            {'rankings': [self.row(i) for i in range(100)], 'hasMorePages': True}]
        with patch.object(self.monitor, 'fetch_wcl_rankings', side_effect=pages) as fetch:
            rows = self.monitor._select_ranking_headers(1, 'Mage', 'Fire')
        self.assertEqual(len(rows), 100)
        self.assertEqual(fetch.call_count, 5)

    def test_repeated_page_checkpoint_is_replaced_on_retry(self):
        now = timezone.now()
        self.monitor._cycle = WclCollectionCycle.objects.create(season=self.season, slot=now,
            started_at=now, last_attempt_at=now, owner='轻量测试')
        repeated = {'rankings': [self.row(0)], 'hasMorePages': True}
        with patch.object(self.monitor, 'fetch_wcl_rankings', return_value=repeated) as fetch:
            self.assertIsNone(self.monitor._select_ranking_headers(1, 'Mage', 'Fire'))
        self.assertEqual(fetch.call_count, 2)
        with patch.object(self.monitor, 'fetch_wcl_rankings', return_value={
                'rankings': [self.row(i) for i in range(1, 100)], 'hasMorePages': False}) as fetch:
            self.assertEqual(len(self.monitor._select_ranking_headers(1, 'Mage', 'Fire')), 100)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.kwargs['page'], 2)

    def test_source_exhausted_keeps_fewer_samples_and_transport_failure_is_not_empty(self):
        with patch.object(self.monitor, 'fetch_wcl_rankings', return_value={
                'rankings': [self.row(0)], 'hasMorePages': False}):
            self.assertEqual(len(self.monitor._select_ranking_headers(1, 'Mage', 'Fire')), 1)
        with patch.object(self.monitor, 'fetch_wcl_rankings', side_effect=[
                {'rankings': [self.row(0)], 'hasMorePages': True}, None, None, None]):
            self.assertIsNone(self.monitor._select_ranking_headers(1, 'Mage', 'Fire'))

    def test_collected_hundred_are_not_reduced_by_level_or_median_at_freeze(self):
        payload = {'rankings': [self.row(i) for i in range(100)], 'hasMorePages': True}
        with patch.object(self.monitor, 'fetch_wcl_rankings', return_value=payload):
            self.assertTrue(self.monitor._collect_dungeon_rankings(self.season))
            for difficulty in (4, 5):
                self.assertTrue(self.monitor._collect_raid_rankings(self.season, difficulty, '团本'))
        now = timezone.now()
        cycle = WclCollectionCycle.objects.create(season=self.season, slot=now,
            started_at=now, last_attempt_at=now, owner='轻量测试',
            completed_scopes=['dungeon:1', 'raid:4:2', 'raid:5:2'])
        freeze_samples(cycle, self.season, [('Mage', 'Fire')])
        self.assertEqual(len(cycle.selected_samples['Mage/Fire']['1']), 100)
        self.assertEqual(len(frozen_combatant_records(cycle)), 300)
        self.assertEqual(SpecDungeonRanking.objects.exclude(gear_json=[]).count(), 0)
        self.assertEqual(SpecRaidRanking.objects.exclude(talents_json=[]).count(), 0)

    def test_header_refresh_preserves_exact_log_details_and_does_not_load_large_json(self):
        row = SpecDungeonRanking.objects.create(season_id=self.season.pk, dungeon_id=1,
            dungeon_name='副本', class_name='Mage', spec_name='Fire',
            keystone_level=20, gear_json=[{'id': 42}], talents_json=[{'id': 123}],
            talent_build_code='已有天赋', **self.monitor._header_values(self.row(0)))
        with patch.object(self.monitor, 'fetch_wcl_rankings', return_value={
                'rankings': [{**self.row(0), 'amount': 2000}], 'hasMorePages': False}), \
             CaptureQueriesContext(connection) as queries:
            self.assertTrue(self.monitor._collect_dungeon_rankings(self.season))
        reads = [q['sql'] for q in queries if q['sql'].startswith('SELECT') and
                 'wow_spec_dungeon_ranking' in q['sql']]
        self.assertTrue(reads)
        self.assertTrue(all('gear_json' not in sql and 'talents_json' not in sql for sql in reads))
        row.refresh_from_db()
        self.assertEqual(row.gear_json, [{'id': 42}])
        self.assertEqual(row.talents_json, [{'id': 123}])
        self.assertEqual(row.talent_build_code, '已有天赋')
        self.assertEqual(row.dps, 2000)

    def test_failed_second_page_preserves_previous_scope_for_both_sources(self):
        for raid in (False, True):
            model = SpecRaidRanking if raid else SpecDungeonRanking
            scope = dict(boss_id=2, boss_name='首领', difficulty=5) if raid else dict(dungeon_id=1, dungeon_name='副本')
            old = model.objects.create(season_id=self.season.pk, class_name='Mage', spec_name='Fire',
                **scope, **self.monitor._header_values(self.row(1000)))
            before = model.objects.filter(pk=old.pk).values().get()
            with patch.object(self.monitor, 'fetch_wcl_rankings', side_effect=[
                    {'rankings': [self.row(0)], 'hasMorePages': True}, None, None, None]):
                ok = (self.monitor._collect_raid_rankings(self.season, 5, '团本') if raid else
                      self.monitor._collect_dungeon_rankings(self.season))
            self.assertFalse(ok)
            self.assertEqual(model.objects.filter(pk=old.pk).values().get(), before)


class InlinePruningTests(TestCase):
    def ranking(self, fight, model=SpecDungeonRanking, **changes):
        fields = dict(season_id=3, class_name='Mage', spec_name='Fire', character_name='角色',
                      realm='Realm', region='eu', report_code='Report', fight_id=fight, dps=1000,
                      gear_json=[{'id': 1}], talents_json=[{'id': 2}], talent_build_code='保留天赋码')
        if model is SpecDungeonRanking:
            fields.update(dungeon_id=fight, dungeon_name='副本')
        else:
            fields.update(boss_id=fight, boss_name='首领', difficulty=5)
        return model.objects.create(**{**fields, **changes})

    @staticmethod
    def event(actor=1, name='角色', **changes):
        return dict(sourceID=actor, source=dict(id=actor, name=name, server='Realm'), specID=63,
                    gear=[{'id': 42}], talentTree=[{'id': 123, 'rank': 1}]) | changes

    def test_full_coverage_read_only_preview_and_projection_parity(self):
        persist_events('Report', {1: [self.event(), self.event(2, '队友')]})
        for model in (SpecDungeonRanking, SpecRaidRanking):
            row = self.ranking(1, model)
            original = model.objects.values().get(pk=row.pk)
            before = snapshot.enrich_dungeon_records([original], 'Mage', 'Fire')
            with CaptureQueriesContext(connection) as queries, patch.object(
                    snapshot, '_load_facts', wraps=snapshot._load_facts) as reads:
                preview = snapshot.prune_covered_ranking_inline_details(model)
            self.assertTrue(all(q['sql'].startswith('SELECT') for q in queries))
            self.assertTrue(reads.call_args_list[0].kwargs['identities_only'])
            self.assertEqual(reads.call_args_list[1].kwargs['actor_ids_by_fight'], {('Report', 1): {1}})
            self.assertEqual((preview['scanned'], preview['cleared_rows'], preview['cleared_gear'],
                              preview['cleared_talents']), (1, 1, 1, 1))
            self.assertGreater(preview['cleared_bytes'], 0)
            self.assertEqual(snapshot.prune_covered_ranking_inline_details(model, apply=True),
                             dict(preview, apply=True))
            after = model.objects.values().get(pk=row.pk)
            self.assertEqual(after, dict(original, gear_json=[], talents_json=[]))
            self.assertEqual(snapshot.enrich_dungeon_records([after], 'Mage', 'Fire'), before)
            self.assertEqual(snapshot.prune_covered_ranking_inline_details(model)['scanned'], 0)

    def test_independent_fields_and_unverified_identities(self):
        persist_events('Report', {
            1: [self.event(talentTree=[])], 2: [self.event(gear=[])],
            3: [self.event(), self.event(2)], 4: [self.event(specID=64)],
            5: [self.event(gear=[{'id': 0}], talentTree=[None, {'invalid': True}])],
            6: [self.event(name='他人')], 7: [self.event()],
        })
        for model in (SpecDungeonRanking, SpecRaidRanking):
            rows = [self.ranking(i, model, realm='Other' if i == 7 else 'Realm') for i in range(1, 9)]
            result = snapshot.prune_covered_ranking_inline_details(model, apply=True)
            self.assertEqual((result['cleared_rows'], result['preserved_uncovered_gear'],
                              result['preserved_uncovered_talents']), (2, 7, 7))
            for row in rows:
                gear, talents = row.gear_json, row.talents_json
                row.refresh_from_db()
                self.assertEqual(row.gear_json, [] if row.fight_id == 1 else gear)
                self.assertEqual(row.talents_json, [] if row.fight_id == 2 else talents)

    def test_refresh_before_lock_preserves_new_reference_and_details(self):
        persist_events('Report', {1: [self.event()]})
        row = self.ranking(1)
        lock = QuerySet.select_for_update

        def refresh(query, **kwargs):
            SpecDungeonRanking.objects.filter(pk=row.pk).update(report_code='New', fight_id=2)
            return lock(query, **kwargs)

        with patch.object(QuerySet, 'select_for_update', refresh):
            result = snapshot.prune_covered_ranking_inline_details(SpecDungeonRanking, apply=True)
        self.assertEqual(result['cleared_rows'], 0)
        row.refresh_from_db()
        self.assertEqual((row.report_code, row.fight_id, row.gear_json, row.talents_json),
                         ('New', 2, [{'id': 1}], [{'id': 2}]))

    def test_command_pagination_and_validation(self):
        def run(*args):
            out = StringIO()
            call_command('prune_ranking_inline_details', *args, stdout=out)
            return json.loads(out.getvalue())['tables']

        persist_events('Report', {2: [self.event()], 3: [self.event()]})
        self.ranking(1)
        self.ranking(1, gear_json=[], talents_json=[])
        second = self.ranking(2)
        third = self.ranking(3)
        self.ranking(2, SpecRaidRanking)
        both = run('--limit', '1', '--max-batches', '2')
        self.assertEqual(set(both), {'dungeon', 'raid'})
        preview = both['dungeon']
        self.assertEqual((preview['batches'], preview['scanned'], preview['cleared_rows'],
                          preview['has_more'], preview['next_cursor']), (2, 2, 1, True, second.pk))
        last = run('--target', 'dungeon', '--after', str(second.pk), '--apply')
        self.assertEqual(list(last), ['dungeon'])
        self.assertFalse(last['dungeon']['has_more'])
        second.refresh_from_db()
        third.refresh_from_db()
        self.assertTrue(second.gear_json)
        self.assertFalse(third.gear_json)
        self.assertEqual(run('--target', 'raid', '--apply')['raid']['cleared_rows'], 1)
        for args in (('--limit', '0'), ('--limit', '2001'), ('--max-batches', '201'),
                     ('--max-batches', '0'), ('--after', '1'), ('--target', 'raid', '--after', '-1')):
            with self.assertRaises(CommandError):
                run(*args)
        for model, kwargs in ((SeasonMeta, {}), (SpecRaidRanking, {'after': -1}),
                              (SpecDungeonRanking, {'limit': True})):
            with self.assertRaises(ValueError):
                snapshot.prune_covered_ranking_inline_details(model, **kwargs)

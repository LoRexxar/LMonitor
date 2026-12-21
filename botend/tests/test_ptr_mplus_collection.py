"""PTR 独立样本池、WCL 采集和调度行为回归。"""

from datetime import datetime, timedelta, timezone
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase
from django.utils import timezone as django_timezone

from botend.controller.plugins.portal.PtrMplusMonitor import PtrMplusMonitor
from botend.models import MonitorTask, PtrMplusConfig, PtrMplusFight, PtrMplusSample, WclCombatantFact, WclConsumableObservation
from botend.plugin_sync import (
    LONG_MONITOR_TASKS, monitor_default_wait_time, monitor_task_due_at, sync_monitortasks_from_plugin_list,
)
from botend.services.monitor_task_execution import MonitorTaskAdmissionBusy
from botend.services.ptr_mplus_collector import (
    REPORT_OVERLAP_MS, PtrWclClient, discover_zone_reports, fetch_fight_detail,
    fetch_pending_fight_details, sync_ptr_mplus,
)
from botend.services.ptr_mplus_dps_rankings import build_ptr_dps_rankings_payload
from botend.services.ptr_mplus_selection import (
    DEFAULT_PTR_DUNGEON_TIMERS, dungeon_par_time_ms, evaluate_fight_timed, get_ptr_mplus_config,
    score_sample, select_all_spec_samples_from_db, select_spec_samples, weighted_metric_average,
)
from botend.services.ptr_mplus_spec_stats import _enrich_ptr_logs, _log_record, build_ptr_spec_stats_payload
from botend.services.wcl_api_budget import WclResult

NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
IRON_DOCKS = 161195


def sample(name, level=15, days=0, **changes):
    return {
        'actor_id': 1, 'fight_id': 1, 'report_code': name, 'character_name': name, 'class_name': 'Mage',
        'spec_name': 'Fire', 'region': 'US', 'realm': 'Quel-Thalas', 'dps': 500, 'is_timed': True,
        'encounter_id': IRON_DOCKS, 'keystone_level': level, 'fight_started_at': NOW - timedelta(days=days),
        **changes,
    }


def wcl_fight(fight_id=1, **changes):
    return {'id': fight_id, 'encounterID': IRON_DOCKS, 'name': 'Iron Docks', 'kill': True,
            'keystoneLevel': 17, 'keystoneTime': 1800000, 'keystoneBonus': 0, 'startTime': 500,
            'endTime': 1800500, 'rating': 300, 'friendlyPlayers': [1, 2, 3, 4, 5], **changes}


def iron_docks_without_settlement(fight_id=1, **changes):
    fields = dict(kill=False, keystoneTime=None, keystoneBonus=None, endTime=1800499.6,
                  dungeonPulls=[dict(encounterID=boss, kill=True) for boss in (1749, 1748, 1750, 1754)])
    return wcl_fight(fight_id, **{**fields, **changes})


def wcl_report(code, age_hours, *fights, zone=64):
    return dict(code=code, startTime=(NOW - timedelta(hours=age_hours)).timestamp() * 1000,
                zone={'id': zone}, region={'slug': 'us'}, fights=list(fights))


def reports_page(*rows, page=1, more=False):
    return {'reportData': {'reports': {'data': list(rows), 'current_page': page, 'has_more_pages': more}}}


def events(*rows, cursor=None):
    return dict(data=list(rows), nextPageTimestamp=cursor)


def detail(**changes):
    actors = [dict(id=i, type='Player', name=f'角色{i}', server='Quel-Thalas', subType='Mage')
              for i in range(1, 7)]
    damage = [dict(id=i, total=i * 900000, activeTime=900000, icon='Mage-Frost', itemLevel=380)
              for i in range(1, 7)]
    combatants = [dict(sourceID=i, specID=spec_id, auras=[{'ability': 1235108}],
                       gear=[{'id': 123, 'slot': 15, 'temporaryEnchant': 8051}], talentTree=[])
                  for i, spec_id in enumerate((63, 250, 105, 63), 1)]
    return {'reportData': {'report': {
        'region': {'slug': 'us'}, 'fights': [wcl_fight()], 'masterData': {'actors': actors},
        'damage': {'data': {'entries': damage, 'totalTime': 1800000}},
        'combatants': events(*combatants),
        'consumableEvents': events({'sourceID': 1, 'abilityGameID': 1236994, 'type': 'cast'},
                                   {'sourceID': 6, 'abilityGameID': 1236994, 'type': 'cast'}),
        **changes,
    }}}


class FakeWcl:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []

    def _wcl_graphql(self, query, variables, retries=3):
        self.calls.append((query, variables))
        response = next(self.responses)
        self._wcl_last_error, self._wcl_quota_exhausted = '', False
        if isinstance(response, str):
            self._wcl_last_error = response
            self._wcl_quota_exhausted = response == 'quota_exhausted'
            return None
        return response


class PtrMplusSelectionTests(SimpleTestCase):
    def test_timing_requires_a_bonus_or_ms_limit_and_minimum_level(self):
        self.assertEqual(len(DEFAULT_PTR_DUNGEON_TIMERS), 8)
        self.assertEqual(dungeon_par_time_ms('161195', {IRON_DOCKS: 5}), 5)
        self.assertEqual(dungeon_par_time_ms(IRON_DOCKS, {'161195': {'par_time_ms': 5}}), 5)
        for encounter, level, time_ms, bonus, expected in (
            (IRON_DOCKS, 15, 1800000, None, True),
            (IRON_DOCKS, 14, 1700000, 1, False),
            (IRON_DOCKS, 15, 1920001, 0, False),
            (IRON_DOCKS, 15, 0, None, False),
            (IRON_DOCKS, 15, None, None, False),
            (IRON_DOCKS, 15, 1700000.5, 0, False),
            (900, 15, 10, None, False),
            (900, 15, None, 1, True),
        ):
            with self.subTest(encounter=encounter, time_ms=time_ms, bonus=bonus):
                self.assertEqual(evaluate_fight_timed(encounter, level, time_ms, bonus)[0], expected)
        self.assertEqual(evaluate_fight_timed(IRON_DOCKS, 15, 1000, 0, timers={}), (False, None))

    def test_corrected_default_timer_boundaries(self):
        expected_timers = {
            IRON_DOCKS: 1920, 162811: 2040, 162874: 1980, 112284: 1980,
            60725: 1980, 161841: 1860, 63062: 1920, 162451: 1980,
        }
        self.assertEqual({int(key): value['par_time_ms'] // 1000 for key, value in DEFAULT_PTR_DUNGEON_TIMERS.items()},
                         expected_timers)
        for encounter in (IRON_DOCKS, 60725, 161841, 63062):
            par = expected_timers[encounter] * 1000
            with self.subTest(encounter=encounter):
                self.assertEqual(evaluate_fight_timed(encounter, 15, par, 0), (True, par))
                self.assertEqual(evaluate_fight_timed(encounter, 15, par + 1, 0), (False, par))
        self.assertEqual(evaluate_fight_timed(161841, 15, 1853268, 0), (True, 1860000))
        self.assertEqual(evaluate_fight_timed(161841, 15, 1869865, 0), (False, 1860000))

    def test_thraegar_zero_bonus(self):
        for level, elapsed, timed in ((15, 1893166, True), (16, 1868928, True), (15, 1920001, False)):
            self.assertEqual(evaluate_fight_timed(63062, level, elapsed, 0), (timed, 1920000))

    def test_continuous_age_exact_tie_cap_and_future_bounds(self):
        self.assertEqual(score_sample(18, NOW - timedelta(hours=72), NOW)['effective_level'], 15.0)
        self.assertEqual(score_sample(15, NOW - timedelta(hours=12), NOW)['effective_level'], 14.5)
        old = score_sample(22, NOW - timedelta(days=30), NOW)
        self.assertEqual((old['age_days'], old['effective_age_days'], old['effective_level']), (30, 30, -8.0))
        self.assertEqual(old['selection_score'], round(0.8 ** 23, 6))
        self.assertGreater(
            score_sample(16, NOW - timedelta(days=7), NOW)['effective_level'],
            score_sample(18, NOW - timedelta(days=11), NOW)['effective_level'],
        )
        capped = score_sample(22, NOW - timedelta(days=30), NOW, decay_cap_days=7)
        self.assertEqual((capped['age_days'], capped['effective_age_days'], capped['selection_score']), (30, 7, 1))
        self.assertEqual(score_sample(16, NOW + timedelta(days=1), NOW)['age_days'], 0)
        self.assertIsNone(score_sample(16, NOW + timedelta(days=1, microseconds=1), NOW))
        self.assertIsNone(score_sample(16, NOW.replace(tzinfo=None), NOW))
        dst = ZoneInfo('America/New_York')
        started, as_of = datetime(2026, 3, 7, 12, tzinfo=dst), datetime(2026, 3, 8, 12, tzinfo=dst)
        self.assertAlmostEqual(score_sample(16, started, as_of)['age_days'], 23 / 24)

    def test_weighted_metric_average_matches_selection_score_without_underflow(self):
        recent = dict(dps=450, **score_sample(16, NOW - timedelta(days=4), NOW))
        older = dict(dps=900, **score_sample(18, NOW - timedelta(days=10), NOW))
        w_recent = recent['time_weight'] * recent['level_weight']
        w_older = older['time_weight'] * older['level_weight']
        expected = (450 * w_recent + 900 * w_older) / (w_recent + w_older)
        self.assertAlmostEqual(weighted_metric_average([recent, older], 'dps', decay_factor=0.8), expected, places=9)
        self.assertEqual(weighted_metric_average([recent, older], 'dps', decay_factor=1.0), 675.0)
        ancient_a = dict(dps=500, **score_sample(16, NOW - timedelta(days=5000), NOW))
        ancient_b = dict(dps=1000, **score_sample(15, NOW - timedelta(days=5000), NOW))
        self.assertAlmostEqual(
            weighted_metric_average([ancient_a, ancient_b], 'dps', decay_factor=0.8),
            (500 * 1.0 + 1000 * 0.8) / 1.8,
            places=9,
        )

    def test_top20_dedupes_within_dungeons_and_preserves_stable_ties(self):
        rows = [
            sample('Old22', 22, 10), sample('Old23', 23, 10),
            sample('Same', 18, 3, region=' us ', realm='Quel Thalas'),
            sample('same', 17, 2, report_code='repeat', encounter_id=str(IRON_DOCKS)),
            sample(' same ', 15, dps=99000, realm='quel-thalas', encounter_id=63062),
            sample('same', 16, region='EU'), sample('same', 16, spec_name='Frost'),
            sample('new16', 16), sample('now15'), sample(' Anonymous '), sample(''),
            sample('naive', fight_started_at=NOW.replace(tzinfo=None)),
            sample('future', days=-2), sample('invalid_damage', dps=float('nan')),
            sample('below_min', 14), sample('untimed', is_timed=False),
        ] + [sample(f'invalid-{encounter}', 30, encounter_id=encounter)
             for encounter in (None, 0, -1, 'unknown')] + [
            sample(f'No.{i}', days=1, report_code=f'{i:02}', dps=700 if i == 9 else 500)
             for i in reversed(range(25))]
        selected = select_spec_samples(rows, as_of=NOW)
        fire = selected[('Mage', 'Fire')]
        self.assertEqual(len(fire), 20)
        self.assertEqual([r['character_name'] for r in fire[:6]],
                         ['new16', 'same', ' same ', 'now15', 'No.9', 'No.0'])
        self.assertNotIn('Old23', [r['character_name'] for r in fire])
        self.assertNotIn('Old22', [r['character_name'] for r in fire])
        self.assertEqual([r['report_code'] for r in fire[5:9]], ['00', '01', '02', '03'])
        capped = select_spec_samples(rows, as_of=NOW, decay_cap_days=7)
        self.assertEqual([r['character_name'] for r in capped[('Mage', 'Fire')][:8]],
                         ['Old23', 'new16', 'same', 'Old22', ' same ', 'now15', 'No.9', 'No.0'])
        self.assertEqual([(r['encounter_id'], r['report_code']) for r in fire
                          if r['character_name'].strip().casefold() == 'same'],
                         [(IRON_DOCKS, 'same'), (63062, ' same ')])
        for encounter, code in ((IRON_DOCKS, 'same'), (63062, ' same ')):
            single = select_spec_samples(rows, as_of=NOW, encounter_id=encounter)
            self.assertEqual([r['report_code'] for r in single[('Mage', 'Fire')]
                              if r['character_name'].strip().casefold() == 'same'], [code])
        self.assertEqual(selected[('Mage', 'Frost')][0]['character_name'], 'same')
        timed = select_spec_samples(rows, as_of=NOW, cutoff_at=NOW, encounter_id=63062)
        self.assertEqual([r['character_name'] for r in timed[('Mage', 'Fire')]], [' same '])

    def test_min_item_level_filters_low_and_missing_samples(self):
        rows = [
            sample('low267', 18, item_level=267.0),
            sample('partial357', 17, item_level=357.0),
            sample('missing', 19, item_level=None),
            sample('scaled380', 15, item_level=380.0),
            sample('higher385', 16, item_level=385.0),
        ]
        filtered = select_spec_samples(rows, as_of=NOW, min_item_level=380)[('Mage', 'Fire')]
        self.assertEqual([r['character_name'] for r in filtered], ['higher385', 'scaled380'])
        unfiltered = select_spec_samples(rows, as_of=NOW, min_item_level=None)[('Mage', 'Fire')]
        self.assertEqual(len(unfiltered), 5)
        with self.assertRaises(ValueError):
            select_spec_samples(rows, as_of=NOW, min_item_level=-1)


class PtrMplusCollectionTests(TestCase):
    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        override = self.settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)

    def fight(self, code='public', **changes):
        fields = dict(fight_id=1, encounter_id=IRON_DOCKS, fight_started_at=NOW, keystone_level=17,
                      duration_ms=1800000, keystone_time_ms=1800000, region='us')
        return PtrMplusFight.objects.create(report_code=code, **{**fields, **changes})

    def test_config_singleton_dry_run_and_default_timer_backfill(self):
        client = FakeWcl(reports_page(wcl_report('public', 2, wcl_fight())))
        result = sync_ptr_mplus(client=client, dry_run=True, lookback_days=3, now=NOW)
        self.assertEqual(result['discovery']['discovered'], 1)
        self.assertEqual(client.calls[0][1]['startTime'], int((NOW - timedelta(days=3)).timestamp() * 1000))
        self.assertFalse(PtrMplusConfig.objects.exists())
        self.assertFalse(PtrMplusFight.objects.exists())
        PtrMplusConfig.objects.create()
        self.assertEqual(get_ptr_mplus_config().dungeon_timers_json, DEFAULT_PTR_DUNGEON_TIMERS)
        self.assertEqual(PtrMplusConfig.objects.count(), 1)

    def test_discovery_scans_unsorted_pages_and_preserves_completed_details(self):
        config = get_ptr_mplus_config()
        known = self.fight('known', fetch_status='fetched', last_error='', rating=None)
        watermark = int((NOW - timedelta(hours=12)).timestamp() * 1000)
        config.last_report_watermark_ms = watermark
        config.save(update_fields=['last_report_watermark_ms'])
        live_start = int(timedelta(hours=58).total_seconds() * 1000)
        client = FakeWcl(
            reports_page(wcl_report('older', 60, wcl_fight(startTime=live_start, endTime=live_start + 1800000),
                                    wcl_fight(2, keystoneTime=1920001)),
                         wcl_report('retail', 0, wcl_fight(), zone=60), more=True),
            reports_page(wcl_report('known', 4, wcl_fight()), wcl_report('newest', 1, wcl_fight()), page=2),
        )
        result = discover_zone_reports(client, config, now=NOW)
        self.assertEqual([call[1]['page'] for call in client.calls], [1, 2])
        self.assertEqual(client.calls[0][1]['zoneId'], 64)
        self.assertEqual(REPORT_OVERLAP_MS, 72 * 60 * 60 * 1000)
        self.assertEqual(client.calls[0][1]['startTime'], watermark - REPORT_OVERLAP_MS)
        self.assertGreaterEqual(int((NOW - timedelta(hours=60)).timestamp() * 1000), client.calls[0][1]['startTime'])
        self.assertEqual((result['complete'], result['eligible'], result['discovered']), (True, 3, 2))
        self.assertEqual(config.last_report_watermark_ms, int((NOW - timedelta(hours=1)).timestamp() * 1000))
        known.refresh_from_db()
        self.assertEqual((known.fetch_status, known.par_time_ms, known.rating), ('fetched', 1920000, 300))
        older = PtrMplusFight.objects.get(report_code='older')
        self.assertEqual(older.fight_started_at, NOW - timedelta(hours=2))
        self.assertEqual(older.dungeon_name, '钢铁码头')

    def test_report_lookback_days_still_use_fixed_24_hour_days(self):
        config = get_ptr_mplus_config()
        start = int((NOW - timedelta(days=7)).timestamp() * 1000)
        initial = FakeWcl(reports_page())
        discover_zone_reports(initial, config, now=NOW, dry_run=True)
        self.assertEqual(initial.calls[0][1]['startTime'], start)
        config.last_report_watermark_ms = int((NOW - timedelta(hours=1)).timestamp() * 1000)
        explicit = FakeWcl(reports_page())
        discover_zone_reports(explicit, config, now=NOW, lookback_days=7, dry_run=True)
        self.assertEqual(explicit.calls[0][1]['startTime'], start)

    def test_iron_docks_missing_settlement_requires_all_four_bosses_and_timely_completion(self):
        config = get_ptr_mplus_config()
        pulls = iron_docks_without_settlement()['dungeonPulls']
        client = FakeWcl(reports_page(wcl_report(
            'iron', 2,
            iron_docks_without_settlement(),
            iron_docks_without_settlement(2, dungeonPulls=[*pulls[:3], dict(encounterID=1754, kill=False)]),
            iron_docks_without_settlement(3, dungeonPulls=pulls[-1:]),
            iron_docks_without_settlement(4, endTime=1920500.1),
            iron_docks_without_settlement(5, keystoneLevel=config.min_keystone_level - 1),
            iron_docks_without_settlement(6, encounterID=60725),
            iron_docks_without_settlement(7, keystoneBonus=1),
            iron_docks_without_settlement(8, keystoneTime=1000000),
            iron_docks_without_settlement(9, kill=True),
            iron_docks_without_settlement(10, endTime=500.4),
            iron_docks_without_settlement(11, dungeonPulls=[*pulls[:3], dict(encounterID=1754, kill=1)]),
            wcl_fight(12, keystoneTime=None, keystoneBonus=1),
            wcl_fight(13, kill=None, keystoneTime=1799000),
            iron_docks_without_settlement(14, endTime=1860500),
            iron_docks_without_settlement(15, endTime=1920500),
        )))
        result = discover_zone_reports(client, config, now=NOW)
        query = client.calls[0][0]
        self.assertNotIn('killType', query)
        self.assertIn('dungeonPulls { encounterID kill }', query)
        self.assertEqual((result['eligible'], result['discovered']), (5, 5))
        self.assertEqual(list(PtrMplusFight.objects.order_by('fight_id').values_list(
            'fight_id', 'keystone_time_ms', 'keystone_bonus', 'is_timed',
        )), [(1, 1800000, None, True), (12, None, 1, True), (13, 1799000, 0, True),
             (14, 1860000, None, True), (15, 1920000, None, True)])

    def test_iron_docks_details_enrich_empty_realm_actor(self):
        config = get_ptr_mplus_config()
        remote = iron_docks_without_settlement()
        discovery = wcl_report('iron-cn', 2, remote)
        discovery['region']['slug'] = 'cn'
        response = detail(fights=[{key: value for key, value in remote.items() if key != 'dungeonPulls'}])
        report = response['reportData']['report']
        report['masterData']['actors'][0]['server'] = ''
        report['combatants']['data'][0]['critSpell'] = 200
        client = FakeWcl(reports_page(discovery), response)
        self.assertEqual(discover_zone_reports(client, config, now=NOW)['discovered'], 1)
        result = fetch_pending_fight_details(client, config, now=NOW)
        self.assertEqual((result['fetched'], result['samples']), (1, 5))
        self.assertIn('fights(fightIDs:[$fightId])', client.calls[1][0])
        self.assertNotIn('killType', client.calls[1][0])
        fact = WclCombatantFact.objects.get(report_code='iron-cn', fight_id=1, actor_id=1)
        self.assertEqual(fact.identity_json['source'], {'id': 1, 'name': '角色1', 'server': ''})
        selected = select_all_spec_samples_from_db(config, as_of=NOW, encounter_id=IRON_DOCKS)
        actor = next(row for row in selected['Mage', 'Fire'] if row['actor_id'] == 1)
        self.assertEqual((actor['realm'], actor['region'], actor['keystone_time_ms']), ('', 'cn', 1800000))
        record = _log_record(actor, config)
        wrong_actor = dict(record, wcl_actor_id=4)
        enriched, mismatch = _enrich_ptr_logs([record, wrong_actor], 'Mage', 'Fire')
        self.assertEqual(enriched['wcl_actor_id'], 1)
        self.assertEqual(enriched['stats_json']['crit']['rating'], 200)
        self.assertEqual(enriched['gear_json'][0]['id'], 123)
        self.assertEqual(enriched['consumables']['potion'], [1236994])
        self.assertEqual(mismatch['stats_json'], {})
        self.assertNotIn('gear_json', mismatch)
        rankings = build_ptr_dps_rankings_payload(config, as_of=NOW)
        iron = rankings['rankings'][f'dungeon:{IRON_DOCKS}']
        self.assertEqual(sum(row['sample_size'] for row in iron), 3)
        fire = build_ptr_spec_stats_payload('Mage', 'Fire', selected['Mage', 'Fire'], config, as_of=NOW)
        self.assertEqual(fire['sample_size'], 2)
        self.assertEqual({run['clear_time_fmt'] for run in fire['selected_runs']}, {'30:00'})
        self.assertEqual(next(row for row in fire['secondary_stats'] if row['key'] == 'crit')['sample_size'], 1)

    def test_incomplete_discovery_never_advances_watermark(self):
        config = get_ptr_mplus_config()
        page = reports_page(wcl_report('first', 2, wcl_fight()), more=True)
        limited = discover_zone_reports(FakeWcl(page), config, now=NOW, max_pages=1)
        self.assertEqual(limited['reason'], 'page_limit')
        deferred = discover_zone_reports(FakeWcl(page, 'budget_wait'), config, now=NOW)
        self.assertTrue(deferred['deferred'])
        self.assertIsNone(PtrMplusConfig.objects.get().last_report_watermark_ms)
        self.assertEqual(PtrMplusFight.objects.count(), 1)
        final = discover_zone_reports(FakeWcl(page, reports_page(page=2)), config, now=NOW)
        self.assertTrue(final['complete'])
        self.assertEqual(final['discovered'], 0)
        self.assertIsNotNone(PtrMplusConfig.objects.get().last_report_watermark_ms)

    def test_discovery_default_covers_1500_reports_with_a_30_report_query(self):
        responses = [
            reports_page(*(wcl_report(f'report-{page}-{i}', 2) for i in range(30)), page=page, more=True)
            for page in range(1, 51)
        ]
        config = get_ptr_mplus_config()
        for discover in (
            lambda client: discover_zone_reports(client, config, now=NOW, dry_run=True),
            lambda client: sync_ptr_mplus(client=client, now=NOW, dry_run=True)['discovery'],
        ):
            client = FakeWcl(*responses)
            result = discover(client)
            self.assertEqual((result['pages'], result['reports'], result['reason']), (50, 1500, 'page_limit'))
            self.assertEqual([variables['page'] for _, variables in client.calls], list(range(1, 51)))
            self.assertTrue(all('limit:30, page:$page' in query for query, _ in client.calls))

    def test_detail_pagination_writes_shared_facts_and_preserves_five_roster_samples(self):
        fight = self.fight()
        first = detail()
        report = first['reportData']['report']
        last_combatant = report['combatants']['data'].pop()
        report['combatants']['nextPageTimestamp'] = 1000
        report['consumableEvents']['nextPageTimestamp'] = 1400
        client = FakeWcl(first,
                         {'reportData': {'report': {'combatants': events(last_combatant)}}},
                         {'reportData': {'report': {'consumableEvents': events(
                             {'targetID': 1, 'abilityGameID': 451921, 'type': 'applybuff'})}}})
        result = fetch_fight_detail(client, fight, now=NOW)
        self.assertEqual((result['status'], result['samples']), ('fetched', 5))
        self.assertEqual(client.calls[1][1]['start'], 1000)
        self.assertEqual(client.calls[2][1]['useStart'], 1400)
        fire = PtrMplusSample.objects.get(actor_id=1)
        self.assertEqual((fire.spec_name, fire.dps, fire.active_dps, fire.item_level), ('Fire', 500, 1000, 380))
        frost = PtrMplusSample.objects.get(actor_id=5)
        self.assertEqual((frost.spec_name, frost.has_combatant_info), ('Frost', False))
        self.assertEqual(list(PtrMplusSample.objects.order_by('actor_id').values_list('role', flat=True)),
                         ['dps', 'tank', 'healer', 'dps', 'dps'])
        self.assertEqual(WclCombatantFact.objects.count(), 4)
        fact = WclCombatantFact.objects.get(actor_id=1)
        self.assertEqual(fact.identity_json['source'], {'id': 1, 'name': '角色1', 'server': 'Quel-Thalas'})
        self.assertEqual(fact.gear_document.payload[0]['temporaryEnchant'], 8051)
        self.assertEqual(WclConsumableObservation.objects.count(), 5)
        self.assertEqual(WclConsumableObservation.objects.get(actor_id=1).payload, {
            'food': [451921], 'flask': [1235108], 'potion': [1236994], 'healing': [], 'weapon': [8051],
        })
        self.assertEqual(fetch_fight_detail(client, fight, now=NOW)['status'], 'skipped')
        self.assertEqual(len(client.calls), 3)

    def test_detail_admission_and_permission_without_partial_writes(self):
        config = get_ptr_mplus_config()
        first = self.fight('high', keystone_level=20)
        second = self.fight('low', keystone_level=17)
        response = detail()
        response['reportData']['report']['consumableEvents']['nextPageTimestamp'] = 1400
        client = FakeWcl(response, 'quota_exhausted')
        deferred = fetch_pending_fight_details(client, config, now=NOW)
        self.assertEqual((deferred['attempted'], deferred['deferred']), (1, True))
        self.assertEqual(client.calls[0][1]['code'], 'high')
        self.assertFalse(PtrMplusSample.objects.exists())
        self.assertFalse(WclCombatantFact.objects.exists())
        first.refresh_from_db()
        self.assertEqual(first.fetch_status, 'pending')
        denied = fetch_pending_fight_details(FakeWcl('permission'), config, max_fights=1, now=NOW)
        self.assertEqual(denied['permission'], 1)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((first.fetch_status, second.fetch_status), ('permission', 'pending'))

    def test_empty_and_wrong_zone_details_do_not_populate_shared_store(self):
        empty = self.fight('empty')
        wrong = self.fight('wrong')
        self.assertEqual(fetch_fight_detail(FakeWcl(detail(fights=[wcl_fight(friendlyPlayers=[])])),
                                            empty, now=NOW)['status'], 'empty')
        self.assertEqual(fetch_fight_detail(FakeWcl(detail(zone={'id': 60})), wrong, now=NOW)['reason'],
                         'report_identity_mismatch')
        self.assertFalse(PtrMplusSample.objects.exists())
        self.assertFalse(WclCombatantFact.objects.exists())
        self.assertFalse(WclConsumableObservation.objects.exists())

    def test_default_sync_uses_shared_budget_and_writes_audit(self):
        result = WclResult(payload={'data': reports_page(wcl_report('public', 2, wcl_fight()))})
        with patch.object(PtrWclClient, '_get_wcl_token', return_value='fixture-token'), \
             patch('botend.services.wcl_api_budget.graphql_request', return_value=result) as transport:
            summary = sync_ptr_mplus(skip_details=True, now=NOW)
        self.assertEqual(transport.call_args.args[1], 'fixture-token')
        self.assertEqual(transport.call_args.args[3]['zoneId'], 64)
        config = PtrMplusConfig.objects.get()
        self.assertEqual(config.last_synced_at, NOW)
        self.assertEqual(config.last_sync_summary, summary)

    def test_database_cutoff_filters_without_deleting_and_cli_covers_all_specs(self):
        config = get_ptr_mplus_config()
        now = django_timezone.now()
        old = self.fight('old', keystone_level=26, fight_started_at=now - timedelta(days=10), fetch_status='fetched')
        recent = self.fight('recent', keystone_level=15, fight_started_at=now, fetch_status='fetched')
        other = self.fight('other', zone_id=60, fetch_status='fetched')
        for fight in (old, recent, other):
            PtrMplusSample.objects.create(fight=fight, actor_id=1, class_name='Mage', spec_name='Fire',
                                         role='dps', character_name='法师', realm='Quel-Thalas', region='US',
                                         dps=120, item_level=380)
        low_ilvl = self.fight('low-ilvl', keystone_level=28, fight_started_at=now, fetch_status='fetched')
        PtrMplusSample.objects.create(fight=low_ilvl, actor_id=2, class_name='Mage', spec_name='Fire',
                                     role='dps', character_name='低装等', realm='Silvermoon', region='EU',
                                     dps=50, item_level=267)
        PtrMplusSample.objects.create(fight=low_ilvl, actor_id=3, class_name='Mage', spec_name='Fire',
                                     role='dps', character_name='缺装等', realm='Silvermoon', region='EU',
                                     dps=50, item_level=None)
        self.assertEqual(select_all_spec_samples_from_db(config, as_of=now)[('Mage', 'Fire')][0]['report_code'], 'old')
        self.assertEqual([r['report_code'] for r in select_all_spec_samples_from_db(config, as_of=now)[('Mage', 'Fire')]],
                         ['old'])
        config.cutoff_at = now - timedelta(days=1)
        config.save(update_fields=['cutoff_at'])
        output = StringIO()
        with patch('botend.management.commands.sync_ptr_mplus_stats.sync_ptr_mplus') as sync:
            call_command('sync_ptr_mplus_stats', '--summary-only', stdout=output)
            sync.assert_not_called()
        pool = json.loads(output.getvalue())['pool']
        self.assertEqual((pool['samples'], len(pool['specs'])), (4, 40))
        fire = next(row for row in pool['specs'] if (row['class_name'], row['spec_name']) == ('Mage', 'Fire'))
        self.assertEqual((fire['coverage'], fire['avg_keystone_level']), ('1/20', 15))
        self.assertEqual(PtrMplusSample.objects.count(), 5)
        with self.assertRaises(CommandError):
            call_command('sync_ptr_mplus_stats', '--max-pages', '0', stdout=StringIO())
        with patch('botend.management.commands.sync_ptr_mplus_stats.sync_ptr_mplus', return_value={}) as sync:
            call_command('sync_ptr_mplus_stats', '--dry-run', stdout=StringIO())
            sync.assert_called_once_with(lookback_days=None, max_pages=50, max_fights=120,
                                         skip_discover=False, skip_details=False, dry_run=True)
            sync.reset_mock()
            call_command('sync_ptr_mplus_stats', '--lookback-days=3', '--max-pages=4', '--max-fights=6',
                         '--skip-discover', '--skip-details', '--dry-run', stdout=StringIO())
            sync.assert_called_once_with(lookback_days=3, max_pages=4, max_fights=6,
                                         skip_discover=True, skip_details=True, dry_run=True)

    def test_csv_timer_sync_preserves_config_and_prefers_challenge_id(self):
        config = get_ptr_mplus_config()
        config.dungeon_timers_json['63062'].update(par_time_ms=1800000, custom='保留')
        config.last_report_watermark_ms = 123456
        config.save()
        with TemporaryDirectory() as root, patch('botend.management.commands.sync_ptr_mplus_stats.sync_ptr_mplus') as sync:
            path = Path(root) / 'MapChallengeMode.csv'
            path.write_text('ID,MapID,CriteriaCount_0\n593,3062,1950\n999,3062,1800\n'
                            '888,1195,1921\n541,725,0\n251,1841,1.2\n', encoding='utf-8-sig')
            for changed in (True, False):
                output = StringIO()
                call_command('sync_ptr_mplus_stats', '--timers-csv', str(path), stdout=output)
                self.assertIs(json.loads(output.getvalue())['timers_changed'], changed)
            path.write_text('ID,MapID,CriteriaCount_0\n593,3062,-1\n', encoding='utf8')
            with self.assertRaises(CommandError):
                call_command('sync_ptr_mplus_stats', '--timers-csv', str(path), stdout=StringIO())
            sync.assert_not_called()
        config.refresh_from_db()
        expected = dict(DEFAULT_PTR_DUNGEON_TIMERS)
        expected['63062'] = dict(expected['63062'], par_time_ms=1950000, custom='保留')
        expected[str(IRON_DOCKS)] = dict(expected[str(IRON_DOCKS)], par_time_ms=1921000)
        self.assertEqual(config.dungeon_timers_json, expected)
        self.assertEqual(config.last_report_watermark_ms, 123456)

    def test_default_timer_sync_is_explicit_offline_and_idempotent(self):
        config = get_ptr_mplus_config()
        config.dungeon_timers_json = {str(IRON_DOCKS): {'par_time_ms': 1800000}}
        config.sample_cap_per_spec = 17
        config.last_report_watermark_ms = 1790000000000
        config.save()
        command = 'botend.management.commands.sync_ptr_mplus_stats'
        with patch(f'{command}.sync_ptr_mplus') as sync:
            call_command('sync_ptr_mplus_stats', '--summary-only', stdout=StringIO())
            config.refresh_from_db()
            self.assertEqual(config.dungeon_timers_json, {str(IRON_DOCKS): {'par_time_ms': 1800000}})
            for changed in (True, False):
                output = StringIO()
                call_command('sync_ptr_mplus_stats', '--sync-default-timers', stdout=output)
                self.assertIs(json.loads(output.getvalue())['default_timers_changed'], changed)
                config.refresh_from_db()
                self.assertEqual(config.dungeon_timers_json, DEFAULT_PTR_DUNGEON_TIMERS)
                self.assertEqual((config.sample_cap_per_spec, config.last_report_watermark_ms), (17, 1790000000000))
            output = StringIO()
            call_command('sync_ptr_mplus_stats', '--sync-default-timers', '--recompute-only', stdout=output)
            self.assertEqual(json.loads(output.getvalue())['publish']['total_specs'], 40)
            sync.assert_not_called()

    def test_monitor_runs_hourly_and_respects_disabled_config(self):
        from LMonitor.config import Monitor_Type_BaseObject_List

        self.assertIs(Monitor_Type_BaseObject_List[-1], PtrMplusMonitor)
        self.assertIn('PtrMplusMonitor', LONG_MONITOR_TASKS)
        wait = monitor_default_wait_time('PtrMplusMonitor')
        self.assertEqual(wait, 3600)
        plugin_index = len(Monitor_Type_BaseObject_List) - 1
        task = MonitorTask.objects.create(name='PtrMplusMonitor', target='', type=plugin_index,
                                          last_scan_time=NOW, wait_time=21600)
        sync_monitortasks_from_plugin_list(Monitor_Type_BaseObject_List, skip_indexes=range(plugin_index))
        task.refresh_from_db()
        self.assertEqual(task.wait_time, wait)
        self.assertIsNone(monitor_task_due_at(task, now=NOW + timedelta(minutes=59)))
        self.assertEqual(monitor_task_due_at(task, now=NOW + timedelta(hours=1)), NOW + timedelta(hours=1))
        monitor = PtrMplusMonitor(None, task)
        summary = dict(enabled=True, discovery={'discovered': 2}, details={'fetched': 1},
                       spec_count=3, synced_at=NOW.isoformat())
        with patch('botend.controller.plugins.portal.PtrMplusMonitor.sync_ptr_mplus', return_value=summary) as sync:
            self.assertTrue(monitor.scan())
            sync.assert_called_once_with(client=monitor)
            config = get_ptr_mplus_config()
            config.enabled = False
            config.save(update_fields=['enabled'])
            self.assertTrue(monitor.scan())
            self.assertEqual(sync.call_count, 1)
        task.refresh_from_db()
        self.assertEqual(json.loads(task.flag), summary)

    def test_manual_sync_reuses_registered_task_admission(self):
        MonitorTask.objects.create(name='PtrMplusMonitor', target='')
        with patch('botend.management.commands.sync_ptr_mplus_stats.monitor_task_execution',
                   side_effect=MonitorTaskAdmissionBusy('已有采集运行')) as admission, \
             patch('botend.management.commands.sync_ptr_mplus_stats.sync_ptr_mplus') as sync:
            with self.assertRaisesMessage(CommandError, '已有采集运行'):
                call_command('sync_ptr_mplus_stats', stdout=StringIO())
            admission.assert_called_once_with('PtrMplusMonitor')
            sync.assert_not_called()

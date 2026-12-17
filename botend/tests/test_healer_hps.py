"""治疗统计端到端离线回归。"""
import io
from contextlib import nullcontext
from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from botend.constants.wow import SPEC_ROLE
from botend.controller.plugins.portal.SpecDetailRankingMonitor import SpecDetailRankingMonitor
from botend.models import PtrMplusFight, PtrMplusSample, SeasonMeta, SpecDungeonRanking, SpecRaidRanking
from botend.services import ptr_mplus_collector as collector
from botend.services.ptr_mplus_spec_stats import publish_ptr_mplus_snapshots
from botend.services.mplus_dps_rankings_service import publish_current_mplus_dps_rankings
from botend.services.spec_stats_snapshot import read_log_projection
from botend.tests.test_ptr_mplus_collection import FakeWcl, IRON_DOCKS, detail

MONITOR = 'botend.controller.plugins.portal.SpecDetailRankingMonitor'


class HealingTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.media = Path(tmp.name) / 'media'
        self.enterContext(self.settings(MEDIA_ROOT=str(self.media), WCL_MIN_FREE_DISK_BYTES=1,
                                        SPEC_AGGREGATION_WORK_ROOT=Path(tmp.name) / 'private'))
        self.now = timezone.now()

    def fight(self, code):
        return PtrMplusFight.objects.create(
            report_code=code, fight_id=1, encounter_id=IRON_DOCKS, fight_started_at=self.now,
            keystone_level=17, duration_ms=1800000, keystone_time_ms=1800000, region='us', is_timed=True)

    def test_ptr_healing(self):
        response = detail(healing={'data': {'totalTime': 1800000, 'entries': [
            dict(id=3, total=180000000, activeTime=900000), dict(id=1, total=0)]}})
        fight = self.fight('First')
        client = FakeWcl(response)
        collector.fetch_fight_detail(client, fight)
        self.assertIn('dataType:Healing', client.calls[0][0])
        self.assertEqual(fight.samples.get(actor_id=1).hps, 0)
        row = fight.samples.get(role='healer')
        self.assertEqual((row.dps, row.hps, row.active_hps), (1500, 100000, 200000))
        old = self.fight('Old')
        collector.fetch_fight_detail(FakeWcl(detail()), old)
        old.samples.filter(role='healer').update(dps=999999, character_name='旧数据')
        publish_ptr_mplus_snapshots()
        data = self.client.get('/portal/api/ptr/mplus/dps-rankings/').json()['data']
        healer = data['role_rankings']['healer']['overall'][0]
        self.assertEqual((healer['metric'], healer['average_hps'], healer['sample_size']), ('hps', 100000, 1))
        page = self.client.get('/portal/ptr/spec/Druid/Restoration/')
        self.assertContains(page, '平均 HPS')
        self.assertContains(page, '活跃 HPS')
        self.assertNotContains(page, '旧数据')
        self.assertContains(self.client.get('/portal/ptr/specs/'), 'HPS')
        api = FakeWcl('rate_limit', response)
        with patch.object(collector, 'PtrWclClient', return_value=api):
            def run(*args):
                call_command('sync_ptr_mplus_stats', '--backfill-healing', '--limit', '1', *args, stdout=io.StringIO())
            run('--dry-run')
            self.assertFalse(api.calls)
            run()
            self.assertIsNone(old.samples.get(role='healer').hps)
            run()
            run()
        self.assertEqual(len(api.calls), 2)
        self.assertNotIn('DamageDone', api.calls[1][0])
        self.assertEqual(old.samples.get(role='healer').hps, 100000)
        self.assertEqual(old.samples.get(role='healer').dps, 999999)

    def test_roles(self):
        monitor = SpecDetailRankingMonitor(None, None)
        with patch.object(monitor, '_fetch_rankings_with_retry', return_value=dict(rankings=[], hasMorePages=False)) as api:
            for identity, role in SPEC_ROLE.items():
                monitor._select_ranking_headers(1, *identity)
                self.assertEqual(api.call_args.args[3], 'hps' if role == 'healer' else 'dps')

    def test_page_checkpoint_is_metric_specific(self):
        monitor = SpecDetailRankingMonitor(None, None)
        monitor._cycle = SimpleNamespace(pk=1, season_id=2)
        with (patch(MONITOR + '.fenced_cycle', return_value=nullcontext()),
              patch('botend.services.spec_aggregation_cache.load_work',
                    return_value=dict(rankings=[], hasMorePages=False)) as cache):
            monitor._select_ranking_headers(4, 'Priest', 'Holy', difficulty=5)
            self.assertEqual(cache.call_args.args[1], 'ranking-page:4:Priest:Holy:hps:5:1')
            monitor._select_ranking_headers(4, 'Warrior', 'Protection')
            self.assertEqual(cache.call_args.args[1], 'ranking-page:4:Warrior:Protection:dps:None:1')

    def test_live(self):
        season = SeasonMeta.objects.create(
            season_key='healer', season_name='测试赛季', is_active=True, mplus_zone_id=1, raid_zone_id=2,
            mplus_encounters=[dict(id=i, name='Iron Docks') for i in range(1, 9)],
            raid_encounters=[dict(id=10, name='Boss')])
        first = next(k for k, v in SPEC_ROLE.items() if v == 'healer')
        prefix = '/portal/spec/' + '/'.join(first)
        fields = dict(season_id=season.pk, class_name=first[0], spec_name=first[1], dps=999999,
                      character_name='Old', realm='Old', region='us', report_code='Old', fight_id=1,
                      fight_started_at=self.now)
        for i in range(1, 9):
            SpecDungeonRanking.objects.create(**fields, dungeon_id=i, dungeon_name='Iron Docks')
            SpecDungeonRanking.objects.create(**dict(fields, class_name='Mage', spec_name='Fire', dps=250000),
                                              dungeon_id=i, dungeon_name='Iron Docks')
        raid = {k: v for k, v in fields.items() if k != 'fight_started_at'}
        SpecRaidRanking.objects.create(**raid, boss_id=10, boss_name='Boss', difficulty=5)
        payload = publish_current_mplus_dps_rankings(season)
        self.assertFalse(payload['role_rankings']['healer']['overall'])
        directory = self.media / 'aggregated' / str(season.pk) / first[0] / first[1]
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / 'dungeon.json'
        path.write_text('{"_data_contract":"wcl-log-v2","summary":{"dps":{"avg":999999}}}', encoding='utf8')
        self.assertFalse(read_log_projection(path))
        def fetch(eid, cls, spec, metric, **kwargs):
            self.assertEqual((cls, spec, metric), (*first, 'hps'))
            return dict(hasMorePages=False, rankings=[dict(
                name='Healer', server=dict(name='Realm', region='us'), report=dict(code='Real', fightID=eid),
                amount=178000, hardModeLevel=18, duration=800000, startTime=int(self.now.timestamp()*1000))])
        with patch(MONITOR + '.time.sleep'), patch.object(SpecDetailRankingMonitor, 'fetch_wcl_rankings', side_effect=fetch) as api:
            for _ in range(2):
                call_command('refresh_healer_hps_rankings', '--apply', '--limit-specs', '1', stdout=io.StringIO())
            self.assertEqual(api.call_count, 10)
        self.assertEqual(SpecDungeonRanking.objects.filter(metric='dps', class_name='Mage').count(), 8)
        self.assertEqual(SpecRaidRanking.objects.filter(metric='hps').count(), 2)
        data = self.client.get('/portal/api/mplus/dps-rankings/').json()
        self.assertEqual(data['role_rankings']['healer']['overall'][0]['average_hps'], 178000)
        self.assertEqual(data['rankings']['overall'][0]['average_dps'], 250000)
        for suffix in ('/dungeons/', '/raid/?boss_id=10'):
            page = self.client.get(prefix + suffix)
            self.assertContains(page, '平均 HPS')
            self.assertContains(page, '178000')
            self.assertNotContains(page, '999999')
        self.assertContains(self.client.get('/portal/specs/'), 'HPS')

    def test_pre_0317_frozen_cycle_publishes_empty_healing_snapshots(self):
        from botend.controller.plugins.portal.SpecDetailAggregationMonitor import SpecDetailAggregationMonitor
        from botend.models import WclCollectionCycle
        from botend.services.wcl_collection_cycle import active_cycle, frozen_combatant_records

        season = SeasonMeta.objects.create(
            season_key='legacy', season_name='旧周期', is_active=True, mplus_zone_id=1, raid_zone_id=2,
            mplus_encounters=[dict(id=1, name='Iron Docks')], raid_encounters=[dict(id=10, name='Boss')])
        healers = [key for key, role in SPEC_ROLE.items() if role == 'healer']
        self.assertEqual(len(healers), 7)
        specs = healers + [('Mage', 'Fire')]
        frozen, classes = {}, {}
        for cls, spec in specs:
            classes.setdefault(cls, []).append(spec)
            fields = dict(season_id=season.pk, class_name=cls, spec_name=spec, dps=999999,
                          character_name=spec, realm='Realm', region='us', report_code='Old', fight_id=1)
            dungeon = SpecDungeonRanking.objects.create(**fields, dungeon_id=1, dungeon_name='Iron Docks')
            raid = SpecRaidRanking.objects.create(**fields, boss_id=10, boss_name='Boss', difficulty=5)
            frozen[f'{cls}/{spec}'] = {'1': [dungeon.pk]}
            frozen[f'raid:{cls}/{spec}'] = {'5:10': [raid.pk], '4:10': []}
        cycle = WclCollectionCycle.objects.create(
            season=season, slot=self.now, phase='aggregating', collected_at=self.now, selected_samples=frozen)
        self.assertEqual(len(frozen_combatant_records(cycle)), 2 * len(specs))
        with patch(SpecDetailAggregationMonitor.__module__ + '.CLASS_SPEC_MAP', classes):
            success = SpecDetailAggregationMonitor(None, None).scan('')
        cycle.refresh_from_db()
        self.assertTrue(success, cycle.error)
        self.assertEqual(cycle.phase, 'published')
        self.assertIsNone(active_cycle(season.pk))
        for cls, spec in specs:
            directory = self.media / 'aggregated' / str(season.pk) / cls / spec
            dungeon = read_log_projection(directory / 'dungeon.json', 'dungeon-all')
            raid = read_log_projection(directory / 'raid.json')
            expected = ('hps', 0) if (cls, spec) in healers else ('dps', 1)
            self.assertEqual((dungeon['metric'], dungeon['dungeons'][0]['sample_size']), expected)
            self.assertEqual(dungeon['summary']['sample_size'], expected[1])
            self.assertEqual((raid['metric'], raid['zone_groups'][0]['bosses'][0]['sample_size']), expected)

    def test_missing_frozen_healer_references_still_fail(self):
        from botend.services.dungeon_aggregation import aggregate_dungeon
        from botend.services.raid_aggregation import select_raid_records

        season = SeasonMeta.objects.create(season_key='missing', season_name='缺失',
            mplus_zone_id=1, raid_zone_id=2, mplus_encounters=[dict(id=1, name='Iron Docks')])
        with self.assertRaisesRegex(ValueError, 'Frozen dungeon ranking references are missing'):
            aggregate_dungeon(season, 'Priest', 'Holy', self.media / 'dungeon.json', None,
                              selected_ids={'1': [999]})
        with self.assertRaisesRegex(ValueError, '团本冻结样本引用已丢失'):
            select_raid_records(season.pk, 10, 'Priest', 'Holy', 5, selected_ids=[999])

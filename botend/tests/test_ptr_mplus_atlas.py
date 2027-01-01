"""覆盖真实采集入口会遇到的归属、增量和缺数据行为。"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone as django_timezone

from botend.controller.plugins.portal.PtrMplusMonitor import PtrMplusMonitor
from botend.models import PtrAtlasAsset, PtrAtlasBuild, PtrAtlasDungeon, PtrAtlasSample, PtrMplusFight
from botend.services.ptr_mplus_atlas.mechanics import spell_mechanics
from botend.services.ptr_mplus_atlas.observations import collect_observations, fight_evidence
from botend.services.ptr_mplus_atlas.storage import cached_runs, prepare_sample, project_dungeon, refresh_discovered, store_sample

START = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)
CODE = 'AbCdEfGh12345678'


def report(*, encounter=60725, kill=True, pulls=(), events=()):
    return dict(players=[dict(id=i, name=f'Player{i}', server='PTR') for i in range(1, 6)],
                code=CODE, zone=64, time=START.timestamp() * 1000, actors=[
        dict(id=10, gameID=43537, original='', name='Stonecore Earthshaper', type='NPC', subType='NPC', petOwner=None),
        dict(id=11, gameID=9012, name='召唤物', type='NPC', subType='Unknown', petOwner=None),
        dict(id=12, gameID=742, name='玩家宠物', type='NPC', subType='NPC', petOwner=1),
        dict(id=1, gameID=0, name='玩家', type='Player', subType='Mage', petOwner=None),
    ], fight=dict(friendlyPlayers=list(range(1, 6)), id=3, encounterID=encounter, keystoneLevel=16, kill=kill, startTime=1000,
                  endTime=121000, dungeonPulls=list(pulls)), events=list(events))


def event(kind, sid, source=10, target=1, **other):
    return dict(timestamp=2000, type=kind, abilityGameID=sid, sourceID=source, targetID=target, **other)


class PtrMplusAtlasTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.version = '12.2.0.71371'
        cls.build = PtrAtlasBuild.objects.create(version=cls.version, zone_id=64, released_at=START - timedelta(days=1))
        cls.digest = 'f' * 64
        PtrAtlasAsset.objects.create(digest=cls.digest, media_type='image/webp', content=b'fixture')
        cls.dungeon = PtrAtlasDungeon.objects.create(build=cls.build, map_id=725, encounter_id=60725, name='巨石之核',
            client_data=dict(id=725, name='巨石之核', icon=None, bosses=[], journal=[],
                             floors=[dict(id=2, image=cls.digest)], bounds={'2': [-1, -1, 1, 1]}, names={},
                             spells={'1330552': dict(name='群体净化', description='对敌人施放净化。')}))
        project_dungeon(cls.dungeon)
        cls.discovered = PtrMplusFight.objects.create(report_code=CODE, fight_id=3, zone_id=64, encounter_id=60725,
            keystone_level=16, is_timed=True, fight_started_at=START + timedelta(seconds=1))

    def test_pattern_sample_lookup_unsorted_and_unambiguous(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from botend.services.ptr_mplus_atlas.storage import supplement_patterns

        with patch('botend.services.ptr_mplus_atlas.storage.fetch_report') as fetch:
            self.assertEqual(supplement_patterns(CODE, 3, Mock()), '非当前公开场次')
            run = dict(code=CODE, fight=3)
            self.dungeon.projection = {'runs': [run]}
            self.dungeon.save(update_fields=['projection'])
            self.dungeon.samples.create(report_code=CODE, fight_id=3, started_at=START,
                                        observations={'patterns': []})
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(supplement_patterns(CODE, 3, Mock()), '已补证')
            reads = [q['sql'] for q in queries if PtrAtlasSample._meta.db_table in q['sql']]
            self.assertTrue(reads)
            for sql in reads:
                self.assertNotIn('ORDER BY', sql.upper())
            other = PtrAtlasDungeon.objects.create(build=self.build, map_id=1195, encounter_id=161195,
                                                   name='钢铁码头', projection={'runs': [run]})
            other.samples.create(report_code=CODE, fight_id=3, started_at=START)
            self.assertEqual(supplement_patterns(CODE, 3, Mock()), '场次匹配多个副本')
            fetch.assert_not_called()

    def test_pattern_pairs_are_unique_and_local(self):
        from copy import deepcopy
        from botend.services.ptr_mplus_atlas.storage import supplement_patterns, review_projection
        pulls = [dict(id=i, encounterID=0, kill=True, startTime=t, endTime=t + 10000)
                 for i, t in enumerate((1000, 11000), 1)]
        src = report(pulls=pulls, events=[
            event('applybuff', 23920, 1), dict(event('cast', 99, sourceInstance=1), timestamp=3000),
            dict(event('removebuff', 23920, 1), timestamp=3200),
            dict(event('damage', 23920, 1, 10, targetInstance=1), timestamp=3400),
        ])
        src.update(full_events=True, aura_lifecycle=True)
        src['players'][0]['subType'] = 'Warrior'

        def prepare(r):
            return prepare_sample(r, self.dungeon.client_data, player_roles={})

        evidence, obs = prepare(src)
        self.assertEqual(obs['patterns'], [dict(npc=43537, spell=99, wave=1, pairs=[[200, 200]])])
        self.assertEqual(review_projection(obs)['patterns'], obs['patterns'])
        for changes in ({'targetInstance': None}, {'targetInstance': 2}, {'sourceID': 2}, {'timestamp': 11001}, {'timestamp': 3800}):
            bad = deepcopy(src)
            bad['events'][-1].update(changes)
            self.assertFalse(prepare(bad)[1]['patterns'])
        for extra in (dict(event('cast', 98), timestamp=3100), src['events'][-1],
                      dict(event('cast', 99, sourceInstance=1), timestamp=8000)):
            self.assertFalse(prepare(dict(src, events=src['events']+[extra]))[1]['patterns'])
        self.assertFalse(prepare(dict(src, players=[]))[1]['patterns'])
        obs.pop('patterns')
        store_sample(self.dungeon, evidence, obs)
        with patch('botend.services.ptr_mplus_atlas.storage.fetch_report', return_value=src) as fetch:
            self.assertEqual(supplement_patterns(CODE, 3, Mock()), '非当前公开场次')
            project_dungeon(self.dungeon)
            old = deepcopy(self.dungeon.projection)
            cached = Mock()
            cached.read_bytes.return_value = json.dumps(dict(src, zone=66)).encode()
            self.assertEqual(supplement_patterns(CODE, 3, replay=cached), '缓存不是同区完整事件')
            drift = deepcopy(src)
            drift['fight']['dungeonPulls'][0]['endTime'] -= 1
            cached.read_bytes.return_value = json.dumps(drift).encode()
            self.assertIn('不一致', supplement_patterns(CODE, 3, replay=cached))
            self.assertEqual(supplement_patterns(CODE, 3, Mock()), '已保存实战配对')
            self.assertEqual(supplement_patterns(CODE, 3, Mock()), '已补证')
            self.assertEqual(fetch.call_count, 1)
            self.dungeon.refresh_from_db()
            saved = self.dungeon.samples.get().observations
            self.assertEqual(self.dungeon.projection['runs'][0].pop('patterns'), saved.pop('patterns'))
            self.assertEqual(self.dungeon.projection, old)
            self.assertEqual(saved, obs)

    def test_pattern_summon_unique_targets_and_uncovered(self):
        pulls = [dict(id=1, encounterID=0, kill=True, startTime=1000, endTime=11000)]
        events = [dict(event('summon', 71, target=11, targetInstance=n), timestamp=t-4)
                  for t, group in [(2000, [1, 2, 3]), (3000, [4, 4]), (4000, [None])] for n in group]
        events.extend(dict(event('cast', 70), timestamp=t) for t in range(2000, 6000, 1000))
        src = report(pulls=pulls, events=sorted(events, key=lambda e: e['timestamp']))
        src['full_events'] = True
        src['abilities'] = [dict(gameID=i, name='召唤测试') for i in (70, 71)]
        for e in src['events']:
            e.update(sourceInstance=1)
        _, obs = prepare_sample(src, self.dungeon.client_data, player_roles={})
        self.assertEqual(obs['patterns'][0]['summons'], [dict(child=71, casts=4, recorded=6, matched=6,
                                                            covered=3, verified={'3': 1})])

    def test_pattern_player_dispel_without_source_instance(self):
        pulls = [dict(id=i, encounterID=0, kill=True, startTime=t, endTime=t + 3000)
                 for i, t in enumerate((1000, 5000), 1)]

        def rows(events):
            src = report(pulls=pulls, events=events)
            src.update(full_events=True, aura_lifecycle=True)
            return prepare_sample(src, self.dungeon.client_data, player_roles={})[1]['patterns']

        apply = event('applydebuff', 1214038)
        remove = dict(event('removedebuff', 1214038), timestamp=2200)
        own = dict(event('dispel', 5487, 1, 1, extraAbilityGameID=1214038), timestamp=2200)
        team = dict(own, sourceID=2, abilityGameID=88423)
        # 无普通施法锚点，同毫秒移除在解除前或后都能核对。
        sequence = [apply, remove, own, dict(apply, timestamp=2400),
                    dict(team, timestamp=2600), dict(remove, timestamp=2600)]
        row, = rows(sequence + [dict(e, timestamp=e['timestamp'] + 800) for e in sequence])
        self.assertEqual(row['cleanses'], {'5487': {'self': 2}, '88423': {'party': 2}})
        self.assertEqual(row['unknown_instance'], row['cleanses'])
        for events in ([apply, dict(own, timestamp=5100)], [apply, dict(own, targetID=2)],
                       [apply, dict(own, extraAbilityGameID=10)], [apply, dict(apply, sourceID=11), own],
                       [apply, dict(apply, sourceInstance=1), own], [apply, own, team],
                       [dict(apply, type='refreshdebuff'), own],
                       [dict(apply, sourceInstance=1), own, dict(remove, sourceInstance=2)],
                       [apply, own, dict(remove, sourceID=11)], [apply, dict(remove, timestamp=2100), own],
                       [apply, event('cast', 10, sourceInstance=1), event('cast', 10, sourceInstance=2), own]):
            self.assertFalse(rows(events))

    def test_pattern_periodic_tail_needs_its_own_wave_anchor(self):
        pulls = [dict(id=i, encounterID=0, kill=True, startTime=t, endTime=t + 7000)
                 for i, t in enumerate((1000, 8000), 1)]
        roles = {1: 'tank', 2: 'healer', 3: 'dps', 4: 'dps', 5: 'dps'}
        start = event('cast', 266265, sourceInstance=4, target=2)
        ticks = [dict(event('damage', 266265, sourceInstance=4, target=2, tick=True), timestamp=t)
                 for t in (9000, 10497, 11999, 13499)]
        for anchor in (None, 5, 4):
            events = [start]
            if anchor:
                events.append(dict(event('cast', 42, sourceInstance=anchor), timestamp=8100))
            src = report(pulls=pulls, events=events + ticks)
            src['full_events'] = True
            _, obs = prepare_sample(src, self.dungeon.client_data, player_roles=roles)
            rows = [r for r in obs['patterns'] if r['wave'] == 2 and r['spell'] == 266265]
            if anchor == 4:
                self.assertEqual(rows[0]['ticks'], [[3, 1497, 1502]])
                self.assertEqual(rows[0]['roles']['tick'], [0, 4])
            else:
                self.assertEqual(obs['review']['counts']['unassigned'], 4)
                self.assertEqual(rows, [])

    def test_pattern_separate_channels_and_timings(self):
        src = report(pulls=[dict(id=1, encounterID=0, kill=True, startTime=1000, endTime=12000)],
                     events=[event('cast', 45), event('damage', 45, target=2), event('applydebuff', 45),
                             dict(event('dispel', 57, 2, 1, extraAbilityGameID=45), timestamp=2020),
                             dict(event('interrupt', 23, 2, 10, extraAbilityGameID=45), timestamp=2100),
                             dict(event('begincast', 45), timestamp=3000),
                             *[dict(event('damage', 45, tick=True), timestamp=t) for t in range(4000,8000,1000)]])
        src.update(full_events=True, aura_lifecycle=True)
        for e in src['events']:
            e.update(sourceInstance=1, targetInstance=1)
        roles = {1: 'tank', 2: 'healer', 3: 'dps', 4: 'dps', 5: 'dps'}
        row, = prepare_sample(src, self.dungeon.client_data, player_roles=roles)[1]['patterns']
        self.assertEqual(row['roles']['cast'], [1, 0])
        self.assertEqual(row['roles']['damage'], [0, 1])
        self.assertEqual(row['roles']['tick'], [4, 0])
        self.assertEqual(row['cleanses'], {'57': {'party': 1}})
        src['events'][3]['sourceID'] = 1
        own, = prepare_sample(src, self.dungeon.client_data, player_roles=roles)[1]['patterns']
        self.assertEqual(own['cleanses'], {'57': {'self': 1}})
        for target, side in ((11, 'enemy'), (99, 'unknown')):
            for event_row in src['events'][2:4]:
                event_row['targetID'] = target
            changed, = prepare_sample(src, self.dungeon.client_data, player_roles=roles)[1]['patterns']
            self.assertEqual(changed['cleanses'], {'57': {side: 1}})
        self.assertEqual(row['restarts'], [900])
        self.assertEqual(row['ticks'], [[3, 1000, 1000]])

    def test_repair_confirmed_old_text_only(self):
        from io import StringIO
        from django.core.management import call_command, CommandError
        from botend.management.commands import repair_ptr_atlas_text as command

        build = self.build
        build.sources = dict(verified_db2={'Spell.csv': 'verified'}, supplemental_db2={}, casc={})
        build.translations = {'Void Ray': '虚空射线', 'Reduces haste.': '降低急速。'}
        build.save()
        dungeon = self.dungeon
        data = dungeon.client_data
        data['spells']['1330552'] = dict(name='熵能宝珠', description='降低移速。', name_source='client',
                                        description_source='client', effects=[dict(trigger=101)])
        data['spells']['101'] = dict(description='旧触发。', description_source='client')
        data['spells']['102'] = dict(description='其他正文。', description_source='client')
        dungeon.save()
        store_sample(dungeon, *prepare_sample(report(events=[event('cast', 1330552)]), data))
        project_dungeon(dungeon)
        before = dungeon.projection

        def old_index(version, ids, offer, *, exact_build):
            self.assertTrue(exact_build)
            if version != self.version:
                offer(1330552, 'name', '熵能宝珠', 0)
                offer(1330552, 'description', '降低移速。', 1)
                offer(101, 'description', '旧触发。', 1)
                offer(102, 'description', '其他正文。', 1)

        def run(*args):
            out = StringIO()
            call_command('repair_ptr_atlas_text', '--build', self.version, '--db2', '.', '--assets', '.',
                         '--old-index', '12.2.0.71269', *args, stdout=out)
            return out.getvalue().strip().split()[-1]

        raw = {1330552: dict(name='Void Ray', description='Reduces haste.', name_source='client',
                             description_source='client'),
               101: dict(description='每两秒触发。', description_source='client'),
               102: dict(description='Missing translation.', description_source='client')}
        with patch.object(command, 'build_sources', return_value=build.sources), \
                patch.object(command, 'spell_data', return_value=raw), patch.object(command, '_indexes', old_index), \
                patch('botend.services.ptr_mplus_atlas.localization._indexes', old_index):
            digest = run()
            dungeon.refresh_from_db()
            self.assertEqual(dungeon.client_data, data)
            build.translations['Void Ray'] = '新射线'
            build.save()
            with self.assertRaisesMessage(CommandError, '差分已变化'):
                run('--apply', digest)
            digest = run()
            run('--apply', digest)
            self.assertIn('未写入', run('--apply', digest))
        dungeon.refresh_from_db()
        self.assertEqual(dungeon.client_data['spells']['102'], data['spells']['102'])
        spells = dungeon.projection['spells']
        self.assertEqual(spells['1330552']['search_alias'], '熵能宝珠')
        self.assertEqual(spells['1330552']['name'], '新射线')
        self.assertEqual(spells['1330552']['description'], '降低急速。')
        self.assertEqual(spells['101']['description'], '每两秒触发。')
        self.assertEqual(dungeon.projection['units'], before['units'])
        project_dungeon(dungeon)
        self.assertEqual(dungeon.projection['spells'], spells)

    def test_enemy_attribution_and_map_points(self):
        source = report(events=[
            event('cast', 4, source=1), event('cast', 5, source=12),
            event('applydebuff', 317898, target=10),
            event('begincast', 1330552, mapID=2, x=0, y=0, resourceActor=1),
            event('interrupt', 15, source=1, target=10, extraAbilityGameID=1330552),
            event('interrupt', 15, source=11, target=10, extraAbilityGameID=1330552),
            event('dispel', 1330552, extraAbilityGameID=42),
            event('summon', 45, target=11),
            event('cast', 46, source=11, mapID=55, x=0, y=0, resourceActor=1),
            event('applydebuff', 47), event('removedebuff', 47),
            event('dispel', 48, source=1, target=1, extraAbilityGameID=47),
        ])
        source['aura_lifecycle'] = True
        result = collect_observations(source, self.dungeon.client_data)
        units = {u['id']: u for u in result['units']}
        self.assertEqual(set(units), {43537, 9012})
        self.assertEqual(result['excluded'], {'blinding_sleet_self': 1})
        self.assertEqual(units[9012]['roles'], ['summon', 'unknown'])
        self.assertEqual(units[9012]['points'], [])
        self.assertEqual(units[43537]['points'], [[2, 0.5, 0.5, 1]])
        self.assertEqual(units[43537]['spells']['1330552']['types'], {
            'begincast': 1, 'interrupt': 1, 'dispel_cast': 1,
        })
        self.assertEqual(units[43537]['spells']['47']['types'], {'applydebuff': 1, 'dispel': 1})
        self.assertNotIn('317898', units[43537]['spells'])
        source.pop('aura_lifecycle')
        old = collect_observations(source, self.dungeon.client_data)
        self.assertNotIn('dispel', old['units'][0]['spells']['47']['types'])

    def test_iron_docks_completion_is_distinct_from_timing(self):
        kills = [dict(encounterID=boss, kill=True, endTime=101000)
                 for boss in (1749, 1748, 1750, 1754)]
        incomplete = report(encounter=161195, kill=False, pulls=kills[:-1])
        self.assertIsNone(fight_evidence(incomplete))
        completed = report(encounter=161195, kill=False, pulls=kills)
        completed['fight']['endTime'] = 2_300_000
        evidence = fight_evidence(completed)
        self.assertEqual(evidence['completion'], 'iron_docks_four')
        self.assertIsNone(evidence['log_build'])

    def test_newest_independent_teams(self):
        for i, team in enumerate(('abcde', 'abcde', 'abcde', 'abcdx', 'abcxy', 'abfgh', 'aijkl',
                                  'mnopq', 'rstuv', 'wxyzp', 'vwxyz')):
            source = report(events=[event('cast', 1330552)])
            source['fight']['id'] = i + 1
            source['time'] -= i * 30000
            if i == 0:
                source['fight']['keystoneLevel'] = 14
            source['players'] = [dict(id=j, name=name.upper(), server='Realm') for j, name in enumerate(team, 1)]
            evidence, observations = prepare_sample(source, self.dungeon.client_data)
            self.assertEqual(evidence['players'], sorted(f'{p}@realm' for p in team))
            store_sample(self.dungeon, evidence, observations)
        project_dungeon(self.dungeon)
        self.assertEqual([r['fight'] for r in self.dungeon.projection['runs']], [9, 8, 7, 6, 2])
        self.assertNotIn('players', json.dumps(self.dungeon.projection))

    def test_daily_roster_backfill_skip_overlap_and_control(self):
        from botend.models import PtrMplusSample
        source = report(events=[event('cast', 1330552)])
        source['players'] = []
        store_sample(self.dungeon, *prepare_sample(source, self.dungeon.client_data))
        old = PtrMplusFight.objects.create(report_code=CODE, fight_id=4, encounter_id=60725,
                                          keystone_level=15, fight_started_at=START-timedelta(days=2))
        for fight in (self.discovered, old):
            for i in range(5):
                PtrMplusSample.objects.create(fight=fight, actor_id=i, character_name=f'Name{i}', realm='Server')
        client = Mock()
        with patch('botend.services.ptr_mplus_atlas.storage.fetch_control',
                   return_value={'events': [], 'pages': 1}) as proof:
            result = refresh_discovered(client=client, daily=True)
            self.assertEqual(result['backfilled'], 1)
            self.assertEqual(result['attempted'], 0)
            self.assertEqual(refresh_discovered(client=client, daily=True)['reason'], '今日已更新')
            proof.assert_called_once()
        client._wcl_graphql.assert_not_called()
        self.dungeon.refresh_from_db()
        self.assertTrue(self.dungeon.projection['runs'][0]['control_sampled'])

    def test_backfill_missing_team_from_wcl_preserves_control(self):
        from botend.models import PtrAtlasAttempt
        source = report(events=[event('cast', 1330552)])
        evidence, observations = prepare_sample(source, self.dungeon.client_data)
        evidence.pop('players')
        observations['npc_control'] = {'events': []}
        store_sample(self.dungeon, evidence, observations)
        PtrAtlasAttempt.objects.create(build=self.build, report_code=CODE, fight_id=3, status='inserted')
        with patch('botend.services.ptr_mplus_atlas.storage.fetch_report', return_value=source) as fetch:
            refresh_discovered(client=Mock())
            refresh_discovered(client=Mock())
            fetch.assert_called_once()
        self.dungeon.refresh_from_db()
        self.assertTrue(self.dungeon.projection['runs'][0]['control_sampled'])

    def test_translate_only_catalog_and_npc_names_without_reselecting(self):
        from botend.services.ptr_mplus_atlas.localization import translate_current
        import copy

        unit = dict(id=43537, original='Earthshaper', name='Earthshaper', name_source='wcl',
                    role='enemy', runs=[{'player': 'Private'}], spells=[{'evidence': ['Secret']}])
        view = dict(units=[unit, dict(unit, id=0, role='player', name='Hidden', original='Hidden')],
                    bosses=[], spells={'1': dict(name='光环', description='Echo'),
                                      '2': dict(name='Echo'), '3': dict(name='Log', name_source='wcl')})
        self.dungeon.projection = view
        self.dungeon.save()
        with patch('botend.management.commands.sync_instance_change_descriptions.translate',
                   side_effect=[{}, {'Echo': '回响', 'Earthshaper': '塑地者'}, {'Changed': '新文'}]) as service:
            for _ in range(3):
                translate_current(automatic=True)
            self.assertEqual(service.call_count, 2)
            for call in service.call_args_list:
                self.assertEqual(call.args[0], ['Earthshaper', 'Echo'])
            self.dungeon.refresh_from_db()
            saved = copy.deepcopy(self.dungeon.projection)
            self.assertEqual(saved['units'][0]['name'], '塑地者')
            self.assertEqual(saved['units'][0]['original'], 'Earthshaper')
            self.assertEqual(saved['units'][0]['spells'], unit['spells'])
            self.assertEqual(saved['spells']['1']['name'], '光环')
            self.dungeon.projection['spells']['1']['description'] = 'Changed'
            self.dungeon.save()
            translate_current(automatic=True)
            service.assert_called_with(['Changed'])
            self.dungeon.refresh_from_db()
            self.assertEqual(self.dungeon.projection['spells']['1']['description'], '新文')

    def test_translation_cache_and_priority(self):
        from botend.services.ptr_mplus_atlas.localization import translate_current
        data = self.dungeon.client_data
        data['spells']['1330552'].update(name='Echo', description='Deals 25 damage.')
        data['names'] = {'43537': {'name': 'Creature', 'source': 'client'}}
        self.dungeon.save()
        store_sample(self.dungeon, *prepare_sample(report(events=[event('cast', 1330552)]), data))
        project_dungeon(self.dungeon)
        with patch('botend.management.commands.sync_instance_change_descriptions._translate_batch',
                   return_value=['石怪', '造成[[DIFF_0]]点伤害。', '回响']) as ai:
            self.assertEqual(translate_current()['通过'], 3)
            translate_current()
            payload = self.client.get(reverse('portal_ptr_mplus_atlas')).context['atlas']
            self.assertEqual(payload['units'][0]['name_original'], 'Creature')
            self.assertEqual(payload['spells']['1330552']['description_original'], 'Deals 25 damage.')
            ai.assert_called_once()
        self.dungeon.refresh_from_db()
        self.dungeon.client_data['spells']['1330552']['name'] = '官方名称'
        project_dungeon(self.dungeon)
        self.assertNotIn('name_original', self.dungeon.projection['spells']['1330552'])

    def test_incremental_reuses_discovery_budget_and_publishes_only_complete_pages(self):
        source = report(events=[])
        client = Mock()
        client._wcl_quota_exhausted, client._wcl_last_error = True, 'budget_wait'
        client._wcl_retry_at = django_timezone.now()
        first = dict(startTime=source['time'], zone=dict(id=64), fights=[source['fight']],
                     masterData=dict(actors=source['actors'], players=source['players']),
                     events=dict(data=[event('begincast', 1330552)], nextPageTimestamp=2000))
        client._wcl_graphql.side_effect = [{'reportData': {'report': first}}, None]
        result = refresh_discovered(client=client, max_fights=1)
        self.assertEqual((result['deferred'], PtrAtlasSample.objects.count()), (1, 0))
        client._wcl_graphql.side_effect = [
            {'reportData': {'report': first}},
            {'reportData': {'report': {'events': dict(
                data=[event('interrupt', 15, source=1, target=10, extraAbilityGameID=1330552)],
                nextPageTimestamp=None)}}},
        ]
        result = refresh_discovered(client=client, max_fights=1)
        self.assertEqual(result['inserted'], 1)
        self.assertEqual(refresh_discovered(client=client, max_fights=1)['attempted'], 0)
        self.assertEqual(PtrAtlasSample.objects.count(), 1)
        self.dungeon.refresh_from_db()
        self.assertEqual(self.dungeon.projection['units'][0]['spells'][0]['types'], {'begincast': 1, 'interrupt': 1})
        self.assertIsNone(self.dungeon.projection['runs'][0]['log_build'])
        page = self.client.get(reverse('portal_ptr_mplus_atlas'))
        self.assertEqual(page.context['atlas']['spells']['1330552']['name'], '群体净化')
        asset = self.client.get(reverse('portal_ptr_mplus_atlas_asset', args=[self.digest]))
        self.assertEqual(asset.headers['Content-Type'], 'image/webp')
        self.assertIn('immutable', asset.headers['Cache-Control'])
        self.assertContains(self.client.get(reverse('portal_navigation')), '/portal/ptr/mplus/monsters/')

    def test_incremental_refreshes_client_from_repo_cache_when_media_root_is_empty(self):
        repo = Path('atlas-repo')
        staged = repo / '.cache' / 'ptr-mplus-atlas' / 'source' / self.version
        source = report(events=[event('cast', 1330552)])
        client = Mock()
        client._wcl_graphql.return_value = {'reportData': {'report': dict(
            startTime=source['time'], zone=dict(id=64), fights=[source['fight']],
            masterData=dict(actors=source['actors'], players=source['players']), events=dict(data=source['events'], nextPageTimestamp=None),
        )}}
        with (
            override_settings(MEDIA_ROOT='', BASE_DIR=repo),
            patch.object(Path, 'is_file', autospec=True,
                         side_effect=lambda path: path == staged / 'assets' / 'builds.json') as ready,
            patch('botend.services.ptr_mplus_atlas.storage.import_client') as refresh,
        ):
            self.assertEqual(refresh_discovered(client=client, max_fights=1)['inserted'], 1)
            self.assertEqual(PtrAtlasSample.objects.count(), 1)
            self.assertEqual(refresh_discovered(client=client, max_fights=1)['attempted'], 0)
        ready.assert_called_once_with(staged / 'assets' / 'builds.json')
        refresh.assert_called_once_with(self.version, staged / 'db2', staged / 'assets', ())

    def test_build_isolation_falls_back_to_handbook(self):
        next_build = PtrAtlasBuild.objects.create(version='12.2.0.71372', zone_id=64,
                                                  released_at=START - timedelta(hours=1))
        data = dict(self.dungeon.client_data, id=3062, name='斯雷加坚守之地',
                    journal=[dict(id=2913, name='深痕工头', description='', spells=[222])])
        unsupported = PtrAtlasDungeon.objects.create(build=next_build, map_id=3062, encounter_id=63062,
                                                     name=data['name'], client_data=data)
        project_dungeon(unsupported)
        client = Mock()
        self.assertEqual(refresh_discovered(client=client, version=self.version)['attempted'], 0)
        client._wcl_graphql.assert_not_called()
        newest = self.client.get(reverse('portal_ptr_mplus_atlas'))
        self.assertEqual(newest.context['atlas']['units'][0]['name'], '深痕工头')
        self.assertEqual(newest.context['atlas']['runs'], [])
        self.assertNotContains(newest, '巨石之核')
        self.assertContains(self.client.get(reverse('portal_ptr_mplus_atlas'), {'build': self.version}), '斯雷加坚守之地')

    def test_monitor_uses_existing_discovery_client_for_atlas(self):
        monitor = PtrMplusMonitor(None, Mock())
        prefix = 'botend.controller.plugins.portal.PtrMplusMonitor.'
        with (patch.object(monitor, '_wcl_graphql', return_value=None),
              patch(prefix + 'sync_ptr_mplus', return_value={'enabled': True, 'zone_id': 64}),
              patch(prefix + 'publish_ptr_mplus_snapshots', return_value={}),
              patch(prefix + 'refresh_discovered', return_value={'inserted': 1}) as refresh):
            self.assertTrue(monitor.scan())
        refresh.assert_called_once_with(client=monitor, daily=True)
        self.assertIn('"atlas": {"inserted": 1}', monitor.task.flag)

    def test_incremental_accepts_both_sides_of_release(self):
        upper = START + timedelta(seconds=5)
        self.build.released_at = START
        self.build.save(update_fields=['released_at'])

        ms = timedelta(milliseconds=1)
        specimens = {
            11: (START - ms, START - ms),
            12: (START, START - ms),
            13: (START, START),
            14: (upper - ms, upper),
            15: (upper, upper),
        }
        for fight_id, (discovered_at, _) in specimens.items():
            PtrMplusFight.objects.create(
                report_code=CODE, fight_id=fight_id, zone_id=64, encounter_id=60725,
                keystone_level=16, is_timed=True, fight_started_at=discovered_at,
            )
        self.discovered.keystone_level = 14
        self.discovered.save(update_fields=['keystone_level'])

        def wcl_response(query, variables, *, retries):
            fight_id = variables['id']
            source = report(events=[event('cast', 1330552)])
            source['fight']['id'] = fight_id
            return {'reportData': {'report': dict(
                startTime=specimens[fight_id][1].timestamp() * 1000 - source['fight']['startTime'],
                zone=dict(id=64), fights=[source['fight']], masterData=dict(actors=source['actors'], players=source['players']),
                events=dict(data=source['events'], nextPageTimestamp=None),
            )}}

        client = Mock()
        client._wcl_graphql.side_effect = wcl_response
        result = refresh_discovered(client=client, version=self.version)
        self.assertEqual(result['inserted'], 5)
        self.assertEqual(set(PtrAtlasSample.objects.values_list('fight_id', flat=True)), set(specimens))
        self.dungeon.refresh_from_db()
        self.assertEqual([r['fight'] for r in self.dungeon.projection['runs']], [15])

    def test_replay_preserves_history_and_marks_mixed_source_times(self):
        release = START + timedelta(seconds=1)
        self.build.released_at = release
        self.build.save(update_fields=['released_at'])
        release_ms = int(release.timestamp() * 1000)
        items = []
        for fight_id, started_at in ((10, release_ms - 1), (11, release_ms)):
            source = report(events=[event('cast', 1330552)])
            source['fight']['id'] = fight_id
            source['time'] = started_at - source['fight']['startTime']
            items.append(Mock(read_bytes=Mock(return_value=json.dumps(source).encode())))
        imported, summary = cached_runs(items, {725: self.dungeon.client_data})
        self.assertEqual(summary['selected'], 2)
        for evidence, observations in imported[725]:
            self.assertTrue(store_sample(self.dungeon, evidence, observations))
            self.assertFalse(store_sample(self.dungeon, evidence, observations))
        with patch('botend.services.ptr_mplus_atlas.storage.PUBLIC_SAMPLE_LIMIT', 1):
            project_dungeon(self.dungeon)
        payload = self.client.get(reverse('portal_ptr_mplus_atlas')).context['atlas']
        self.assertEqual([run['before_release'] for run in payload['runs']], [False])
        self.assertEqual([run['log_build'] for run in payload['runs']], [None])
        self.assertEqual(payload['spells']['1330552']['description'], '对敌人施放净化。')
        self.assertEqual(len(payload['units'][0]['spells'][0]['evidence']), 1)

    def test_wcl_windows_keep_separate_instances_retries_and_trailing_events(self):
        pulls = [
            dict(id=10, name='前次首领', encounterID=1056, startTime=1000, endTime=8500, kill=False),
            dict(id=11, name='再次首领', encounterID=1056, startTime=6500, endTime=14000, kill=True),
        ]
        source = report(pulls=pulls, events=[
            event('cast', 101, sourceInstance=1),
            dict(event('cast', 101, sourceInstance=1), timestamp=7100),
            dict(event('damage', 102, sourceInstance=2), timestamp=7200),
            dict(event('damage', 103, sourceInstance=3), timestamp=7300),
            dict(event('cast', 101, sourceInstance=2), timestamp=9500),
            dict(event('damage', 104, sourceInstance=1), timestamp=10000),
        ])
        evidence, payload = prepare_sample(source, self.dungeon.client_data)
        self.assertTrue(store_sample(self.dungeon, evidence, payload))
        project_dungeon(self.dungeon)
        url = reverse('portal_ptr_mplus_atlas')
        result = self.client.get(url, {'map': 725, 'review': f'{CODE}-3'}).json()
        self.assertAlmostEqual(self.dungeon.projection['units'][0]['first_progress'], 1000 / 120000)
        first, second = result['waves']
        self.assertEqual([first['attempt'], second['attempt']], [1, 2])
        self.assertEqual([first['kill'], second['kill']], [False, True])
        self.assertEqual(first['units'][0]['instances'], 1)
        self.assertEqual(first['units'][0]['spells'][0]['types'], {'cast': 2})
        self.assertEqual({s['id'] for s in second['units'][0]['spells']}, {101, 102})
        self.assertEqual({s['id'] for s in result['unassigned'][0]['spells']}, {103, 104})
        self.assertEqual(result['counts'], {'assigned': 4, 'unassigned': 2})
        self.assertEqual(self.client.get(url, {'map': 725, 'review': f'{CODE}-19'}).status_code, 404)

    def test_without_wcl_boundaries_keep_events_unassigned(self):
        source = report(events=[
            dict(event('cast', 1, sourceInstance=9), timestamp=1100),
            dict(event('applydebuff', 100, sourceInstance=9), timestamp=1200),
            dict(event('cast', 101, sourceInstance=1), timestamp=2000),
            dict(event('cast', 102, sourceInstance=2), timestamp=2500),
            dict(event('death', 1, source=1, target=10, targetInstance=1), timestamp=3000),
            dict(event('death', 1, source=1, target=10, targetInstance=2), timestamp=4000),
            dict(event('cast', 103, sourceInstance=3), timestamp=4200),
        ])
        replay = collect_observations(source, self.dungeon.client_data)['review']
        self.assertEqual(replay['waves'], [])
        self.assertEqual({s['id'] for s in replay['unassigned'][0]['spells']}, {100, 101, 102, 103})

    def test_periodic_effects_and_reflection_use_explicit_evidence(self):
        def effect(kind, aura, target):
            return {'Effect': kind, 'EffectAura': aura, 'EffectAuraPeriod': 1500, 'ImplicitTarget_0': target}

        cases = [
            effect(6, 3, 6), effect(27, 3, 16), effect(6, 8, 1), effect(6, 3, 1), effect(6, 12, 6),
        ]
        record = spell_mechanics(cases, {'Attributes_1': 128, 'ID': 100}, 9000)
        self.assertEqual([row['kind'] for row in record['effects']],
                         ['dot', 'area_periodic', 'hot', 'dot', 'aura'])
        self.assertEqual(record['effects'][0]['duration'], 9000)
        self.assertTrue(record['no_reflection'])
        self.assertFalse(spell_mechanics(cases, {}, 0)['no_reflection'])
        events = [
            dict(event('cast', 1330552), timestamp=2000),
            dict(event('removebuff', 23920, source=1, target=1), timestamp=2100),
            dict(event('damage', 23920, source=1, target=10), timestamp=2180),
            dict(event('damage', 23920, source=1, target=10), timestamp=2390),
        ]
        review = collect_observations(report(events=events), self.dungeon.client_data)['review']
        self.assertEqual(review['reflect_hits'], [dict(npc=43537, time=t) for t in (2180, 2390)])
        self.assertNotIn('reflection_candidates', review)

    def test_fields_are_independent_of_damage_and_missing_is_not_zero(self):
        from botend.services.ptr_mplus_atlas.decisions import classify_spell

        def fields(a1=4, a7=0, prevention=3):
            misc = dict(Attributes_0=0, Attributes_1=a1, Attributes_7=a7)
            category = dict(DefenseType=1, PreventionType=prevention)
            effects = [dict(Effect=2, ImplicitTarget_0=6, EffectChainTargets=3),
                       dict(Effect=6, ImplicitTarget_0=18, EffectAura=12, EffectMechanic=27)]
            return classify_spell(self.version, misc, category, {'InterruptFlags': 0}, {}, effects, 0)

        channel = fields()
        self.assertEqual(channel['cast_style'], 'channel')
        self.assertTrue(channel['silence'])
        self.assertNotIn('interrupt', channel)
        self.assertEqual(channel['reflection'], [])
        self.assertEqual(channel['controls'], ['daze', 'stun'])
        self.assertEqual(channel['targets'], [6, 18])
        self.assertEqual(fields(128)['reflection'], ['blocked'])
        self.assertEqual(fields(a7=0x20000000)['reflection'], ['defends'])
        self.assertEqual(fields(a7=1)['reflection'], ['allowed'])
        self.assertIsNone(fields(prevention=None)['silence'])
        self.assertIs(fields(prevention=0)['silence'], False)
        self.assertTrue(fields(a7=0x2000)['interrupt_flag'])
        self.assertEqual(fields(a1=0)['cast_style'], 'instant')

    def test_control_supplement_scopes_instances_preserves_replay_and_skips_existing(self):
        from botend.services.ptr_mplus_atlas.storage import supplement_control

        source = report(pulls=[dict(id=1, name='首波', encounterID=0, startTime=1000, endTime=8500, kill=True)],
                        events=[event('cast', 101, sourceInstance=1)])
        evidence, payload = prepare_sample(source, self.dungeon.client_data, digest='cache')
        store_sample(self.dungeon, evidence, payload)
        client = Mock()
        rows = [event('applydebuff', 30283, 1, 10, targetInstance=1),
                event('damage', 118905, 12, 10, hitType=10, targetInstance=2),
                event('damage', 853, 1, 10, hitType=10), event('cast', 49576, 1, 10),
                event('applydebuff', 30283, 11, 10)]
        data = dict(zone={'id': 64}, startTime=source['time'], fights=[dict(source['fight'], friendlyPlayers=[1])],
                    masterData={'actors': source['actors']}, events=dict(data=rows, nextPageTimestamp=None))
        client._wcl_graphql.return_value = {'reportData': {'report': data}}
        key = f'{CODE}-3'
        saved = supplement_control([(CODE, 3)], client=client)[key]
        self.assertEqual((saved['applied'], saved['immune'], saved['attempted']), (1, 1, 1))
        self.assertFalse(store_sample(self.dungeon, evidence, payload))
        self.assertEqual(supplement_control([(CODE, 3)], client=client)[key]['请求'], 0)
        client._wcl_graphql.assert_called_once()
        result = self.client.get(reverse('portal_ptr_mplus_atlas'), {'map': 725, 'review': key}).json()
        self.assertEqual({e['result']: e['wave'] for e in result['controls']},
                         {'applied': 1, 'immune': 0, 'attempted': 1})
        self.dungeon.refresh_from_db()
        self.assertEqual(self.dungeon.projection['units'][0]['spells'][0]['types'], {'cast': 1})

    def test_legacy_public_snapshot_is_read_as_fields_without_writing_back(self):
        old = dict(target='area', interrupt={'state': 'unlikely'}, reflection={'state': 'likely'},
                   sources={'SpellMisc': {'Attributes_1': 128, 'Attributes_7': 0},
                            'SpellCategories': {'PreventionType': 1}}, effects=[])
        self.dungeon.projection = dict(runs=[], units=[dict(id=1, spells=[
            dict(id=101, target_role='random_target', evidence=[dict(target_reason='旧标签')])])],
            spells={'101': dict(assessment=old, cast=1000, effects=[dict(effect=6, aura=3, target='旧标签')])})
        self.dungeon.save(update_fields=['projection'])
        resp = self.client.get(reverse('portal_ptr_mplus_atlas'), {'map': 725})
        self.assertEqual(resp.status_code, 200)
        data = resp.context['atlas']
        self.assertNotIn('target_role', json.dumps(data))
        self.assertNotIn('target_reason', json.dumps(data))
        self.assertNotIn('旧标签', str(data))
        spell = data['spells']['101']
        self.assertTrue(spell['assessment']['silence'])
        self.assertEqual(spell['assessment']['reflection'], ['blocked'])
        self.assertNotIn('interrupt', spell['assessment'])
        self.dungeon.refresh_from_db()
        self.assertEqual(self.dungeon.projection['spells']['101']['assessment'], old)

    def test_first_progress_weights_each_run_once_and_skips_missing_actors(self):
        from botend.services.ptr_mplus_atlas.storage import summarize

        samples = []
        for duration, times in [(10000, [9000, 7000]), (20000, [1000]), (30000, [27000]), (10000, [])]:
            evidence, observations = prepare_sample(report(events=[event('cast', 101)]), self.dungeon.client_data)
            evidence['duration_ms'] = duration
            observations['review'] = dict(waves=[dict(units=[
                dict(id=43537, actors=[[10, i, t, t] for i, t in enumerate(times)]),
            ])], unassigned=[dict(id=43537)])
            samples.append(PtrAtlasSample(evidence=evidence, observations=observations))
        self.assertEqual(summarize(self.dungeon, samples)['units'][0]['first_progress'], 0.7)
        self.assertIsNone(summarize(self.dungeon, samples[-1:])['units'][0]['first_progress'])

    def test_same_journal_member_aliases_and_review(self):
        from botend.services.ptr_mplus_atlas.storage import summarize, review_projection
        for encounter, ids in [(112284, [162099, 162133, 166085]), (162451, [184125, 191220]),
                               (162811, [231864, 239636]), (161195, [80816, 80805, 80808])]:
            src = report(encounter=encounter, pulls=[dict(id=1, encounterID=0, startTime=1000,
                         endTime=10000, kill=True)], events=[
                dict(event('cast', 99, source=10+i), timestamp=2000+i*1000) for i in range(len(ids))])
            src['actors'] = [dict(src['actors'][0], id=i+10, gameID=npc) for i, npc in enumerate(ids)]
            obs = collect_observations(src, self.dungeon.client_data)
            obs['npc_control'] = dict(start_ms=1000, events=[[ids[-1], '首领', 9+len(ids), 1, 22, 3500, 'stun', 'immune']])
            evidence = fight_evidence(report())
            sample = PtrAtlasSample(evidence=evidence, observations=obs)
            result = summarize(self.dungeon, [sample, sample])
            review = review_projection(obs)
            expected = ids if encounter == 161195 else ids[:1]
            for units in (result['units'], review['waves'][0]['units']):
                self.assertEqual([u['id'] for u in units], expected)
            if encounter == 161195:
                continue
            unit = result['units'][0]
            self.assertEqual(unit['alias_ids'], ids[1:])
            self.assertEqual(unit['runs'], [0, 1])
            self.assertAlmostEqual(unit['first_progress'], (len(ids)+1)/240)
            self.assertEqual([e['types']['cast'] for e in unit['spells'][0]['evidence']], [len(ids)]*2)
            self.assertEqual(review['waves'][0]['units'][0]['spells'][0]['types']['cast'], len(ids))
            self.assertEqual(review['controls'][0]['npc'], ids[0])
            self.assertEqual(result['controls'][0]['npc'], ids[0])

    def test_target_counts_are_scoped_by_spell_and_run(self):
        from botend.services.ptr_mplus_atlas.storage import summarize, review_projection
        roles = {1: 'tank', 2: 'healer', 3: 'dps', 4: 'dps', 5: 'dps'}
        data = self.dungeon.client_data
        data['journal_flags'] = {'101': 1}
        data['spells']['106'] = dict(assessment=dict(target='area'))
        events = [event('cast', 101), event('cast', 102, target=2), event('damage', 102, target=2),
                  event('refreshdebuff', 102, target=3), event('applydebuff', 105, target=2)]
        events += [event('damage', 103, target=i) for i in roles]
        events += [event('damage', 106, target=i) for i in (2, 3)]
        events += [dict(event('cast', 104), timestamp=t) for t in (3000, 5000, 7000)]
        src = report(events=events)
        obs = collect_observations(src, data, roles)
        self.assertNotIn('targeting', collect_observations(src, data))
        sample = PtrAtlasSample(evidence=fight_evidence(src), observations=obs)
        result = summarize(self.dungeon, [sample, sample])
        spells = {s['id']: s for s in result['units'][0]['spells']}
        self.assertIn('tank', result['spells']['101']['alerts'])
        self.assertNotIn('target_role', json.dumps(result))
        self.assertEqual(spells[104]['targeting']['tank'], 6)
        self.assertEqual(spells[104]['evidence'][0]['targeting']['tank'], 3)
        self.assertEqual(spells[102]['targeting']['non_tank_actors'], 2)
        self.assertEqual(spells[102]['targeting']['non_tank'], 4)
        self.assertEqual(spells[103]['targeting']['aoe_events'], 2)
        for sid in (103, 105, 106):
            self.assertNotIn('target_reason', spells[sid])
        self.assertNotIn('identities', json.dumps(result))
        review = review_projection(obs)
        self.assertNotIn('identities', json.dumps(review))

    def test_refresh_targeting_preserves_control_and_reuses_samples(self):
        from django.core.management import call_command
        from botend.models import PtrMplusSample
        src = report(events=[dict(event('damage', 100, target=i), timestamp=t)
                             for t, i in ((2000, 2), (3000, 3), (4000, 2))])
        evidence, obs = prepare_sample(src, self.dungeon.client_data)
        obs['npc_control'] = dict(events=[], start_ms=1000)
        store_sample(self.dungeon, evidence, obs)
        for actor, role in enumerate(('tank', 'healer', 'dps', 'dps', 'dps'), 1):
            PtrMplusSample.objects.create(fight=self.discovered, actor_id=actor, role=role,
                                         character_name=str(actor), realm='PTR')
        with patch('botend.services.ptr_mplus_atlas.storage.PtrWclClient'), patch(
                'botend.services.ptr_mplus_atlas.storage.fetch_report', return_value=src) as fetch:
            for _ in range(2):
                call_command('sync_ptr_mplus_atlas', '--refresh-targeting')
            fetch.assert_called_once()
            self.assertTrue(fetch.call_args.kwargs['targeting_only'])
        row = self.dungeon.samples.get()
        self.assertEqual(row.observations['npc_control'], obs['npc_control'])
        self.assertEqual(row.evidence['players'], evidence['players'])
        self.dungeon.refresh_from_db()
        self.assertGreater(self.dungeon.projection['units'][0]['spells'][0]['targeting']['non_tank'], 0)

    def test_progress_precedes_role_missing_last(self):
        from botend.services.ptr_mplus_atlas.storage import summarize
        source = report(events=[event('cast', 101), dict(event('cast', 102, source=11), timestamp=4000)])
        source['actors'][1]['gameID'] = 43438
        evidence, obs = prepare_sample(source, self.dungeon.client_data)
        sample = PtrAtlasSample(evidence=evidence, observations=obs)
        self.assertEqual([u['id'] for u in summarize(self.dungeon, [sample])['units']], [43537, 43438])
        for row in obs['review']['unassigned']:
            if row['id'] == 43537:
                row['actors'] = []
        self.assertEqual([u['id'] for u in summarize(self.dungeon, [sample])['units']], [43438, 43537])

    def test_targeting_does_not_borrow_another_wave_or_guess_missing_roles(self):
        from botend.services.ptr_mplus_atlas.storage import review_projection, refresh_targeting
        pulls = [dict(id=i, encounterID=0, kill=True, startTime=t, endTime=t + 3000)
                 for i, t in enumerate((1000, 5000), 1)]
        src = report(pulls=pulls, events=[event('cast', 99, target=2),
            dict(event('cast', 99, target=3), timestamp=3000),
            dict(event('cast', 99, target=2), timestamp=3500), dict(event('cast', 99), timestamp=6000)])
        roles = {1: 'tank', 2: 'healer', 3: 'dps', 4: 'dps', 5: 'dps'}
        evidence, obs = prepare_sample(src, self.dungeon.client_data, player_roles=roles)
        waves = review_projection(obs)['waves']
        early, late = [w['units'][0]['spells'][0] for w in waves]
        self.assertEqual(early['targeting']['non_tank'], 3)
        self.assertEqual(late['targeting']['tank'], 1)
        self.assertEqual(late['targeting']['non_tank'], 0)
        obs.pop('targeting')
        store_sample(self.dungeon, evidence, obs)
        client = Mock()
        self.assertEqual(refresh_targeting(client)['missing_roster'], 1)
        client._wcl_graphql.assert_not_called()
        self.assertNotIn('targeting', self.dungeon.samples.get().observations)

    def test_legacy_windows_preserve_counts_without_attribution(self):
        from botend.services.ptr_mplus_atlas.storage import review_projection

        src = report(pulls=[dict(id=1, startTime=1000, endTime=6000, encounterID=0, kill=True)],
                     events=[event('cast', 101)])
        obs = collect_observations(src, self.dungeon.client_data)
        raw = obs['review']
        raw['waves'][0]['source'] = 'events'
        raw['reflection_candidates'] = [dict(npc=43537, spell=101, pairs=[[2000, 2200, 2310]])]
        result = review_projection(obs)
        self.assertEqual(result['waves'], [])
        self.assertEqual(result['unassigned'][0]['spells'][0]['types'], {'cast': 1})
        self.assertEqual(result['reflect_hits'], [dict(npc=43537, time=2310)])
        self.assertNotIn('reflection_candidates', result)
        self.assertEqual(len(raw['waves']), 1)

    def test_backfill_localizes_obsolete_section_and_mixed_description(self):
        from django.core.management import call_command
        from botend.services.ptr_mplus_atlas.storage import summarize

        src = report(events=[event('cast', 1335986)])
        src['abilities'] = [dict(gameID=1335986, name='Charged Echo')]
        data = self.dungeon.client_data
        data['names']['43537'] = dict(name='守卫', source='client')
        original = 'The spires erupt for 8秒.'
        data['spells']['1335986'] = dict(name='第11部分', name_source='client', description=original)
        self.dungeon.save()
        store_sample(self.dungeon, *prepare_sample(src, data))
        projection = summarize(self.dungeon, self.dungeon.samples.all())
        self.assertEqual(projection['spells']['1335986']['name'], 'Charged Echo')
        with patch('botend.management.commands.sync_instance_change_descriptions._translate_batch',
                   return_value=['充能回响', '尖塔爆发，持续[[DIFF_0]]秒。']) as ai:
            for _ in range(2):
                call_command('sync_ptr_mplus_atlas', '--backfill', '--translate')
            ai.assert_called_once()
        self.dungeon.refresh_from_db()
        spell = self.dungeon.projection['spells']['1335986']
        self.assertEqual(spell['name'], '充能回响')
        self.assertEqual(spell['name_original'], 'Charged Echo')
        self.assertEqual(spell['description'], '尖塔爆发，持续8秒。')
        self.assertEqual(spell['description_original'], original)
        self.assertEqual(self.dungeon.client_data['spells']['1335986']['name'], '第11部分')

    def test_journal_supplement_preserves_log_and_associates_only_same_encounter(self):
        from copy import deepcopy
        from botend.services.ptr_mplus_atlas.storage import supplement_projection

        units = [dict(id=npc, name=name, first_progress=0.27, spells=[
            dict(id=sid, types={'cast': 2}, evidence=[dict(run=0)])])
            for npc, name, sid in [(42333, '艾苏尔', 1), (277288, '狂信者', 2), (43214, '岩皮', 3)]]
        result = dict(units=units, spells={'1': {'name': '原名'}}, runs=[{'level': 16}])
        old = deepcopy(result)
        data = dict(spells={'1': {'name': '别名'}, '3': {'name': 'Test'}}, journal=[
            dict(id=113, name='艾苏尔', spells=[1, 2, 3, 4], sections=[
                dict(section=n, spell=sid, group=group, title='标题', body='说明')
                for n, (sid, group) in enumerate([(1, ''), (2, '狂热者'), (3, ''), (4, '狂热者'), (4, '狂热者')], 10)])])
        supplement_projection(data, result, {'Test': '测试'})
        self.assertEqual(result['spells']['1']['name'], '原名')
        self.assertEqual(result['spells']['3']['name'], '测试')
        self.assertEqual([[s['id'] for s in u['spells']] for u in units], [[1, 3], [2], [3], [4]])
        self.assertNotIn('sections', units[2]['spells'][0])
        self.assertEqual(units[-1]['role'], 'encounter')
        self.assertEqual(units[-1]['spells'][0]['evidence'], [])
        once = deepcopy(result)
        supplement_projection(data, result)
        self.assertEqual(once, result)
        for a, b in zip(old['units'], units):
            self.assertEqual(a['first_progress'], b['first_progress'])
            self.assertEqual(a['spells'][0]['evidence'], b['spells'][0]['evidence'])

    def test_refresh_journal_only_updates_catalog_and_repeats_without_changes(self):
        from botend.journal_models import JournalState, JournalRelease, JournalInstance, JournalEncounter
        from botend.services.ptr_mplus_atlas.storage import refresh_journal
        from botend.services.journal_ptr_season import preview_id

        key = preview_id(67)
        release = JournalRelease.objects.create(build=self.version, status='completed', manifest={
            'ptr_overlays': {str(key): {'source_build': self.version}}})
        JournalState.objects.create(active_release=release)
        instance = JournalInstance.objects.create(release=release, journal_id=key, kind='dungeon', name='巨石之核')

        def section(n, sid, kind, text, ds=(8,)):
            return dict(id=n, parent=3 if n == 4 else 0, spell_id=sid, type=kind, title='机制',
                        difficulty_ids=list(ds), descriptions={'8': text}, source_text=text)

        JournalEncounter.objects.create(instance=instance, journal_id=110, name='克伯鲁斯', payload={
            'difficulty_ids': [8], 'sections': [
                section(3, 0, 3, '|Hspell:118|h[钻地]|h $119s1'), section(4, 11, 2, '说明'),
                section(5, 0, 1, '召唤说明'), section(6, 12, 2, '其他难度', [1])]})
        self.dungeon.client_data['journal'] = [dict(id=110, name='克伯鲁斯', spells=[11])]
        self.dungeon.save()
        with patch('botend.services.journal_ptr_season.KEYSTONE_IDS', {67}), patch(
                'botend.services.ptr_mplus_atlas.storage.selected_samples', side_effect=AssertionError):
            self.assertTrue(refresh_journal()[725]['changed'])
            self.assertFalse(refresh_journal()[725]['changed'])
            release.manifest['ptr_overlays'][str(key)]['source_build'] = '其他版本'
            release.save()
            with self.assertRaises(ValueError):
                refresh_journal()
        self.dungeon.refresh_from_db()
        self.assertEqual({s['id'] for u in self.dungeon.projection['units'] for s in u['spells']}, {11, -5, 118})
        self.assertFalse(self.dungeon.samples.exists())

    def test_db2_links_from_overview_and_spell_keep_wrong_link_as_provenance_only(self):
        from botend.services.ptr_mplus_atlas.client_data import journal_skills, include_links
        entries = [dict(ID='10719', Type='3', FirstChildSectionID='2', BodyText_lang='|Hspell:168349|h[集火]|h'),
                   dict(ID='2', Type='2', SpellID='168348', NextSiblingSectionID='3'),
                   dict(ID='3', Type='2', SpellID='99', Flags='2')]
        boss = dict(id=1238, sections=journal_skills(entries, 10719, {3: [{'DifficultyID': 1}]}, {}, []))
        include_links(boss, '12.2.0.71601', {168348: {'Description_lang': '|Hspell:123|h[技能]|h $456s1'}})
        self.assertEqual(boss['spells'], [123, 168348])
        self.assertEqual(boss['sections'][1]['invalid_link'], 168349)
        entries[0]['BodyText_lang'] += ' |Hspell:777|h[集火]|h'
        boss = dict(id=1238, sections=journal_skills(entries, 10719, {3: [{'DifficultyID': 1}]}, {}, []))
        include_links(boss, '13.0.0.80001')
        self.assertEqual(boss['spells'], [777, 168348])
        self.assertEqual(boss['sections'][1]['invalid_link'], 168349)

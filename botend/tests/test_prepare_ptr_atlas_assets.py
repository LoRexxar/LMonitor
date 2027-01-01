"""用八张最小地图和模拟 Wago 响应重放准备、续传、导入与重投影。"""
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from django.core.management import call_command, CommandError
from django.test import TestCase
from PIL import Image

from botend.models import PtrAtlasAsset, PtrAtlasDungeon, PtrAtlasSample, PtrMplusConfig
from botend.services.ptr_mplus_atlas import client_data as client
from botend.services.ptr_mplus_atlas.storage import import_client
from botend.tests.test_ptr_mplus_atlas import event, fight_evidence, report

BUILD = '12.2.0.71509'
NAMES = ['深痕工头', '莫诺克', '斯滕瓦格']


class AtlasAssetsTests(TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.db2, self.out = Path(root.name) / 'db2', Path(root.name) / 'assets'
        self.db2.mkdir()
        maps = list(client.MAPS.values())
        tables = {
            'JournalInstance': 'ID,MapID,ButtonSmallFileDataID,Name_lang\n' + ''.join(
                f'{1322+i},{mid},{100+i},副本{i}\n' for i, mid in enumerate(maps)),
            'JournalEncounter': 'ID,JournalInstanceID,Name_lang,UiMapID,OrderIndex,Description_lang,Map_0,Map_1\n'
                                '2913,1329,深痕工头,3062,0,测试,0.3,0.6\n',
            'JournalEncounterCreature': 'ID,JournalEncounterID,OrderIndex,Name_lang\n' + ''.join(
                f'{i},{2913+i},0,{name}\n' for i, name in enumerate(NAMES)),
            'JournalEncounterSection': 'ID,JournalEncounterID,SpellID\n1,2913,123\n',
            'JournalSectionXDifficulty.enUS': 'ID,JournalEncounterSectionID,DifficultyID\n1,1,8\n',
            'Spell': 'ID,Description_lang\n123,施放\n',
            'SpellName': 'ID,Name_lang\n123,技能\n',
            'SpellMisc.enUS': 'ID,SpellID,DifficultyID,SpellIconFileDataID\n1,123,0,111\n2,123,8,222\n',
            'SpellEffect.enUS': 'ID,SpellID,EffectTriggerSpell\n',
            'SpellTargetRestrictions.enUS': 'ID,SpellID\n',
            'Difficulty': 'ID,FallbackDifficultyID\n8,0\n',
        }
        for key in client.VERIFIED_TABLES:
            path = self.db2 / f'{key}.csv'
            path.write_bytes(tables[key].encode())
            identity = dict(branch='ptr', build=BUILD, table=key.split('.')[0],
                            locale='enUS' if '.' in key else 'zhCN')
            path.with_suffix('.csv.manifest.json').write_text(json.dumps(
                dict(identity=identity, sha256=client.checksum(path))), encoding='utf8')
        self.tables = {
            'ScenarioStep': 'ID,CriteriatreeID\n1,10\n',
            'JournalEncounterXDifficulty': 'ID,JournalEncounterID,DifficultyID\n1,2475,1\n',
            'Creature': 'ID,Name_lang\n267110,Foreman Sullk\n',
            'MapChallengeMode': 'ID,MapID,CriteriaCount_0\n' + ''.join(f'{i},{i},60\n' for i in maps),
            'UiMapGroupMember': 'ID,UiMapID\n1,3062\n',
            'UiMapXMapArt': 'ID,UiMapID,PhaseID,UiMapArtID\n' + ''.join(f'{i},{i},0,1\n' for i in maps),
            'UiMapAssignment': 'ID,MapID,UiMapID,Region_0,Region_1,Region_3,Region_4\n' + ''.join(
                f'{i},{i},{i},-1,-1,1,1\n' for i in maps),
            'UiMapArt': 'ID,UiMapArtStyleID\n1,1\n',
            'UiMapArtStyleLayer': 'ID,UiMapArtStyleID,LayerIndex,LayerWidth,LayerHeight,TileWidth,TileHeight\n'
                                  '1,1,0,32,32,32,32\n',
            'UiMapArtTile': 'ID,LayerIndex,UiMapArtID,ColIndex,RowIndex,FileDataID\n1,0,1,0,0,333\n',
        }
        stream = BytesIO()
        Image.new('RGB', (32, 32), 'blue').save(stream, 'PNG')
        self.image = stream.getvalue()
        self.calls = []
        self.bad = None
        network = patch('requests.Session.get', side_effect=self.get)
        network.start()
        self.addCleanup(network.stop)

    def get(self, url, *, params, allow_redirects, **kwargs):
        self.assertFalse(allow_redirects)
        self.assertTrue(url.startswith('https://wago.tools/'))
        self.calls.append(url)
        if url.endswith('/builds'):
            data = json.dumps({'wowxptr': [dict(version=BUILD, created_at='2026-12-13T12:00:00Z',
                build_config='a'*32, product_config='b'*32, cdn_config='c'*32)]}).encode()
        elif url.endswith('/csv'):
            locale = 'enUS' if url.split('/')[-2] in ('CriteriaTree', 'Spell') else 'zhCN'
            self.assertEqual(params, dict(build=BUILD, locale=locale))
            data = self.tables.get(url.split('/')[-2], 'ID,SpellID\n1,123\n').encode()
        else:
            self.assertEqual(params, dict(version=BUILD))
            data = self.image
        response = MagicMock()
        response.__enter__.return_value = response
        response.status_code = 302 if url.endswith('/' + str(self.bad)) else 200
        response.iter_content.return_value = [data]
        return response

    def prepare(self, flag='--apply'):
        return call_command('prepare_ptr_atlas_assets', '--build', BUILD, '--db2', str(self.db2),
                            '--out', str(self.out), flag, stdout=StringIO())

    def test_import_and_reproject_previous_unknown(self):
        self.prepare('--dry-run')
        self.assertFalse(self.out.exists())
        self.assertFalse(self.calls)
        self.prepare()
        self.assertEqual(len(client.build_sources(BUILD, self.db2, self.out)['supplemental_db2']), 18 + len(client.OPTIONAL_TABLES))
        self.assertFalse(any('/db2/SpellName/' in url for url in self.calls))
        self.assertFalse((self.out / 'icons/111.blp').exists())
        self.assertTrue((self.out / 'icons/222.blp').exists())
        self.calls.clear()
        self.prepare()
        self.assertFalse(self.calls)
        sample = report(encounter=63062, events=[event('cast', 123, source=i) for i in (10, 11, 12)])
        sample['actors'] = [dict(id=i+10, gameID=267110+i, name='Boss', type='NPC', subType='Unknown')
                            for i in range(3)]
        path = self.db2 / 'run.json'
        path.write_text(json.dumps(sample), encoding='utf8')
        summary = import_client(BUILD, self.db2, self.out, [path])
        self.assertTrue(summary['timers_changed'])
        self.assertEqual(PtrMplusConfig.objects.get().dungeon_timers_json['63062']['par_time_ms'], 60000)
        self.assertEqual((summary['floors'], summary['inserted']), (8, 1))
        dungeon = PtrAtlasDungeon.objects.get(map_id=3062)
        self.assertEqual([unit['name'] for unit in dungeon.projection['units']], NAMES)
        run = PtrAtlasSample.objects.get()
        for unit in run.observations['units']:
            self.assertEqual(unit['roles'], ['boss'])
            unit['roles'] = ['unknown']
        run.observations['npc_control'] = dict(events=[], sampled=True)
        run.save()
        self.assertFalse(import_client(BUILD, self.db2, self.out, ())['timers_changed'])
        self.assertEqual(PtrAtlasSample.objects.get().observations, run.observations)
        dungeon.refresh_from_db()
        self.assertEqual([unit['role'] for unit in dungeon.projection['units']], ['boss']*3)
        self.assertTrue(dungeon.projection['spells']['123']['icon'])

    def test_upgrade_keeps_samples_proof_and_assets(self):
        from botend.models import PtrAtlasBuild, PtrAtlasAsset
        from botend.tests.test_ptr_mplus_atlas import START
        old = PtrAtlasBuild.objects.create(version='12.2.0.71269', released_at=START, zone_id=64,
                                           translations={'Test': '测试'})
        dungeon = PtrAtlasDungeon.objects.create(build=old, map_id=3062, encounter_id=63062, name='旧')
        original = PtrAtlasAsset.objects.create(digest='a'*64, content=b'other', media_type='image/webp')
        evidence = fight_evidence(report(encounter=63062))
        sample = PtrAtlasSample.objects.create(dungeon=dungeon, report_code=evidence['code'], fight_id=3,
            started_at=START, evidence=evidence, observations={'units': [], 'npc_control': {'events': []}})
        self.prepare()
        import_client(BUILD, self.db2, self.out, ())
        sample.refresh_from_db()
        self.assertEqual(sample.dungeon.build_id, BUILD)
        self.assertEqual(sample.dungeon.build.translations, old.translations)
        self.assertTrue(sample.dungeon.projection['runs'][0]['control_sampled'])
        self.assertEqual(PtrAtlasBuild.objects.count(), 1)
        original.refresh_from_db()
        self.assertEqual(original.content, b'other')

    def test_follow_ptr_without_new_logs_and_late_journal(self):
        from botend.journal_models import JournalState, JournalRelease, JournalInstance, JournalEncounter
        from botend.models import PtrAtlasAttempt, WowWagoBuildEvent
        from botend.services.journal_ptr_season import KEYSTONE_IDS, TARGETS, preview_id
        from botend.services.ptr_mplus_atlas.follow import follow_ptr
        from botend.services.ptr_mplus_atlas.storage import current_build
        from botend.tests.test_ptr_mplus_atlas import START

        self.prepare()
        path = self.db2 / 'run.json'
        path.write_text(json.dumps(report(events=[event('cast', 123)])), encoding='utf8')
        import_client(BUILD, self.db2, self.out, [path])
        old = current_build()
        old.last_scan_at = START
        old.save()
        attempt = PtrAtlasAttempt.objects.create(build=old, report_code='log', fight_id=8,
                                                 status='unavailable', retry_after=START)
        sample = PtrAtlasSample.objects.get()
        dungeon = sample.dungeon
        projected = dungeon.projection
        projected['spells']['123'].update(name='旧名', search_alias='曾用名', mechanic='旧机制')
        projected['units'][0]['first_progress'] = 0.123
        dungeon.save()
        new = '13.0.0.80001'
        for branch, version, status in [('wow', '14.0.0.90000', 'report_generated'),
                                        ('wowxptr', '13.0.0.80002', 'detected'),
                                        ('wowxptr', new, 'no_class_change')]:
            WowWagoBuildEvent.objects.create(branch=branch, from_build=BUILD, to_build=version, status=status)
        release = JournalRelease.objects.create(build='正式服', status='completed', manifest={})
        state = JournalState.objects.create(active_release=release)
        maps = list(client.MAPS.values())
        with self.settings(BASE_DIR=self.db2.parent), patch(__name__ + '.BUILD', new):
            from botend.services.ptr_mplus_atlas.follow import directories
            db2, assets = directories(new)
            with self.assertRaises(OSError):
                follow_ptr(offline=True)
            self.assertEqual(current_build().pk, old.pk)
            attempt.refresh_from_db()
            self.assertEqual(attempt.build_id, old.pk)

            def supply(table, locale, **kwargs):
                key = table if locale == 'zhCN' else table + '.' + locale
                db2.mkdir(parents=True, exist_ok=True)
                csv = db2 / (key + '.csv')
                content = (self.db2 / csv.name).read_text('utf8')
                if key == 'JournalEncounter':
                    content += ''.join(f'{100+i},{1322+i},首领,{mid},0,说明,0.3,0.6\n'
                                       for i, mid in enumerate(maps[:-1]))
                if key == 'JournalEncounterSection':
                    content += ''.join(f'{100+i},{100+i},123\n' for i in range(7))
                csv.write_bytes(content.encode())
                identity = dict(branch='ptr', build=new, table=table, locale=locale)
                csv.with_suffix('.csv.manifest.json').write_text(json.dumps(
                    dict(identity=identity, sha256=client.checksum(csv))), encoding='utf8')

            with patch('botend.services.wow_instance_changes.InstanceSource.rows', side_effect=supply) as load:
                self.bad = 333
                with self.assertRaises(CommandError):
                    follow_ptr()
                self.assertEqual(current_build().pk, old.pk)
                self.bad = None
                with patch('botend.services.ptr_mplus_atlas.rotation.discover_rotation', side_effect=ValueError):
                    upgraded = follow_ptr(client=MagicMock())
                    self.assertTrue(upgraded['upgraded'] and upgraded['rotation_retry'])
                self.assertEqual(load.call_count, len(client.VERIFIED_TABLES))
            active = current_build()
            self.assertEqual((active.pk, active.last_scan_at), (new, START))
            self.assertEqual(active.dungeons.count(), 8)
            sample_after = PtrAtlasSample.objects.get(pk=sample.pk)
            self.assertEqual((sample_after.observations, sample_after.evidence), (sample.observations, sample.evidence))
            view = sample_after.dungeon.projection
            def measured(view):
                from copy import deepcopy
                rows = deepcopy(view['units'])
                for row in rows:
                    for spell in row['spells']:
                        spell.pop('sections', None)
                return rows

            self.assertEqual(measured(view), projected['units'])
            for key in ('runs', 'controls'):
                self.assertEqual(view[key], projected[key])
            self.assertEqual(view['spells']['123']['assessment']['build'], new)
            self.assertNotEqual(view['spells']['123']['mechanic'], '旧机制')
            self.assertEqual(view['spells']['123']['search_alias'], '曾用名 / 旧名')
            attempt.refresh_from_db()
            self.assertEqual((attempt.build_id, attempt.status, attempt.retry_after), (new, 'unavailable', START))
            self.calls.clear()
            self.assertTrue(follow_ptr()['unchanged'])
            overlays = {}
            journal = JournalRelease.objects.create(build='正式服+ptr-' + new, status='completed')
            for iid in KEYSTONE_IDS:
                mid = TARGETS[iid][0]
                key = preview_id(iid)
                overlays[str(key)] = dict(source_build=new, source_journal_id=iid)
                inst = JournalInstance.objects.create(release=journal, journal_id=key, kind='dungeon', name='副本')
                jid = 2913 if mid == 3062 else 100 + maps.index(mid)
                section = dict(id=1 if jid == 2913 else jid, spell_id=123, title='手册异名', parent=0,
                               difficulty_ids=[8], descriptions={'8': '说明'}, type=2)
                JournalEncounter.objects.create(instance=inst, journal_id=jid, name='首领',
                                               payload=dict(difficulty_ids=[8], sections=[section]))
            journal.manifest = dict(ptr_overlays=overlays)
            journal.save()
            state.active_release = journal
            state.save()
            self.assertEqual(follow_ptr(offline=True)['changed'], 8)
            view = active.dungeons.get(map_id=725).projection
            self.assertEqual(view['spells']['123']['name'], '技能')
            self.assertIn('手册异名', view['spells']['123']['search_alias'])
            self.assertEqual(measured(view), projected['units'])
            self.assertTrue(follow_ptr()['unchanged'])
            self.assertFalse(self.calls)

    def test_late_new_zone_archives_current_samples_and_switches_timers(self):
        from botend.models import PtrAtlasAttempt
        from botend.services.ptr_mplus_atlas.storage import current_build, add_report
        from botend.services.ptr_mplus_atlas.follow import follow_ptr
        from botend.services.ptr_mplus_collector import _fight_defaults
        from botend.services.ptr_mplus_atlas.rotation import sync_timers
        from botend.dashboard.ptr_mplus_config import PtrMplusConfigForm

        self.prepare()
        run = report(encounter=63062, events=[event('cast', 123)])
        path = self.db2 / 'fight.json'
        path.write_text(json.dumps(run))
        import_client(BUILD, self.db2, self.out, [path])
        before = PtrAtlasSample.objects.get()
        active = current_build()
        attempt = PtrAtlasAttempt.objects.create(build=active, report_code=run['code'], fight_id=3, status='inserted')
        config = PtrMplusConfig.objects.get()
        config.last_report_watermark_ms = 999
        config.save()
        plan = dict(zone=81, display=42, name='Mythic+ Season 4 (PTR)', season=4, expansion=11,
                    maps=[dict(encounter=901, challenge=3062, map=3062, name_en='New')])
        with patch('botend.services.ptr_mplus_atlas.rotation.discover_rotation', return_value=plan), patch(
                'botend.services.ptr_mplus_atlas.follow.prepare', return_value=(self.db2, self.out)):
            with patch('botend.services.ptr_mplus_atlas.rotation.sync_timers', side_effect=ValueError('冲突')):
                with self.assertRaisesRegex(ValueError, '冲突'):
                    follow_ptr(client=MagicMock())
            self.assertEqual(current_build().zone_id, 64)
            self.assertEqual(PtrAtlasSample.objects.get().dungeon.build_id, BUILD)
            self.assertTrue(follow_ptr(client=MagicMock())['upgraded'])
            self.assertTrue(follow_ptr(client=MagicMock())['unchanged'])
        current = current_build()
        config.refresh_from_db()
        self.assertEqual((current.zone_id, config.zone_id, config.last_report_watermark_ms), (81, 81, None))
        self.assertEqual(current.dungeons.get().encounter_id, 901)
        self.assertFalse(current.dungeons.get().samples.exists())
        attempt.refresh_from_db()
        before.refresh_from_db()
        self.assertEqual(before.dungeon.build_id, attempt.build_id)
        self.assertTrue(attempt.build.sources['archived'])
        self.assertEqual(attempt.build.sources['build'], BUILD)
        self.assertEqual(list(config.dungeon_timers_json), ['901'])
        self.assertEqual([r[0] for r in PtrMplusConfigForm(config).timer_rows], ['901'])
        with self.assertRaises(ValueError):
            add_report(current, run)
        new = dict(run, zone=81, fight=dict(run['fight'], encounterID=901))
        self.assertEqual(add_report(current, new, ['1', '2', '3', '4', '5']), 'inserted')
        fight = dict(new['fight'], keystoneTime=60001, keystoneBonus=0)
        self.assertIsNone(_fight_defaults(fight, config, 100000, 'us'))
        data = current.dungeons.get().client_data
        data['timer'] = 61
        self.assertTrue(sync_timers(current, [data], current))
        config.refresh_from_db()
        self.assertEqual(_fight_defaults(fight, config, 100000, 'us')['par_time_ms'], 61000)
        config.dungeon_timers_json['901']['par_time_ms'] = 51000
        config.save()
        data['timer'] = 62
        self.assertTrue(sync_timers(current, [data], current))
        self.assertFalse(sync_timers(current, [data], current))
        config.refresh_from_db()
        self.assertEqual(config.dungeon_timers_json['901']['par_time_ms'], 51000)

    def test_published_section_fills_db2_placeholders_only(self):
        from botend.services.ptr_mplus_atlas.storage import combine_journal
        section = dict(section=2, spell=31, title='第 6 区', body='施放 $s1 点伤害')
        boss = dict(id=1, sections=[section], spells=[31])
        data = dict(id=42, journal=[boss], spells={'31': dict(name='第6区', description='施放 $s1 点伤害')})
        published = dict(section, title='新技能', body='每两秒造成伤害')
        combine_journal(data, {1: dict(boss, sections=[published])}, {})
        self.assertEqual(section, published)
        self.assertEqual(data['spells']['31']['search_alias'], '新技能')

    def test_section_names_reject_placeholder_titles(self):
        self.prepare()
        (self.db2 / 'JournalEncounterSection.csv').write_text(
            'ID,JournalEncounterID,SpellID,Title_lang,BodyText_lang\n1,2913,1335986,第11部分,技能说明\n'
            '2,2913,123,Section 11,测试说明\n3,2913,456,有效技能名,描述\n', encoding='utf8')
        sections = client.map_data(self.db2, self.out, {})[3062]['section_text']
        for key in ('1335986', '123'):
            self.assertNotIn('name', sections[key])
        self.assertEqual(sections['456']['name'], '有效技能名')

    def test_uldaman_keystone_and_alerts(self):
        self.prepare()
        iid = 1322 + list(client.MAPS.values()).index(2451)
        bosses = [2475, 2487, 2484, 2476, 2479]
        (self.db2 / 'JournalEncounter.csv').write_text(
            'ID,JournalInstanceID,Name_lang,UiMapID,OrderIndex,Description_lang,Map_0,Map_1,Flags\n' +
            ''.join(f'{boss},{iid},首领,2451,{i},测试,0.1,0.2,{2 if not i else 0}\n'
                    for i, boss in reversed(list(enumerate(bosses)))), encoding='utf8')
        (self.db2 / 'JournalEncounterSection.csv').write_text(
            'ID,JournalEncounterID,SpellID,IconFlags,Flags\n1,2475,999,64,0\n2,2487,1228462,16383,0\n'
            '3,2487,1325001,8192,0\n4,2487,1327317,8192,0\n5,2487,123,64,2\n', encoding='utf8')
        (self.db2 / 'JournalSectionXDifficulty.enUS.csv').write_text(
            'ID,JournalEncounterSectionID,DifficultyID\n1,5,1\n', encoding='utf8')
        dungeon = client.map_data(self.db2, self.out, {})[2451]
        self.assertEqual([b['id'] for b in dungeon['journal']], bosses[1:])
        self.assertEqual([b['id'] for b in dungeon['bosses']], bosses[1:])
        from botend.services.ptr_mplus_atlas.storage import summarize
        projection = summarize(PtrAtlasDungeon(client_data=dict(dungeon, spells={})), [])
        self.assertEqual(set(projection['spells']), {'1228462', '1325001', '1327317'})
        self.assertEqual(projection['spells']['1228462']['alerts'], list(client.ALERT_KEYS))
        for spell in projection['spells'].values():
            self.assertIn('bleed', spell['alerts'])
            self.assertFalse(spell.get('dispel'))

    def test_resume_rejects_redirect_and_repairs_changed_files(self):
        self.bad = 222
        with self.assertRaisesRegex(CommandError, '302'):
            self.prepare()
        self.assertFalse((self.out / 'atlas-source.json').exists())
        self.bad = None
        self.calls.clear()
        (self.out / 'tiles/333.blp').write_bytes(b'bad')
        self.prepare()
        self.assertEqual([u.split('/')[-1] for u in self.calls], ['333', '222'])
        (self.out / 'icons/222.blp').write_bytes(b'bad')
        with self.assertRaisesRegex(ValueError, '图像与清单'):
            client.build_sources(BUILD, self.db2, self.out)
        (self.out / 'Creature.csv').write_bytes(b'bad')
        with self.assertRaisesRegex(ValueError, '来源清单'):
            client.build_sources(BUILD, self.db2, self.out)
        self.prepare()
        self.assertTrue(self.calls[-2].endswith('/Creature/csv'))

    def test_reject_unverified_directory_and_wrong_core_build(self):
        self.out.mkdir()
        (self.out / '100.blp').write_bytes(self.image)
        with self.assertRaisesRegex(CommandError, '构建凭据'):
            self.prepare()
        (self.db2 / 'Spell.csv').write_bytes(b'bad')
        with self.assertRaisesRegex(CommandError, '核心 DB2'):
            self.prepare()
        self.assertFalse(self.calls)

    def test_forces_only_direct_kills_and_unambiguous_map(self):
        from botend.services.ptr_mplus_atlas.storage import summarize
        from types import SimpleNamespace
        self.out.mkdir()
        (self.out / 'ScenarioStep.csv').write_text('ID,CriteriatreeID\n1,10\n')
        (self.out / 'CriteriaTree.csv').write_text(
            'ID,Parent,Description_lang,Operator,Amount,CriteriaID\n10,0,,0,0,0\n11,10,Enemy Forces,9,717,0\n'
            '12,11,,0,20,1\n13,11,,0,30,2\n14,12,,0,15,3\n15,0,Enemy Forces,9,99,0\n16,15,,0,50,1\n')
        (self.out / 'Criteria.csv').write_text('ID,Type,Asset\n1,0,265557\n2,92,265558\n3,0,265559\n')
        self.assertFalse(client.enemy_forces(self.out, {3062: {265557}, 725: {265557}}))
        data = client.enemy_forces(self.out, {3062: {265557}, 725: {1}})[3062]
        self.assertEqual(data, dict(forces_total=717, forces={'265557': 20}))
        (self.out / 'ScenarioStep.csv').write_text('ID,CriteriaTreeID\n1,10\n')
        self.assertEqual(client.enemy_forces(self.out, {3062: {265557}})[3062], data)
        dungeon = PtrAtlasDungeon(client_data=dict(data, id=3062, name='测试', icon=None, floors=[],
                                                   bosses=[], names={}, spells={}))
        units = [dict(id=i, original='怪物', roles=['enemy'], points=[], spells={}) for i in (265557, 265558)]
        sample = SimpleNamespace(evidence=fight_evidence(report(encounter=63062)), observations=dict(units=units))
        result = summarize(dungeon, [sample])
        self.assertEqual(result['forces_total'], 717)
        self.assertEqual(result['units'][0]['forces_pct'], 2.79)
        self.assertNotIn('forces_count', result['units'][1])

    def test_related_spell_text(self):
        from botend.services.ptr_mplus_atlas.localization import localize
        self.prepare()
        (self.db2 / 'SpellName.csv').write_text('ID,Name_lang\n' + ''.join(
            f'{sid},Pierce\n' for sid in (1, 2, 3, 4, 5, 6, 7, 8, 9)) + '10,Other\n11,[DNT] Pierce\n')
        (self.db2 / 'Spell.csv').write_text('ID,Description_lang\n2,$@spelldesc9\n4,Child text\n'
            '6,Conflicting text\n9,Inflicts damage\n10,Unrelated\n11,Test text\n')
        (self.db2 / 'SpellEffect.enUS.csv').write_text(
            'ID,SpellID,EffectTriggerSpell,DifficultyID,Effect,EffectAura,EffectIndex\n'
            '1,2,1,23,64,0,0\n2,3,4,8,64,0,0\n3,2,5,8,64,0,1\n4,6,5,8,64,0,0\n'
            '5,10,7,8,64,0,0\n6,11,8,8,64,0,0\n')
        spells = client.spell_data(self.db2, self.out, {1, 3, 5, 7, 8}, BUILD, {})
        self.assertEqual(spells[1]['description_from_spell_id'], 2)
        self.assertEqual(spells[3]['description'], 'Child text')
        for sid in (5, 7, 8):
            self.assertFalse(spells[sid]['description'])
        localize(dict(units=[], bosses=[], spells=spells), {'Inflicts damage': '造成伤害'})
        self.assertEqual(spells[1]['description'], '造成伤害')
        self.assertEqual(spells[1]['description_original'], 'Inflicts damage')
        self.assertEqual(spells[1]['description_source'], 'related')

    def test_same_unit_description_never_leaks_to_another_unit(self):
        from botend.services.ptr_mplus_atlas.storage import summarize
        from botend.services.ptr_mplus_atlas.localization import localize
        spells = {'1': dict(name='穿刺'), '2': dict(name='穿刺', description='Inflicts damage')}
        journal = [dict(id=n, name='首领', description='', spells=ids) for n, ids in [(1, [1, 2]), (2, [1])]]
        result = summarize(PtrAtlasDungeon(client_data=dict(id=3062, name='测试', icon=None, floors=[],
            bosses=[], journal=journal, spells=spells)), [])
        localize(result, {'Inflicts damage': '造成伤害'})
        first, second = result['units']
        self.assertEqual(first['spells'][0]['description_from_spell_id'], 2)
        self.assertEqual(first['spells'][0]['description_original'], 'Inflicts damage')
        self.assertNotIn('description', second['spells'][0])
        self.assertFalse(result['spells']['1'].get('description'))

    def test_portrait_sources_and_offline_import(self):
        from botend.services.ptr_mplus_atlas.portraits import mdt_displays, sources
        root = self.db2
        (root / 'mdt_1.json').write_text(json.dumps(dict(dungeons=[dict(enemies=[
            dict(npc_id=1, metadata=dict(display_id=777))])])))
        (root / 'mdt_10.json').write_text(json.dumps(dict(dungeons=[dict(enemies=[dict(npcId=2, displayId=888)])])))
        (root / 'mdt_2.json').write_text(json.dumps(dict(dungeons=[dict(enemies=[dict(npcId=2, displayId=555)])])))
        (root / 'map.lua').write_text('a = { { ["id"] = 3, ["displayId"] = 999 }, {id=4, clones={{displayId=123}}} }')
        mdt = mdt_displays(root, root)
        self.assertEqual(mdt, {1: 777, 2: 888, 3: 999})
        self.tables['Creature'] = 'ID,Name_lang,DisplayID_0\n267110,Boss,123\n1,Mob,456\n'
        self.tables['CreatureDisplayInfo'] = 'ID,PortraitTextureFileDataID\n456,567\n'
        path = root / 'JournalEncounterCreature.csv'
        path.write_text('ID,JournalEncounterID,OrderIndex,Name_lang,CreatureDisplayInfoID,IconFileDataID\n'
                        '1,2913,0,深痕工头,142500,8471844\n', encoding='utf8')
        receipt = path.with_suffix('.csv.manifest.json')
        receipt.write_text(json.dumps(dict(json.loads(receipt.read_bytes()), sha256=client.checksum(path))))
        self.prepare()
        self.assertEqual(list(sources(root, self.out, {1, 2, 3, 4, 267110}, mdt)),
                         [(1, 456, 567), (2, 888, None), (3, 999, None), (4, None, None), (267110, 142500, 8471844)])
        self.calls.clear()
        call_command('prepare_ptr_atlas_assets', '--build', BUILD, '--db2', str(root), '--out', str(self.out),
                     '--apply', '--offline', stdout=StringIO())
        self.assertFalse(self.calls)
        import_client(BUILD, root, self.out, ())
        digest = PtrAtlasDungeon.objects.get(map_id=3062).projection['units'][0]['portrait']
        with Image.open(BytesIO(PtrAtlasAsset.objects.get(pk=digest).content)) as image:
            self.assertEqual((image.format, image.size), ('WEBP', (96, 96)))

    def test_portrait_webthumb_fallback_and_missing(self):
        from botend.services.ptr_mplus_atlas.portraits import thumbnail
        session = MagicMock()
        session.get.return_value.__enter__.return_value.status_code = 404
        self.assertIsNone(thumbnail(session, 513, {}))
        self.assertEqual([call.args[0] for call in session.get.call_args_list], [
            'https://oss.wowdaily.cn/mythic-planner/model-previews/513.webp',
            'https://wow.zamimg.com/modelviewer/ptr2/webthumbs/npc/1/513.webp',
            'https://wow.zamimg.com/modelviewer/live/webthumbs/npc/1/513.webp',
        ])
        for call in session.get.call_args_list:
            self.assertEqual(call.kwargs, dict(timeout=(5, 12), stream=True, allow_redirects=False, headers={
                'User-Agent': 'Mozilla/5.0', 'Accept': 'image/avif,image/webp,image/apng,image/*,*/*;q=0.8'}))
        session.get.reset_mock()
        session.get.return_value.__enter__.return_value.status_code = 200
        session.get.return_value.__enter__.return_value.iter_content.return_value = [self.image]
        self.assertEqual(Image.open(BytesIO(thumbnail(session, 513, {}))).size, (96, 96))

        session.get.assert_called_once()
        session.get.reset_mock()
        cached = self.db2 / 'preview.webp'
        cached.write_bytes(self.image)
        self.assertTrue(thumbnail(session, 513, {513: [cached]}))
        session.get.assert_not_called()

    def test_scenario_header_and_optional_skip(self):
        from botend.management.commands.prepare_ptr_atlas_assets import validate_csv
        for column in ('CriteriatreeID', 'CriteriaTreeID'):
            validate_csv('ScenarioStep', f'ID,{column}\n1,10\n'.encode())
        self.tables['ScenarioStep'] = 'ID,Other\n1,10\n'
        self.assertIn('跳过可选表：ScenarioStep', self.prepare())
        self.assertFalse((self.out / 'ScenarioStep.csv').exists())
        self.assertFalse(client.enemy_forces(self.out, {3062: {265557}}))

    def test_english_names_from_spell_and_legacy_cache(self):
        self.tables['Spell'] = ('ID,Name_lang,Description_lang\n1,Pierce,\n2,Pierce,Inflicts damage\n'
                                '3,Other,\n123,Ability,English text\n')
        self.prepare()
        self.assertFalse((self.out / 'SpellName.enUS.csv').exists())
        original = (self.db2 / 'SpellEffect.enUS.csv').read_bytes()
        (self.db2 / 'SpellEffect.enUS.csv').write_text(
            'ID,SpellID,EffectTriggerSpell,DifficultyID,Effect,EffectAura,EffectIndex\n'
            '1,2,1,23,64,0,0\n2,2,3,23,64,0,1\n')
        tables = client.spell_tables(self.db2, self.out, {1, 2})
        # 触发子法术 3 需要名称用于展示，但不同名不能借用父法术正文。
        self.assertEqual(tables['SpellName'], [
            {'ID': '1', 'Name_lang': 'Pierce'}, {'ID': '2', 'Name_lang': 'Pierce'},
            {'ID': '3', 'Name_lang': 'Other'},
        ])
        spells = client.spell_data(self.db2, self.out, {1, 3, 123}, BUILD, {})
        self.assertEqual(spells[1]['name'], 'Pierce')
        self.assertEqual(spells[1]['description_from_spell_id'], 2)
        self.assertEqual(spells[1]['description'], 'Inflicts damage')
        self.assertFalse(spells[3]['description'])
        self.assertEqual(spells[123]['name'], '技能')
        (self.db2 / 'SpellEffect.enUS.csv').write_bytes(original)
        legacy = self.out / 'SpellName.enUS.csv'
        legacy.write_text('ID,Name_lang\n1,Legacy\n')
        path = self.out / 'atlas-source.json'
        manifest = json.loads(path.read_bytes())
        manifest['supplemental_db2'][legacy.name] = client.checksum(legacy)
        path.write_text(json.dumps(manifest))
        client.build_sources(BUILD, self.db2, self.out)
        self.calls.clear()
        self.prepare()
        self.assertFalse(self.calls)
        self.assertEqual(client.spell_data(self.db2, self.out, {1}, BUILD, {})[1]['name'], 'Legacy')

    def test_optional_tables_missing_and_tampering(self):
        self.prepare()
        path = self.out / 'CriteriaTree.csv'
        path.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, '来源清单'):
            client.build_sources(BUILD, self.db2, self.out)
        path.rename(self.out / 'absent.csv')
        self.assertFalse(client.enemy_forces(self.out, {3062: {265557}}))
        import_client(BUILD, self.db2, self.out, ())
        self.assertNotIn('forces_total', PtrAtlasDungeon.objects.get(map_id=3062).projection)

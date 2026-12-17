"""用八张最小地图和模拟 Wago 响应重放准备、续传、导入与重投影。"""
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from django.core.management import call_command, CommandError
from django.test import TestCase
from PIL import Image

from botend.models import PtrAtlasDungeon, PtrAtlasSample, PtrMplusConfig
from botend.services.ptr_mplus_atlas import client_data as client
from botend.services.ptr_mplus_atlas.storage import import_client
from botend.tests.test_ptr_mplus_atlas import event, report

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
            self.assertEqual(params, dict(build=BUILD, locale='zhCN'))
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
        self.assertEqual(len(client.build_sources(BUILD, self.db2, self.out)['supplemental_db2']), 18)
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
        from botend.tests.test_ptr_mplus_atlas import START, fight_evidence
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

"""MDT PTR 第三赛季独立同步与前端软合并回归测试。"""

import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from botend.models import (
    MythicDungeon,
    MythicDungeonDataVersion,
    MythicDungeonEnemy,
    MythicDungeonFloor,
    MythicDungeonSelectionGroup,
    MythicDungeonSelectionMembership,
    MythicDungeonSpawn,
    WowSpellSnapshot,
)
from botend.mythic_planner.auto_update import active_version
from botend.mythic_planner.mdt_converter import (
    MAP_OUTPUT_HEIGHT,
    MAP_OUTPUT_WIDTH,
    compose_worldmap_tiles,
)
from botend.mythic_planner.ptr_sync import PTR_SOURCE_NAME, PTR_VERSION_KEY, sync_ptr_mdt
from botend.mythic_planner.services import (
    decode_share_code,
    encode_share_code,
    get_active_dungeon,
    serialize_catalog,
)


def _png_bytes(width, height, color):
    buf = io.BytesIO()
    Image.new('RGBA', (width, height), color).save(buf, 'PNG')
    return buf.getvalue()


def _write_fake_ptr_source(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    (root / 'LICENSE').write_text('GPL-2.0-only\n', encoding='utf-8')
    (root / 'Locales').mkdir(parents=True)
    (root / 'Locales' / 'enUS.lua').write_text(
        'local _, MDT = ...\nlocal L = MDT.L\n'
        'L["Midnight Season 3"] = "Midnight Season 3"\n'
        'L["ThraegarsStand"] = "Thraegar\'s Stand"\n'
        'L["TheStonecore"] = "The Stonecore"\n'
        'L["MagistersTerrace"] = "Magisters\' Terrace"\n',
        encoding='utf-8',
    )
    (root / 'Locales' / 'zhCN.lua').write_text(
        'local _, MDT = ...\nlocal L = MDT.L\n'
        'L["stonecoreShortName"] = "巨石"\n'
        'L["MagistersTerrace"] = "魔导师平台"\n',
        encoding='utf-8',
    )
    (root / 'Modules').mkdir(parents=True)
    (root / 'Modules' / 'DungeonSelect.lua').write_text(
        'tinsert(MDT.seasonList, L["Midnight Season 3"])\n'
        'tinsert(MDT.dungeonSelectionToIndex, { 170, 171, 153 })\n'
        'tinsert(MDT.seasonList, L["Midnight Season 1"])\n'
        'tinsert(MDT.dungeonSelectionToIndex, { 153 })\n',
        encoding='utf-8',
    )
    midnight = root / 'Midnight'
    midnight.mkdir(parents=True)
    (midnight / 'load_midnight.xml').write_text(
        '<Ui><Script file="ThraegarsStand.lua"/><Script file="TheStonecore.lua"/><Script file="MagistersTerrace.lua"/></Ui>',
        encoding='utf-8',
    )
    lua_template = (
        'local dungeonIndex = {idx}\n'
        'MDT.mapInfo[dungeonIndex] = {{ englishName = "{en}", mapID = {map_id}, shortName = L["{short}"] }}\n'
        'MDT.dungeonSubLevels[dungeonIndex] = {{ [1] = L["{key}"] }}\n'
        'MDT.dungeonTotalCount[dungeonIndex] = {{ normal = {total} }}\n'
        'MDT.mapPOIs[dungeonIndex] = {{ [1] = {{}} }}\n'
        'MDT.dungeonEnemies[dungeonIndex] = {{\n'
        '  [1] = {{ id = {npc}, name = "{mob}", count = 20, health = 100000, level = 82,\n'
        '    creatureType = "Humanoid", displayId = 12345,\n'
        '    spells = {{ [{spell}] = {{}} }},\n'
        '    clones = {{ [1] = {{ x = 420, y = -280, sublevel = 1, g = 1 }} }},\n'
        '  }},\n'
        '}}\n'
        '{tex_marker}\n'
    )
    (midnight / 'ThraegarsStand.lua').write_text(
        lua_template.format(
            idx=170, en="Thraegar's Stand", map_id=593, short='ThraegarsStand',
            key='ThraegarsStand', total=717, npc=265557, mob='Flingin Mole', spell=900001,
            tex_marker='MDT.dungeonMaps[dungeonIndex] = { [1] = { customTextures = "ThraegarsStand" } }',
        ),
        encoding='utf-8',
    )
    (midnight / 'TheStonecore.lua').write_text(
        lua_template.format(
            idx=171, en='The Stonecore', map_id=541, short='stonecoreShortName',
            key='TheStonecore', total=776, npc=43917, mob='Stonecore Earthshaper', spell=900002,
            tex_marker='MDT.dungeonMaps[dungeonIndex] = { [0] = "TheStoneCore", [1] = "TheStoneCore1_" }',
        ),
        encoding='utf-8',
    )
    (midnight / 'MagistersTerrace.lua').write_text(
        lua_template.format(
            idx=153, en="Magisters' Terrace", map_id=558, short='MagistersTerrace',
            key='MagistersTerrace', total=585, npc=240001, mob='Sunblade Mage', spell=900003,
            tex_marker='MDT.dungeonMaps[dungeonIndex] = { [1] = { customTextures = "MagistersTerrace" } }',
        ),
        encoding='utf-8',
    )
    tile_bytes = _png_bytes(128, 128, (30, 50, 70, 255))
    for tex_dir in ('ThraegarsStand', 'MagistersTerrace'):
        target = midnight / 'Textures' / tex_dir
        target.mkdir(parents=True)
        for index in range(1, 151):
            (target / f'1_{index}.png').write_bytes(tile_bytes)


class MdtPtrOverlayTests(TestCase):
    def setUp(self):
        self.live = MythicDungeonDataVersion.objects.create(
            key='mdt-6-3-38',
            label='MythicDungeonTools 6.3.38 午夜版本数据',
            game_version='Midnight',
            season='MythicDungeonTools 6.3.38',
            source_name='MythicDungeonTools',
            is_active=True,
            metadata={'source_tag': '6.3.38', 'source_commit': 'a' * 40},
        )
        self.live_s1 = MythicDungeonSelectionGroup.objects.create(
            data_version=self.live,
            key='midnight-season-1',
            name='Midnight Season 1',
            name_zh='至暗之夜 第一赛季',
            order=2,
            is_active=True,
        )
        self.live_mt = MythicDungeon.objects.create(
            data_version=self.live,
            key='magisters-terrace',
            external_index=153,
            name="Magisters' Terrace",
            name_zh='魔导师平台',
            total_enemy_forces=500,
            order=1,
            is_active=True,
        )
        MythicDungeonSelectionMembership.objects.create(
            selection_group=self.live_s1,
            dungeon=self.live_mt,
            order=1,
            is_active=True,
        )
        live_floor = MythicDungeonFloor.objects.create(
            dungeon=self.live_mt, key='floor-1', floor_index=1, name='Floor 1', is_active=True,
        )
        live_enemy = MythicDungeonEnemy.objects.create(
            dungeon=self.live_mt, key='npc-1', npc_id=1, name='Live Mob',
            enemy_forces=10, is_active=True, metadata={'source_enemy_index': 1},
        )
        MythicDungeonSpawn.objects.create(
            enemy=live_enemy, floor=live_floor, key='clone-1', x=50.0, y=50.0,
            is_active=True, metadata={'source_clone_index': 1},
        )
        for sid, zh in ((900001, '投掷碎石'), (900002, '大地冲击'), (900003, '奥术齐射')):
            WowSpellSnapshot.objects.create(
                spell_id=sid, branch='wowxptr', locale='zhCN', snapshot_build='12.2.0.71509',
                name=f'Spell {sid}', name_zh=zh, description=f'{zh}说明',
            )

    def test_compose_worldmap_tiles_crops_and_resizes_to_mdt_dimensions(self):
        tiles = {(r, c): _png_bytes(256, 256, (r * 70, c * 60, 120, 255)) for r in range(3) for c in range(4)}
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / 'the-stonecore' / 'floor-1.webp'
            manifest = compose_worldmap_tiles('the-stonecore', tiles, out)
            self.assertEqual((manifest['output_width'], manifest['output_height']), (MAP_OUTPUT_WIDTH, MAP_OUTPUT_HEIGHT))
            with Image.open(out) as rendered:
                self.assertEqual(rendered.size, (MAP_OUTPUT_WIDTH, MAP_OUTPUT_HEIGHT))

    def test_ptr_sync_soft_merges_catalog_supports_mdt_codec_and_auto_retires(self):
        worldmap_tiles = {
            'the-stonecore': {
                (r, c): _png_bytes(256, 256, (80, 90, 100, 255))
                for r in range(3) for c in range(4)
            },
        }
        with TemporaryDirectory() as tmp:
            source_dir = Path(tmp) / 'mdt-ptr'
            _write_fake_ptr_source(source_dir)
            with patch(
                'botend.mythic_planner.ptr_sync.UpstreamPtrClient.fetch_wago_worldmap_tiles',
                return_value=worldmap_tiles,
            ):
                result = sync_ptr_mdt(
                    source_dir=source_dir,
                    commit='b' * 40,
                    wago_build='12.2.0.71509',
                    fetch_remote_tooltips=False,
                    upload_maps=False,
                )
        self.assertEqual(result['status'], 'updated')
        self.assertEqual(result['remapped_dungeon_keys'], {'magisters-terrace': 'ptr-magisters-terrace'})
        self.assertEqual(result['counts']['dungeons'], 3)

        # 正式服活动版本未受影响，auto_update.active_version 依然只看到正式版。
        self.assertEqual(active_version().pk, self.live.pk)
        ptr_version = MythicDungeonDataVersion.objects.get(key=PTR_VERSION_KEY)
        self.assertFalse(ptr_version.is_active)
        self.assertEqual(ptr_version.source_name, PTR_SOURCE_NAME)

        # 软合并目录保持 7 条 SQL 查询预算以内，且完整包含第三赛季 PTR 分组与 3 个副本。
        with CaptureQueriesContext(connection) as queries:
            catalog = serialize_catalog()
        self.assertLessEqual(len(queries), 7)
        self.assertEqual(
            [g['key'] for g in catalog['selection_groups']],
            ['midnight-season-3', 'midnight-season-1'],
        )
        self.assertEqual(catalog['selection_groups'][0]['name_zh'], '至暗之夜 第三赛季 (PTR)')
        dungeon_keys = {d['key']: d for d in catalog['dungeons']}
        self.assertIn('thraegars-stand', dungeon_keys)
        self.assertIn('the-stonecore', dungeon_keys)
        self.assertIn('ptr-magisters-terrace', dungeon_keys)
        self.assertIn('magisters-terrace', dungeon_keys)
        self.assertTrue(dungeon_keys['thraegars-stand']['is_ptr'])
        self.assertEqual(dungeon_keys['thraegars-stand']['name_zh'], '斯雷加坚守之地')
        self.assertEqual(dungeon_keys['the-stonecore']['name_zh'], '巨石之核')

        # 公开详情 API 与 MDT 分享码双向编解码支持 PTR 独有副本与重叠副本。
        resp = self.client.get('/portal/api/mythic-planner/dungeons/thraegars-stand/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['data']['total_enemy_forces'], 717)

        thraegar = get_active_dungeon('thraegars-stand')
        enemy_key = thraegar.enemies.first().key
        spawn_key = thraegar.enemies.first().spawns.first().key
        code = encode_share_code({
            'version': 1, 'dungeon_key': 'thraegars-stand', 'name': 'PTR 路线',
            'dungeon_level': 16, 'current_floor_key': 'floor-1',
            'pulls': [{'id': 'p1', 'name': 'Pull 1', 'color': '#e879f9', 'spawn_uids': [f'{enemy_key}:{spawn_key}']}],
            'annotations': [],
        })
        decoded = decode_share_code(code)
        self.assertEqual(decoded['dungeon_key'], 'thraegars-stand')

        ptr_mt = get_active_dungeon('ptr-magisters-terrace')
        mt_enemy = ptr_mt.enemies.first()
        mt_code = encode_share_code({
            'version': 1, 'dungeon_key': 'ptr-magisters-terrace', 'name': 'S3 魔导',
            'dungeon_level': 17, 'current_floor_key': 'floor-1',
            'pulls': [{'id': 'p1', 'name': 'Pull 1', 'color': '#e879f9',
                       'spawn_uids': [f'{mt_enemy.key}:{mt_enemy.spawns.first().key}']}],
            'annotations': [],
        })
        self.assertEqual(decode_share_code(mt_code)['dungeon_key'], 'magisters-terrace')
        self.assertEqual(
            decode_share_code(mt_code, preferred_dungeon_key='ptr-magisters-terrace')['dungeon_key'],
            'ptr-magisters-terrace',
        )

        # 当正式服版本将来自带 midnight-season-3 时，PTR 叠加层自动退役。
        MythicDungeonSelectionGroup.objects.create(
            data_version=self.live,
            key='midnight-season-3',
            name='Midnight Season 3',
            name_zh='至暗之夜 第三赛季',
            order=1,
            is_active=True,
        )
        retired_catalog = serialize_catalog()
        self.assertNotIn('ptr_overlay', retired_catalog)
        self.assertNotIn('thraegars-stand', {d['key'] for d in retired_catalog['dungeons']})
        self.assertIsNone(get_active_dungeon('thraegars-stand'))

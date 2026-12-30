"""对照 PTR 目录、同构建法术索引与按职责划分的榜首。"""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

from bs4 import BeautifulSoup
from django.db import connection
from django.template.loader import render_to_string
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from botend.models import (
    SimcAplSymbol, SimcAplSymbolScope, SimcSkillDamageSnapshot, WowItemSnapshot,
    WowSpellSnapshot, WowTalentNodeMetadata, WowTalentVersion,
)
from botend.services.simc_apl.readable import _actor_spells, display_symbols
from botend.services.simc_player_config import build_player_config_detail
from botend.services.simc_reference_display import equipment_display
from botend.services.simc_reference_rankings import apply_ranking_role
from botend.services.simc_skill_snapshot_storage import SkillSnapshotActorStorage

BUILD = '12.2.0.71371'
REVISION = 'a' * 40


class PtrReferenceDisplayTests(TestCase):
    def test_equipment_batch_preserves_chinese_and_enhancements(self):
        WowItemSnapshot.objects.create(item_id=201, name_zh='已有中文头盔')
        raw = 'warrior="战士"\nspec=fury\nhead=,id=201,ilevel=380,gem_id=202,enchant_id=301'
        items = [
            dict(id=201, display_name='Helmet', icon='inv_helmet_03', stat_lines=['+404 急速'],
                 sources=['团队副本 · 测试'], effects=['装备：提高急速'], tooltip='完整说明'),
            dict(id=202, display_name='宝石', icon='inv_misc_gem_ruby_01'),
            dict(id=203, display_name='附魔', icon='inv_enchant_shardbrilliantsmall'),
        ]
        with patch('botend.services.simc_player_config.load_enchantment_catalog',
                   return_value={301: dict(item_id=203, name_zh='精准附魔')}) as enchants, patch(
                'botend.services.simc_player_config.load_item_tooltip_metadata', return_value=items) as load:
            detail = build_player_config_detail('manual_equipment', 'warrior_fury', raw, use_ptr=True)
        enchants.assert_called_once_with({301}, data_branch='ptr')
        self.assertEqual(load.call_count, 1)
        self.assertEqual(load.call_args.kwargs, {'aggregate_branch': 'ptr'})
        self.assertTrue(all(req['is_ptr'] for req in load.call_args.args[0]))
        row, = equipment_display(detail)
        self.assertEqual(row['display_name'], '已有中文头盔')
        self.assertTrue(row['display_icon'])
        self.assertEqual(row['stat_badges'], ['急速 +404'])
        self.assertEqual(row['source_label'], '团队副本 · 测试')
        self.assertEqual(row['effect_summary'], '装备：提高急速')
        self.assertEqual(row['tooltip_text'], '完整说明')
        self.assertEqual(row['enchant']['display_name'], '精准附魔')
        self.assertEqual(row['gems'][0]['display_name'], '宝石')
        self.assertEqual(equipment_display({'equipment': [
            {'tooltip': '属性组成：暴击 / 急速'}]})[0]['stat_badges'], ['暴击 / 急速'])

    @patch.object(SkillSnapshotActorStorage, 'PART_CHARACTERS', 100)
    def test_scoped_actor_official_names_icons_and_drift(self):
        _actor_spells.cache_clear()
        self.addCleanup(_actor_spells.cache_clear)
        snapshot = SimcSkillDamageSnapshot.objects.create(
            data_branch='ptr', status='succeeded', simc_revision=REVISION, game_build=BUILD)
        SkillSnapshotActorStorage.create_actor(snapshot=snapshot, ordinal=0, class_name='monk',
            specialization='windwalker', actor_payload={'actions': [
                {'token': 'tiger_palm', 'spell_id': 100780},
                {'name': 'ambiguous', 'spell_id': 3}, {'action_name': 'ambiguous', 'spell_id': 4}]})
        snapshot.actor_rows.create(ordinal=1, class_name='monk', specialization='brewmaster',
                                   actor_payload={'actions': [{'name': 'tiger_palm', 'spell_id': 5}]})
        version = WowTalentVersion.objects.create(key='ptr-71330', branch='ptr', is_active=True)
        for token, kind, sid in [('tiger_palm', 'action', None), ('tiger_palm', 'buff', None),
                                 ('ambiguous', 'cooldown', None), ('renewal', 'talent', None),
                                 ('other', 'action', 33), ('extra', 'action', 34)]:
            SimcAplSymbolScope.objects.create(
                class_name='monk', spec='windwalker', spell_id=sid, trait_id=555 if kind == 'talent' else None,
                symbol=SimcAplSymbol.objects.create(token=token, symbol_kind=kind))
        WowTalentNodeMetadata.objects.create(talent_version=version, class_name='Monk', spec_name='Windwalker',
            talent_id=123, node_id=567, spell_id=33, name='Renewal', name_zh='复苏', description_zh='天赋说明',
            icon='spell_frost_frostbolt02', db2_subtree_id=65)
        for branch, sid, icon in [('wow', 100780, 'ability_monk_tigerpalm'), ('wow', 33, 'inv_helmet_03'),
                                  ('wow_ptr', 34, 'spell_nature_lightning'), ('wow', 34, 'inv_helmet_03')]:
            WowSpellSnapshot.objects.create(branch=branch, locale='zhCN', spell_id=sid, icon=icon,
                snapshot_build='12.2.0.71330', name_zh='异版名字', description='异版数值')
        with TemporaryDirectory() as temp:
            path = Path(temp, 'index.sqlite3')
            db = sqlite3.connect(path)
            db.execute('create table source(branch,build,locale,sha256,rows)')
            db.execute("insert into source values('ptr',?,'zhCN',?,1)", (BUILD, REVISION.ljust(64, '0')))
            db.execute('create table name(id,zh,description,aura)')
            db.execute("insert into name values(100780,'猛虎掌','同版说明','')")
            db.commit()
            db.close()
            def render(revision):
                return display_symbols('monk', 'windwalker', version, branch='ptr',
                                       game_build=BUILD, simc_revision=revision)
            with patch('botend.services.wow_spell_display._ptr_spell_name_index', return_value=path):
                rows = render(REVISION)
                with CaptureQueriesContext(connection) as queries:
                    self.assertEqual(render(REVISION), rows)
                self.assertFalse(any('actor_payload' in q['sql'] for q in queries))
                self.assertLessEqual(sum('FROM "wow_spell_snapshot"' in q['sql'] for q in queries), 3)
                self.assertIsNone(render('b' * 40)['action', 'tiger_palm']['spell_id'])
        palm = rows['action', 'tiger_palm']
        self.assertEqual((palm['spell_id'], palm['name'], palm['description']), (100780, '猛虎掌', '同版说明'))
        self.assertIn('ability_monk_tigerpalm', palm['icon'])
        self.assertNotIn('异版', str(rows))
        self.assertIn('spell_frost_frostbolt02', rows['action', 'other']['icon'])
        self.assertIn('spell_nature_lightning', rows['action', 'extra']['icon'])
        self.assertIsNone(rows['buff', 'tiger_palm']['spell_id'])
        self.assertIsNone(rows['cooldown', 'ambiguous']['spell_id'])
        self.assertEqual(rows['talent', 'renewal']['hero_tree_ids'], [65])
        self.assertEqual(rows['talent', 'renewal']['name'], '复苏')

    def test_compiled_tooltips_and_identity_free_talent_hint(self):
        from botend.services.simc_apl.readable import _ptr_icon
        from botend.services.wow_item_display import _ptr_display_item_icon
        version = WowTalentVersion.objects.create(key='ptr-71371', branch='ptr', is_active=True)
        for kind in ('action', 'buff'):
            for token, sid in [('tiger_palm', 100780), ('zenith_stomp', None), ('ambiguous', None)]:
                SimcAplSymbolScope.objects.create(class_name='monk', spec='windwalker', spell_id=sid,
                    symbol=SimcAplSymbol.objects.create(symbol_kind=kind, token=token))
        for idx, name in enumerate(('Zenith Stomp', 'Ambiguous', 'Ambiguous'), 1):
            WowTalentNodeMetadata.objects.create(talent_version=version, class_name='Monk', spec_name='Windwalker',
                talent_id=idx, node_id=idx, spell_id=1272694, name=name, name_zh='乾元镇踏',
                icon='inv_helmet_03', description_zh='天赋文本')
        WowSpellSnapshot.objects.create(branch='wow', locale='zhCN', spell_id=100780,
            display_data={'default': {'icon': '1376743.webp', 'description': '正式服说明'}})
        icon = 'https://oss.wowdaily.cn/wow_icons_oss/small/inv_helmet_03.jpg'
        receipts = {'https://assets-ng.maxroll.gg/wow/icons/1376743.webp': icon,
                    'https://wow.zamimg.com/images/wow/icons/medium/8268563.jpg': icon}
        with TemporaryDirectory() as temp, patch('botend.services.site_image_assets.exact_receipt_url',
                side_effect=lambda url: receipts.get(url, '')):
            self.assertFalse(_ptr_icon('9999999999.webp'))
            gear = {'icon_url': ''}
            _ptr_display_item_icon(gear, {'source': 'wago-ptr-db2', 'icon': 8268563})
            self.assertEqual(gear['icon_url'], icon)
            self.assertEqual(_ptr_icon('8268563.webp'), icon)
            unknown = {'icon_url': ''}
            _ptr_display_item_icon(unknown, {'source': 'other', 'icon': '8268563'})
            self.assertFalse(unknown['icon_url'])
            path = Path(temp, 'index.sqlite3')
            with sqlite3.connect(path) as db:
                db.execute('create table source(branch,build,locale,sha256,rows)')
                db.execute("insert into source values('ptr',?,'zhCN',?,1)", (BUILD, 'a' * 64))
                db.execute('create table name(id,zh,description,aura)')
                db.execute("insert into name values(100780,'猛虎掌','旧说明','')")
            db.close()
            with sqlite3.connect(path.with_suffix('.tooltips.sqlite3')) as db:
                db.execute('create table source(version,branch,build,locale,hashes)')
                db.execute("insert into source values(2,'ptr',?,'zhCN',?)", (BUILD, '{"Spell":"' + 'a'*64 + '"}'))
                db.execute('create table tooltip(id,description,aura)')
                db.execute("insert into tooltip values(100780,'通用说明','光环说明')")
                db.execute('create table specialization_tooltip(id,spec_id,description)')
                db.execute("insert into specialization_tooltip values(100780,269,'踏风说明')")
            db.close()
            with patch('botend.services.wow_spell_display._ptr_spell_name_index', return_value=path):
                rows = display_symbols('monk', 'windwalker', version, branch='ptr', game_build=BUILD)
        self.assertEqual(rows['action', 'tiger_palm']['description'], '踏风说明')
        self.assertEqual(rows['buff', 'tiger_palm']['description'], '光环说明')
        self.assertEqual(rows['action', 'tiger_palm']['icon'], icon)
        for kind in ('buff', 'action'):
            row = rows[kind, 'zenith_stomp']
            self.assertEqual(row['name'], '乾元镇踏')
            self.assertTrue(row['icon'])
            self.assertIsNone(row['spell_id'])
            self.assertIn('关联天赋「乾元镇踏」：天赋文本', row['description'])
            self.assertNotIn('关联天赋', rows[kind, 'ambiguous']['description'])
        self.assertNotIn('正式服说明', str(rows))

    def test_rank_labels_only_shorten_the_table(self):
        from botend.services.simc_reference_rankings import _row_labels
        labels = _row_labels('恶魔猎手 · 噬灭', '歼灭者', '噬灭恶魔猎手 · MID2',
                             '[Icy Veins] 歼灭者 · 噬灭 单体目标', '噬灭恶魔猎手 · 默认')
        self.assertEqual(labels, dict(profile='MID2', talent='Icy Veins · 单体', apl='默认'))
        self.assertEqual(_row_labels('武僧 · 踏风', '天神御师', 'PTR 踏风武僧',
                                     '天神御师 · PTR 单体 2', 'PTR 踏风武僧 · 标准'),
                         dict(profile='标准', talent='单体 2', apl='标准'))

        for usage in ('单体', '通用', '多目标'):
            label = f'方案 2 · {usage}'
            self.assertEqual(_row_labels('战士 · 武器', '屠戮者', '装备', '屠戮者 · ' + label,
                                         '自选 · 8目标')['talent'], label)

        def labels(title, targets):
            return _row_labels('战士 · 武器', '屠戮者', '装备', '屠戮者 · ' + title,
                               '武器战士 · 标准', system_targets=targets)
        for usage, targets in [('单体', 1), ('八目标', 8)]:
            title = '站内模拟择优 · ' + usage
            self.assertEqual(labels(title, targets), dict(profile='装备', talent='站内择优', apl='标准'))
            for other in (None, 9 - targets):
                self.assertEqual(labels(title, other)['talent'], title)
        for title in ('WCL 大秘境 · 站内择优 · 八目标', '站内模拟择优 · 通用', '站内模拟择优 · 八目标 2'):
            self.assertEqual(labels(title, 8)['talent'], title)

    def test_role_meter_and_medals(self):
        def display(scores):
            board = dict(entries=[dict(role='dps', rank=i, dps=v) for i, v in enumerate(scores, 1)]
                         + [dict(role='tank', dps=2000)])
            return apply_ranking_role(board, 'dps', '/')
        board = display([200, 175, 100])
        html = BeautifulSoup(render_to_string('shared/simc_reference_leaderboard.html', board), 'html.parser')
        self.assertEqual([i['style'] for i in html.select('.rank-meter i')],
                         ['width:100.0%', 'width:87.5%', 'width:50.0%'])
        self.assertNotIn('榜首的', html.get_text())
        self.assertNotIn('查看配置', html.get_text())
        self.assertEqual(len(html.select('a.simc-config-link')), 3)
        for rank in range(1, 4):
            self.assertIsNotNone(html.select_one(f'.rank-medal-{rank}'))
        self.assertTrue(display([])['empty_ranking'])
        self.assertEqual(display([0])['entries'][0]['relative_dps'], '0.0')

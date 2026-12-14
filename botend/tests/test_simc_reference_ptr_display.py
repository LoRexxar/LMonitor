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

    def test_role_meter_and_medals(self):
        def display(scores):
            board = dict(entries=[dict(role='dps', rank=i, dps=v) for i, v in enumerate(scores, 1)]
                         + [dict(role='tank', dps=2000)])
            return apply_ranking_role(board, 'dps', '/')
        board = display([200, 175, 100])
        html = BeautifulSoup(render_to_string('shared/simc_reference_leaderboard.html', board), 'html.parser')
        self.assertEqual([i['style'] for i in html.select('.rank-meter i')],
                         ['width:100.0%', 'width:87.5%', 'width:50.0%'])
        for rank in range(1, 4):
            self.assertIsNotNone(html.select_one(f'.rank-medal-{rank}'))
        self.assertTrue(display([])['empty_ranking'])
        self.assertEqual(display([0])['entries'][0]['relative_dps'], '0.0')

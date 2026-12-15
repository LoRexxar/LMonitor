"""Real ORM regressions for runtime TraitNode -> DB2 Entry display identity.

Pillar/Breath identifiers are captured production relationships; choice and
collision rows are deliberately synthetic adversarial fixtures, not game data.
"""
from unittest.mock import patch

from django.test import TestCase

from botend.models import (
    SimcAplSymbol, SimcAplSymbolScope, WowSpellSnapshot,
    WowTalentNodeMetadata, WowTalentVersion,
)
from botend.services.simc_apl.readable import display_symbols
from botend.services.wow_spell_display import context_key


class AplTalentIdentityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.version = WowTalentVersion.objects.create(
            key='apl-identity-retail', branch='retail', is_active=True,
        )
        cls.ptr = WowTalentVersion.objects.create(
            key='apl-identity-ptr', branch='ptr', is_active=True,
        )

    def scope(self, token, trait_id, spell_id=None, *, class_name='deathknight', spec='frost'):
        symbol = SimcAplSymbol.objects.create(token=token, symbol_kind='talent')
        return SimcAplSymbolScope.objects.create(
            symbol=symbol, class_name=class_name, spec=spec,
            trait_id=trait_id, spell_id=spell_id,
            source='simc_manifest', identity_source='runtime_expression_resolver',
        )

    def node(self, trait_id, entry_id, spell_id, **overrides):
        values = dict(
            talent_version=self.version, class_name='DeathKnight', spec_name='Frost',
            talent_id=trait_id, node_id=entry_id, spell_id=spell_id,
            display_spell_id=spell_id, name_zh='权威天赋', icon='ability_deathknight_pillaroffrost',
            description_zh='节点原始说明。', source='db2_backfill',
        )
        values.update(overrides)
        return WowTalentNodeMetadata.objects.create(**values)

    def snapshot(self, spell_id, *, branch='wow', **overrides):
        values = dict(
            branch=branch, locale='zhCN', spell_id=spell_id, name_zh='中央技能',
            description='中央说明。', icon='spell_frost_frostbolt02',
        )
        values.update(overrides)
        return WowSpellSnapshot.objects.create(**values)

    def display(self, token, *, version=None, class_name='deathknight', spec='frost'):
        # Even failure paths may not invoke a network/producer during rendering.
        with patch('requests.sessions.Session.request', side_effect=AssertionError('read-only rendering')):
            rows = display_symbols(class_name, spec, version or self.version)
        return rows[('talent', token)]

    def test_fury_typed_action_and_published_icon_batch(self):
        for kind, token, sid in [('action', 'avatar', None), ('buff', 'avatar', 900001),
                                 ('action', 'pummel', 6552), ('action', 'unused', 777)]:
            SimcAplSymbolScope.objects.create(class_name='warrior', spec='fury', spell_id=sid,
                symbol=SimcAplSymbol.objects.create(symbol_kind=kind, token=token))
        self.snapshot(107574, icon='', snapshot_build='12.1.5.70575', description='旧版正文',
                      display_data={'default': {'description_zh': '天神下凡技能。'}})
        self.snapshot(900001, aura_description='独立光环。')
        self.snapshot(6552, icon='inv_misc_questionmark')
        with patch('botend.services.combat_replay_activity.spell_icons',
                   return_value={6552: '/拳击', 107574: '/天神下凡'}) as icons:
            rows = display_symbols('warrior', 'fury', self.version,
                                   game_build='12.1.7.71423', simc_revision='ad4ae62e518c48fa2f7306c58f968a4d9bbb2eec',
                                   source='actions=avatar,if=buff.avatar.up\nactions+=/pummel')
        icons.assert_called_once_with({6552, 107574})
        self.assertEqual(rows['action', 'avatar']['description'], '天神下凡技能。')
        self.assertEqual(rows['buff', 'avatar']['description'], '独立光环。')
        self.assertEqual(rows['action', 'pummel']['icon'], '/拳击')
        self.assertNotIn(('action', 'unused'), rows)

    def test_retail_snapshot_action_does_not_borrow_other_build_or_aura(self):
        from botend.models import SimcSkillDamageSnapshot
        snapshot = SimcSkillDamageSnapshot.objects.create(
            data_branch='retail', status='succeeded', game_build='12.1.7.71423')
        snapshot.actor_rows.create(ordinal=0, class_name='warrior', specialization='fury',
            actor_payload={'actions': [{'token': 'hit', 'spell_id': 4321}]})
        for kind in ('action', 'buff', 'cooldown'):
            SimcAplSymbolScope.objects.create(class_name='warrior', spec='fury',
                symbol=SimcAplSymbol.objects.create(symbol_kind=kind, token='hit'))
        self.snapshot(4321, snapshot_build='12.1.5.70575', description='旧版说明')
        rows = display_symbols('warrior', 'fury', self.version, game_build='12.1.7.71423')
        self.assertEqual(rows['action', 'hit']['spell_id'], 4321)
        self.assertNotIn('旧版说明', rows['action', 'hit']['description'])
        for kind in ('buff', 'cooldown'):
            self.assertIsNone(rows[kind, 'hit']['spell_id'])

    def test_missing_talent_uses_only_unique_current_entry_and_effects_keep_linked_action(self):
        self.node(94816, 117413, 436707, class_name='Warrior', spec_name='Fury',
                  name='Crashing Thunder', db2_subtree_id=61, tree_type='hero')
        self.snapshot(436707)
        self.snapshot(6552, description='打断施法。')
        for kind in ('action', 'cooldown'):
            SimcAplSymbolScope.objects.create(class_name='warrior', spec='fury',
                spell_id=6552 if kind == 'action' else None,
                symbol=SimcAplSymbol.objects.create(symbol_kind=kind, token='pummel'))
        source = 'actions=pummel,if=talent.crashing_thunder&cooldown.pummel.ready&dot.pummel.ticking'
        rows = display_symbols('warrior', 'fury', self.version, source=source)
        self.assertEqual(rows['talent', 'crashing_thunder']['hero_tree_ids'], [61])
        self.assertEqual(rows['talent', 'crashing_thunder']['spell_id'], 436707)
        from botend.services.simc_apl.condition_terms import reference
        for kind in ('cooldown', 'dot'):
            item = reference(kind, 'pummel', rows)[0]['reference']
            self.assertIsNone(item['spell_id'])
            self.assertEqual(item['related_spell_id'], 6552)
            self.assertEqual(item['icon'], rows['action', 'pummel']['icon'])
            self.assertIn('关联技能', item['description'])
        self.node(94817, 117414, 436708, class_name='Warrior', spec_name='Fury',
                  name='Crashing Thunder', tree_type='hero')
        self.assertNotIn(('talent', 'crashing_thunder'), display_symbols(
            'warrior', 'fury', self.version, source=source))

    def test_module_ids_are_kind_spec_and_build_scoped(self):
        from botend.services.simc_apl.display_identity import module_spell_id
        def lookup(kind, spec='monk_windwalker', build='12.1.7.71423', revision='ad4ae62e518c48fa2f7306c58f968a4d9bbb2eec'):
            return module_spell_id(spec, (kind, 'zenith_stomp'), 'retail', build, revision)
        self.assertEqual(lookup('action'), 1272696)
        self.assertEqual(lookup('buff'), 1291484)
        self.assertIsNone(lookup('action', spec='monk_brewmaster'))
        self.assertIsNone(lookup('action', build='12.1.5.70575'))
        self.assertIsNone(lookup('action', revision='b' * 40))
        args = ('druid_restoration', ('action', 'rake'), 'retail', '12.1.7.71423', '')
        self.assertIsNone(module_spell_id(*args))
        self.assertEqual(module_spell_id(*args, runtime_action=True), 1822)

    def test_legacy_build_and_variable_action_context(self):
        revision = '30c4b061f2103132a34952d80c963303b82bf368'
        for kind, token in [('action', 'celestial_brew'), ('cooldown', 'celestial_brew'), ('action', 'invoke_niuzao')]:
            SimcAplSymbolScope.objects.create(class_name='monk', spec='brewmaster',
                symbol=SimcAplSymbol.objects.create(symbol_kind=kind, token=token))
        self.snapshot(322507, name_zh='天神酒', snapshot_build='12.1.5.70575')
        self.snapshot(132578, snapshot_build='12.1.5.70575')
        rows = display_symbols('monk', 'brewmaster', self.version, game_build='12.1.5.70575', simc_revision=revision)
        self.assertEqual(rows['action', 'invoke_niuzao']['spell_id'], 132578)
        for kind in ('action', 'cooldown'):
            item = rows[kind, 'celestial_brew']
            self.assertIsNone(item['spell_id'])
            self.assertEqual(item['related_spell_id'], 322507)
            self.assertIn('天神灌注', item['description'])
            self.assertTrue(item['icon'])
        other = display_symbols('monk', 'brewmaster', self.version, game_build='12.1.5.70575', simc_revision='0' * 40)
        self.assertIsNone(other['action', 'invoke_niuzao']['spell_id'])
        self.assertNotIn('related_spell_id', other['action', 'celestial_brew'])

    def test_tiered_talent_requires_module_spell_and_current_entry(self):
        version = dict(game_build='12.1.5.70575', simc_revision='30c4b061f2103132a34952d80c963303b82bf368')
        for number, sid in enumerate((1269313, 1269312, 1269311)):
            self.node(110411, 136999 + number, sid, class_name='Warrior', spec_name='Protection',
                      name='Phalanx', tree_type='spec')
        rows = display_symbols('warrior', 'protection', self.version, **version,
                               source='actions=shield_slam,if=talent.phalanx_1&talent.phalanx_3&talent.phalanx_4')
        self.assertEqual(rows['talent', 'phalanx_1']['spell_id'], 1269311)
        self.assertEqual(rows['talent', 'phalanx_3']['spell_id'], 1269313)
        self.assertNotIn(('talent', 'phalanx_4'), rows)

    def test_verified_proc_icon_and_mechanism_do_not_replace_official_text(self):
        args = dict(game_build='12.1.5.70575', simc_revision='30c4b061f2103132a34952d80c963303b82bf368')
        self.snapshot(451199, icon='', snapshot_build=args['game_build'], aura_description='智力提高。')
        with patch('botend.services.combat_replay_activity.spell_icons', return_value={}):
            rows = display_symbols('evoker', 'devastation', self.version,
                                   source='actions=quell,if=buff.spymasters_report.up', **args)
        self.assertIn('inv_11_0_raid_spymastersweb_purple', rows['buff', 'spymasters_report']['icon'])
        self.assertEqual(rows['buff', 'spymasters_report']['description'], '智力提高。')
        source = 'actions=pyroblast,if=buff.hyperthermia_damage.up'
        rows = display_symbols('mage', 'fire', self.version, source=source, **args)
        self.assertIn('模拟机制', rows['buff', 'hyperthermia_damage']['description'])
        self.snapshot(1242220, snapshot_build=args['game_build'], aura_description='正式光环说明。')
        rows = display_symbols('mage', 'fire', self.version, source=source, **args)
        self.assertEqual(rows['buff', 'hyperthermia_damage']['description'], '正式光环说明。')

    def test_local_apl_icons_only_after_published_lookup_misses(self):
        from base64 import b64decode
        from hashlib import sha256
        from botend.services.simc_apl.readable import _local_icon
        from botend.services.site_image_assets import published_image_url

        for sid, digest in (
            (1272298, '3856897d7a892599d137a2e0834b579b68b0e9ed5960a2c7e813aec62f0bf845'),
            (454693, 'bd39ca7ece2de0f9e0359b377bdb7ccb537f5c2a411297a1a6fd6dd88a251216'),
            (224125, '418762fd592afc5eb07973d2fe3b12cb665e24289ab6550271dedc7dfbe868b0'),
        ):
            url = published_image_url(_local_icon(sid))
            self.assertTrue(url.startswith('data:image/webp;base64,'))
            self.assertEqual(sha256(b64decode(url.split(',')[1])).hexdigest(), digest)
        args = dict(game_build='12.1.5.70575', simc_revision='30c4b061f2103132a34952d80c963303b82bf368',
                    source='actions=avenging_wrath,if=buff.light_blessed_shield.up')
        with patch('botend.services.combat_replay_activity.spell_icons', return_value={}):
            rows = display_symbols('paladin', 'protection', self.version, **args)
        self.assertEqual(rows['buff', 'light_blessed_shield']['icon'], _local_icon(1272298))
        with patch('botend.services.combat_replay_activity.spell_icons', return_value={1272298: '/已发布'}):
            rows = display_symbols('paladin', 'protection', self.version, **args)
        self.assertEqual(rows['buff', 'light_blessed_shield']['icon'], '/已发布')

    def test_module_consumer_rejects_wrong_aura_branch_only(self):
        from botend.services.simc_apl.display_identity import module_aura_note, projected_description
        old = ('retail', '12.1.5.70575', '30c4b061f2103132a34952d80c963303b82bf368')
        ptr = ('ptr', '12.2.0.71371', 'ad4ae62e518c48fa2f7306c58f968a4d9bbb2eec')
        hunter = ('hunter_survival', ('buff', 'tip_of_the_spear_boomstick'), 471536, *old)
        arms = ('warrior_arms', ('buff', 'celeritous_conclusion_crit'), 1270846, *ptr)
        self.assertIn('爆裂火铳', module_aura_note(*hunter, '下一次爆炸射击')[1])
        self.assertIn('致死打击', module_aura_note(*arms, '下一次盾牌猛击')[1])
        self.assertIsNone(module_aura_note(*arms, '下一次致死打击'))
        spec = 'shaman_enhancement'
        raw = '持续15并施放毁灭之风，攻击距离为433码。'
        self.assertEqual(projected_description(raw, spec, ('action', 'ascendance'), 114051, *old),
                         '持续15秒并施放毁灭之风，攻击距离为30码。')
        self.assertEqual(projected_description(raw, spec, ('action', 'ascendance'), 114051, *ptr), raw)
        active = 'Charges your off-hand weapon with lava. Damage is increased if imbued with Flametongue Weapon.'
        self.assertIn('火舌武器', projected_description(active, spec, ('action', 'lava_lash'), 60103, *ptr))
        self.assertEqual(projected_description(active, spec, ('buff', 'lava_lash'), 60103, *ptr), active)

    def test_missing_units_leave_actual_values_and_spell_names_intact(self):
        from botend.services.simc_apl.readable import _tooltip_text
        self.assertEqual(_tooltip_text('智力提高点。每2秒遭受点伤害。造成最多点冰霜伤害。'),
                         '智力提高。每2秒遭受伤害。造成冰霜伤害（上限数值未展开）。')
        self.assertEqual(_tooltip_text('消耗点能量，恢复点生命值。'), '消耗一定量的能量，恢复一定量的生命值。')
        text = '提高15点，造成最多433点伤害。消耗1个连击点，触发点燃。'
        self.assertEqual(_tooltip_text(text), text)

    def assert_unresolved(self, item, token):
        self.assertIsNone(item['spell_id'])
        self.assertEqual(item['name'], token)
        self.assertEqual(item['icon'], '')
        self.assertEqual(item['description'], '当前资料尚未提供说明。')
        self.assertEqual(item['hero_tree_ids'], [])

    def test_traitnode_not_entry_restores_chinese_icon_and_entry_context(self):
        self.scope('pillar_of_frost', 101929, 51271)
        self.node(101929, 125874, 51271)
        self.snapshot(51271, display_data={
            'default': {'name_zh': '公共技能', 'description_zh': '公共说明', 'icon': 'inv_misc_questionmark'},
            'contexts': {
                context_key('DeathKnight', 'Frost', 125874): {
                    'name_zh': '冰霜之柱', 'description_zh': '真正 Entry 的冰霜之柱说明。',
                    'icon': 'ability_deathknight_pillaroffrost',
                },
                context_key('DeathKnight', 'Frost', 101929): {
                    'name_zh': '错误同号节点', 'description_zh': '不能用 TraitNode 当 Entry。',
                },
            },
        })
        item = self.display('pillar_of_frost')
        self.assertEqual(item['spell_id'], 51271)
        self.assertEqual(item['name'], '冰霜之柱')
        self.assertEqual(item['description'], '真正 Entry 的冰霜之柱说明。')
        self.assertIn('ability_deathknight_pillaroffrost', item['icon'])

    def test_same_number_entry_collision_is_not_a_traitnode_relation(self):
        self.scope('breath_of_sindragosa', 76093, 1249658)
        self.node(999999, 76093, 1249658, name_zh='同号 Entry 陷阱')
        self.snapshot(1249658, name_zh='不能直接按 runtime 法术绕过节点关系')
        self.assert_unresolved(self.display('breath_of_sindragosa'), 'breath_of_sindragosa')

    def test_real_breath_node_wins_over_colliding_entry(self):
        self.scope('breath_of_sindragosa', 76093, 1249658)
        self.node(76093, 96222, 1249658, name_zh='冰龙吐息', description_zh='正确节点说明。')
        self.node(999999, 76093, 999001, name_zh='错误节点')
        item = self.display('breath_of_sindragosa')
        self.assertEqual(item['spell_id'], 1249658)
        self.assertEqual(item['name'], '冰龙吐息')
        self.assertEqual(item['description'], '正确节点说明。')

    def test_choice_runtime_spell_disambiguates_regardless_of_row_order(self):
        for index, selected_first in enumerate((True, False)):
            with self.subTest(selected_first=selected_first):
                token, trait = f'choice_{index}', 900000 + index
                self.scope(token, trait, 51271)
                entries = [(910000 + index * 2, 51271, '已验证选项'),
                           (910001 + index * 2, 1249658, '另一选项')]
                for entry, sid, name in entries if selected_first else reversed(entries):
                    self.node(trait, entry, sid, name_zh=name)
                item = self.display(token)
                self.assertEqual(item['spell_id'], 51271)
                self.assertEqual(item['name'], '已验证选项')

    def test_choice_without_spell_id_keeps_conflicting_entries_unresolved(self):
        self.scope('ambiguous_choice', 900010)
        self.node(900010, 910010, 51271)
        self.node(900010, 910011, 1249658)
        self.assert_unresolved(self.display('ambiguous_choice'), 'ambiguous_choice')

    def test_choice_shared_spell_does_not_choose_arbitrary_entry_override(self):
        for index, runtime_sid in enumerate((None, 51271)):
            with self.subTest(runtime_sid=runtime_sid):
                token, trait = f'shared_spell_{index}', 900020 + index
                self.scope(token, trait, runtime_sid)
                self.node(trait, 910020 + index * 2, 51271, description_zh='第一 Entry override')
                self.node(trait, 910021 + index * 2, 51271, description_zh='第二 Entry override')
                self.assert_unresolved(self.display(token), token)

    def test_runtime_spell_must_match_verified_node_relation(self):
        self.scope('mismatched_runtime', 900030, 51271)
        self.node(900030, 910030, 1249658)
        self.assert_unresolved(self.display('mismatched_runtime'), 'mismatched_runtime')

    def test_unique_relation_without_runtime_spell_prefers_explicit_display_spell(self):
        self.scope('unique_relation', 900040)
        self.node(900040, 910040, 999040, display_spell_id=51271)
        self.snapshot(51271, name_zh='显示法术的中文')
        item = self.display('unique_relation')
        self.assertEqual(item['spell_id'], 51271)
        self.assertEqual(item['name'], '显示法术的中文')

    def test_runtime_can_match_node_spell_but_display_uses_display_spell(self):
        self.scope('node_spell_relation', 900050, 999050)
        self.node(900050, 910050, 999050, display_spell_id=51271)
        self.assertEqual(self.display('node_spell_relation')['spell_id'], 51271)

    def test_selected_version_and_canonical_compound_spec_are_isolated(self):
        self.scope('compound_spec', 900060, 51271, class_name='hunter', spec='beast_mastery')
        self.node(900060, 910060, 51271, class_name='Hunter', spec_name='BeastMastery', name_zh='正确专精')
        self.node(900060, 910061, 51271, class_name='Hunter', spec_name='Marksmanship', name_zh='错误专精')
        self.node(900060, 910062, 51271, class_name='Mage', spec_name='Frost', name_zh='错误职业')
        self.node(900060, 910063, 51271, class_name='Hunter', spec_name='BeastMastery',
                  talent_version=self.ptr, name_zh='PTR天赋')
        item = self.display('compound_spec', class_name='hunter', spec='beast_mastery')
        self.assertEqual(item['name'], '正确专精')
        item = self.display('compound_spec', version=self.ptr, class_name='hunter', spec='beast_mastery')
        self.assertEqual(item['name'], 'PTR天赋')

    def test_missing_selected_version_relation_does_not_borrow_other_version(self):
        self.scope('retail_only', 900070, 51271)
        self.node(900070, 910070, 51271)
        self.assert_unresolved(self.display('retail_only', version=self.ptr), 'retail_only')

    def test_effectless_anchor_and_entry_placeholder_never_become_spell_ids(self):
        for index, tree in enumerate(('hero_anchor', 'spec')):
            with self.subTest(tree=tree):
                token, trait, entry = f'placeholder_{index}', 900080 + index, 910080 + index
                self.scope(token, trait, entry)
                self.node(trait, entry, entry, display_spell_id=None, tree_type=tree,
                          description_zh='$@spelldesc51271', db2_subtree_id=60)
                self.snapshot(entry, name_zh='同号法术陷阱', description='错误说明')
                item = self.display(token)
                self.assertIsNone(item['spell_id'])
                self.assertNotIn('同号法术陷阱', item['name'])
                self.assertNotIn('$', item['description'])

    def test_unique_effectless_anchor_keeps_metadata_without_inventing_spell(self):
        self.scope('effectless_anchor', 900085)
        self.node(900085, 910085, 910085, display_spell_id=None,
                  tree_type='hero_anchor', db2_subtree_id=60,
                  name_zh='英雄天赋入口', description_zh='$@spelldesc51271')
        item = self.display('effectless_anchor')
        self.assertIsNone(item['spell_id'])
        self.assertEqual(item['name'], '英雄天赋入口')
        self.assertTrue(item['icon'])
        self.assertEqual(item['hero_tree_ids'], [60])
        self.assertEqual(item['description'], '当前资料尚未提供说明。')

    def test_plain_raw_description_survives_but_templates_never_leak(self):
        for index, (raw_zh, raw_en, expected) in enumerate((
                ('$s1 点伤害', 'Safe raw fallback.', 'Safe raw fallback.'),
                ('$@spelldesc51271', '?s51271[yes][no]', '当前资料尚未提供说明。'),
                ('普通中文说明。', '$s1', '普通中文说明。'))):
            with self.subTest(raw_zh=raw_zh):
                token, trait, entry = f'raw_text_{index}', 900090 + index, 910090 + index
                self.scope(token, trait)
                self.node(trait, entry, 999090 + index, description_zh=raw_zh, description=raw_en)
                item = self.display(token)
                self.assertEqual(item['description'], expected)
                self.assertNotIn('$', item['description'])

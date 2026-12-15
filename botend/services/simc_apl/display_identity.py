"""从已核对的 SimC 职业模块补足未导出的动作和光环身份。"""

# 核对两版职业模块的动作构造、make_buff、触发链及专精法术表。
# 施法和光环分开记录。含替换分支且不能从专精唯一确定的技能不在此列。
_REVISION = 'ad4ae62e518c48fa2f7306c58f968a4d9bbb2eec'
_REVISIONS = {
    ('retail', '12.1.5.70575'): '30c4b061f2103132a34952d80c963303b82bf368',
    ('retail', '12.1.7.71423'): _REVISION,
    ('ptr', '12.2.0.71371'): _REVISION,
}

_ACTIONS = {
    # burning_wound_t 和目标减益都使用 spec.burning_wound_debuff。
    'demonhunter_havoc': {'burning_wound': 391191},
    'demonhunter_vengeance': {'reavers_glaive': 1283344, 'soul_carver': 207407},
    'hunter_marksmanship': {'black_arrow': 466930, 'wailing_arrow': 392060},
    'priest_shadow': {'holy_nova': 132157},
    'rogue_assassination': {'crimson_tempest': 1247227},
    'rogue_outlaw': {'blade_rush': 271877},
    'warrior_arms': {'ravager': 228920, 'champions_spear': 376079, 'demolish': 436358, 'whirlwind': 1680},
    'warrior_protection': {'ravager': 228920, 'champions_spear': 376079, 'shattering_throw': 64382,
                           'devastate': 20243},
    'deathknight_frost': {'mind_freeze': 47528, 'raise_dead': 46585, 'remorseless_winter': 196770},
    'demonhunter_devourer': {'eradicate': 1225826},
    'druid_balance': {'celestial_alignment': 194223, 'force_of_nature': 205636, 'new_moon': 274281,
                      'half_moon': 274282, 'full_moon': 274283, 'wild_mushroom': 88747,
                      'convoke_the_spirits': 391528},
    'druid_feral': {'moonfire_cat': 155625, 'chomp': 1244258, 'primal_wrath': 285381, 'frantic_frenzy': 1243807,
                    'berserk': 106951},
    'druid_guardian': {'moonfire': 8921, 'barkskin': 22812, 'sundering_roar': 1253799, 'rip': 1079,
                       'convoke_the_spirits': 391528, 'berserk': 50334},
    # 恢复专精 105 对应 112967、103278，不能取平衡的同名法术。
    'druid_restoration': {'starfire': 197628, 'starsurge': 197626, 'rake': 1822, 'rip': 1079,
                          'convoke_the_spirits': 391528,
                          'heart_of_the_wild': 1261867, 'sunfire': 93402},
    'evoker_devastation': {'quell': 351338},
    'evoker_augmentation': {'blistering_scales': 360827, 'ebon_might': 395152, 'prescience': 409311,
                            'tip_the_scales': 370553, 'upheaval': 396286, 'time_skip': 404977},
    'hunter_beast_mastery': {'wild_thrash': 1264359, 'black_arrow': 466930, 'wailing_arrow': 392060},
    'mage_frost': {'summon_water_elemental': 31687, 'ice_nova': 157997},
    'mage_arcane': {'evocation': 12051, 'presence_of_mind': 205025},
    'monk_brewmaster': {'invoke_niuzao': 132578, 'empty_the_cellar': 1262765, 'rushing_jade_wind': 116847},
    'monk_windwalker': {'touch_of_karma': 122470, 'strike_of_the_windlord': 392983, 'slicing_winds': 1217413,
                        'zenith_stomp': 1272696},
    # create_action 调用带 options 的主动构造，排除后台触发 454351 和结算伤害 387113。
    'paladin_protection': {'avenging_wrath': 31884, 'rite_of_adjuration': 433583, 'hammer_of_the_righteous': 53595},
    'paladin_retribution': {'rebuke': 96231, 'templars_verdict': 85256, 'crusader_strike': 35395,
                            'avenging_wrath': 31884, 'execution_sentence': 343527},
    'rogue_subtlety': {'coup_de_grace': 441776, 'gloomblade': 200758},
    'shaman_elemental': {'thunderstrike_ward': 462757, 'voltaic_blaze': 470057, 'earth_shock': 8042},
    'warlock_affliction': {'grimoire_of_sacrifice': 108503},
    'warlock_demonology': {'summon_doomguard': 1276672, 'grimoire_fel_ravager': 1276467},
    'warlock_destruction': {'grimoire_of_sacrifice': 108503, 'havoc': 80240, 'cataclysm': 152108},
    'warrior_fury': {'avatar': 107574, 'thunder_clap': 6343},
}

_BUFFS = {
    'mage_fire': {'hyperthermia_damage': 1242220},
    'paladin_protection': {'light_blessed_shield': 1272298},
    'paladin_retribution': {'rise_from_ash': 454693, 'templar_strikes': 406648},
    'shaman_enhancement': {'elemental_blast_mastery': 173184, 'fire_elemental': 188592,
                           'molten_weapon': 224125, 'tempest': 454015},
    # 熊形态 5487 的第 13 个效果将 1261867 替换为 1261872。
    'druid_restoration': {'moonkin_form': 24858, 'call_of_the_elder_druid': 319454, 'heart_of_the_wild': 1261872},
    'warlock_demonology': {'infernal_bolt': 433891},
    'warlock_destruction': {'alythesss_ire': 1244947},
    'deathknight_frost': {'icy_onslaught': 1230273, 'a_feast_of_souls': 440861, 'frostbane': 1229310},
    'deathknight_unholy': {'blighted': 1271199},
    'demonhunter_havoc': {'inertia_trigger': 1215159},
    'demonhunter_vengeance': {'glaive_flurry': 442435, 'rending_strike': 442442,
                              'art_of_the_glaive': 444661, 'warblades_hunger': 442503, 'reavers_glaive': 444764},
    'demonhunter_devourer': {'eradicate': 1239524, 'voidfall_spending': 1256302},
    'druid_balance': {'bloodlust': 2825, 'balance_of_all_things_arcane': 394050,
                      'balance_of_all_things_nature': 394049,
                      'orbit_breaker': 1303480, 'berserking': 26297, 'starweavers_warp': 393942, 'starweavers_weft': 393944,
                      'harmony_of_the_grove': 428735},
    'druid_feral': {'apex_predators_craving': 391882, 'chomp_enabler': 1244393, 'ravage': 441585},
    'druid_guardian': {'galactic_guardian': 213708, 'gorestained_claws': 1301286, 'gory_fur_ironfur': 201671,
                       'gory_fur_maul': 1307881,
                       'feline_potential': 441702, 'feline_potential_counter': 441701, 'sundering_roar': 1253799},
    'evoker_augmentation': {'duplicate': 1259171, 'ebon_might_self': 395296, 'time_convergence_intellect': 431991,
                            'tip_the_scales': 370553, 'ancient_flame': 375583, 'leaping_flames': 370901,
                            'magnified_fate': 1297728},
    'evoker_devastation': {'ancient_flame': 375583, 'charged_blast': 370454, 'unbound_flame': 1292323},
    'hunter_beast_mastery': {'withering_fire': 466991, 'bloody_frenzy': 1265063, 'liquid_luster': 1295132},
    'hunter_survival': {'howl_of_the_pack_leader_wyvern': 471878, 'mongoose_fury': 259388,
                        'tip_of_the_spear_boomstick': 471536, 'wallop': 1252741,
                        'howl_of_the_pack_leader_boar': 472324,
                        'howl_of_the_pack_leader_bear': 472325},
    'mage_arcane': {'lustrous_gleam': 1295147},
    'monk_windwalker': {'zenith_stomp': 1291484},
    'rogue_assassination': {'scent_of_blood': 394080},
    'rogue_outlaw': {'audacity': 386270, 'double_trouble': 1214934, 'triple_threat': 1214935},
    'rogue_subtlety': {'subterfuge': 115192},
    'warrior_arms': {'master_of_warfare': 1269394, 'celeritous_conclusion_crit': 1270846,
                     'master_of_warfare_proc': 1269391, 'martial_prowess': 316440},
    'warrior_protection': {'vengeful_shield': 1300681, 'inner_resilience': 450706, 'brace_for_impact': 386029},
}

_DEBUFFS = {
    'druid_balance': {'atmospheric_exposure': 430589},
    'warlock_demonology': {'doom': 460553},
    'demonhunter_havoc': {'burning_wound': 391191},
    'warrior_protection': {'devastating_focus': 1277983},
    'evoker_augmentation': {'temporal_wound': 409560, 'prescience': 410089},
    'warlock_destruction': {'havoc': 80240},
}


# 职业模块 find_talent_spell 指定的法术。序号是选项次序，不能按入口 ID 排序。
_TALENTS = {
    'rogue_subtlety': {'ancient_arts_3': 1268939},
    'evoker_devastation': {'rising_fury_3': 1271788},
    'warrior_arms': {'master_of_warfare_2': 1269306},
    'warrior_protection': {'phalanx_1': 1269311, 'phalanx_3': 1269313},
}


def ptr_talent_entry(spec, token, build, revision, runtime_id=None):
    # 当前节点同时收录了别的专精的同名入口。逐项验证入口、节点、展示法术。
    if revision == _REVISION and build == '12.2.0.71371':
        return {
            ('demonhunter_vengeance', 'felblade', None): (134271, 108722, 232893),
            ('priest_shadow', 'halo', 120644): (117300, 94697, 1322819),
        }.get((spec, token, runtime_id))


def module_spell_id(spec, key, branch, build, revision, *, runtime_action=False):
    kind, token = key
    # 部分正式服专精没有动作分片，须同时有同构建和该专精的运行时动作绑定。
    expected = _REVISIONS.get((branch, build))
    if not expected or (revision != expected and not (
            expected == _REVISION and not revision and runtime_action and kind == 'action')):
        return None
    # unique_gear 中的装备触发器。触发效果与使用技能有独立 ID。
    if kind == 'buff' and token == 'hex_lords_doom' and spec in (
            'mage_arcane', 'priest_shadow', 'warlock_affliction', 'evoker_augmentation'):
        return 1307470
    if kind == 'buff' and token == 'spymasters_report' and spec in ('evoker_augmentation', 'evoker_devastation'):
        return 451199
    mapping = {'action': _ACTIONS, 'buff': _BUFFS, 'debuff': _DEBUFFS, 'talent': _TALENTS}.get(kind, {})
    return mapping.get(spec, {}).get(token)


# 这些表达式有分支、别名或内部计时器。第三列仅用于关联图标，不代表表达式自身的法术。
_CONTEXT = {
    ('demonhunter_vengeance', 'buff', 'art_of_the_glaive_first'): (
        '战刃绝技第一段', '记录施放战刃后第一段强化攻击的可用状态。', 442290),
    ('demonhunter_vengeance', 'buff', 'art_of_the_glaive_second_rending_strike'): (
        '战刃绝技第二段', '记录第二段强化攻击是否为撕裂打击。', 442290),
    ('druid_guardian', 'action', 'blood_fury'): (
        '血性狂怒', '此 APL 包含兽人种族技能。当前种族技能表没有适用于德鲁伊的血性狂怒。', None),
    ('druid_restoration', 'cooldown', 'healing'): (
        '治疗间隔', '恢复专精用此计时器判断下一次治疗前是否有时间切换猎豹形态。', None),
    ('monk_windwalker', 'cooldown', 'whirling_dragon'): (
        '爆发条件计时', '此处用 whirling_dragon 判断爆发时机。它与升龙霸的 whirling_dragon_punch 计时名称不同，未确认共用冷却。', None),
    ('deathknight_blood', 'action', 'any_dnd'): (
        '枯萎凋零或亵渎', '选中亵渎时施放亵渎，否则施放枯萎凋零。', 43265),
    ('mage_frost', 'action', 'any_blink'): (
        '闪现术或闪光术', '选中闪光术时施放闪光术，否则施放闪现术。', 1953),
    ('druid_balance', 'cooldown', 'ca_inc'): (
        '超凡之盟或化身', '选择化身时检查化身的冷却，否则检查超凡之盟。', 194223),
    ('druid_balance', 'buff', 'eclipse'): (
        '日月之蚀', '月蚀生效时读取月蚀状态，否则读取日蚀状态。', None),
    ('druid_feral', 'buff', 'potion'): (
        '药水效果', '检查本次模拟所选药水的增益状态。', None),
    ('demonhunter_devourer', 'buff', 'vengeful_retreat_movement'): (
        '复仇回避位移', '记录复仇回避造成的位移是否仍在进行。', None),
    ('priest_shadow', 'buff', 'twist_of_fate_can_trigger_on_ally_heal'): (
        '命运多舛触发条件', '模拟器用此状态标记治疗盟友能否触发命运多舛。', None),
    ('warlock_demonology', 'buff', 'wild_imps'): (
        '野生小鬼数量', '模拟器以层数记录当前的野生小鬼数量。', None),
    ('evoker_augmentation', 'cooldown', 'allied_virtual_cd_time'): (
        '盟友模拟冷却', '用于安排亘古吐息与盟友爆发对齐的虚拟冷却。', None),
    ('evoker_augmentation', 'cooldown', 'item_cd_1141'): (
        '饰品共享冷却', '检查属于物品冷却组 1141 的饰品是否仍在共享冷却中。', None),
}


def module_context(spec, key, branch, build, revision):
    if not revision or revision != _REVISIONS.get((branch, build)):
        return None
    kind, token = key
    if kind in ('action', 'cooldown'):
        if spec == 'monk_brewmaster' and token == 'celestial_brew':
            return '天神酒', '选择天神灌注时改用天神灌注及其冷却，否则使用天神酒。', 322507
        if spec == 'evoker_augmentation' and token == 'breath_of_eons':
            return '亘古吐息', '选择战术机动时使用可操控方向的亘古吐息，否则使用基础版本。', 403631
    if key == ('cooldown', 'bs_inc') and spec in ('druid_feral', 'druid_guardian'):
        return '狂暴或化身', '选择化身时检查化身的冷却，否则检查狂暴。', _ACTIONS[spec]['berserk']
    if key == ('cooldown', 'invoke_power_infusion_0') and spec in ('monk_windwalker', 'warlock_destruction'):
        return '外部能量灌注', '模拟器检查第一个外部能量灌注来源的可用时间。', 10060
    return _CONTEXT.get((spec, kind, token))


# 中央提示缺失或明确选错分支时，使用已核对的职业模块触发与消费规则。
_AURA_NOTES = {
    471536: ('利矛之刃（爆裂火铳）', '爆裂火铳消耗一层利矛之刃时获得此增伤效果，射击结束后清除。'),
    1242220: ('过热高温增伤', '过热高温期间施放炎爆术或烈焰风暴可叠加伤害加成，过热高温结束时清除。'),
    1272298: ('正义盾击套装增益', '防护圣骑士装备对应四件套时，正义盾击触发此增益，受其强化的技能会消耗它。'),
    1270846: ('凌厉终结爆击加成', '选择凌厉终结后，崩摧会触发此爆击加成，致死打击会消耗它。'),
    1244393: ('啃噬可用', '此效果生效期间可以使用啃噬，仍需满足技能本身的施放条件。'),
    2825: ('嗜血', '嗜血生效期间提高急速。'),
}


def module_aura_note(spec, key, sid, branch, build, revision, description=''):
    if description and not (
            (sid == 471536 and build == '12.1.5.70575' and '爆炸射击' in description)
            or (sid == 1270846 and branch == 'ptr' and '盾牌猛击' in description)):
        return None
    if key[0] == 'buff' and sid in _AURA_NOTES and module_spell_id(spec, key, branch, build, revision) == sid:
        return _AURA_NOTES[sid]


# 仅修正已核对版本和技能的错误投影。冷却提示沿用对应主动技能，光环独立取值。
def projected_description(text, spec, key, sid, branch, build, revision):
    if not revision or revision != _REVISIONS.get((branch, build)):
        return text
    kind, token = key
    if branch == 'ptr':
        if spec == 'shaman_enhancement' and kind in ('action', 'cooldown', 'talent'):
            # 71371 专精提示的英文正文。未展开的攻击距离和触发几率不填数值。
            if sid == 114051 and token == 'ascendance' and 'Transform into an Air Ascendant' in text:
                return ('变为空气升腾者，持续15秒并施放毁灭之风。风暴打击的冷却时间和消耗降低60%，'
                        '自动攻击和风暴打击变为无视护甲的远程风系攻击。升腾未激活时，每消耗一层漩涡武器，'
                        '都有几率施放持续4秒的毁灭之风。')
            if sid == 60103 and token == 'lava_lash' and 'imbued with Flametongue Weapon' in text:
                return '将熔岩注入副手武器，灼烧目标并造成火焰伤害。副手武器附有火舌武器时，伤害提高100%。'
        return text
    if spec == 'shaman_enhancement':
        # 对照正式服中文原文，433 来自未正确解析的距离表达式。
        if (sid, token) in ((114051, 'ascendance'), (378270, 'deeply_rooted_elements')):
            text = text.replace('距离为433码', '距离为30码').replace('距离变为433码', '距离变为30码')
            text = text.replace('持续15并施放', '持续15秒并施放')
            return text.replace('每a duration秒产生', '周期性产生')
        if sid == 60103 and token == 'lava_lash':
            return text.replace('扩散到附近个目标', '扩散到附近的目标')
    if spec == 'evoker_augmentation' and sid == 403631 and token == 'breath_of_eons':
        return text.replace('持续10并获得黑檀之力', '持续10秒并获得黑檀之力')
    # 两个正式服构建的 SpellEffect 323302、1258287、1253341 周期分别为 2000、1000、1000 毫秒。
    if spec == 'hunter_beast_mastery' and sid == 217200 and token == 'barbed_shot':
        return text.replace('每a duration秒遭受点伤害', '每2秒受到一次流血伤害').replace('生成点集中值', '生成集中值')
    if spec == 'druid_guardian' and sid == 1252871 and key == ('dot', 'red_moon'):
        return text.replace('每a duration秒', '每1秒')
    if spec == 'deathknight_frost' and sid == 1249658 and key == ('buff', 'breath_of_sindragosa'):
        return text.replace('每a duration秒', '每1秒')
    return text

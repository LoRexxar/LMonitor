# -*- coding: utf-8 -*-
"""
WoW 职业专精常量
"""

import re

# 职业 → 专精列表
CLASS_SPEC_MAP = {
    "DeathKnight": ["Blood", "Frost", "Unholy"],
    "DemonHunter": ["Havoc", "Vengeance", "Devourer"],
    "Druid":       ["Balance", "Feral", "Guardian", "Restoration"],
    "Hunter":      ["BeastMastery", "Marksmanship", "Survival"],
    "Mage":        ["Arcane", "Fire", "Frost"],
    "Monk":        ["Brewmaster", "Mistweaver", "Windwalker"],
    "Paladin":     ["Holy", "Protection", "Retribution"],
    "Priest":      ["Discipline", "Holy", "Shadow"],
    "Rogue":       ["Assassination", "Outlaw", "Subtlety"],
    "Shaman":      ["Elemental", "Enhancement", "Restoration"],
    "Warrior":     ["Arms", "Fury", "Protection"],
    "Warlock":     ["Affliction", "Demonology", "Destruction"],
    "Evoker":      ["Augmentation", "Devastation", "Preservation"],
}

# Blizzard 职业颜色；Dashboard 的职业视觉标识统一从这里读取。
def canonical_class_spec(class_value, spec_value):
    """将外部职业/专精名称或 slug 归一为本站 canonical identity。

    外部来源允许使用空格、连字符、下划线及任意大小写；返回值始终来自
    CLASS_SPEC_MAP，无法确认时返回 ``None``，调用者不得臆造内部路由。
    """
    def _compact(value):
        return ''.join(ch for ch in str(value or '').lower() if ch.isalnum())

    class_key = _compact(class_value)
    spec_key = _compact(spec_value)
    for class_name, specs in CLASS_SPEC_MAP.items():
        if _compact(class_name) != class_key:
            continue
        for spec_name in specs:
            if _compact(spec_name) == spec_key:
                return class_name, spec_name
    return None


# Blizzard 职业颜色；Dashboard 的职业视觉标识统一从这里读取。
CLASS_COLOR = {
    "DeathKnight": "#C41F3B",
    "DemonHunter": "#A330C9",
    "Druid": "#FF7D0A",
    "Evoker": "#33937F",
    "Hunter": "#ABD473",
    "Mage": "#69CCF0",
    "Monk": "#00FF96",
    "Paladin": "#F58CBA",
    "Priest": "#E5E7EB",
    "Rogue": "#FFF569",
    "Shaman": "#0070DE",
    "Warlock": "#9482C9",
    "Warrior": "#C79C6E",
}

# Blizzard specialization ID → (职业, 专精)。天赋导入字符串头部直接存储该 ID。
SPEC_IDENTITY_MAP = {
    62: ("Mage", "Arcane"),
    63: ("Mage", "Fire"),
    64: ("Mage", "Frost"),
    65: ("Paladin", "Holy"),
    66: ("Paladin", "Protection"),
    70: ("Paladin", "Retribution"),
    71: ("Warrior", "Arms"),
    72: ("Warrior", "Fury"),
    73: ("Warrior", "Protection"),
    102: ("Druid", "Balance"),
    103: ("Druid", "Feral"),
    104: ("Druid", "Guardian"),
    105: ("Druid", "Restoration"),
    250: ("DeathKnight", "Blood"),
    251: ("DeathKnight", "Frost"),
    252: ("DeathKnight", "Unholy"),
    253: ("Hunter", "BeastMastery"),
    254: ("Hunter", "Marksmanship"),
    255: ("Hunter", "Survival"),
    256: ("Priest", "Discipline"),
    257: ("Priest", "Holy"),
    258: ("Priest", "Shadow"),
    259: ("Rogue", "Assassination"),
    260: ("Rogue", "Outlaw"),
    261: ("Rogue", "Subtlety"),
    262: ("Shaman", "Elemental"),
    263: ("Shaman", "Enhancement"),
    264: ("Shaman", "Restoration"),
    265: ("Warlock", "Affliction"),
    266: ("Warlock", "Demonology"),
    267: ("Warlock", "Destruction"),
    268: ("Monk", "Brewmaster"),
    269: ("Monk", "Windwalker"),
    270: ("Monk", "Mistweaver"),
    577: ("DemonHunter", "Havoc"),
    581: ("DemonHunter", "Vengeance"),
    1467: ("Evoker", "Devastation"),
    1468: ("Evoker", "Preservation"),
    1473: ("Evoker", "Augmentation"),
    1480: ("DemonHunter", "Devourer"),
}


def resolve_spec_identity(spec_id=None, class_name='', spec_name=''):
    """校验唯一专精编号和可选名称，返回编号及全站标准身份。"""
    pair = canonical_class_spec(class_name, spec_name)
    if spec_id is not None:
        if isinstance(spec_id, bool) or not str(spec_id).isdigit():
            raise ValueError('请选择有效的专精')
        spec_id = int(spec_id)
        identity = SPEC_IDENTITY_MAP.get(spec_id)
        if not identity:
            raise ValueError('专精不在全站分类中')
        if (class_name or spec_name) and pair != identity:
            raise ValueError('职业、专精名称与专精编号不匹配')
        return spec_id, *identity
    if pair:
        for key, identity in SPEC_IDENTITY_MAP.items():
            if identity == pair:
                return key, *identity
    raise ValueError('攻略必须绑定一个有效的职业专精')


def specialization_catalog():
    """全站专精选项，统一使用暴雪编号、职业归属及中文名称。"""
    identities = {pair: key for key, pair in SPEC_IDENTITY_MAP.items()}
    return [dict(spec_id=identities[(cls, spec)], class_name=cls, spec_name=spec,
                 class_label=CLASS_CN[cls], spec_label=SPEC_CN[spec],
                 label=f'{CLASS_CN[cls]} · {SPEC_CN[spec]}',
                 icon=SPEC_ICON.get((cls, spec), ''), color=CLASS_COLOR[cls])
            for cls, specs in CLASS_SPEC_MAP.items() for spec in specs]

# Blizzard 描述条件 ``$?cN`` 使用职业内专精序号，而不是 specialization ID。
# 该顺序与部分 UI 排序不同（例如武僧、唤魔师），因此必须显式维护。
SPEC_CONDITION_INDEX = {
    ('DeathKnight', 'Blood'): 1, ('DeathKnight', 'Frost'): 2, ('DeathKnight', 'Unholy'): 3,
    ('DemonHunter', 'Havoc'): 1, ('DemonHunter', 'Vengeance'): 2, ('DemonHunter', 'Devourer'): 3,
    ('Druid', 'Balance'): 1, ('Druid', 'Feral'): 2, ('Druid', 'Guardian'): 3, ('Druid', 'Restoration'): 4,
    ('Hunter', 'BeastMastery'): 1, ('Hunter', 'Marksmanship'): 2, ('Hunter', 'Survival'): 3,
    ('Mage', 'Arcane'): 1, ('Mage', 'Fire'): 2, ('Mage', 'Frost'): 3,
    ('Monk', 'Brewmaster'): 1, ('Monk', 'Mistweaver'): 2, ('Monk', 'Windwalker'): 3,
    ('Paladin', 'Holy'): 1, ('Paladin', 'Protection'): 2, ('Paladin', 'Retribution'): 3,
    ('Priest', 'Discipline'): 1, ('Priest', 'Holy'): 2, ('Priest', 'Shadow'): 3,
    ('Rogue', 'Assassination'): 1, ('Rogue', 'Outlaw'): 2, ('Rogue', 'Subtlety'): 3,
    ('Shaman', 'Elemental'): 1, ('Shaman', 'Enhancement'): 2, ('Shaman', 'Restoration'): 3,
    ('Warrior', 'Arms'): 1, ('Warrior', 'Fury'): 2, ('Warrior', 'Protection'): 3,
    ('Warlock', 'Affliction'): 1, ('Warlock', 'Demonology'): 2, ('Warlock', 'Destruction'): 3,
    ('Evoker', 'Devastation'): 1, ('Evoker', 'Preservation'): 2, ('Evoker', 'Augmentation'): 3,
}

# 专精角色始终激活的客户端 Aura。DB2 描述中的 ``$?aID``/``?(aID)``
# 是 Aura 条件，不等同于“天赋树中是否存在该 SpellID”。这些 ID 来自同一
# build 的 SpellName 专精被动项，用于在服务端静态渲染专精分支。
SPEC_ACTIVE_AURA_IDS = {
    ('DeathKnight', 'Blood'): {137008}, ('DeathKnight', 'Frost'): {137006}, ('DeathKnight', 'Unholy'): {137007},
    ('DemonHunter', 'Havoc'): {212612}, ('DemonHunter', 'Vengeance'): {212613}, ('DemonHunter', 'Devourer'): {1213636, 1217607, 1256964},
    ('Druid', 'Balance'): {137013}, ('Druid', 'Feral'): {137011}, ('Druid', 'Guardian'): {137010}, ('Druid', 'Restoration'): {137012},
    ('Hunter', 'BeastMastery'): {137015}, ('Hunter', 'Marksmanship'): {137016}, ('Hunter', 'Survival'): {137017},
    ('Mage', 'Arcane'): {137021}, ('Mage', 'Fire'): {137019}, ('Mage', 'Frost'): {137020},
    ('Monk', 'Brewmaster'): {137023}, ('Monk', 'Mistweaver'): {137024}, ('Monk', 'Windwalker'): {137025},
    ('Paladin', 'Holy'): {137029}, ('Paladin', 'Protection'): {137028}, ('Paladin', 'Retribution'): {137027},
    ('Priest', 'Discipline'): {137032}, ('Priest', 'Holy'): {137031}, ('Priest', 'Shadow'): {137033},
    ('Rogue', 'Assassination'): {137037}, ('Rogue', 'Outlaw'): {137036}, ('Rogue', 'Subtlety'): {137035},
    ('Shaman', 'Elemental'): {137040}, ('Shaman', 'Enhancement'): {137041}, ('Shaman', 'Restoration'): {137039},
    ('Warrior', 'Arms'): {137049}, ('Warrior', 'Fury'): {137050}, ('Warrior', 'Protection'): {137048},
    ('Warlock', 'Affliction'): {137043}, ('Warlock', 'Demonology'): {137044}, ('Warlock', 'Destruction'): {137046},
    ('Evoker', 'Devastation'): {356809}, ('Evoker', 'Preservation'): {356810}, ('Evoker', 'Augmentation'): {396186},
}

# 英文职业名 → 中文
CLASS_CN = {
    "DeathKnight": "死亡骑士",
    "DemonHunter": "恶魔猎手",
    "Druid":       "德鲁伊",
    "Hunter":      "猎人",
    "Mage":        "法师",
    "Monk":        "武僧",
    "Paladin":     "圣骑士",
    "Priest":      "牧师",
    "Rogue":       "潜行者",
    "Shaman":      "萨满祭司",
    "Warrior":     "战士",
    "Warlock":     "术士",
    "Evoker":      "唤魔师",
}

# 英文专精名 → 中文（同名专精只列一次，如 Frost 同时是 DK 和 Mage 的）
SPEC_CN = {
    "Blood":          "鲜血",
    "Frost":          "冰霜",
    "Unholy":         "邪恶",
    "Havoc":          "浩劫",
    "Vengeance":      "复仇",
    "Devourer":       "噬灭",
    "Balance":        "平衡",
    "Feral":          "野性",
    "Guardian":       "守护",
    "Restoration":    "恢复",
    "BeastMastery":   "野兽控制",
    "Marksmanship":   "射击",
    "Survival":       "生存",
    "Arcane":         "奥术",
    "Fire":           "火焰",
    "Brewmaster":     "酒仙",
    "Mistweaver":     "织雾",
    "Windwalker":     "踏风",
    "Holy":           "神圣",
    "Protection":     "防护",
    "Retribution":    "惩戒",
    "Discipline":     "戒律",
    "Shadow":         "暗影",
    "Assassination":  "奇袭",
    "Outlaw":         "狂徒",
    "Subtlety":       "敏锐",
    "Elemental":      "元素",
    "Enhancement":    "增强",
    "Arms":           "武器",
    "Fury":           "狂怒",
    "Affliction":     "痛苦",
    "Demonology":     "恶魔学识",
    "Destruction":    "毁灭",
    "Augmentation":   "增辉",
    "Devastation":    "湮灭",
    "Preservation":   "恩护",
}

# (职业, 专精) → 角色
SPEC_ROLE = {
    ("DeathKnight", "Blood"):         "tank",
    ("DeathKnight", "Frost"):         "dps",
    ("DeathKnight", "Unholy"):        "dps",
    ("DemonHunter", "Havoc"):         "dps",
    ("DemonHunter", "Vengeance"):     "tank",
    ("DemonHunter", "Devourer"):      "dps",
    ("Druid", "Balance"):             "dps",
    ("Druid", "Feral"):               "dps",
    ("Druid", "Guardian"):            "tank",
    ("Druid", "Restoration"):         "healer",
    ("Hunter", "BeastMastery"):       "dps",
    ("Hunter", "Marksmanship"):       "dps",
    ("Hunter", "Survival"):           "dps",
    ("Mage", "Arcane"):               "dps",
    ("Mage", "Fire"):                 "dps",
    ("Mage", "Frost"):                "dps",
    ("Monk", "Brewmaster"):           "tank",
    ("Monk", "Mistweaver"):           "healer",
    ("Monk", "Windwalker"):           "dps",
    ("Paladin", "Holy"):              "healer",
    ("Paladin", "Protection"):        "tank",
    ("Paladin", "Retribution"):       "dps",
    ("Priest", "Discipline"):         "healer",
    ("Priest", "Holy"):               "healer",
    ("Priest", "Shadow"):             "dps",
    ("Rogue", "Assassination"):       "dps",
    ("Rogue", "Outlaw"):              "dps",
    ("Rogue", "Subtlety"):            "dps",
    ("Shaman", "Elemental"):          "dps",
    ("Shaman", "Enhancement"):        "dps",
    ("Shaman", "Restoration"):        "healer",
    ("Warrior", "Arms"):              "dps",
    ("Warrior", "Fury"):              "dps",
    ("Warrior", "Protection"):        "tank",
    ("Warlock", "Affliction"):        "dps",
    ("Warlock", "Demonology"):        "dps",
    ("Warlock", "Destruction"):       "dps",
    ("Evoker", "Augmentation"):       "dps",
    ("Evoker", "Devastation"):        "dps",
    ("Evoker", "Preservation"):       "healer",
}

# (职业, 专精) → OSS 图标 URL
SPEC_ICON = {
    ("DeathKnight", "Blood"):         "https://oss.wowdaily.cn/wow_icons_oss/small/spell_deathknight_bloodpresence.jpg",
    ("DeathKnight", "Frost"):         "https://oss.wowdaily.cn/wow_icons_oss/small/spell_deathknight_frostpresence.jpg",
    ("DeathKnight", "Unholy"):        "https://oss.wowdaily.cn/wow_icons_oss/small/spell_deathknight_unholypresence.jpg",
    ("DemonHunter", "Havoc"):         "https://oss.wowdaily.cn/wow_icons_oss/small/ability_demonhunter_specdps.jpg",
    ("DemonHunter", "Vengeance"):     "https://oss.wowdaily.cn/wow_icons_oss/small/ability_demonhunter_spectank.jpg",
    ("DemonHunter", "Devourer"):      "https://oss.wowdaily.cn/wow_icons_oss/small/classicon_demonhunter_void.jpg",
    ("Druid", "Balance"):             "https://oss.wowdaily.cn/wow_icons_oss/small/spell_nature_starfall.jpg",
    ("Druid", "Feral"):               "https://oss.wowdaily.cn/wow_icons_oss/small/ability_druid_catform.jpg",
    ("Druid", "Guardian"):            "https://oss.wowdaily.cn/wow_icons_oss/small/ability_racial_bearform.jpg",
    ("Druid", "Restoration"):         "https://oss.wowdaily.cn/wow_icons_oss/small/spell_nature_healingtouch.jpg",
    ("Hunter", "BeastMastery"):       "https://oss.wowdaily.cn/wow_icons_oss/small/ability_hunter_bestialdiscipline.jpg",
    ("Hunter", "Marksmanship"):       "https://oss.wowdaily.cn/wow_icons_oss/small/ability_hunter_focusedaim.jpg",
    ("Hunter", "Survival"):           "https://oss.wowdaily.cn/wow_icons_oss/small/ability_hunter_camouflage.jpg",
    ("Mage", "Arcane"):               "https://oss.wowdaily.cn/wow_icons_oss/small/spell_holy_magicalsentry.jpg",
    ("Mage", "Fire"):                 "https://oss.wowdaily.cn/wow_icons_oss/small/spell_fire_firebolt02.jpg",
    ("Mage", "Frost"):                "https://oss.wowdaily.cn/wow_icons_oss/small/spell_frost_frostbolt02.jpg",
    ("Monk", "Brewmaster"):           "https://oss.wowdaily.cn/wow_icons_oss/small/monk_stance_drunkenox.jpg",
    ("Monk", "Mistweaver"):           "https://oss.wowdaily.cn/wow_icons_oss/small/spell_monk_mistweaver_spec.jpg",
    ("Monk", "Windwalker"):           "https://oss.wowdaily.cn/wow_icons_oss/small/monk_stance_whitetiger.jpg",
    ("Paladin", "Holy"):              "https://oss.wowdaily.cn/wow_icons_oss/small/spell_holy_holybolt.jpg",
    ("Paladin", "Protection"):        "https://oss.wowdaily.cn/wow_icons_oss/small/ability_paladin_shieldofthetemplar.jpg",
    ("Paladin", "Retribution"):       "https://oss.wowdaily.cn/wow_icons_oss/small/spell_holy_auraoflight.jpg",
    ("Priest", "Discipline"):         "https://oss.wowdaily.cn/wow_icons_oss/small/spell_holy_powerwordshield.jpg",
    ("Priest", "Holy"):               "https://oss.wowdaily.cn/wow_icons_oss/small/spell_holy_guardianspirit.jpg",
    ("Priest", "Shadow"):             "https://oss.wowdaily.cn/wow_icons_oss/small/spell_shadow_shadowwordpain.jpg",
    ("Rogue", "Assassination"):       "https://oss.wowdaily.cn/wow_icons_oss/small/ability_rogue_eviscerate.jpg",
    ("Rogue", "Outlaw"):              "https://oss.wowdaily.cn/wow_icons_oss/small/ability_rogue_waylay.jpg",
    ("Rogue", "Subtlety"):            "https://oss.wowdaily.cn/wow_icons_oss/small/ability_stealth.jpg",
    ("Shaman", "Elemental"):          "https://oss.wowdaily.cn/wow_icons_oss/small/spell_nature_lightning.jpg",
    ("Shaman", "Enhancement"):        "https://oss.wowdaily.cn/wow_icons_oss/small/spell_shaman_improvedstormstrike.jpg",
    ("Shaman", "Restoration"):        "https://oss.wowdaily.cn/wow_icons_oss/small/spell_nature_magicimmunity.jpg",
    ("Warrior", "Arms"):              "https://oss.wowdaily.cn/wow_icons_oss/small/ability_warrior_savageblow.jpg",
    ("Warrior", "Fury"):              "https://oss.wowdaily.cn/wow_icons_oss/small/ability_warrior_innerrage.jpg",
    ("Warrior", "Protection"):        "https://oss.wowdaily.cn/wow_icons_oss/small/ability_warrior_defensivestance.jpg",
    ("Warlock", "Affliction"):        "https://oss.wowdaily.cn/wow_icons_oss/small/spell_shadow_deathcoil.jpg",
    ("Warlock", "Demonology"):        "https://oss.wowdaily.cn/wow_icons_oss/small/spell_shadow_metamorphosis.jpg",
    ("Warlock", "Destruction"):       "https://oss.wowdaily.cn/wow_icons_oss/small/spell_shadow_rainoffire.jpg",
    ("Evoker", "Augmentation"):       "https://oss.wowdaily.cn/wow_icons_oss/small/classicon_evoker_augmentation.jpg",
    ("Evoker", "Devastation"):        "https://oss.wowdaily.cn/wow_icons_oss/small/classicon_evoker_devastation.jpg",
    ("Evoker", "Preservation"):       "https://oss.wowdaily.cn/wow_icons_oss/small/classicon_evoker_preservation.jpg",
}

# ========== 副本/团本 中文名 ==========

DUNGEON_CN = {
    # TWW Season 1
    "Ara-Kara, City of Echoes": "阿拉卡拉，回声之城",
    "City of Threads": "千丝之城",
    "Grim Batol": "格瑞姆巴托",
    "Mists of Tirna Scithe": "塞兹仙林的迷雾",
    "Necrotic Wake": "通灵战潮",
    "Siege of Boralus": "围攻伯拉勒斯",
    "Stonevault": "矶石宝库",
    "The Dawnbreaker": "破晨号",
    # TWW Season 2/3
    "Algeth'ar Academy": "艾杰斯亚学院",
    "Magisters' Terrace": "魔导师平台",
    "Maisara Caverns": "迈萨拉洞窟",
    "Nexus-Point Xenas": "节点希纳斯",
    "Pit of Saron": "萨隆矿坑",
    "Seat of the Triumvirate": "执政团之座",
    "Skyreach": "通天峰",
    "Windrunner Spire": "风行者之塔",
    # 午夜 S2（Wago Map DB2, build 12.1.0.69283）
    "Altar of Fangs": "毒牙祭坛",
    "Den of Nalorakk": "纳洛拉克的洞穴",
    "Kings' Rest": "诸王之眠",
    "Murder Row": "密谋小径",
    "Ruby Life Pools": "红玉新生法池",
    "Temple of Sethraliss": "塞塔里斯神庙",
    "The Blinding Vale": "夺目谷",
    "Voidscar Arena": "虚空之痕竞技场",
    # 午夜 S3（12.2 PTR，Wago MapChallengeMode DB2 wowxptr zhCN）
    "Iron Docks": "钢铁码头",
    "The Underrot": "地渊孢林",
    "Sanguine Depths": "赤红深渊",
    "Uldaman: Legacy of Tyr": "奥达曼：提尔的遗产",
    "The Stonecore": "巨石之核",
    "Thraegar's Stand": "斯雷加坚守之地",
    # 其他可能复用的副本
    "Mechagon Workshop": "麦卡贡车间",
    "Tazavesh, Veiled Market": "塔扎维什·帷纱集市",
    "Tazavesh: So'leah's Gambit": "塔扎维什·索莉亚的豪赌",
    "Tazavesh: Streets of Wonder": "塔扎维什·奇街巷",
    "The Rookery": "育婴堂",
    "Darkflame Cleft": "暗焰裂口",
    "Cinderbrew Meadery": "余烬酿酒厂",
    "The Stonevault": "矶石宝库",
}

# 团本区域英文 → 中文
RAID_ZONE_CN = {
    # JournalRelease 13 / build 12.2.0.71269
    "The Worldcore": "世界之核",
    "The Worldcore (PTR)": "世界之核（PTR）",
    "Gearhold": "齿轮堡",
    "Gearhold (PTR)": "齿轮堡（PTR）",
    # 来源：中央中文手册制品 kithix_localization_12_1_5.json。
    "The Unbinding of Kith'ix": "基希克斯破封",
    # TWW
    "Nerub-ar Palace": "尼鲁巴尔王宫",
    "Liberation of Undermine": "安德麦解放战",
    "Manaforge Omega": "法力熔炉：欧米伽",
    # MN S2（Wago Map / JournalInstance DB2, build 12.1.0.69283）
    "The Venomous Abyss": "烈毒之渊",
    "The Tidebound Grotto": "潮缚石窟",
    # MN S1
    "VS / DR / MQD": "虚影尖塔 / 梦境裂隙 / 进攻奎尔丹纳斯",
    "Sporefall": "腐沼幽境",
}

GEAR_SOURCE_TYPE_CN = {
    "fabled": "异闻装备",
    "mythic_plus": "大秘境",
    "great_vault": "宏伟宝库",
    "raid": "团队副本",
    "delve": "地下堡",
    "crafted": "专业制造",
    "profession": "专业制造",
    "bonus_roll": "额外掉落",
}

GEAR_SOURCE_NAME_CN = {
    "Silvermoon Catalyst": "银月城化生台",
    "Fabled Ember": "异闻余烬",
    "Mythic+ Dungeons": "大秘境",
    "Delves Season 2": "地下堡",
    "Epic Profession Items": "专业制造",
    "Crafting": "专业制造",
    "Alchemy": "炼金术",
    "Blacksmithing": "锻造",
    "Enchanting": "附魔",
    "Engineering": "工程学",
    "Inscription": "铭文",
    "Jewelcrafting": "珠宝加工",
    "Leatherworking": "制皮",
    "Tailoring": "裁缝",
    "Trash Drop": "小怪掉落",
}

GEAR_DIFFICULTY_CN = {
    "World": "世界",
    "Normal": "普通",
    "Heroic": "英雄",
    "Mythic": "史诗",
    "Raid Finder": "团队查找器",
}


def localize_gear_source(source):
    """为配装器来源补齐稳定的中文显示字段，并保留原始英文用于审计。"""
    row = dict(source) if isinstance(source, dict) else {}
    source_type = str(row.get("type") or "")
    instance = str(row.get("instance") or "")
    encounter = str(row.get("encounter") or row.get("boss") or "")
    profession = str(row.get("profession") or "")
    difficulty = str(row.get("difficulty") or "")
    row["type_zh"] = row.get("type_zh") or GEAR_SOURCE_TYPE_CN.get(source_type, "其他来源")
    row["instance_zh"] = (
        row.get("instance_zh") or RAID_ZONE_CN.get(instance) or DUNGEON_CN.get(instance)
        or GEAR_SOURCE_NAME_CN.get(instance) or ""
    )
    row["encounter_zh"] = (
        row.get("encounter_zh") or RAID_BOSS_CN.get(encounter) or DUNGEON_CN.get(encounter)
        or GEAR_SOURCE_NAME_CN.get(encounter) or ""
    )
    row["profession_zh"] = row.get("profession_zh") or GEAR_SOURCE_NAME_CN.get(profession) or ""
    if difficulty:
        localized = difficulty
        for english, chinese in GEAR_DIFFICULTY_CN.items():
            localized = re.sub(rf"\b{re.escape(english)}\b", chinese, localized)
        localized = re.sub(r"\bMyth\b", "神话", localized)
        row["difficulty_zh"] = row.get("difficulty_zh") or localized
    return row

RAID_BOSS_CN = {
    # JournalRelease 13 / build 12.2.0.71269
    "Azhemoth": "艾泽巨兽",
    "Keth'rezar, Oblivion's Grasp": "凯瑟雷扎尔，遗忘之握",
    "Forgewatcher Eccutus": "熔炉守望者埃库图斯",
    "Vixilath": "维希拉斯",
    "The Oracle": "神谕者",
    "Gemellus Prime": "至尊吉美尔鲁斯",
    "Echo of Archaedas": "阿扎达斯的回响",
    "Xal'atath": "萨拉塔斯",
    "Noctinaxx": "诺克提纳克斯",
    # Nerub-ar Palace (尼鲁巴尔王宫)
    "Ulgrax the Devourer": "吞噬者乌格拉克斯",
    "The Bloodbound Horror": "血缚恐惧",
    "Sikran, Captain of the Sureki": "苏雷吉队长席克拉",
    "Rasha'nan": "拉夏南",
    "Broodtwister Ovi'nax": "虫巢扭曲者欧维纳克斯",
    "Nexus-Princess Ky'veza": "节点女亲王凯威扎",
    "The Silken Court": "蛛丝议会",
    "Queen Ansurek": "安苏雷克女王",
    # Liberation of Undermine (安德麦解放战)
    "Vexie and the Geargrinders": "维克茜和磨轮",
    "Cauldron of Carnage": "残杀战炉",
    "Rik Reverb": "里克·混响",
    "Stix Bunkjunker": "斯提克斯·堆渣",
    "Sprocketmonger Lockenstock": "链齿狂人洛肯斯托克",
    "The One-Armed Bandit": "独臂盗匪",
    "Mug'Zee, Heads of Security": "穆格·兹奇，安保头子",
    "Chrome King Gallywix": "铬金大王加里维克斯",
    # Manaforge Omega (法力熔炉：欧米伽)
    "Plexus Sentinel": "丛网哨兵",
    "Loom'ithar": "织缕者伊萨尔",
    "Soulbinder Naazindhri": "缚魂者纳兹因德丽",
    "Forgeweaver Araz": "锻织者阿拉兹",
    "The Soul Hunters": "猎魂者",
    "Fractillus": "碎裂者",
    "Nexus-King Salhadaar": "节点之王萨哈达尔",
    "Dimensius, the All-Devouring": "万噬者迪曼修斯",
    # MN S1 (午夜之殿)
    "Imperator Averzian": "元首阿福扎恩",
    "Vorasius": "弗拉希乌斯",
    "Fallen-King Salhadaar": "陨落之王萨哈达尔",
    "Vaelgor & Ezzorak": "威厄高尔与艾佐拉克",
    "Lightblinded Vanguard": "战争牧师瑟恩",
    "Crown of the Cosmos": "宇宙之冠",
    "Chimaerus, the Undreamt God": "奇美鲁斯",
    "Belo'ren, Child of Al'ar": "贝洛朗",
    "Midnight Falls": "至暗之夜降临",
    # MN S2 - The Venomous Abyss（Wago JournalEncounter DB2, build 12.1.0.69283）
    "Nek'zali the Soulcoiler": "盘魂者内克扎莉",
    "Entombed Sentinels": "陵寝哨兵",
    "Vashnik the Malignant": "万毒邪祟者瓦什尼克",
    "The Lost Explorers": "迷失的探险者",
    "Sszorak": "斯索拉克",
    "The Twin Fangs": "双子毒牙",
    "The Coiled Altar": "盘卷祭坛",
    "Ula'tek": "乌拉特克",
    "Nymrissa Wavecaller": "尼姆瑞莎·唤波者",
    # Sporefall (腐沼幽境)
    "Rotmire": "腐沼",
}

# 装备槽位英文 → 中文
SLOT_CN = {
    "head": "头盔", "neck": "项链", "shoulder": "肩甲", "back": "披风",
    "chest": "胸甲", "shirt": "衬衫", "tabard": "战袍", "wrist": "护腕",
    "hands": "手套", "waist": "腰带", "legs": "腿甲", "feet": "靴子",
    "finger1": "戒指1", "finger2": "戒指2",
    "trinket1": "饰品1", "trinket2": "饰品2",
    "mainHand": "主手", "offHand": "副手",
    "UNKNOWN": "未知", "unknown": "未知",
    # 大写格式
    "HEAD": "头盔", "NECK": "项链", "SHOULDER": "肩甲", "BACK": "披风",
    "CHEST": "胸甲", "SHIRT": "衬衫", "TABARD": "战袍", "WRIST": "护腕",
    "HANDS": "手套", "WAIST": "腰带", "LEGS": "腿甲", "FEET": "靴子",
    "FINGER_1": "戒指1", "FINGER_2": "戒指2",
    "TRINKET_1": "饰品1", "TRINKET_2": "饰品2",
    "MAIN_HAND": "主手", "OFF_HAND": "副手",
    # 下划线格式（Raider.IO / WCL）
    "main_hand": "主手", "off_hand": "副手",
}

# 种族英文 → 中文
RACE_CN = {
    "Blood Elf": "血精灵",
    "Dark Iron Dwarf": "黑铁矮人",
    "Dracthyr": "龙希尔",
    "Draenei": "德莱尼",
    "Dwarf": "矮人",
    "Gnome": "侏儒",
    "Goblin": "地精",
    "Haranir": "哈拉尼尔",
    "Highmountain Tauren": "至高岭牛头人",
    "Human": "人类",
    "Kul Tiran": "库尔提拉斯人",
    "Mag'har Orc": "玛格汉兽人",
    "Mechagnome": "机械侏儒",
    "Night Elf": "暗夜精灵",
    "Nightborne": "夜之子",
    "Orc": "兽人",
    "Pandaren": "熊猫人",
    "Tauren": "牛头人",
    "Troll": "巨魔",
    "Undead": "亡灵",
    "Void Elf": "虚无精灵",
    "Vulpera": "狐人",
    "Worgen": "狼人",
    "Zandalari Troll": "赞达拉巨魔",
}

# 附魔名称英文 → 中文（精确匹配）
ENCHANT_CN = {
    # 头盔
    "Enchant Helm - Blessing of Speed": "附魔头盔 - 速度祝福",
    "Enchant Helm - Empowered Blessing of Speed": "附魔头盔 - 强化速度祝福",
    "Enchant Helm - Hex of Leeching": "附魔头盔 - 吸血妖术",
    "Enchant Helm - Empowered Hex of Leeching": "附魔头盔 - 强化吸血妖术",
    "Enchant Helm - Rune of Avoidance": "附魔头盔 - 闪避符文",
    "Enchant Helm - Empowered Rune of Avoidance": "附魔头盔 - 强化闪避符文",
    # 肩膀
    "Enchant Shoulders - Amirdrassil's Grace": "附魔肩膀 - 阿米达希尔的恩典",
    "Enchant Shoulders - Akil'zon's Swiftness": "附魔肩膀 - 阿基尔森的迅捷",
    "Enchant Shoulders - Nature's Grace": "附魔肩膀 - 自然恩典",
    "Enchant Shoulders - Silvermoon's Mending": "附魔肩膀 - 银月治愈",
    "Enchant Shoulders - Thalassian Recovery": "附魔肩膀 - 萨拉斯复苏",
    "Enchant Shoulders - Flight of the Eagle": "附魔肩膀 - 鹰之翱翔",
    # 胸甲
    "Enchant Chest - Mark of the Worldsoul": "附魔胸甲 - 世界之魂印记",
    "Enchant Chest - Mark of Nalorakk": "附魔胸甲 - 纳洛拉克印记",
    "Enchant Chest - Mark of the Rootwarden": "附魔胸甲 - 根须守护者印记",
    # 靴子
    "Enchant Boots - Lynx's Dexterity": "附魔靴子 - 猞猁敏捷",
    "Enchant Boots - Farstrider's Hunt": "附魔靴子 - 远行者猎杀",
    "Enchant Boots - Shaladrassil's Roots": "附魔靴子 - 沙拉达希尔之根",
    # 戒指
    "Enchant Ring - Eyes of the Eagle": "附魔戒指 - 鹰眼",
    "Enchant Ring - Nature's Fury": "附魔戒指 - 自然之怒",
    "Enchant Ring - Silvermoon's Alacrity": "附魔戒指 - 银月迅敏",
    "Enchant Ring - Silvermoon's Tenacity": "附魔戒指 - 银月坚韧",
    "Enchant Ring - Thalassian Haste": "附魔戒指 - 萨拉斯急速",
    "Enchant Ring - Thalassian Vers": "附魔戒指 - 萨拉斯全能",
    "Enchant Ring - Amani Mast": "附魔戒指 - 阿曼尼精通",
    "Enchant Ring - Zul'jin's Mast": "附魔戒指 - 祖尔金的精通",
    # 武器
    "Enchant Weapon - Acuity of the Ren'dorei": "附魔武器 - 虚无精灵之敏",
    "Enchant Weapon - Arcane Mast": "附魔武器 - 奥术精通",
    "Enchant Weapon - Berserker's Rage": "附魔武器 - 狂战士之怒",
    "Enchant Weapon - Jan'alai's Precision": "附魔武器 - 姜纳莱的精准",
    "Enchant Weapon - Worldsoul Tenacity": "附魔武器 - 世界之魂坚韧",
    # 护腿
    "41 Agi/Str & 115 Sta": "41 敏捷/力量 & 115 耐力",
    "41 Agi/Str & 27 Armor": "41 敏捷/力量 & 27 护甲",
    "41 Int & 115 Sta": "41 智力 & 115 耐力",
}

# 宝石属性缩写英文 → 中文
GEM_STAT_CN = {
    "Crit": "暴击",
    "Haste": "急速",
    "Mast": "精通",
    "Vers": "全能",
    "Primary": "主属性",
    "Sta": "耐力",
    "Armor": "护甲",
}

# 物品品质数字 → 中文
QUALITY_CN = {
    "0": "粗糙",
    "1": "普通",
    "2": "优秀",
    "3": "精良",
    "4": "史诗",
    "5": "传说",
    "6": "神器",
    "7": "传家宝",
    0: "粗糙",
    1: "普通",
    2: "优秀",
    3: "精良",
    4: "史诗",
    5: "传说",
    6: "神器",
    7: "传家宝",
}


def spec_ranking_metric(class_name, spec_name):
    return 'hps' if SPEC_ROLE.get((class_name, spec_name)) == 'healer' else 'dps'


def ranking_labels(class_name, spec_name):
    metric = spec_ranking_metric(class_name, spec_name)
    return dict(metric=metric, metric_unit=metric.upper(),
                metric_label='治疗量 (HPS)' if metric == 'hps' else '伤害 (DPS)')

"""将 SimC 玩家输入块标准化为 Dashboard 可展示的玩家配置详情。

该模块只解析已提交的文本和本地 WowItemSnapshot，不访问 Battle.net 或执行 SimC。
"""
from __future__ import annotations

import re

from django.db.models import Q

from botend.constants.wow import CLASS_SPEC_MAP, canonical_class_spec
from botend.models import (
    SimcMasteryCoefficient,
    SimcSecondaryStatRule,
    WowItemSnapshot,
    WowTalentNodeMetadata,
)
from botend.services.simc_consumables import simc_consumable_option
from botend.services.wow_item_display import item_display_metadata, load_enchantment_catalog, load_item_tooltip_metadata
from botend.templatetags.wow_tags import wow_icon_oss_url


SPEC_CLASS = {
    'arms': 'warrior', 'fury': 'warrior', 'protection': 'warrior', 'protection_warrior': 'warrior',
    'havoc': 'demonhunter', 'vengeance': 'demonhunter',
    'balance': 'druid', 'feral': 'druid', 'guardian': 'druid', 'restoration': 'druid',
    'devastation': 'evoker', 'preservation': 'evoker', 'augmentation': 'evoker',
    'beast_mastery': 'hunter', 'marksmanship': 'hunter', 'survival': 'hunter',
    'arcane': 'mage', 'fire': 'mage', 'frost': 'mage',
    'brewmaster': 'monk', 'mistweaver': 'monk', 'windwalker': 'monk',
    'holy': 'priest', 'discipline': 'priest', 'shadow': 'priest',
    'retribution': 'paladin',
    'assassination': 'rogue', 'outlaw': 'rogue', 'subtlety': 'rogue',
    'elemental': 'shaman', 'enhancement': 'shaman', 'restoration_shaman': 'shaman',
    'affliction': 'warlock', 'demonology': 'warlock', 'destruction': 'warlock',
    'blood': 'deathknight', 'frost_dk': 'deathknight', 'unholy': 'deathknight',
    'devourer': 'demonhunter',
}


# SimC 12.0.7+ 会把万奥宝典导出为独立的 rune_of_* 标识；这里的 Spell ID
# 是符文本身的真实技能 ID，不能与旧版导出的 TraitNodeEntry.entryID 混用。
OMNIUM_RUNE_METADATA = {
    'rune_of_unleashed_fire': {
        'spell_id': 1279599, 'name_zh': '释放火焰符文',
        'description_zh': '你的法术和技能有几率释放火焰，对敌人造成伤害或治疗附近受伤最重的盟友。',
    },
    'rune_of_voidtouched_orbs': {
        'spell_id': 1279596, 'name_zh': '虚空之触宝珠符文',
        'description_zh': '周期性获得虚空之触宝珠；造成伤害或施放治疗时消耗宝珠，对目标造成伤害或治疗盟友。',
    },
    'rune_of_selfmending': {
        'spell_id': 1279603, 'name_zh': '自愈符文',
        'description_zh': '核心符文触发时，若你的生命值低于 75%，则为你恢复生命值。',
    },
    'rune_of_voidtainted_shell': {
        'spell_id': 1279604, 'name_zh': '虚空侵染外壳符文',
        'description_zh': '单次受到较高伤害时获得吸收护盾；护盾结束后会对你造成部分伤害，且有触发冷却。',
    },
    'rune_of_lynxlike_reflexes': {
        'spell_id': 1279605, 'name_zh': '山猫敏捷符文',
        'description_zh': '受到伤害时短暂提高移动速度，且有触发冷却。',
    },
    'rune_of_lingering': {
        'spell_id': 1287555, 'name_zh': '萦绕符文',
        'description_zh': '核心符文会追加持续性宇宙伤害或治疗，并优先选择尚未受到萦绕影响的目标。',
    },
    'rune_of_critical_power': {
        'spell_id': 1279609, 'name_zh': '爆击力量符文',
        'description_zh': '核心符文激活时获得可叠加的爆击加成。',
    },
    'rune_of_burning_haste': {
        'spell_id': 1279610, 'name_zh': '燃烧急速符文',
        'description_zh': '核心符文激活时获得可叠加的急速加成。',
    },
    'rune_of_masterful_cunning': {
        'spell_id': 1279612, 'name_zh': '精通狡诈符文',
        'description_zh': '核心符文激活时获得可叠加的精通加成。',
    },
    'rune_of_the_versatile_warrior': {
        'spell_id': 1279613, 'name_zh': '全能勇士符文',
        'description_zh': '核心符文激活时获得可叠加的全能加成。',
    },
    'rune_of_overload': {
        'spell_id': 1279614, 'name_zh': '过载符文',
        'description_zh': '提高核心符文的伤害和治疗效果。',
    },
    'rune_of_residual_energy': {
        'spell_id': 1279615, 'name_zh': '残余能量符文',
        'description_zh': '提高萦绕符文的伤害和治疗效果。',
    },
    'rune_of_echoes': {
        'spell_id': 1279616, 'name_zh': '回响符文',
        'description_zh': '核心符文留下回响诅咒，累计核心符文和萦绕符文的部分效果，并在结束时结算。',
    },
    'rune_of_critical_mass': {'name_zh': '临界质量符文'},
    'rune_of_empowerment': {'name_zh': '强化符文'},
}
OMNIUM_RUNE_METADATA['rune_of_void_infused_shell'] = OMNIUM_RUNE_METADATA['rune_of_voidtainted_shell']

# 冻结输入使用节点互斥关系，独立于旧导出详情的数据库展示回退。
OMNIUM_NODE_CHOICES = {
    110272: {
        136815: 'rune_of_critical_power',
        136821: 'rune_of_burning_haste',
        136818: 'rune_of_masterful_cunning',
        136820: 'rune_of_the_versatile_warrior',
    },
    110273: {136817: 'rune_of_lingering'},
    110274: {
        136819: 'rune_of_selfmending',
        136816: 'rune_of_voidtainted_shell',
        136823: 'rune_of_lynxlike_reflexes',
    },
    110275: {136825: 'rune_of_voidtouched_orbs', 136822: 'rune_of_unleashed_fire'},
    113576: {141198: 'rune_of_critical_mass'},
    113577: {
        141201: 'rune_of_overload',
        141200: 'rune_of_residual_energy',
        141199: 'rune_of_echoes',
    },
    113632: {141294: 'rune_of_empowerment'},
}
OMNIUM_VALID_RUNE_NODES = {
    token: node for node, choices in OMNIUM_NODE_CHOICES.items() for token in choices.values()
}
_OMNIUM_ENTRY_TOKENS = {
    str(entry): token for choices in OMNIUM_NODE_CHOICES.values() for entry, token in choices.items()
}
_OMNIUM_ENTRY_TOKENS['136814'] = 'rune_of_overload'

# 旧版 AddOn 只导出 TraitNodeEntry.entryID。以下三项在全部旧 Profile 中是
# 固定的公共选择，并可由新版 SimC 的同配置 rune_of_* 输出稳定对应；其余选择
# 必须等待 TraitDefinition 关系命中，不能按相邻 ID 猜测。
OMNIUM_ENTRY_RUNE_TOKENS = {
    136822: 'rune_of_unleashed_fire',
    136817: 'rune_of_lingering',
    136814: 'rune_of_overload',
}

SPEC_ALIASES = {
    'frost_dk': ('deathknight', 'frost'),
    'frost_death_knight': ('deathknight', 'frost'),
    'frost_mage': ('mage', 'frost'),
    'restoration_druid': ('druid', 'restoration'),
    'restoration_shaman': ('shaman', 'restoration'),
    'holy_paladin': ('paladin', 'holy'),
    'protection_paladin': ('paladin', 'protection'),
    'holy_priest': ('priest', 'holy'),
    'protection_warrior': ('warrior', 'protection'),
}

# Battle.net profile API returns display names with spaces (e.g. ``Death Knight``),
# while SimC/player templates use compact class slugs.  Keep this conversion at the
# API boundary so the validation path does not reject a valid death knight profile.
BATTLETNET_CLASS_SLUGS = {
    'death knight': 'deathknight',
    'demon hunter': 'demonhunter',
}


SECONDARY_RULE_CLASS_ALIASES = {
    'deathknight': 'death_knight',
    'demonhunter': 'demon_hunter',
}


def secondary_rule_class_key(value):
    key = str(value or '').strip().lower()
    return SECONDARY_RULE_CLASS_ALIASES.get(key, key)


def normalize_battlenet_class_name(value):
    normalized = ' '.join(str(value or '').strip().lower().replace('_', ' ').split())
    return BATTLETNET_CLASS_SLUGS.get(normalized, normalized.replace(' ', ''))

SLOT_LABELS = {
    'head': '头盔', 'neck': '项链', 'shoulder': '肩甲', 'back': '披风', 'chest': '胸甲',
    'shirt': '衬衫', 'tabard': '战袍', 'wrist': '护腕', 'hands': '手套', 'waist': '腰带',
    'legs': '腿甲', 'feet': '靴子', 'finger1': '戒指1', 'finger2': '戒指2',
    'trinket1': '饰品1', 'trinket2': '饰品2', 'main_hand': '主手', 'off_hand': '副手',
}
EQUIPMENT_SLOTS = set(SLOT_LABELS)
EQUIPMENT_SLOT_ALIASES = {'shoulders': 'shoulder', 'wrists': 'wrist'}
SUPPORTED_ACTORS = {
    'warrior', 'paladin', 'hunter', 'rogue', 'priest', 'deathknight', 'shaman',
    'mage', 'warlock', 'monk', 'druid', 'demonhunter', 'evoker',
}


def simc_spec_slug(value):
    """Convert display tokens such as BeastMastery to SimC's beast_mastery."""
    return re.sub(r'(?<!^)(?=[A-Z])', '_', str(value or '')).lower()


# Single legal specialization set derived from the maintained product catalog.
# The normalization helper remains permissive for legacy stored values.
SUPPORTED_SIMC_SPEC_IDENTITIES = frozenset(
    (class_name.lower(), simc_spec_slug(spec_name))
    for class_name, spec_names in CLASS_SPEC_MAP.items()
    for spec_name in spec_names
)
SECONDARY = ('crit', 'haste', 'mastery', 'versatility')
PRIMARY = ('strength', 'agility', 'intellect', 'stamina')


def normalize_gear_candidate_value(slot, raw_value):
    """Normalize a manual SimC gear candidate to the value after ``slot=``."""
    canonical_slot = EQUIPMENT_SLOT_ALIASES.get(
        str(slot or '').strip().lower(), str(slot or '').strip().lower(),
    )
    value = str(raw_value or '').strip()
    if not canonical_slot or not value or '\n' in value or '\r' in value:
        raise ValueError('手工候选的槽位或 SimC 装备配置无效')
    full_line_match = re.match(r'^([a-z][a-z0-9_]*)\s*=(.*)$', value, re.IGNORECASE)
    if full_line_match and full_line_match.group(1).lower() not in ('id',):
        submitted_slot = EQUIPMENT_SLOT_ALIASES.get(
            full_line_match.group(1).lower(), full_line_match.group(1).lower(),
        )
        if submitted_slot != canonical_slot:
            raise ValueError('手工候选的槽位与 SimC 装备行不一致')
        value = full_line_match.group(2).strip()
    if not re.match(r'^(?:[^,=]+,)?\s*,?\s*id=\d+(?:\s*,.*)?$', value, re.IGNORECASE):
        raise ValueError('手工候选的槽位或 SimC 装备配置无效')
    value = value.strip()
    if re.match(r'^id=', value, re.IGNORECASE):
        value = f',{value}'
    return value


def _number(value):
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _split_ints(value):
    return [parsed for parsed in (_number(token) for token in re.split(r'[/;:,]', str(value or ''))) if parsed]


def _parse_line(line):
    key, sep, raw_value = line.partition('=')
    if not sep:
        return '', '', {}
    key = key.strip().lower()
    raw_value = raw_value.strip()
    values = {}
    for part in raw_value.split(','):
        part = part.strip()
        if not part:
            continue
        field, has_value, value = part.partition('=')
        if has_value:
            values[field.strip().lower()] = value.strip()
    return key, raw_value, values


def authoritative_player_baseline(player_equipment):
    """Return only the equipped player block, excluding exported alternatives."""
    lines = []
    for raw_line in str(player_equipment or '').splitlines():
        if re.match(r'^\s*###\s+(?:Gear from Bags|Weekly Reward Choices)\b', raw_line, re.IGNORECASE):
            break
        if re.match(r'^\s*(?:ptr|default_actions)\s*=', raw_line, re.IGNORECASE):
            continue
        lines.append(raw_line)
    return '\n'.join(lines).strip()


def validate_player_baseline(player_equipment):
    """Validate one frozen, directly executable player/equipment block.

    Attribute search accepts exported player state, not arbitrary SimC programs.  Keep
    comments, identity/talent fields and equipped slots, while rejecting imports,
    profilesets, action lists and other execution-changing directives.
    """
    baseline = authoritative_player_baseline(player_equipment)
    actors = []
    slots = {}
    scalar_keys = set()
    allowed_scalars = {
        'level', 'race', 'region', 'server', 'realm', 'role', 'position',
        'professions', 'spec', 'talents', 'talent', 'omnium_talents', 'ptr',
        'flask', 'food', 'potion', 'augmentation', 'temporary_enchant',
        'gear_strength', 'gear_crit', 'gear_haste', 'gear_mastery',
        'gear_versatility', 'gear_crit_rating', 'gear_haste_rating',
        'gear_mastery_rating', 'gear_versatility_rating',
    }
    actor_pattern = re.compile(
        r'^(' + '|'.join(sorted(SUPPORTED_ACTORS)) + r')$', re.IGNORECASE,
    )
    for raw_line in baseline.splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue
        key, raw_value, values = _parse_line(line)
        if not key:
            raise ValueError('冻结玩家装备基线包含无法识别的SimC指令')
        if actor_pattern.fullmatch(key):
            quoted_actor = (
                raw_value.startswith('"') and raw_value.endswith('"') and len(raw_value) > 2
            )
            unquoted_actor = re.fullmatch(r'[A-Za-z0-9_]+', raw_value)
            if not (quoted_actor or unquoted_actor):
                raise ValueError('冻结玩家装备基线中的玩家角色格式无效')
            actors.append(key.lower())
        elif key in EQUIPMENT_SLOTS or key in EQUIPMENT_SLOT_ALIASES:
            canonical_slot = EQUIPMENT_SLOT_ALIASES.get(key, key)
            if canonical_slot in slots:
                raise ValueError(f'冻结玩家装备基线包含重复装备槽位: {canonical_slot}')
            item_id = _number(values.get('id'))
            if not item_id:
                raise ValueError(f'冻结玩家装备基线装备槽位缺少物品ID: {canonical_slot}')
            slots[canonical_slot] = item_id
        elif key == 'source' and raw_value == 'default':
            scalar_keys.add(key)
        elif key in allowed_scalars:
            scalar_keys.add(key)
        else:
            raise ValueError(f'冻结玩家装备基线包含不允许执行的SimC指令: {key}')
    if len(actors) != 1:
        raise ValueError('冻结玩家装备基线必须包含一个受支持的玩家角色')
    if 'level' not in scalar_keys or 'spec' not in scalar_keys:
        raise ValueError('冻结玩家装备基线必须包含角色等级和专精')
    if 'main_hand' not in slots or len(slots) < 2:
        raise ValueError('冻结玩家装备基线必须包含主手及至少一个其他已装备物品槽位')
    return baseline


def canonical_simc_spec_identity(spec):
    """Return the unambiguous SimC class/spec pair for a Dashboard spec key."""
    value = str(spec or '').strip().lower()
    if value in SPEC_ALIASES:
        return SPEC_ALIASES[value]
    class_name = SPEC_CLASS.get(value)
    if class_name:
        return class_name, value
    for candidate in sorted(SUPPORTED_ACTORS, key=len, reverse=True):
        prefix = f'{candidate}_'
        if value.startswith(prefix) and len(value) > len(prefix):
            return candidate, value[len(prefix):]
    return '', value


def canonical_simc_profile_identity(spec, class_name=''):
    """Resolve one Profile identity across legacy and current storage shapes.

    ``spec`` may be either a short SimC specialization or the product-wide
    ``class_spec`` key. Some imported WCL rows historically stored that full key
    in ``class_name`` while leaving ``spec`` short. The resolver only returns an
    identity when both persisted fields agree; a supported full ``spec`` key
    conflicting with ``class_name`` is rejected instead of guessed. Otherwise
    the class field disambiguates shared short names such as frost, holy,
    protection, and restoration.
    """
    raw_spec = str(spec or '').strip().lower()
    spec_identity = canonical_simc_spec_identity(raw_spec)
    raw_class = str(class_name or '').strip().lower()
    class_identity = canonical_simc_spec_identity(raw_class)
    class_hint = class_identity[0] if class_identity in SUPPORTED_SIMC_SPEC_IDENTITIES else normalize_battlenet_class_name(raw_class)
    if '_' in raw_spec and spec_identity in SUPPORTED_SIMC_SPEC_IDENTITIES:
        if class_hint and class_hint != spec_identity[0]:
            return '', ''
        return spec_identity

    short_spec = spec_identity[1] if spec_identity[1] else class_identity[1]
    hinted_identity = (class_hint, short_spec)
    if hinted_identity in SUPPORTED_SIMC_SPEC_IDENTITIES:
        return hinted_identity
    if spec_identity in SUPPORTED_SIMC_SPEC_IDENTITIES:
        return spec_identity
    if class_identity in SUPPORTED_SIMC_SPEC_IDENTITIES:
        return class_identity
    return spec_identity


def canonical_simc_profile_key(spec, class_name=''):
    """Return the stable ``class_spec`` key for a persisted Profile identity."""
    profile_class, profile_spec = canonical_simc_profile_identity(spec, class_name)
    identity = (profile_class, profile_spec)
    return f'{profile_class}_{profile_spec}' if identity in SUPPORTED_SIMC_SPEC_IDENTITIES else ''


def is_supported_simc_spec_identity(spec):
    """Return whether a key/short spec resolves to a real supported class/spec."""
    return canonical_simc_spec_identity(spec) in SUPPORTED_SIMC_SPEC_IDENTITIES


def validate_default_player_baseline(spec, player_equipment):
    """Validate the stricter, complete level-90 baseline used as a default."""
    baseline = validate_player_baseline(player_equipment)
    expected_class, expected_spec = canonical_simc_spec_identity(spec)
    actor = level = actual_spec = None
    slots = set()
    for raw_line in baseline.splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue
        key, raw_value, _ = _parse_line(line)
        if key in SUPPORTED_ACTORS:
            actor = key
        elif key == 'level':
            level = int(raw_value) if raw_value.isdigit() else None
        elif key == 'spec':
            actual_spec = raw_value.strip().lower()
        elif key in EQUIPMENT_SLOTS or key in EQUIPMENT_SLOT_ALIASES:
            slots.add(EQUIPMENT_SLOT_ALIASES.get(key, key))
    if not expected_class or actor != expected_class or actual_spec != expected_spec:
        raise ValueError('默认玩家装备模板中的职业或专精与模板键不一致')
    if level != 90:
        raise ValueError('默认玩家装备模板必须是90级角色')
    if 'main_hand' not in slots or len(slots) < 15:
        raise ValueError('默认玩家装备模板必须包含主手及至少15个唯一战斗装备槽位')
    return baseline


def resolve_attribute_player_baseline(spec, player_equipment='', *, use_ptr=False):
    """Validate an explicit baseline or freeze the active upstream default for ``spec``."""
    explicit = str(player_equipment or '').strip()
    if explicit:
        return validate_player_baseline(explicit)

    from botend.models import SimcProfile
    spec_value = str(spec or '').strip().lower()
    class_name, canonical_spec = canonical_simc_spec_identity(spec_value)
    template_key = f'{class_name}_{canonical_spec}' if class_name else spec_value
    queryset = SimcProfile.objects.filter(
        user_id__isnull=True,
        source=SimcProfile.SOURCE_SIMC_UPSTREAM,
        is_active=True,
        use_ptr=use_ptr,
    )
    matches = list(queryset.filter(spec=template_key).order_by('id')[:2])
    if len(matches) > 1:
        raise ValueError(f'专精 {spec_value or "未知"} 存在重复的默认玩家装备模板，请先修复模板数据')
    profile = matches[0] if matches else None
    if not profile:
        raise ValueError(f'专精 {spec_value or "未知"} 未配置启用的默认玩家装备模板，无法生成玩家装备基线')
    try:
        return validate_default_player_baseline(template_key, profile.player_equipment)
    except ValueError as exc:
        raise ValueError(f'专精 {spec_value or "未知"} 的默认玩家装备模板无效: {exc}') from exc


def _ptr_item_name(item, snapshots):
    snapshot = snapshots.get(item.get('item_id') or item.get('id'))
    if not snapshot or re.search('[一-鿿]', item.get('display_name') or ''):
        return
    journal = (snapshot.metadata or {}).get('journal_item') or {}
    for name in (snapshot.name_zh, item.get('variant_name_zh'), journal.get('name_zh'), journal.get('name')):
        if name and re.search('[一-鿿]', name):
            item.update(display_name=name, name_zh=name)
            break


def _item_meta(item_id, snapshots, ptr_items=None):
    item_id = _number(item_id)
    if ptr_items and item_id in ptr_items:
        return dict(ptr_items[item_id])
    snapshot = snapshots.get(item_id) if item_id else None
    return item_display_metadata(item_id, snapshot)


def _enchant_meta(enchantment_id, item_snapshots, enchantment_snapshots, ptr_items=None, catalog=None):
    """按 SimC Enchantment ID 解析附魔，并兼容旧的物品 ID 输入。"""
    normalized_id = _number(enchantment_id)
    if catalog is not None:
        fact = catalog.get(normalized_id, {})
        linked = enchantment_snapshots.get(normalized_id)
        item_id = fact.get('item_id') if fact else (linked.item_id if linked else None)
        result = dict(ptr_items.get(item_id, {}))
        if fact.get('name_zh') and re.search('[一-鿿]', fact['name_zh']):
            result.update(display_name=fact['name_zh'], name_zh=fact['name_zh'])
        if not result.get('icon'):
            result['icon'] = fact.get('icon', '')
        result.setdefault('display_name', fact.get('name') or f'附魔 #{normalized_id}')
        result.update(id=normalized_id, enchantment_id=normalized_id, item_id=item_id)
        return result
    snapshot = enchantment_snapshots.get(normalized_id) or item_snapshots.get(normalized_id)
    metadata = item_display_metadata(snapshot.item_id if snapshot else normalized_id, snapshot)
    metadata['id'] = normalized_id
    metadata['enchantment_id'] = normalized_id
    if snapshot:
        metadata['item_id'] = int(snapshot.item_id)
        metadata['simc_name'] = snapshot.simc_token or ''
    return metadata


def _enrich_omnium_talents(detail):
    """补全独立的万奥符文；数字 ID 只按 TraitNodeEntry.entryID 解析。"""
    entries = detail.get('omnium_talents') or []
    entry_ids = {_number(row.get('id')) for row in entries if (_number(row.get('id')) or 0) > 0}
    if not entries:
        return detail

    branch = 'ptr' if detail.get('is_ptr', str((detail.get('raw_fields') or {}).get('ptr', '')) == '1') else 'retail'
    rows = list(WowTalentNodeMetadata.objects.filter(node_id__in=entry_ids).filter(
        Q(talent_version__branch=branch) | Q(talent_version__isnull=True)).select_related('talent_version'))

    def preference(row):
        version_active = bool(row.talent_version and row.talent_version.is_active)
        return (
            int(version_active),
            int(str(row.tree_type or '').strip().lower() == 'omnium'),
            int(not (row.class_name or '').strip() and not (row.spec_name or '').strip()),
            int(bool((row.name_zh or '').strip())),
            row.last_updated,
        )

    matches = {}
    for row in rows:
        if row.node_id not in entry_ids:
            continue
        previous = matches.get(int(row.node_id))
        if previous is None or preference(row) > preference(previous):
            matches[int(row.node_id)] = row

    for entry in entries:
        entry_id = _number(entry.get('id')) or 0
        token = str(entry.get('token') or '').strip().lower()
        mapped_token = token or OMNIUM_ENTRY_RUNE_TOKENS.get(entry_id, '')
        rune_metadata = OMNIUM_RUNE_METADATA.get(mapped_token)
        row = matches.get(entry_id)
        linked_spell_id = int(
            (row.display_spell_id or row.spell_id if row else 0)
            or (rune_metadata or {}).get('spell_id')
            or 0
        )
        if not row and not rune_metadata:
            continue
        if row:
            name = row.name or ''
            name_zh = row.name_zh or ''
            description = row.description or ''
            description_zh = row.description_zh or ''
            icon = row.icon or ''
            entry.update({
                'entry_id': entry_id,
                'node_id': row.node_id,
                'talent_id': row.talent_id,
                'spell_id': linked_spell_id or None,
                'tree_type': 'omnium',
                'row': row.row,
                'column': row.column,
                'max_rank': row.max_points,
                'source': 'trait_node_entry',
            })
        else:
            name = ''
            name_zh = rune_metadata['name_zh']
            description = ''
            description_zh = rune_metadata.get('description_zh') or ''
            icon = ''
            entry.update({
                'entry_id': entry_id or None,
                'token': mapped_token,
                'spell_id': linked_spell_id,
                'tree_type': 'omnium',
                'source': 'simc_rune_token' if token else 'trait_entry_rune_map',
            })
        entry.update({
            'name': name,
            'name_zh': name_zh,
            'display_name': name_zh or name or (token or f'万奥条目 #{entry_id}'),
            'description': description,
            'description_zh': description_zh,
            'display_description': description_zh or description,
            'icon': icon,
            'icon_url': wow_icon_oss_url(icon) if icon else '',
        })
    return detail


def normalize_omnium_talents_value(raw_value) -> str:
    """保留首次选择的顺序。任一非法条目或同节点冲突使整行无效。"""
    selected = {}
    for part in str(raw_value or '').split('/'):
        token = part.strip().lower()
        if re.fullmatch(r'[0-9]+(?::1)?', token):
            token = _OMNIUM_ENTRY_TOKENS.get(token.partition(':')[0])
        elif token == 'rune_of_void_infused_shell':
            token = 'rune_of_voidtainted_shell'
        node = OMNIUM_VALID_RUNE_NODES.get(token)
        if node is None or selected.setdefault(node, token) != token:
            return ''
    return '/'.join(selected.values())


def _parse_omnium_talents(raw_value):
    """兼容旧版 EntryID:rank 与新版 rune_of_* 两种 SimC 导出格式。"""
    entries = []
    for raw_entry in str(raw_value or '').split('/'):
        raw_entry = raw_entry.strip()
        if not raw_entry:
            continue
        identifier, separator, raw_rank = raw_entry.partition(':')
        rank = _number(raw_rank) if separator else 1
        entry_id = _number(identifier)
        if entry_id:
            entries.append({'id': entry_id, 'rank': rank or 1})
            continue
        token = identifier.strip().lower()
        if not re.fullmatch(r'[a-z][a-z0-9_]*', token):
            continue
        metadata = OMNIUM_RUNE_METADATA.get(token) or {}
        entries.append({
            'token': token,
            'rank': rank or 1,
            'spell_id': metadata.get('spell_id'),
            'name_zh': metadata.get('name_zh') or '',
            'display_name': metadata.get('name_zh') or token.replace('_', ' ').title(),
            'description_zh': metadata.get('description_zh') or '',
            'display_description': metadata.get('description_zh') or '',
            'tree_type': 'omnium',
            'source': 'simc_rune_token',
        })
    return entries


def _secondary_stat_detail(rating, per_percent, coefficient=1):
    percent = None
    if rating is not None and per_percent:
        percent = round(rating / per_percent * coefficient, 2)
    return {'rating': rating, 'percent': percent}


CRAFTED_STAT_LABELS = {'32': '精通', '36': '全能', '40': '暴击', '49': '急速'}


def _comment_item_hint(line):
    match = re.match(r'^#\s*(.+?)\s*\((\d+)\)\s*$', line)
    return (match.group(1), _number(match.group(2))) if match else ('', None)


def _parse_professions(raw_value):
    result = {}
    for entry in raw_value.split('/'):
        name, _, level = entry.partition('=')
        if name and _number(level) is not None:
            result[name.strip()] = _number(level)
    return result


def _parse_talent_string_entries(raw_value):
    entries = []
    for token in str(raw_value or '').split('/'):
        match = re.fullmatch(r's?(\d+):(\d+)', token.strip(), re.IGNORECASE)
        if match:
            entries.append({'spell_id': int(match.group(1)), 'rank': int(match.group(2))})
    return entries


def _parse_temporary_enchants(raw_value):
    result = {}
    for token in str(raw_value or '').split('/'):
        slot, separator, enchant = token.strip().partition(':')
        if separator and slot and enchant:
            result[slot] = enchant
    return result


def _enrich_player_detail(detail):
    raw_fields = detail.get('raw_fields') or {}
    talents = detail.get('talents') or {}
    detail['consumables'] = {
        'flask': raw_fields.get('flask', ''),
        'potion': raw_fields.get('potion', ''),
        'food': raw_fields.get('food', ''),
        'augmentation': raw_fields.get('augmentation', ''),
        'temporary_enchant': _parse_temporary_enchants(raw_fields.get('temporary_enchant', '')),
    }
    detail['consumable_details'] = {
        key: simc_consumable_option(value)
        for key, value in detail['consumables'].items()
        if key != 'temporary_enchant' and value
    }
    detail['consumable_details']['temporary_enchant'] = {
        slot: simc_consumable_option(value)
        for slot, value in detail['consumables']['temporary_enchant'].items() if value
    }
    values = {
        'talents': talents.get('build_code', ''),
        'class_talents': raw_fields.get('class_talents', ''),
        'spec_talents': raw_fields.get('spec_talents', ''),
        'hero_talents': raw_fields.get('hero_talents', ''),
    }
    detail['talent_strings'] = {
        key: {'value': value, 'entries': _parse_talent_string_entries(value)}
        for key, value in values.items() if value
    }
    return _enrich_omnium_talents(detail)


def parse_manual_player_config(player_equipment, spec, *, use_ptr=False, game_build=''):
    """Parse an exported SimC player block without fetching external data.

    The exporter puts the authoritative equipped items before ``### Gear from Bags``;
    commented bag/reward alternatives are intentionally excluded.
    """
    requested_spec = str(spec or '').strip().lower()
    parsed = {
        'identity': {'name': '', 'class_name': SPEC_CLASS.get(requested_spec, ''), 'spec': requested_spec,
                     'race': '', 'level': None, 'region': '', 'realm': '', 'role': '', 'professions': {}},
        'talents': {'build_code': '', 'saved_loadouts': []}, 'omnium_talents': [],
        'equipment': [], 'stats': {'primary': {}, 'secondary': {}}, 'raw_fields': {}, 'missing_fields': [],
    }
    item_ids, enchantment_ids, equipment_rows = set(), set(), []
    item_hint, in_bag_section, saved_loadout = ('', None), False, None
    for raw_line in str(player_equipment or '').splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith('### Gear from Bags') or line.startswith('### Weekly Reward Choices'):
            in_bag_section = True
            continue
        if line.startswith('#'):
            label = line[1:].strip()
            if label.startswith('Saved Loadout:'):
                saved_loadout = {'name': label.partition(':')[2].strip(), 'build_code': ''}
                parsed['talents']['saved_loadouts'].append(saved_loadout)
                continue
            if label.startswith('talents=') and saved_loadout is not None:
                saved_loadout['build_code'] = label.partition('=')[2].strip()
                continue
            item_hint = _comment_item_hint(line)
            continue
        if in_bag_section:
            continue
        key, raw_value, values = _parse_line(line)
        if not key:
            continue
        if re.match(r'^([a-z_]+)$', key) and raw_value.startswith('"') and raw_value.endswith('"'):
            parsed['identity']['class_name'], parsed['identity']['name'] = key, raw_value[1:-1]
        elif key in ('spec', 'race', 'region', 'role'):
            parsed['identity'][key] = raw_value
        elif key in ('server', 'realm'):
            parsed['identity']['realm'] = raw_value
        elif key == 'level':
            parsed['identity']['level'] = _number(raw_value)
        elif key == 'professions':
            parsed['identity']['professions'] = _parse_professions(raw_value)
        elif key in ('talents', 'talent'):
            if saved_loadout is not None:
                saved_loadout['build_code'] = raw_value
            else:
                parsed['talents']['build_code'] = raw_value
        elif key == 'omnium_talents':
            parsed['omnium_talents'] = _parse_omnium_talents(raw_value)
        elif key in EQUIPMENT_SLOTS or key in EQUIPMENT_SLOT_ALIASES:
            canonical_slot = EQUIPMENT_SLOT_ALIASES.get(key, key)
            if _number(values.get('id')):
                item_ids.add(_number(values.get('id')))
            if _number(values.get('enchant_id')):
                enchantment_ids.add(_number(values.get('enchant_id')))
            for gem_field in ('gem_id', 'gems'):
                for gem_id in re.split(r'[/;:]', values.get(gem_field, '')):
                    if _number(gem_id): item_ids.add(_number(gem_id))
            equipment_rows.append((canonical_slot, values, raw_value, item_hint))
        else:
            parsed['raw_fields'][key] = raw_value
        item_hint = ('', None)

    snapshot_rows = list(
        WowItemSnapshot.objects.filter(
            Q(item_id__in=item_ids | enchantment_ids) | Q(enchantment_id__in=enchantment_ids)
        ).order_by('-updated_at', '-item_id')
    )
    snapshots = {int(row.item_id): row for row in snapshot_rows}
    enchantment_snapshots = {}
    for row in snapshot_rows:
        if int(row.enchantment_id or 0) > 0:
            enchantment_snapshots.setdefault(int(row.enchantment_id), row)
    requests = [
        {
            'item_id': values.get('id'),
            'item_level': hint[1] or values.get('ilevel') or values.get('item_level'),
            'bonus_ids': values.get('bonus_id') or values.get('bonus_ids') or '',
            'class_name': parsed['identity'].get('class_name'),
            'spec_name': parsed['identity'].get('spec'),
        }
        for _slot, values, _raw_value, hint in equipment_rows
    ]
    if game_build:
        for request in requests:
            request['game_build'] = game_build
    ptr_items = enchant_catalog = None
    if use_ptr:
        parsed['is_ptr'] = True
        actor = parsed['identity']
        identity = canonical_class_spec(actor.get('class_name'), actor.get('spec'))
        for request in requests:
            if identity:
                request['class_name'], request['spec_name'] = identity
            # 实穿档没有精确变体时，由配装器标明参考档及其实际装等。
            request['allow_default_variant'] = True
        enchant_catalog = load_enchantment_catalog(enchantment_ids, data_branch='ptr')
        extras = item_ids - {_number(row['item_id']) for row in requests}
        extras.update(row.item_id for row in enchantment_snapshots.values())
        extras.update(row['item_id'] for row in enchant_catalog.values() if row.get('item_id'))
        requests.extend({'item_id': ident} for ident in sorted(extras))
        metadata = load_item_tooltip_metadata([dict(row, is_ptr=True, include_variant_name=True) for row in requests], aggregate_branch='ptr')
        for item in metadata:
            _ptr_item_name(item, snapshots)
            if game_build and not item.get('icon_url') and (snapshot := snapshots.get(item['id'])):
                # 历史报告可能没有匹配装等的变体，仅从同一物品的 PTR 档补图。
                from botend.services.site_image_assets import published_image_url
                from botend.services.wow_item_icon_asset import ptr2_tooltip_icon_source
                from botend.templatetags.wow_tags import wow_icon_oss_url
                facts = (snapshot.metadata or {}).get('branch_display', {}).get('ptr', {})
                icon = str(facts.get('icon') or '')
                if icon:
                    item['icon_url'] = published_image_url(ptr2_tooltip_icon_source(icon)) or wow_icon_oss_url(icon)
        equipment_metadata = metadata[:len(equipment_rows)]
        ptr_items = {item['id']: item for item in metadata}
    else:
        equipment_metadata = load_item_tooltip_metadata(requests)
    for (slot, values, raw_value, hint), item in zip(equipment_rows, equipment_metadata):
        if hint[0] and item['display_name'].startswith('#'):
            item['display_name'], item['export_name'] = hint[0], hint[0]
        enchant = _enchant_meta(values.get('enchant_id'), snapshots, enchantment_snapshots, ptr_items, enchant_catalog) if values.get('enchant_id') else None
        gem_ids = [
            gem_id
            for gem_field in ('gem_id', 'gems')
            for gem_id in re.split(r'[/;:]', values.get(gem_field, ''))
            if gem_id
        ]
        crafted = [CRAFTED_STAT_LABELS.get(value, value) for value in re.split(r'[/;:]', values.get('crafted_stats', '')) if value]
        item_level = hint[1] or _number(values.get('ilevel') or values.get('item_level'))
        parsed['equipment'].append({
            **item, 'item_id': item['id'], 'slot': slot, 'slot_label': SLOT_LABELS[slot], 'item_level': item_level,
            'enchant': enchant, 'gems': [_item_meta(gem_id, snapshots, ptr_items) for gem_id in gem_ids],
            'bonus_ids': [value for value in re.split(r'[/;:]', values.get('bonus_id', '') or values.get('bonus_ids', '')) if value],
            'content_tuning': values.get('content_tuning', ''), 'crafted_stats': crafted,
            'crafting_quality': _number(values.get('crafting_quality')), 'raw_value': raw_value,
        })
    for stat in PRIMARY:
        value = _number(parsed['raw_fields'].get(stat))
        if value is not None: parsed['stats']['primary'][stat] = value
    return _enrich_player_detail(parsed)


def parse_manual_simc_candidates(player_equipment):
    """Return replaceable candidates from the semantic SimC Profile split."""
    parsed = parse_simc_player_profile(player_equipment)
    return {
        'base_talent': parsed['profile']['talents']['build_code'],
        'gear_candidates': parsed['candidates']['gear'],
        'talent_candidates': parsed['candidates']['talents'],
    }


def parse_simc_player_profile(player_equipment, *, use_ptr=False):
    """Split one SimC export into the current profile and replaceable extras.

    The equipped player block is the ordinary-simulation baseline. Everything
    under exporter sections or saved-loadout comments is auxiliary candidate
    data, not another complete Profile.
    """
    text = str(player_equipment or '')
    baseline_lines = []
    section = ''
    gear_candidates = []
    talent_candidates = []
    hint_name, hint_level = '', None
    saved_loadout = ''
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith('### Gear from Bags'):
            section = 'bags'
            saved_loadout = ''
            continue
        if line.startswith('### Weekly Reward Choices'):
            section = 'weekly_reward'
            saved_loadout = ''
            continue
        if line.startswith('### '):
            section = 'extra'
            saved_loadout = ''
            continue
        if line.startswith('# Saved Loadout:'):
            saved_loadout = line.partition(':')[2].strip()
            talent_candidates.append({'name': saved_loadout, 'talent': '', 'source': 'saved_loadout'})
            continue
        if line.startswith('# talents=') and saved_loadout:
            talent = line.partition('=')[2].strip()
            if talent:
                talent_candidates[-1]['talent'] = talent
            continue
        if section:
            if line.startswith('#'):
                parsed_hint = _comment_item_hint(line)
                if parsed_hint[0]:
                    hint_name, hint_level = parsed_hint
                    continue
            candidate_line = line[1:].strip() if line.startswith('#') else line
            key, raw_value, values = _parse_line(candidate_line)
            if key in EQUIPMENT_SLOTS or key in EQUIPMENT_SLOT_ALIASES:
                item_id = _number(values.get('id'))
                if item_id:
                    gear_candidates.append({
                        'slot': EQUIPMENT_SLOT_ALIASES.get(key, key),
                        'item_id': item_id, 'source': section,
                        'raw_value': raw_value, 'name': hint_name,
                        'item_level': hint_level or _number(values.get('ilevel') or values.get('item_level')),
                        'bonus_ids': _split_ints(values.get('bonus_id') or values.get('bonus_ids')),
                        'crafted_stats': _split_ints(values.get('crafted_stats')),
                        'crafting_quality': _number(values.get('crafting_quality')) or 0,
                        'gem_ids': _split_ints(values.get('gem_id') or values.get('gems')),
                        'enchant_id': _number(values.get('enchant_id') or values.get('enchant')) or 0,
                    })
            hint_name, hint_level = '', None
            continue
        baseline_lines.append(raw_line)

    baseline = '\n'.join(baseline_lines).strip()
    current = parse_manual_player_config(baseline, '', use_ptr=use_ptr)
    current['raw_player_block'] = baseline
    return {
        'profile': current,
        'candidates': {'gear': gear_candidates, 'talents': [row for row in talent_candidates if row['talent']]},
    }


def build_player_config_detail(mode, spec, player_equipment='', battlenet_region='', battlenet_realm='', battlenet_character='',
                               talent='', gear_strength=None, gear_crit=None, gear_haste=None, gear_mastery=None, gear_versatility=None,
                               use_ptr=None):
    """Return a serializable player detail object without any external request."""
    mode = 'manual_equipment' if mode == 'equipment' else mode
    if mode == 'battlenet':
        if player_equipment.strip():
            detail = parse_manual_player_config(player_equipment, spec, use_ptr=bool(use_ptr))
            detail['source'] = {'type': 'battlenet', 'label': 'Battle.net 冻结角色快照'}
            detail['identity']['region'] = battlenet_region
            detail['identity']['realm'] = battlenet_realm
            detail['talents']['build_code'] = talent or detail['talents']['build_code']
            detail['stats'] = {
                'primary': {'strength': _number(gear_strength)},
                'secondary': {
                    stat: {'rating': _number(rating), 'pct': None}
                    for stat, rating in {
                        'crit': gear_crit, 'haste': gear_haste, 'mastery': gear_mastery,
                        'versatility': gear_versatility,
                    }.items()
                },
            }
            detail['missing_fields'] = []
            if not detail['equipment']:
                detail['missing_fields'].append('Battle.net 冻结快照未解析到装备槽位。')
            return _enrich_player_detail(detail)
        return _enrich_player_detail({
            'source': {'type': 'battlenet', 'label': 'Battle.net 历史角色标识（无快照）'},
            'identity': {'name': battlenet_character, 'class_name': SPEC_CLASS.get(spec, ''), 'spec': spec, 'race': '', 'level': None,
                         'region': battlenet_region, 'realm': battlenet_realm},
            'talents': {'build_code': talent or ''}, 'equipment': [], 'stats': {'primary': {}, 'secondary': {}}, 'raw_fields': {},
            'missing_fields': ['历史配置未保存角色装备快照；预览不会访问 Battle.net。请重新导入后使用。'],
        })

    if mode == 'attribute_only':
        detail = parse_manual_player_config(player_equipment, spec, use_ptr=bool(use_ptr))
        class_name = detail['identity']['class_name'] or SPEC_CLASS.get(spec, '')
        rule = SimcSecondaryStatRule.objects.filter(
            class_name=secondary_rule_class_key(class_name),
        ).first()
        mastery_spec = canonical_simc_profile_key(
            detail['identity']['spec'] or spec,
            class_name,
        )
        mastery = SimcMasteryCoefficient.objects.filter(spec=mastery_spec).first()
        conversion = {
            'crit': getattr(rule, 'crit_per_percent', None),
            'haste': getattr(rule, 'haste_per_percent', None),
            'mastery': getattr(rule, 'mastery_per_percent', None),
            'versatility': getattr(rule, 'versatility_per_percent', None),
        }
        ratings = {
            'crit': _number(gear_crit), 'haste': _number(gear_haste),
            'mastery': _number(gear_mastery), 'versatility': _number(gear_versatility),
        }
        mastery_coefficient = getattr(mastery, 'mastery_coefficient', 1) or 1
        detail['source'] = {'type': 'attribute_only', 'label': '冻结玩家基线与绿字覆盖'}
        detail['identity']['class_name'] = class_name
        detail['identity']['spec'] = detail['identity']['spec'] or spec
        detail['talents']['build_code'] = talent or detail['talents']['build_code']
        detail['stats'] = {
            'primary': {'strength': _number(gear_strength)}, 'secondary': {
                stat: _secondary_stat_detail(rating, conversion.get(stat), mastery_coefficient if stat == 'mastery' else 1)
                for stat, rating in ratings.items()
            },
        }
        detail['missing_fields'] = []
        if not player_equipment.strip():
            detail['missing_fields'].append('历史配置未保存冻结玩家装备基线；不能发起新的属性模拟。')
        elif not detail['equipment']:
            detail['missing_fields'].append('冻结玩家基线未解析到装备槽位。')
        return _enrich_player_detail(detail)

    semantic_profile = parse_simc_player_profile(player_equipment, use_ptr=bool(use_ptr))
    detail = semantic_profile['profile']
    if use_ptr is not None:
        detail['is_ptr'] = use_ptr
    detail['identity']['spec'] = detail['identity']['spec'] or spec
    detail['talents']['build_code'] = talent or detail['talents']['build_code']
    detail['source'] = {'type': 'manual_equipment', 'label': '手动 SimC 玩家配置'}
    detail['comparison_candidates'] = {
        'gear': semantic_profile['candidates']['gear'],
        'talents': semantic_profile['candidates']['talents'],
    }
    class_name = detail['identity']['class_name'] or SPEC_CLASS.get(spec, '')
    rule = SimcSecondaryStatRule.objects.filter(
        class_name=secondary_rule_class_key(class_name),
    ).first()
    mastery_spec = canonical_simc_profile_key(
        detail['identity']['spec'] or spec,
        class_name,
    )
    mastery = SimcMasteryCoefficient.objects.filter(spec=mastery_spec).first()
    conversion = {
        'crit': getattr(rule, 'crit_per_percent', None),
        'haste': getattr(rule, 'haste_per_percent', None),
        'mastery': getattr(rule, 'mastery_per_percent', None),
        'versatility': getattr(rule, 'versatility_per_percent', None),
    }
    mastery_coefficient = getattr(mastery, 'mastery_coefficient', 1) or 1
    for stat in SECONDARY:
        rating = _number(detail['raw_fields'].get(f'{stat}_rating'))
        detail['stats']['secondary'][stat] = _secondary_stat_detail(
            rating, conversion.get(stat), mastery_coefficient if stat == 'mastery' else 1
        )
    if not detail['identity']['name']:
        detail['missing_fields'].append('玩家块未提供角色名（例如 warrior="角色名"）。')
    if not detail['talents']['build_code']:
        detail['missing_fields'].append('玩家块未提供 talents= 天赋构筑码。')
    if not detail['equipment']:
        detail['missing_fields'].append('玩家块未解析到装备槽位。')
    return _enrich_player_detail(detail)

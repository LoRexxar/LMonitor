"""统一投影装备名称、图标、属性、效果、来源与 Tooltip。"""
from __future__ import annotations

import hashlib
import json
import re
from copy import copy
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from django.db.models import Exists, OuterRef

from botend.constants.wow import localize_gear_source
from botend.models import SeasonMeta, WowItemSnapshot, WowItemVariantSnapshot
from botend.services.gear_builder_tier_sources import tier_set_sources
from botend.services.wow_item_text import (
    EFFECT_PREFIX, ENHANCEMENTS, STAT_NAMES, separate_item_text,
)


STAT_LABELS = {
    'strength': '力量', 'agility': '敏捷', 'intellect': '智力', 'stamina': '耐力',
    'armor': '护甲', 'bonus_armor': '额外护甲', 'crit': '暴击', 'haste': '急速',
    'mastery': '精通', 'versatility': '全能', 'leech': '吸血',
    'avoidance': '闪避', 'speed': '速度', 'weapon_dps': '武器秒伤', 'weapon_speed': '武器速度',
    'min_damage': '最低伤害', 'max_damage': '最高伤害',
    'stragiint': '力量／敏捷／智力', 'agiint': '敏捷／智力',
    'stragi': '力量／敏捷', 'strint': '力量／智力',
    'random_stat_1': '随机属性1',
}
LAYOUT_STAT_ALIASES = {
    'random_stat_1': ('随机属性1', 'Random Stat 1'),
    'bonus_armor': ('额外护甲', 'Bonus Armor'),
    'weapon_dps': ('武器秒伤', 'Damage Per Second'),
    'weapon_speed': ('武器速度', 'Speed'),
    'min_damage': ('最低伤害',),
    'max_damage': ('最高伤害',),
    'stragiint': ('力量', '敏捷', '智力', 'Strength', 'Agility', 'Intellect'),
    'agiint': ('敏捷', '智力', 'Agility', 'Intellect'),
    'stragi': ('力量', '敏捷', 'Strength', 'Agility'),
    'strint': ('力量', '智力', 'Strength', 'Intellect'),
}
LAYOUT_STATIC_BOUNDARY = re.compile(
    r'^(?:["“”‘’「『]|装备唯一|Unique-Equipped|拾取后绑定|Binds\b|'
    r'史诗钥石|Mythic Keystone|升级\s*[:：]|Upgrade\s*[:：]|需要|Requires\b|'
    r'耐久|Durability\b|售价|Sell Price\b|掉落于|Dropped by\b|'
    r'来源\s*[:：]|Source\s*[:：]|职业\s*[:：]|Classes?\s*[:：]|'
    r'种族\s*[:：]|Races?\s*[:：]|插槽|Socket\b)',
    re.I,
)
EQUIPMENT_TYPES = {
    WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT,
    WowItemVariantSnapshot.TYPE_CRAFTED_EQUIPMENT,
}
PRIMARY_STAT_KEYS = {'strength', 'agility', 'intellect'}
PRIMARY_STAT_GROUPS = {
    'stragiint': {'strength', 'agility', 'intellect'},
    'stragi': {'strength', 'agility'},
    'agiint': {'agility', 'intellect'},
    'strint': {'strength', 'intellect'},
}
INTELLECT_SPECS = {
    'paladin_holy', 'priest_discipline', 'priest_holy', 'priest_shadow',
    'shaman_elemental', 'shaman_restoration', 'mage_arcane', 'mage_fire', 'mage_frost',
    'warlock_affliction', 'warlock_demonology', 'warlock_destruction',
    'monk_mistweaver', 'druid_balance', 'druid_restoration',
    'demonhunter_devourer',
    'evoker_devastation', 'evoker_preservation', 'evoker_augmentation',
}
AGILITY_CLASSES = {'hunter', 'rogue', 'demonhunter'}
AGILITY_SPECS = {
    'shaman_enhancement', 'monk_brewmaster', 'monk_windwalker',
    'druid_feral', 'druid_guardian',
}


def _positive_int(value):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 0
    return parsed if parsed > 0 else 0


def _number(value):
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return 0
    return int(parsed) if parsed.is_integer() else parsed


def _normalize_stats(raw):
    raw = raw if isinstance(raw, dict) else {}
    result = {}
    for key, value in raw.items():
        if key in STAT_LABELS:
            parsed = value.get('rating', value.get('value', 0)) if isinstance(value, dict) else value
            parsed = _number(parsed)
            if parsed:
                result[key] = parsed
    for group_name in ('primary', 'secondary', 'tertiary', 'weapon'):
        group = raw.get(group_name)
        if isinstance(group, dict):
            result.update(_normalize_stats(group))
    return result


def _primary_stat_for_identity(*, primary_stat='', spec_key='', class_name='', spec_name=''):
    explicit = str(primary_stat or '').strip().casefold()
    if explicit in PRIMARY_STAT_KEYS:
        return explicit
    normalized_class = ''.join(ch for ch in str(class_name or '').casefold() if ch.isalnum())
    normalized_spec = ''.join(ch for ch in str(spec_name or '').casefold() if ch.isalnum())
    normalized_key = str(spec_key or '').strip().casefold().replace('-', '_').replace(' ', '_')
    if not normalized_class and '_' in normalized_key:
        normalized_class = normalized_key.partition('_')[0]
    if not normalized_key and normalized_class:
        normalized_key = f'{normalized_class}_{normalized_spec}' if normalized_spec else normalized_class
    if normalized_key in INTELLECT_SPECS:
        return 'intellect'
    if normalized_class in AGILITY_CLASSES or normalized_key in AGILITY_SPECS:
        return 'agility'
    return 'strength' if normalized_key or normalized_class else ''


def _effect_text(effect):
    if isinstance(effect, str):
        return effect.strip()
    if not isinstance(effect, dict):
        return ''
    return str(
        effect.get('description_zh') or effect.get('description')
        or effect.get('name_zh') or effect.get('name') or ''
    ).strip()


def _rows(value):
    if value in (None, ''):
        return []
    return list(value) if isinstance(value, (tuple, list, set)) else [value]


def _format_number(value):
    parsed = _number(value)
    if isinstance(parsed, int):
        return f'{parsed:,}'
    # Preserve stored decimal precision rather than round a weapon value.
    return format(Decimal(str(parsed)), ',f').rstrip('0').rstrip('.')


def _source_text(source):
    if isinstance(source, str):
        return source.strip()
    if not isinstance(source, dict):
        return ''
    row = localize_gear_source(source)
    source_type = str(row.get('type_zh') or row.get('type') or '').strip()
    instance = str(row.get('instance_zh') or row.get('instance') or '').strip()
    encounter = str(
        row.get('encounter_zh') or row.get('boss_zh')
        or row.get('encounter') or row.get('boss') or ''
    ).strip()
    profession = str(row.get('profession_zh') or row.get('profession') or '').strip()
    difficulty = str(row.get('difficulty_zh') or row.get('difficulty') or '').strip()
    return ' · '.join(
        value for value in (source_type, instance, encounter, difficulty, profession) if value
    )


def _stat_alias_matches(line, keys):
    folded = line.casefold()
    matches = []
    for key in keys:
        aliases = (*STAT_NAMES.get(key, ()), *LAYOUT_STAT_ALIASES.get(key, ()))
        lengths = [len(alias) for alias in aliases if alias.casefold() in folded]
        if lengths:
            matches.append((max(lengths), key))
    return matches


def _is_source_stat_row(line):
    """Only standalone numeric stat rows qualify; prose mentioning stats does not."""
    value = str(line or '').strip().strip('()[]')
    if re.fullmatch(r'[\d,.]+\s*-\s*[\d,.]+\s*(?:damage|伤害)', value, re.I):
        return True
    if re.fullmatch(r'[\d,.]+\s*(?:damage per second|每秒伤害|武器秒伤)', value, re.I):
        return True
    match = re.fullmatch(r'\+?\s*[\d,.]+\s*(?:点\s*)?(?P<labels>.+)', value)
    if not match:
        return False
    remainder = match.group('labels').strip().strip('()[]')
    aliases = sorted(
        {alias for names in (*STAT_NAMES.values(), *LAYOUT_STAT_ALIASES.values()) for alias in names},
        key=len,
        reverse=True,
    )
    for alias in aliases:
        remainder = re.sub(re.escape(alias), '', remainder, flags=re.I)
    remainder = re.sub(r'\b(?:or|and)\b|[\s或和与及、,/&+／]+', '', remainder, flags=re.I)
    return not remainder


def _source_stat_keys(line):
    """Classify a source tooltip stat row independently of current variant values."""
    if not _is_source_stat_row(line):
        return []
    folded = line.casefold()
    if any(token in folded for token in ('damage per second', '每秒伤害', '武器秒伤')):
        return ['weapon_dps']
    if 'damage' in folded or '伤害' in line:
        return ['min_damage', 'max_damage']
    return [key for _length, key in _stat_alias_matches(line, (*STAT_NAMES, *LAYOUT_STAT_ALIASES))]


def _layout_stat_keys(line, remaining_keys):
    matches = _stat_alias_matches(line, remaining_keys)
    if not matches:
        return []
    longest = max(length for length, _key in matches)
    return [key for length, key in matches if length == longest]


def _layout_text_shape(line):
    value = re.sub(r'[\W\d_]+', '', str(line or '').casefold())
    return re.sub(r'^(?:装备|使用|被动|效果|equip|use|passive|effect)', '', value)


def _consume_layout_shape(shape_parts, line):
    """Consume one source line across current effect shapes despite line-wrap differences."""
    remaining = list(shape_parts)
    source_shape = _layout_text_shape(line)
    if not source_shape:
        return None
    while source_shape and remaining:
        current_shape = remaining[0]
        if current_shape.startswith(source_shape):
            suffix = current_shape[len(source_shape):]
            if suffix:
                remaining[0] = suffix
            else:
                remaining.pop(0)
            source_shape = ''
        elif source_shape.startswith(current_shape):
            source_shape = source_shape[len(current_shape):]
            remaining.pop(0)
        else:
            return None
    return remaining if not source_shape else None


def _clean_layout_text(text, names=()):
    """只清除目录噪声并保留槽位、类型、换行和原始布局顺序。"""
    value = str(text or '').replace('\r\n', '\n').replace('\r', '\n')
    value = re.sub(r'(?:物品等级|Item Level)\s*[:：]?\s*[\d,.]+', '', value, flags=re.I)
    value = re.sub(
        r'(?:最大叠加|最大堆叠|Max(?:imum)? Stack(?: Size)?)\s*[:：]?\s*[\d,]+',
        '', value, flags=re.I,
    )
    value = re.sub(
        r'(?:售价|Sell Price)\s*[:：]?\s*(?:[\d,.]+\s*(?:金币?|银币?|铜币?|gold|silver|copper)?\s*)+',
        '', value, flags=re.I,
    ).strip()
    for name in filter(None, names):
        value = re.sub(r'^' + re.escape(str(name)) + r'(?:\s+|$)', '', value).strip()
    return value


def _clean_layout_line(line):
    value = str(line or '').strip()
    if not value:
        return ''
    if re.fullmatch(r'(?:物品等级|Item Level)\s*[:：]?\s*[\d,.]+', value, re.I):
        return ''
    if re.fullmatch(
        r'(?:售价|Sell Price)\s*[:：]?\s*(?:[\d,.]+\s*(?:金币?|银币?|铜币?|gold|silver|copper)?\s*)+',
        value,
        re.I,
    ):
        return ''
    return value


def _layout_detail_lines(layout, stats, effect_groups, fallback):
    """Replace source stat/effect rows in place, retaining per-item tooltip order."""
    normalized_stats = _normalize_stats(stats)
    remaining_keys = list(normalized_stats)
    ordered_stat_keys = []
    rows = []
    effect_index = 0
    pending_effect_shapes = []
    in_source_effect_block = False
    last_effect_index = None
    last_stat_index = None

    raw_layout = str(layout or '').replace('\r\n', '\n').replace('\r', '\n')
    layout_lines = raw_layout.split('\n') if raw_layout.strip() else []
    for raw_line in layout_lines:
        line = _clean_layout_line(raw_line)
        if not line:
            if in_source_effect_block and not str(raw_line or '').strip():
                in_source_effect_block = False
                pending_effect_shapes = []
            continue
        if pending_effect_shapes:
            consumed_shapes = _consume_layout_shape(pending_effect_shapes, line)
            if consumed_shapes is not None:
                pending_effect_shapes = consumed_shapes
                continue
            pending_effect_shapes = []
        if EFFECT_PREFIX.match(line):
            if effect_index < len(effect_groups):
                group = effect_groups[effect_index]
                rows.extend(group)
                group_shapes = [shape for shape in map(_layout_text_shape, group) if shape]
                consumed_shapes = _consume_layout_shape(group_shapes, line)
                pending_effect_shapes = (
                    consumed_shapes if consumed_shapes is not None else group_shapes[1:]
                )
                last_effect_index = len(rows)
                effect_index += 1
            in_source_effect_block = True
            continue
        if in_source_effect_block:
            if not (_is_source_stat_row(line) or LAYOUT_STATIC_BOUNDARY.match(line)):
                continue
            in_source_effect_block = False
        source_keys = _source_stat_keys(line)
        if source_keys:
            for key in _layout_stat_keys(line, remaining_keys):
                rows.append(f'+{_format_number(normalized_stats[key])} {STAT_LABELS.get(key, key)}')
                remaining_keys.remove(key)
                ordered_stat_keys.append(key)
            last_stat_index = len(rows)
            continue
        rows.append(line)

    remaining_stat_lines = [
        f'+{_format_number(normalized_stats[key])} {STAT_LABELS.get(key, key)}'
        for key in remaining_keys
    ]
    if remaining_stat_lines:
        insert_at = last_stat_index if last_stat_index is not None else 0
        rows[insert_at:insert_at] = remaining_stat_lines
        ordered_stat_keys.extend(remaining_keys)
        if last_effect_index is not None and insert_at <= last_effect_index:
            last_effect_index += len(remaining_stat_lines)
        last_stat_index = insert_at + len(remaining_stat_lines)

    remaining_effect_lines = [
        line
        for group in effect_groups[effect_index:]
        for line in group
    ]
    if remaining_effect_lines:
        insert_at = last_effect_index if last_effect_index is not None else (last_stat_index or 0)
        rows[insert_at:insert_at] = remaining_effect_lines

    if not layout_lines and fallback:
        rows.extend(
            line.strip()
            for line in str(fallback).replace('\r\n', '\n').replace('\r', '\n').split('\n')
            if line.strip()
        )
    return rows, ordered_stat_keys


def _tooltip_text(*, item_level=0, stats=None, effects=None, sources=None, fallback='', layout=''):
    lines = []
    if _positive_int(item_level):
        lines.append(f'物品等级 {_positive_int(item_level)}')
    effect_groups = [
        [line.strip() for line in re.split(r'\n|\s+·\s+', _effect_text(effect).replace('\r\n', '\n')) if line.strip()]
        for effect in _rows(effects)
    ]
    effect_groups = [group for group in effect_groups if group]
    detail_lines, _ordered_stat_keys = _layout_detail_lines(layout, stats, effect_groups, fallback)
    lines.extend(detail_lines)
    source_lines = []
    for source in _rows(sources):
        text = _source_text(source)
        if text and text not in source_lines:
            source_lines.append(text)
    if source_lines:
        lines.append(f'来源：{"；".join(source_lines[:2])}')
    seen = set()
    return '\n'.join(line for line in lines if not (line.casefold() in seen or seen.add(line.casefold())))


def _native_journal_variant(variant):
    """An imported native snapshot's explicit [] is not a generic missing effect.

    Only the dedicated Journal importer owns this provenance contract. Its empty
    effects projection is authoritative, unlike an ordinary catalog variant. The
    native ItemSparse envelope binds that snapshot to the actual source item.
    """
    if variant is None:
        return False
    metadata = variant.metadata if isinstance(variant.metadata, dict) else {}
    drop = metadata.get('difficulty_drop')
    source = metadata.get('tooltip_source')
    if not isinstance(drop, dict) or not isinstance(source, dict):
        return False
    if (type(drop.get('schema')) is not int or drop['schema'] != 1
            or drop.get('provider') != 'wago' or source.get('provider') != 'wowhead'
            or not re.fullmatch(r'[a-f0-9]{64}', str(source.get('response_sha256') or ''))
            or not str(variant.variant_key).startswith('journal-difficulty:')
            or source.get('game_build') != variant.game_build
            or metadata.get('data_branch') != variant.data_branch):
        return False
    context = {key: drop.get(key) for key in DIFFICULTY_CONTEXT_FIELDS[:3]}
    context['difficulty_rule_build'] = drop.get('rule_build')
    if _difficulty_variant([variant], context, variant.item.item_id) is None:
        return False
    try:
        url = urlsplit(source.get('url', ''))
        query = parse_qs(url.query, keep_blank_values=True)
        env = {'retail': '1', 'ptr': '10'}.get(variant.data_branch)
        bonuses = query.get('bonus', [])
        requested = [int(n) for n in bonuses[0].split(':')] if len(bonuses) == 1 else []
        if (url.scheme != 'https' or url.netloc != 'nether.wowhead.com'
                or url.path != f'/tooltip/item/{variant.item.item_id}' or url.fragment
                or env is None or query.get('dataEnv') != [env] or source.get('data_env') != env
                or any(k not in ('bonus', 'dataEnv', 'locale') or len(v) != 1 for k, v in query.items())
                or len(requested) != len(set(requested)) or set(requested) != set(variant.bonus_ids)):
            return False
        for envelope in metadata.get('difficulty_rule_evidence', []):
            if (envelope.get('table') != 'ItemSparse' or envelope.get('provider') != 'wago'
                    or envelope.get('build') != drop['rule_build']
                    or envelope.get('filter') != {'ID': variant.item.item_id}
                    or envelope.get('total') != 1):
                continue
            rows = envelope.get('rows')
            if (not isinstance(rows, list) or len(rows) != 1
                    or rows[0].get('ID') != variant.item.item_id
                    or type(rows[0].get('InventoryType')) is not int
                    or rows[0]['InventoryType'] <= 0):
                continue
            native_url = urlsplit(envelope.get('url', ''))
            if native_url.scheme != 'https' or native_url.netloc != 'wago.tools':
                continue
            digest = hashlib.sha256(json.dumps(
                {k: envelope[k] for k in ('build', 'table', 'filter', 'rows', 'total')},
                sort_keys=True, separators=(',', ':'), allow_nan=False,
            ).encode()).hexdigest()
            if digest == envelope.get('source_sha256'):
                return True
    except (TypeError, ValueError, KeyError, AttributeError):
        return False
    return False


def item_display_metadata(
    item_id, snapshot=None, *, item_level=0, variant=None, stats=None, effects=None,
    sources=None, icon_size='small', primary_stat='',
    game_build='', is_ptr=None, frozen_identity=None, legacy_identity=False,
    strict_difficulty=False, data_branch='', strict_variant=False, rank_effects_verified=False,
    observed_equipment=False,
):
    """返回三个装备入口共同消费的稳定展示契约。"""
    from botend.services.wow_item_identity import (
        ItemIdentityUnavailable, has_identity_store, resolve_display_identity,
        variant_identity, project_item_identity,
    )
    identity = frozen_identity or getattr(snapshot, '_resolved_identity', None)
    from botend.services.wow_data_branch import branch_item, item_display_icon_url, variant_branch
    central_snapshot = snapshot
    effect_branch = data_branch or (variant_branch(variant) if variant is not None else 'ptr' if is_ptr else 'retail')
    observed_variant_without_identity = False
    if snapshot and variant is not None and not identity:
        projected = branch_item(snapshot, variant_branch(variant))
        if projected is not snapshot:
            if observed_equipment and type(is_ptr) is bool and has_identity_store(snapshot):
                try:
                    resolve_display_identity(snapshot, is_ptr=is_ptr)
                except ItemIdentityUnavailable:
                    # 分支变体已核实，只展示该变体的数值与明确属于本分支的名称、图标。
                    fields = snapshot.metadata['branch_display'][effect_branch]
                    projected = _observed_item_label(snapshot, fields)
                    strict_variant = observed_variant_without_identity = True
            snapshot, legacy_identity = projected, True
    if snapshot and not identity and not legacy_identity and has_identity_store(snapshot):
        if variant is not None and (not observed_equipment or type(is_ptr) is not bool):
            identity = variant_identity(snapshot, variant)
        elif variant is not None or game_build or type(is_ptr) is bool:
            identity = resolve_display_identity(snapshot, game_build=game_build, is_ptr=is_ptr)
    if identity:
        snapshot = project_item_identity(snapshot, identity)
        game_build = identity['game_build']
        if frozen_identity and variant is not None and variant.game_build != game_build:
            variant = None
            stats = effects = sources = None
    elif snapshot and variant is not None:
        from botend.services.wow_data_branch import branch_item, variant_branch
        snapshot = branch_item(snapshot, variant_branch(variant))
    normalized_id = _positive_int(item_id) or None
    has_structured_projection = variant is not None or stats is not None or effects is not None
    if variant is not None:
        item_level = _positive_int(item_level) or _positive_int(variant.item_level)
        stats = variant.stats_json if stats is None else stats
        if effects is None:
            from botend.services.journal_effect_supplement import supplemental_effects
            effects = supplemental_effects(variant)
        sources = variant.source_json if sources is None else sources
    name = (snapshot.name if snapshot else "") or ""
    name_zh = (snapshot.name_zh if snapshot else "") or ""
    description = (snapshot.description if snapshot else "") or ""
    description_zh = (snapshot.description_zh if snapshot else "") or ""
    snapshot_metadata = snapshot.metadata if snapshot and isinstance(snapshot.metadata, dict) else {}
    raw_descriptions = snapshot_metadata.get('raw_item_descriptions')
    if not description_zh.strip() and isinstance(raw_descriptions, dict):
        # 旧规范化可能清空展示字段；原始中文仍在数据库中时先按当前规则重新投影。
        description_zh = str(raw_descriptions.get('description_zh') or '')
    has_chinese_description = bool(description_zh.strip())
    from botend.services.wow_item_icon_asset import verified_item_icon_asset
    icon_asset = verified_item_icon_asset(snapshot)
    icon = icon_asset['value'] if icon_asset else (snapshot.icon if snapshot else "") or ""
    icon_url = item_display_icon_url(snapshot, icon_size)
    normalized_stats = _normalize_stats(stats)
    variant_metadata = (
        variant.metadata if variant is not None and isinstance(variant.metadata, dict) else {}
    )
    native_journal = _native_journal_variant(variant)
    from botend.services.wow_item_effects import resolve_effects
    if rank_effects_verified:
        # Do not retranslate a sealed rank using shared or historical definitions.
        effects_status = ('none' if not effects else 'localized' if all(e.get('description_zh') for e in effects)
                          else 'untranslated')
    else:
        shared_effects, effects_status = resolve_effects(
            central_snapshot, variant, branch=effect_branch, raw_effects=effects, item_id=normalized_id,
            known_empty=native_journal and not variant.effects_data,
            allow_reference=not strict_variant and not frozen_identity and variant is None and (
                not strict_difficulty or data_branch in ('retail', 'ptr', 'beta')),
        )
        effects = shared_effects
    if strict_variant or (strict_difficulty and native_journal):
        # Base descriptions describe a reference variant, not this exact drop.
        # Keep central names/icons, but never borrow its upgrade track or layout.
        description = description_zh = ''
        has_chinese_description = False
    tier_sources = None if strict_variant or (strict_difficulty and native_journal) else tier_set_sources(
        {**(snapshot.metadata or {}), **variant_metadata} if snapshot else variant_metadata,
        snapshot.slot_key if snapshot else '',
    )
    if tier_sources is not None:
        sources = tier_sources
    primary_values = (
        variant_metadata.get('primary_stat_values')
        if isinstance(variant_metadata.get('primary_stat_values'), dict) else {}
    )
    if primary_stat and (primary_values or variant_metadata.get('primary_stat_amount')):
        for key in PRIMARY_STAT_KEYS - {primary_stat}:
            normalized_stats.pop(key, None)
        primary_value = primary_values.get(primary_stat) or variant_metadata.get('primary_stat_amount')
        if _number(primary_value):
            normalized_stats[primary_stat] = _number(primary_value)
    elif not primary_stat and primary_values and not (
        normalized_stats.keys() & (PRIMARY_STAT_KEYS | PRIMARY_STAT_GROUPS.keys())
    ):
        # 无专精的目录展示使用组合主属性；候选互斥，不能逐项累计或猜不同值相等。
        options = {
            key: value for key, value in _normalize_stats(primary_values).items()
            if key in PRIMARY_STAT_KEYS and value > 0
        }
        if options and len(set(options.values())) == 1:
            key = next((key for key, members in PRIMARY_STAT_GROUPS.items()
                        if members == options.keys()), next(iter(options)))
            normalized_stats[key] = next(iter(options.values()))
    tooltip_layout = _clean_layout_text(
        description_zh.strip() or description.strip(),
        (name, name_zh),
    )
    separated = separate_item_text(
        description=description, description_zh=description_zh, effects=_rows(effects),
        stats=normalized_stats, metadata=variant_metadata, names=(name, name_zh),
        enhancement=bool(snapshot and snapshot.catalog_type in ENHANCEMENTS),
        recover_description_effects=not strict_variant and not strict_difficulty and (
            not has_structured_projection
            or bool(snapshot and snapshot.catalog_type in ENHANCEMENTS)
        ),
    )
    description, description_zh = separated['description'], separated['description_zh']
    normalized_effects = [text for text in (_effect_text(row) for row in separated['effects']) if text]
    normalized_sources = [text for text in (_source_text(row) for row in _rows(sources)) if text]
    # 语言选择依据源字段，不能把“中文清理后无独立说明”误判成“没有中文”。
    base_description = description_zh.strip() if has_chinese_description else description.strip()
    # 附魔的“使用”原文已分离为属性、特效和限制；再套装备布局会吞掉未映射属性说明。
    projection_layout = tooltip_layout if has_structured_projection and not (
        snapshot and snapshot.catalog_type == 'enchant'
    ) else ''
    _layout_rows, ordered_stat_keys = _layout_detail_lines(
        projection_layout, normalized_stats, [], base_description,
    )
    stat_lines = [
        f'+{_format_number(normalized_stats[key])} {STAT_LABELS.get(key, key)}'
        for key in ordered_stat_keys
    ]
    native_stat_only = bool(variant is not None and native_journal
                            and normalized_stats and variant.effects_data == [])
    expects_effect = bool(
        snapshot and (
            (snapshot.slot_key == 'trinket' and not native_stat_only)
            or snapshot.effect_refs
            or snapshot_metadata.get('requires_effect_mapping')
            or (not native_stat_only and any(prefix in base_description.casefold()
                for prefix in ('装备：', '使用：', 'equip:', 'use:')))
        )
    )
    tooltip = _tooltip_text(
        item_level=item_level,
        stats=normalized_stats,
        effects=normalized_effects,
        sources=sources,
        fallback=base_description,
        layout=projection_layout,
    )
    return {
        "id": normalized_id,
        "item_id": normalized_id,
        "name": name,
        "name_zh": name_zh,
        "display_name": name_zh or name or (f"#{normalized_id}" if normalized_id else "未知物品"),
        "description": description,
        "description_zh": description_zh,
        "localized_description": base_description,
        "display_description": tooltip,
        "tooltip": tooltip,
        "item_level": _positive_int(item_level) or None,
        "stats": normalized_stats,
        "stat_lines": stat_lines,
        "effects": normalized_effects,
        "effect_details": separated['effects'],
        "effects_status": effects_status,
        "text_schema_version": 2,
        "effects_missing": bool(snapshot and snapshot.catalog_type in ENHANCEMENTS and not normalized_effects and not normalized_stats),
        "sources": normalized_sources,
        "variant_id": getattr(variant, 'pk', None),
        "variant_key": str(getattr(variant, 'variant_key', '') or ''),
        "game_build": game_build or str(getattr(variant, 'game_build', '') or ''),
        "item_identity": identity,
        "identity_available": bool(identity),
        "stats_game_build": str(getattr(variant, 'game_build', '') or ''),
        "variant_metadata": variant_metadata,
        "data_branch": str(getattr(variant, 'data_branch', '') or ''),
        "tooltip_complete": bool(normalized_stats or normalized_effects) and not (
            expects_effect and not normalized_effects
        ),
        "icon": icon if not isinstance(icon, str) or not any(c in icon for c in "/\\?#:") else icon_url,
        "icon_url": icon_url,
        "quality": (snapshot.quality if snapshot else 0) or 0,
        "catalog_type": (snapshot.catalog_type if snapshot else "") or "",
        "inventory_type": (snapshot.inventory_type if snapshot else 0) or 0,
        "slot_key": (snapshot.slot_key if snapshot else "") or "",
        "item_class_id": (snapshot.item_class_id if snapshot else 0) or 0,
        "item_subclass_id": (snapshot.item_subclass_id if snapshot else 0) or 0,
        "journal_item": snapshot_metadata.get('journal_item') or {},
        "wowhead_url": (
            f"https://www.wowhead.com/{'ptr-2' if effect_branch == 'ptr' else 'cn'}/item={normalized_id}"
            if normalized_id else ""
        ),
        **({'variant_status': 'exact', 'quality': None, 'inventory_type': None,
            'item_class_id': None, 'item_subclass_id': None} if observed_variant_without_identity else {}),
    }


def _observed_item_label(snapshot, fields):
    from botend.services.wow_item_icon_asset import verified_item_icon_asset
    icon_asset = verified_item_icon_asset(snapshot)
    return WowItemSnapshot(item_id=snapshot.item_id, name=fields.get('name', ''),
                           name_zh=fields.get('name_zh', ''), icon=fields.get('icon', ''),
                           metadata={'display_facts': {'icon': icon_asset}} if icon_asset else {})


def _unresolved_observed_equipment(item_id, item_level, data_branch, snapshot):
    from botend.services.wow_item_identity import ItemIdentityUnavailable, resolve_display_identity

    reason = 'no_exact_variant'
    identity = None
    if snapshot is not None and data_branch in ('retail', 'ptr'):
        try:
            identity = resolve_display_identity(snapshot, is_ptr=data_branch == 'ptr')
        except ItemIdentityUnavailable:
            reason = 'missing_item_identity'
    label = None
    if snapshot is not None:
        # 名称和图标只采用分支事实、同分支身份或无分支冲突的旧资料。
        branches = (snapshot.metadata or {}).get('branch_display', {})
        names = identity or {}
        if not branches and reason == 'no_exact_variant' and not identity:
            names = {'name': snapshot.name, 'name_zh': snapshot.name_zh, 'icon': snapshot.icon}
        label = _observed_item_label(snapshot, {**names, **branches.get(data_branch, {})})
    display = item_display_metadata(item_id, label, item_level=item_level, data_branch=data_branch,
                                    strict_variant=True)
    tooltip = f"{display['tooltip']}\n装备资料未解析"
    display.update(data_branch=data_branch, variant_status='unresolved', variant_reason=reason,
                   tooltip=tooltip, display_description=tooltip, quality=None, inventory_type=None,
                   item_class_id=None, item_subclass_id=None)
    return display


def _request_values(request):
    if isinstance(request, dict):
        item_id = request.get('item_id', request.get('id'))
        item_level = request.get('item_level', request.get('ilevel'))
        bonus_ids = request.get('bonus_ids', request.get('bonus_id'))
        primary_stat = _primary_stat_for_identity(
            primary_stat=request.get('primary_stat'),
            spec_key=request.get('spec_key'),
            class_name=request.get('class_name'),
            spec_name=request.get('spec_name', request.get('spec')),
        )
        allow_default_variant = bool(request.get('allow_default_variant'))
        game_build = str(request.get('game_build') or '').strip()
        default_variant_order = str(
            request.get('default_variant_order') or 'highest'
        ).strip().casefold()
        require_complete_variant = bool(request.get('require_complete_variant'))
    else:
        values = list(request) if isinstance(request, (tuple, list)) else [request]
        item_id = values[0] if values else None
        item_level = values[1] if len(values) > 1 else None
        bonus_ids = values[2] if len(values) > 2 else None
        primary_stat = _primary_stat_for_identity(primary_stat=values[3] if len(values) > 3 else '')
        allow_default_variant = False
        game_build = ''
        default_variant_order = 'highest'
        require_complete_variant = False
    if isinstance(bonus_ids, str):
        bonus_ids = bonus_ids.replace(';', '/').replace(':', '/').split('/')
    elif not isinstance(bonus_ids, (tuple, list, set)):
        bonus_ids = [bonus_ids] if bonus_ids not in (None, '') else []
    return _positive_int(item_id), _positive_int(item_level), tuple(sorted({
        value for raw in (bonus_ids or []) for value in [_positive_int(raw)] if value
    })), primary_stat, allow_default_variant, game_build, default_variant_order, require_complete_variant


def _variant_score(variant, item_level, bonus_ids):
    variant_bonus_ids = {_positive_int(value) for value in (variant.bonus_ids or [])}
    requested_bonus_ids = set(bonus_ids)
    return (
        int(_positive_int(variant.item_level) == item_level) if item_level else 0,
        len(variant_bonus_ids.intersection(requested_bonus_ids)),
        int(variant.variant_type in EQUIPMENT_TYPES),
        _positive_int(variant.item_level),
        -int(variant.pk or 0),
    )


DIFFICULTY_CONTEXT_FIELDS = ('difficulty_id', 'item_context', 'instance_id', 'difficulty_rule_build')


def _difficulty_variant(candidates, context, item_id):
    """Select only a proven drop association; never score approximate bonus matches."""
    if any(type(context.get(key)) is not int or context[key] < (0 if key == 'item_context' else 1)
           for key in DIFFICULTY_CONTEXT_FIELDS[:3]):
        return None
    build = context.get('difficulty_rule_build')
    if not isinstance(build, str) or not build:
        return None
    matching = []
    for row in candidates:
        metadata = row.metadata if isinstance(row.metadata, dict) else {}
        drop = metadata.get('difficulty_drop')
        if not isinstance(drop, dict) or row.item.item_id != item_id:
            continue
        if (type(drop.get('schema')) is not int or drop['schema'] != 1
                or drop.get('provider') != 'wago'
                or type(drop.get('quality')) is not int or not 0 <= drop['quality'] <= 7
                or drop.get('rule_build') != build):
            continue
        if any(type(drop.get(key)) is not int or drop[key] != context[key]
               for key in DIFFICULTY_CONTEXT_FIELDS[:3]):
            continue
        bonuses = drop.get('bonus_ids')
        stored = row.bonus_ids
        if (not isinstance(bonuses, list) or not isinstance(stored, list)
                or any(type(value) is not int or value <= 0 for value in [*bonuses, *stored])
                or set(bonuses) != set(stored)):
            continue
        matching.append(row)
    # Duplicate evidence may agree; conflicting facts are explicitly unresolved.
    if not matching or any((row.item_level, row.stats_json, row.effects_data,
                            row.metadata, row.source_json, set(row.bonus_ids), row.game_build)
                           != (matching[0].item_level, matching[0].stats_json,
                               matching[0].effects_data, matching[0].metadata, matching[0].source_json,
                               set(matching[0].bonus_ids), matching[0].game_build) for row in matching[1:]):
        return None
    return min(matching, key=lambda row: row.pk)


def _active_item_catalog_season():
    """One active season/batch policy for display and dependency readers."""
    active = SeasonMeta.objects.filter(is_active=True).exclude(gear_batch_key='').annotate(
        has_gear_catalog=Exists(WowItemVariantSnapshot.objects.filter(
            season_id=OuterRef('pk'), batch_key=OuterRef('gear_batch_key'),
        )),
    )
    return (
        active.filter(has_gear_catalog=True).order_by('-gear_synced_at', '-id').first()
        or active.order_by('-id').first()
    )


def _needs_effects_compilation(snapshot):
    return not isinstance(snapshot.effects, dict) or snapshot.effects.get('schema') != 1


def _select_ordinary_item_variant(variants, *, item_level=0, bonus_ids=(),
                                  allow_default_variant=False, default_order='highest',
                                  require_complete=False, context=None, infer_branch=True):
    """Select display facts without hydration; dependency proxies use this too.

    Difficulty-only facts must not affect either branch inference or selection.
    Inputs are normalized by the caller; complete-effect filtering requires real
    variants, while ordinary aggregation only needs the lightweight fields.
    """
    from botend.services.wow_data_branch import variant_branch
    context = context or {}
    visible = [row for row in variants if not (
        isinstance(row.metadata, dict) and 'difficulty_drop' in row.metadata)]
    data_branch = context.get('data_branch') or ('ptr' if context.get('is_ptr') else 'retail')
    if infer_branch and not context.get('data_branch') and type(context.get('is_ptr')) is not bool:
        branches = {variant_branch(row) for row in visible}
        if len(branches) == 1:
            data_branch = next(iter(branches))
    candidates = [row for row in visible if variant_branch(row) == data_branch]
    if require_complete and any(row.effects_data for row in candidates):
        candidates = [row for row in candidates if row.effects_data]
    if item_level:
        candidates = [row for row in candidates if _positive_int(row.item_level) == item_level]
    elif not bonus_ids and not allow_default_variant:
        candidates = []
    if default_order == 'lowest' and not item_level and not bonus_ids:
        variant = min(candidates, key=lambda row: (_positive_int(row.item_level), int(row.pk or 0)),
                      default=None)
    else:
        variant = max(candidates, key=lambda row: _variant_score(row, item_level, bonus_ids), default=None)
    return variant, data_branch


def _strict_item_variant(candidates, context):
    """Opt-in source identity match. No normalization, scoring or branch inference."""
    branch = context.get('data_branch')
    level = context.get('item_level')
    bonuses = context.get('bonus_ids')
    if (branch not in ('retail', 'ptr', 'beta') or type(level) is not int or level <= 0
            or not isinstance(bonuses, (list, tuple))
            or any(type(v) is not int or v <= 0 for v in bonuses)
            or len(bonuses) != len(set(bonuses))):
        return None, 'incomplete_variant_identity'
    source_item = context.get('source_item') or {}
    if (any(source_item.get(key) for key in ('modItems', 'modSpells', 'gems', 'context'))
            or source_item.get('customContext') is not None or source_item.get('inheritStats') is not None):
        # The central variant schema has no proven complete identity for these.
        return None, 'unsupported_source_context'
    matching = []
    for row in candidates:
        metadata = row.metadata if isinstance(row.metadata, dict) else {}
        stored = row.bonus_ids
        if (row.data_branch != branch or metadata.get('data_branch', branch) != branch
                or 'difficulty_drop' in metadata or row.item_level != level
                or not isinstance(stored, list)
                or any(type(v) is not int or v <= 0 for v in stored)
                or len(stored) != len(set(stored)) or set(stored) != set(bonuses)):
            continue
        matching.append(row)
    if not matching:
        return None, 'no_exact_variant'
    # Agreeing duplicate evidence can fold; any fact/build conflict is unknown.
    def facts(row):
        return (row.stats_json, row.effects_data, row.metadata, row.source_json,
                row.game_build, row.variant_type)
    if any(facts(row) != facts(matching[0]) for row in matching[1:]):
        return None, 'conflicting_exact_variants'
    return min(matching, key=lambda row: row.pk), ''


def _ptr_reference_tooltip(display, level, observed, *, benchmark=False):
    label = f'PTR 参考属性（装等 {level} · 日志装等 {observed}）' if observed and observed != level else f'PTR 参考属性（装等 {level}）'
    if benchmark:
        label = f'PTR 参考属性（装等 {level} · 模拟装等 {observed}）'
        display['tooltip_complete'] = False
    lines = display['tooltip'].splitlines()
    if lines and lines[0] == f'物品等级 {level}':
        lines[0] = label
    else:
        lines.insert(0, label)
    tooltip = '\n'.join(lines)
    display.update(tooltip=tooltip, display_description=tooltip, reference_variant=True, reference_item_level=level)


def _ptr_wago_item_lines(facts, primary_stat, context, *, show_stats):
    lines = []
    if show_stats:
        stats = {}
        for row in facts.get('stat_types') or ():
            key = row['key']
            if primary_stat and key in PRIMARY_STAT_GROUPS:
                key = primary_stat if primary_stat in PRIMARY_STAT_GROUPS[key] else ''
            if key in STAT_LABELS and (not primary_stat or key not in PRIMARY_STAT_KEYS or key == primary_stat):
                stats[key] = row['weight']
        secondary = ['crit', 'haste', 'mastery', 'versatility', 'speed', 'leech', 'avoidance']
        ratings = sorted((key for key in secondary if key in stats), key=stats.__getitem__, reverse=True)
        labels = [STAT_LABELS[key] for key in stats if key not in secondary]
        if ratings:
            high = stats[ratings[0]]
            low = stats[ratings[-1]]
            parts = []
            for key in ratings:
                word = '' if len(ratings) == 1 else (
                    '（均分）' if high == low else '（高）' if stats[key] == high else '（低）' if stats[key] == low else '（中）')
                parts.append(STAT_LABELS[key] + word)
            labels.append(' / '.join(parts))
        if labels:
            lines.append('属性组成：' + ' · '.join(labels))
    if name := facts.get('set_name'):
        lines.append(f'套装：{name}')
    from botend.constants.wow import SPEC_IDENTITY_MAP
    spec = context.get('class_name'), context.get('spec_name')
    spec_id = next((sid for sid, identity in SPEC_IDENTITY_MAP.items() if identity == spec), None)
    for bonus in facts.get('set_bonuses') or ():
        if not spec_id or bonus['spec_id'] in (0, spec_id):
            text = bonus['text']
            if '$' in text:
                text += '（官方原文参数未展开）'
            lines.append(f"{bonus['threshold']} 件套：{text}")
    if flavor := facts.get('flavor_zh'):
        lines.append(flavor)
    return lines


def _ptr_display_item_icon(display, ptr_facts):
    if display['icon_url'] or ptr_facts.get('source') not in ('wowhead_ptr_2', 'wago_item_sparse_xptr', 'wago-ptr-db2'):
        return
    from botend.services.site_image_assets import published_image_url
    from botend.services.wow_item_icon_asset import ptr2_tooltip_icon_source
    icon = ptr_facts.get('icon') or ptr_facts.get('tooltip_icon')
    if type(icon) is int and icon > 0:
        icon = str(icon)
    if url := published_image_url(ptr2_tooltip_icon_source(icon)):
        display.update(icon=icon, icon_url=url)


def _ptr_aggregate_item_display(item_id, snapshot, candidates, item_level, bonus_ids, primary_stat, context):
    from botend.services.wow_data_branch import branch_item
    from botend.services.gear_builder import (
        _builder_item_display, _mark_ptr_translation, _ptr_variant_text, _variant_item, stats_for_identity,
    )

    candidates = [row for row in candidates if row.data_branch == 'ptr' and row.metadata.get('data_branch', 'ptr') == 'ptr'
                  and 'difficulty_drop' not in row.metadata]
    matching = [row for row in candidates if (not item_level or row.item_level == item_level)
                and (not bonus_ids or set(row.bonus_ids) == set(bonus_ids))]
    variant, _ = _select_ordinary_item_variant(
        matching, item_level=item_level, bonus_ids=bonus_ids, default_order='lowest',
        allow_default_variant=context.get('allow_default_variant', False), context=context,
    )
    benchmark = (context.get('benchmark_reference') and snapshot and snapshot.inventory_type == 12
                 and item_level in (367, 380, 389) and not matching and not bonus_ids)
    reference = variant is None and bool(candidates) and (context.get('allow_default_variant', False) or benchmark)
    if reference:
        variant = min(candidates, key=lambda row: (
            bool(benchmark and not row.effects_data),
            not (row.stats_json or row.effects_data),
            abs(row.item_level - item_level) if item_level else row.item_level,
            row.metadata.get('variant_scope') != 'ptr-2-default', row.pk,
        ))

    # 仅投影明确属于 PTR 的共享目录字段，空分支资料保留为物品 ID。
    base = WowItemSnapshot(item_id=item_id)
    ptr_display = {}
    if snapshot is not None:
        branches = (snapshot.metadata or {}).get('branch_display')
        branches = branches if isinstance(branches, dict) else {}
        base.metadata = {'branch_display': branches}
        base = branch_item(base, 'ptr')
        payload = branches.get('ptr')
        ptr_display = payload if isinstance(payload, dict) else {}
        base.metadata = {}
        base.effects = snapshot.effects
    display_level = variant.item_level if reference else item_level
    if variant is not None and variant.metadata.get('ptr_item'):
        localized = _ptr_variant_text(variant)
        stats = stats_for_identity(variant.stats_json, variant.metadata, context.get('class_name', ''), context.get('spec_name', ''))
        ptr_variant = copy(variant)
        base.pk = variant.item_id
        ptr_variant.item = base
        display = _builder_item_display(
            _variant_item(ptr_variant), ptr_variant, item_level=display_level, primary_stat=primary_stat,
            stats=stats, effects=localized.get('effects'), legacy_identity=True, data_branch='ptr',
        )
        _mark_ptr_translation(display, localized)
        if reference:
            _ptr_reference_tooltip(display, display_level, item_level, benchmark=context.get('benchmark_reference'))
        _ptr_display_item_icon(display, ptr_display)
        return display

    if variant is None:
        name_source = next((row for row in candidates if row.metadata.get('ptr_item')), None)
        if name_source is not None:
            named_variant = copy(name_source)
            base.pk = name_source.item_id
            named_variant.item = base
            item = _variant_item(named_variant)
            base.name, base.name_zh, base.icon = item.name, item.name_zh, item.icon
        elif not base.name_zh:
            names = {name for row in candidates
                     if (name := (row.metadata.get('ptr_localization') or {}).get('name_zh'))}
            if len(names) == 1:
                base.name_zh = names.pop()
    localized = (variant.metadata.get('ptr_localization') or {}) if variant else {}
    for field in ('name_zh', 'description_zh'):
        if localized.get(field):
            setattr(base, field, localized[field])
    ref_stats, ref_effects = None, None
    if variant is None:
        ref_stats = _normalize_stats(ptr_display.get('ref_stats'))
        if primary_stat:
            ref_stats = {key: val for key, val in ref_stats.items()
                         if key not in PRIMARY_STAT_KEYS or key == primary_stat}
        ref_effects = ptr_display.get('ref_effects') or None
        ref_level = _positive_int(ptr_display.get('ref_item_level'))
        if ref_level and (ref_stats or ref_effects):
            display_level = ref_level
            reference = display_level != item_level
        # 已同步过的风味即使来自历史记录，也不参与装备原文属性提取。
        if base.description_zh and base.description_zh == ptr_display.get('flavor_zh'):
            base.description_zh = ''
    display = item_display_metadata(
        item_id, base, variant=variant, item_level=display_level, primary_stat=primary_stat, stats=ref_stats or None,
        is_ptr=True, legacy_identity=True, data_branch='ptr', effects=localized.get('effects') or ref_effects,
    )
    if reference:
        _ptr_reference_tooltip(display, display_level, item_level, benchmark=context.get('benchmark_reference'))
    if variant is None:
        lines = _ptr_wago_item_lines(ptr_display, primary_stat, context, show_stats=not display['stats'])
        if lines:
            tooltip = '\n'.join(dict.fromkeys([*display['tooltip'].splitlines(), *lines]))
            display.update(tooltip=tooltip, display_description=tooltip)
    _ptr_display_item_icon(display, ptr_display)
    return display


def load_item_tooltip_metadata(requests, *, aggregate_branch='', observed_equipment=False):
    """按输入顺序批量匹配活动目录的具体装备变体。"""
    requests = list(requests or [])
    normalized = [_request_values(request) for request in requests]
    if not normalized:
        return []
    item_ids = {
        item_id
        for (
            item_id, _item_level, _bonus_ids, _primary_stat,
            _allow_default_variant, _game_build, _default_order, _require_complete,
        ) in normalized
        if item_id
    }
    snapshots = {
        int(row.item_id): row for row in WowItemSnapshot.objects.filter(item_id__in=item_ids)
    }
    ptr_requested = aggregate_branch == 'ptr'
    season = None
    if ptr_requested:
        from botend.services.gear_builder_branch import builder_scope, builder_season
        with builder_scope('ptr'):
            season = builder_season()
    season = season or _active_item_catalog_season()
    variants_by_item = {}
    if season and snapshots:
        snapshots_by_pk = {row.pk: row for row in snapshots.values()}
        # Grouping only needs per-item order; the model's item__name_zh ordering
        # would otherwise reintroduce a JOIN. Reuse the full central instance
        # (including call-local compiled effects) instead of decoding it per variant.
        catalog = WowItemVariantSnapshot.objects.filter(
            season=season, batch_key=season.gear_batch_key,
            item_id__in=snapshots_by_pk,
        ).defer('crafting_options', 'compatible_slots', 'created_at', 'updated_at')
        if ptr_requested:
            from botend.services.ptr_keystone import reference_variants
            catalog = reference_variants(catalog.filter(data_branch='ptr', game_build__startswith='12.2.'))
        # 避免 MySQL 对宽 JSON 变体行执行 filesort（7 天 1.89 亿排序行），改为无序拉取后按单物品在内存排序。
        for variant in catalog.order_by():
            variant.item = snapshots_by_pk[variant.item_id]
            variants_by_item.setdefault(int(variant.item.item_id), []).append(variant)
        for item_variants in variants_by_item.values():
            item_variants.sort(key=lambda v: (v.item_level, v.variant_key))
    result = []
    from botend.services.wow_item_effects import compile_effects
    for item_id, snapshot in snapshots.items():
        # 兼容尚未回填的目录，只在本次已批量加载的资料中解析，不写库。
        if not ptr_requested and _needs_effects_compilation(snapshot):
            snapshot.effects = compile_effects(variants_by_item.get(item_id, []))[0]
    from botend.services.wow_item_identity import ItemIdentityUnavailable, has_identity_store, resolve_display_identity
    for request, (
        item_id, item_level, bonus_ids, primary_stat,
        allow_default_variant, game_build, default_order, require_complete,
    ) in zip(requests, normalized):
        context = request if isinstance(request, dict) else {}
        if ('is_ptr' in context and type(context['is_ptr']) is not bool) or (
                context.get('data_branch') and context['data_branch'] not in ('retail', 'ptr', 'beta')):
            from django.core.exceptions import ValidationError
            raise ValidationError('装备来源分支无效')
        snapshot = snapshots.get(item_id)
        identity = context.get('item_identity')
        if context.get('strict_variant') is True:
            variant, reason = _strict_item_variant(variants_by_item.get(item_id, []), context)
            data_branch = context.get('data_branch') or ''
            projected = item_display_metadata(
                item_id, snapshot, variant=variant, primary_stat=primary_stat,
                strict_variant=True, data_branch=data_branch,
                # An unmapped reference has no exact branch/build identity to
                # project. Keep ID-level names/icons, then erase all variant facts.
                is_ptr=(data_branch == 'ptr') if variant is not None and data_branch in ('retail', 'ptr') else None,
            )
            projected.update(variant_status='exact' if variant is not None else 'unresolved',
                             variant_reason=reason, data_branch=data_branch)
            if variant is None:
                note = '来源装备变体未精确映射；不展示其它装等或奖励组合的属性。'
                projected.update(variant_id=None, variant_key='', item_level=None, stats={},
                                 stat_lines=[], effects=[], effect_details=[], sources=[],
                                 tooltip_complete=False, tooltip=note, display_description=note)
            result.append(projected)
            continue
        strict_difficulty = any(key in context for key in DIFFICULTY_CONTEXT_FIELDS)
        if strict_difficulty:
            data_branch = context.get('data_branch')
            candidates = [row for row in variants_by_item.get(item_id, [])
                          if data_branch in ('retail', 'ptr', 'beta')
                          and row.data_branch == data_branch
                          and (not isinstance(row.metadata, dict) or 'data_branch' not in row.metadata
                               or row.metadata['data_branch'] == data_branch)]
            variant = _difficulty_variant(candidates, context, item_id)
            projected = item_display_metadata(
                item_id, snapshot, variant=variant, primary_stat=primary_stat,
                game_build=str(getattr(variant, 'game_build', '') or ''),
                is_ptr=(data_branch == 'ptr') if data_branch != 'beta' else None,
                legacy_identity=context.get('legacy_identity', False),
                strict_difficulty=True,
                data_branch=data_branch,
            )
            projected['data_branch'] = data_branch if data_branch in ('retail', 'ptr', 'beta') else ''
            projected['base_quality'] = snapshot.quality if snapshot else None
            projected['difficulty_status'] = 'resolved' if variant is not None else 'unresolved'
            projected['difficulty_quality'] = variant.metadata['difficulty_drop']['quality'] if variant is not None else None
            if variant is not None:
                projected['quality'] = projected['difficulty_quality']
            else:
                projected['quality'] = projected['base_quality'] if projected['catalog_type'] == 'misc' else None
                # Base descriptions can contain old stats; those are not difficulty facts.
                projected.update(variant_id=None, variant_key='', item_level=None, stats={},
                                 stat_lines=[], tooltip_complete=False)
                projected['tooltip'] = '\n'.join(projected['effects'])
                projected['display_description'] = projected['tooltip']
            result.append(projected)
            continue
        if ptr_requested:
            variants = variants_by_item.get(item_id, [])
            display = _ptr_aggregate_item_display(
                item_id, snapshot, variants, item_level, bonus_ids, primary_stat, context,
            )
            # 仅复用同物品唯一的译名，属性和特效仍取匹配档位。
            if context.get('include_variant_name'):
                names = {name for row in variants
                         if row.metadata.get('data_branch', 'ptr') == 'ptr'
                         and (name := (row.metadata.get('ptr_localization') or {}).get('name_zh'))}
                if len(names) == 1:
                    display['variant_name_zh'] = names.pop()
            result.append(display)
            continue
        is_observation = bool(observed_equipment and item_level)
        observation_branch = context.get('data_branch') if is_observation else ''
        candidates = variants_by_item.get(item_id, [])
        if observation_branch:
            candidates = [row for row in candidates if row.data_branch == observation_branch]
        variant, data_branch = _select_ordinary_item_variant(
            candidates, item_level=item_level, bonus_ids=bonus_ids,
            allow_default_variant=allow_default_variant, default_order=default_order,
            require_complete=require_complete, context=context, infer_branch=snapshot is not None,
        )
        if is_observation and variant is None:
            result.append(_unresolved_observed_equipment(item_id, item_level, observation_branch or 'retail', snapshot))
            continue
        snapshot = snapshots.get(item_id) or getattr(variant, 'item', None)
        game_build = str(getattr(variant, 'game_build', '') or '')
        try:
            display = item_display_metadata(
                item_id, snapshot, item_level=item_level, variant=variant, primary_stat=primary_stat,
                game_build=game_build, is_ptr=(data_branch == 'ptr') if data_branch != 'beta' else None,
                frozen_identity=identity, legacy_identity=context.get('legacy_identity', False),
                data_branch=data_branch, observed_equipment=bool(observation_branch),
            )
        except ItemIdentityUnavailable:
            if not is_observation:
                raise
            display = _unresolved_observed_equipment(item_id, item_level, data_branch, snapshot)
        result.append(display)
    return result


def load_item_display_metadata(item_ids):
    """Bulk-load item display metadata keyed by numeric item ID."""
    normalized_ids = set()
    for item_id in item_ids or ():
        try:
            normalized_ids.add(int(item_id))
        except (TypeError, ValueError):
            continue
    if not normalized_ids:
        return {}
    snapshots = {
        int(row.item_id): row
        for row in WowItemSnapshot.objects.filter(item_id__in=normalized_ids)
    }
    return {
        item_id: item_display_metadata(item_id, snapshots.get(item_id))
        for item_id in normalized_ids
    }


def load_enchantment_catalog(enchantment_ids, *, data_branch=''):
    """Resolve explicit Enchantment IDs through the central item relation only."""
    ids = {_positive_int(value) for value in enchantment_ids} - {0}
    matches = {}
    if ids and data_branch == 'ptr':
        for item in WowItemSnapshot.objects.filter(enchantment_id__in=ids):
            facts = (item.metadata or {}).get('branch_display', {}).get('ptr', {})
            eid = _positive_int(facts.get('enchantment_id'))
            if eid not in ids:
                continue
            matches.setdefault(eid, []).append(dict(
                enchantment_id=eid, item_id=item.item_id, name=facts.get('name', ''),
                name_zh=facts.get('name_zh', ''), icon=facts.get('icon', ''),
            ))
    elif ids:
        for row in WowItemSnapshot.objects.filter(enchantment_id__in=ids).values(
                'enchantment_id', 'item_id', 'name', 'name_zh', 'icon'):
            matches.setdefault(row['enchantment_id'], []).append(row)
    # Multiple scrolls cannot establish one particular item; never pick arbitrarily.
    result = {eid: rows[0] for eid, rows in matches.items() if len(rows) == 1}
    missing = ids - matches.keys()
    if not missing:
        return result

    # Runes/oils may have no scroll item. Use the actual enchant effect relation,
    # never a same-numbered ItemID/SpellID or an unrelated effect's misc value.
    from botend.models import WowSpellEffectSnapshot, WowSpellSnapshot
    from botend.wow.branches import spell_branch_aliases
    branches = spell_branch_aliases('ptr') if data_branch == 'ptr' else ('wow',)
    spell_ids = {}
    for row in WowSpellEffectSnapshot.objects.filter(
            branch__in=branches, locale__in=['zhCN', 'enUS'], effect__in=[53, 54],
            misc_value__in=missing).values('misc_value', 'spell_id'):
        spell_ids.setdefault(row['misc_value'], set()).add(row['spell_id'])
    unique = {eid: next(iter(sids)) for eid, sids in spell_ids.items() if len(sids) == 1}
    names = {}
    if unique:
        for row in WowSpellSnapshot.objects.filter(
                branch__in=branches, locale__in=['enUS', 'zhCN'], spell_id__in=unique.values()
        ).order_by('locale').values('spell_id', 'name', 'name_zh', 'icon', 'branch'):
            if row['name_zh'] or row['name']:
                previous = names.get(row['spell_id'])
                if previous is None or branches.index(row['branch']) <= branches.index(previous['branch']):
                    names[row['spell_id']] = row
    for eid, sid in unique.items():
        if sid in names:
            result[eid] = {**{key: value for key, value in names[sid].items() if key != 'branch'},
                           'enchantment_id': eid, 'item_id': None}
    missing_chinese = {eid for eid in missing if not result.get(eid, {}).get('name_zh')} if data_branch == 'ptr' else set()
    if missing_chinese:
        from botend.services.ptr_mplus_items import load_ptr_enchantment_names
        fallback = load_ptr_enchantment_names()
        for eid in missing_chinese:
            row = fallback.get(str(eid))
            if isinstance(row, dict) and row.get('enchantment_id') == eid and row.get('name_zh'):
                result.setdefault(eid, dict(enchantment_id=eid, item_id=None, name='', icon=''))
                result[eid]['name_zh'] = row['name_zh']
    return result


def refresh_localized_equipment(value, *, class_name='', spec_name='', data_branch='', observed_equipment=False):
    """批量刷新已修复物品的旧聚合展示，保留样本数、占比和装等。"""
    rows = []

    def visit(node):
        if isinstance(node, dict):
            item_id = _positive_int(node.get('itemID') or node.get('item_id') or node.get('id'))
            if item_id:
                observed = (observed_equipment and data_branch != 'ptr'
                            and _positive_int(node.get('itemLevel') or node.get('item_level')))
                rows.append((node, item_id, observed))
                if observed:
                    return  # 观察行的派生身份、特效或来源不是独立装备。
            for child in node.values():
                if isinstance(child, (list, dict)):
                    visit(child)
        elif isinstance(node, list):
            for child in node:
                visit(child)

    visit(value)
    if not rows:
        return value
    if data_branch == 'ptr':
        selected = rows
    else:
        localized = {
            item_id for item_id, name_zh in WowItemSnapshot.objects.filter(
                item_id__in={iid for _, iid, _ in rows},
            ).values_list('item_id', 'name_zh')
            if name_zh
        }
        selected = [(row, iid, observed) for row, iid, observed in rows if observed or iid in localized]
    requests = [{
        'item_id': iid, 'item_level': row.get('itemLevel') or row.get('item_level'),
        'bonus_ids': row.get('bonusIDs') or row.get('bonus_ids'),
        'allow_default_variant': True, 'default_variant_order': 'lowest',
        'class_name': class_name, 'spec_name': spec_name,
        **({'data_branch': data_branch or row.get('data_branch')} if observed
           else {'data_branch': data_branch} if data_branch else {}),
    } for row, iid, observed in selected]
    displays = load_item_tooltip_metadata(
        requests, aggregate_branch=data_branch, observed_equipment=observed_equipment)
    for (row, _iid, observed), display in zip(selected, displays):
        if observed and (display.get('variant_status') or row.get('variant_status') == 'unresolved'):
            row.update(display)
            for field in ('reference_variant', 'reference_item_level'):
                row.pop(field, None)
            if display.get('variant_status') != 'unresolved':
                row['variant_status'] = 'exact'
                row.pop('variant_reason', None)
            continue
        for field in ('name_zh', 'display_name', 'description_zh', 'display_description'):
            if data_branch == 'ptr' and field == 'display_name' and not (display['name_zh'] or display['name']):
                continue
            row[field] = display[field]
        if data_branch == 'ptr':
            for field in ('name', 'description', 'icon', 'icon_url', 'quality', 'wowhead_url'):
                if display[field]:
                    row[field] = display[field]
            if display.get('reference_variant'):
                row.update(reference_variant=True, reference_item_level=display['reference_item_level'])
        row['tooltip'] = display['tooltip']
    return value


def refresh_aggregate_equipment(payload, *, class_name='', spec_name=''):
    """只刷新装备区域，不把首领、玩家或天赋 ID 当作物品。"""
    groups = []

    def collect(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in {'gear_popularity', 'trinket_popularity', 'gear', 'equipment'}:
                    groups.append(value)
                elif isinstance(value, (dict, list)):
                    collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)

    collect(payload)
    refresh_localized_equipment(groups, class_name=class_name, spec_name=spec_name,
                                data_branch=payload.get('data_branch', ''), observed_equipment=True)
    return payload

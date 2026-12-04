"""中央 WoW 物品目录制品的校验、合并与完整性判定。"""
from copy import deepcopy
import re

from django.utils import timezone

from botend.models import WowItemSnapshot, WowItemVariantSnapshot


INVENTORY_SLOTS = {
    1: 'head', 2: 'neck', 3: 'shoulders', 5: 'chest', 6: 'waist',
    7: 'legs', 8: 'feet', 9: 'wrists', 10: 'hands', 11: 'finger',
    12: 'trinket', 13: 'main_hand', 14: 'off_hand', 15: 'main_hand',
    16: 'back', 17: 'main_hand', 20: 'chest', 21: 'main_hand',
    22: 'off_hand', 23: 'off_hand', 25: 'main_hand', 26: 'main_hand',
}
HAN_TEXT = re.compile(r'[\u3400-\u9fff]')


def _journal_item_text(loot, field):
    text = loot.get(field) or ''
    if 'ptr_text_sources' in loot:
        # PTR 展示值只有逐字段标为官方原文时才可写入共享中文。
        key = f'{field}_zh'
        if (loot['ptr_text_sources'] or {}).get(key) == 'official' and HAN_TEXT.search(text):
            return '', text
        original = (loot.get('ptr_original_text') or {}).get(key) or ''
        if field == 'name' and not original:
            original_name = loot.get('ptr_original_name') or ''
            if not HAN_TEXT.search(original_name):
                original = original_name
        return original, ''

    source = str(loot.get('source') or '')
    if (source == 'wago' or source.startswith('wago-localization-')) and HAN_TEXT.search(text):
        return '', text
    return text, ''


def upsert_journal_base_item_facts(rows, build):
    """把手册 DB2 已验证的缺失基础事实补入中央物品表，不创建装备变体。"""
    loot_by_id = {}
    for instance in rows:
        for encounter in instance.get('encounters') or []:
            for loot in encounter.get('loot') or []:
                loot_by_id.setdefault(int(loot['item_id']), loot)
    existing_by_id = {
        int(item.item_id): item
        for item in WowItemSnapshot.objects.filter(item_id__in=loot_by_id)
    }
    for item_id, loot in loot_by_id.items():
        existing = existing_by_id.get(item_id)
        metadata = deepcopy(existing.metadata if existing else {})
        metadata['journal_builds'] = sorted({
            *[str(value) for value in metadata.get('journal_builds') or [] if value],
            str(build),
        })
        journal_item = deepcopy(metadata.get('journal_item') or {})
        for key in ('icon', 'required_level', 'bonding', 'stat_types'):
            value = loot.get(key)
            if value not in (None, '', [], 0):
                journal_item[key] = deepcopy(value)
        metadata['journal_item'] = journal_item
        inventory_type = int(loot.get('slot') or 0)
        item_class_id = int(loot.get('class_id') or 0)
        name, name_zh = _journal_item_text(loot, 'name')
        description, description_zh = _journal_item_text(loot, 'description')
        defaults = {
            'name': (existing.name if existing else '') or name,
            'name_zh': (existing.name_zh if existing else '') or name_zh,
            'description': (existing.description if existing else '') or description,
            'description_zh': (existing.description_zh if existing else '') or description_zh,
            'icon': existing.icon if existing else '',
            'quality': (existing.quality if existing and existing.quality else int(loot.get('quality') or 0)),
            'source': (existing.source if existing and existing.source else 'wago-db2-journal'),
            'catalog_type': (
                existing.catalog_type if existing and existing.catalog_type
                else 'equipment' if inventory_type and item_class_id in {2, 4} else 'misc'
            ),
            'inventory_type': (existing.inventory_type if existing and existing.inventory_type else inventory_type),
            'slot_key': (existing.slot_key if existing and existing.slot_key else INVENTORY_SLOTS.get(inventory_type, '')),
            'item_class_id': (existing.item_class_id if existing and existing.item_class_id else item_class_id),
            'item_subclass_id': (
                existing.item_subclass_id if existing and existing.item_subclass_id else int(loot.get('subclass_id') or 0)
            ),
            'armor_type': existing.armor_type if existing else '',
            'weapon_type': existing.weapon_type if existing else '',
            'allowable_class_mask': (
                existing.allowable_class_mask if existing and existing.allowable_class_mask
                else int(loot.get('class_mask') if loot.get('class_mask') is not None else -1)
            ),
            'eligible_specs': deepcopy(existing.eligible_specs if existing else []),
            'unique_group': existing.unique_group if existing else '',
            'effect_refs': deepcopy(existing.effect_refs if existing else []),
            'simc_token': existing.simc_token if existing else '',
            'metadata': metadata,
            'updated_at': timezone.now(),
        }
        if existing:
            changed = []
            for field, value in defaults.items():
                if field == 'updated_at':
                    continue
                if getattr(existing, field) != value:
                    setattr(existing, field, value)
                    changed.append(field)
            if changed:
                existing.updated_at = defaults['updated_at']
                existing.save(update_fields=[*changed, 'updated_at'])
        else:
            WowItemSnapshot.objects.create(item_id=item_id, **defaults)
    return len(loot_by_id)


def exact_build_variant_payload_is_complete(*, build, metadata, stats, effects):
    """校验 PTR 制品中的属性与特效都来自声明的精确构建。"""
    metadata = metadata if isinstance(metadata, dict) else {}
    if (
        not metadata.get('ptr_preview')
        or metadata.get('stats_status') != 'exact_build_simc'
        or metadata.get('effects_status') != 'exact_build_db2_simc'
        or str(metadata.get('game_build') or '') != str(build or '')
        or not isinstance(stats, dict) or not stats
        or not isinstance(effects, list) or not effects
    ):
        return False
    return all(
        isinstance(effect, dict)
        and str(effect.get('game_build') or '') == str(build or '')
        and not effect.get('unresolved_tokens')
        and bool(str(effect.get('description_zh') or effect.get('description') or '').strip())
        for effect in effects
    )


def validate_item_catalog_payload(items, build):
    """校验中央目录增量，不依赖任何展示渠道。"""
    item_ids = [int(item.get('item_id') or 0) for item in items]
    if not items or 0 in item_ids or len(item_ids) != len(set(item_ids)):
        raise ValueError('物品目录含有无效或重复的物品 ID')
    for item in items:
        item_id = int(item['item_id'])
        icon = str(item.get('icon') or '').strip()
        if not re.fullmatch(r'[a-z0-9_]+', icon):
            raise ValueError(f'物品 {item_id} 的图标名不安全')
        if item.get('name_zh') and not any('\u3400' <= char <= '\u9fff' for char in item['name_zh']):
            raise ValueError(f'物品 {item_id} 的中文名不含中文字符')
        variants = item.get('variants') or []
        variant_keys = [str(variant.get('key') or '').strip() for variant in variants]
        if not variants or '' in variant_keys or len(variant_keys) != len(set(variant_keys)):
            raise ValueError(f'物品 {item_id} 含有无效或重复的变体身份')
        for variant in variants:
            if not exact_build_variant_payload_is_complete(
                build=build,
                metadata=variant.get('metadata'),
                stats=variant.get('stats'),
                effects=variant.get('effects'),
            ):
                raise ValueError(f'物品 {item_id} 缺少同构建 SimC 属性或特效')


def _item_defaults(item, existing=None):
    metadata = deepcopy(existing.metadata if existing else {})
    metadata.update(deepcopy(item.get('metadata') or {}))
    return {
        'name': item.get('name') or (existing.name if existing else ''),
        'name_zh': item.get('name_zh') or (existing.name_zh if existing else ''),
        'description': item.get('description') or (existing.description if existing else ''),
        'description_zh': item.get('description_zh') or (existing.description_zh if existing else ''),
        'icon': item.get('icon') or (existing.icon if existing else ''),
        'quality': int(item.get('quality') or 0),
        'source': item.get('source') or 'wago-ptr-db2',
        'catalog_type': item.get('catalog_type') or 'equipment',
        'inventory_type': int(item.get('inventory_type') or 0),
        'slot_key': item.get('slot_key') or '',
        'item_class_id': int(item.get('item_class_id') or 0),
        'item_subclass_id': int(item.get('item_subclass_id') or 0),
        'armor_type': item.get('armor_type') or '',
        'weapon_type': item.get('weapon_type') or '',
        'allowable_class_mask': int(item.get('allowable_class_mask') or 0),
        'eligible_specs': deepcopy(item.get('eligible_specs') or []),
        'unique_group': item.get('unique_group') or '',
        'effect_refs': deepcopy(item.get('effect_refs') or []),
        'simc_token': item.get('simc_token') or '',
        'metadata': metadata,
        'updated_at': timezone.now(),
    }


def merge_item_display_facts(item, *, name_zh='', icon='', provenance=None):
    """仅补已验证的中文名与命名图标；调用方负责取证、资源验证及事务锁。

    不改变来源构建、属性或变体，不用新采集值覆盖已有可信展示事实。
    空输入不更新更新时间；字段级取证只随真正采纳的事实合入中央 metadata。
    """
    facts = {'name_zh': str(name_zh or '').strip(), 'icon': str(icon or '').strip()}
    if facts['name_zh'] and not re.search(r'[\u3400-\u9fff]', facts['name_zh']):
        raise ValueError('中文名称必须包含已核实的中文字符')
    if facts['icon'] and (
        not re.fullmatch(r'[a-z0-9_-]+', facts['icon']) or facts['icon'] == 'inv_misc_questionmark'
    ):
        raise ValueError('图标必须为已验证的非占位规范名称')
    for field, value in facts.items():
        if len(value) > item._meta.get_field(field).max_length:
            raise ValueError(f'{field} 超过字段长度')
    if any(facts.values()) and (
        not isinstance(provenance, dict) or not str(provenance.get('source') or '').strip()
    ):
        raise ValueError('补充展示事实必须保留来源')
    changes = {
        field: value for field, value in facts.items()
        if value and (not str(getattr(item, field) or '').strip()
                      or (field == 'icon' and item.icon == 'inv_misc_questionmark'))
    }
    if not changes:
        return False
    metadata = deepcopy(item.metadata or {})
    display_facts = metadata.setdefault('display_facts', {})
    for field, value in changes.items():
        setattr(item, field, value)
        display_facts[field] = deepcopy(provenance)
    item.metadata = metadata
    item.updated_at = timezone.now()
    item.save(update_fields=[*changes, 'metadata', 'updated_at'])
    return True


def merge_item_icon_asset(item, *, icon, image_bytes, provenance):
    """Merge an ItemID-bound verified JPEG mapping, preserving every raw fact.

    ``provenance`` must contain source='wowhead_tooltip', item_id, the explicit
    dataEnv/locale tooltip_url, its parsed tooltip_response, and the exact
    wow.zamimg.com image_url. Bytes are decoded here, not trusted via a flag.
    Caller owns the short transaction/row lock and asset delivery; no network,
    upload, variant writes or cache invalidation occurs here. Returns changed.
    """
    from botend.services.wow_item_icon_asset import (
        validated_item_icon_asset, verified_item_icon_asset,
    )
    if (item._state.adding or getattr(item, '_resolved_identity', None)
            or hasattr(item, '_central_icon_provenance')):
        raise ValueError('图标资产只能写入已持久化的中央物品，不接受展示投影')
    asset = validated_item_icon_asset(item.item_id, icon=icon, image_bytes=image_bytes,
                                      provenance=provenance)
    metadata = deepcopy(item.metadata or {})
    display_facts = metadata.setdefault('display_facts', {})
    if not isinstance(display_facts, dict):
        raise ValueError('中央 display_facts 必须为对象')
    existing = verified_item_icon_asset(item)
    # A refreshed tooltip with the same mapping and image is not a fact change.
    if existing and all(existing[key] == value for key, value in asset.items()
                        if key != 'provenance'):
        return False
    display_facts['icon'] = asset
    item.metadata = metadata
    item.updated_at = timezone.now()
    item.save(update_fields=('metadata', 'updated_at'))
    return True


def merge_item_catalog_metadata(item, metadata):
    """补充已验证的中央元数据，不触碰名称、分类、属性或其他原始事实。"""
    if not isinstance(metadata, dict):
        raise ValueError('物品元数据必须是对象')
    merged = deepcopy(item.metadata or {})
    merged.update(deepcopy(metadata))
    if merged == item.metadata:
        return False
    item.metadata = merged
    item.updated_at = timezone.now()
    item.save(update_fields=('metadata', 'updated_at'))
    return True


def upsert_item_catalog(items, season, build):
    """仅向活动中央目录追加/更新制品声明的物品事实。"""
    from botend.management.commands.sync_gear_builder_catalog import Command as CatalogImporter
    variant_count = 0
    for item_data in items:
        item_id = int(item_data['item_id'])
        existing = WowItemSnapshot.objects.filter(item_id=item_id).first()
        branches = {(variant.get('metadata') or {}).get('data_branch') or (
            'ptr' if (variant.get('metadata') or {}).get('ptr_preview') else 'retail')
            for variant in item_data['variants']}
        if len(branches) != 1:
            raise ValueError('单件装备资料必须明确一个来源分支')
        item = CatalogImporter()._upsert_item(
            {'item_id': item_id, **_item_defaults(item_data, existing)}, branch=branches.pop())
        for variant in item_data['variants']:
            CatalogImporter._upsert_variant(
                season=season,
                batch_key=season.gear_batch_key,
                item=item,
                variant_key=variant['key'],
                defaults={
                    'game_build': build,
                    'data_branch': (variant.get('metadata') or {}).get('data_branch') or (
                        'ptr' if (variant.get('metadata') or {}).get('ptr_preview') else 'retail'),
                    'variant_type': variant.get('type') or WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT,
                    'item_level': int(variant.get('item_level') or 0),
                    'upgrade_track': variant.get('upgrade_track') or '',
                    'track_rank': int(variant.get('track_rank') or 0),
                    'track_max_rank': int(variant.get('track_max_rank') or 0),
                    'bonus_ids': deepcopy(variant.get('bonus_ids') or []),
                    'compatible_slots': deepcopy(variant.get('compatible_slots') or []),
                    'socket_types': deepcopy(variant.get('socket_types') or []),
                    'socket_count': int(variant.get('socket_count') or 0),
                    'stats_json': deepcopy(variant.get('stats') or {}),
                    'effects_json': deepcopy(variant.get('effects') or []),
                    'source_json': deepcopy(variant.get('sources') or []),
                    'metadata': deepcopy(variant.get('metadata') or {}),
                },
            )
            variant_count += 1
    from botend.services.wow_item_effects import sync_central_effects
    sync_central_effects(season=season, item_ids=[item['item_id'] for item in items])
    return variant_count


def item_catalog_is_complete(items, season, build):
    expected = {
        (int(item['item_id']), str(variant['key']))
        for item in items for variant in item['variants']
    }
    rows = WowItemVariantSnapshot.objects.filter(
        season=season,
        batch_key=season.gear_batch_key,
        item__item_id__in=[int(item['item_id']) for item in items],
    ).select_related('item').only('item_id', 'item__item_id', 'item__variant_text_templates',
                                'variant_key', 'game_build', 'metadata', 'stats_json', 'effects_json')
    actual = {}
    for row in rows:
        if exact_build_variant_payload_is_complete(
            build=build, metadata=row.metadata, stats=row.stats_json, effects=row.effects_data,
        ):
            actual[(row.item.item_id, row.variant_key)] = str(row.game_build or '')
    return expected == set(actual) and all(actual[key] == build for key in expected)

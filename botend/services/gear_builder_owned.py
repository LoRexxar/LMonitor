"""职业配装器备选装备的账号级存储服务。"""

from __future__ import annotations

import hashlib
import json

from django.db import transaction

from botend.models import GearBuilderOwnedItem, WowItemVariantSnapshot
from botend.services.gear_builder import (
    GearBuilderError,
    SLOT_ALIASES,
    SLOT_LABELS,
    canonical_equipment_slot,
    serialize_item,
    serialize_variant,
)
from botend.services.gear_builder_branch import PTR_BATCH_PREFIX, builder_branch, builder_season, builder_variants


def _fingerprint(payload):
    identity = {
        'variant_id': int(payload.get('variant_id') or 0),
        'item_id': int(payload.get('item_id') or 0),
        'slot': canonical_equipment_slot(payload.get('slot')),
        'item_level': int(payload.get('item_level') or 0),
        'bonus_ids': sorted(str(value) for value in (payload.get('bonus_ids') or [])),
        'selected_stats': sorted(str(value) for value in (payload.get('selected_stats') or payload.get('crafted_stats') or [])),
        'enhancements': payload.get('enhancements') or {},
    }
    raw = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    if builder_branch() == 'ptr':
        raw = PTR_BATCH_PREFIX + raw
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _snapshot_from_payload(payload, variant=None):
    if variant:
        item = serialize_item(variant.item, [variant])
        return {
            'item': item,
            'variant': serialize_variant(variant),
            'name': item['name'],
            'stats': serialize_variant(variant).get('stats') or {},
            'sources': serialize_variant(variant).get('sources') or [],
        }
    supplied = payload.get('snapshot') if isinstance(payload.get('snapshot'), dict) else {}
    return {
        'name': str(supplied.get('name') or payload.get('name') or f"物品 #{int(payload.get('item_id') or 0)}")[:255],
        'stats': supplied.get('stats') if isinstance(supplied.get('stats'), dict) else {},
        'sources': supplied.get('sources') if isinstance(supplied.get('sources'), list) else [],
        'external': True,
    }


def serialize_owned_item(row, class_name='', spec_name=''):
    variant = row.variant
    slot = canonical_equipment_slot(row.slot_key)
    snapshot = row.snapshot_json if isinstance(row.snapshot_json, dict) else {}
    item_payload = None
    variant_payload = None
    if variant:
        item_payload = serialize_item(variant.item, [variant], class_name, spec_name)
        variant_payload = serialize_variant(variant, class_name, spec_name)
    elif isinstance(snapshot.get('item'), dict):
        item_payload = snapshot['item']
        variant_payload = snapshot.get('variant')
    return {
        'id': row.id,
        'item_id': int(row.item_id or 0),
        'slot': slot,
        'slot_label': SLOT_LABELS.get(slot, slot),
        'item_level': int(row.item_level or 0),
        'batch_key': row.batch_key,
        'source': row.source,
        'quantity': int(row.quantity or 1),
        'bonus_ids': row.bonus_ids or [],
        'selected_stats': row.selected_stats or [],
        'enhancements': row.enhancements_json or {},
        'snapshot': snapshot,
        'item': item_payload,
        'variant': variant_payload,
        'name': (item_payload or {}).get('name') or snapshot.get('name') or f'物品 #{row.item_id}',
        'external': not bool(variant),
        'updated_at': row.updated_at.isoformat(),
    }


def _owned_rows(user):
    rows = GearBuilderOwnedItem.objects.filter(user=user)
    if builder_branch() == 'ptr':
        return rows.filter(batch_key__startswith=PTR_BATCH_PREFIX)
    return rows.exclude(batch_key__startswith=PTR_BATCH_PREFIX).exclude(variant__data_branch='ptr')


def load_owned_rows(user, *, slot='', require_variant=False):
    rows = _owned_rows(user)
    if slot:
        slot = canonical_equipment_slot(slot)
        rows = rows.filter(slot_key__in=[slot, *[alias for alias, target in SLOT_ALIASES.items() if target == slot]])
    if require_variant:
        rows = rows.filter(variant__isnull=False)
    # Preserve the model's order without passing the large JSON fields through MySQL's filesort.
    ids = list(rows.values_list('pk', flat=True))
    unordered = rows.order_by().select_related('variant__item')
    result = []
    for offset in range(0, len(ids), 300):
        batch = ids[offset:offset + 300]
        found = unordered.in_bulk(batch)
        result.extend(found[pk] for pk in batch if pk in found)
    return result


def list_owned_items(user, *, class_name='', spec_name='', slot=''):
    rows = load_owned_rows(user, slot=slot)
    from botend.services.gear_builder import current_variants
    replacements = current_variants(row.variant for row in rows if row.variant)
    for row in rows:
        if row.variant_id:
            row.variant = replacements[row.variant_id]
            row.batch_key = row.variant.batch_key
    return [serialize_owned_item(row, class_name, spec_name) for row in rows]


@transaction.atomic
def save_owned_item(user, payload, *, set_quantity=False):
    if not isinstance(payload, dict):
        raise GearBuilderError('备选装备内容无效')
    variant_id = int(payload.get('variant_id') or 0)
    variant = None
    if variant_id:
        variant = builder_variants(WowItemVariantSnapshot.objects.select_related('item')).filter(id=variant_id).first()
        if not variant:
            raise GearBuilderError('装备变体不存在或已被清理')
    item_id = int(payload.get('item_id') or (variant.item.item_id if variant else 0))
    slot = canonical_equipment_slot(payload.get('slot') or (variant.item.slot_key if variant else ''))
    if item_id <= 0 or not slot:
        raise GearBuilderError('备选装备缺少物品或槽位')
    source = str(payload.get('source') or GearBuilderOwnedItem.SOURCE_MANUAL)
    allowed_sources = {value for value, _label in GearBuilderOwnedItem.SOURCE_CHOICES}
    if source not in allowed_sources:
        source = GearBuilderOwnedItem.SOURCE_MANUAL
    normalized = {
        **payload,
        'variant_id': variant_id,
        'item_id': item_id,
        'slot': slot,
        'item_level': int(payload.get('item_level') or (variant.item_level if variant else 0)),
    }
    fingerprint = _fingerprint(normalized)
    season = builder_season()
    if builder_branch() == 'ptr' and (not season or not variant or variant.batch_key != season.gear_batch_key):
        raise GearBuilderError('备选装备必须来自当前 12.2 PTR 目录')
    row, created = GearBuilderOwnedItem.objects.get_or_create(
        user=user,
        fingerprint=fingerprint,
        defaults={
            'variant': variant,
            'item_id': item_id,
            'slot_key': slot,
            'item_level': normalized['item_level'],
            'batch_key': variant.batch_key if variant else (season.gear_batch_key if season else ''),
            'source': source,
            'quantity': min(99, max(1, int(payload.get('quantity') or 1))),
            'bonus_ids': payload.get('bonus_ids') or (variant.bonus_ids if variant else []),
            'selected_stats': payload.get('selected_stats') or payload.get('crafted_stats') or [],
            'enhancements_json': payload.get('enhancements') or {},
            'snapshot_json': _snapshot_from_payload(normalized, variant),
        },
    )
    if not created:
        requested_quantity = max(1, int(payload.get('quantity') or 1))
        row.quantity = min(99, requested_quantity if set_quantity else int(row.quantity or 1) + requested_quantity)
        row.save(update_fields=['quantity', 'updated_at'])
    return serialize_owned_item(row), created


@transaction.atomic
def save_owned_items(user, rows):
    if not isinstance(rows, list) or len(rows) > 300:
        raise GearBuilderError('SimC 备选装备数量无效')
    grouped = {}
    for payload in rows:
        if not isinstance(payload, dict):
            raise GearBuilderError('备选装备内容无效')
        identity = _fingerprint(payload)
        if identity not in grouped:
            grouped[identity] = {**payload, 'quantity': 0}
        grouped[identity]['quantity'] += max(1, int(payload.get('quantity') or 1))
    saved = []
    for payload in grouped.values():
        item, _created = save_owned_item(user, payload, set_quantity=True)
        saved.append(item)
    return saved


@transaction.atomic
def clear_owned_items(user):
    """Clear only this account's owned collection, counting owned rows only."""
    _total, deleted_by_model = _owned_rows(user).delete()
    return deleted_by_model.get(GearBuilderOwnedItem._meta.label, 0)


def delete_owned_item(user, owned_id):
    row = _owned_rows(user).filter(id=owned_id).first()
    if not row:
        raise GearBuilderError('备选装备不存在')
    row.delete()

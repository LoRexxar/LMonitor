"""补全 PTR 大秘境样本装备的分支展示资料。"""

import csv
import json
import re
import time
from collections import defaultdict
from contextlib import nullcontext

import requests
from django.db import transaction
from django.utils import timezone

from botend.management.commands.fetch_item_metadata import (
    QUALITY_TEXT_MAP, _clean_effect_html, _coerce_quality, _norm_icon, _strip_description_name,
)
from botend.models import PtrMplusSample, WowItemSnapshot
from botend.services import wcl_combatant_store
from botend.services.mplus_dps_rankings_service import atomic_write_payload
from botend.services.ptr_mplus_dps_rankings import ptr_mplus_snapshot_dir
from botend.services.ptr_mplus_selection import get_ptr_mplus_config, integer
from botend.services.wow_data_branch import named_item_icon


DEFAULT_ITEM_LIMIT = 60
WAGO_SOURCE = 'wago_item_sparse_xptr'
WOWHEAD_SOURCE = 'wowhead_ptr_2'
WOWHEAD_PTR2_ITEM = 'https://nether.wowhead.com/ptr-2/tooltip/item/{item_id}?locale=enus'
_CJK = re.compile(r'[\u3400-\u9fff]')
_ITEM_TEXT_FIELDS = ('name', 'name_zh', 'description', 'description_zh')
_STAT_TYPES = {
    3: 'agility', 4: 'strength', 5: 'intellect', 7: 'stamina', 32: 'crit', 36: 'haste',
    40: 'versatility', 49: 'mastery', 61: 'speed', 62: 'leech', 63: 'avoidance',
    71: 'stragiint', 72: 'agiint', 73: 'stragi', 74: 'strint',
}
_EFFECT_PREFIX = re.compile(r'^(?:(?:装备|使用|被动|效果)\s*[:：]|[（(][24][）)])')


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _object(value):
    return value if isinstance(value, dict) else {}


def _item_ids(values):
    return {item_id for value in values if (item_id := integer(value)) is not None and 0 < item_id < 2**63}


def _collect_ptr_mplus_ids(config):
    config = config if config is not None else get_ptr_mplus_config(persist=False)
    actors = defaultdict(set)
    samples = PtrMplusSample.objects.filter(
        fight__zone_id=config.zone_id, fight__fetch_status='fetched', fight__is_timed=True,
    ).values_list('fight__report_code', 'fight__fight_id', 'actor_id')
    for code, fight_id, actor_id in samples.iterator():
        actors[code, fight_id].add(actor_id)

    ids, enchants = set(), set()
    fights = list(actors)
    batch_size = wcl_combatant_store.BATCH_SIZE
    for start in range(0, len(fights), batch_size):
        batch = fights[start:start + batch_size]
        facts = wcl_combatant_store.load_facts(
            [{'report_code': code, 'fight_id': fight_id} for code, fight_id in batch],
            actor_ids_by_fight={key: actors[key] for key in batch},
        )
        for events in facts.values():
            for event in events:
                for item in event.get('gear') or ():
                    if not isinstance(item, dict):
                        continue
                    ids.update(_item_ids([item.get('id')]))
                    enchants.update(_item_ids([item.get('permanentEnchant')]))
                    gems = item.get('gems')
                    if isinstance(gems, list):
                        ids.update(_item_ids(_object(gem).get('id') for gem in gems))
    return sorted(ids), sorted(enchants)


def collect_ptr_mplus_item_ids(config=None) -> list[int]:
    return _collect_ptr_mplus_ids(config)[0]


def collect_ptr_mplus_enchant_ids(config=None) -> list[int]:
    return _collect_ptr_mplus_ids(config)[1]


def _ptr_item(metadata):
    return _object(_object(_object(metadata).get('branch_display')).get('ptr'))


def find_missing_ptr_item_ids(item_ids, *, force=False) -> list[int]:
    ids = _item_ids(item_ids)
    if force or not ids:
        return sorted(ids)
    for item_id, metadata in WowItemSnapshot.objects.filter(item_id__in=ids).values_list('item_id', 'metadata'):
        ptr = _ptr_item(metadata)
        has_name = _text(ptr.get('name_zh')) or _text(ptr.get('name'))
        has_icon = _ptr_icon(ptr.get('icon'))
        zh = _text(ptr.get('description_zh'))
        has_description = _text(ptr.get('description')) or (
            zh and (ptr.get('source') != WAGO_SOURCE or _EFFECT_PREFIX.match(zh))
        )
        needs_stats = (ptr.get('inventory_type') != 0 and not ptr.get('wago_enriched')
                       and not (ptr.get('stat_types') or ptr.get('ref_stats') or has_description))
        if has_name and has_icon and not needs_stats:
            ids.remove(item_id)
    return sorted(ids)


def _sparse_facts(row):
    facts = {}
    if name := _text(row.get('Display_lang')):
        facts['name_zh' if _CJK.search(name) else 'name'] = name
    if description := _text(row.get('Description_lang')):
        field = 'description'
        if _CJK.search(description):
            field = 'description_zh' if _EFFECT_PREFIX.match(description) else 'flavor_zh'
        facts[field] = description
    if (quality := integer(row.get('OverallQualityID'))) is not None and quality >= 0:
        facts['quality'] = quality
    for source, key in (('ItemLevel', 'db2_item_level'), ('InventoryType', 'inventory_type'), ('ItemSet', 'item_set_id')):
        value = integer(row.get(source))
        if value is not None and (value > 0 or (source == 'InventoryType' and value == 0)):
            facts[key] = value
    if 'StatModifier_bonusStat_0' in row and 'StatPercentEditor_0' in row:
        stats = {}
        for index in range(10):
            key = _STAT_TYPES.get(integer(row.get(f'StatModifier_bonusStat_{index}')))
            weight = integer(row.get(f'StatPercentEditor_{index}')) or 0
            if key and weight > 0:
                stats[key] = max(weight, stats.get(key, 0))
        facts['stat_types'] = [dict(key=key, weight=weight)
                               for key, weight in sorted(stats.items(), key=lambda entry: -entry[1])]
        facts['wago_enriched'] = True
    return facts


def _csv_lines(response):
    for index, line in enumerate(response.iter_lines()):
        yield line.decode('utf-8-sig' if index == 0 else 'utf-8') + '\n'


def _wago_rows(table, row_ids, *, session, timeout, column='ID', many=False, accept=None):
    """按 DB2 键筛选已读行。非唯一关系需读全，避免遗漏专精套装效果。"""
    ids = _item_ids(row_ids)
    if not ids:
        return {}
    client = session if session is not None else requests
    params = {'product': 'wowxptr', 'locale': 'zhCN'}
    result = {}
    batches = [{ident} for ident in sorted(ids)] if len(ids) <= 15 and not many else [ids]
    for wanted in batches:
        query = ({**params, f'filter[{column}]': next(iter(wanted))}
                 if len(ids) <= 15 and not many else params)
        url = f'https://wago.tools/db2/{table}/csv'
        try:
            with client.get(url, params=query, stream=True, timeout=timeout) as response:
                response.raise_for_status()
                reader = csv.reader(_csv_lines(response), strict=True)
                header = next(reader, [])
                col = header.index(column)
                pending = wanted.copy()
                for values in reader:
                    if len(values) != len(header) or (ident := integer(values[col])) not in pending:
                        continue
                    row = dict(zip(header, values))
                    if accept is not None and not accept(row):
                        continue
                    if many:
                        result.setdefault(ident, []).append(row)
                    else:
                        result[ident] = row
                        pending.remove(ident)
                        if not pending:
                            break
        except (requests.RequestException, ValueError, KeyError, TypeError, csv.Error):
            if many:
                return {}
            continue
    return result


def fetch_wago_ptr_item_sparse(item_ids, *, session=None, timeout=20) -> dict[int, dict]:
    return {item_id: _sparse_facts(row) for item_id, row in
            _wago_rows('ItemSparse', item_ids, session=session, timeout=timeout).items()}


def fetch_wago_ptr_item_icons(item_ids, *, session=None, timeout=25) -> dict[int, str]:
    fetch = dict(session=session, timeout=timeout)
    items = _wago_rows('Item', item_ids, **fetch)
    fdids = {iid: fdid for iid, row in items.items() if (fdid := integer(row.get('IconFileDataID')) or 0) > 0}
    modified = _wago_rows(
        'ItemModifiedAppearance', items.keys() - fdids.keys(), column='ItemID',
        accept=lambda row: (integer(row.get('ItemAppearanceID')) or 0) > 0, **fetch,
    )
    appearance_ids = {iid: integer(row['ItemAppearanceID']) for iid, row in modified.items()}
    appearances = _wago_rows('ItemAppearance', appearance_ids.values(), **fetch)
    for iid, appearance_id in appearance_ids.items():
        fdid = integer(appearances.get(appearance_id, {}).get('DefaultIconFileDataID')) or 0
        if fdid > 0:
            fdids[iid] = fdid
    manifest = _wago_rows('ManifestInterfaceData', fdids.values(), **fetch)
    result = {}
    for iid, fdid in fdids.items():
        name = _text(manifest.get(fdid, {}).get('FileName')).lower()
        stem = name.removesuffix('.blp').replace('\\', '/').rsplit('/', 1)[-1] if name.endswith('.blp') else ''
        result[iid] = named_item_icon(stem) or str(fdid)
    return result


def _wago_spell_text(row):
    if 'Description_lang' in row:
        return _text(row['Description_lang']) or _text(row.get('AuraDescription_lang')) or _text(row.get('Name_lang'))
    matches = [match for key in row if (match := re.fullmatch(
        r'(Field_[0-9]+_[0-9]+_[0-9]+_[0-9]+)_00([0-3])_lang', key,
    ))]
    if len(matches) == 4 and len({match[1] for match in matches}) == 1:
        fields = {match[2]: match[0] for match in matches}
        if len(fields) == 4:
            return next((text for ix in ('2', '3', '0') if (text := _text(row[fields[ix]]))), '')
    return ''


def _wago_item_sets(set_ids, *, session, timeout=25):
    set_ids = _item_ids(set_ids)
    fetch = dict(session=session, timeout=timeout)
    sets = _wago_rows('ItemSet', set_ids, **fetch)
    relations = _wago_rows(
        'ItemSetSpell', set_ids, column='ItemSetID', many=True,
        accept=lambda row: integer(row.get('Threshold')) in (2, 4) and (integer(row.get('SpellID')) or 0) > 0,
        **fetch,
    )
    spells = _wago_rows('Spell', (row['SpellID'] for rows in relations.values() for row in rows), **fetch)
    result = {}
    for set_id in set_ids:
        facts = {}
        if name := _text(sets.get(set_id, {}).get('Name_lang')):
            facts['set_name'] = name
        bonuses = []
        for row in relations.get(set_id, ()):
            text = _wago_spell_text(spells.get(integer(row['SpellID']), {}))
            if not text:
                continue
            bonus = dict(threshold=integer(row['Threshold']), spec_id=integer(row.get('ChrSpecID')) or 0, text=text)
            if bonus not in bonuses:
                bonuses.append(bonus)
        if bonuses:
            facts['set_bonuses'] = sorted(bonuses, key=lambda row: (row['threshold'], row['spec_id']))
        result[set_id] = facts
    return result


def _ptr_icon(value):
    if not isinstance(value, str) and type(value) is not int:
        return ''
    icon = _norm_icon(value).lower()
    return icon if re.fullmatch(r'[a-z0-9_-]{1,255}', icon) and icon != 'inv_misc_questionmark' else ''


def fetch_wowhead_ptr2_tooltip(item_id, *, session=None, timeout=15, on_status=None) -> dict:
    client = session if session is not None else requests
    status = None
    try:
        with client.get(WOWHEAD_PTR2_ITEM.format(item_id=item_id), timeout=timeout) as response:
            status = response.status_code
            response.raise_for_status()
            payload = _object(response.json())
        name = _text(payload.get('name'))
        icon = _ptr_icon(payload.get('icon'))
        tooltip = _text(payload.get('tooltip'))
        description = _strip_description_name(_clean_effect_html(tooltip), name)
        facts = {field: value for field, value in (
            ('name', name), ('icon', icon), ('description', description),
        ) if value}
        quality = payload.get('quality')
        if integer(quality) is not None or _text(quality).lower() in QUALITY_TEXT_MAP:
            parsed_quality = _coerce_quality(quality)
            if parsed_quality >= 0:
                facts['quality'] = parsed_quality
        if tooltip:
            from botend.services.gear_builder_catalog_source import _tooltip_details
            detail = _tooltip_details(payload)
            if detail['item_level'] and (detail['stats'] or detail['primary_options'] or detail['effects']):
                facts.update(ref_item_level=detail['item_level'], ref_effects=detail['effects'],
                             ref_stats={**detail['stats'], **detail['primary_options']})
        return facts
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return {}
    finally:
        if on_status is not None:
            on_status(status)


def _merge_ptr_display(previous, facts):
    merged = dict(previous)
    for field in _ITEM_TEXT_FIELDS:
        value = _text(facts.get(field))
        if value and (not field.endswith('_zh') or _CJK.search(value)):
            merged[field] = value[:255] if field.startswith('name') else value
    if flavor := _text(facts.get('flavor_zh')):
        merged['flavor_zh'] = flavor
        if merged.get('description_zh') == flavor and not _EFFECT_PREFIX.match(flavor):
            merged.pop('description_zh')
    if facts.get('item_set_id') and facts['item_set_id'] != previous.get('item_set_id'):
        merged.pop('set_name', None)
        merged.pop('set_bonuses', None)
    for field in ('db2_item_level', 'inventory_type', 'item_set_id', 'stat_types', 'wago_enriched',
                  'set_name', 'ref_item_level', 'ref_stats', 'ref_effects', 'enchantment_id'):
        if field in facts:
            merged[field] = facts[field]
    if bonuses := facts.get('set_bonuses'):
        fresh = {(row['threshold'], row['spec_id']) for row in bonuses}
        retained = [row for row in merged.get('set_bonuses', [])
                    if (row['threshold'], row['spec_id']) not in fresh]
        merged['set_bonuses'] = sorted([*retained, *bonuses], key=lambda row: (row['threshold'], row['spec_id']))
    icon = _ptr_icon(facts.get('icon'))
    if icon and (not icon.isdigit() or not named_item_icon(previous.get('icon'))):
        if icon != previous.get('icon'):
            merged.pop('tooltip_icon', None)
        merged['icon'] = icon
        if facts.get('source') == WOWHEAD_SOURCE:
            merged['tooltip_icon'] = icon
    if (quality := facts.get('quality')) is not None:
        merged['quality'] = quality
    if previous.get('source') != WOWHEAD_SOURCE or facts.get('source') == WOWHEAD_SOURCE:
        merged['source'] = facts.get('source') or WAGO_SOURCE
    return merged


def upsert_ptr_item_display(item_id, ptr_facts) -> str:
    initial = _merge_ptr_display({}, ptr_facts)
    if not any(initial.get(field) for field in (*_ITEM_TEXT_FIELDS, 'icon')):
        return 'skipped'
    with transaction.atomic():
        item, created = WowItemSnapshot.objects.select_for_update().get_or_create(
            item_id=item_id, defaults={
                'source': initial['source'], 'metadata': {'branch_display': {'ptr': initial}},
            },
        )
        if created:
            return 'created'
        metadata = _object(item.metadata)
        branches = _object(metadata.get('branch_display'))
        previous = _ptr_item(metadata)
        merged = _merge_ptr_display(previous, ptr_facts)
        if merged == previous:
            return 'skipped'
        item.metadata = {**metadata, 'branch_display': {**branches, 'ptr': merged}}
        item.updated_at = timezone.now()
        item.save(update_fields=['metadata', 'updated_at'])
        return 'updated'


def load_ptr_enchantment_names():
    path = ptr_mplus_snapshot_dir() / 'enchantments.json'
    try:
        payload = _object(json.loads(path.read_text(encoding='utf-8')))
    except (OSError, ValueError):
        return {}
    return _object(payload.get('enchantments')) if payload.get('branch') == 'ptr' else {}


def _sync_ptr_enchants(enchant_ids, session):
    ids = set(enchant_ids)
    summary = dict(scanned=len(ids), scrolls=0, runes=0, unresolved=0)
    if not ids:
        return summary
    scrolls, pending = defaultdict(list), {}
    for iid, eid, metadata in WowItemSnapshot.objects.filter(enchantment_id__in=ids).values_list(
            'item_id', 'enchantment_id', 'metadata'):
        ptr = _ptr_item(metadata)
        scrolls[eid].append(iid)
        if integer(ptr.get('enchantment_id')) != eid or not _CJK.search(_text(ptr.get('name_zh'))):
            pending[iid] = eid
    if pending:
        sparse = fetch_wago_ptr_item_sparse(pending, session=session)
        localized = {iid: facts for iid, facts in sparse.items() if facts.get('name_zh')}
        icons = fetch_wago_ptr_item_icons(localized, session=session)
        for iid, facts in localized.items():
            result = upsert_ptr_item_display(iid, {**facts, 'icon': icons.get(iid), 'source': WAGO_SOURCE,
                                                  'enchantment_id': pending[iid]})
            summary['scrolls'] += result != 'skipped'
        summary['unresolved'] += len(set(pending.values()) - {pending[iid] for iid in localized})

    cached = load_ptr_enchantment_names()
    missing = ids - scrolls.keys()
    missing = {eid for eid in missing if not _CJK.search(_text(_object(cached.get(str(eid))).get('name_zh')))}
    rows = _wago_rows('SpellItemEnchantment', missing, session=session, timeout=20)
    additions = {}
    for eid, row in rows.items():
        name = re.sub(r'\|A:[^|]*\|a|\|T[^|]*\|t', '', _text(row.get('Name_lang')), flags=re.I).strip()
        if _CJK.search(name):
            additions[str(eid)] = dict(enchantment_id=eid, name_zh=name)
    if additions:
        atomic_write_payload(ptr_mplus_snapshot_dir() / 'enchantments.json',
                             {'branch': 'ptr', 'enchantments': {**cached, **additions}})
    summary['runes'] = len(additions)
    summary['unresolved'] += len(missing) - len(additions)
    return summary


def sync_ptr_mplus_enchants(config=None, *, session=None) -> dict:
    return _sync_ptr_enchants(collect_ptr_mplus_enchant_ids(config), session)


def list_pending_ptr_item_icons(config=None) -> list[str]:
    from botend.services.site_image_assets import published_image_url
    from botend.services.wow_item_icon_asset import ptr2_tooltip_icon_source

    ids = collect_ptr_mplus_item_ids(config)
    urls = set()
    for metadata in WowItemSnapshot.objects.filter(item_id__in=ids).values_list('metadata', flat=True):
        facts = _ptr_item(metadata)
        if facts.get('source') in (WAGO_SOURCE, WOWHEAD_SOURCE):
            url = ptr2_tooltip_icon_source(facts.get('icon'))
            if url and not published_image_url(url):
                urls.add(url)
    return sorted(urls)


def sync_ptr_mplus_items(config=None, *, limit=0, force=False, sleep_seconds=0.1, session=None) -> dict:
    item_ids, enchant_ids = _collect_ptr_mplus_ids(config)
    missing = find_missing_ptr_item_ids(item_ids, force=force)
    targets = missing[:limit] if limit > 0 else missing
    summary = dict(scanned=len(item_ids), missing=len(missing), attempted=len(targets),
                   created=0, updated=0, skipped=0, failed=0)
    if not targets and not enchant_ids:
        return summary
    with (requests.Session() if session is None else nullcontext(session)) as client:
        if session is None:
            client.headers['User-Agent'] = 'Mozilla/5.0 (compatible; LMonitor/1.0)'
        sparse = fetch_wago_ptr_item_sparse(targets, session=client)
        icons = fetch_wago_ptr_item_icons(targets, session=client)
        sets = _wago_item_sets({row['item_set_id'] for row in sparse.values() if row.get('item_set_id')}, session=client)
        blocked = 0

        def record_status(status):
            nonlocal blocked
            blocked = blocked + 1 if status in (403, 429) else 0

        for index, item_id in enumerate(targets):
            tooltip = {}
            if blocked < 3:
                if index and sleep_seconds > 0:
                    time.sleep(sleep_seconds)
                tooltip = fetch_wowhead_ptr2_tooltip(item_id, session=client, on_status=record_status)
            item = sparse.get(item_id, {})
            facts = {**item, **sets.get(item.get('item_set_id'), {}), **tooltip}
            wago_icon = icons.get(item_id)
            if wago_icon and (not facts.get('icon') or (facts['icon'].isdigit() and named_item_icon(wago_icon))):
                facts['icon'] = wago_icon
            if facts:
                facts['source'] = WOWHEAD_SOURCE if tooltip else WAGO_SOURCE
                summary[upsert_ptr_item_display(item_id, facts)] += 1
            else:
                summary['failed'] += 1
        if enchant_ids:
            summary['enchants'] = _sync_ptr_enchants(enchant_ids, client)
    return summary

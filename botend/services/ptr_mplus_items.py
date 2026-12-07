"""补全 PTR 大秘境样本装备的分支展示资料。"""

import csv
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
from botend.services.ptr_mplus_selection import get_ptr_mplus_config, integer
from botend.services.wow_data_branch import named_item_icon


DEFAULT_ITEM_LIMIT = 60
WAGO_SOURCE = 'wago_item_sparse_xptr'
WOWHEAD_SOURCE = 'wowhead_ptr_2'
WAGO_ITEM_SPARSE = 'https://wago.tools/db2/ItemSparse/csv'
WOWHEAD_PTR2_ITEM = 'https://nether.wowhead.com/ptr-2/tooltip/item/{item_id}?locale=enus'
_CJK = re.compile(r'[\u3400-\u9fff]')
_ITEM_TEXT_FIELDS = ('name', 'name_zh', 'description', 'description_zh')


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _object(value):
    return value if isinstance(value, dict) else {}


def _item_ids(values):
    return {item_id for value in values if (item_id := integer(value)) is not None and 0 < item_id < 2**63}


def collect_ptr_mplus_item_ids(config=None) -> list[int]:
    config = config if config is not None else get_ptr_mplus_config(persist=False)
    actors = defaultdict(set)
    samples = PtrMplusSample.objects.filter(
        fight__zone_id=config.zone_id, fight__fetch_status='fetched', fight__is_timed=True,
    ).values_list('fight__report_code', 'fight__fight_id', 'actor_id')
    for code, fight_id, actor_id in samples.iterator():
        actors[code, fight_id].add(actor_id)

    ids = set()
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
                    gems = item.get('gems')
                    if isinstance(gems, list):
                        ids.update(_item_ids(_object(gem).get('id') for gem in gems))
    return sorted(ids)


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
        has_description = _text(ptr.get('description_zh')) or _text(ptr.get('description'))
        if has_name and (ptr.get('source') == WOWHEAD_SOURCE or (has_icon and has_description)):
            ids.remove(item_id)
    return sorted(ids)


def _sparse_facts(name, description, quality):
    facts = {}
    for field, value in (('name', _text(name)), ('description', _text(description))):
        if value:
            facts[field + '_zh' if _CJK.search(value) else field] = value
    if (quality := integer(quality)) is not None and quality >= 0:
        facts['quality'] = quality
    return facts


def _csv_lines(response):
    for index, line in enumerate(response.iter_lines()):
        yield line.decode('utf-8-sig' if index == 0 else 'utf-8') + '\n'


def fetch_wago_ptr_item_sparse(item_ids, *, session=None, timeout=20) -> dict[int, dict]:
    ids = _item_ids(item_ids)
    if not ids:
        return {}
    client = session if session is not None else requests
    params = {'product': 'wowxptr', 'locale': 'zhCN'}
    result = {}
    if len(ids) <= 15:
        for item_id in sorted(ids):
            try:
                with client.get(WAGO_ITEM_SPARSE, params={**params, 'filter[ID]': item_id},
                                stream=True, timeout=timeout) as response:
                    response.raise_for_status()
                    for row in csv.DictReader(_csv_lines(response), strict=True):
                        if integer(row['ID']) == item_id:
                            result[item_id] = _sparse_facts(
                                row['Display_lang'], row['Description_lang'], row['OverallQualityID'],
                            )
                            break
            except (requests.RequestException, ValueError, KeyError, TypeError, csv.Error):
                continue
        return result

    try:
        with client.get(WAGO_ITEM_SPARSE, params=params, stream=True, timeout=timeout) as response:
            response.raise_for_status()
            reader = csv.reader(_csv_lines(response), strict=True)
            header = next(reader, [])
            id_col, name_col, desc_col, quality_col = (header.index(field) for field in (
                'ID', 'Display_lang', 'Description_lang', 'OverallQualityID',
            ))
            for row in reader:
                if len(row) != len(header):
                    continue
                item_id = integer(row[id_col])
                if item_id not in ids:
                    continue
                result[item_id] = _sparse_facts(row[name_col], row[desc_col], row[quality_col])
                ids.remove(item_id)
                if not ids:
                    break
    except (requests.RequestException, ValueError, KeyError, TypeError, csv.Error):
        return result
    return result


def _ptr_icon(value):
    if not isinstance(value, str) and type(value) is not int:
        return ''
    icon = _norm_icon(value).lower()
    return icon if re.fullmatch(r'[a-z0-9_-]{1,255}', icon) and icon != 'inv_misc_questionmark' else ''


def fetch_wowhead_ptr2_tooltip(item_id, *, session=None, timeout=15) -> dict:
    client = session if session is not None else requests
    try:
        with client.get(WOWHEAD_PTR2_ITEM.format(item_id=item_id), timeout=timeout) as response:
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
        return facts
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return {}


def _merge_ptr_display(previous, facts):
    merged = dict(previous)
    for field in _ITEM_TEXT_FIELDS:
        value = _text(facts.get(field))
        if value and (not field.endswith('_zh') or _CJK.search(value)):
            merged[field] = value[:255] if field.startswith('name') else value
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


def sync_ptr_mplus_items(config=None, *, limit=0, force=False, sleep_seconds=0.1, session=None) -> dict:
    item_ids = collect_ptr_mplus_item_ids(config)
    missing = find_missing_ptr_item_ids(item_ids, force=force)
    targets = missing[:limit] if limit > 0 else missing
    summary = dict(scanned=len(item_ids), missing=len(missing), attempted=len(targets),
                   created=0, updated=0, skipped=0, failed=0)
    if not targets:
        return summary
    with (requests.Session() if session is None else nullcontext(session)) as client:
        sparse = fetch_wago_ptr_item_sparse(targets, session=client)
        for index, item_id in enumerate(targets):
            if index and sleep_seconds > 0:
                time.sleep(sleep_seconds)
            tooltip = fetch_wowhead_ptr2_tooltip(item_id, session=client)
            facts = {**sparse.get(item_id, {}), **tooltip}
            if facts:
                facts['source'] = WOWHEAD_SOURCE if tooltip else WAGO_SOURCE
                summary[upsert_ptr_item_display(item_id, facts)] += 1
            else:
                summary['failed'] += 1
    return summary

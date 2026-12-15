"""将已核验的异闻装备追加到固定的 PTR 目录批次。"""
import hashlib
import json
from pathlib import Path

from django.db import transaction

from botend.services.gear_builder_branch import PTR_MAJOR_VERSION
from botend.models import SeasonMeta, WowDataUpdateState, WowItemSnapshot, WowItemVariantSnapshot as Variant, WowTalentVersion
from botend.services import ptr_fabled as pub
from botend.services.gear_builder import PRIMARY_STAT_KEYS, STAT_KEYS
from botend.services.ptr_journal_difficulty import BATCH, BUILD, OVERLAY, PTR_SEASON, digest
from botend.services.ptr_keystone_import import keys, positive, require, row_digest, sha, unique_object
from botend.services.wow_item_icon_asset import ptr2_tooltip_icon_source


def load(path=None):
    raw = Path(path or pub.PACKAGE_PATH).read_bytes()
    require(sha(pub.REVIEWED_SHA256) and hashlib.sha256(raw).hexdigest() == pub.REVIEWED_SHA256,
            '异闻装备密封包的 SHA-256 不匹配')
    data = json.loads(raw, object_pairs_hook=unique_object)
    keys(data, 'schema season build batch branch source items')
    require(type(data['schema']) is int and (
        data['schema'], data['season'], data['build'], data['batch'], data['branch']
    ) == (1, PTR_SEASON, BUILD, BATCH, 'ptr'), '异闻装备发布坐标不匹配')
    source = data['source']
    keys(source, 'type type_zh instance instance_zh encounter encounter_zh')
    require(source['type'] == 'fabled' and all(isinstance(v, str) and v.strip() for v in source.values()),
            '异闻装备来源无效')
    require(isinstance(data['items'], list) and len(data['items']) == pub.REVIEWED_ROWS, '异闻装备条目数量不符')
    for entry in data['items']:
        _validate_item(entry)
    require(len({entry['item_id'] for entry in data['items']}) == pub.REVIEWED_ROWS, '异闻装备 ItemID 重复')
    require({stat['key'] for entry in data['items'] for stat in entry['fabled_stats']} == set(pub.FABLED_STAT_ORDER),
            '异闻属性清单不完整')
    return data


def _validate_item(entry):
    keys(entry, 'item_id name name_zh description description_zh icon item_class_id item_subclass_id '
                'inventory_type slot_key compatible_slots allowable_class_mask db2_base_level quality item_level '
                'bonus_ids stats primary fabled_stats sockets max_equipped tooltip_evidence')
    require(all(positive(entry[key]) for key in ('item_id', 'item_class_id', 'inventory_type', 'db2_base_level'))
            and entry['quality'] == 4 and entry['item_level'] == 389, '异闻装备物品坐标无效')
    require(all(type(entry[k]) is int for k in ('item_subclass_id', 'allowable_class_mask', 'max_equipped'))
            and entry['max_equipped'] in (0, 1), '异闻装备限制无效')
    require(all(isinstance(entry[k], str) for k in ('name', 'name_zh', 'description', 'description_zh', 'slot_key'))
            and entry['name'].strip() and entry['name_zh'].strip() and entry['slot_key']
            and ptr2_tooltip_icon_source(entry['icon']), '异闻装备展示字段无效')
    require(isinstance(entry['compatible_slots'], list) and entry['slot_key'] in entry['compatible_slots']
            and isinstance(entry['sockets'], list) and all(s == 'prismatic' for s in entry['sockets']),
            '异闻装备槽位无效')
    for field, allowed in (('stats', STAT_KEYS), ('primary', PRIMARY_STAT_KEYS)):
        stats = entry[field]
        require(isinstance(stats, dict) and stats.keys() <= set(allowed)
                and all(map(positive, stats.values())), '异闻装备常规属性无效')
    stats = entry['fabled_stats']
    require(isinstance(stats, list) and len(stats) == 2, '异闻属性必须恰有两项')
    for stat in stats:
        keys(stat, 'key name_en name_zh amount spell_id')
        require(stat['key'] in pub.FABLED_STAT_LABELS and stat['name_zh'] == pub.FABLED_STAT_LABELS[stat['key']]
                and isinstance(stat['name_en'], str) and stat['name_en'].strip()
                and positive(stat['amount']) and positive(stat['spell_id']), '异闻属性无效')
    require(stats[0]['key'] != stats[1]['key'], '异闻属性重复')
    bonus = entry['bonus_ids']
    require(isinstance(bonus, list) and bonus and all(map(positive, bonus)) and len(set(bonus)) == len(bonus),
            '异闻装备 BonusID 无效')
    evidence = entry['tooltip_evidence']
    keys(evidence, 'url sha256')
    url = f"https://nether.wowhead.com/ptr-2/tooltip/item/{entry['item_id']}?bonus={':'.join(map(str, bonus))}&locale=enus"
    require(evidence['url'] == url and sha(evidence['sha256']), '异闻装备提示证据无效')


def _variant(season, item, entry, source):
    unique_group = entry['name_zh'] if entry['max_equipped'] == 1 else ''
    facts = {key: entry[key] for key in (
        'name', 'name_zh', 'icon', 'inventory_type', 'item_class_id', 'item_subclass_id', 'slot_key',
        'quality', 'description', 'description_zh', 'allowable_class_mask',
    )}
    facts.update(catalog_type='equipment', source='wowhead_ptr_2', eligible_specs=[], armor_type='',
                 weapon_type='', unique_group=unique_group, simc_token='', enchantment_id=0, effect_refs=[])
    text_sources = {'name_zh': 'wago-zhCN'}
    if entry['description_zh']:
        text_sources['description_zh'] = 'wago-zhCN'
    return Variant(
        season=season, item=item, batch_key=BATCH, game_build=BUILD, data_branch='ptr',
        variant_key=f"{pub.PREFIX}{entry['item_id']}:{entry['item_level']}",
        variant_type='drop_equipment', item_level=entry['item_level'],
        upgrade_track='fabled', track_rank=0, track_max_rank=0, bonus_ids=sorted(entry['bonus_ids']),
        compatible_slots=entry['compatible_slots'], socket_count=len(entry['sockets']), socket_types=entry['sockets'],
        unique_group=unique_group, max_equipped=entry['max_equipped'],
        stats_json=entry['stats'], effects_json=[], source_json=[source],
        metadata={
            'variant_scope': pub.SCOPE, 'data_branch': 'ptr', 'wago_build': BUILD,
            'db2_base_level': entry['db2_base_level'], 'ptr_item': facts,
            'primary_stat_values': {k: v + entry['stats'].get(k, 0) for k, v in entry['primary'].items()},
            'ptr_localization': {'name_zh': entry['name_zh'], 'description_zh': entry['description_zh'],
                                 'ptr_text_sources': text_sources, 'sources': [source]},
            'tooltip_evidence': entry['tooltip_evidence'],
            'fabled': {'package': pub.REVIEWED_SHA256, 'stats': entry['fabled_stats']},
        },
    )


def ingest(path=None, token=None):
    data = load(path)

    def rows(model):
        return model.objects.select_for_update() if token is not None else model.objects.all()

    with transaction.atomic():
        pointer = rows(WowDataUpdateState).filter(branch='ptr', published_build__startswith=PTR_MAJOR_VERSION + '.').first()
        talents = list(rows(WowTalentVersion).filter(
            branch='ptr', is_active=True, current_build__startswith=PTR_MAJOR_VERSION + '.')
                       .order_by('pk').values_list('pk', 'current_build'))
        require(pointer and talents, 'PTR build changed')
        season = rows(SeasonMeta).filter(
            season_key=PTR_SEASON, game_build=BUILD, gear_batch_key=BATCH,
            gear_sync_status='ready', is_active=False, gear_sync_report__preview_digest=OVERLAY,
        ).first()
        require(season is not None, 'PTR season/batch changed')
        ids = [entry['item_id'] for entry in data['items']]
        items = WowItemSnapshot.objects.in_bulk(ids, field_name='item_id')
        pending = {
            ident: _variant(season, items.get(ident), entry, data['source'])
            for ident, entry in zip(ids, data['items'])
        }
        dedicated = rows(Variant).filter(pub.reserved(), season=season, batch_key=BATCH).order_by('pk')
        existing_rows = list(dedicated)

        def fingerprints(variants):
            return {(row.item_id, row.variant_key): row_digest(row) for row in variants}

        require(not existing_rows or fingerprints(existing_rows) == fingerprints(pending.values()),
                '异闻装备现有记录不完整或有冲突')
        before = digest([pub.REVIEWED_SHA256, season.pk, pointer.pk, pointer.revision,
                         talents, [row.pk for row in existing_rows]])
        insert = 0 if existing_rows else len(pending)
        if token is not None:
            require(token == before, 'stale preflight token')
            if insert:
                for ident, row in pending.items():
                    row.item = items.get(ident) or WowItemSnapshot.objects.get_or_create(item_id=ident)[0]
                Variant.objects.bulk_create(pending.values())
                require(fingerprints(dedicated.all()) == fingerprints(pending.values()), '异闻装备写入回读不匹配')
        return dict(before=before, batch=BATCH, sha256=pub.REVIEWED_SHA256, items=len(ids), rows=len(pending),
                    existing=len(existing_rows), insert=insert, applied=token is not None)

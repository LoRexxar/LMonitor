"""Validate one sealed compiler output against the live central PTR anchors."""
import hashlib
import json
import math
from pathlib import Path
import re

from django.db import transaction

from botend.services.gear_builder_branch import PTR_MAJOR_VERSION
from botend.models import SeasonMeta, WowDataUpdateState, WowItemVariantSnapshot as Variant, WowTalentVersion
from botend.services import ptr_keystone as pub
from botend.services.gear_builder import PRIMARY_STAT_KEYS, STAT_KEYS
from botend.services.ptr_journal_difficulty import BATCH, BUILD, OVERLAY, PTR_SEASON, digest
from botend.services.variant_text import prepare_effects


def require(ok, message):
    if not ok:
        raise ValueError(message)


def keys(obj, names):
    require(isinstance(obj, dict) and obj.keys() == set(names.split()), 'unexpected/missing fields: ' + names)


def positive(value):
    return type(value) is int and value > 0


def sha(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value)


def unique_object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), 'duplicate JSON field')
    return obj


def load(path):
    raw = Path(path).read_bytes()
    require(sha(pub.REVIEWED_SHA256) and hashlib.sha256(raw).hexdigest() == pub.REVIEWED_SHA256,
            'no reviewed package or SHA256 mismatch')
    data = json.loads(raw, object_pairs_hook=unique_object)
    keys(data, 'schema season build batch branch tracks items curve_sha256 pool_sha256')
    require(type(data['schema']) is int and (data['schema'], data['season'], data['build'], data['batch'], data['branch'])
            == (1, PTR_SEASON, BUILD, BATCH, 'ptr'), 'wrong release coordinates')
    require(sha(data['pool_sha256']) and sha(data['curve_sha256']), 'missing pool/curve provenance')
    tracks = data['tracks']
    keys(tracks, 'hero myth')
    for levels in tracks.values():
        require(isinstance(levels, list) and levels and all(map(positive, levels)) and levels == sorted(set(levels)),
                'invalid rank curve')
    require(isinstance(data['items'], list) and data['items'] and
            len(data['items']) * sum(map(len, tracks.values())) == pub.REVIEWED_ROWS, 'wrong sealed denominator')
    for entry in data['items']:
        keys(entry, 'item_id identity owners anchor_sha256 ranks')
        require(positive(entry['item_id']) and isinstance(entry['identity'], str) and
                re.fullmatch('[a-z0-9-]{1,40}', entry['identity']) and sha(entry['anchor_sha256']), 'invalid item identity')
    return data


def anchor_sources(anchor, entry):
    meta = anchor.metadata
    item = entry['item_id']
    facts = meta.get('ptr_item') or {}
    require(anchor.variant_key == f'ptr2-tooltip:{anchor.item_level}' and anchor.item_level > 0 and
            meta.get('variant_scope') == 'ptr-2-default' and facts.get('source') == 'wowhead_ptr_2' and
            facts.get('catalog_type') == 'equipment' and facts.get('item_class_id') in (2, 4) and
            anchor.compatible_slots and meta.get('tooltip_evidence', {}).get('sha256') == entry['anchor_sha256'] and
            meta['tooltip_evidence'].get('url') == f'https://nether.wowhead.com/ptr-2/tooltip/item/{item}?locale=enus',
            f'PTR equipment anchor mismatch: {item}')
    owners = entry['owners']
    require(isinstance(owners, list) and owners and all(isinstance(p, list) and len(p) == 2 and
            all(map(positive, p)) for p in owners), 'invalid owners')
    def by_owner(rows):
        return {(s['instance_id'], s['encounter_id']): s for s in rows if s['type'] == 'dungeon'}
    raw = by_owner(anchor.source_json)
    localized = by_owner((meta.get('ptr_localization') or {}).get('sources', []))
    wanted = set(map(tuple, owners))
    require(len(wanted) == len(owners) and wanted <= raw.keys(), f'unmatched/duplicate dungeon owner: {item}')
    return [dict(raw[p], **{k:v for k,v in localized.get(p, {}).items()
                            if k in ('instance_zh', 'encounter_zh', 'ptr_text_sources')},
                 type='mythic_plus', type_zh='大秘境') for p in sorted(wanted)]


def validate_role_modifiers(effect):
    # Only the rank layout observed on the Burning Arrow: an explicit default
    # multiplier at each point, one alternate, no replacements/suffixes.
    require(effect.keys() <= {'description', 'description_zh', 'ptr_text_sources', 'ptr_spell_template',
                              'spell_id', 'spell_role_modifiers', 'rank_points', 'linked_spell_ids', 'reviewed_base_en'}, 'unsupported rank effect fields')
    points = re.findall(r'\(\s*(?:[0-9,]+\s*\*\s*1|1\s*\*\s*[0-9,]+)\s*\)', effect['description'])
    mods = effect.get('spell_role_modifiers')
    if 'spell_role_modifiers' not in effect:
        require(not points and effect.get('spell_id') != 1323750, 'missing spell role modifiers')
        return
    require(positive(effect.get('spell_id')) and isinstance(mods, dict) and mods and points,
            'unbound spell role modifiers')
    for spell, rows in mods.items():
        require(isinstance(spell, str) and re.fullmatch('[1-9][0-9]*', spell) and isinstance(rows, list)
                and len(rows) == len(points) and all(row in (['', '0.66', ''], ['1', '0.66', '']) for row in rows),
                'unsupported spell role modifier layout')
    require(all(sum(rows[i][0] == '1' for rows in mods.values()) == 1 for i in range(len(points))),
            'ambiguous default spell multiplier')


def rank_fields(entry, rank, tracks, anchor, sources, data):
    facts = anchor.metadata['ptr_item']
    weapon = facts['item_class_id'] == 2
    shield = (facts['item_class_id'], facts['item_subclass_id']) == (4, 6)
    keys(rank, 'track rank item_level bonus_ids stats primary effects sockets evidence_sha256 quality'
         + (' damage_school' if weapon else '') + (' block' if shield else ''))
    require(type(rank['quality']) is int and rank['quality'] == 4, 'expected observed epic rank quality')
    if weapon:
        require(rank['damage_school'] in ('untyped', 'shadow'), 'unsupported weapon damage school')
    if shield:
        require(positive(rank['block']), 'invalid shield block')
    track, index, level = rank['track'], rank['rank'], rank['item_level']
    require(isinstance(track, str) and track in tracks and positive(index) and index <= len(tracks[track]) and
            positive(level) and level == tracks[track][index - 1], 'rank outside verified curve')
    bonuses = rank['bonus_ids']
    require(isinstance(bonuses, list) and bonuses and all(map(positive, bonuses)) and
            len(set(bonuses)) == len(bonuses), 'invalid bonus identity')
    stats, primary, effects, sockets = (rank[k] for k in ('stats', 'primary', 'effects', 'sockets'))
    for amounts, allowed in ((stats, {*STAT_KEYS, 'weapon_speed'} if weapon else set(STAT_KEYS)), (primary, PRIMARY_STAT_KEYS)):
        require(isinstance(amounts, dict) and amounts.keys() <= allowed and all(type(n) in (int, float) and
                math.isfinite(n) and n > 0 for n in amounts.values()), 'invalid attributes')
    require(isinstance(effects, list) and all(isinstance(e, dict) and isinstance(e.get('description'), str) and
            e['description'].strip() for e in effects) and (stats or primary or effects or sockets) and
            (not anchor.effects_data or effects), 'missing rank attributes/effects')
    require(isinstance(sockets, list) and all(isinstance(s, str) and re.fullmatch('[a-z_]{1,32}', s)
            for s in sockets) and sha(rank['evidence_sha256']), 'invalid sockets or evidence')
    refresh = anchor.metadata.get('ptr_effect_refresh')
    if refresh:
        require(refresh['build'] == BUILD and all(e.get('spell_id') in refresh['spell_ids'] for e in effects),
                '大秘境包与已刷新特效的构建或法术不一致')
    for effect in effects:
        validate_role_modifiers(effect)
        if 'rank_points' in effect:
            from botend.services.ptr_keystone_text import NUM, rank_effect_row
            points = effect['rank_points']
            require(positive(effect.get('spell_id')) and isinstance(points, list) and all(
                isinstance(p, list) and len(p) == 3 and type(p[0]) is int and
                0 <= p[0] < len(NUM.findall(effect['description'])) and positive(p[1]) and
                isinstance(p[2], str) and re.fullmatch(r'[so][1-9][0-9]*', p[2]) for p in points)
                and [p[0] for p in points] == sorted({p[0] for p in points}), 'invalid rank point binding')
            projected = rank_effect_row(BUILD, entry['item_id'], effect)
            require(projected.get('description_zh') == effect.get('description_zh') and
                    projected['ptr_text_sources'] == effect.get('ptr_text_sources'), 'rank translation evidence mismatch')
    if weapon:
        require({'min_damage', 'max_damage', 'weapon_dps', 'weapon_speed'} <= stats.keys() and
                stats['min_damage'] <= stats['max_damage'], 'incomplete weapon attributes')
        require(round(stats['weapon_speed'], 2) == stats['weapon_speed'], 'unsupported weapon speed precision')
    # Only identity and verified field-local names travel from the default;
    # its tooltip layout, base stat/effect values and acquisition do not.
    localized = anchor.metadata.get('ptr_localization') or {}
    name_sources = localized.get('ptr_text_sources', {})
    meta = dict(variant_scope=pub.SCOPE, data_branch='ptr', ptr_item=dict(facts, quality=rank['quality'], description='', description_zh=''),
                tooltip_evidence=anchor.metadata['tooltip_evidence'],
                primary_stat_values={k: v + stats.get(k, 0) for k, v in primary.items()},
                ptr_localization=dict(name_zh=localized.get('name_zh', ''),
                    ptr_text_sources={k:v for k,v in name_sources.items() if k == 'name_zh'}, sources=sources),
                keystone=dict(package=pub.REVIEWED_SHA256, pool=data['pool_sha256'],
                    curve=data['curve_sha256'], evidence=rank['evidence_sha256'], identity=entry['identity'],
                    **{k: rank[k] for k in ('damage_school', 'block') if k in rank}))
    return dict(variant_key=f"{pub.PREFIX}{entry['identity']}:{track}:{index}:{level}", data_branch='ptr', game_build=BUILD,
                variant_type='drop_equipment', item_level=level, upgrade_track=track, track_rank=index,
                track_max_rank=len(tracks[track]), bonus_ids=sorted(bonuses), compatible_slots=anchor.compatible_slots,
                socket_count=len(sockets), socket_types=sockets, stats_json=stats, effects_json=effects,
                source_json=sources, metadata=meta, max_equipped=anchor.max_equipped)


def row_digest(row):
    fields = {f.attname:getattr(row, f.attname) for f in Variant._meta.concrete_fields
              if f.name not in ('id', 'created_at', 'updated_at', 'effects_json')}
    return digest({**fields, 'effects_json':row.effects_data})


def ingest(path, token=None):
    data = load(path)
    def rows(model):
        return model.objects.select_for_update() if token is not None else model.objects.all()
    with transaction.atomic():
        pointer = rows(WowDataUpdateState).filter(branch='ptr', published_build__startswith=PTR_MAJOR_VERSION + '.').first()
        talents = list(rows(WowTalentVersion).filter(
            branch='ptr', is_active=True, current_build__startswith=PTR_MAJOR_VERSION + '.').values_list('pk','current_build'))
        require(pointer and talents, 'active PTR build changed')
        season = rows(SeasonMeta).filter(season_key=PTR_SEASON, game_build=BUILD, gear_batch_key=BATCH,
            gear_sync_status='ready', is_active=False, gear_sync_report__preview_digest=OVERLAY).first()
        require(season is not None, 'PTR season/batch changed')
        batch = rows(Variant).filter(season=season, batch_key=BATCH).select_related('item').order_by('pk')
        ids = {entry['item_id'] for entry in data['items']}
        anchors = list(batch.filter(data_branch='ptr', game_build=BUILD, variant_type='drop_equipment',
                                    variant_key__startswith='ptr2-tooltip:', item__item_id__in=ids))
        by_item = {a.item.item_id:a for a in anchors}
        require(len(anchors) == len(ids) and by_item.keys() == ids, 'missing or duplicate PTR anchor')
        expected, pending, bonuses = {}, [], set()
        for entry in data['items']:
            anchor = by_item[entry['item_id']]
            sources = anchor_sources(anchor, entry)
            require(isinstance(entry['ranks'], list) and len(entry['ranks']) == sum(map(len, data['tracks'].values())),
                    'incomplete rank family')
            for rank in entry['ranks']:
                fields = rank_fields(entry, rank, data['tracks'], anchor, sources, data)
                key = (anchor.item_id, fields['variant_key'])
                bonus_key = (anchor.item_id, tuple(fields['bonus_ids']))
                require(key not in expected and bonus_key not in bonuses, 'duplicate rank or bonus identity')
                bonuses.add(bonus_key)
                row = Variant(season=season, item=anchor.item, batch_key=BATCH, **fields)
                expected[key] = row_digest(row)
                pending.append(row)
        dedicated = batch.filter(pub.reserved())
        def readback():
            return {(v.item_id, v.variant_key):row_digest(v) for v in dedicated.all()}
        existing = readback()
        require(not existing or existing == expected, 'existing dedicated rows are partial, extra or conflicting')
        before = digest([pub.REVIEWED_SHA256, season.pk, pointer.pk, pointer.revision, talents,
                         [(a.pk, row_digest(a)) for a in anchors],
                         list(dedicated.values_list('pk', flat=True)) if existing else []])
        if token is not None:
            require(token == before, 'stale preflight token')
            if not existing:
                for row in pending:
                    if row.item.variant_text_templates:
                        row.effects_json = prepare_effects(row.item, row.effects_json)
                Variant.objects.bulk_create(pending, batch_size=40)
                require(readback() == expected, 'central readback mismatch')
        return dict(before=before, batch=BATCH, sha256=pub.REVIEWED_SHA256, items=len(ids), rows=len(expected),
                    existing=len(existing), insert=len(pending) - len(existing), applied=token is not None)

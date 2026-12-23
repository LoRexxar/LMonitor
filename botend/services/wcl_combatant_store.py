"""Canonical immutable WCL facts and content-addressed documents.

Only this service writes compact facts. Legacy snapshots are read-only inputs.
All SQL scopes start with the report/fight unique-index prefix.
"""
from collections import defaultdict
from copy import deepcopy
import hashlib
import json
import re

from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q
from django.utils import timezone

from botend.constants.wow import resolve_spec_identity
from botend.models import WclCombatantDocument, WclCombatantFact, WclCombatantSnapshot, WclConsumableObservation

IDENTITY_KEYS = ('sourceID', 'specID')
ATTRIBUTE_KEYS = ('race', 'critMelee', 'critSpell', 'critRanged', 'hasteMelee',
                  'hasteSpell', 'hasteRanged', 'mastery', 'versatilityDamageDone',
                  'versatility', 'versa')
BATCH_SIZE = 100


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_json(value).encode('utf-8')).hexdigest()


def canonical_event(event):
    """Keep exactly the audited consumer contract, not transport metadata.

    Complete document lists are deep-copied, never trimmed or reordered.
    Optional missing/null documents mean unavailable, not an invented empty list.
    """
    if not isinstance(event, dict):
        raise ValueError('CombatantInfo event must be an object')
    result = {key: deepcopy(event[key]) for key in (*IDENTITY_KEYS, *ATTRIBUTE_KEYS) if key in event}
    if 'source' in event and isinstance(event['source'], dict):
        result['source'] = {key: deepcopy(event['source'][key])
                            for key in ('id', 'name', 'server') if key in event['source']}
    for key in ('gear', 'talentTree'):
        if event.get(key) is not None:
            if not isinstance(event[key], list):
                raise ValueError(f'CombatantInfo {key} must be a list')
            result[key] = deepcopy(event[key])
    return result


def _positive_int(value):
    if isinstance(value, bool):
        return None
    try:
        return int(value) if str(value).isdigit() and int(value) > 0 else None
    except (TypeError, ValueError):
        return None


def normalize_combatant_realm(value):
    return re.sub(r'[\s-]+', '', str(value or '')).casefold()


def match_combatant(events, record, class_name, spec_name, *, require_actor_id=False):
    """同场按角色名、服务器和专精核对身份，提供精确角色 ID 的路径可匹配空服务器。"""
    try:
        spec_id = resolve_spec_identity(class_name=class_name, spec_name=spec_name)[0]
    except ValueError:
        return None
    name = str(record.get('character_name') or '').strip().casefold()
    realm = normalize_combatant_realm(record.get('realm'))
    expected_actor = _positive_int(record.get('wcl_actor_id')) if require_actor_id else None
    if not name or name == 'anonymous' or (not expected_actor and (require_actor_id or not realm)):
        return None
    matches = []
    for event in events:
        if not isinstance(event, dict):
            continue
        source = event.get('source') or {}
        if not isinstance(source, dict):
            continue
        actor_id = _positive_int(event.get('sourceID'))
        if (actor_id and _positive_int(source.get('id')) == actor_id
                and (not require_actor_id or actor_id == expected_actor)
                and _positive_int(event.get('specID')) == spec_id
                and str(source.get('name') or '').strip().casefold() == name
                and normalize_combatant_realm(source.get('server')) == realm):
            matches.append(event)
    return matches[0] if len(matches) == 1 else None


def weapon_consumables(gear):
    """返回开场武器上的临时强化，缺少武器信息时返回空值。"""
    if not isinstance(gear, list):
        return None
    weapons = [item for index, item in enumerate(gear)
               if isinstance(item, dict) and _positive_int(item.get('id'))
               and item.get('slot', index) in (15, 16, 'main_hand', 'off_hand')]
    if not weapons:
        return None
    return sorted({enchant for item in weapons if (enchant := _positive_int(item.get('temporaryEnchant')))})


def _scope(keys):
    where = Q()
    for code, fight in keys:
        where |= Q(report_code=code, fight_id=fight)
    return where


class StoredCombatant(dict):
    """携带已入库、不可覆盖的日志身份；标识不进入业务 JSON。"""
    cache_token: tuple
    cache_identity: tuple


def _resolve_documents(documents):
    pending = [doc for doc in documents if not hasattr(doc, '_resolved_payload')]
    if not pending:
        return
    from .wcl_document_pack import read_document_payloads
    payloads = read_document_payloads(pending)
    for doc in pending:
        doc._resolved_payload = payloads[doc.content_hash]


def _project_fact(row):
    _resolve_documents(doc for doc in (row.gear_document, row.talent_document) if doc is not None)
    result = StoredCombatant({**deepcopy(row.identity_json), **deepcopy(row.attributes_json)})
    result.cache_identity = (row.report_code, row.fight_id, row.actor_id)
    result.cache_token = (row.report_code, row.fight_id, row.actor_id, row.canonical_hash)
    if row.gear_document_id is not None:
        result['gear'] = deepcopy(row.gear_document._resolved_payload)
    if row.talent_document_id is not None:
        result['talentTree'] = deepcopy(row.talent_document._resolved_payload)
    return result


def _compact_projections(queryset, *, identities_only, document_reads):
    if identities_only:
        for pk, code, fight, actor, identity, digest in queryset.values_list(
                'pk', 'report_code', 'fight_id', 'actor_id', 'identity_json', 'canonical_hash'):
            # Each row owns freshly decoded JSON; only wrap the identity dict.
            payload = StoredCombatant(identity)
            payload.cache_token = (code, fight, actor, digest)
            yield pk, (code, fight, actor), payload
    else:
        for row in _bind_documents(queryset, document_reads):
            yield row.pk, (row.report_code, row.fight_id, row.actor_id), _project_fact(row)


def _bind_documents(rows, reads):
    """合并读取装备及天赋正文，跨范围只复用不可变文档，不缓存人物匹配结果。"""
    rows = list(rows)
    ids = {pk for row in rows for pk in (row.gear_document_id, row.talent_document_id)
           if pk is not None}
    if not ids:
        return rows
    database = rows[0]._state.db
    def load(missing):
        documents = WclCombatantDocument.objects.using(database).in_bulk(missing)
        _resolve_documents(documents.values())
        return documents

    documents = reads.many(('wcl-documents', database), ids, load)
    for row in rows:
        for field in ('gear_document', 'talent_document'):
            pk = getattr(row, field + '_id')
            if pk is not None:
                if pk not in documents:
                    raise WclCombatantDocument.DoesNotExist('日志事实引用的正文缺失')
                setattr(row, field, documents[pk])
    return rows


def load_facts(records, *, fetched_before=None, identities_only=False, actor_ids_by_fight=None,
               document_reads=None, include_consumables=False):
    """按战斗有界读取，可限于已核对身份的角色；空角色范围不读取整场。"""
    keys = set()
    for record in records:
        code, fight = record.get('report_code'), _positive_int(record.get('fight_id'))
        if isinstance(code, str) and code and fight:
            keys.add((code, fight))
    keys = sorted(keys)
    actor_scopes = None
    if actor_ids_by_fight is not None:
        actor_scopes = {key: sorted({actor for value in actor_ids_by_fight.get(key, ())
                                    if (actor := _positive_int(value)) is not None}) for key in keys}
        keys = [key for key in keys if actor_scopes[key]]
    result = defaultdict(list)
    if not identities_only and document_reads is None:
        from .aggregation_dependency_reads import DependencyReads
        document_reads = DependencyReads()
    for start in range(0, len(keys), BATCH_SIZE):
        batch = keys[start:start + BATCH_SIZE]
        if actor_scopes is None:
            where = _scope(batch)
        else:
            where = Q()
            for code, fight in batch:
                where |= Q(report_code=code, fight_id=fight, actor_id__in=actor_scopes[code, fight])
        compact = WclCombatantFact.objects.filter(where)
        legacy = WclCombatantSnapshot.objects.filter(where)
        if fetched_before is not None:
            compact = compact.filter(fetched_at__lte=fetched_before)
            legacy = legacy.filter(fetched_at__lte=fetched_before)
        actors = {}
        compact_ids = []
        for pk, key, payload in _compact_projections(
                compact, identities_only=identities_only, document_reads=document_reads):
            compact_ids.append(pk)
            actors[key] = payload
        # Inspect only legacy identities first: never transfer its large raw
        # JSON when a compact actor already satisfies the requested cutoff.
        missing_ids = [row['pk'] for row in legacy.values('pk', 'report_code', 'fight_id', 'actor_id')
                       if (row['report_code'], row['fight_id'], row['actor_id']) not in actors]
        for offset in range(0, len(missing_ids), 200):
            fields = (tuple('payload_json__' + key for key in (*IDENTITY_KEYS, 'source'))
                      if identities_only else ('payload_json',))
            for row in WclCombatantSnapshot.objects.filter(pk__in=missing_ids[offset:offset + 200]).values(
                    'report_code', 'fight_id', 'actor_id', *fields):
                # 旧表由数据库提取身份字段，不传输或反序列化装备、天赋原文。
                payload = ({key: row['payload_json__' + key] for key in (*IDENTITY_KEYS, 'source')}
                           if identities_only else row['payload_json'])
                if isinstance(payload, dict) and _positive_int(payload.get('sourceID')) == row['actor_id']:
                    actors[(row['report_code'], row['fight_id'], row['actor_id'])] = canonical_event(payload)
        # Copy+retire commits atomically, but READ COMMITTED SELECTs can straddle
        # that commit in either legacy query. Re-read after all legacy payloads:
        # an actor is then present in legacy or compact (facts are immutable and
        # not GC'd during retirement). Compact still wins. Exclude exact PKs,
        # not a max-PK watermark: a lower allocated PK can commit later.
        # Already projected documents are never transferred a second time.
        catchup = compact.exclude(pk__in=compact_ids)
        for _, key, payload in _compact_projections(
                catchup, identities_only=identities_only, document_reads=document_reads):
            actors[key] = payload
        if actors and include_consumables:
            usage = WclConsumableObservation.objects.filter(where)
            if fetched_before is not None:
                usage = usage.filter(fetched_at__lte=fetched_before)
            fields = ('report_code', 'fight_id', 'actor_id', 'pk')
            if not identities_only:
                fields += ('payload',)
            for code, fight, actor, pk, *values in usage.values_list(*fields):
                payload = actors.get((code, fight, actor))
                if payload is None:
                    continue
                payload['consumables'] = True if identities_only else values[0]
                if hasattr(payload, 'cache_token'):
                    payload.cache_token += (pk,)
                if hasattr(payload, 'cache_identity'):
                    payload.cache_identity += (pk,)
        for (code, fight, actor), payload in sorted(actors.items()):
            result[(code, fight)].append(payload)
    return result


def _persist_chunk(code, inputs, fetched_at, fetched_at_by_fight):
    """One bounded insert batch; caller owns transaction and rollback."""
    keys = sorted({(code, fight) for fight, actor in inputs})
    where = Q()
    for fight, actor in sorted(inputs):
        where |= Q(report_code=code, fight_id=fight, actor_id=actor)
    # Lock only exact requested identities, select light PKs first, then fetch
    # raw JSON by those PKs without ordering. No fight/actor Cartesian expansion.
    legacy_rows = list(WclCombatantSnapshot.objects.select_for_update().filter(where)
                       .only('id', 'report_code', 'fight_id', 'actor_id', 'fetched_at').order_by('pk'))
    raw_by_pk = dict(WclCombatantSnapshot.objects.filter(pk__in=[row.pk for row in legacy_rows])
                     .order_by().values_list('pk', 'payload_json'))
    for row in legacy_rows:
        row.payload_json = raw_by_pk[row.pk]
    legacy = {(row.fight_id, row.actor_id): row for row in legacy_rows}
    documents = {}
    for raw, canonical in inputs.values():
        for field, kind in (('gear', 'gear'), ('talentTree', 'talents')):
            if field in canonical:
                payload = canonical[field]
                digest = _hash([kind, payload])
                documents[digest] = (kind, payload)
    docs = {row.content_hash: row for row in WclCombatantDocument.objects.select_for_update().filter(
        content_hash__in=sorted(documents)).order_by('content_hash')}
    missing = {digest: value for digest, value in documents.items() if digest not in docs}
    if missing:
        from .wcl_document_pack import append_documents, external_storage_enabled
        index = append_documents(missing) if external_storage_enabled() else {}
        pending_docs = []
        for digest, (kind, payload) in sorted(missing.items()):
            doc = WclCombatantDocument(kind=kind, content_hash=digest, payload=payload)
            if digest in index:
                doc.storage_pack, doc.storage_offset, doc.storage_length = index[digest]
                doc.payload = []
            pending_docs.append(doc)
        WclCombatantDocument.objects.bulk_create(pending_docs, ignore_conflicts=True, batch_size=200)
        docs.update({row.content_hash: row for row in WclCombatantDocument.objects.select_for_update().filter(
            content_hash__in=sorted(missing)).order_by('content_hash')})
    _resolve_documents(docs.values())
    for digest, (kind, payload) in documents.items():
        if digest not in docs or docs[digest].kind != kind or _json(docs[digest]._resolved_payload) != _json(payload):
            raise ValueError('CombatantInfo document hash collision')
    # A uniqueness race rolls back the entire bulk INSERT savepoint. Locking
    # reads re-match winners; never silently accept a conflicting canonical fact.
    for attempt in range(3):
        existing = {(row.fight_id, row.actor_id): row for row in
                    WclCombatantFact.objects.select_for_update().filter(where)}
        pending = []
        for (fight, actor), (raw, canonical) in sorted(inputs.items()):
            digest = _hash(canonical)
            old = legacy.get((fight, actor))
            if old is not None and _hash(canonical_event(old.payload_json)) != digest:
                raise ValueError('Conflicting legacy CombatantInfo fact')
            current = existing.get((fight, actor))
            if current is not None:
                if current.canonical_hash != digest:
                    raise ValueError('Conflicting immutable CombatantInfo fact')
                continue
            pending.append(WclCombatantFact(
                report_code=code, fight_id=fight, actor_id=actor,
                identity_json={key: canonical[key] for key in (*IDENTITY_KEYS, 'source') if key in canonical},
                attributes_json={key: canonical[key] for key in ATTRIBUTE_KEYS if key in canonical},
                gear_document=docs.get(_hash(['gear', canonical['gear']])) if 'gear' in canonical else None,
                talent_document=docs.get(_hash(['talents', canonical['talentTree']])) if 'talentTree' in canonical else None,
                fetched_at=old.fetched_at if old is not None else fetched_at_by_fight.get(fight, fetched_at),
                source_hash=_hash(raw), canonical_hash=digest))
        try:
            with transaction.atomic():
                WclCombatantFact.objects.bulk_create(pending, batch_size=200)
            return len(pending)
        except IntegrityError:
            if attempt == 2:
                raise
    return 0


def persist_events(report_code, by_fight, *, fetched_at=None, fetched_at_by_fight=None):
    """Bulk-insert all validated actors, refusing canonical conflicts atomically.

    Report input must have passed _validated_events; identity assertions here
    also prevent accidental cross-fight/actor writes by standalone callers.
    Original legacy and existing compact fetched_at clocks never move forward.
    """
    if not isinstance(report_code, str) or not report_code or len(report_code) > 50:
        raise ValueError('Invalid CombatantInfo report code')
    fetched_at = fetched_at if fetched_at is not None else timezone.now()
    fetched_at_by_fight = fetched_at_by_fight or {}
    written = 0
    with transaction.atomic():
        inputs = {}
        for fight, events in by_fight.items():
            fight = _positive_int(fight)
            if not fight:
                raise ValueError('Invalid CombatantInfo fight')
            for raw in events:
                canonical = canonical_event(raw)
                actor = _positive_int(canonical.get('sourceID'))
                if (not actor or _positive_int((canonical.get('source') or {}).get('id')) != actor
                        or ('fight' in raw and _positive_int(raw['fight']) != fight)):
                    raise ValueError('Inconsistent CombatantInfo identity')
                key = (fight, actor)
                if key in inputs and _hash(inputs[key][1]) != _hash(canonical):
                    raise ValueError('Conflicting CombatantInfo batch actors')
                inputs[key] = (raw, canonical)
                if len(inputs) >= BATCH_SIZE:
                    written += _persist_chunk(report_code, inputs, fetched_at, fetched_at_by_fight)
                    inputs = {}
        if inputs:
            written += _persist_chunk(report_code, inputs, fetched_at, fetched_at_by_fight)
    return written


def fact_revisions(records):
    """按报告、战斗查询轻量版本，避免无关事实使人物缓存整体失效。

    同时记录行数与最大主键，识别较小主键延迟提交和旧表退役。
    正事实不可变；不读取身份、属性或共享文档。
    """
    keys = set()
    for record in records:
        code, fight = record.get('report_code'), _positive_int(record.get('fight_id'))
        if isinstance(code, str) and code and fight:
            keys.add((code, fight))
    keys = sorted(keys)
    versions = {key: [(0, None), (0, None)] for key in keys}
    for start in range(0, len(keys), BATCH_SIZE):
        where = _scope(keys[start:start + BATCH_SIZE])
        for index, model in enumerate((WclCombatantSnapshot, WclCombatantFact)):
            rows = model.objects.filter(where).order_by().values('report_code', 'fight_id').annotate(
                count=Count('pk'), last_id=Max('pk'))
            for row in rows:
                versions[row['report_code'], row['fight_id']][index] = (row['count'], row['last_id'])
    return versions


def fact_revision():
    """Index-backed maxima, including read-only compatibility rows."""
    return tuple(model.objects.order_by('-pk').values_list('pk', flat=True).first()
                 for model in (WclCombatantSnapshot, WclCombatantFact))

"""Top20缺失资料的本地榜单回填：批量查询、只缓存引用及缺失复核期限。"""
from collections import defaultdict
from datetime import timedelta
from types import MappingProxyType

from django.db.models import Count, Max, Q
from django.utils import timezone

from botend.models import SpecDungeonRanking, SpecRaidRanking, WowRealmDirectory
from botend.services.wcl_combatant_store import fact_revisions
from botend.raiderio_identity import normalized_name
from botend.services.spec_aggregation_cache import load_state, save_state
from botend.services.spec_stats_snapshot import content_digest


RECHECK = timedelta(hours=24)
MODELS = {'dungeon': SpecDungeonRanking, 'raid': SpecRaidRanking}


def _central_candidates(qs, where, targets, cls, spec, *, to_canonical, hydrated=None):
    """只读中央日志，按榜单的新旧顺序选择可复用的装备或天赋。"""
    from .wcl_combatant_snapshot import (
        _fact_read_batches, _load_facts, _fight_key, match_combatant, combatant_gear, _enchant_catalog,
    )
    from botend.controller.plugins.portal.SpecDetailBase import SpecDetailBase
    if not targets:
        return {}

    def match(events, row, key):
        # 榜单和战斗来源也可能使用不同语言。先统一同服别名，再按整场校验唯一角色和专精。
        reg, realm, _ = key
        if (reg, normalized_name(row['realm'])) in to_canonical:
            normalized = []
            for event in events:
                if not isinstance(event, dict) or not isinstance(event.get('source'), dict):
                    continue
                source = event['source']
                server = normalized_name(str(source.get('server') or ''))
                if to_canonical.get((reg, server)) == realm:
                    normalized.append({**event, 'source': {**source, 'server': row['realm']}})
            events = normalized
        return match_combatant(events, row, cls, spec)

    rows = [row for row in qs.filter(where, fight_id__gt=0).exclude(report_code='').order_by(
        '-last_updated', '-pk').values('pk', 'report_code', 'fight_id', 'character_name', 'realm', 'region')
        if _canonical_identity(row['region'], row['realm'], row['character_name'], to_canonical) in targets]
    positions = {row['pk']: i for i, row in enumerate(rows)}
    selected = {}
    for batch, references in _fact_read_batches(rows):
        # 先对整场轻量身份做唯一匹配，再按报告、战斗、角色读取详情。
        # 身份重名、服务器或专精不匹配时，不能通过缩小详情范围绕过校验。
        identities = _load_facts(references, identities_only=True)
        actor_scopes, matches = defaultdict(set), {}
        for row in batch:
            key = _canonical_identity(row['region'], row['realm'], row['character_name'], to_canonical)
            if key not in targets or (key in selected and positions[selected[key][0]] < positions[row['pk']]):
                continue
            fight = _fight_key(row)
            event = match(identities.get(fight, []), row, key)
            if event is not None:
                actor = int(event['sourceID'])
                actor_scopes[fight].add(actor)
                matches[row['pk']] = actor
        del identities
        if not matches:
            continue
        facts = _load_facts(references, actor_ids_by_fight=actor_scopes)
        by_actor = {(code, fight, int(event['sourceID'])): event
                    for (code, fight), events in facts.items() for event in events}
        for row in batch:
            if row['pk'] not in matches:
                continue
            key = _canonical_identity(row['region'], row['realm'], row['character_name'], to_canonical)
            if key in selected and positions[selected[key][0]] < positions[row['pk']]:
                continue
            event = by_actor.get((*_fight_key(row), matches[row['pk']]))
            event = match([event], row, key)
            talents = SpecDetailBase.parse_wcl_talent_tree((event or {}).get('talentTree') or [])
            if talents or (event and combatant_gear(event.get('gear'))):
                selected[key] = (row['pk'], talents, event)
    if hydrated is None:
        hydrated = qs.in_bulk([value[0] for value in selected.values()]) if selected else {}
    catalog = _enchant_catalog([value[2] for value in selected.values()]) if selected else {}
    result = {}
    for key, (pk, talents, event) in selected.items():
        if pk in hydrated:
            row = hydrated[pk]
            if _canonical_identity(row.region, row.realm, row.character_name, to_canonical) != key:
                continue
            row.talents_json = row.talents_json or talents
            row.gear_json = combatant_gear(event.get('gear'), catalog) or row.gear_json
            result[key] = row
    return result


def identity(region, realm, name):
    values = [str(value or '').strip() for value in (region, realm, name)]
    return tuple(normalized_name(value) for value in values) if all(values) else None


def _realm_directory(regions):
    aliases = defaultdict(set)
    owners = defaultdict(set)
    for region, slug, name, localized in WowRealmDirectory.objects.filter(region__in=regions).values_list(
            'region', 'slug', 'name', 'localized_name'):
        reg, canonical = normalized_name(region), normalized_name(slug)
        if not canonical:
            continue
        for alias in (slug, name, localized):
            if alias.strip():
                aliases[reg, canonical].add(alias)
                owners[reg, normalized_name(alias)].add(canonical)
    # 若别名恰好与另一服的 slug 冲突，也不能让原名回退与规范键相撞。
    unique = {key: slug for key, values in owners.items() if len(values) == 1
              for slug in values if len(owners[key[0], slug]) == 1}
    return MappingProxyType(unique), MappingProxyType({key: tuple(sorted(values)) for key, values in aliases.items()})


def _canonical_identity(region, realm, name, to_canonical):
    key = identity(region, realm, name)
    if key:
        reg, server, character = key
        return reg, to_canonical.get((reg, server), server), character


def _target_where(players, *, to_canonical=None, to_aliases=None):
    where = Q()
    for player in players:
        reg, server, _ = identity(player['region'], player['realm'], player['name'])
        slug = (to_canonical or {}).get((reg, server))
        aliases = (to_aliases or {}).get((reg, slug), ())
        where |= Q(region__iexact=player['region'], realm__in=sorted({player['realm'], *aliases}),
                   character_name=player['name'])
    return where


def _target_fact_versions(queries, targets, to_canonical, to_aliases):
    """只检查当前候选人物的榜单战斗引用，查询与传输均不含大 JSON。"""
    references = defaultdict(set)
    players = list(targets.values())
    for start in range(0, len(players), 100):
        where = _target_where(players[start:start + 100], to_canonical=to_canonical, to_aliases=to_aliases)
        for qs in queries.values():
            rows = qs.filter(where, fight_id__gt=0).exclude(report_code='').order_by().values(
                'region', 'realm', 'character_name', 'report_code', 'fight_id')
            for row in rows:
                key = _canonical_identity(row['region'], row['realm'], row['character_name'], to_canonical)
                if key in targets:
                    references[key].add((row['report_code'], row['fight_id']))
    fights = set().union(*references.values()) if references else set()
    versions = fact_revisions([{'report_code': code, 'fight_id': fight} for code, fight in fights])
    return {key: content_digest([[code, fight, versions[code, fight]]
                                 for code, fight in sorted(references.get(key, ()))])
            for key in targets}


def ranking_fallbacks(season, players, *, write_cache=True):
    """复用同一来源版本下的结果；大JSON仅加载最终命中的人物行。"""
    players = list(players)
    to_canonical, to_aliases = _realm_directory({normalized_name(p['region']) for p in players if p.get('region')})
    groups, originals = defaultdict(dict), {}
    for player in players:
        key = _canonical_identity(player.get('region'), player.get('realm'), player.get('name'), to_canonical)
        cls, spec = player.get('_class_name'), player.get('_spec_name')
        if key and cls and spec:
            groups[cls, spec][key] = player
            original = identity(player['region'], player['realm'], player['name'])
            originals[original, cls, spec] = (key, cls, spec)
    result, counts = {}, {'candidates': 0, 'cache_hits': 0, 'queried': 0}
    if not groups:
        return result, counts
    now = timezone.now().timestamp()
    for (cls, spec), targets in groups.items():
        counts['candidates'] += len(targets)
        queries = {kind: model.objects.filter(season_id=season.pk, class_name=cls, spec_name=spec)
                   for kind, model in MODELS.items()}
        # 每个专精只读两份标量版本；新增、替换、删除及正常更新时间变化均失效。
        revisions = {kind: qs.aggregate(count=Count('pk'), newest=Max('last_updated'), last_id=Max('pk'))
                     for kind, qs in queries.items()}
        fingerprint = content_digest(['player-ranking-reuse-v4-realm-directory', revisions,
                                      getattr(season, 'game_build', ''), getattr(season, 'rio_season', '')])
        facts_versions = _target_fact_versions(queries, targets, to_canonical, to_aliases)
        scope = f'player-ranking:{cls}:{spec}'
        cached = load_state(season.pk, scope, fingerprint) or {}
        cached = cached if isinstance(cached, dict) else {}
        entries, refs, pending = {}, {}, {}
        for key, player in targets.items():
            digest = content_digest(key)
            entry = cached.get(digest)
            stamp = entry.get('checked_at') if isinstance(entry, dict) else None
            ref = entry.get('ref') if isinstance(entry, dict) else None
            valid_ref = ref is None or (isinstance(ref, list) and len(ref) == 2
                                       and ref[0] in MODELS and type(ref[1]) is int)
            if (type(stamp) in (int, float) and 0 <= now - stamp < RECHECK.total_seconds() and valid_ref
                    and entry.get('facts_version') == facts_versions[key]):
                entries[digest] = entry
                refs[key] = ref
                counts['cache_hits'] += 1
            else:
                pending[key] = player
        # 缓存只保存行引用；行丢失时本轮重新查，不把旧引用永久当作成功。
        loaded = {}
        for kind, qs in queries.items():
            ids = [ref[1] for ref in refs.values() if ref and ref[0] == kind]
            if ids:
                loaded[kind] = qs.in_bulk(ids)
        central_refs = defaultdict(dict)
        for key, ref in list(refs.items()):
            if ref:
                row = loaded.get(ref[0], {}).get(ref[1])
                if row is None or _canonical_identity(row.region, row.realm, row.character_name, to_canonical) != key:
                    pending[key] = targets[key]
                    counts['cache_hits'] -= 1
                elif row.talents_json and row.gear_json:
                    result[key, cls, spec] = row
                elif row.report_code and (row.fight_id or 0) > 0:
                    central_refs[ref[0]][key] = row.pk
                elif row.talents_json or row.gear_json:
                    result[key, cls, spec] = row
                else:
                    pending[key] = targets[key]
                    counts['cache_hits'] -= 1
        for kind, target_refs in central_refs.items():
            projected = _central_candidates(queries[kind], Q(pk__in=list(target_refs.values())),
                                            target_refs, cls, spec, to_canonical=to_canonical, hydrated=loaded[kind])
            for key, pk in target_refs.items():
                row = projected.get(key, loaded[kind][pk])
                if row.talents_json or row.gear_json:
                    result[key, cls, spec] = row
                else:
                    pending[key] = targets[key]
                    counts['cache_hits'] -= 1
        counts['queried'] += len(pending)
        unresolved = dict(pending)
        for kind, qs in queries.items():
            if not unresolved:
                break
            where = _target_where(unresolved.values(), to_canonical=to_canonical, to_aliases=to_aliases)
            selected = {}
            for row in qs.filter(where).exclude(talents_json=[]).order_by('-last_updated', '-pk').values(
                    'pk', 'region', 'realm', 'character_name'):
                key = _canonical_identity(row['region'], row['realm'], row['character_name'], to_canonical)
                if key in unresolved:
                    selected.setdefault(key, row['pk'])
            hydrated = qs.in_bulk(selected.values()) if selected else {}
            partial = {key: pk for key, pk in selected.items() if pk in hydrated and not hydrated[pk].gear_json
                       and hydrated[pk].report_code and (hydrated[pk].fight_id or 0) > 0}
            if partial:
                _central_candidates(qs, Q(pk__in=partial.values()), partial, cls, spec,
                                    to_canonical=to_canonical, hydrated=hydrated)
            for key, pk in selected.items():
                row = hydrated.get(pk)
                if row is None or _canonical_identity(row.region, row.realm, row.character_name, to_canonical) != key:
                    continue
                result[key, cls, spec] = row
                entries[content_digest(key)] = {'checked_at': now, 'ref': [kind, pk],
                                                'facts_version': facts_versions[key]}
                unresolved.pop(key)
            if unresolved:
                for key, row in _central_candidates(qs, where, unresolved, cls, spec, to_canonical=to_canonical).items():
                    result[key, cls, spec] = row
                    entries[content_digest(key)] = {'checked_at': now, 'ref': [kind, row.pk],
                                                    'facts_version': facts_versions[key]}
                    unresolved.pop(key)
        for key in unresolved:
            entries[content_digest(key)] = {'checked_at': now, 'ref': None,
                                            'facts_version': facts_versions[key]}
        if pending and write_cache:
            # 每个专精仅保存当前候选的轻量引用，不存装备、天赋或历史人物全集。
            save_state(season.pk, scope, fingerprint, entries)
    return {original: result[key] for original, key in originals.items() if key in result}, counts

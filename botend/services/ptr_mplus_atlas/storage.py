"""事务内发布客户端资料及按副本物化的查询数据。"""

import hashlib
import json
import re
from collections import Counter, defaultdict
from copy import deepcopy
from itertools import zip_longest
from datetime import timedelta
from pathlib import Path
from statistics import median

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from botend.models import PtrAtlasAsset, PtrAtlasAttempt, PtrAtlasBuild, PtrAtlasDungeon, PtrAtlasSample, PtrMplusFight, PtrMplusSample
from botend.journal_models import JournalState
from botend.services import journal_ptr_season as season
from botend.services.wow_instance_changes import BUILD
from botend.services.wow_instance_spell_text import clean, is_section_title, is_translated_chinese
from botend.services.ptr_mplus_collector import PtrWclClient
from .client_data import (ALERT_KEYS, JOURNAL_NPC_NAMES, build_sources, canonical, creature_data,
                          enemy_forces, include_links, map_data, related_description, skill_sections, spell_data, spell_key)
from .portraits import load_portraits
from .localization import localize, official_text, restore_section_names
from .npc_control import control_groups, fetch_control
from .observations import BOSS_NPCS, MAPS, ZONE, collect_observations, duplicate_run, fight_evidence, roster
from .mechanics import refresh_evidence
from .targeting import merge, target_counts, targets
from .wcl import SampleUnavailable, fetch_report

PUBLIC_SAMPLE_LIMIT = 5
MIN_KEYSTONE_LEVEL = 15
ROLES = ('boss', 'summon', 'enemy', 'unknown')


def ptr_builds():
    # 初版图鉴未记来源字段。明确标为其他产品的记录不得参与展示、迁移或清理。
    return PtrAtlasBuild.objects.exclude(sources__has_key='archived').filter(
        Q(sources__branch='ptr', sources__product='wowxptr') |
        (Q(zone_id=ZONE) & ~Q(sources__has_key='branch') & ~Q(sources__has_key='product')))


def current_build():
    return ptr_builds().defer(
        'sources', 'translations').order_by('-released_at', '-version').first()


def asset_rows(images):
    for digest, content in images.items():
        yield PtrAtlasAsset(digest=digest, content=content, media_type='image/webp')


def lookup_ids(observations):
    units, spells = set(), set()
    for observation in observations:
        for unit in observation['units']:
            units.add(unit['id'])
            spells.update(map(int, unit['spells']))
    return units, spells


def first_activity(review):
    """同一场的所有实例只贡献一个最早活动时间，包含未归波记录。"""
    first = {}
    groups = [wave['units'] for wave in review.get('waves', [])] + [review.get('unassigned', [])]
    for group in groups:
        for entry in group:
            npc = entry['id']
            for actor in entry.get('actors', []):
                if len(actor) >= 3 and actor[2] is not None:
                    first[npc] = min(first.get(npc, actor[2]), actor[2])
    return first


def public_evidence(projection):
    """读取已物化的旧目录时只转换请求内的副本，不改写源数据。"""
    for spell in projection.get('spells', {}).values():
        refresh_evidence(spell)
    for unit in projection.get('units', []):
        for spell in unit['spells']:
            for row in [spell, *spell.get('evidence', [])]:
                row.pop('target_role', None)
                row.pop('target_reason', None)
    return projection


def merge_counts(dest, source):
    dest['types'].update(source['types'])
    for kind, second in source['first'].items():
        if kind not in dest['first'] or second < dest['first'][kind]:
            dest['first'][kind] = second
            if 'examples' in source:
                dest['examples'][kind] = source['examples'][kind]


def pattern_rows(observations):
    return [dict(row, npc=canonical(row['npc'])) for row in observations.get('patterns', ())]


def review_projection(observations):
    # 先按原始 NPC 与实例确定波次，再归并。
    review = deepcopy(observations.get('review', {}))
    if 'patterns' in observations:
        review['patterns'] = pattern_rows(observations)
    review['controls'] = [dict(e, npc=canonical(e['npc'])) for e in control_groups(observations, by_wave=True)]
    review['control_sampled'] = 'npc_control' in observations
    stats = targets(observations, canonical)
    # 老样本的三元组只取实际 23920 伤害时间，丢弃按邻近时间猜测的原技能。
    pairs = review.pop('reflection_candidates', [])
    hits = review.get('reflect_hits', [])
    hits.extend(dict(npc=p['npc'], time=times[2]) for p in pairs for times in p['pairs'])
    review['reflect_hits'] = [dict(hit, npc=canonical(hit['npc'])) for hit in hits]
    # 旧版只会在整场无 WCL 窗口时生成死亡闭合区间。还原到未归波次。
    if any(w.get('source') == 'events' for w in review.get('waves', [])):
        for window in review['waves']:
            review.setdefault('unassigned', []).extend(window['units'])
        review['waves'] = []
        counts = review.setdefault('counts', {})
        counts['unassigned'] = counts.get('unassigned', 0) + counts.get('assigned', 0)
        counts['assigned'] = 0
        for e in review['controls']:
            e['wave'] = 0
        stats = {(npc, sid, 0): row for (npc, sid, wave), row in stats.items() if wave is None}
    for wave in [*review.get('waves', []), {'id': 0, 'units': review.setdefault('unassigned', [])}]:
        group = {}
        for entry in wave['units']:
            npc = canonical(entry['id'])
            item = group.setdefault(npc, dict(id=npc, actors=[], points=[], spells={}))
            item['actors'].extend(entry.get('actors', []))
            item['points'].extend(entry['points'])
            for spell in entry['spells']:
                sid = spell['id']
                dest = item['spells'].setdefault(sid, dict(id=sid, types=Counter(), first={}, examples={}, targets=set()))
                merge_counts(dest, spell)
                dest['targets'].update(spell.get('targets', []))
        for item in group.values():
            item['instances'] = len(item['actors'])
            item['spells'] = list(item['spells'].values())
            for spell in item['spells']:
                sid = spell['id']
                spell['targets'] = sorted(spell['targets'])
                spell['targeting'] = target_counts(stats.get((item['id'], sid, wave['id']), {}))
        wave['units'][:] = sorted(group.values(), key=lambda u: (
            min((a[2] for a in u['actors'] if len(a) > 2 and a[2] is not None), default=float('inf')), u['id']))
    return review


def merge_journal(data, units):
    """先索引实测，再逐遭遇补缺。负键仅用于目录内的遭遇和无编号章节。"""
    # 重放时仅重建上次附加的手册行，不重选样、不重排或重算日志。
    units[:] = [u for u in units if not u.get('journal')]
    by_id = {u['id']: u for u in units}
    observed = defaultdict(list)
    for unit in units:
        unit['spells'] = [s for s in unit['spells'] if s.get('evidence') or not s.get('sections')]
        for spell in unit['spells']:
            spell.pop('sections', None)
            observed[spell['id']].append((unit['id'], spell))
    for boss in data.get('journal', []):
        jid = boss['id']
        members = {order: canonical(npc) for npc, (enc, order) in JOURNAL_NPC_NAMES.items() if enc == jid}
        names = {npc: by_id.get(npc, data.get('names', {}).get(str(npc), {})).get('name')
                 for npc in members.values()}
        sections = boss.get('sections')
        if sections is None:
            sections = [dict(spell=sid, title='', group='', body='') for sid in boss['spells']]
        added, invalid = {}, {}
        for section in sections:
            sid = section['spell'] or -section['section']
            if section.get('invalid_link'):
                sid = invalid.setdefault(section['invalid_link'], sid)
            group = section['group']
            member = members.get(section.get('member'))
            if not member and group:
                matched = [npc for npc, name in names.items() if name == group]
                if len(matched) == 1:
                    member = matched[0]
            if len(members) == 1 and (not group or group == boss['name']):
                member = next(iter(members.values()))
            if section.get('linked'):
                member = None
            rows = [row for npc, row in observed[sid] if npc in members.values()]
            if not rows:
                # 相同法术也可能由小怪施放，仅关联手册出处，不改变施法者或角色。
                rows = [row for npc, row in observed[sid] if npc not in JOURNAL_NPC_NAMES]
            if not rows:
                if sid not in added:
                    key = member or -jid
                    if key not in by_id:
                        unit = dict(id=key, name=names.get(key) or (group if member and group else boss['name']),
                                    role='boss' if member else 'encounter', journal=True, points=[], runs=[], spells=[])
                        portrait = data.get('portraits', {}).get(str(key))
                        if portrait:
                            unit['portrait'] = portrait
                        by_id[key] = unit
                        units.append(unit)
                    added[sid] = dict(id=sid, types={}, evidence=[])
                    by_id[key]['spells'].append(added[sid])
                rows = [added[sid]]
            for row in rows:
                row.setdefault('sections', []).append(dict(section, encounter=boss['name'],
                                                            encounter_id=jid, npcs=list(members.values())))


def summarize(dungeon, samples):
    client_data = dungeon.client_data
    units, runs, controls = {}, [], []
    progress = defaultdict(list)
    totals = defaultdict(list)
    for sample in samples:
        run = len(runs)
        evidence = sample.evidence
        runs.append({key: evidence[key] for key in
                     ('code', 'fight', 'level', 'started_at', 'completion', 'log_build', 'duration_ms')})
        if evidence['duration_ms'] > 0:
            offsets = defaultdict(list)
            for npc, offset in first_activity(sample.observations.get('review', {})).items():
                offsets[canonical(npc)].append(offset)
            for npc, values in offsets.items():
                progress[npc].append(median(values) / evidence['duration_ms'])
        runs[-1]['wave_count'] = sum(w.get('source') == 'wcl' for w in sample.observations.get('review', {}).get('waves', []))
        runs[-1]['control_sampled'] = 'npc_control' in sample.observations
        if 'patterns' in sample.observations:
            runs[-1]['patterns'] = pattern_rows(sample.observations)
        per_run = targets(sample.observations, canonical)
        controls.extend(dict(entry, npc=canonical(entry['npc']), run=run) for entry in control_groups(sample.observations))
        for record in sample.observations['units']:
            npc = canonical(record['id'])
            label = client_data['names'].get(str(npc)) or client_data['names'].get(str(record['id']), {})
            unit = units.setdefault(npc, dict(id=npc, name=label.get('name') or record['original'],
                                              original=record['original'], name_source=label.get('source', 'wcl'),
                                              roles=set(), alias_ids=set(), points=[], spells={}, runs=[]))
            unit['roles'].update(record['roles'])
            if record['id'] != npc:
                unit['alias_ids'].add(record['id'])
            if run not in unit['runs']:
                unit['runs'].append(run)
            unit['points'].extend([[*point[:3], run, point[3]] for point in record['points']])
            for sid, source in record['spells'].items():
                info = unit['spells'].setdefault(sid, dict(id=int(sid), types=Counter(), evidence=[],
                                                          original=source.get('original', '')))
                if not info['original'] and source.get('original'):
                    info['original'] = source['original']
                info['types'].update(source['types'])
                if not info['evidence'] or info['evidence'][-1]['run'] != run:
                    stats = per_run.get((npc, int(sid), None), {})
                    totals[npc, sid].append(stats)
                    info['evidence'].append(dict(run=run, types=Counter(), first={},
                                                 targeting=target_counts(stats)))
                merge_counts(info['evidence'][-1], source)
    for unit in units.values():
        unit['alias_ids'] = sorted(unit['alias_ids'])
        times = progress[unit['id']]
        unit['first_progress'] = median(times) if times else None
        roles = unit.pop('roles')
        # 已采场次可能早于首领身份确认，只修正投影，不改写场次及控场证据。
        if unit['id'] in BOSS_NPCS.get(client_data['id'], ()):
            roles.add('boss')
        unit['role'] = next(role for role in ROLES if role in roles)
        unit['spells'] = sorted(unit['spells'].values(), key=lambda spell: (
            -spell['types']['interrupt'], -len(spell['evidence']), spell['id'],
        ))
    unit_list = sorted(units.values(), key=lambda unit: (unit['first_progress'] is None,
        unit['first_progress'], ROLES.index(unit['role']), unit['id']))
    return materialize(client_data, unit_list, runs, controls, totals)


def materialize(client_data, unit_list, runs, controls, totals=None):
    projection = {key: client_data[key] for key in ('id', 'name', 'icon', 'floors', 'bosses')}
    merge_journal(client_data, unit_list)
    used_spells = {str(spell['id']) for unit in unit_list for spell in unit['spells'] if spell['evidence']}
    for boss in client_data.get('journal', []):
        used_spells.update(map(str, boss['spells']))
    used_spells.update(str(effect['trigger']) for sid in list(used_spells)
                       for effect in client_data['spells'].get(sid, {}).get('effects', []) if effect.get('trigger'))
    spells = {sid: deepcopy(client_data['spells'].get(sid, {})) for sid in sorted(used_spells)}
    for item in spells.values():
        if is_section_title(item.get('name')):
            item['name'] = '' if is_section_title(item.get('original')) else item.get('original', '')
            item.pop('name_source', None)
    for unit in unit_list:
        for spell in unit['spells']:
            if not spell['evidence']:
                continue
            sid = str(spell['id'])
            if totals is not None:
                spell['targeting'] = target_counts(merge(totals[unit['id'], sid]))
            if (spell.get('original') and not is_section_title(spell['original'])
                    and not spells[sid].get('name')):
                spells[sid].update(name=spell['original'], name_source='wcl')
        # 同 NPC 兜底正文不能写入跨 NPC 共享的法术表。
        by_name = defaultdict(list)
        # 新增手册行不能参与实测行的同名正文推断，旧无章节快照仍沿用原有兜底。
        comparable = [s for s in unit['spells'] if s['evidence'] or not s['sections'][0].get('section')]
        for item in comparable:
            data = spells[str(item['id'])]
            name = spell_key(data.get('name'))
            if name:
                by_name[name].append((item['id'], data))
        for item in comparable:
            data = spells[str(item['id'])]
            if not (data.get('description') or data.get('description_ambiguous') or data.get('description_unresolved')):
                related_description(item, by_name[spell_key(data.get('name'))])
        npc = unit['id']
        portrait = client_data.get('portraits', {}).get(str(canonical(npc)))
        if portrait:
            unit['portrait'] = portrait
        total = client_data.get('forces_total')
        count = client_data.get('forces', {}).get(str(unit['id']))
        if count and total and unit['role'] not in ('boss', 'summon'):
            unit.update(forces_count=count, forces_pct=round(count * 100 / total, 2))
    if client_data.get('forces_total'):
        projection['forces_total'] = client_data['forces_total']
    for sid, spell in spells.items():
        mask = client_data.get('journal_flags', {}).get(sid, 0)
        spell['alerts'] = [key for i, key in enumerate(ALERT_KEYS) if mask & (1 << i)]
    return public_evidence(dict(projection, runs=runs, units=unit_list, controls=controls, spells=spells))


def known_teams(build):
    teams = defaultdict(list)
    for code, fid, name, realm in PtrMplusSample.objects.filter(
            fight__zone_id=build.zone_id, fight__encounter_id__in=build.dungeons.values('encounter_id'),
            fight__keystone_level__gte=MIN_KEYSTONE_LEVEL).values_list(
                'fight__report_code', 'fight__fight_id', 'character_name', 'realm').iterator():
        teams[code, fid].append((name, realm))
    return {key: roster(pairs) for key, pairs in teams.items()}


def backfill(build, teams):
    changes = []
    for sample in PtrAtlasSample.objects.filter(dungeon__build=build).defer('observations'):
        players = teams.get((sample.report_code, sample.fight_id))
        if players and not sample.evidence.get('players'):
            sample.evidence['players'] = players
            changes.append(sample)
    PtrAtlasSample.objects.bulk_update(changes, ['evidence'], batch_size=200)
    # 已采但早期缺名单的场次，在角色池也无法补齐时允许重新读取 WCL。
    incomplete = PtrAtlasSample.objects.filter(dungeon__build=build, evidence__players__4__isnull=True,
        report_code=OuterRef('report_code'), fight_id=OuterRef('fight_id'))
    PtrAtlasAttempt.objects.filter(build=build, status__in=('inserted', 'duplicate')).filter(
        Exists(incomplete)).update(retry_after=timezone.now())
    PtrAtlasAttempt.objects.filter(build=build, status='outside_build_window',
                                   retry_after__isnull=True).update(retry_after=timezone.now())
    return len(changes)


def eligible(players, selected):
    team = set(players)
    return len(team) == 5 and all(len(team.intersection(other)) <= 2 for other in selected)


def selected_samples(dungeon):
    # 不让大 JSON 进入排序缓冲区，也不读取未入选场次的事件。
    rows = dungeon.samples.only('started_at', 'report_code', 'fight_id', 'evidence')
    chosen = []
    for row in sorted(rows, key=lambda r: (r.started_at, r.report_code, r.fight_id), reverse=True):
        players = row.evidence.get('players', [])
        if row.evidence['level'] >= MIN_KEYSTONE_LEVEL and eligible(players, (s.evidence['players'] for s in chosen)):
            chosen.append(row)
            if len(chosen) == PUBLIC_SAMPLE_LIMIT:
                break
    return chosen


def project_dungeon(dungeon, retained=None):
    if retained:
        # 纯资料升级原样复用入选、实测、控制和顺序。只重新关联目标版本的地图、人物与法术。
        data = dungeon.client_data
        units = []
        for old in retained['units']:
            if old.get('journal'):
                continue
            unit = {k: old[k] for k in ('id', 'original', 'runs', 'role', 'alias_ids', 'first_progress', 'points')}
            label = data['names'].get(str(unit['id']), {})
            unit.update(name=label.get('name') or unit['original'], name_source=label.get('source', 'wcl'), spells=[])
            for spell in old['spells']:
                if spell.get('evidence'):
                    unit['spells'].append({k: v for k, v in spell.items() if k not in (
                        'sections', 'description', 'description_original', 'description_source',
                        'description_from_spell_id', 'description_ambiguous')})
            units.append(unit)
        result = materialize(data, units, retained['runs'], retained['controls'])
    else:
        chosen = selected_samples(dungeon)
        full = dungeon.samples.in_bulk([s.pk for s in chosen])
        result = summarize(dungeon, (full[s.pk] for s in reversed(chosen)))
    restore_section_names(dungeon.build_id, result['spells'], dungeon.client_data['spells'])
    localize(result, dungeon.build.translations)
    if dungeon.projection != result:
        dungeon.projection = result
        dungeon.save(update_fields=['projection'])


def supplement_projection(data, projection, translations=None):
    new = {}
    merge_journal(data, projection['units'])
    for boss in data['journal']:
        for sid in map(str, boss['spells']):
            if data['spells'].get(sid) and sid not in projection['spells']:
                item = deepcopy(data['spells'].get(sid, {}))
                mask = data.get('journal_flags', {}).get(sid, 0)
                item['alerts'] = [key for i, key in enumerate(ALERT_KEYS) if mask & (1 << i)]
                new[sid] = item
    localize(dict(units=[], bosses=[], spells=new), translations or {})
    projection['spells'].update(new)


def published_journal(version):
    state = JournalState.objects.select_related('active_release').filter(pk='wow-zhCN').first()
    release = state and state.active_release
    if not release or release.status != 'completed':
        return None
    overlays = release.manifest.get('ptr_overlays', {})
    for iid in season.KEYSTONE_IDS:
        row = overlays.get(str(season.preview_id(iid)), {})
        if (row.get('source_build') != version or row.get('source_journal_id', iid) != iid
                or row.get('branch', 'ptr') != 'ptr' or row.get('product', 'wowxptr') != 'wowxptr'):
            return None
    return release


def journal_catalog(release, version):
    overlays = release.manifest['ptr_overlays']
    catalog = {}
    for iid in sorted(season.KEYSTONE_IDS):
        key = season.preview_id(iid)
        mid = season.TARGETS[iid][0]
        if overlays.get(str(key), {}).get('source_build') != version:
            raise ValueError(f'{mid} 手册与图鉴构建不一致')
        bosses = catalog[mid] = {}
        for entry in release.instances.get(journal_id=key).encounters.all():
            payload = entry.payload
            if 8 not in payload['difficulty_ids']:
                continue
            sections = skill_sections([dict(row, text=row['descriptions'].get('8', ''))
                                       for row in payload['sections'] if 8 in row['difficulty_ids']])
            boss = bosses[entry.journal_id] = dict(id=entry.journal_id, sections=sections)
            include_links(boss, version)
    return catalog


def usable_text(text):
    return (is_translated_chinese(text) and not re.fullmatch(r'第\s*\d+\s*区', text)
            and '$' not in text and '|H' not in text)


def add_alias(item, alias):
    names = (item.get('search_alias') or '').split(' / ') if item.get('search_alias') else []
    if (alias and alias != item.get('name') and alias not in names and not is_section_title(alias)
            and not re.fullmatch(r'第\s*\d+\s*区|\[PH\]', alias, re.I) and '$' not in alias):
        item['search_alias'] = ' / '.join([*names, alias])


def combine_journal(data, bosses, translations):
    """同版手册只补差异名和缺项，保留 DB2 中仅法术正文引用的链接及施法者信息。"""
    if not bosses or set(bosses) != {b['id'] for b in data['journal']}:
        raise ValueError(f"{data['id']} 手册遭遇不匹配")
    for boss in data['journal']:
        sections = boss.setdefault('sections', [])
        existing = {(s['section'], s['spell'], bool(s.get('linked'))): s for s in sections}
        extra = bosses[boss['id']]
        for s in extra['sections']:
            key = s['section'], s['spell'], bool(s.get('linked'))
            current = existing.get(key)
            if current is None:
                current = existing[key] = dict(s)
                sections.append(current)
            if s.get('linked'):
                continue
            item = data['spells'].setdefault(str(s['spell']), {}) if s['spell'] else {}
            # 有效同版译文保留优先权。缺失时从同一直接章节补足，不拿职责/关联说明代替正文。
            for field, key in (('name', 'title'), ('description', 'body')):
                raw = clean(item.get(field))
                value = translations.get(raw, raw)
                text = clean(s[key])
                if not usable_text(text):
                    continue
                if field == 'name' and text != value:
                    add_alias(item, text)
                if not usable_text(value) or item.get(field + '_source') == 'related':
                    current[key] = text
        boss['spells'] = sorted(set(boss['spells']) | set(extra['spells']))


def refresh_journal(version=None, db2=None, assets=None):
    """读取当前 PTR 手册和已存目录，绝不调用日志采集或重新选样。"""
    build = current_build()
    if not build or (version and version != build.version):
        raise ValueError('当前图鉴构建不符')
    release = published_journal(build.version)
    if not release:
        raise ValueError('无同版已发布 PTR 手册')
    catalog = journal_catalog(release, build.version)
    images, metadata = {}, {}
    if db2:
        sources = build_sources(build.version, db2, assets)
        for field in ('verified_db2', 'supplemental_db2', 'casc'):
            if build.sources[field] != sources[field]:
                raise ValueError(f'与现有图鉴来源不符 {field}')
        ids = {sid for bosses in catalog.values() for boss in bosses.values() for sid in boss['spells']}
        metadata = spell_data(db2, assets, ids, build.version, images)

    result = {}
    with transaction.atomic():
        active = PtrAtlasBuild.objects.select_for_update().get(pk=build.pk)
        if (current_build().pk != active.pk or active.sources != build.sources or
                JournalState.objects.select_for_update().get(pk='wow-zhCN').active_release_id != release.pk):
            raise ValueError('构建或手册已切换')
        for dungeon in active.dungeons.select_for_update().order_by():
            data = dungeon.client_data
            mid = dungeon.map_id
            before = deepcopy((data, dungeon.projection))
            for boss in catalog[mid].values():
                for sid in boss['spells']:
                    if sid in metadata and not data['spells'].get(str(sid)):
                        data['spells'][str(sid)] = deepcopy(metadata[sid])
            combine_journal(data, catalog[mid], active.translations)
            for sid, item in dungeon.projection['spells'].items():
                alias = data['spells'].get(sid, {}).get('search_alias')
                if alias:
                    item['search_alias'] = alias
            supplement_projection(data, dungeon.projection, active.translations)
            changed = before != (data, dungeon.projection)
            if changed:
                dungeon.save(update_fields=['client_data', 'projection'])
            result[mid] = dict(changed=changed, encounters=len(data['journal']),
                               spells=sum(len(b['spells']) for b in data['journal']))
        if active.sources.get('journal_release') != release.pk:
            active.sources['journal_release'] = release.pk
            active.save(update_fields=['sources', 'updated_at'])
        if result.keys() != catalog.keys():
            raise ValueError('轮换地图不完整')
        PtrAtlasAsset.objects.bulk_create(list(asset_rows(images)), ignore_conflicts=True)
    return result


def prepare_sample(report, dungeon_data, *, digest=None, player_roles=None, zone=ZONE):
    maps = {dungeon_data['encounter']: dungeon_data['id']} if dungeon_data.get('encounter') else MAPS
    evidence = fight_evidence(report, zone, maps)
    if not evidence:
        return None
    if evidence['map_id'] != dungeon_data['id']:
        raise ValueError('日志与底图副本不匹配')
    if digest:
        evidence['source_sha256'] = digest
    evidence['source'] = 'cache' if digest else 'wcl'
    if player_roles is None:
        player_roles = dict(PtrMplusSample.objects.filter(
            fight__report_code=evidence['code'], fight__fight_id=evidence['fight'], fight__zone_id=zone,
            fight__encounter_id=report['fight']['encounterID']).values_list('actor_id', 'role'))
    return evidence, collect_observations(report, dungeon_data, player_roles)


def cached_runs(paths, maps, zone=ZONE):
    result = defaultdict(list)
    summary = Counter()
    encounters = {v['encounter']: k for k, v in maps.items() if 'encounter' in v} or MAPS
    for path in paths:
        raw = path.read_bytes()
        report = json.loads(raw)
        evidence = fight_evidence(report, zone, encounters)
        if not evidence:
            summary['incomplete'] += 1
            continue
        map_id = evidence['map_id']
        if any(duplicate_run(old, evidence) for old, _ in result[map_id]):
            summary['duplicate'] += 1
            continue
        sample = prepare_sample(report, maps[map_id], digest=hashlib.sha256(raw).hexdigest(), zone=zone)
        result[map_id].append(sample)
        summary['selected'] += 1
    return result, summary


def store_sample(dungeon, evidence, observations):
    existing = dungeon.samples.filter(report_code=evidence['code'], fight_id=evidence['fight']).first()
    if existing:
        if not existing.evidence.get('players') and evidence.get('players'):
            existing.evidence['players'] = evidence['players']
            existing.save(update_fields=['evidence'])
        if ('targeting' in observations and 'targeting' not in existing.observations
                and wave_windows(existing.observations) == wave_windows(observations)):
            existing.observations['targeting'] = observations['targeting']
            existing.save(update_fields=['observations'])
        digest = evidence.get('source_sha256')
        if digest and digest == existing.evidence.get('source_sha256'):
            for key in ('npc_control', 'prior_controls', 'targeting', 'patterns'):
                if key in existing.observations:
                    observations[key] = existing.observations[key]
            if observations != existing.observations:
                existing.observations = observations
                existing.save(update_fields=['observations'])
        return False
    start = parse_datetime(evidence['started_at'])
    nearby = dungeon.samples.filter(started_at__range=(start - timedelta(seconds=20), start + timedelta(seconds=20)))
    for prior in nearby.values_list('evidence', flat=True):
        if duplicate_run(prior, evidence):
            return False
    _, created = dungeon.samples.get_or_create(
        report_code=evidence['code'], fight_id=evidence['fight'],
        defaults=dict(started_at=start, evidence=evidence, observations=observations),
    )
    return created


def enrich(data, observations, db2, assets, version, images):
    npc_ids, spell_ids = lookup_ids(observations)
    spell_ids.update(sid for boss in data['journal'] for sid in boss['spells'])
    data['names'] = {str(k): v for k, v in creature_data(db2, assets, npc_ids, version).items()}
    data['spells'] = {str(k): v for k, v in spell_data(db2, assets, spell_ids, version, images, encounters=data['journal']).items()}


def carry_samples(dungeon, previous):
    # 只合并同一报告的同一战斗。原先已有控场的记录不能被未补证副本覆盖。
    retained = {(s.report_code, s.fight_id): s for s in dungeon.samples.all()}
    for old in previous:
        for sample in old.samples.iterator(chunk_size=10):
            key = sample.report_code, sample.fight_id
            other = retained.get(key)
            if other is None:
                retained[key] = sample
                sample.dungeon = dungeon
                sample.save(update_fields=['dungeon'])
                continue
            if not other.evidence.get('players') and sample.evidence.get('players'):
                other.evidence['players'] = sample.evidence['players']
            if ('patterns' in sample.observations and wave_windows(sample.observations) == wave_windows(other.observations)
                    and sample.observations['units'] == other.observations['units']):
                other.observations.setdefault('patterns', sample.observations['patterns'])
            if 'npc_control' in sample.observations:
                proof = sample.observations['npc_control']
                if other.observations.setdefault('npc_control', proof) != proof:
                    if proof not in other.observations.setdefault('prior_controls', []):
                        other.observations['prior_controls'].append(proof)
            other.save(update_fields=['evidence', 'observations'])


def import_client(version, db2, assets, paths, *, follow=False, rotation=None):
    if not BUILD.fullmatch(version):
        raise ValueError('需要完整 PTR 构建号')
    sources = build_sources(version, db2, assets)
    images = {}
    active = current_build()
    if not rotation and active:
        rotation = active.sources.get('rotation')
    zone = rotation['zone'] if rotation else ZONE
    if rotation:
        sources.update(rotation=rotation, zone=zone)
    maps = map_data(db2, assets, images, rotation=rotation)
    release = published_journal(version) if set(maps) == set(MAPS.values()) else None
    catalog = journal_catalog(release, version) if release else {}
    if release:
        sources['journal_release'] = release.pk
    if follow and (not maps or any(not d['journal'] or not any(
            f['image'] for f in d['floors']) for d in maps.values())):
        raise ValueError('轮换地图、底图或遭遇不完整')
    imported, summary = cached_runs(paths, maps, zone)
    # 编译每个构建一次，避免为各副本反复扫描完整客户端法术表。
    scope = ptr_builds().filter(zone_id=zone)
    old_dungeons = PtrAtlasDungeon.objects.filter(build__in=scope)
    observations = defaultdict(list)
    for row in PtrAtlasSample.objects.filter(dungeon__in=old_dungeons).values_list(
            'dungeon__map_id', 'observations').iterator(chunk_size=10):
        observations[row[0]].append(row[1])
    for map_id, samples in imported.items():
        observations[map_id].extend(record for _, record in samples)
    portraits = load_portraits(assets, images)
    observed = {mid: lookup_ids(observations[mid])[0] for mid in maps}
    for mid, values in enemy_forces(assets, observed).items():
        maps[mid].update(values)
    combined = {'journal': [boss for data in maps.values() for boss in data['journal']]}
    if catalog:
        combined['journal'].extend({'spells': b['spells']} for bosses in catalog.values() for b in bosses.values())
    enrich(combined, (record for collection in observations.values() for record in collection),
           db2, assets, version, images)
    official_text(version, combined['spells'])
    with transaction.atomic():
        live = ptr_builds().select_for_update().only('version', 'released_at', 'zone_id').order_by('-released_at', '-version').first()
        if ((live and (live.pk, live.zone_id)) != (active and (active.pk, active.zone_id))
                or (live and tuple(map(int, live.pk.split('.'))) > tuple(map(int, version.split('.'))))):
            raise ValueError('图鉴来源已变化或版本倒退')
        old_builds = sorted(scope.select_for_update().defer('sources'), key=lambda b: (b.released_at, b.pk))
        if release and JournalState.objects.select_for_update().get(pk='wow-zhCN').active_release_id != release.pk:
            raise ValueError('手册已变化，请重试')
        if follow:
            from .follow import latest, order
            pending = latest()
            if ((pending != version and (not live or live.pk != version or (pending and order(pending) > order(version))))
                    or any(b.pk == version for b in old_builds)):
                raise ValueError('构建已变化，请重试')
        if live and zone != live.zone_id:
            if old_builds or not follow:
                raise ValueError('拒绝复用历史赛季')
            # WCL 可能在 DB2 切换后才开放新区。旧记录用带区号的归档键，真实版本仍在来源中。
            archive = live
            if live.pk == version:
                archive = PtrAtlasBuild.objects.create(
                    version=f'{version}@{live.zone_id}', zone_id=live.zone_id, released_at=live.released_at,
                    translations=live.translations, last_scan_at=live.last_scan_at)
                live.dungeons.update(build=archive)
                PtrAtlasAttempt.objects.filter(build=live).update(build=archive)
                retained_sources = {k: v for k, v in active.sources.items() if k == 'remedies'}
                PtrAtlasBuild.objects.filter(pk=live.pk).update(
                    zone_id=zone, last_scan_at=None, sources=retained_sources)
            archive.sources = dict(active.sources, archived=True, build=live.pk)
            archive.save(update_fields=['sources'])
        if any(tuple(map(int, b.pk.split('.'))) > tuple(map(int, version.split('.'))) for b in old_builds):
            raise ValueError('禁止回滚当前怪物库')
        build, created = PtrAtlasBuild.objects.select_for_update().get_or_create(
            version=version, defaults=dict(zone_id=zone, released_at=parse_datetime(sources['released_at'])),
        )
        if not created and not any(b.pk == version for b in old_builds) and not (
                live and live.pk == version and live.zone_id != zone):
            raise ValueError('当前构建不属于 PTR 图鉴')
        if old_dungeons.exclude(map_id__in=maps).exists():
            raise ValueError('缺少已有副本，取消迁移')
        for old_build in old_builds:
            build.translations.update(old_build.translations)
        if created and old_builds:
            build.last_scan_at = old_builds[-1].last_scan_at
        if rotation:
            sources['timer_sync'] = True
        for key in ('remedies', 'translation_after'):
            if key in build.sources:
                sources[key] = build.sources[key]
        build.save(update_fields=['translations', 'last_scan_at'])
        retained = {}
        for map_id, data in maps.items():
            npc_ids, spell_ids = lookup_ids(observations[map_id])
            spell_ids.update(sid for boss in data['journal'] for sid in boss['spells'])
            if catalog:
                spell_ids.update(sid for boss in catalog[map_id].values() for sid in boss['spells'])
            spell_ids.update(effect['trigger'] for sid in list(spell_ids)
                             for effect in combined['spells'].get(str(sid), {}).get('effects', [])
                             if effect.get('trigger'))
            prior = old_dungeons.filter(map_id=map_id, build=old_builds[-1]).first() if old_builds else None
            old = prior if prior and prior.build_id == version else None
            if follow and prior and prior.projection:
                if prior.client_data['bounds'] != data['bounds'] and prior.samples.exists():
                    raise ValueError(f'副本 {map_id} 楼层坐标变化，保留原图鉴')
                retained[map_id] = prior.projection
            if old and old.client_data['bounds'] != data['bounds'] and old.samples.exists():
                raise ValueError(f'构建 {version} 的副本 {map_id} 楼层边界已变化，请使用正确的数据源')
            # 部分图像暂缺时继续提供同构建已发布的图像。
            previous = old.client_data if old else {}
            if not data['icon']:
                data['icon'] = previous.get('icon')
            previous_floors = {floor['id']: floor for floor in previous.get('floors', [])}
            data['floors'] = [floor if floor['image'] else previous_floors.get(floor['id'], floor)
                              for floor in data['floors']]
            members = {boss['id'] for boss in data['journal']}
            local_ids = {canonical(i) for i in npc_ids} | {canonical(n) for n, (jid, _) in JOURNAL_NPC_NAMES.items()
                                                          if jid in members}
            data['portraits'] = previous.get('portraits', {}) | {
                str(i): portraits[str(i)] for i in local_ids if str(i) in portraits}
            data['names'] = previous.get('names', {}) | {str(i): combined['names'][str(i)]
                                                       for i in npc_ids if str(i) in combined['names']}
            data['spells'] = previous.get('spells', {}) | {str(i): deepcopy(combined['spells'][str(i)])
                                                         for i in spell_ids if str(i) in combined['spells']}
            for key, fields in data.pop('section_text', {}).items():
                spell = data['spells'].setdefault(key, {})
                for field, text in fields.items():
                    raw = clean(spell.get(field))
                    if (not usable_text(build.translations.get(raw, raw))
                            or spell.get(field + '_source') == 'related'):
                        if field == 'description':
                            spell.pop('description_from_spell_id', None)
                        spell[field] = text
                        spell[field + '_source'] = 'client'
            if catalog:
                combine_journal(data, catalog[map_id], build.translations)
            for key, spell in data['spells'].items():
                if prior:
                    prior_spell = prior.projection.get('spells', {}).get(key, {})
                    prior_data = prior.client_data.get('spells', {}).get(key, {})
                    aliases = prior_spell.get('search_alias') or prior_data.get('search_alias') or ''
                    for alias in aliases.split(' / '):
                        add_alias(spell, alias)
                    if not old:
                        add_alias(spell, prior_spell.get('name') or prior_data.get('name'))
                if not spell.get('icon'):
                    prior_icon = previous.get('spells', {}).get(key, {}).get('icon')
                    if prior_icon:
                        spell['icon'] = prior_icon
            dungeon, _ = PtrAtlasDungeon.objects.update_or_create(
                build=build, map_id=map_id,
                defaults=dict(name=data['name'], encounter_id=data['encounter'], client_data=data),
            )
            carry_samples(dungeon, old_dungeons.filter(map_id=map_id).exclude(build=build))
            for evidence, record in imported[map_id]:
                if store_sample(dungeon, evidence, record):
                    summary['inserted'] += 1
        summary['backfilled'] = 0 if follow else backfill(build, known_teams(build))
        for dungeon in build.dungeons.all():
            project_dungeon(dungeon, retained.get(dungeon.map_id))
        PtrAtlasAttempt.objects.filter(build__in=old_builds).exclude(build=build).update(build=build)
        scope.filter(pk__in=[b.pk for b in old_builds]).exclude(pk=build.pk).delete()
        PtrAtlasAsset.objects.bulk_create(list(asset_rows(images)), ignore_conflicts=True)
        from .rotation import sync_timers
        changed = build.sources != sources
        build.sources = sources
        summary['timers_changed'] = sync_timers(build, maps.values(), active)
        if changed:
            build.save(update_fields=['sources', 'updated_at'])
    return dict(summary, inserted=summary['inserted'], floors=sum(len(data['floors']) for data in maps.values()))


def add_report(build, report, team=None):
    evidence = fight_evidence(report, build.zone_id, dict(build.dungeons.values_list("encounter_id", "map_id")))
    if not evidence:
        return 'incomplete'
    with transaction.atomic():
        build = PtrAtlasBuild.objects.select_for_update().get(pk=build.pk)
        dungeon = PtrAtlasDungeon.objects.get(build=build, map_id=evidence['map_id'])
        evidence, result = prepare_sample(report, dungeon.client_data, zone=build.zone_id)
        if not evidence['players']:
            evidence['players'] = team or []
        if evidence['level'] < MIN_KEYSTONE_LEVEL or not evidence['players']:
            return 'invalid'
        inserted = store_sample(dungeon, evidence, result)
        project_dungeon(dungeon)
    return 'inserted' if inserted else 'duplicate'


def claim_candidate(build, candidate, now):
    with transaction.atomic():
        row, created = PtrAtlasAttempt.objects.select_for_update().get_or_create(
            build=build, report_code=candidate.report_code, fight_id=candidate.fight_id,
            defaults=dict(status='fetching', retry_after=now + timedelta(minutes=10)),
        )
        if not created:
            if row.retry_after is None or row.retry_after > now:
                return None
            row.status, row.retry_after = 'fetching', now + timedelta(minutes=10)
            row.save(update_fields=['status', 'retry_after'])
        return row


def refresh_discovered(*, client=None, version=None, max_fights=None, daily=False):
    build = current_build()
    if not build:
        return {'reason': '未初始化', 'attempted': 0, 'inserted': 0}
    if max_fights is None:
        max_fights = 2 * build.dungeons.count() * PUBLIC_SAMPLE_LIMIT
    if daily:
        now = timezone.now()
        if not PtrAtlasBuild.objects.filter(Q(last_scan_at__isnull=True) | Q(last_scan_at__lte=now-timedelta(days=1)),
                                            pk=build.pk).update(last_scan_at=now):
            return {'reason': '今日已更新', 'attempted': 0, 'inserted': 0}
    teams = known_teams(build)
    with transaction.atomic():
        build = PtrAtlasBuild.objects.select_for_update().get(pk=build.pk)
        filled = backfill(build, teams)
        if filled or not max_fights:
            for dungeon in build.dungeons.all():
                project_dungeon(dungeon)
    result = discover(build, teams, client, max_fights)
    result['backfilled'] = filled
    if daily and not result.get('deferred'):
        result['control'] = auto_control(build, client)
    return result


def auto_control(build, client=None):
    targets = [(r['code'], r['fight']) for projection in build.dungeons.values_list('projection', flat=True)
               for r in reversed(projection.get('runs', [])) if not r.get('control_sampled')]
    return supplement_control(targets[:PUBLIC_SAMPLE_LIMIT * build.dungeons.count()], client=client, version=build.version)


def discover(build, teams, client, max_fights):
    summary = Counter(attempted=0, inserted=0)
    if not max_fights:
        return dict(summary, build=build.version)
    now = timezone.now()
    identity = dict(report_code=OuterRef('report_code'), fight_id=OuterRef('fight_id'))
    known = PtrAtlasSample.objects.filter(dungeon__build=build, evidence__players__4__isnull=False, **identity)
    waiting = PtrAtlasAttempt.objects.filter(
        Q(retry_after__isnull=True) | Q(retry_after__gt=now), build=build, **identity,
    )
    query = PtrMplusFight.objects.filter(
        zone_id=build.zone_id, keystone_level__gte=MIN_KEYSTONE_LEVEL,
        encounter_id__in=build.dungeons.values('encounter_id'),
    ).exclude(Exists(known)).exclude(Exists(waiting)).order_by('-fight_started_at', '-report_code', '-fight_id')
    selected = {d.encounter_id: selected_samples(d) for d in build.dungeons.all()}
    windows = defaultdict(list)
    for candidate in query.only('zone_id', 'report_code', 'fight_id', 'fight_started_at', 'encounter_id').iterator():
        key = candidate.encounter_id
        if key in selected:
            windows[key].append(candidate)
    order = sorted(windows, key=lambda k: (len(selected[k]), k))
    candidates = (r for group in zip_longest(*(windows[k] for k in order)) for r in group if r)
    if not windows:
        return dict(summary, build=build.version)
    client = client if client is not None else PtrWclClient()
    for candidate in candidates:
        if summary['attempted'] >= max_fights:
            break
        encounter = candidate.encounter_id
        picked = selected[encounter]
        newer = [r for r in picked if (r.started_at, r.report_code, r.fight_id) >= (
            candidate.fight_started_at, candidate.report_code, candidate.fight_id)]
        team = teams.get((candidate.report_code, candidate.fight_id))
        if len(newer) >= PUBLIC_SAMPLE_LIMIT or (team and not eligible(team, (r.evidence['players'] for r in newer))):
            continue
        claim = claim_candidate(build, candidate, timezone.now())
        if claim is None:
            continue
        summary['attempted'] += 1
        error_retry = None
        try:
            status = add_report(build, fetch_report(client, candidate), team)
            if status in ('inserted', 'duplicate'):
                selected[encounter] = selected_samples(build.dungeons.get(encounter_id=encounter))
        except SampleUnavailable as error:
            status = 'deferred' if error.deferred else 'unavailable'
            error_retry = getattr(client, '_wcl_retry_at', None)
        except (ValueError, KeyError, TypeError, OverflowError):
            status = 'invalid'
        summary[status] += 1
        if status in {'inserted', 'duplicate'}:
            retry_after = None
        elif status == 'deferred':
            retry_after = error_retry or timezone.now() + timedelta(hours=1)
        else:
            retry_after = timezone.now() + timedelta(days=1)
        PtrAtlasAttempt.objects.filter(pk=claim.pk, retry_after=claim.retry_after).update(
            status=status, retry_after=retry_after,
        )
        if status == 'deferred':
            break
    if summary['inserted']:
        from .follow import directories
        media_root = getattr(settings, 'MEDIA_ROOT', '')
        source_root = Path(media_root) if media_root else Path(settings.BASE_DIR) / '.cache'
        staged = source_root / 'ptr-mplus-atlas' / 'source' / build.version
        db2, assets = directories(build.version)
        if not (db2 / 'Spell.csv.manifest.json').exists():
            db2, assets = staged / 'db2', staged / 'assets'
        if (assets / 'builds.json').is_file():
            try:
                import_client(build.version, db2, assets, ())
            except (OSError, ValueError, KeyError, TypeError):
                summary['client_refresh_failed'] += 1
    return dict(summary, build=build.version)


def supplement_control(report_fights, *, version=None, client=None):
    build = current_build()
    if not build:
        return {'未初始化': True}
    results = {}
    for code, fight_id in dict.fromkeys(report_fights):
        key = f'{code}-{fight_id}'
        # 仅排序主键，避免 MySQL 将场次和副本的大 JSON 放入排序缓冲区。
        sample_id = PtrAtlasSample.objects.filter(
            dungeon__build=build, report_code=code, fight_id=fight_id,
        ).values_list('pk', flat=True).first()
        if sample_id is None:
            results[key] = {'状态': '该构建未收录场次'}
            continue
        sample = PtrAtlasSample.objects.select_related('dungeon').get(pk=sample_id)
        if 'npc_control' in sample.observations:
            results[key] = {'状态': '已补证', '请求': 0}
            continue
        client = client if client is not None else PtrWclClient()
        try:
            proof = fetch_control(client, sample)
        except SampleUnavailable as error:
            results[key] = {'状态': '延后' if error.deferred else '未补证', '原因': str(error)}
            if error.deferred:
                break
            continue
        except (ValueError, KeyError, TypeError, OverflowError):
            results[key] = {'状态': '未补证', '原因': '报告结构无效'}
            continue
        with transaction.atomic():
            # 与来源重放、增量发布遵循同一构建锁次序，避免物化覆盖。
            PtrAtlasBuild.objects.select_for_update().get(pk=build.pk)
            sample = PtrAtlasSample.objects.select_for_update().select_related('dungeon').get(pk=sample.pk)
            if 'npc_control' not in sample.observations:
                sample.observations['npc_control'] = proof
                sample.save(update_fields=['observations'])
                project_dungeon(sample.dungeon)
        results[key] = dict({'状态': '已保存', '请求': proof['pages']}, **dict(
            Counter(event[-1] for event in proof['events']),
        ))
    return results


def wave_windows(obs):
    return [(w['id'], w['start'], w['end']) for w in obs.get('review', {}).get('waves', [])]


def refresh_targeting(client=None):
    """只补入选场次缺失的目标统计，保留原有控场与名单。"""
    build = current_build()
    if not build:
        raise ValueError('请先导入怪物库')
    result = Counter(updated=0, skipped=0)
    for dungeon in build.dungeons.all():
        chosen = selected_samples(dungeon)
        completed = set(dungeon.samples.filter(pk__in=[s.pk for s in chosen],
                        observations__has_key='targeting').values_list('pk', flat=True))
        for sample in chosen:
            if result['deferred']:
                break
            if sample.pk in completed:
                result['skipped'] += 1
                continue
            candidate = PtrMplusFight.objects.filter(zone_id=build.zone_id, encounter_id=dungeon.encounter_id,
                report_code=sample.report_code, fight_id=sample.fight_id).first()
            roles = dict(candidate.samples.values_list('actor_id', 'role')) if candidate else {}
            if Counter(roles.values()) != Counter(tank=1, healer=1, dps=3):
                result['missing_roster'] += 1
                continue
            client = client or PtrWclClient()
            try:
                report = fetch_report(client, candidate, targeting_only=True)
                prepared = prepare_sample(report, dungeon.client_data, player_roles=roles)
                if not prepared or 'targeting' not in prepared[1]:
                    result['unknown'] += 1
                    continue
            except SampleUnavailable as exc:
                if exc.deferred:
                    result['deferred'] += 1
                    break
                result['unavailable'] += 1
                continue
            except (ValueError, KeyError, TypeError, OverflowError):
                result['invalid'] += 1
                continue
            with transaction.atomic():
                PtrAtlasBuild.objects.select_for_update().get(pk=build.pk)
                row = dungeon.samples.select_for_update().get(pk=sample.pk)
                if 'targeting' in row.observations:
                    continue
                # 只复用一致的波次窗口，避免错配。
                if wave_windows(row.observations) != wave_windows(prepared[1]):
                    result['window_mismatch'] += 1
                    continue
                row.observations['targeting'] = prepared[1]['targeting']
                row.save(update_fields=['observations'])
                result['updated'] += 1
        with transaction.atomic():
            locked = PtrAtlasBuild.objects.select_for_update().get(pk=build.pk)
            project_dungeon(locked.dungeons.get(pk=dungeon.pk))
    return dict(result)


def supplement_patterns(code, fight, client=None, replay=None):
    """只补当前可见的一场。复用原场次的发现凭据，写前重新核验，不重新选样。"""
    build = current_build()
    if not build:
        return '未初始化'
    # 唯一约束只在副本内生效。拒绝跨副本歧义，避免 first() 对大 JSON 隐式排序。
    try:
        sample = PtrAtlasSample.objects.select_related('dungeon').get(
            dungeon__build=build, report_code=code, fight_id=fight)
    except PtrAtlasSample.DoesNotExist:
        return '非当前公开场次'
    except PtrAtlasSample.MultipleObjectsReturned:
        return '场次匹配多个副本'

    def visible(dungeon):
        return next((r for r in dungeon.projection.get('runs', [])
                     if (r['code'], r['fight']) == (code, fight)), None)

    if not visible(sample.dungeon):
        return '非当前公开场次'
    if 'patterns' in sample.observations:
        return '已补证'
    candidate = PtrMplusFight.objects.filter(zone_id=build.zone_id, encounter_id=sample.dungeon.encounter_id,
                                             report_code=code, fight_id=fight).first()
    if not candidate:
        return '缺少同区发现凭据'
    if replay:
        report = json.loads(replay.read_bytes())
        if not report.get('full_events') or not report.get('aura_lifecycle') or report.get('zone') != build.zone_id:
            return '缓存不是同区完整事件'
    else:
        report = fetch_report(client or PtrWclClient(), candidate)
    prepared = prepare_sample(report, sample.dungeon.client_data, zone=build.zone_id)
    if not prepared or 'patterns' not in prepared[1] or not wave_windows(prepared[1]):
        return '缺少完整事件或波次'
    evidence, observations = prepared
    with transaction.atomic():
        PtrAtlasBuild.objects.select_for_update().get(pk=build.pk)
        dungeon = PtrAtlasDungeon.objects.select_for_update().get(pk=sample.dungeon_id)
        row = PtrAtlasSample.objects.select_for_update().get(pk=sample.pk)
        run = visible(dungeon)
        if not run or current_build() != build:
            return '已退出当前目录'
        if 'patterns' in row.observations:
            return '已补证'
        if (any(row.evidence.get(k) != evidence[k] for k in
                ('code', 'fight', 'map_id', 'start_ms', 'duration_ms', 'level', 'players'))
                or wave_windows(row.observations) != wave_windows(observations)
                or row.observations.get('units') != observations['units']
                or row.observations.get('review', {}).get('reflect_hits') != observations['review']['reflect_hits']):
            return '场次、施法记录或波次不一致'
        row.observations['patterns'] = observations['patterns']
        run['patterns'] = pattern_rows(row.observations)
        row.save(update_fields=['observations'])
        dungeon.save(update_fields=['projection'])
    return '已保存实战配对'

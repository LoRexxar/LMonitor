"""冒险手册公开目录、首领详情及其共用数据接口。"""
from collections import Counter
from urllib.parse import urlencode

from django.http import Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.views import View

from botend.journal_models import JournalState
from botend.services.journal_service import ROLE_FLAGS, SLOTS
from botend.services.journal_text import integer
from botend.services.journal_ptr_season import PTR_TIER
from botend.services.journal_loot import class_matches, equipment_type, specialization_options, enrich_loot_specializations
from botend.services.content_image_display import display_image_url
from botend.services.journal_tooltip import cached_tooltip
from botend.services.wow_item_display import load_item_display_metadata
from botend.services.wow_item_icon_asset import ptr2_tooltip_icon_source
from botend.services.season_keys import canonical_season_key
from botend.services.gear_builder import active_season
from botend.services import journal_snapshot as journal_files


CLASSES = [(1, '战士'), (2, '圣骑士'), (3, '猎人'), (4, '潜行者'), (5, '牧师'), (6, '死亡骑士'),
           (7, '萨满祭司'), (8, '法师'), (9, '术士'), (10, '武僧'), (11, '德鲁伊'), (12, '恶魔猎手'), (13, '唤魔师')]
KINDS = {'dungeon': '地下城', 'raid': '团队副本', 'world': '世界首领', 'affix': '大秘境机制'}
_UNSET = object()


def current_release():
    state = JournalState.objects.select_related('active_release').filter(pk='wow-zhCN').first()
    return state.active_release if state else None


def _version_label(build):
    return '.'.join(str(build or '').split('.')[:3])


def instance_source(release, instance_id, *, season=_UNSET):
    manifest = release.manifest or {}
    overlay = (manifest.get('ptr_overlays') or {}).get(str(instance_id))
    display = (manifest.get('display_overrides') or {}).get(str(instance_id))
    if display:
        if season is _UNSET:
            season = active_season()
        if season and canonical_season_key(display.get('season_key')) == canonical_season_key(season.season_key):
            return {'key': 'current', 'label': '本赛季',
                    'build': str((overlay or {}).get('source_build') or release.build.split('+ptr-', 1)[0]),
                    'text_build': display['localization_build'],
                    'data_branch': 'ptr' if overlay else 'retail'}
    if overlay:
        build = str(overlay.get('source_build') or '')
        if build.startswith('12.2.'):
            source = {'key': 'ptr', 'label': '12.2 PTR', 'build': build, 'data_branch': 'ptr'}
            base = overlay.get('base_release_id')
            if overlay.get('localization_sha256') and type(base) is int and base > 0:
                source['base_release_id'] = base
                from botend.services.ptr_journal_difficulty import OVERLAY, reviewed_raid
                if reviewed_raid(overlay, instance_id):
                    source['drop_catalog'] = OVERLAY
            return source
        return {'key': 'ptr', 'label': f'PTR {_version_label(build)}', 'build': build}
    build = str(manifest.get('retail_build') or release.build.split('+ptr-', 1)[0])
    return {'key': 'retail', 'label': f'正式服 {_version_label(build)}', 'build': build}


def _present_tooltip(data, source):
    """赛季展示标签与保留的数值来源分开，避免把旧 PTR 构建伪装成正式服。"""
    if data and data.get('icon'):
        data = {**data, 'icon': display_image_url(data['icon'])}
    if data and source['key'] == 'current':
        return {**data, 'source': 'LMonitor 装备目录'}
    return data


def _published_item_details(row, projection, source, instance_id):
    details = row['details']
    if _is_ptr_preview(source):
        details = {**details, 'icon': _ptr_drop_icon(row)}
        if details.get('status') == 'unconfirmed' and not projection['snapshot'].get('representation'):
            from botend.services.ptr_journal_difficulty import upgrade_reference
            track = upgrade_reference(instance_id, source, row)
            if track:
                details['upgrade_reference'] = track
                details['note'] = f"{track['track']}升级档位（1–6 阶） " + ' / '.join(map(str, track['levels']))
    if projection['snapshot'].get('representation') == 'legacy_reference' and details.get('complete'):
        details = {**details, 'status': 'reference', 'note': projection['snapshot']['reference_note']}
    return _present_tooltip(details, source)


def catalog_data(request):
    query = request.GET.get('q', '').strip()[:100]
    kind = request.GET.get('kind', '')
    tier = integer(request.GET.get('tier'))
    result = {'release': None, 'instances': [], 'tiers': [], 'q': query, 'kind': kind, 'tier': tier}
    try:
        index = journal_files.read_index()
        catalog = journal_files.read_catalog(index)
    except journal_files.JournalSnapshotUnavailable:
        return {**result, 'snapshot': {'state': 'building'}}
    result.update(release=journal_files.release_summary(index), tiers=catalog['tiers'], season_label=catalog['season_label'],
                  has_ptr_preview=any(_is_ptr_preview(entry.get('source', {})) for entry in catalog['instances']))
    if 'tier' not in request.GET:
        tier = next((row['id'] for row in result['tiers'] if row['order'] == 9000), 0)
        result['tier'] = tier
    rows = []
    filters = []
    for entry in catalog['instances']:
        names = [entry['name'], *entry['_boss_names']]
        if original := entry.get('ptr_original_name'):
            names.append(original)
        visible = (kind not in KINDS or entry['kind'] == kind) and (not tier or tier in entry['tier_ids']) and (
            not query or any(query.casefold() in name.casefold() for name in names))
        row = {key: value for key, value in entry.items() if not key.startswith('_')}
        rows.append({**row, 'visible': visible})
        if visible:
            result['instances'].append(row)
        filters.append({'id': row['id'], 'kind': row['kind'], 'tier_ids': row['tier_ids'],
                        'search_names': names})
    result['ptr_season_label'] = PTR_TIER['name']
    result['is_ptr_season'] = tier == PTR_TIER['id']
    result['retail_season_label'] = catalog['season_label']
    if result['is_ptr_season']:
        result['season_label'] = PTR_TIER['name']
    result.update(instance_catalog=rows, catalog_filter_data={'rows': filters}, snapshot={'state': 'ready'})
    return result


def _detail_difficulty(request, instance):
    available = instance['difficulty_ids']
    difficulty = integer(request.GET.get('difficulty'), available[0] if available else 0)
    if (integer(request.GET.get('difficulty')) <= 0 and instance.get('kind') == 'dungeon'
            and 23 in available and _is_ptr_preview(instance['source'])):
        difficulty = 23
    if difficulty not in available:
        raise Http404('此副本不支持所选难度')
    return difficulty


def detail_data(request, instance_id, *, for_html=False):
    index = journal_files.read_index()
    data = journal_files.read_instance(index, instance_id)
    instance = data['instance']
    available = instance['difficulty_ids']
    difficulty = _detail_difficulty(request, instance)
    role = request.GET.get('role', '')
    role = role if role in ('tank', 'healer', 'dps') else ''
    selected = integer(request.GET.get('boss'))
    bosses, boss = journal_files.select_boss(data, difficulty, selected)
    class_id = integer(request.GET.get('class'))
    if class_id not in {cid for cid, _ in CLASSES}:
        class_id = 0
    specs = specialization_options(class_id)
    spec_id = integer(request.GET.get('spec'))
    if spec_id not in {spec['id'] for spec in specs}:
        spec_id = 0
    keep = {key: request.GET[key] for key in ('slot', 'item_type', 'loot_q') if key in request.GET}
    keep.update({'class': class_id or '', 'spec': spec_id or '', 'difficulty': difficulty, 'role': role})
    boss_links = {row['id']: {'id': row['id'], 'name': row['name'], 'loot_count': 0,
                             'url': '?' + urlencode({**keep, 'tab': 'skills', 'boss': row['id']}),
                             'loot_url': '?' + urlencode({**keep, 'tab': 'loot', 'loot_boss': row['id']})}
                  for row in bosses}
    selected_loot = boss_links.get(integer(request.GET.get('loot_boss')))
    selected_guide = boss_links.get(boss['id']) if boss else None
    skills_link = selected_loot or selected_guide
    all_loot_url = '?' + urlencode({**keep, 'tab': 'loot'})
    source = instance['source']
    result = {'release': journal_files.release_summary(index), 'source': source, 'instance': instance,
              'bosses': list(boss_links.values()), 'boss': None, 'difficulty': difficulty, 'role': role,
              'difficulties': [row for row in index['difficulties'] if row['id'] in available],
              'roles': [{'id': key, 'name': label} for _, key, label in ROLE_FLAGS],
              'slots': [], 'classes': [{'id': cid, 'name': label} for cid, label in CLASSES],
              'slot': request.GET.get('slot', ''), 'class_id': class_id, 'spec_id': spec_id, 'specs': specs,
              'item_type': request.GET.get('item_type', ''), 'loot_boss': selected_loot['id'] if selected_loot else 0,
              'loot_q': request.GET.get('loot_q', '').strip()[:100], 'loot': [], 'loot_total': 0, 'item_types': [],
              'all_loot_url': all_loot_url, 'loot_url': selected_loot['loot_url'] if selected_loot else all_loot_url,
              'active_loot_boss': selected_loot, 'boss_loot_url': selected_guide['loot_url'] if selected_guide else '',
              'skills_url': skills_link['url'] if skills_link else '',
              'tab': 'skills' if bosses and request.GET.get('tab') != 'loot' and 'loot_boss' not in request.GET else 'loot'}
    if instance['kind'] == 'world':
        result['difficulties'] = [{'id': difficulty, 'name': '世界首领'}]
    if not boss:
        return result
    from botend.services.journal_loot_snapshot import read_loot_projection
    projection = read_loot_projection(index['release']['id'], instance_id, difficulty, source,
                                      journal_version=data['loot_versions'][str(difficulty)])
    result.update({key: projection.get(key, []) for key in ('slots', 'item_types')})
    result['loot_snapshot'] = projection['snapshot']
    result['loot_total'] = projection.get('loot_total', 0)
    drops = []
    ptr_preview = _is_ptr_preview(source)
    for row in projection.get('loot', []):
        details = _published_item_details(row, projection, source, instance_id)
        if ptr_preview:
            icon_url = _ptr_drop_icon(row)
            row = {**row, 'icon': 0}
        else:
            icon_url = display_image_url(row.get('icon_url'))
        drops.append({**row, 'icon_url': icon_url, 'details': details,
                      'visible': loot_matches(row, result)})
    loot_counts = Counter(owner['id'] for row in drops for owner in row['sources'])
    for entry in boss_links.values():
        entry['loot_count'] = loot_counts[entry['id']]
    filtered = [row for row in drops if row['visible']]
    result['loot_catalog'] = drops
    result['loot_filter_data'] = {
        'specs': {str(cid): specialization_options(cid) for cid, _ in CLASSES},
        'bosses': [{key: row[key] for key in ('id', 'name', 'url', 'loot_count')} for row in result['bosses']],
        'rows': [{key: row[key] for key in ('item_id', 'slot', 'item_type', 'sources', 'search_names', 'filter_classes', 'filter_specs')}
                 for row in drops],
    }
    if result['slot'] and integer(result['slot']) not in {row['id'] for row in result['slots']}:
        result['slots'].append({'id': integer(result['slot']), 'name': SLOTS.get(integer(result['slot']), '其他')})
    result['loot'] = filtered
    if not for_html or result['tab'] == 'skills':
        skills = journal_files.read_skills(index, data, boss, difficulty)
        from botend.services.journal_skill_art import section_icon_urls
        icons = section_icon_urls(skills['sections'])
        skills = {**skills, 'sections': [{**row, 'icon_url': icons.get(row.get('icon'), '')} for row in skills['sections']]}
        result['boss'] = journal_files.filter_skills(skills, role)
        result['skill_filter_data'] = {key: skills[key] for key in ('boss', 'sections', 'roles')}
    else:
        # 掉落 HTML 只需要首领身份；不加载任何战斗技能正文。
        result['boss'] = {'id': boss['id'], 'name': boss['name']}
    result['boss'].update(loot=[row for row in filtered if boss['id'] in {owner['id'] for owner in row['sources']}],
                          loot_total=loot_counts[boss['id']])
    return result


def difficulty_item_context(difficulties, difficulty):
    rows = [row for row in difficulties if row.get('id') == difficulty]
    if len(rows) != 1 or type(rows[0].get('context')) is not int:
        return None
    return rows[0]['context']


def _is_ptr_preview(source):
    return source.get('key') == 'ptr' and source.get('build', '').startswith('12.2.')


def _ptr_drop_icon(row):
    default = row.get('ptr_default') or {}
    for icon in (default.get('icon'), *default.get('fallback_icons', []), row.get('icon')):
        url = display_image_url(ptr2_tooltip_icon_source(str(icon))) if icon else ''
        if url:
            return url
    return ''


def _ptr_drop_details(item_id, row, source, reference=None):
    default = row.get('ptr_default') or {}
    cosmetic = row.get('ptr_cosmetic')
    gear = row.get('class_id') in (2, 4) and not cosmetic
    note = '12.2 PTR 手册掉落。'
    if gear and reference:
        return {'name': row['name'], 'source': source['label'],
                'url': f'https://www.wowhead.com/ptr-2/item={item_id}', 'icon': _ptr_drop_icon(row),
                'ptr_text_sources': row.get('ptr_text_sources') or {}, **reference,
                'quality': reference['quality'] if reference['quality'] is not None else row.get('quality')}
    if gear:
        note += '暂无已核验的属性。'
    elif cosmetic:
        note += '此物品用于外观收藏。'
    if default.get('item_level'):
        note += f' PTR-2 默认变体为装等 {default["item_level"]}。'
    text_sources = row.get('ptr_text_sources') or {}
    if 'machine' in text_sources.values():
        note += ' 文字含机器译文。'
    return {'name': row['name'], 'quality': row.get('quality'), 'source': source['label'],
            'url': f'https://www.wowhead.com/ptr-2/item={item_id}',
            'icon': _ptr_drop_icon(row),
            'status': 'unresolved' if gear else 'not_equipment',
            'complete': False, 'item_level': None, 'stats': [], 'effects': [],
            'lines': [row['description']] if row.get('description') else [],
            'note': note, **({'ptr_text_sources': text_sources} if text_sources else {})}


def build_loot_projection(release, instance_id, bosses, difficulty, source):
    """后台构建完整副本掉落，保留旧的资格、分支和数值展示规则。"""
    item_context = difficulty_item_context((release.manifest or {}).get('catalog', {}).get('difficulties', []), difficulty)
    ptr_preview = _is_ptr_preview(source)
    by_item = {}
    from botend.services.ptr_journal_difficulty import RESIDUAL_LABELS, residual_category, residual_selectors
    selectors = residual_selectors(release, instance_id, difficulty, source, bosses=bosses) if ptr_preview else {}
    drop_owners = {}
    for owner in bosses:
        for drop in owner.payload['loot']:
            if difficulty not in drop['difficulty_ids']:
                continue
            if selectors and selectors.get((owner.journal_id, drop['id'], drop['item_id'])) == 'event_ineligible':
                continue
            type_id, type_name = ('item:cosmetic', '外观') if ptr_preview and drop.get('ptr_cosmetic') else equipment_type(drop)
            if ptr_preview:
                drop_owners.setdefault(drop['item_id'], set()).add((owner.journal_id, drop['id']))
            row = by_item.setdefault(drop['item_id'], {**drop, 'item_type': type_id, 'type_name': type_name, 'sources': []})
            if owner.journal_id not in {s['id'] for s in row['sources']}:
                row['sources'].append({'id': owner.journal_id, 'name': owner.name})
            row['condition_id'] = row['condition_id'] or drop['condition_id']
            row['display_season_id'] = row['display_season_id'] or drop['display_season_id']
    drops = enrich_loot_specializations(list(by_item.values()), source['key'], fallback_branch=(
        'ptr' if str(instance_id) in (release.manifest or {}).get('ptr_overlays', {}) else 'retail'))
    # 基础身份独立于 tooltip 完整度；只投影副本掉落，不改发布快照。
    from botend.services.ptr_item_reference import attach_defaults, reference_rows
    from botend.services.ptr_journal_difficulty import exact_rows, keystone_source, mythic_rows
    keystone = keystone_source(instance_id, difficulty, source)
    if keystone:
        attach_defaults([row for row in drops if not row.get('ptr_default')])
    ptr_items = reference_rows(release, instance_id, source, by_item, difficulty=difficulty) if ptr_preview else {}
    if ptr_preview:
        if keystone:
            ptr_items.update(mythic_rows(instance_id, drop_owners))
        ptr_items = {**ptr_items, **exact_rows(release, instance_id, difficulty, item_context, drop_owners, source)}
    display_metadata = {} if ptr_preview else load_item_display_metadata(by_item)
    filtered = []
    seen = set()
    for row in drops:
        row['search_names'] = [row['name']]
        if ptr_preview and row.get('ptr_original_name'):
            row['search_names'].append(row['ptr_original_name'])
        display = display_metadata.get(row['item_id'], {})
        row['name_localized'] = (bool(display.get('name_zh')) or bool(row.get('name_localized'))
                                 or bool((row.get('ptr_text_sources') or {}).get('name_zh')))
        if display.get('name_zh'):
            row['name'] = display['name_zh']
        row['icon_url'] = display.get('icon_url', '')
        row['search_names'].append(row['name'])
        row['filter_classes'] = [cid for cid, _ in CLASSES if class_matches(row, cid)]
        row['filter_specs'] = [spec['id'] for cid, _ in CLASSES for spec in specialization_options(cid)
                               if class_matches(row, cid, spec['id'])]
        identity = (row['item_id'], row['faction'], row['display_season_id'], row['condition_id'])
        if identity in seen:
            continue
        seen.add(identity)
        if ptr_preview:
            details = _ptr_drop_details(row['item_id'], row, source, ptr_items.get(row['item_id']))
            category = residual_category(selectors, row['item_id'], drop_owners[row['item_id']]) if selectors else None
            if category:
                reference = ptr_items.get(row['item_id'])
                if reference and reference['variant_scope'] != 'ptr-2-default':
                    raise ValueError('PTR 难度证据与未确认坐标冲突')
                details = {k: details[k] for k in ('name', 'quality', 'icon', 'source', 'url', 'ptr_text_sources') if k in details}
                label = RESIDUAL_LABELS[category]
                details.update(status='scaling' if category == 'legacy_normal' else 'unconfirmed',
                               complete=False, difficulty_id=difficulty, item_level=None, stats=[], effects=[],
                               lines=[label], note='', default_reference=reference)
            filtered.append({**row, 'quality': details['quality'], 'icon_url': details['icon'], 'details': details})
            continue
        details = _present_tooltip(cached_tooltip(
            'item', row['item_id'], difficulty, source['build'],
            use_current_catalog=source['key'] == 'current',
            data_branch=source.get('data_branch') or (source['key'] if source['key'] in ('ptr', 'beta') else ('' if source['key'] == 'current' else 'retail')),
            item_context=item_context, instance_id=instance_id,
        ), source)
        filtered.append({**row, 'quality': details.get('quality', row['quality']), 'details': details})
    return {'loot': filtered, 'loot_total': len(drops),
            'slots': [{'id': slot, 'name': SLOTS.get(slot, '其他')} for slot in sorted({d['slot'] for d in drops})],
            'item_types': [{'id': key, 'name': name} for key, name in sorted({(d['item_type'], d['type_name']) for d in drops})]}


def loot_matches(row, result):
    """与浏览器共用已投影的职业资格，避免请求内读取装备目录。"""
    query = result['loot_q']
    return (not result['loot_boss'] or any(s['id'] == result['loot_boss'] for s in row['sources'])) and (
        not result['item_type'] or row['item_type'] == result['item_type']) and (
        result['slot'] == '' or row['slot'] == integer(result['slot'])) and (
        not result['class_id'] or result['class_id'] in row['filter_classes']) and (
        not result['spec_id'] or result['spec_id'] in row['filter_specs']) and (
        not query or query == str(row['item_id']) or any(query.casefold() in name.casefold() for name in row['search_names']))


class PortalAdventureJournalView(View):
    def get(self, request):
        return render(request, 'portal/adventure_journal.html', catalog_data(request))


class PortalAdventureJournalDetailView(View):
    def get(self, request, instance_id):
        try:
            result = detail_data(request, instance_id, for_html=True)
        except journal_files.JournalSnapshotUnavailable:
            return HttpResponse('冒险手册资料暂不可用，请稍后刷新重试。', status=503)
        return render(request, 'portal/adventure_journal_detail.html', result)


class PortalAdventureJournalAPIView(View):
    def get(self, request, instance_id=None):
        try:
            if instance_id and request.GET.get('snapshot_status') == '1':
                from botend.services.journal_loot_snapshot import read_loot_projection
                index = journal_files.read_index()
                data = journal_files.read_instance(index, instance_id)
                difficulty = _detail_difficulty(request, data['instance'])
                projection = read_loot_projection(index['release']['id'], instance_id, difficulty, data['instance']['source'],
                                                  journal_version=data['loot_versions'][str(difficulty)])
                response = JsonResponse({'snapshot': projection['snapshot']})
                response['Cache-Control'] = 'no-store'
                return response
            result = detail_data(request, instance_id) if instance_id else catalog_data(request)
        except journal_files.JournalSnapshotUnavailable:
            return JsonResponse({'snapshot': {'state': 'unavailable'}, 'message': '手册资料暂不可用，请稍后重试。'}, status=503)
        for key in ('loot_catalog', 'loot_filter_data', 'instance_catalog', 'catalog_filter_data', 'skill_filter_data'):
            result.pop(key, None)
        return JsonResponse(result, json_dumps_params={'ensure_ascii': False})


class PortalAdventureJournalArtView(View):
    def get(self, request, file_id):
        try:
            index = journal_files.read_index()
        except journal_files.JournalSnapshotUnavailable:
            return HttpResponse('手册图片资料暂不可用。', status=503)
        if file_id not in index['art_ids']:
            raise Http404('图片未被当前手册引用')
        # Only use the exact published rendition; never fetch/decode Wago art on GET.
        url = display_image_url(f'/portal/adventure-journal/art/{file_id}/?v=2')
        if url and url.startswith('https://oss.wowdaily.cn/'):
            return HttpResponseRedirect(url)
        raise Http404('图片尚未发布至 OSS')


class PortalAdventureJournalTooltipView(View):
    def get(self, request, instance_id, kind, entry_id):
        if kind not in ('item', 'spell'):
            raise Http404('不支持的详情类型')
        try:
            index = journal_files.read_index()
            data = journal_files.read_instance(index, instance_id)
            difficulty = _detail_difficulty(request, data['instance'])
            owners, boss = journal_files.select_boss(data, difficulty, integer(request.GET.get('boss')))
            if not boss:
                raise Http404('没有首领')
            source = data['instance']['source']
            context = {'difficulty': difficulty, 'release': {'build': source['build']}, 'source': source}
            if kind == 'spell':
                skills = journal_files.read_skills(index, data, boss, difficulty)
                referenced = skills['tooltips'].get(str(entry_id))
                if not referenced:
                    raise Http404('此首领当前难度未引用该技能')
                note = f'{source["label"]}，按当前难度解析；动态效果以游戏内实际状态为准。'
                text_sources = referenced.get('ptr_text_sources') or {}
                if 'machine' in text_sources.values():
                    note += ' 文字含机器译文。'
                return JsonResponse({'name': referenced['title'], 'lines': referenced['text'].splitlines(),
                                     'source': 'Wago', 'url': f'https://wago.tools/journal/{data["instance"].get("source_journal_id", instance_id)}?build={source.get("text_build") or source["build"]}',
                                     'note': note, **({'ptr_text_sources': text_sources} if text_sources else {})},
                                    json_dumps_params={'ensure_ascii': False})
            referenced = data['references'][str(difficulty)].get(str(entry_id))
            if not referenced:
                raise Http404('此副本当前难度未引用该物品')
        except journal_files.JournalSnapshotUnavailable:
            return JsonResponse({'message': '手册详情暂不可用，请稍后重试。'}, status=503)
        from botend.services.journal_loot_snapshot import read_loot_projection
        projection = read_loot_projection(index['release']['id'], instance_id, difficulty, source,
                                          journal_version=data['loot_versions'][str(difficulty)])
        if projection['snapshot']['state'] == 'ready':
            row = next((r for r in projection['loot'] if r['item_id'] == entry_id), None)
            if row is None:
                raise Http404('当前掉落中没有该物品')
            return JsonResponse(_published_item_details(row, projection, source, instance_id), json_dumps_params={'ensure_ascii': False})
        if _is_ptr_preview(source):
            return JsonResponse({'error': '掉落详情暂不可用，请稍后重试。'}, status=503)
        # Retail can still serve a catalog-only tooltip when no listing exists yet.
        from botend.services.journal_tooltip import tooltip
        try:
            return JsonResponse(_present_tooltip(tooltip(
                kind, entry_id, context['difficulty'], context['release']['build'],
                use_current_catalog=source['key'] == 'current',
                data_branch=source.get('data_branch') or (source['key'] if source['key'] in ('ptr', 'beta') else ('' if source['key'] == 'current' else 'retail')),
                item_context=difficulty_item_context(index['difficulties'], difficulty),
                instance_id=instance_id,
            ), source), json_dumps_params={'ensure_ascii': False})
        except ValueError:
            item = load_item_display_metadata([entry_id])[entry_id]
            if item['display_name'] == f'#{entry_id}':
                raise Http404('中央物品目录缺少此物品')
            qualities = {0: '粗糙', 1: '普通', 2: '优秀', 3: '精良', 4: '史诗', 5: '传说', 6: '神器', 7: '传家宝'}
            journal_item = item['journal_item']
            lines = [f'{qualities.get(item["quality"], "物品")} · {SLOTS.get(item["inventory_type"], "其他")}']
            bonding = {1: '拾取后绑定', 2: '装备后绑定', 3: '使用后绑定', 4: '任务物品'}.get(journal_item.get('bonding'))
            if bonding:
                lines.append(bonding)
            if journal_item.get('required_level', 0) > 0:
                lines.append(f'需要等级 {journal_item["required_level"]}')
            if item['display_description']:
                lines.extend(item['display_description'].splitlines())
            source_names = [owner['name'] for owner in referenced]
            lines.append('掉落首领：' + '、'.join(source_names))
            status = 'basic' if item['catalog_type'] == 'equipment' else 'not_equipment'
            note = (
                '中央物品目录已确认这是非装备掉落；此物品没有装备属性或装备特效。'
                if status == 'not_equipment' else
                '中央物品目录只有基础事实，尚无匹配此构建的装备属性变体。'
            )
            return JsonResponse({
                'name': item['display_name'],
                'lines': lines,
                'source': 'LMonitor 中央物品目录',
                'url': item['wowhead_url'],
                'icon': item['icon_url'],
                'note': note,
                'status': status,
                'complete': False,
                'item_level': None,
                'stats': [],
                'effects': [],
            }, json_dumps_params={'ensure_ascii': False})

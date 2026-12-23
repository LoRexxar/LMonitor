"""副本更新的公开列表与阅读页。"""

import json
from pathlib import Path
import re

from django.conf import settings
from django.core.cache.backends.filebased import FileBasedCache
from django.db.models import F, Func, JSONField, Q, Value
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views import View

from botend.models import WowInstanceChangeReport
from botend.services.simc_benchmark_result_snapshot import _lock
from botend.services.wow_instance_changes import KINDS
from botend.services.wow_instance_storage import unpack_units
from botend.services.wow_report_titles import SERVERS, instance_report_title
from botend.services.wow_instance_spell_names import (
    accepted_source_name, catalogue, frozen_root_names, frozen_record_names,
)


def _has_localized_spell(report, query):
    for instance in _search_instances(report):
        for unit in instance['units']:
            for spell in unit['spells']:
                name, source = frozen_root_names(report.branch, spell)
                if source and name != source and query in name.casefold():
                    return True
                for row in spell['records']:
                    name, source = frozen_record_names(report.branch, row)
                    if source and name != source and query in name.casefold():
                        return True
    return False


def _search_reports(reports, query, *, extra=None):
    text_match = Q(search_text__icontains=query)
    direct = text_match | (extra or Q())
    branch, _, names = catalogue()
    folded = query.casefold()
    aliases = Q()
    for ident, (original, translated) in names.items():
        if folded in translated.casefold():
            aliases |= Q(search_text__contains=f' {ident} ', search_text__icontains=original)
    if aliases:
        candidates = reports.filter(aliases, branch=branch).exclude(text_match).order_by().only('pk', 'branch').annotate(
            search_rows=_SearchRows(), packed=F('document__units_z'),
        )
        ids = [report.pk for report in candidates.iterator() if _has_localized_spell(report, folded)]
        direct |= Q(pk__in=ids)
    return reports.filter(direct)


class PortalWowInstanceChangeView(View):
    def get(self, request, report_id):
        try:
            return self._read(request, report_id)
        except Http404:
            return self._archived(request, report_id)

    def _archived(self, request, report_id):
        # 收藏的旧链接使用原报告的副本序号。拆分后只重排第一层，证据内部序号不变。
        old = get_object_or_404(WowInstanceChangeReport.objects.filter(
            pk=report_id, status__in=('published', 'archived'), scope='', has_raid=True, has_dungeon=True,
        ).only('branch', 'channel', 'source_id').annotate(
            ids=_InstanceColumn('id'), kinds=_InstanceColumn('kind'),
        ))
        children = {row.scope: row for row in WowInstanceChangeReport.objects.filter(
            channel=old.channel, source_id=old.source_id, status='published', scope__in=KINDS,
        ).only('scope', 'title')}
        if children.keys() != KINDS.keys():
            raise Http404
        params = request.GET.copy()
        key = 'evidence' if 'evidence' in params else 'fragment'
        index = None
        if key in params:
            pattern = r'[0-9]{1,9}(?:\.[0-9]{1,9}){3}' if key == 'evidence' else r'[0-9]{1,6}'
            if not re.fullmatch(pattern, params[key]):
                raise Http404
            position, _, tail = params[key].partition('.')
            if int(position) >= len(old.kinds):
                raise Http404
            index = int(position)
        elif 'instance' in params:
            index = next((i for i, ident in enumerate(old.ids) if str(ident) == params['instance']), None)
        if index is not None:
            child = children.get(old.kinds[index])
            if not child:
                raise Http404
            local = old.kinds[:index].count(old.kinds[index])
            anchor = ''
            if key in params:
                params[key] = f'{local}.{tail}' if key == 'evidence' else str(local)
            else:
                # 覆盖浏览器随重定向继承的旧锚点，定位拆分后的同一座副本。
                anchor = f'#instance-{local}'
            return redirect(reverse('portal_wow_instance_change', args=[child.pk]) + '?' + params.urlencode() + anchor)
        choices = [
            (KINDS[kind], child.pk, instance_report_title(old.branch, old.channel, child.title))
            for kind, child in sorted(children.items())
        ]
        return render(request, 'portal/wow_instance_change.html', {
            'report': old, 'branch_name': SERVERS[old.branch], 'page_title': '选择副本改动报告',
            'split_choices': choices, 'old_query': params.urlencode(),
        })

    def _read(self, request, report_id):
        reports = WowInstanceChangeReport.published().filter(pk=report_id)
        params = request.GET.copy()
        evidence_key = params.pop('evidence', [None])[-1]
        query = params.get('q', '').strip()[:120]
        params.pop('page', None)
        fragment = params.pop('fragment', [None])[-1]
        offset = params.pop('offset', ['0'])[-1]
        if evidence_key is not None:
            report, evidence = _instance_evidence(reports, evidence_key)
            context = {'evidence': evidence, 'back_query': params.urlencode(),
                       'back_anchor': f'instance-{evidence_key.split(".")[0]}'}
        elif fragment is not None:
            if not re.fullmatch(r'[0-9]{1,6}', fragment) or not re.fullmatch(r'[0-9]{1,9}', offset):
                raise Http404
            report = get_object_or_404(reports.only('branch', 'published_at'))
            instances = _reader_instances(reports, report)
            index = int(fragment)
            if index >= len(instances):
                raise Http404
            return render(request, 'portal/_wow_instance_chunk.html',
                          _instance_chunk(report.branch, index, instances[index], query, params, int(offset)))
        else:
            summary = _report_summary(reports)
            if not query:
                summary = summary.annotate(instance_ids=_InstanceColumn('id'), instance_names=_InstanceColumn('name'),
                                           instance_kinds=_InstanceColumn('kind'), instance_mplus=_InstanceColumn('mplus'))
            report = get_object_or_404(summary)
            context = _reader_page(reports, report, query, params)
        context.update(report=report, document=_detail_summary(report), branch_name=SERVERS[report.branch],
                       page_title=instance_report_title(report.branch, report.channel, report.title))
        return render(request, 'portal/wow_instance_change.html', context)


_CHUNK_SIZE = 40
_SUMMARY_FIELDS = ('coordinate', 'instance_count', 'boss_count', 'skill_count', 'record_count',
                   'source_url', 'diagnostics')

# 投影保留检索字段和冻结位置；正文只读取当前页的记录。
_SEARCH_LEVELS = (
    ('instances', {'id': 'BIGINT', 'name': 'TEXT', 'kind': 'VARCHAR(8)', 'map_id': 'BIGINT', 'mplus': 'INT'}),
    ('units', {'id': 'BIGINT', 'name': 'TEXT', 'kind': 'VARCHAR(8)'}),
    ('spells', {'id': 'BIGINT', 'name': 'TEXT', 'name_build': 'VARCHAR(32)', 'name_original': 'TEXT',
                'has_name_original': 'EXISTS name_original'}),
    ('records', {'id': 'BIGINT', 'spell_id': 'BIGINT', 'spell_name': 'TEXT', 'spell_name_original': 'TEXT',
                 'section_name': 'TEXT', 'build': 'VARCHAR(32)', 'previous_build': 'VARCHAR(32)',
                 'has_spell_name_original': 'EXISTS spell_name_original',
                 'has_after_relations': 'EXISTS evidence.after_relations[0]'}),
)
_READER_LEVELS = (*_SEARCH_LEVELS[:-1], ('records', {
    **_SEARCH_LEVELS[-1][1], 'table': 'VARCHAR(64)', 'push': 'BIGINT', 'proof': 'VARCHAR(16)', 'action': 'TEXT',
    'difficulties': 'JSON', 'player_fields': 'JSON', 'effect_after': 'VARCHAR(16)', 'effect_before': 'VARCHAR(16)',
    'effect_baseline': 'VARCHAR(16)',
}))
_PATHS = {f'effect_{name}': f'evidence.{side}.EffectIndex'
          for name, side in (('after', 'after'), ('before', 'before'), ('baseline', 'client_baseline'))}


class _SearchRows(Func):
    """按冻结位置投影全报告的检索及正文所需字段。"""

    output_field = JSONField()

    def __init__(self, *, reader=False, instance=None):
        self.levels = _READER_LEVELS if reader else _SEARCH_LEVELS
        self.instance = instance
        super().__init__('document')

    def as_mysql(self, compiler, connection, **extra_context):
        document, params = compiler.compile(self.source_expressions[0])
        nested = ''
        values = []
        for index, (path, fields) in reversed(tuple(enumerate(self.levels))):
            position = f'pos_{index}'
            columns = [f'{position} FOR ORDINALITY']
            items = [position]
            for key, data_type in fields.items():
                name = f'v{index}_{key}'
                if data_type.startswith('EXISTS '):
                    columns.append(f"{name} INT EXISTS PATH '$.{data_type.removeprefix('EXISTS ')}'")
                else:
                    columns.append(f"{name} {data_type} PATH '$.{_PATHS.get(key, key)}'")
                items.append(name)
            values.insert(0, f"JSON_ARRAY({', '.join(items)})")
            json_path = f'$.{path}[*]'
            if not index and self.instance is not None:
                json_path = f'$.instances[{self.instance}]'
            nested = f"{'NESTED PATH ' if index else ''}'{json_path}' COLUMNS ({', '.join(columns)}{nested})"
            if index:
                nested = ', ' + nested
        return (f"(SELECT JSON_ARRAYAGG(JSON_ARRAY({', '.join(values)})) "
                f"FROM JSON_TABLE({document}, {nested}) AS report_rows)", params)

    def as_sqlite(self, compiler, connection, **extra_context):
        document, params = compiler.compile(self.source_expressions[0])
        levels = []
        parent = f"JSON_EACH({document}, '$.instances') AS part"
        binary = connection.Database.sqlite_version_info >= (3, 45)
        for index, (_, fields) in enumerate(self.levels):
            items = ['position']
            for key, data_type in fields.items():
                if data_type.startswith('EXISTS '):
                    items.append(f"JSON_TYPE(payload, '$.{data_type.removeprefix('EXISTS ')}') IS NOT NULL")
                else:
                    items.append(f"JSON_EXTRACT(payload, '$.{_PATHS.get(key, key)}')")
            packed = f"JSON_ARRAY({', '.join(items)})"
            previous = [f'level_{i}' for i in range(index)]
            payload = 'JSONB(part.value)' if binary else 'part.value'
            scoped = index == 0 and self.instance is not None
            position = '1' if scoped else 'part.key + 1'
            where = f' WHERE part.key = {self.instance}' if scoped else ''
            input_columns = ', '.join([*previous, f'{position} AS position', f'{payload} AS payload'])
            # 每层 JSON 解析一次，避免为每个字段反复展开包含原始证据的大对象。
            levels.append(f'input_{index} AS MATERIALIZED (SELECT {input_columns} FROM {parent}{where})')
            parent = f'input_{index}'
            if index + 1 == len(self.levels):
                packed = ', '.join([*(f'JSON({level})' for level in previous), packed])
                return f"(WITH {', '.join(levels)} SELECT JSON_GROUP_ARRAY(JSON_ARRAY({packed})) FROM {parent})", params
            child = self.levels[index + 1][0]
            extract = 'JSONB_EXTRACT' if binary else 'JSON_EXTRACT'
            fields = ', '.join([*previous, f'{packed} AS level_{index}', f"{extract}(payload, '$.{child}') AS children"])
            levels.append(f'part_{index} AS MATERIALIZED (SELECT {fields} FROM {parent})')
            parent = f'part_{index} LEFT JOIN JSON_EACH(part_{index}.children) AS part'


def _search_instances(report, projection=_SEARCH_LEVELS):
    instances = []
    # JSON_ARRAYAGG 在 MySQL 不保证顺序，正文和证据链接按冻结序号恢复。
    for row in sorted(report.search_rows or (), key=lambda levels: tuple(level[0] or 0 for level in levels)):
        collection = instances
        for index, ((_, fields), (position, *values)) in enumerate(zip(projection, row)):
            if position is None:
                break
            child = projection[index + 1][0] if index + 1 < len(projection) else None
            if position > len(collection):
                part = dict(zip(fields, values))
                # 老制品没有原名字段，继续沿已有的旧名称判定。
                for key in ('name_original', 'spell_name_original'):
                    if not part.pop(f'has_{key}', True):
                        del part[key]
                if child:
                    part[child] = []
                collection.append(part)
            if child:
                collection = collection[position - 1][child]
    if report.packed:
        bodies = report.packed if isinstance(report.packed, list) else [report.packed]
        for instance, body in zip(instances, bodies, strict=True):
            instance['units'] = unpack_units(body)
            for unit in instance['units']:
                for spell in unit['spells']:
                    for record in spell['records']:
                        # 缓存只保留阅读投影，原始证据由单条核查入口按需提取。
                        evidence = record.pop('evidence')
                        record['has_after_relations'] = bool(evidence.get('after_relations'))
                        for field, path in _PATHS.items():
                            side = path.split('.')[1]
                            record[field] = (evidence.get(side) or {}).get('EffectIndex')
    return instances


class _InstanceColumn(Func):
    """按冻结顺序读取导航字段，不将其余副本数据带出数据库。"""

    function = 'JSON_EXTRACT'
    output_field = JSONField()

    def __init__(self, key):
        self.key = key
        super().__init__('document', Value(f'$.instances[*].{key}'))

    def as_sqlite(self, compiler, connection, **extra_context):
        sql, params = compiler.compile(self.source_expressions[0])
        return (
            '(SELECT JSON_GROUP_ARRAY(value) FROM (SELECT JSON_EXTRACT(item.value, %s) AS value '
            f"FROM JSON_EACH({sql}, '$.instances') AS item ORDER BY item.key))",
            (f'$.{self.key}', *params),
        )


def _report_summary(reports):
    fields = {f'detail_{key}': F(f'document__{key}') for key in _SUMMARY_FIELDS}
    return reports.only('branch', 'channel', 'title', 'published_at', 'has_dungeon', 'has_raid', 'has_mplus').annotate(**fields)


def _detail_summary(report):
    return {key: getattr(report, f'detail_{key}') for key in _SUMMARY_FIELDS}


def _project_reader(reports, index=None):
    packed = 'document__units_z' if index is None else f'document__units_z__{index}'
    row = get_object_or_404(reports.only('pk').annotate(
        search_rows=_SearchRows(reader=True, instance=index), packed=F(packed),
        target_build=F('document__coordinate__to_build')))
    instances = _search_instances(row, _READER_LEVELS)
    for instance in instances:
        instance['target_build'] = row.target_build
    return instances


def _reader_instances(reports, report):
    root = Path(getattr(settings, 'WOW_INSTANCE_READER_CACHE_ROOT', Path(settings.BASE_DIR) / 'var/instance-reader'))
    storage = FileBasedCache(str(root), {'TIMEOUT': 1800, 'OPTIONS': {'MAX_ENTRIES': 16}})
    # 已发布报告不可覆盖；发布时间隔离重新发布，读路径只缓存展示投影。
    stamp = report.published_at.isoformat() if report.published_at else 'none'
    key = f'instance-reader:v3:{reports.db}:{report.pk}:{stamp}'
    instances = storage.get(key)
    if instances is None:
        with _lock(root / f'projection-{report.pk % 8}.lock'):
            instances = storage.get(key)
            if instances is None:
                instances = _project_reader(reports)
                storage.set(key, instances)
    return instances


def _load_links(index, ident, offset, params):
    next_params = params.copy()
    next_params.pop('all', None)
    next_params['fragment'] = index
    next_params['offset'] = offset
    fallback = params.copy()
    fallback['instance'] = ident
    fallback['all'] = '1'
    return {'url': '?' + next_params.urlencode(), 'fallback': '?' + fallback.urlencode() + f'#instance-{index}'}


def _mode_params(params):
    toggled = params.copy()
    if toggled.get('verify') == '1':
        toggled.pop('verify')
    else:
        toggled['verify'] = '1'
    return toggled


def _reader_page(reports, report, query, params):
    if query:
        instances = _reader_instances(reports, report)
        counts = {}
        for i, _, _, _, rows in _matching_instance_records(report.branch, enumerate(instances), query.casefold()):
            counts[i] = counts.get(i, 0) + len(rows)
        choices = [{'index': i, **{key: instances[i][key] for key in ('id', 'name', 'kind', 'mplus')}} for i in counts]
    else:
        choices = [dict(index=i, id=ident, name=name, kind=kind, mplus=mplus) for i, (ident, name, kind, mplus) in
                   enumerate(zip(report.instance_ids or (), report.instance_names or (), report.instance_kinds or (),
                                 report.instance_mplus or ()))]
    selected = next((choice for choice in choices if str(choice['id']) == params.get('instance')),
                    choices[0] if choices else None)
    if selected:
        index = selected['index']
        instance = instances[index] if query else _project_reader(reports, index)[0]
        selected['initial'] = _instance_chunk(report.branch, index, instance, query, params,
                                               limit=None if params.get('all') == '1' else _CHUNK_SIZE)
    for choice in choices:
        choice['kind_name'] = KINDS[choice['kind']]
        choice['load'] = _load_links(choice['index'], choice['id'], 0, params)
    return {
        'choices': choices, 'selected': selected, 'selected_anchor': selected['index'] if selected and params.get('instance') else None,
        'query': query, 'verify': params.get('verify') == '1', 'mode_query': _mode_params(params).urlencode(),
        'match_count': sum(counts.values()) if query else None,
    }


def _instance_chunk(branch, index, instance, query, params, offset=0, *, limit=_CHUNK_SIZE):
    groups = list(_matching_instance_records(branch, [(index, instance)], query.casefold()))
    if params.get('verify') != '1':
        groups = [(i, u, s, spell, _distinct_rows(spell, rows)) for i, u, s, spell, rows in groups]
    count = sum(len(rows) for *_, rows in groups)
    size = min(limit, max(0, count - offset)) if limit is not None else max(0, count - offset)
    verify = params.get('verify') == '1'
    sections, technical_count = _visible_instance_records(branch, {index: instance},
                                                          _record_window(groups, offset, size), verify)
    if sections:
        from botend.services.wow_instance_change_icons import decorate
        units = sections[0]['units']
        build = instance.get('target_build')
        decorate(branch, units, build)
        if not verify:
            from botend.services.wow_instance_spell_text import decorate_spells
            decorate_spells(branch, build, units)
    next_offset = offset + size
    params = params.copy()
    params['instance'] = instance['id']
    params.pop('all', None)
    return {'section': sections[0] if sections else None, 'verify': verify, 'technical_count': technical_count,
            'evidence_query': params.urlencode(), 'mode_query': _mode_params(params).urlencode(), 'index': index,
            'load': _load_links(index, instance['id'], next_offset, params) if next_offset < count else None}


def _matching_instance_records(branch, instances, query):
    numeric = query.isdecimal()

    def matches(ident, names):
        return str(ident) == query if numeric else any(query in name.casefold() for name in names)

    for i, instance in instances:
        instance_match = not query or matches(instance['id'], (instance['name'],))
        for u, unit in enumerate(instance['units']):
            unit_match = instance_match or matches(unit['id'], (unit['name'],))
            for s, spell in enumerate(unit['spells']):
                records = spell['records']
                if unit_match or matches(spell['id'], () if numeric else frozen_root_names(branch, spell)):
                    rows = range(len(records))
                else:
                    rows = [r for r, row in enumerate(records) if query == str(row['id'])
                            or matches(row['spell_id'], () if numeric else frozen_record_names(branch, row))]
                if rows:
                    yield i, u, s, spell, rows


def _distinct_rows(spell, rows):
    # 在切分懒加载窗口前合并各难度相同的展示变动，保留原行号给核查和搜索。
    seen = set()
    result = []
    for index in rows:
        row = spell['records'][index]
        fields = row['player_fields']
        if fields:
            key = (row['table'], row['action'], tuple(
                (field['field'], field['before'], field['after']) for field in fields))
            if key in seen:
                continue
            seen.add(key)
        result.append(index)
    return result


def _record_window(groups, offset, remaining):
    for i, u, s, spell, rows in groups:
        if not remaining:
            break
        if offset >= len(rows):
            offset -= len(rows)
            continue
        shown = rows[offset:offset + remaining]
        offset = 0
        remaining -= len(shown)
        yield i, u, s, spell, shown


_PROOF_LABELS = {
    'build': '构建前后', 'baseline': '同构建基表 → 本次', 'previous': '前次热修 → 本次',
    'current': '仅本次值',
}
_READER_EVENTS = {
    'Spell': ('新增法术记录', '移除法术记录'),
    'SpellEffect': ('新增效果记录', '移除效果记录'),
    'JournalEncounterSection': ('新增冒险手册条目', '移除冒险手册条目'),
    'JournalSectionXDifficulty': ('添加手册条目适用难度', '移除手册条目适用难度'),
    'JournalEncounterXDifficulty': ('添加首领适用难度', '移除首领适用难度'),
}
_KEY_FIELDS = {'MaxTargets': 0, 'EffectBasePointsF': 1}
_EMPTY_EFFECT_FIELDS = {
    'EffectTriggerSpell': '0', 'EffectBonusCoefficient': '0', 'BonusCoefficientFromAP': '0', 'PvpMultiplier': '1',
}
_UNVERIFIED_VALUE = '旧值未核实'


def _player_field(field, table):
    key, before, after = field['field'], field['before'], field['after']
    if before == after:
        return False
    if table == 'Spell' and key == 'Name_lang' and before is None:
        return False
    if key == 'Title_lang':
        return accepted_source_name(before) != accepted_source_name(after)
    if key == 'BodyText_lang' and not (before or after):
        return False
    if table == 'SpellEffect' and key in _EMPTY_EFFECT_FIELDS and (before is None or after is None):
        return str(after if before is None else before) != _EMPTY_EFFECT_FIELDS[key]
    return True


def _reader_record(display, visible_names):
    fields = []
    current_name = None
    for field in display['player_fields']:
        if field['field'] in ('Description_lang', 'BodyText_lang') and any(
                '$' in str(field[key]) for key in ('before', 'after')):
            # 无法安全比较的原始公式仍保留在核查证据中。
            continue
        if field['before'] == _UNVERIFIED_VALUE:
            if field['after'] is None:
                continue
            if field['field'] == 'Name_lang':
                current_name = '' if field['after'] in visible_names else field['after']
                continue
            field = {**field, 'before': None, 'before_unverified': True}
        if _player_field(field, display['table']):
            fields.append(field)
    fields.sort(key=lambda field: _KEY_FIELDS.get(field['field'], 2))
    event = ''
    labels = _READER_EVENTS.get(display['table'])
    if labels and display['action'] in ('新增', '移除', '移除记录'):
        event = labels[0 if display['action'] == '新增' else 1]
    if not fields and not event and current_name is None:
        return None
    effect_index = next((display[key] for key in ('effect_after', 'effect_before', 'effect_baseline')
                         if display[key] is not None), None)
    proof = display['proof']
    name_only = not fields and not event
    if name_only:
        proof_label = ''
    elif fields and not event and all(field.get('before_unverified') for field in fields):
        proof_label = '当前值'
    elif proof == 'current' and event:
        proof_label = '本次热修'
    else:
        proof_label = _PROOF_LABELS[proof]
    return {
        'fields': fields, 'event': event, 'proof_label': proof_label,
        'current_name': current_name, 'name_only': name_only,
        'new_value_label': '仅新构建值' if proof == 'build' else '仅本次值',
        'effect': int(effect_index) + 1 if str(effect_index).isdecimal() else None,
        'priority': _KEY_FIELDS.get(fields[0]['field'], 2) if fields else 3,
    }


def _visible_instance_records(branch, instances, groups, verify):
    visible = {}
    technical_count = 0
    for i, u, s, spell, shown in groups:
        instance = instances[i]
        unit = instance['units'][u]
        root_name, root_original = frozen_root_names(branch, spell)
        records = []
        for r in shown:
            row = spell['records'][r]
            name, source = frozen_record_names(branch, row)
            related_name = name if row['spell_id'] != spell['id'] and name != root_name and source != root_original else ''
            visible_names = (root_name, root_original, related_name, source if related_name else '')
            reader = _reader_record(row, visible_names)
            if not reader:
                technical_count += 1
                if not verify:
                    continue
            records.append({
                'id': row['id'], 'table': row['table'], 'build': row['build'], 'push': row.get('push'),
                'spell_id': row['spell_id'], 'spell_name': related_name,
                'difficulties': row['difficulties'], 'evidence_key': f'{i}.{u}.{s}.{r}',
                **(reader or {}),
            })
        if not records:
            continue
        if not verify:
            records.sort(key=lambda record: record['priority'])
            seen = set()
            unique = []
            for record in records:
                key = (record['event'], record['current_name'],
                       tuple((f['field'], f['label'], f['before'], f['after']) for f in record['fields']))
                if key not in seen:
                    seen.add(key)
                    unique.append(record)
            records = unique
        # 标题中已包含回退法术 ID 时，页面不再重复显示一遍。
        instance_view = visible.setdefault(i, {**instance, 'units': {}, 'kind_name': KINDS[instance['kind']]})
        unit_view = instance_view['units'].setdefault(u, {**unit, 'position': u, 'spells': []})
        unit_view['spells'].append({
            'id': spell['id'], 'name': root_name, 'show_id': spell['id'] and root_name != f'法术 #{spell["id"]}',
            'records': records, 'position': s,
        })
    for instance in visible.values():
        instance['units'] = list(instance['units'].values())
    return list(visible.values()), technical_count


def _instance_evidence(reports, key):
    if not re.fullmatch(r'[0-9]{1,9}(?:\.[0-9]{1,9}){3}', key):
        raise Http404
    i, u, s, r = map(int, key.split('.'))
    instance = f'document__instances__{i}'
    unit = f'{instance}__units__{u}'
    report = get_object_or_404(_report_summary(reports).annotate(
        evidence_instance=F(f'{instance}__name'), evidence_unit=F(f'{unit}__name'),
        evidence_record=F(f'{unit}__spells__{s}__records__{r}'),
        packed=F(f'document__units_z__{i}'),
    ))
    row = report.evidence_record
    if report.packed:
        try:
            unit = unpack_units(report.packed)[u]
            report.evidence_unit = unit['name']
            row = unit['spells'][s]['records'][r]
        except IndexError:
            raise Http404
    if row is None:
        raise Http404
    return report, {
        'instance': report.evidence_instance, 'unit': report.evidence_unit,
        'spell': frozen_record_names(report.branch, row)[0] or '机制与关系',
        'spell_id': row['spell_id'], 'record': row,
        'raw': json.dumps(row['evidence'], ensure_ascii=False, indent=2),
    }

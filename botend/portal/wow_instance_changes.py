"""副本更新的公开列表与阅读页。"""

import json
import re

from django.core.paginator import Paginator
from django.db.models import F, Func, JSONField, Q, Value
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.views import View

from botend.models import WowInstanceChangeReport
from botend.services.wow_instance_changes import BRANCHES, KINDS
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


def _search_reports(reports, query):
    direct = Q(search_text__icontains=query)
    branch, _, names = catalogue()
    folded = query.casefold()
    aliases = Q()
    for ident, (original, translated) in names.items():
        if folded in translated.casefold():
            aliases |= Q(search_text__contains=f' {ident} ', search_text__icontains=original)
    if aliases:
        candidates = reports.filter(aliases, branch=branch).exclude(direct).order_by().only('pk', 'branch').annotate(
            search_rows=_SearchRows(),
        )
        ids = [report.pk for report in candidates.iterator() if _has_localized_spell(report, folded)]
        direct |= Q(pk__in=ids)
    return reports.filter(direct)


def instance_reports(request):
    kinds = {'dungeon': '地下城', 'mplus': '大秘境', 'raid': '团队副本'}
    branch = request.GET.get('instance_branch', '')
    kind = request.GET.get('instance_kind', '')
    query = request.GET.get('instance_q', '').strip()[:120]
    reports = WowInstanceChangeReport.objects.filter(status='published')
    if branch in BRANCHES:
        reports = reports.filter(branch=branch)
    if kind in kinds:
        reports = reports.filter(**{f'has_{kind}': True})
    if query:
        if query.isdecimal():
            # 索引文本中的编号独立成词，避免把 123 命中在 1234 内。
            reports = reports.filter(search_text__contains=f' {query} ')
        else:
            reports = _search_reports(reports, query)
    reports = reports.only('title', 'published_at', 'branch', 'channel').order_by('-published_at', '-pk')
    page = Paginator(reports, 15).get_page(request.GET.get('instance_page'))
    # MySQL 会把 JSON 投影带进列表排序，单个大制品就可能耗尽排序缓冲。
    page.object_list = list(page.object_list)
    counts = WowInstanceChangeReport.objects.filter(pk__in=[report.pk for report in page]).order_by().values_list(
        'pk', 'document__instance_count', 'document__skill_count',
    )
    summary = {pk: (instance_count, skill_count) for pk, instance_count, skill_count in counts}
    for report in page:
        report.instance_count, report.skill_count = summary.get(report.pk, (None, None))
    params = request.GET.copy()
    params.pop('instance_page', None)
    params['tab'] = 'instances'
    return {
        'instance_page': page, 'instance_query_params': params.urlencode(), 'build_branch': request.GET.get('branch', ''),
        'instance_branches': BRANCHES, 'instance_kinds': kinds,
        'instance_branch': branch, 'instance_kind': kind, 'instance_q': query,
    }


class PortalWowInstanceChangeView(View):
    def get(self, request, report_id):
        reports = WowInstanceChangeReport.objects.filter(pk=report_id, status='published')
        params = request.GET.copy()
        evidence_key = params.pop('evidence', [None])[-1]
        query = params.get('q', '').strip()[:120]
        if evidence_key is not None:
            report, evidence = _instance_evidence(reports, evidence_key)
            document = _detail_summary(report)
            context = {'evidence': evidence, 'back_query': params.urlencode()}
        elif query:
            report = get_object_or_404(_report_summary(reports).annotate(search_rows=_SearchRows()))
            document = _detail_summary(report)
            choices = _search_instances(report)
            selected = _selected_instance(choices, params.get('instance'))
            context = _instance_page(report.branch, choices, dict(enumerate(choices)), selected, query, params, reports)
        else:
            report = get_object_or_404(_report_summary(reports).annotate(
                instance_ids=_InstanceColumn('id'), instance_names=_InstanceColumn('name'),
            ))
            document = _detail_summary(report)
            choices = [{'id': ident, 'name': name}
                       for ident, name in zip(report.instance_ids or [], report.instance_names or [])]
            selected = _selected_instance(choices, params.get('instance'))
            instances = {}
            if choices:
                instance = get_object_or_404(reports.values_list(f'document__instances__{selected}', flat=True))
                instances = {selected: instance}
            context = _instance_page(report.branch, choices, instances, selected, query, params)
        context.update(report=report, document=document, branch_name=BRANCHES[report.branch])
        return render(request, 'portal/wow_instance_change.html', context)


_INSTANCE_RECORDS_PER_PAGE = 40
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


class _SearchRows(Func):
    """按冻结位置投影全报告的检索及正文所需字段。"""

    output_field = JSONField()

    def __init__(self):
        super().__init__('document')

    def as_mysql(self, compiler, connection, **extra_context):
        document, params = compiler.compile(self.source_expressions[0])
        nested = ''
        values = []
        for index, (path, fields) in reversed(tuple(enumerate(_SEARCH_LEVELS))):
            position = f'pos_{index}'
            columns = [f'{position} FOR ORDINALITY']
            items = [position]
            for key, data_type in fields.items():
                name = f'v{index}_{key}'
                if data_type.startswith('EXISTS '):
                    columns.append(f"{name} INT EXISTS PATH '$.{data_type.removeprefix('EXISTS ')}'")
                else:
                    columns.append(f"{name} {data_type} PATH '$.{key}'")
                items.append(name)
            values.insert(0, f"JSON_ARRAY({', '.join(items)})")
            nested = f"{'NESTED PATH ' if index else ''}'$.{path}[*]' COLUMNS ({', '.join(columns)}{nested})"
            if index:
                nested = ', ' + nested
        return (f"(SELECT JSON_ARRAYAGG(JSON_ARRAY({', '.join(values)})) "
                f"FROM JSON_TABLE({document}, {nested}) AS report_rows)", params)

    def as_sqlite(self, compiler, connection, **extra_context):
        document, params = compiler.compile(self.source_expressions[0])
        levels = []
        parent = f"JSON_EACH({document}, '$.instances') AS part"
        binary = connection.Database.sqlite_version_info >= (3, 45)
        for index, (_, fields) in enumerate(_SEARCH_LEVELS):
            items = ['position']
            for key, data_type in fields.items():
                if data_type.startswith('EXISTS '):
                    items.append(f"JSON_TYPE(payload, '$.{data_type.removeprefix('EXISTS ')}') IS NOT NULL")
                else:
                    items.append(f"JSON_EXTRACT(payload, '$.{key}')")
            packed = f"JSON_ARRAY({', '.join(items)})"
            previous = [f'level_{i}' for i in range(index)]
            payload = 'JSONB(part.value)' if binary else 'part.value'
            input_columns = ', '.join([*previous, 'part.key + 1 AS position', f'{payload} AS payload'])
            # 每层 JSON 解析一次，避免为每个字段反复展开包含原始证据的大对象。
            levels.append(f'input_{index} AS MATERIALIZED (SELECT {input_columns} FROM {parent})')
            parent = f'input_{index}'
            if index + 1 == len(_SEARCH_LEVELS):
                packed = ', '.join([*(f'JSON({level})' for level in previous), packed])
                return f"(WITH {', '.join(levels)} SELECT JSON_GROUP_ARRAY(JSON_ARRAY({packed})) FROM {parent})", params
            child = _SEARCH_LEVELS[index + 1][0]
            extract = 'JSONB_EXTRACT' if binary else 'JSON_EXTRACT'
            fields = ', '.join([*previous, f'{packed} AS level_{index}', f"{extract}(payload, '$.{child}') AS children"])
            levels.append(f'part_{index} AS MATERIALIZED (SELECT {fields} FROM {parent})')
            parent = f'part_{index} LEFT JOIN JSON_EACH(part_{index}.children) AS part'


def _search_instances(report):
    instances = []
    # JSON_ARRAYAGG 在 MySQL 不保证顺序；分页和证据链接都按冻结序号恢复。
    for row in sorted(report.search_rows or (), key=lambda levels: tuple(level[0] or 0 for level in levels)):
        collection = instances
        for index, ((_, fields), (position, *values)) in enumerate(zip(_SEARCH_LEVELS, row)):
            if position is None:
                break
            child = _SEARCH_LEVELS[index + 1][0] if index + 1 < len(_SEARCH_LEVELS) else None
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
    return instances


class _PageRows(Func):
    """在一次查询中按页读取展示字段，排除原始证据与重复的字段明细。"""

    output_field = JSONField()

    def __init__(self, positions):
        self.paths = [f'$.instances[{i}].units[{u}].spells[{s}].records[{r}]' for i, u, s, r in positions]
        super().__init__('document')

    def as_mysql(self, compiler, connection, **extra_context):
        document, params = compiler.compile(self.source_expressions[0])
        extract = f'JSON_EXTRACT({document}, %s)'
        row = (f"JSON_SET(JSON_REMOVE({extract}, '$.evidence', '$.fields'), '$.effect_index', "
               f'COALESCE({extract}, {extract}, {extract}))')
        return (f"JSON_ARRAY({', '.join([row] * len(self.paths))})",
                tuple(value for path in self.paths for suffix in ('', '.evidence.after.EffectIndex',
                                                                   '.evidence.before.EffectIndex',
                                                                   '.evidence.client_baseline.EffectIndex')
                      for value in (*params, path + suffix)))

    def as_sqlite(self, compiler, connection, **extra_context):
        document, params = compiler.compile(self.source_expressions[0])
        # 多路径一次解析整列；附加第一个路径保证单条命中时也返回数组。
        paths = ', '.join(['%s'] * (len(self.paths) + 1))
        return ("(SELECT JSON_GROUP_ARRAY(JSON_SET(JSON_REMOVE(value, '$.evidence', '$.fields'), '$.effect_index', "
                "COALESCE(JSON_EXTRACT(value, '$.evidence.after.EffectIndex'), "
                "JSON_EXTRACT(value, '$.evidence.before.EffectIndex'), "
                "JSON_EXTRACT(value, '$.evidence.client_baseline.EffectIndex')))) "
                f"FROM (SELECT value FROM JSON_EACH(JSON_EXTRACT({document}, {paths})) WHERE key < %s ORDER BY key))",
                (*params, *self.paths, self.paths[0], len(self.paths)))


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
    return reports.only('branch', 'channel', 'title', 'published_at').annotate(**fields)


def _detail_summary(report):
    return {key: getattr(report, f'detail_{key}') for key in _SUMMARY_FIELDS}


def _selected_instance(choices, chosen):
    return next((index for index, instance in enumerate(choices) if str(instance['id']) == chosen), 0)


def _instance_page(branch, choices, instances, selected, query, params, reports=None):
    groups = list(_matching_instance_records(branch, instances.items(), query.casefold()))
    count = sum(len(rows) for _, _, _, _, rows in groups)
    page = Paginator(range(count), _INSTANCE_RECORDS_PER_PAGE).get_page(params.pop('page', [None])[-1])
    params_query = params.urlencode()
    if page.number > 1:
        params['page'] = page.number
    verify = params.get('verify') == '1'
    mode_params = params.copy()
    if verify:
        mode_params.pop('verify')
    else:
        mode_params['verify'] = '1'
    page_groups = list(_page_record_groups(groups, page))
    page_rows = {}
    if reports is not None and page_groups:
        positions = [(i, u, s, r) for i, u, s, _, rows in page_groups for r in rows]
        rows = get_object_or_404(reports.annotate(page_rows=_PageRows(positions)).values_list('page_rows', flat=True))
        page_rows = dict(zip(positions, rows, strict=True))
    sections, technical_count = _visible_instance_records(branch, instances, page_groups, page_rows, verify)
    return {
        'instances': sections, 'technical_count': technical_count, 'verify': verify,
        'mode_query': mode_params.urlencode(), 'selected_instance': choices[selected] if choices else None,
        'instance_choices': choices, 'selected': selected,
        'query': query, 'record_page': page, 'page_query': params_query, 'evidence_query': params.urlencode(),
    }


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


def _page_record_groups(groups, page):
    offset = (page.number - 1) * _INSTANCE_RECORDS_PER_PAGE
    remaining = len(page.object_list)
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
    effect_index = display.get('effect_index')
    if display['table'] == 'SpellEffect' and 'evidence' in display:
        evidence = display['evidence']
        for side in ('after', 'before', 'client_baseline'):
            effect_index = (evidence.get(side) or {}).get('EffectIndex')
            if effect_index is not None:
                break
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


def _visible_instance_records(branch, instances, groups, page_rows, verify):
    visible = {}
    technical_count = 0
    for i, u, s, spell, shown in groups:
        instance = instances[i]
        unit = instance['units'][u]
        root_name, root_original = frozen_root_names(branch, spell)
        records = []
        for r in shown:
            row = spell['records'][r]
            display = page_rows.get((i, u, s, r), row)
            name, source = frozen_record_names(branch, row)
            related_name = name if row['spell_id'] != spell['id'] and name != root_name and source != root_original else ''
            visible_names = (root_name, root_original, related_name, source if related_name else '')
            reader = _reader_record(display, visible_names)
            if not reader:
                technical_count += 1
                if not verify:
                    continue
            records.append({
                'id': row['id'], 'table': display['table'], 'build': row['build'], 'push': display.get('push'),
                'spell_id': row['spell_id'], 'spell_name': related_name,
                'difficulties': display['difficulties'], 'evidence_key': f'{i}.{u}.{s}.{r}',
                **(reader or {}),
            })
        if not records:
            continue
        if not verify:
            records.sort(key=lambda record: record['priority'])
            previous_name_difficulties = None
            for record in records:
                difficulties = record['difficulties']
                if record['name_only'] and difficulties == previous_name_difficulties:
                    record['difficulties'] = ()
                previous_name_difficulties = difficulties if record['name_only'] else None
        # 标题中已包含回退法术 ID 时，页面不再重复显示一遍。
        instance_view = visible.setdefault(i, {**instance, 'units': {}, 'kind_name': KINDS[instance['kind']]})
        unit_view = instance_view['units'].setdefault(u, {**unit, 'spells': []})
        unit_view['spells'].append({
            'id': spell['id'], 'name': root_name, 'show_id': spell['id'] and root_name != f'法术 #{spell["id"]}',
            'records': records,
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
    ))
    row = report.evidence_record
    if row is None:
        raise Http404
    return report, {
        'instance': report.evidence_instance, 'unit': report.evidence_unit,
        'spell': frozen_record_names(report.branch, row)[0] or '机制与关系',
        'spell_id': row['spell_id'], 'record': row,
        'raw': json.dumps(row['evidence'], ensure_ascii=False, indent=2),
    }

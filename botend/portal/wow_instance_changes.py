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
from botend.services.wow_instance_spell_names import catalogue, frozen_root_names, frozen_record_names


def _has_localized_spell(report, query):
    for instance in report.document['instances']:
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
        candidates = reports.filter(aliases, branch=branch).exclude(direct).only('pk', 'branch', 'document')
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
    reports = reports.only('title', 'published_at').order_by('-published_at', '-pk')
    page = Paginator(reports, 15).get_page(request.GET.get('instance_page'))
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
            report = get_object_or_404(reports.only('branch', 'channel', 'title', 'document'))
            document = report.document
            choices = document['instances']
            selected = _selected_instance(choices, params.get('instance'))
            context = _instance_page(report.branch, choices, dict(enumerate(choices)), selected, query, params)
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
    return reports.only('branch', 'channel', 'title').annotate(**fields)


def _detail_summary(report):
    return {key: getattr(report, f'detail_{key}') for key in _SUMMARY_FIELDS}


def _selected_instance(choices, chosen):
    return next((index for index, instance in enumerate(choices) if str(instance['id']) == chosen), 0)


def _instance_page(branch, choices, instances, selected, query, params):
    groups = list(_matching_instance_records(branch, instances.items(), query.casefold()))
    count = sum(len(rows) for _, _, _, _, rows in groups)
    page = Paginator(range(count), _INSTANCE_RECORDS_PER_PAGE).get_page(params.pop('page', [None])[-1])
    params_query = params.urlencode()
    if page.number > 1:
        params['page'] = page.number
    return {
        'instances': _visible_instance_records(branch, instances, groups, page),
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


def _visible_instance_records(branch, instances, groups, page):
    visible = {}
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
        instance = instances[i]
        unit = instance['units'][u]
        instance_view = visible.setdefault(i, {**instance, 'units': {}, 'kind_name': KINDS[instance['kind']]})
        unit_view = instance_view['units'].setdefault(u, {**unit, 'spells': []})
        records = []
        for r in shown:
            row = spell['records'][r]
            # 不把可能很大的冻结快照交给正文模板。
            records.append({
                'id': row['id'], 'table': row['table'], 'build': row['build'], 'push': row.get('push'),
                'proof': row['proof'], 'action': row['action'], 'spell_id': row['spell_id'],
                'spell_name': frozen_record_names(branch, row)[0],
                'difficulties': row['difficulties'], 'player_fields': row['player_fields'],
                'evidence_key': f'{i}.{u}.{s}.{r}',
            })
        unit_view['spells'].append({'id': spell['id'], 'name': frozen_root_names(branch, spell)[0],
                                    'records': records})
    for instance in visible.values():
        instance['units'] = list(instance['units'].values())
    return list(visible.values())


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

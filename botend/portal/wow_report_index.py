"""公开更新报告的统一时间线。"""
from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.db.models import F, Q, Value
from django.db.models.functions import Substr
from django.urls import reverse

from botend.models import WowHotfixReport, WowInstanceChangeReport, WowSkillDiffReport, WowTrinketChangeReport
from botend.services.wow_report_titles import (
    CLASS_REPORT_LABEL, CLASS_TITLE_SOURCE_LENGTH, PTR_BRANCHES, SERVERS, class_report_title,
    instance_report_labels, instance_report_title,
)
from .wow_instance_changes import _search_reports


KINDS = {
    'class': '职业', 'trinket': '饰品', 'instances': '全部副本', 'dungeon': '地下城', 'mplus': '大秘境', 'raid': '团队副本',
}
BRANCH_FILTERS = {'ptr': '全部 PTR', **SERVERS}


def instance_report_rows(queryset):
    # JSON 字段只在本页主键已确定后读取，不能参与列表排序。
    return queryset.order_by().annotate(
        coordinate=F('document__coordinate'), instance_count=F('document__instance_count'),
        skill_count=F('document__skill_count'),
    ).values('pk', 'branch', 'title', 'channel', 'published_at', 'has_dungeon', 'has_raid', 'has_mplus',
             'coordinate', 'instance_count', 'skill_count')


def _instance_search(reports, query):
    coordinates = ('from_build', 'to_build', 'from_push', 'to_push')
    terms = Q()
    if query.isdecimal():
        terms |= Q(search_text__contains=f' {query} ')
        if query.isascii() and len(query) < 19:
            for field in coordinates[2:]:
                terms |= Q(**{f'document__coordinate__{field}': int(query)})
        for field in coordinates[:2]:
            terms |= Q(**{f'document__coordinate__{field}__endswith': f'.{query}'})
        return reports.filter(terms)
    for field in coordinates:
        terms |= Q(**{f'document__coordinate__{field}__icontains': query})
    direct = Q(title__icontains=query) | terms
    return _search_reports(reports, query, extra=direct)


def _timeline(querysets):
    parts = [
        queryset.order_by().annotate(report_time=F(field), report_kind=Value(kind))
        .values_list('pk', 'report_time', 'report_kind')
        for kind, queryset, field in querysets
    ]
    return parts[0].union(*parts[1:], all=True).order_by('-report_time', '-pk', 'report_kind')


def _instance_row(row, query):
    coordinate = row['coordinate'] or {}
    if row['channel'] == 'hotfix':
        subtitle = f'{coordinate.get("to_build", "")} · 推送 {coordinate.get("from_push", "")} → {coordinate.get("to_push", "")}'
    else:
        subtitle = f'{coordinate.get("from_build", "")} → {coordinate.get("to_build", "")}'.strip(' →')
    url = reverse('portal_wow_instance_change', args=[row['pk']])
    if query:
        report_terms = (*coordinate.values(), row['title'])
        if not any(query.casefold() in str(value).casefold() for value in report_terms if value is not None):
            url += '?' + urlencode({'q': query})
    return {
        'title': instance_report_title(row['branch'], row['channel'], row['title']),
        'url': url,
        'labels': instance_report_labels(row), 'subtitle': subtitle,
        'count': row['instance_count'], 'skills': row['skill_count'],
    }


def report_index(request):
    params = request.GET
    branch = params.get('branch', '') or params.get('instance_branch', '')
    kind = params.get('kind', '') or params.get('instance_kind', '')
    if not kind and params.get('tab') != 'build' and (params.get('tab') == 'instances' or params.get('instances') == '1'
                                                     or any(key.startswith('instance_') for key in params)):
        kind = 'instances'
    kind = kind if kind in KINDS else ''
    branch = branch if branch in BRANCH_FILTERS else ''
    query = (params.get('q', '') or params.get('instance_q', '')).strip()[:120]
    builds = WowSkillDiffReport.objects.exclude(content_md='', content_html_path='')
    hotfixes = WowHotfixReport.objects.filter(collection_complete=True, class_spell_count__gt=0).exclude(
        class_content_html_path='')
    instances = WowInstanceChangeReport.objects.filter(status='published')
    trinkets = WowTrinketChangeReport.objects.all()
    if branch:
        selected = PTR_BRANCHES if branch == 'ptr' else (branch,)
        builds, hotfixes, instances, trinkets = (
            rows.filter(branch__in=selected) for rows in (builds, hotfixes, instances, trinkets)
        )
    if query:
        builds = builds.filter(Q(content_md__icontains=query) | Q(from_build__icontains=query) |
                               Q(to_build__icontains=query) | Q(display_from_build__icontains=query) |
                               Q(display_to_build__icontains=query))
        hotfix_terms = Q(summary_title__icontains=query) | Q(build_str__icontains=query) | Q(build_num=query)
        if query.isascii() and query.isdecimal() and len(query) < 19:
            hotfix_terms |= Q(from_push=int(query)) | Q(to_push=int(query))
        hotfixes = hotfixes.filter(hotfix_terms)
        if kind not in ('class', 'trinket'):
            instances = _instance_search(instances, query)
        trinkets = trinkets.filter(Q(title__icontains=query) | Q(search_text__icontains=query) |
                                  Q(from_build__icontains=query) | Q(to_build__icontains=query))
    sources = []
    if kind in ('', 'class'):
        sources.extend((('build', builds, 'created_at'), ('hotfix', hotfixes, 'created_at')))
    if kind in ('', 'trinket'):
        sources.append(('trinket', trinkets, 'published_at'))
    if kind not in ('class', 'trinket'):
        if kind in ('dungeon', 'mplus', 'raid'):
            instances = instances.filter(**{f'has_{kind}': True})
        sources.append(('instance', instances, 'published_at'))
    page = Paginator(_timeline(sources), 15).get_page(params.get('page') or params.get('instance_page'))
    positions = list(page)
    ids = {key: [pk for pk, _, kind in positions if kind == key] for key, *_ in sources}
    data = {}
    for row in trinkets.filter(pk__in=ids.get('trinket', ())).defer('document', 'search_text'):
        data['trinket', row.pk] = {
            'title': f'{SERVERS[row.branch]} · {row.title}',
            'subtitle': f'{row.from_build} → {row.to_build} · {row.item_level} 装等',
            'url': reverse('portal_wow_trinket_change', args=[row.pk]),
            'labels': [('trinket', '饰品')],
        }
    for row in builds.filter(pk__in=ids.get('build', ())).order_by().annotate(
        md_head=Substr('content_md', 1, CLASS_TITLE_SOURCE_LENGTH),
    ).values('pk', 'branch', 'from_build', 'to_build', 'display_from_build', 'display_to_build', 'md_head'):
        from_build = row['display_from_build'] or row['from_build']
        to_build = row['display_to_build'] or row['to_build']
        data['build', row['pk']] = {
            'title': class_report_title(row['branch'], row['md_head']),
            'subtitle': f'{from_build} → {to_build}',
            'url': reverse('portal_wow_skill_diff_report', args=[row['pk']]),
            'labels': [CLASS_REPORT_LABEL],
        }
    for row in hotfixes.filter(pk__in=ids.get('hotfix', ())).order_by().values(
        'pk', 'branch', 'summary_title', 'build_str', 'build_num', 'from_push', 'to_push',
    ):
        data['hotfix', row['pk']] = {
            'title': class_report_title(row['branch'], row['summary_title'], hotfix=True),
            'subtitle': f'{row["build_str"] or row["build_num"]} · 推送 {row["from_push"]} → {row["to_push"]}',
            'url': reverse('portal_wow_hotfix_class_report', args=[row['pk']]),
            'labels': [CLASS_REPORT_LABEL],
        }
    for row in instance_report_rows(instances.filter(pk__in=ids.get('instance', ()))):
        data['instance', row['pk']] = _instance_row(row, query)
    page.object_list = [{**data[key, pk], 'stamp': time} for pk, time, key in positions if (key, pk) in data]
    paging = params.copy()
    for key in ('page', 'instance_page', 'instances', 'instance_branch', 'instance_kind', 'instance_q'):
        paging.pop(key, None)
    for key, value in (('tab', 'all'), ('branch', branch), ('kind', kind), ('q', query)):
        paging[key] = value
    return {
        'report_page': page, 'report_query': paging.urlencode(), 'branch': branch, 'kind': kind, 'q': query,
        'report_branches': BRANCH_FILTERS, 'report_kinds': KINDS,
    }

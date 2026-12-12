"""副本更新的公开列表与阅读页。"""

import json

from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, render
from django.views import View

from botend.models import WowInstanceChangeReport
from botend.services.wow_instance_changes import BRANCHES, KINDS


def instance_reports(request):
    if request.GET.get('instances') != '1' and not any(key.startswith('instance_') for key in request.GET):
        return {}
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
            reports = reports.filter(search_text__icontains=query)
    reports = reports.only('title', 'published_at').order_by('-published_at', '-pk')
    page = Paginator(reports, 15).get_page(request.GET.get('instance_page'))
    params = request.GET.copy()
    params.pop('instance_page', None)
    return {
        'show_instance_reports': True, 'instance_page': page, 'instance_query_params': params.urlencode(),
        'instance_branches': BRANCHES, 'instance_kinds': kinds,
        'instance_branch': branch, 'instance_kind': kind, 'instance_q': query,
    }


class PortalWowInstanceChangeView(View):
    def get(self, request, report_id):
        report = get_object_or_404(WowInstanceChangeReport, pk=report_id, status='published')
        query = request.GET.get('q', '').strip()[:120].casefold()

        def matches(name, ident):
            if query.isdecimal():
                return query == str(ident)
            return not query or query in name.casefold()

        document = report.document
        instances = []
        for instance in document['instances']:
            units = []
            instance_match = matches(instance['name'], instance['id'])
            for unit in instance['units']:
                unit_match = instance_match or matches(unit['name'], unit['id'])
                spells = []
                for spell in unit['spells']:
                    spell_match = unit_match or matches(spell['name'], spell['id'])
                    records = [{**row, 'raw': json.dumps(row['evidence'], ensure_ascii=False, indent=2)}
                               for row in spell['records'] if spell_match or query == str(row['id'])
                               or matches(row['spell_name'], row['spell_id'])]
                    if records:
                        spells.append({**spell, 'records': records})
                if spells:
                    units.append({**unit, 'spells': spells})
            if units:
                instances.append({**instance, 'units': units, 'kind_name': KINDS[instance['kind']]})
        return render(request, 'portal/wow_instance_change.html', {
            'report': report, 'document': document, 'instances': instances, 'query': query,
            'branch_name': BRANCHES[report.branch],
        })

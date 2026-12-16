"""12.2 PTR 大秘境公开快照页面。"""

import re
from urllib.parse import urlencode

from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.dateparse import parse_datetime
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache

from botend.common.api import BaseJsonAPIView
from botend.constants.wow import CLASS_CN, CLASS_COLOR, CLASS_SPEC_MAP, SPEC_ICON, canonical_class_spec
from botend.services.content_image_display import display_image_url
from botend.services.ptr_mplus_dps_rankings import _scope_definitions, load_ptr_dps_rankings, ptr_spec_identity
from botend.services.ptr_mplus_selection import get_ptr_mplus_config


ROLE_LABELS = {'dps': '输出', 'tank': '坦克', 'healer': '治疗'}
EMPTY_RANKINGS = '12.2 PTR 大秘境榜单尚未生成，等待定时采集或首次同步。'


def snapshot_timestamp(value):
    try:
        return parse_datetime(value) if isinstance(value, str) and value else None
    except ValueError:
        return None


class PtrMplusDpsRankingsView(View):
    def get(self, request):
        config = get_ptr_mplus_config(persist=False)
        return render(request, 'portal/ptr_mplus_dps_rankings.html', {
            'config': config, 'decay_gain': round(1 / config.decay_factor, 4),
            'timers': [scope for scope in _scope_definitions(config) if scope['dungeon_id'] is not None],
        })


@method_decorator(never_cache, name='dispatch')
class PtrMplusDpsRankingsAPIView(BaseJsonAPIView):
    def get(self, request):
        payload = load_ptr_dps_rankings()
        if payload is None:
            return JsonResponse({'status': 'empty', 'message': EMPTY_RANKINGS, 'data': None})
        return JsonResponse({'status': 'ok', 'data': payload})


class PtrMplusSpecsView(View):
    def get(self, request):
        from botend.services.ptr_mplus_spec_stats import load_ptr_spec_index

        config = get_ptr_mplus_config(persist=False)
        index = load_ptr_spec_index() or {}
        sample_cap = index.get('sample_cap_per_spec', config.sample_cap_per_spec)
        saved = {(row['class_name'], row['spec_name']): row for row in index.get('specs', [])}
        classes = []
        for class_name, spec_names in CLASS_SPEC_MAP.items():
            specs = []
            for spec_name in spec_names:
                row = saved.get((class_name, spec_name), {})
                spec = ptr_spec_identity(class_name, spec_name)
                spec.update(average=row.get('average_' + spec['metric']), role_label=ROLE_LABELS[spec['role']], sample_size=row.get('sample_size', 0),
                            sample_cap=row.get('sample_cap', sample_cap),
                            avg_keystone_level=row.get('avg_keystone_level'),
                            name=spec['spec_name_cn'], icon=display_image_url(SPEC_ICON[class_name, spec_name]))
                specs.append(spec)
            classes.append({
                'key': class_name, 'name': CLASS_CN[class_name], 'color': CLASS_COLOR[class_name],
                'icon': display_image_url(f'https://render.worldofwarcraft.com/us/icons/56/classicon_{class_name.lower()}.jpg'),
                'specs': specs,
            })
        return render(request, 'portal/ptr_specs.html', {
            'classes': classes, 'covered': index.get('covered_specs', 0), 'total_fights': index.get('total_fights', 0),
            'total_specs': sum(map(len, CLASS_SPEC_MAP.values())), 'generated': snapshot_timestamp(index.get('generated_at')),
            'season_name': index.get('season_name', config.season_name),
            'sample_cap_per_spec': sample_cap,
        })


def _run_for_display(row):
    code, fight = row.get('report_code'), row.get('fight_id')
    url = ''
    if isinstance(code, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,50}', code) and type(fight) is int and fight > 0:
        url = f'https://www.warcraftlogs.com/reports/{code}#fight={fight}'
    return dict(row, wcl_url=url, started=snapshot_timestamp(row.get('fight_started_at')))


class PtrMplusSpecDetailView(View):
    def get(self, request, class_name, spec_name):
        if not all(re.fullmatch(r'[A-Za-z0-9_ -]+', value) for value in (class_name, spec_name)):
            raise Http404
        identity = canonical_class_spec(class_name, spec_name)
        if identity is None:
            raise Http404
        if identity != (class_name, spec_name):
            return redirect('portal_ptr_spec_detail', *identity)
        from botend.services.ptr_mplus_spec_stats import load_ptr_spec_summary

        spec = ptr_spec_identity(*identity)
        summary = load_ptr_spec_summary(*identity) or {}
        simulator_query = urlencode({'class': class_name, 'spec': spec_name, 'version': 'ptr'})
        return render(request, 'portal/ptr_spec_detail.html', {
            'metric_unit': spec['metric_unit'], 'spec': spec, 'role_label': ROLE_LABELS[spec['role']], 'summary': summary,
            'season_name': summary.get('season_name') or get_ptr_mplus_config(persist=False).season_name,
            'runs': [_run_for_display(row) for row in summary.get('selected_runs', [])],
            'simulator_url': f"{reverse('portal_talent_simulator')}?{simulator_query}",
        })

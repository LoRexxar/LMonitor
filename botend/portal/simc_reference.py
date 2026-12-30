"""只读展示已发布的 SimC 专精资料和模拟排行榜。"""

import hashlib
import json
import threading
import zlib
from collections import OrderedDict

from django.core.cache import cache
from django.db.models import Count, F, Max, Q
from django.shortcuts import render, get_object_or_404, redirect
from django.urls import reverse
from django.http import Http404, JsonResponse
from django.template.loader import render_to_string
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.vary import vary_on_cookie

from botend.portal.origin_guard import forbidden_origin_response, is_portal_browser_origin_allowed
from botend.services.simc_reference import reference_branch, reference_context, ReferenceTimings


_REFERENCE_CACHE_TTL = 300
_REFERENCE_VERSION_TTL = 15
_REFERENCE_QUERY_KEYS = ('branch', 'spec', 'profile', 'talent', 'apl', 'view', 'hero', 'apl_hero', 'targets', 'scenario')
_RANKING_QUERY_KEYS = ('branch', 'scenario', 'scope', 'spec', 'role', 'profile', 'talent', 'apl')
_INFLIGHT_GUARD = threading.Lock()
_INFLIGHT_LOCKS = OrderedDict()
_MAX_INFLIGHT_LOCKS = 512


def _reference_cache_enabled(request):
    host = (request.get_host() or '').strip().lower()
    if host == 'testserver' and request.META.get('HTTP_X_ENABLE_REFERENCE_CACHE') != '1':
        return False
    return True


def _inflight_lock(cache_key):
    with _INFLIGHT_GUARD:
        lock = _INFLIGHT_LOCKS.get(cache_key)
        if lock is None:
            lock = threading.Lock()
            _INFLIGHT_LOCKS[cache_key] = lock
            if len(_INFLIGHT_LOCKS) > _MAX_INFLIGHT_LOCKS:
                _INFLIGHT_LOCKS.popitem(last=False)
        else:
            _INFLIGHT_LOCKS.move_to_end(cache_key)
        return lock


def _reference_cache_version(use_ptr):
    version_key = f'simc_ref_ver:{"ptr" if use_ptr else "live"}'
    cached = cache.get(version_key)
    if cached is not None:
        return cached
    from botend.models import SimcReferencePublication, SimcReferenceRankingEntry
    pub = SimcReferencePublication.objects.filter(is_published=True, use_ptr=use_ptr).aggregate(
        c=Count('id'), u=Max('updated_at'),
    )
    rank = SimcReferenceRankingEntry.objects.filter(is_current=True, config__use_ptr=use_ptr).aggregate(
        c=Count('id'), u=Max('updated_at'),
    )
    token = f'{pub["c"]}:{pub["u"]}:{rank["c"]}:{rank["u"]}'
    cache.set(version_key, token, _REFERENCE_VERSION_TTL)
    return token


def _canonical_cache_digest(prefix, path, query, allowed_keys, version):
    parts = [prefix, path, version]
    for key in allowed_keys:
        vals = sorted(query.getlist(key)) if hasattr(query, 'getlist') else ([query[key]] if key in query else [])
        if vals:
            parts.append(f'{key}=' + ','.join(vals))
    raw = '|'.join(parts).encode('utf-8')
    return f'{prefix}:' + hashlib.sha256(raw).hexdigest()[:32]


def _pack_cache_payload(payload):
    return zlib.compress(json.dumps(payload, ensure_ascii=False).encode('utf-8'), 6)


def _unpack_cache_payload(raw):
    if isinstance(raw, (bytes, bytearray)):
        return json.loads(zlib.decompress(raw).decode('utf-8'))
    return raw


def _get_or_build_cached(cache_key, builder):
    raw = cache.get(cache_key)
    if raw is not None:
        return _unpack_cache_payload(raw), True
    lock = _inflight_lock(cache_key)
    with lock:
        raw = cache.get(cache_key)
        if raw is not None:
            return _unpack_cache_payload(raw), True
        payload = builder()
        cache.set(cache_key, _pack_cache_payload(payload), _REFERENCE_CACHE_TTL)
        return payload, False


@method_decorator(never_cache, name='dispatch')
@method_decorator(vary_on_cookie, name='dispatch')
class PortalSimcReferenceView(View):
    http_method_names = ['get', 'head', 'options']

    def get(self, request):
        if request.headers.get('X-Simc-Reference') == 'workspace' and not is_portal_browser_origin_allowed(request):
            return forbidden_origin_response()
        timings = ReferenceTimings(request.GET)
        error = None
        try:
            return self.render_reference(request, timings)
        except Exception as exc:
            error = exc
            raise
        finally:
            timings.finish(error)

    def _build_workspace_payload(self, request, timings):
        from botend.models import SimcTaskArtifact
        reports = SimcTaskArtifact.objects.filter(
            run__task_id=F('task_id'), run__status='completed', artifact_type='html_report',
        )
        context = reference_context(request.GET, timings=timings)
        results = context['simulation_results']
        reported_ids = set(reports.filter(
            Q(task__reference_simulation__selection__isnull=True) | Q(task__reference_simulation__selection__winner=True)
            | Q(task__reference_simulation__scheme_trial__published=True),
            task__reference_simulation__pk__in=[row['result_id'] for row in results],
        ).values_list('task__reference_simulation__pk', flat=True))
        for row in results:
            row['has_report'] = row['result_id'] in reported_ids
        if len(results) == 1 and results[0]['has_report']:
            context['report_id'] = results[0]['result_id']
        context.update(module_section='reference', module_reference_url=request.path + '?' + context['canonical_query'],
                       module_rankings_url=reverse('portal_simc_reference_rankings_entry'))
        if context['use_ptr']:
            context['module_rankings_url'] += '?branch=ptr'
        payload = {
            'html': render_to_string('portal/_simc_reference_workspace.html', context, request=request),
            'navigation': render_to_string('shared/simc_reference_navigation.html', context, request=request),
            'url': request.path + '?' + context['canonical_query'],
            'section': context['active_section'],
        }
        return payload, context

    def render_reference(self, request, timings):
        if 'report' in request.GET:
            from botend.services.simc_artifacts import preview_report
            raw = request.GET['report']
            if not raw.isascii() or not raw.isdigit() or len(raw) > 18:
                raise Http404
            _, artifact = _resolve_public_reference_report(int(raw), reference_branch(request.GET))
            return preview_report(artifact.pk)
        use_ptr = reference_branch(request.GET)
        is_workspace = request.headers.get('X-Simc-Reference') == 'workspace'
        if _reference_cache_enabled(request):
            version = _reference_cache_version(use_ptr)
            cache_key = _canonical_cache_digest('simc_ref_ws', request.path, request.GET, _REFERENCE_QUERY_KEYS, version)
            payload, _hit = _get_or_build_cached(cache_key, lambda: self._build_workspace_payload(request, timings)[0])
            if is_workspace:
                response = JsonResponse(payload)
            else:
                response = render(request, 'portal/simc_reference.html', {
                    'cached_navigation_html': payload['navigation'],
                    'cached_workspace_html': payload['html'],
                })
        else:
            payload, context = self._build_workspace_payload(request, timings)
            if is_workspace:
                response = JsonResponse(payload)
            else:
                response = render(request, 'portal/simc_reference.html', context)
        response.headers['Vary'] = 'X-Simc-Reference'
        timings.mark('render')
        response['X-Robots-Tag'] = 'noindex, nofollow'
        return response


@method_decorator(never_cache, name='dispatch')
@method_decorator(vary_on_cookie, name='dispatch')
class PortalSimcReferenceRankingsView(View):
    http_method_names = ['get', 'head', 'options']

    def get(self, request, config_id=None, signature=None, scope='overall'):
        import re
        from botend.models import SimcReferenceSimulationConfig, SimcReferenceSimulation
        from botend.services.simc_reference_rankings import (
            portal_ranking_page_context, portal_ranking_url, _read_queryset,
            apply_ranking_role, validate_ranking_role, ranking_role_url,
        )
        query = request.GET
        use_ptr = reference_branch(query)
        role = validate_ranking_role(query.get('role'))

        def positive(value):
            if value is None:
                return None
            if not re.fullmatch(r'[1-9][0-9]{0,18}', str(value)) or int(value) >= 2**63:
                raise Http404
            return int(value)

        if config_id is not None or 'config' in query:
            config = get_object_or_404(SimcReferenceSimulationConfig.objects.only('spec_key', 'settings_id'),
                                       pk=positive(config_id if config_id is not None else query['config']),
                                       use_ptr=use_ptr)
            scenario = highlight = None
            if signature is not None:
                if scope not in ('overall', 'spec') or not re.fullmatch('[0-9a-f]{64}', signature):
                    raise Http404
                entry = _read_queryset().filter(config_id=config.pk, result__signature=signature).values(
                    'scenario_id', 'profile_id', 'talent_id', 'apl_id').first()
                if entry:
                    scenario = entry['scenario_id']
                    highlight = {key: entry[key+'_id'] for key in ('profile', 'talent', 'apl')}
                else:
                    scenario = SimcReferenceSimulation.objects.filter(
                        config_id=config.pk, signature=signature, scenario__is_enabled=True,
                        scenario__settings_id=config.settings_id, scenario__settings__is_enabled=True,
                    ).values_list('scenario_id', flat=True).first()
            response = redirect(ranking_role_url(portal_ranking_url(
                use_ptr, scenario, config.spec_key, scope, highlight), role))
            response['X-Robots-Tag'] = 'noindex, nofollow'
            return response
        ids = {key: positive(query.get(key)) for key in ('profile', 'talent', 'apl')}

        def _build_ranking_payload():
            board = portal_ranking_page_context(
                use_ptr, positive(query.get('scenario')),
                scope=query.get('scope', 'overall'), spec_key=query.get('spec'),
                highlight=ids if all(ids.values()) else None,
            )
            apply_ranking_role(board, role, request.get_full_path())
            return {
                'scope_label': board.get('scope_label', ''),
                'panel_html': render_to_string('shared/simc_reference_ranking_panel.html', board, request=request),
            }, board

        if _reference_cache_enabled(request):
            version = _reference_cache_version(use_ptr)
            cache_key = _canonical_cache_digest('simc_ref_rank', request.path, query, _RANKING_QUERY_KEYS, version)
            payload, _hit = _get_or_build_cached(cache_key, lambda: _build_ranking_payload()[0])
            response = render(request, 'portal/simc_reference_rankings.html', {
                'scope_label': payload['scope_label'],
                'cached_ranking_panel_html': payload['panel_html'],
            })
        else:
            _, board = _build_ranking_payload()
            response = render(request, 'portal/simc_reference_rankings.html', board)
        response['X-Robots-Tag'] = 'noindex, nofollow'
        return response


def _report_entry(result_id, use_ptr, reports):
    from botend.services.simc_scheme_publication import archive
    previous = archive(result_id, use_ptr)
    if previous:
        return previous
    if use_ptr and not reports.filter(result_id=result_id).exists():
        from botend.services.simc_release_71601 import archived_reports
        from botend.services.simc_5ed import archived
        previous = archived(result_id)
        if previous:
            return previous
        reports = archived_reports(result_id)
    return get_object_or_404(
        reports.select_related(None).select_related(
            'config', 'result__task__talent_version', 'result__config', 'result__profile',
            'result__talent', 'result__apl', 'result__scenario').only(
                'profile_id', 'talent_id', 'apl_id', 'config__spec_key', 'config__use_ptr',
                'result__config__spec_key', 'result__config__use_ptr', 'result__snapshot', 'result__dps',
                'result__task__talent_version__payload', 'result__task__talent_string_id',
                'result__talent__system_key', 'result__profile__name', 'result__apl__name',
                'result__talent__name', 'result__talent__talent', 'result__talent__hero_talent_names',
                'result__scenario__name', 'result__scenario__simulation_params'),
        Q(result__selection__isnull=True) | Q(result__selection__winner=True),
        result_id=result_id, config__use_ptr=use_ptr, result__config_id=F('config_id'),
        result__talent_id=F('talent_id'), result__profile_id=F('profile_id'), result__apl_id=F('apl_id'),
    )


def _resolve_public_reference_report(result_id, use_ptr):
    from botend.models import SimcTaskArtifact
    from botend.services.simc_reference_rankings import _read_queryset

    if result_id > 2**63 - 1:
        raise Http404
    entry = _report_entry(result_id, use_ptr, _read_queryset())
    artifact = SimcTaskArtifact.objects.select_related('run').filter(
        task_id=entry.result.task_id, run__task_id=F('task_id'), run__status='completed',
        artifact_type='html_report').order_by('-created_at', '-pk').first()
    if not artifact:
        raise Http404
    return entry, artifact


@method_decorator(never_cache, name='dispatch')
@method_decorator(vary_on_cookie, name='dispatch')
class PortalSimcReferenceReportView(View):
    http_method_names = ['get', 'head', 'options']
    data_only = False

    def get(self, request, result_id):
        from urllib.parse import urlencode
        from botend.services.simc_result_analysis import reference_report_context, reference_report_data

        ptr = reference_branch(request.GET)
        entry, artifact = _resolve_public_reference_report(result_id, ptr)
        url = reverse('portal_simc_reference')
        params = dict(spec=entry.config.spec_key, profile=entry.profile_id, talent=entry.talent_id, apl=entry.apl_id)
        if ptr:
            params['branch'] = 'ptr'
        context = reference_report_context(
            entry.result, f'{url}?report={result_id}' + ('&branch=ptr' if ptr else ''),
            reverse('portal_simc_reference_report_data', args=[result_id]) + ('?branch=ptr' if ptr else ''))
        context['back_url'] = url + '?' + urlencode(params)
        response = (reference_report_data(entry.result, artifact, context) if self.data_only else
                    render(request, 'portal/simc_reference_report.html', context))
        response['X-Robots-Tag'] = 'noindex, nofollow'
        return response


class PortalSimcReferenceReportDataView(PortalSimcReferenceReportView):
    data_only = True

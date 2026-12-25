"""只读展示已发布的 SimC 专精资料和模拟排行榜。"""

from django.db.models import F, Q
from django.shortcuts import render, get_object_or_404, redirect
from django.urls import reverse
from django.http import Http404, JsonResponse
from django.template.loader import render_to_string
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.vary import vary_on_cookie

from botend.services.simc_reference import reference_branch, reference_context, ReferenceTimings


@method_decorator(never_cache, name='dispatch')
@method_decorator(vary_on_cookie, name='dispatch')
class PortalSimcReferenceView(View):
    http_method_names = ['get', 'head', 'options']

    def get(self, request):
        timings = ReferenceTimings(request.GET)
        error = None
        try:
            return self.render_reference(request, timings)
        except Exception as exc:
            error = exc
            raise
        finally:
            timings.finish(error)

    def render_reference(self, request, timings):
        from botend.models import SimcTaskArtifact
        from botend.services.simc_reference_rankings import _read_queryset
        reports = SimcTaskArtifact.objects.filter(
            run__task_id=F('task_id'), run__status='completed', artifact_type='html_report',
        )
        if 'report' in request.GET:
            from botend.services.simc_artifacts import preview_report
            raw = request.GET['report']
            if not raw.isascii() or not raw.isdigit() or len(raw) > 18:
                raise Http404
            _, artifact = _resolve_public_reference_report(int(raw), reference_branch(request.GET))
            return preview_report(artifact.pk)
        context = reference_context(request.GET, timings=timings)
        results = context['simulation_results']
        reported_ids = set(reports.filter(
            Q(task__reference_simulation__selection__isnull=True) | Q(task__reference_simulation__selection__winner=True),
            task__reference_simulation__pk__in=[row['result_id'] for row in results],
        ).values_list('task__reference_simulation__pk', flat=True))
        for row in results:
            row['has_report'] = row['result_id'] in reported_ids
        if len(results) == 1 and results[0]['has_report']:
            context['report_id'] = results[0]['result_id']
        context.update(module_section='reference', module_reference_url=request.path + '?' + context['canonical_query'],
                       module_rankings_url=reverse('portal_simc_reference_rankings', args=[results[0]['config_id'], results[0]['signature'], 'overall'])
                       if results else reverse('portal_simc_reference_rankings_entry'))
        if context['use_ptr']:
            context['module_rankings_url'] += '?branch=ptr'
        if request.headers.get('X-Simc-Reference') == 'workspace':
            response = JsonResponse({
                'html': render_to_string('portal/_simc_reference_workspace.html', context, request=request),
                'navigation': render_to_string('shared/simc_reference_navigation.html', context, request=request),
                'url': request.path + '?' + context['canonical_query'],
                'section': context['active_section'],
            })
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
        from botend.models import SimcReferenceSimulationConfig
        from botend.services.simc_reference_rankings import (
            ranking_page_context, ranking_entry, apply_ranking_role, validate_ranking_role, ranking_role_url,
        )
        use_ptr = reference_branch(request.GET)
        suffix = '?branch=ptr' if use_ptr else ''
        role = validate_ranking_role(request.GET.get('role'))
        if config_id is None:
            entry = ranking_entry(request.GET.get('config'), use_ptr=use_ptr, role=role)
            if entry:
                return redirect(ranking_role_url(reverse('portal_simc_reference_rankings', args=entry) + suffix, role))
            board = {'use_ptr': use_ptr, 'empty_ranking': True, 'scope_label': '全职业', 'module_section': 'rankings',
                     'module_reference_url': reverse('portal_simc_reference') + suffix,
                     'module_rankings_url': reverse('portal_simc_reference_rankings_entry') + suffix}
        else:
            config = get_object_or_404(SimcReferenceSimulationConfig.objects.select_related('settings__template').only(
                'id', 'spec_key', 'use_ptr', 'settings_id', 'settings__id', 'settings__use_ptr', 'settings__backend_id',
                'settings__template_id', 'settings__is_enabled', 'settings__template__id',
                'settings__template__content',
            ), pk=config_id, use_ptr=use_ptr)
            board = ranking_page_context(config, signature, scope)
            if board is None:
                raise Http404('当前配置已更新或不再公开，请刷新页面查看排名')
        apply_ranking_role(board, role, request.get_full_path())
        response = render(request, 'portal/simc_reference_rankings.html', board)
        response['X-Robots-Tag'] = 'noindex, nofollow'
        return response


def _resolve_public_reference_report(result_id, use_ptr):
    from botend.models import SimcTaskArtifact
    from botend.services.simc_reference_rankings import _read_queryset

    if result_id > 2**63 - 1:
        raise Http404
    entry = get_object_or_404(
        _read_queryset().select_related(None).select_related(
            'config', 'result__task__talent_version', 'result__config', 'result__profile',
            'result__talent', 'result__apl', 'result__scenario').only(
                'profile_id', 'talent_id', 'apl_id', 'config__spec_key', 'config__use_ptr',
                'result__config__spec_key', 'result__config__use_ptr', 'result__snapshot', 'result__dps',
                'result__task__talent_version__payload', 'result__profile__name', 'result__apl__name',
                'result__talent__name', 'result__talent__talent', 'result__talent__hero_talent_names',
                'result__scenario__name', 'result__scenario__simulation_params'),
        Q(result__selection__isnull=True) | Q(result__selection__winner=True),
        result_id=result_id, config__use_ptr=use_ptr, result__config_id=F('config_id'),
        result__talent_id=F('talent_id'), result__profile_id=F('profile_id'), result__apl_id=F('apl_id'),
    )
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

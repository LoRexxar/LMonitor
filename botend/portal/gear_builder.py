"""Portal 职业配装器页面与只读 API。"""

from __future__ import annotations

import json
from uuid import UUID

from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie

from botend.services.gear_builder import (
    GearBuilderError,
    quick_source_filters,
    bootstrap_payload,
    catalog_context,
    catalog_items,
    catalog_snapshot_items,
    enhancement_items,
    enhancement_snapshot_payload,
    hydrate_shared_state,
    share_payload_arguments,
    import_simc_profile,
    resolve_crafted_variant,
    canonical_equipment_slot,
)
from botend.services.gear_builder_storage import (
    GearBuilderStorageError,
    create_short_link,
    delete_user_loadout,
    get_user_loadout,
    list_user_loadouts,
    resolve_short_link,
    save_user_loadout,
)
from botend.services.gear_builder_owned import (
    clear_owned_items,
    delete_owned_item,
    list_owned_items,
    save_owned_item,
    save_owned_items,
)
from botend.services.gear_assistant import assistant_bootstrap
from botend.services.gear_assistant_jobs import ActiveGearJob, enqueue, latest_job
from botend.services.gear_catalog_projection import compact_catalog_content, compact_equipment_payload
from botend.services.gear_builder_branch import builder_scope, builder_branch, builder_season


def _json_body(request):
    try:
        body = json.loads(request.body.decode('utf-8') or '{}')
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise GearBuilderError('请求内容不是有效 JSON')
    if not isinstance(body, dict):
        raise GearBuilderError('请求内容必须是 JSON 对象')
    return body


def _error_response(exc, status=400):
    return JsonResponse({'success': False, 'error': str(exc)}, status=status)


@method_decorator(ensure_csrf_cookie, name='dispatch')
class PortalGearBuilderView(View):
    def get(self, request, share_token='', ptr=False):
        if ptr:
            query = request.GET.copy()
            query['branch'] = 'ptr'
            return redirect(f"{reverse('portal_gear_builder')}?{query.urlencode()}")
        return render(request, 'portal/gear_builder.html', {
            'initial_share_token': str(share_token or ''),
            'gear_branch': 'ptr' if request.GET.get('branch') == 'ptr' else 'retail',
        })


@method_decorator(ensure_csrf_cookie, name='dispatch')
class PortalGearAssistantView(LoginRequiredMixin, View):
    login_url = '/auth/login/'

    def get(self, request):
        return render(request, 'portal/gear_assistant.html')


class GearBuilderAPIView(View):
    def dispatch(self, request, *args, **kwargs):
        branch = request.GET.get('branch', 'retail')
        if branch not in ('retail', 'ptr'):
            return _error_response('未知配装器分支')
        with builder_scope(branch):
            return super().dispatch(request, *args, **kwargs)


def _ptr_snapshot(request, *, kind):
    from botend.services.gear_catalog_snapshot import coordinate

    coords = coordinate(request.GET.get('class') or 'Warrior', request.GET.get('spec') or 'Fury',
                        request.GET.get('slot') or 'head', kind)
    arguments = {key: value for key, value in coords.items() if key != 'kind'}
    season = builder_season()
    catalog = catalog_context(season)
    from botend.services import ptr_fabled
    from botend.services.ptr_keystone import picker_state
    state = picker_state(season)
    fabled_state = ptr_fabled.picker_state(season)
    fabled_ready = fabled_state == ptr_fabled.REVIEWED_SHA256
    if kind == 'equipment':
        data = compact_catalog_content({
            'items': catalog_snapshot_items(**arguments, season=season),
            'source_groups': {key: sorted(values) for key, values in quick_source_filters().items()
                              if key != 'fabled' or fabled_ready},
        })
    elif request.GET.get('snapshot') == '1':
        data = enhancement_snapshot_payload(**arguments, season=season)
    else:
        data = enhancement_items(**arguments, equipment_variant_id=request.GET.get('variant_id'))
    if kind == 'equipment' and request.GET.get('text_format') == '1' and (
        state not in ('defaults', 'pending') or fabled_ready
    ):
        from botend.services.variant_text import catalog_text
        data = catalog_text(data)
    generation = f"{catalog['batch_key'] or 'ptr-not-synced'}:{state}"
    if fabled_ready:
        generation = f'{generation}:{fabled_state}'
    response = JsonResponse({'success': True, **data, 'catalog': catalog,
                         'snapshot': {'state': 'ready', 'coordinate': coords,
                                      'generation': generation}})
    response['Cache-Control'] = 'no-store'
    return response


class PortalGearBuilderBootstrapAPIView(GearBuilderAPIView):
    def get(self, request):
        return JsonResponse({'success': True, **bootstrap_payload()})


class PortalGearBuilderCatalogAPIView(GearBuilderAPIView):
    def get(self, request):
        try:
            if request.GET.get('snapshot') == '1':
                if builder_branch() == 'ptr':
                    return _ptr_snapshot(request, kind='equipment')
                from botend.services.gear_catalog_snapshot import catalog_snapshot_response
                return catalog_snapshot_response(request)
            payload = catalog_items(
                class_name=request.GET.get('class') or 'Warrior',
                spec_name=request.GET.get('spec') or 'Fury',
                slot=request.GET.get('slot') or 'head',
                source_type=request.GET.get('source') or 'all',
                excluded_sources=request.GET.getlist('exclude_sources'),
                excluded_stats=request.GET.getlist('exclude_stats'),
                query=request.GET.get('q') or '',
                page=request.GET.get('page') or 1,
                page_size=request.GET.get('page_size') or 60,
            )
        except GearBuilderError as exc:
            return _error_response(exc)
        return JsonResponse({'success': True, **payload})


class PortalGearBuilderEnhancementsAPIView(GearBuilderAPIView):
    def get(self, request):
        try:
            if builder_branch() == 'ptr':
                return _ptr_snapshot(request, kind='enhancements')
            from botend.services.gear_catalog_snapshot import catalog_snapshot_response
            return catalog_snapshot_response(request, kind='enhancements')
        except GearBuilderError as exc:
            return _error_response(exc)


class PortalGearBuilderCraftedResolveAPIView(GearBuilderAPIView):
    def post(self, request):
        try:
            body = _json_body(request)
            payload = resolve_crafted_variant(
                variant_id=body.get('variant_id'),
                selected_stats=body.get('selected_stats') or [],
                embellishment_variant_id=body.get('embellishment_variant_id') or None,
                class_name=body.get('class_name') or 'Warrior',
                spec_name=body.get('spec_name') or 'Fury',
            )
        except GearBuilderError as exc:
            return _error_response(exc)
        return JsonResponse({'success': True, **payload})


class PortalGearBuilderShareResolveAPIView(GearBuilderAPIView):
    def post(self, request):
        try:
            from botend.services.gear_builder_storage import MAX_DECODED_STATE_LENGTH
            if len(request.body) > MAX_DECODED_STATE_LENGTH:
                raise GearBuilderError('配装请求内容过大')
            body = _json_body(request)
            arguments = share_payload_arguments(body)
            payload = hydrate_shared_state(
                **arguments,
                current=body.get('current', True) is True,
                strict=body.get('strict', False),
            )
        except GearBuilderError as exc:
            return JsonResponse({'success': False, 'error': str(exc),
                                 'issues': getattr(exc, 'issues', [])}, status=400)
        snapshot_slots = {canonical_equipment_slot(row[0]) for row in arguments['entries'] if len(row) == 9}
        return JsonResponse({'success': True, **compact_equipment_payload(payload, snapshot_slots=snapshot_slots)})


class PortalGearBuilderSimcImportAPIView(GearBuilderAPIView):
    def post(self, request):
        try:
            body = _json_body(request)
            payload = import_simc_profile(body.get('profile') or '')
        except GearBuilderError as exc:
            return _error_response(exc)
        except Exception:
            return _error_response('SimC Profile 解析失败，请确认内容来自当前版本 SimulationCraft。')
        return JsonResponse({'success': True, **payload})


class PortalGearBuilderOnlineLoadoutAPIView(GearBuilderAPIView):
    def _unauthorized(self):
        return _error_response('请登录后使用线上配装', status=401)

    def get(self, request, loadout_id=None):
        if not request.user.is_authenticated:
            return self._unauthorized()
        try:
            if loadout_id is None:
                return JsonResponse({'success': True, 'loadouts': list_user_loadouts(request.user)})
            return JsonResponse({'success': True, 'loadout': get_user_loadout(request.user, loadout_id)})
        except GearBuilderStorageError as exc:
            return _error_response(exc, status=404)

    def post(self, request, loadout_id=None):
        if not request.user.is_authenticated:
            return self._unauthorized()
        try:
            body = _json_body(request)
            payload = save_user_loadout(
                request.user,
                name=body.get('name'),
                code=body.get('code'),
                loadout_id=loadout_id or body.get('id'),
            )
        except (GearBuilderError, GearBuilderStorageError) as exc:
            return _error_response(exc)
        return JsonResponse({'success': True, 'loadout': payload})

    def delete(self, request, loadout_id=None):
        if not request.user.is_authenticated:
            return self._unauthorized()
        try:
            if loadout_id is None:
                raise GearBuilderStorageError('缺少线上配装 ID')
            delete_user_loadout(request.user, loadout_id)
        except GearBuilderStorageError as exc:
            return _error_response(exc, status=404)
        return JsonResponse({'success': True})


class PortalGearBuilderShortLinkAPIView(GearBuilderAPIView):
    def post(self, request):
        if not request.user.is_authenticated:
            return _error_response('请登录后创建配装短链接', status=401)
        try:
            body = _json_body(request)
            row = create_short_link(request.user, body.get('code'))
        except (GearBuilderError, GearBuilderStorageError) as exc:
            return _error_response(exc)
        return JsonResponse({'success': True, 'token': row.token})


class PortalGearBuilderShortLinkDetailAPIView(GearBuilderAPIView):
    def get(self, request, share_token):
        try:
            payload = resolve_short_link(share_token)
        except GearBuilderStorageError as exc:
            return _error_response(exc, status=404)
        return JsonResponse({'success': True, **payload})


class PortalGearBuilderOwnedItemsAPIView(GearBuilderAPIView):
    def _unauthorized(self):
        return _error_response('请登录后管理备选装备', status=401)

    def get(self, request, owned_id=None):
        if not request.user.is_authenticated:
            return self._unauthorized()
        rows = list_owned_items(
            request.user,
            class_name=request.GET.get('class') or '',
            spec_name=request.GET.get('spec') or '',
            slot=request.GET.get('slot') or '',
        )
        if owned_id is not None:
            row = next((value for value in rows if value['id'] == owned_id), None)
            return JsonResponse({'success': True, 'item': row}) if row else _error_response('备选装备不存在', 404)
        return JsonResponse({'success': True, 'items': rows})

    def post(self, request, owned_id=None):
        if not request.user.is_authenticated:
            return self._unauthorized()
        try:
            body = _json_body(request)
            if isinstance(body.get('items'), list):
                rows = save_owned_items(request.user, body['items'])
                return JsonResponse({'success': True, 'items': rows, 'count': len(rows)})
            row, created = save_owned_item(request.user, body)
            return JsonResponse({'success': True, 'item': row, 'created': created})
        except GearBuilderError as exc:
            return _error_response(exc)

    def delete(self, request, owned_id=None):
        if not request.user.is_authenticated:
            return self._unauthorized()
        if owned_id is None:
            try:
                body = _json_body(request)
                if body.get('confirm_clear') is not True:
                    raise GearBuilderError('请明确确认清空备选装备')
                deleted_count = clear_owned_items(request.user)
            except GearBuilderError as exc:
                return _error_response(exc)
            return JsonResponse({'success': True, 'deleted_count': deleted_count})
        try:
            delete_owned_item(request.user, owned_id)
        except GearBuilderError as exc:
            return _error_response(exc, 404)
        return JsonResponse({'success': True})


class PortalGearAssistantBootstrapAPIView(View):
    def get(self, request):
        if not request.user.is_authenticated:
            return _error_response('请登录后使用辅助配装', status=401)
        try:
            payload = assistant_bootstrap(
                request.user,
                request.GET.get('class') or 'Warrior',
                request.GET.get('spec') or 'Fury',
            )
        except GearBuilderError as exc:
            return _error_response(exc)
        return JsonResponse({'success': True, **payload})


def _gear_job_response(job, *, status=200, include_result=False):
    data = {'id': str(job.request_id), 'state': job.state, 'class_name': job.class_name,
            'spec_name': job.spec_name, 'error': job.error}
    if include_result and job.state == 'done':
        data['result'] = job.result
    response = JsonResponse({'success': True, 'job': data}, status=status)
    response['Cache-Control'] = 'private, no-store'
    return response


@method_decorator(never_cache, name='dispatch')
class PortalGearAssistantOptimizeAPIView(View):
    def get(self, request):
        if not request.user.is_authenticated:
            return _error_response('请登录后使用辅助配装', status=401)
        job = latest_job(request.user)
        response = JsonResponse({'success': True, 'job': {'id': str(job.request_id), 'state': job.state} if job else None})
        response['Cache-Control'] = 'private, no-store'
        return response

    def post(self, request):
        if not request.user.is_authenticated:
            return _error_response('请登录后使用辅助配装', status=401)
        if len(request.body) > 512 * 1024:
            return _error_response('配装请求过大', status=413)
        try:
            payload = _json_body(request)
            try:
                request_id = UUID(str(payload.pop('request_id', '')))
                json.dumps(payload, allow_nan=False)
            except (TypeError, ValueError):
                raise GearBuilderError('配装请求标识或数值无效') from None
            job = enqueue(request.user, request_id, payload)
        except ActiveGearJob as exc:
            return _error_response(exc, status=409)
        except RecursionError:
            return _error_response('配装请求结构过深')
        except GearBuilderError as exc:
            return _error_response(exc)
        response = _gear_job_response(job, status=202)
        response['Location'] = reverse('portal_gear_assistant_job', kwargs={'request_id': job.request_id})
        return response


@method_decorator(never_cache, name='dispatch')
class PortalGearAssistantJobAPIView(View):
    def get(self, request, request_id):
        if not request.user.is_authenticated:
            return _error_response('请登录后使用辅助配装', status=401)
        job = latest_job(request.user, request_id=request_id)
        if not job:
            response = _error_response('配装任务不存在、已被替换或已过期', status=404)
            response['Cache-Control'] = 'private, no-store'
            return response
        return _gear_job_response(job, include_result=True)

"""公开配置模拟的独立后台，所有写入均使用受权限和 CSRF 保护的 POST。"""

from urllib.parse import urlencode

from django import forms
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Max, Q
from django.utils import timezone
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views import View

from botend.dashboard.permissions import DashboardPermissionRequiredMixin, effective_dashboard_permissions, permission_catalog
from botend.models import SimcBackendBinary, SimcContentTemplate, SimcReferenceSimulation, SimcReferenceSimulationConfig, SimcReferencePublication, SimcReferenceSimulationSettings, SimcReferenceSimulationScenario, SimcProfile, SimcTalentString, SimcApl, SimcTaskArtifact
from botend.services.simc_reference import ReferenceTimings, reference_catalog, reference_spec_catalog
from botend.models import SimulationRun
from botend.services.simc_reference_simulations import (
    ACTIVE, active_scenarios, enqueue_configs, initialize_configs, is_public_combination,
    normalized_snapshot, public_spec, scenario_for_snapshot, scenario_simulation_params,
    snapshot, validate_config, validate_settings,
)
from botend.services.simc_task_service import _compute_content_hash
from botend.services.simc_reference_management import scheme_resources, scheme_results, with_report
from botend.services.simc_reference_details import RESOURCE_LABELS, resource_is_shared, resource_preview
from botend.services.simc_reference_workflow import workflow_context, publication_sections, editor_url


def _positive_id(value):
    if not value or not value.isascii() or not value.isdecimal() or len(value) > 18 or int(value) <= 0:
        raise Http404('记录不存在')
    return int(value)


class SimcReferenceResourcePreviewView(DashboardPermissionRequiredMixin, View):
    dashboard_permission = 'frontend.simulations'
    http_method_names = ['get', 'head', 'options']

    def get(self, request, spec_key, kind, resource_id):
        with ReferenceTimings({'spec': spec_key}, surface='admin-preview') as timings:
            return self.render_preview(request, spec_key, kind, resource_id, timings)

    def render_preview(self, request, spec_key, kind, resource_id, timings):
        if kind not in RESOURCE_LABELS:
            raise Http404('资料类型不存在')
        config = get_object_or_404(SimcReferenceSimulationConfig,
                                  pk=_positive_id(request.GET.get('config')), spec_key=spec_key)
        ids = {key: None if request.GET.get(key) == '0' else _positive_id(request.GET.get(key))
               for key in RESOURCE_LABELS}
        if ids[kind] != resource_id:
            raise Http404('资料不属于该组合')
        combination = tuple(ids.values())
        is_public = is_public_combination(config, combination)
        if not is_public and not SimcReferenceSimulation.objects.filter(
            config=config, **{key + '_id': value for key, value in ids.items()},
        ).exists():
            raise Http404('配置组合不存在')
        model = {'profile': SimcProfile, 'talent': SimcTalentString, 'apl': SimcApl}[kind]
        resource = model.objects.filter(pk=resource_id).first()
        if not resource_is_shared(resource, kind, config):
            raise Http404('该共享资料已不可用')
        spec = reference_spec_catalog()[1].get(spec_key)
        if not spec:
            raise Http404('专精不存在')
        timings.mark('selection')
        if kind == 'apl' and resource.source == SimcApl.SOURCE_PTR_PREPARED:
            talent = SimcTalentString.objects.filter(pk=ids['talent']).first()
            if not resource_is_shared(talent, 'talent', config):
                raise Http404('天赋已不可用')
            resource.content = resource.content_for_talent(talent.talent)
            if is_public and config.use_ptr:
                from botend.services import simc_5ed, simc_warlock9
                from botend.services.simc_reference_rankings import _read_queryset
                entry = _read_queryset().filter(config=config, profile_id=ids['profile'], talent=talent,
                    apl=resource, result__selection__batch__in=(simc_5ed.REFERENCE, simc_5ed.REFERENCE8, simc_warlock9.KEY),
                    result__selection__winner=True).first()
                if entry:
                    resource.content = entry.result.task.apl_version.payload['content']
        response = JsonResponse(resource_preview(kind, resource, spec, config, is_public=is_public))
        timings.mark(kind)
        response['Cache-Control'] = 'private, no-store'
        response['X-Robots-Tag'] = 'noindex, nofollow'
        return response


class SimcReferenceRankingsView(DashboardPermissionRequiredMixin, View):
    dashboard_permission = 'frontend.simulations'
    http_method_names = ['get', 'head', 'options']

    def get(self, request, config_id=None, signature=None, scope='overall'):
        with ReferenceTimings({}, surface='admin-rankings') as timings:
            return self.render_rankings(request, config_id, signature, timings)

    def render_rankings(self, request, config_id, signature, timings):
        from botend.dashboard.dashboard import DashboardView
        from botend.services.simc_reference_rankings import (
            admin_ranking_page_context, apply_ranking_role, validate_ranking_role, ranking_role_url,
        )
        role = validate_ranking_role(request.GET.get('role'))
        settings_id = _positive_id(request.GET['settings']) if request.GET.get('settings') else None
        scene_id = _positive_id(request.GET['scenario']) if request.GET.get('scenario') else None
        # Historical per-result/spec URLs are aliases, never a ranking filter.
        legacy_id = config_id or (_positive_id(request.GET['config']) if request.GET.get('config') else None)
        if legacy_id is not None:
            config = get_object_or_404(SimcReferenceSimulationConfig.objects.only('id', 'settings_id', 'use_ptr'), pk=legacy_id)
            if 'branch' in request.GET and _management_ptr(request) != config.use_ptr:
                raise Http404('配置与游戏分支不一致')
            if signature is not None:
                if len(signature) != 64 or any(c not in '0123456789abcdef' for c in signature):
                    raise Http404('排行榜链接无效')
                old = SimcReferenceSimulation.objects.filter(config_id=config.pk, signature=signature).only('id', 'scenario_id', 'snapshot').order_by('-pk').first()
                if scene_id is None and old:
                    scene_id = old.scenario_id
                    if scene_id is None:
                        legacy_scene = scenario_for_snapshot(config, old.snapshot)
                        scene_id = legacy_scene.pk if legacy_scene else None
            from urllib.parse import urlencode
            params = {'settings': config.settings_id}
            if config.use_ptr:
                params['branch'] = 'ptr'
            if scene_id is not None:
                params['scenario'] = scene_id
            response = redirect(ranking_role_url(reverse('simc_reference_rankings_entry') + '?' + urlencode(params), role))
            response['Cache-Control'] = 'private, no-store'
            response['X-Robots-Tag'] = 'noindex, nofollow'
            return response
        use_ptr = _management_ptr(request) if 'branch' in request.GET or not settings_id else None
        board = admin_ranking_page_context(settings_id, scene_id, use_ptr=use_ptr)
        timings.mark('ranking')
        if board is None:
            raise Http404('模拟配置或场景不存在、已停用，或场景不属于该配置')
        apply_ranking_role(board, role, request.get_full_path())
        dashboard = DashboardView()
        dashboard.setup(request)
        context = dashboard.get_context_data(title='后台', page_name='frontend-rankings', include_stats=False)
        context.update(board)
        context.update(dashboard_permissions=sorted(effective_dashboard_permissions(request.user)),
                       dashboard_permission_catalog=permission_catalog(), dashboard_default_section='frontend-rankings')
        response = render(request, 'dashboard/simc_reference_rankings.html', context)
        timings.mark('render')
        response['Cache-Control'] = 'private, no-store'
        response['X-Robots-Tag'] = 'noindex, nofollow'
        return response


class ConfigForm(forms.ModelForm):
    class Meta:
        model = SimcReferenceSimulationSettings
        fields = ['backend', 'template', 'is_enabled']
        labels = {'backend': '模拟后端', 'template': '输入模板', 'is_enabled': '启用模拟结果维护与展示'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['backend'].queryset = SimcBackendBinary.objects.filter(is_active=True)
        self.fields['template'].queryset = SimcContentTemplate.objects.filter(
            is_active=True, is_selectable=True, owner_user_id__isnull=True, spec__in=('default', 'all', '*'))

    def clean(self):
        data = super().clean()
        for field in self.Meta.fields:
            if field in data:
                setattr(self.instance, field, data[field])
        if data.get('is_enabled') and not self.errors:
            try:
                validate_settings(self.instance)
            except ValueError as exc:
                raise forms.ValidationError(str(exc))
        return data


class ScenarioDurationField(forms.FloatField):
    """Keep integer inputs integer and fractional seconds intact in frozen hashes."""
    def to_python(self, value):
        parsed = super().to_python(value)
        if parsed is None:
            return None
        return int(parsed) if parsed.is_integer() else parsed


class ScenarioForm(forms.ModelForm):
    default_bloodlust = forms.BooleanField(label='默认嗜血术', required=False)
    desired_targets = forms.IntegerField(label='目标数')
    max_time = ScenarioDurationField(label='时长（秒）', widget=forms.NumberInput(attrs={'step': 'any'}))
    iterations = forms.IntegerField(label='迭代次数')

    class Meta:
        model = SimcReferenceSimulationScenario
        fields = ['name', 'is_enabled']
        labels = {'name': '场景名称', 'is_enabled': '启用'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        params = self.instance.simulation_params or {}
        self.fields['default_bloodlust'].initial = 'bloodlust' in (params.get('raid_buffs') or [])
        for field, default in [('desired_targets', 1), ('max_time', 300), ('iterations', 10000)]:
            self.fields[field].initial = params.get(field, default)

    def clean(self):
        data = super().clean()
        if not self.errors:
            from botend.services.simc_composer import SIMC_RAID_BUFF_VALUES
            params = dict(self.instance.simulation_params or {})
            params.update({key: data[key] for key in ('desired_targets', 'max_time', 'iterations')})
            buffs = set(params.get('raid_buffs') or [])
            if data['default_bloodlust']:
                buffs.add('bloodlust')
            else:
                buffs.discard('bloodlust')
            params['raid_buffs'] = [buff for buff in SIMC_RAID_BUFF_VALUES if buff in buffs]
            if self.instance.settings.use_ptr:
                from botend.services.simc_reference_simulations import ptr_combat_params
                params = ptr_combat_params(params)
            self.instance.simulation_params = params
            try:
                scenario_simulation_params(self.instance)
            except ValueError as exc:
                raise forms.ValidationError(str(exc))
        return data


class ScenarioFormSet(forms.BaseInlineFormSet):
    def _construct_form(self, i, **kwargs):
        form = super()._construct_form(i, **kwargs)
        # 新增行在 clean 前也需要分支身份，父设置可能尚未入库。
        form.instance.settings = self.instance
        return form

    def clean(self):
        super().clean()
        if any(self.errors):
            return
        expected = set(self.get_queryset().values_list('pk', flat=True))
        if self.initial_form_count() != len(expected):
            raise forms.ValidationError('场景表单数量与现有清单不符，请刷新后重试。')
        for index, form in enumerate(self.forms):
            submitted_id = form.cleaned_data.get('id')
            if index < len(expected):
                if not submitted_id or submitted_id.pk != form.instance.pk or form.instance.pk not in expected:
                    raise forms.ValidationError('已有场景的表单身份不匹配，请刷新后重试。')
            elif submitted_id or form.instance.pk:
                raise forms.ValidationError('新增场景不得携带已有记录的身份。')
        submitted = [form.cleaned_data.get('id').pk for form in self.forms if form.cleaned_data.get('id')]
        if len(submitted) != len(set(submitted)) or set(submitted) != expected:
            raise forms.ValidationError('场景清单已变化或记录不属于当前游戏分支，请刷新后重试；不得遗漏现有场景。')
        seen = set()
        for form in self.forms:
            if not form.cleaned_data or form.cleaned_data.get('DELETE'):
                continue
            params = scenario_simulation_params(form.instance)
            identity = _compute_content_hash(params)
            if identity in seen:
                raise forms.ValidationError('场景参数不能完全重复；相同目标数可以使用不同时间。')
            seen.add(identity)

    def delete_existing(self, obj, commit=True):
        # Stable scenario identities and historical evidence must never disappear.
        obj.is_enabled = False
        if commit:
            obj.save(update_fields=['is_enabled'])


ScenarioInlineFormSet = forms.inlineformset_factory(
    SimcReferenceSimulationSettings, SimcReferenceSimulationScenario,
    form=ScenarioForm, formset=ScenarioFormSet, extra=0, can_delete=True, max_num=100,
    validate_max=True, absolute_max=200)


class SimcReferenceSettingsView(DashboardPermissionRequiredMixin, View):
    """每个环境共享独立场景清单；仅保存配置，绝不派发任务。"""
    dashboard_permission = 'frontend.simulations'
    http_method_names = ['get', 'post', 'head', 'options']

    def branch(self, request):
        branch = request.POST.get('branch', 'retail') if request.method == 'POST' else request.GET.get('branch', 'retail')
        if branch == 'live':
            return 'retail'
        if branch not in ('retail', 'ptr'):
            raise Http404('游戏分支不存在')
        return branch

    def render_page(self, request, branch, form, scenarios, *, status=200):
        from botend.dashboard.dashboard import DashboardView
        dashboard = DashboardView()
        dashboard.setup(request)
        context = dashboard.get_context_data(title='后台', page_name='frontend-settings', include_stats=False)
        context.update(dashboard_permissions=sorted(effective_dashboard_permissions(request.user)),
                       dashboard_permission_catalog=permission_catalog(), dashboard_default_section='frontend-settings',
                       management_title='模拟配置', management_description='全部专精共享场景清单，正式服与 PTR 分开设置。',
                       branch=branch, settings_form=form, scenario_formset=scenarios)
        config_id = request.POST.get('config') or request.GET.get('config')
        config = get_object_or_404(SimcReferenceSimulationConfig, pk=_positive_id(config_id)) if config_id else None
        if config and config.use_ptr != (branch == 'ptr'):
            config = SimcReferenceSimulationConfig.objects.filter(spec_key=config.spec_key, use_ptr=branch == 'ptr').first()
        workflow = workflow_context(request, config, page='settings', branch=branch)
        context.update(workflow=workflow, return_config=config, admin_ranking=True, use_ptr=branch == 'ptr',
                       module_section='settings', module_reference_url=workflow['results_url'],
                       module_rankings_url=workflow['rankings_url'])
        response = render(request, 'dashboard/simc_reference_settings.html', context, status=status)
        response['Cache-Control'] = 'private, no-store'
        response['X-Robots-Tag'] = 'noindex, nofollow'
        return response

    def get(self, request):
        branch = self.branch(request)
        settings = SimcReferenceSimulationSettings.objects.filter(use_ptr=branch == 'ptr').first()
        settings = settings or SimcReferenceSimulationSettings(use_ptr=branch == 'ptr')
        return self.render_page(request, branch, ConfigForm(instance=settings),
                                ScenarioInlineFormSet(instance=settings, prefix='scenarios'))

    def post(self, request):
        branch = self.branch(request)
        if request.POST.get('action') != 'save':
            raise Http404('操作不存在')
        config_id = request.POST.get('config')
        if config_id:
            get_object_or_404(SimcReferenceSimulationConfig, pk=_positive_id(config_id))
        with transaction.atomic():
            settings = SimcReferenceSimulationSettings.objects.select_for_update().filter(use_ptr=branch == 'ptr').first()
            settings = settings or SimcReferenceSimulationSettings(use_ptr=branch == 'ptr')
            rows = SimcReferenceSimulationScenario.objects.select_for_update().filter(settings=settings).order_by('display_order', 'pk') if settings.pk else SimcReferenceSimulationScenario.objects.none()
            list(rows)
            form = ConfigForm(request.POST, instance=settings)
            scenarios = ScenarioInlineFormSet(request.POST, instance=settings, queryset=rows, prefix='scenarios')
            valid_form, valid_scenes = form.is_valid(), scenarios.is_valid()
            if valid_form and valid_scenes:
                form.save()
                scenarios.save()
                for order, scene_form in enumerate(scenarios.forms):
                    if scene_form.instance.pk and not scene_form.cleaned_data.get('DELETE'):
                        SimcReferenceSimulationScenario.objects.filter(pk=scene_form.instance.pk, settings=settings).update(display_order=order)
                config_id = request.POST.get('config')
                suffix = f'&config={_positive_id(config_id)}' if config_id else ''
                return redirect(reverse('simc_reference_settings') + f'?branch={branch}&saved=conditions{suffix}')
        return self.render_page(request, branch, form, scenarios, status=400)


def _management_ptr(request):
    branch = request.GET.get('branch')
    if branch not in (None, 'live', 'retail', 'ptr'):
        raise Http404('游戏分支不存在')
    config_id = request.POST.get('config') or request.GET.get('config')
    if config_id:
        config = get_object_or_404(SimcReferenceSimulationConfig.objects.only('use_ptr'), pk=_positive_id(config_id))
        if branch and config.use_ptr != (branch == 'ptr'):
            raise Http404('配置与游戏分支不一致')
        return config.use_ptr
    return branch == 'ptr'


class PublicationForm(forms.ModelForm):
    class Meta:
        model = SimcReferencePublication
        fields = ['is_published', 'profiles', 'talents', 'apls']
        labels = {'is_published': '启用该专精的前台展示', 'profiles': '装备配置', 'talents': '天赋方案', 'apls': '技能优先级（APL）'}
        widgets = {key: forms.CheckboxSelectMultiple for key in ('profiles', 'talents', 'apls')}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        candidates = reference_catalog(use_ptr=self.instance.use_ptr, public_only=False, project_talent_titles=False,
                                       include_talent_codes=False)[1].get(self.instance.spec_key, {})
        for kind, model in (('profiles', SimcProfile), ('talents', SimcTalentString), ('apls', SimcApl)):
            self.fields[kind].queryset = model.objects.filter(pk__in=[r['id'] for r in candidates.get(kind, [])]).order_by('name', 'pk')
            self.fields[kind].label_from_instance = lambda obj: obj.name
        self.talent_aliases = {}
        if self.instance.use_ptr:
            from botend.services import simc_ptr_plans as plans
            field = self.fields['talents']
            bound = {int(getattr(x, 'pk', x)) for x in self.initial.get('talents', [])}
            rows = list(field.queryset)
            # 未公开个人项不与公开项共享身份，未勾选的同码也不能随保存自动公开。
            selected = [r for r in rows if r.pk in bound]
            version = plans.current_version()
            visible = plans.choices(selected, version=version, public=True)
            visible += plans.choices([r for r in rows if r.pk not in bound], version=version)
            self.talent_aliases = {r.pk: r.alias_ids for r in visible if r.pk in bound and getattr(r, 'alias_ids', None)}
            self.initial['talents'] = [r.pk for r in visible if r.pk in bound]
            self.visible_talents = {r.pk for r in visible}

    def clean_talents(self):
        selected = self.cleaned_data['talents']
        if not self.talent_aliases:
            return selected
        ids = {r.pk for r in selected}
        for pk in list(ids):
            ids.update(self.talent_aliases.get(pk, ()))
        return self.fields['talents'].queryset.filter(pk__in=ids)


class SimcReferenceManagementView(DashboardPermissionRequiredMixin, View):
    dashboard_permission = 'frontend.simulations'
    http_method_names = ['get', 'post', 'head', 'options']
    view_mode = None

    def get(self, request, **kwargs):
        return self.render_page(request)

    def render_page(self, request, **kwargs):
        with ReferenceTimings({'spec': self.kwargs.get('spec_key', '')},
                              surface=f'admin-{self.view_mode}') as timings:
            return self.render_management(request, timings, **kwargs)

    def render_management(self, request, timings, *, form=None, publication_form=None, result=None, status=200):
        use_ptr = _management_ptr(request)
        directory = reference_spec_catalog()[1]
        public_directory = (reference_catalog(use_ptr=use_ptr, project_talent_titles=False, include_talent_codes=False)[1]
                            if self.view_mode == 'publication' else {})
        configs = list(SimcReferenceSimulationConfig.objects.select_related('settings__backend', 'settings__template').only(
            'spec_key', 'use_ptr', 'settings_id', 'settings__use_ptr', 'settings__is_enabled',
            'settings__backend_id', 'settings__backend__is_active', 'settings__template_id',
            'settings__template__spec', 'settings__template__owner_user_id',
            'settings__template__is_active', 'settings__template__is_selectable',
        ).filter(use_ptr=use_ptr).order_by('spec_key', 'use_ptr'))
        spec_key = self.kwargs.get('spec_key')
        spec_groups = {}
        if self.view_mode in ('results', 'publication'):
            from botend.constants.wow import CLASS_CN
            for key in dict.fromkeys(row.spec_key for row in configs):
                spec = directory.get(key, {})
                group = CLASS_CN.get(spec.get('class_name'), '其他职业')
                spec_groups.setdefault(group, []).append({
                    'key': key, 'label': spec.get('label', key), 'icon': spec.get('icon'),
                })
        if spec_key:
            configs = [row for row in configs if row.spec_key == spec_key]
            if not configs:
                raise Http404('专精不存在')
            if self.view_mode == 'results':
                public_directory[spec_key] = public_spec(spec_key, use_ptr=use_ptr)
        for config in configs:
            spec = directory.get(config.spec_key, {})
            config.label = spec.get('label', config.spec_key)
            public = public_directory.get(config.spec_key, {})
            config.combination_count = sum(row['use_ptr'] == config.use_ptr for row in public.get('profiles', [])) * len(public.get('talents', [])) * len(public.get('apls', []))
            config.public_count = sum(len(public.get(kind, [])) for kind in ('profiles', 'talents', 'apls'))
            config.issue = ''
            try:
                validate_config(config)
            except ValueError as exc:
                config.issue = str(exc)
        selected_id = str(form.instance.pk) if form is not None else (
            (request.POST.get('config') or request.GET.get('config')) if request.method == 'POST' else request.GET.get('config')
        )
        selected = next((row for row in configs if str(row.pk) == selected_id), configs[0] if configs else None)
        if self.view_mode == 'results':
            if not spec_key:
                selected = None
            elif selected_id and not any(str(row.pk) == selected_id for row in configs):
                raise Http404('该配置不属于当前专精')
        if self.view_mode == 'publication':
            primary_configs = {}
            for config in configs:
                primary_configs.setdefault(config.spec_key, config)
            if selected:
                primary_configs[selected.spec_key] = selected
            for specs in spec_groups.values():
                for spec in specs:
                    spec['url'] = reverse('simc_reference_publication') + f"?config={primary_configs[spec['key']].pk}" + ('&branch=ptr' if use_ptr else '')
        publication = None
        if selected and self.view_mode == 'publication':
            publication = SimcReferencePublication.objects.filter(spec_key=selected.spec_key, use_ptr=use_ptr).first()
            if publication_form is None:
                publication_form = PublicationForm(instance=publication or SimcReferencePublication(spec_key=selected.spec_key, use_ptr=use_ptr))
        timings.mark('catalog')
        history_scheme, page, scheme_page = None, None, None
        scenarios = active_scenarios(selected) if selected and self.view_mode == 'results' else []
        if selected and self.view_mode == 'results':
            public = public_directory.get(selected.spec_key, {})
            if request.GET.get('scheme'):
                published = {kind: {row['id'] for row in public.get(kind, [])}
                             for kind in ('profiles', 'talents', 'apls')}
                group = get_object_or_404(SimcReferenceSimulation.objects.only('profile_id', 'talent_id', 'apl_id'),
                                          pk=_positive_id(request.GET['scheme']), config=selected)
                resource_keys = {field: getattr(group, field) for field in ('profile_id', 'talent_id', 'apl_id')}
                profiles, talents, apls = scheme_resources([resource_keys])
                profile, talent, apl = (profiles.get(group.profile_id), talents.get(group.talent_id), apls.get(group.apl_id))
                history_scheme = {'pk': group.pk, 'profile': profile, 'talent': talent, 'apl': apl}
                simulations = with_report(SimcReferenceSimulation.objects.filter(
                    config=selected, **resource_keys,
                ).select_related('task').only('snapshot', 'status', 'dps', 'error', 'created_at',
                                              'task__error_detail')).order_by('-pk')
                page = Paginator(simulations, 40).get_page(request.GET.get('page'))
                _attach_execution_details(page)
                current_signatures = {}
                for row in page:
                    try:
                        scene = scenario_for_snapshot(selected, row.snapshot, scenarios=scenarios)
                        row.scene_name = scene.name if scene else '历史场景'
                        if scene and scene.pk not in current_signatures:
                            current_signatures[scene.pk] = _compute_content_hash(snapshot(
                                selected, profile, talent, apl, scene, published_resources=published))
                        row.is_stale = not scene or current_signatures[scene.pk] != _compute_content_hash(
                            normalized_snapshot(row.snapshot))
                    except (ValueError, KeyError):
                        row.is_stale = True
            else:
                scheme_page = scheme_results(selected, request.GET.get('page'), spec=public, scenarios=scenarios)
            timings.mark('history' if history_scheme else 'schemes')
        from botend.dashboard.dashboard import DashboardView
        dashboard = DashboardView()
        dashboard.setup(request)
        section = f'frontend-{self.view_mode}'
        context = dashboard.get_context_data(title='后台', page_name=section, include_stats=False)
        context.update({
            'dashboard_permissions': sorted(effective_dashboard_permissions(request.user)),
            'dashboard_permission_catalog': permission_catalog(),
            'dashboard_default_section': section,
            'view_mode': self.view_mode, 'management_title': self.management_title,
            'management_description': self.management_description, 'management_url': request.path,
            'spec_groups': spec_groups.items(), 'spec_count': sum(len(rows) for rows in spec_groups.values()),
            'configs': configs, 'selected': selected, 'active_scenarios': scenarios, 'form': form, 'result': result, 'page': page,
            'publication_form': publication_form, 'scheme_page': scheme_page, 'history_scheme': history_scheme,
            'module_section': 'publication' if self.view_mode == 'publication' else 'reference', 'admin_ranking': True,
        })
        workflow = workflow_context(request, selected, page=self.view_mode, branch='ptr' if use_ptr else 'retail')
        context.update(use_ptr=use_ptr, module_reference_url=workflow['results_url'],
                       module_rankings_url=workflow['rankings_url'])
        context['workflow'] = workflow
        context['selected_publication'] = publication
        if publication_form is not None and selected:
            context['publication_sections'] = publication_sections(publication_form, selected, workflow)
        if scheme_page is not None:
            from botend.services.simc_reference_rankings import ranking_spec_metadata
            ranking_role = ranking_spec_metadata(selected.spec_key)['role']
            for scheme in scheme_page:
                for scene in scheme['scenes']:
                    scene['ranking_role'] = ranking_role
                scheme['editor_links'] = {kind: editor_url(kind, scheme[kind + '_id'], config=selected, page='results')
                                          for kind in ('profile', 'talent', 'apl') if scheme[kind + '_id']} if workflow['can_edit'] else {}
        response = render(request, self.template_name, context, status=status)
        timings.mark('render')
        response['Cache-Control'] = 'private, no-store'
        response['X-Robots-Tag'] = 'noindex, nofollow'
        return response

    def post(self, request, **kwargs):
        action = request.POST.get('action')
        if action not in self.allowed_actions:
            return self.render_page(request, result={'errors': ['该操作不属于当前管理页面']}, status=400)
        use_ptr = _management_ptr(request)
        result_config = None
        if self.view_mode == 'results':
            if not self.kwargs.get('spec_key'):
                return self.render_page(request, result={'errors': ['请先选择专精，再管理该专精的模拟结果']}, status=400)
            scoped = SimcReferenceSimulationConfig.objects.filter(spec_key=self.kwargs['spec_key'], use_ptr=use_ptr).order_by('use_ptr')
            config_id = request.POST.get('config') or request.GET.get('config')
            result_config = get_object_or_404(scoped, pk=_positive_id(config_id)) if config_id else scoped.first()
            if result_config is None:
                raise Http404('专精不存在')
        if action == 'sync':
            initialize_configs()
            return redirect(reverse(self.url_name) + ('?branch=ptr' if use_ptr else ''))
        if action == 'publish':
            config = get_object_or_404(SimcReferenceSimulationConfig, pk=_positive_id(request.POST.get('config')))
            with transaction.atomic():
                publication, _ = SimcReferencePublication.objects.get_or_create(spec_key=config.spec_key, use_ptr=config.use_ptr)
                publication = SimcReferencePublication.objects.select_for_update().get(pk=publication.pk)
                publication_form = PublicationForm(request.POST, instance=publication)
                if publication_form.is_valid():
                    publication_form.save()
            if publication_form.errors:
                return self.render_page(request, publication_form=publication_form, status=400)
            query = {'config': config.pk, 'saved': 'publication'}
            if use_ptr:
                query['branch'] = 'ptr'
            if publication.is_published:
                result = enqueue_configs([config.pk], request.user.pk, force=False)
                query.update(auto_created=result['created'], auto_skipped=result['skipped'])
                if result['errors']:
                    query['auto_error'] = 1
            return redirect(request.path + '?' + urlencode(query))
        if action in ('generate', 'rerun', 'rerun_scheme', 'start_scheme'):
            configs = SimcReferenceSimulationConfig.objects.filter(pk=result_config.pk)
            combination = None
            if action == 'start_scheme':
                combination = tuple(_positive_id(request.POST.get(kind)) for kind in ('profile', 'talent', 'apl'))
                if not is_public_combination(result_config, combination):
                    raise Http404('该组合不属于当前专精的公开配置')
            if action == 'rerun_scheme':
                scheme = get_object_or_404(SimcReferenceSimulation, pk=_positive_id(request.POST.get('scheme')), config=result_config)
                configs = configs.filter(pk=scheme.config_id)
                combination = (scheme.profile_id, scheme.talent_id, scheme.apl_id)
            if request.POST.get('config'):
                config = get_object_or_404(configs, pk=_positive_id(request.POST['config']))
                configs = configs.filter(pk=config.pk)
            result = enqueue_configs(list(configs.values_list('pk', flat=True)), request.user.pk, force=action in ('rerun', 'rerun_scheme'), combination=combination)
            return self.render_page(request, result=result)
        if action == 'cancel':
            simulation = get_object_or_404(SimcReferenceSimulation, pk=_positive_id(request.POST.get('simulation')), config=result_config)
            SimcReferenceSimulation.objects.filter(pk=simulation.pk, status='queued').update(status='cancelled')
            return redirect(f'{request.path}?config={result_config.pk}&scheme={simulation.pk}')
        return self.render_page(request, result={'errors': ['不支持的操作']}, status=400)


class SimcReferencePublicationView(SimcReferenceManagementView):
    view_mode = 'publication'
    url_name = 'simc_reference_publication'
    template_name = 'dashboard/simc_reference_publication.html'
    management_title = '公开配置管理'
    management_description = '按专精指定可在前台展示的装备、天赋和 APL。'
    allowed_actions = {'sync', 'publish'}


class SimcReferenceResultsView(SimcReferenceManagementView):
    view_mode = 'results'
    url_name = 'simc_reference_results'
    template_name = 'dashboard/simc_reference_results.html'
    management_title = '模拟结果管理'
    management_description = '查看已公开方案的 DPS 结果、运行历史与报告，模拟条件由全局配置统一管理。'
    allowed_actions = {'generate', 'rerun', 'rerun_scheme', 'start_scheme', 'cancel'}

    def get(self, request, **kwargs):
        if not kwargs.get('spec_key'):
            if request.GET.get('config'):
                config = get_object_or_404(SimcReferenceSimulationConfig, pk=_positive_id(request.GET['config']))
            else:
                config = SimcReferenceSimulationConfig.objects.filter(use_ptr=_management_ptr(request)).order_by('spec_key').first()
            if config:
                query = request.GET.urlencode()
                return redirect(reverse('simc_reference_spec_results', kwargs={'spec_key': config.spec_key}) + (f'?{query}' if query else ''))
        return self.render_page(request)


class SimcReferenceEntryView(DashboardPermissionRequiredMixin, View):
    """兼容旧入口；新页面不再使用标签参数切换功能。"""
    dashboard_permission = 'frontend.simulations'
    http_method_names = ['get', 'head', 'options']

    def get(self, request):
        name = 'simc_reference_results' if request.GET.get('tab') == 'results' else 'simc_reference_publication'
        params = request.GET.copy()
        params.pop('tab', None)
        query = params.urlencode()
        return redirect(reverse(name) + (f'?{query}' if query else ''))


def _attach_execution_details(page):
    task_ids = {row.task_id for row in page if row.task_id}
    latest = SimulationRun.objects.filter(task_id__in=task_ids).order_by().values('task_id').annotate(
        latest_pk=Max('pk')).values('latest_pk')
    runs = {run.task_id: run for run in SimulationRun.objects.filter(pk__in=latest).only(
        'task_id', 'status', 'lease_agent_id', 'error_detail')}
    for row in page:
        row.latest_run = runs.get(row.task_id)
        if row.latest_run:
            row.run_label = {'pending': '等待', 'running': '运行中', 'completed': '已完成',
                             'failed': '失败', 'cancelled': '已取消'}.get(row.latest_run.status, row.latest_run.status)
        details = [row.error, row.task and row.task.error_detail, row.latest_run and row.latest_run.error_detail]
        row.failure_details = '\n'.join(dict.fromkeys(text for text in details if text))


class SimcReferenceTasksView(DashboardPermissionRequiredMixin, View):
    dashboard_permission = 'frontend.simulations'
    http_method_names = ['get', 'head', 'post', 'options']

    def records(self, use_ptr):
        return SimcReferenceSimulation.objects.filter(
            Q(selection__isnull=True) | Q(selection__winner=True) | Q(selection__legacy=True),
            config__use_ptr=use_ptr,
        )

    def get(self, request):
        from botend.dashboard.dashboard import DashboardView

        use_ptr = _management_ptr(request)
        status = request.GET.get('status', '')
        spec = request.GET.get('spec', '')
        labels = reference_spec_catalog()[1]
        rows = self.records(use_ptr)
        if spec:
            rows = rows.filter(config__spec_key=spec)
        counts = dict(rows.order_by().values('status').annotate(total=Count('pk')).values_list('status', 'total'))
        choices = dict(SimcReferenceSimulation._meta.get_field('status').choices)
        if status == 'active':
            rows = rows.filter(status__in=ACTIVE)
        elif status in choices:
            rows = rows.filter(status=status)
        elif status:
            raise Http404('状态不存在')
        rows = with_report(rows.select_related('config', 'scenario', 'profile', 'talent', 'apl', 'task').only(
            'config__spec_key', 'scenario__name', 'scenario__is_enabled', 'profile__name', 'talent__name',
            'apl__name', 'task__error_detail', 'snapshot', 'status', 'dps', 'error', 'created_at', 'updated_at',
        )).order_by('-pk')
        page = Paginator(rows, 30).get_page(request.GET.get('page'))
        _attach_execution_details(page)
        retry_rows = [r for r in page if r.status in ('failed', 'cancelled') and r.scenario and r.scenario.is_enabled]
        if retry_rows:
            public = reference_catalog(use_ptr=use_ptr, project_talent_titles=False, include_talent_codes=False)[1]
            for row in retry_rows:
                resources = public.get(row.config.spec_key, {})
                row.can_retry = all(any(entry['id'] == pk for entry in resources.get(kind, ()))
                                    for kind, pk in (('profiles', row.profile_id), ('talents', row.talent_id),
                                                     ('apls', row.apl_id)))
        for row in page:
            row.spec_label = labels.get(row.config.spec_key, {}).get('label', row.config.spec_key)
        branch = 'ptr' if use_ptr else 'retail'
        dashboard = DashboardView()
        dashboard.setup(request)
        context = dashboard.get_context_data(title='模拟任务与历史', page_name='frontend-tasks', include_stats=False)
        context.update(
            dashboard_permissions=sorted(effective_dashboard_permissions(request.user)),
            dashboard_permission_catalog=permission_catalog(), dashboard_default_section='frontend-tasks',
            management_title='模拟任务与历史', management_description='查看公开配置的排队进度、执行节点与历史报告。',
            admin_ranking=True, module_section='tasks', use_ptr=use_ptr, branch=branch, page=page,
            workflow=workflow_context(request, branch=branch), status=status, spec=spec, specs=labels.values(),
            statuses=[(key, label, counts.get(key, 0)) for key, label in choices.items()],
            filters=urlencode(dict(branch=branch, status=status, spec=spec)),
        )
        response = render(request, 'dashboard/simc_reference_tasks.html', context)
        response['Cache-Control'] = 'private, no-store'
        return response

    def post(self, request):
        use_ptr = _management_ptr(request)
        row = get_object_or_404(self.records(use_ptr).select_related('config', 'scenario'),
                                pk=_positive_id(request.POST.get('simulation')))
        action = request.POST.get('action')
        if action == 'cancel':
            changed = self.records(use_ptr).filter(pk=row.pk, status='queued').update(
                status='cancelled', updated_at=timezone.now())
            notice = 'cancelled' if changed else 'changed'
        elif action == 'retry' and row.status in ('failed', 'cancelled'):
            combination = (row.profile_id, row.talent_id, row.apl_id)
            if (not all(combination) or not row.scenario or not row.scenario.is_enabled
                    or not is_public_combination(row.config, combination)):
                raise Http404('该组合或场景已不可用')
            result = enqueue_configs([row.config_id], request.user.pk, combination=combination,
                                     scenario_id=row.scenario_id)
            notice = 'queued' if result['created'] else ('skipped' if result['skipped'] else 'changed')
        else:
            raise Http404('操作不可用')
        query = request.GET.copy()
        query['notice'] = notice
        return redirect(request.path + '?' + query.urlencode())


class SimcReferenceReportView(DashboardPermissionRequiredMixin, View):
    """只开放本模块结果关联的报告，无需获得通用 SimC 历史任务权限。"""
    dashboard_permission = 'frontend.simulations'
    http_method_names = ['get', 'head', 'options']

    def get(self, request, result_id):
        from botend.services.simc_result_analysis import reference_report_context, reference_report_data
        result = get_object_or_404(SimcReferenceSimulation.objects.select_related(
            'config', 'task__talent_version', 'profile', 'talent', 'apl', 'scenario'),
            pk=result_id, task__isnull=False)
        artifact = SimcTaskArtifact.objects.filter(
            task_id=result.task_id, run__task_id=result.task_id, run__status='completed',
            artifact_type='html_report',
        ).order_by('-created_at', '-pk').first()
        if not artifact:
            raise Http404('报告尚未生成或已不可用')
        if not self.data_only and request.GET.get('raw') == '1':
            from botend.dashboard.api import SimcArtifactPreviewAPIView
            return SimcArtifactPreviewAPIView().get(request, object_id=artifact.pk)
        context = reference_report_context(
            result, reverse('simc_reference_report', args=[result_id]) + '?raw=1',
            reverse('simc_reference_report_data', args=[result_id]))
        if self.data_only:
            response = reference_report_data(result, artifact, context)
        else:
            permissions = effective_dashboard_permissions(request.user)
            context.update(task_id=result.task_id, can_history='simc.history' in permissions,
                           dashboard_permissions=permissions,
                           workflow=workflow_context(request, result.config,
                                                     branch='ptr' if result.config.use_ptr else 'retail'))
            response = render(request, 'dashboard/simc_reference_report.html', context)
        response['Cache-Control'] = 'private, no-store'
        return response

    data_only = False


class SimcReferenceReportDataView(SimcReferenceReportView):
    data_only = True

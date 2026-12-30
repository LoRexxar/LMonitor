"""专精资料的方案列表、单场编辑和人工切换。"""
from difflib import unified_diff
from math import hypot

from django.core import signing
from django.core.paginator import Paginator
from django.db.models import Prefetch, Q
from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect

from botend.dashboard.permissions import DashboardPermissionRequiredMixin, effective_dashboard_permissions, permission_catalog
from botend.models import ReferenceScheme, SchemeScene, SchemeTrial, SimcApl, SimulationRun
from botend.services import simc_schemes as service
from botend.services.simc_scheme_publication import decide
from botend.services.simc_heavy_job_lock import SimcHeavyJobLockBusy, acquire_simc_heavy_job_lock
from botend.services.simc_reference import reference_spec_catalog
from botend.services.simc_reference_workflow import workflow_context


def scene_options(config, scheme=None):
    excluded = set(scheme.slots.values_list('scene_id', flat=True)) if scheme else set()
    active = [s for s in service.sim.active_scenarios(config) if s.pk not in excluded]
    return active


def buffs(params):
    from botend.services.simc_composer import SIMC_RAID_BUFF_VALUES
    labels = ('奥术智慧', '战斗怒吼', '野性印记', '真言术：韧', '天怒', '混乱烙印',
              '神秘之触', '猎人印记', '致死之伤', '流血', '嗜血')
    names = dict(zip(SIMC_RAID_BUFF_VALUES, labels, strict=True))
    selected = [names.get(k, k) for k in params.get('raid_buffs', [])]
    if params.get('use_class_raid_buff'):
        selected.append('本职业团辅')
    return '、'.join(selected) or '无额外团辅'


def compare(trial, errors=None):
    if errors is None:
        errors = run_errors([trial])
    row, base = trial.result, trial.baseline
    trial.error = errors.get(row.task_id)
    if not base or not base.dps or not row.dps:
        return
    trial.delta = row.dps - base.dps
    trial.rate = 100 * trial.delta / base.dps
    changed = []
    for key, label in [('profile', '装备'), ('talent', '天赋'), ('template', '模板')]:
        if base.snapshot['resources'][key] != row.snapshot['resources'][key]:
            changed.append(label)
    if base.snapshot['simulation_params'] != row.snapshot['simulation_params']:
        changed.append('战斗条件')
    for key in ('revision', 'sha256', 'build', 'patch', 'ptr'):
        left, right = [((r.selection or {}).get('identity') or {}).get(key) for r in (base, row)]
        if left != right or (not left and key in ('revision', 'sha256', 'build')):
            changed.append('引擎或游戏版本')
            break
    trial.comparison = '、'.join(changed) + '不同或未知，仅供参考' if changed else '同条件'
    margin = errors.get(base.task_id)
    if not changed and margin is not None and trial.error is not None:
        if abs(trial.delta) <= hypot(margin, trial.error):
            trial.comparison += ' · 误差内未分出高下'
    elif not changed:
        trial.comparison += ' · 误差资料不足'


def run_errors(trials):
    ids = {r.task_id for trial in trials for r in (trial.result, trial.baseline) if r and r.task_id}
    return {task: error for task, error in SimulationRun.objects.filter(status='completed', task_id__in=ids)
            .values_list('task_id', 'result_summary__dps_error') if type(error) in (int, float) and error >= 0}


def editor(slot, post, reuse):
    config = slot.scheme.config
    pub = service.index.SimcReferencePublication.objects.filter(
        spec_key=config.spec_key, use_ptr=config.use_ptr, is_published=True).first()
    profiles = pub.profiles.filter(user_id=None, use_ptr=config.use_ptr, is_active=True,
                                   player_config_mode='manual_equipment') if pub else []
    talents = [t for t in pub.talents.filter(is_system=True, owner_user_id=None, is_active=True,
               is_selectable=True) if t.is_ptr == config.use_ptr] if pub else []
    apls = [a for a in pub.apls.filter(is_system=True, owner_user_id=None, is_selectable=True, is_active=True)
            if (a.source in SimcApl.PTR_SOURCES) == config.use_ptr] if pub else []
    for talent in talents:
        talent.hero = service.hero(talent)
    trials = list(SchemeTrial.objects.filter(version__slot=slot).select_related('version__author', 'version__source_apl', 'result__talent',
        'result__profile', 'result__apl', 'result__task', 'baseline__task').order_by('-pk'))
    errors = run_errors(trials)
    for t in trials:
        t.stale = t.generation != slot.generation or t.baseline_id != slot.current_id
        compare(t, errors)
    events = list(slot.events.select_related('actor', 'trial__version').order_by('-pk'))
    attempts = {e.trial_id: e for e in events if e.action == '试跑'}
    for t in trials:
        t.attempt = attempts.get(t.pk)
    initial = next((t for t in trials if str(t.pk) == reuse), None) if reuse else None
    initial = initial or (slot.current.scheme_trial if slot.current_id else None)
    data = dict(mode='library')
    if initial:
        data = dict(profile=initial.result.profile_id, talent=initial.result.talent_id,
                    apl=initial.version.source_apl_id, content=initial.version.content, mode='edit',
                    channel=((initial.result.selection or {}).get('identity') or {}).get('variant', ''))
    if post.get('action') in ('preview', 'submit', 'load'):
        data = {k: post.get(k, '') for k in ('profile', 'talent', 'apl', 'content', 'note', 'mode', 'channel')}
    return dict(slot=slot, has_special=service.special.eligible(slot), missing_hero=initial and not service.hero(initial.result.talent), profiles=profiles, talents=talents, apls=apls, trials=trials, fields=data,
                params=slot.scene.simulation_params, events=events,
                pending=any(t.result.status in ('submitted', 'preparing', 'queued') for t in trials))


@method_decorator([csrf_protect, never_cache], name='dispatch')
class SchemeView(DashboardPermissionRequiredMixin, View):
    dashboard_permission = 'frontend.simulations'

    def get(self, request, scheme_id=None):
        return self.page(request, scheme_id)

    def post(self, request, scheme_id=None):
        return self.page(request, scheme_id)

    def page(self, request, scheme_id):
        from .dashboard import DashboardView
        scheme = get_object_or_404(ReferenceScheme, pk=scheme_id) if scheme_id else None
        ptr = scheme.config.use_ptr if scheme else request.GET.get('branch') == 'ptr'
        configs = list(service.index.Config.objects.filter(use_ptr=ptr).order_by('spec_key'))
        labels = reference_spec_catalog()[1]
        for item in configs:
            item.label = labels.get(item.spec_key, {}).get('label', item.spec_key)
        cid = scheme.config_id if scheme else request.GET.get('config')
        config = next((c for c in configs if str(c.pk) == str(cid)), None) if cid else next(iter(configs), None)
        dash = DashboardView()
        dash.setup(request)
        ctx = dash.get_context_data(title='方案管理', page_name='frontend-results', include_stats=False)
        ctx.update(dashboard_permissions=sorted(effective_dashboard_permissions(request.user)),
            dashboard_permission_catalog=permission_catalog(), dashboard_default_section='frontend-results',
            view_mode='schemes', module_section='schemes', admin_ranking=True, use_ptr=ptr,
            workflow=workflow_context(request, config, page='results', branch='ptr' if ptr else 'retail'),
            configs=configs, selected=config, scheme=scheme)
        post, action = request.POST, request.POST.get('action')
        status = 200
        try:
            if scheme:
                slots = scheme.slots.select_related('current__apl', 'current__talent', 'current__scheme_trial__version', 'scene').order_by('scene__display_order', 'pk')
                slot = get_object_or_404(slots, pk=request.GET['slot']) if request.GET.get('slot') else slots.first()
                ctx.update(slots=slots, scenes=scene_options(config, scheme),
                           **editor(slot, post, request.GET.get('reuse')))
                if action:
                    if action == 'attach':
                        service.attach(request.user, scheme, post.getlist('scenes'))
                        return redirect('simc_scheme', scheme_id=scheme.pk)
                    if int(post['generation']) != slot.generation:
                        raise ValueError('当前版本已变化，请先刷新查看')
                    if action == 'load':
                        ctx['fields'].update(content=service.binding(slot, dict(ctx['fields'], mode='library'))[-1],
                                             mode='edit')
                    elif action == 'preview':
                        plan = service.preview(slot, request.user, post)
                        before = slot.current.scheme_trial.version.content if slot.current_id else ''
                        ctx.update(plan=plan, buffs=buffs(plan['inputs']['simulation_params']),
                                   diff='\n'.join(unified_diff(before.splitlines(), plan['content'].splitlines(),
                            fromfile='当前版', tofile='本次试跑', lineterm='')))
                    else:
                        if action == 'submit':
                            with acquire_simc_heavy_job_lock():
                                service.submit(slot, request.user, post)
                        else:
                            decide(slot, request.user, int(post['trial']), action, slot.generation, post.get('reason', ''))
                        return redirect(request.path + '?slot=' + str(slot.pk) + '#history')
            elif config:
                if action == 'create':
                    created = service.create(request.user, config.pk, post.get('title', '').strip(),
                                             post.getlist('scenes'))
                    return redirect('simc_scheme', scheme_id=created.pk)
                query = request.GET.get('q', '').strip()[:100]
                schemes = ReferenceScheme.objects.filter(config=config)
                if query:
                    schemes = schemes.filter(Q(title__icontains=query) | Q(slots__current__talent__name__icontains=query)
                        | Q(slots__current__profile__name__icontains=query)
                        | Q(slots__current__apl__name__icontains=query)).distinct()
                slots = SchemeScene.objects.select_related(
                    'scene', 'current__talent', 'current__profile', 'current__apl', 'current__scheme_trial__version'
                ).only('scheme_id', 'scene__name', 'current__talent__name', 'current__talent__hero_talent_names',
                       'current__profile__name', 'current__apl__name', 'current__apl__source', 'current__dps',
                       'current__snapshot', 'current__scheme_trial__imported', 'current__scheme_trial__version__number')
                schemes = schemes.prefetch_related(Prefetch('slots', queryset=slots)).order_by('-pk')
                ctx.update(scenes=scene_options(config), query=query,
                           schemes=Paginator(schemes, 16).get_page(request.GET.get('page')))
            else:
                raise ValueError('请选择已同步的专精')
        except (signing.BadSignature, ObjectDoesNotExist, IntegrityError, KeyError, TypeError):
            ctx['problem'] = '预览已过期或绑定已变化，请刷新并重新选择。'
            status = 409
        except (service.tasks.TaskCreationError, ValueError, SimcHeavyJobLockBusy) as exc:
            ctx['problem'] = str(exc)
            status = 400
        except OSError:
            ctx['problem'] = '无法读取引擎或报告，请检查执行环境。'
            status = 503
        return render(request, 'dashboard/simc_schemes.html', ctx, status=status)

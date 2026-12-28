"""公开配置组合的专用模拟目录、队列投递和结果投影。"""

import logging
import math
from copy import deepcopy
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from botend.models import (
    SimcApl, SimcBackendBinary, SimcContentTemplate, SimcProfile,
    SimcReferenceSimulation, SimcReferenceSimulationConfig, SimcReferenceSimulationSettings, SimcTalentString, SimcReferencePublication,
    SimcReferenceSimulationScenario, SimcTask,
)
from botend.services import simc_task_service as tasks
from botend.services.simc_player_config import canonical_simc_profile_key

logger = logging.getLogger(__name__)
ACTIVE = ('queued', 'preparing', 'submitted')


def catalog(*, public_only=True, use_ptr=False):
    """与资料页使用同一份公开目录，保留缺失默认 APL 的组合供管理员检查。"""
    from botend.services.simc_reference import reference_catalog
    return reference_catalog(public_only=public_only, use_ptr=use_ptr)[1]


def public_spec(spec_key, *, use_ptr=False):
    from botend.services.simc_reference import reference_catalog
    return reference_catalog(use_ptr=use_ptr, published_spec_key=spec_key, project_talent_titles=False,
                             include_talent_codes=False)[1].get(spec_key, {})


def initialize_configs():
    """仅在管理员明确同步目录时创建配置，不在前台 GET 写库。"""
    for use_ptr in (False, True):
        settings = None
        for key, spec in catalog(public_only=False, use_ptr=use_ptr).items():
            if not spec['has_data']:
                continue
            SimcReferencePublication.objects.get_or_create(spec_key=key, use_ptr=use_ptr)
            settings = settings or initialize_settings(use_ptr=use_ptr)
            SimcReferenceSimulationConfig.objects.get_or_create(
                spec_key=key, use_ptr=use_ptr, defaults={'settings': settings},
            )


def initialize_settings(*, use_ptr=False):
    """显式管理入口初始化环境中央条件；不在公开读取时写库。"""
    templates = list(SimcContentTemplate.objects.filter(
        is_active=True, is_selectable=True, owner_user_id__isnull=True,
        spec__in=('default', 'all', '*'),
    ).order_by('pk'))
    backend = SimcBackendBinary.objects.filter(
        is_active=True, identifier='ptr' if use_ptr else 'production',
    ).first()
    if use_ptr and not backend:
        backend = SimcBackendBinary.objects.filter(identifier='production', is_active=True).first()
    settings, created = SimcReferenceSimulationSettings.objects.get_or_create(
        use_ptr=use_ptr, defaults={'backend': backend,
                                 'template': templates[0] if len(templates) == 1 else None},
    )
    if use_ptr and not created:
        missing = []
        if backend and (not settings.backend_id or not settings.backend.is_active):
            settings.backend = backend
            missing.append('backend')
        if not settings.template_id and len(templates) == 1:
            settings.template = templates[0]
            missing.append('template')
        if missing:
            settings.save(update_fields=missing)
    if created:
        for order, (target, duration) in enumerate(((1, 300), (8, 120))):
            params = dict(desired_targets=target, max_time=duration, iterations=10000)
            if target > 1:
                params['raid_buffs'] = ['bloodlust']
            if use_ptr:
                params = ptr_combat_params(params)
            SimcReferenceSimulationScenario.objects.create(settings=settings,
                name=f'{target} 目标 · {duration} 秒', display_order=order,
                simulation_params=params)
    return settings


def validate_config(config):
    if config.use_ptr != config.settings.use_ptr:
        raise ValueError('专精引用与全局设置的游戏环境不匹配')
    validate_settings(config.settings)


def validate_settings(config):
    if not config.is_enabled:
        raise ValueError('全局模拟维护已停用')
    if not config.backend_id or not config.backend.is_active:
        raise ValueError('请先选择可用的模拟后端')
    template = config.template
    if not template or not template.is_active or not template.is_selectable or template.owner_user_id:
        raise ValueError('请先选择可用的共享模板')
    if template.spec not in ('default', 'all', '*'):
        raise ValueError('全局模拟设置必须使用全专精共享模板')


def active_scenarios(config):
    """Ordered enabled scenarios owned by this config's central settings."""
    return list(config.settings.scenarios.filter(is_enabled=True).order_by('display_order', 'pk'))


def ptr_combat_params(params):
    # 只约束专精资料新输入。历史场景、索引和报告仍按保存的完整参数校验。
    if (params.get('desired_targets'), params.get('max_time')) == (8, 120):
        return dict(params, raid_buffs=['bloodlust'], use_class_raid_buff=True)
    return params


def execution_params(scene):
    params = scenario_simulation_params(scene)
    return ptr_combat_params(params) if scene.settings.use_ptr else params


def execution_snapshot(config, profile, talent, apl, scene, **kwargs):
    frozen = snapshot(config, profile, talent, apl, scene, **kwargs)
    if config.use_ptr:
        frozen['simulation_params'] = ptr_combat_params(frozen['simulation_params'])
    return frozen


def scenario_simulation_params(scenario):
    """Use the normal-task option contract; never hash options the task drops."""
    from botend.services.simc_composer import validate_simulation_options
    supplied = scenario.simulation_params
    if not isinstance(supplied, dict) or not {'desired_targets', 'max_time', 'iterations'} <= supplied.keys():
        raise ValueError('场景必须包含目标数、时长和迭代次数')
    unknown = supplied.keys() - tasks.SIMULATION_PARAMS_WHITELIST
    if unknown:
        raise ValueError('场景包含不支持的模拟参数：' + ', '.join(sorted(unknown)))
    params = dict(fight_style='Patchwerk', vary_combat_length=0,
                  raid_buffs=[], use_class_raid_buff=False, extra_options=[])
    params.update(deepcopy(supplied))
    error = validate_simulation_options(params, ptr_reference=scenario.settings.use_ptr)
    if error:
        raise ValueError(error)
    return params


def scenario_for_snapshot(config, frozen, *, scenarios=None):
    """Match the complete input, never just target count; ambiguity is not a match."""
    scenarios = active_scenarios(config) if scenarios is None else scenarios
    matches = []
    for scene in scenarios:
        try:
            if scenario_simulation_params(scene) == frozen.get('simulation_params'):
                matches.append(scene)
        except ValueError:
            continue
    return matches[0] if len(matches) == 1 else None


def _resolve_scenario(config, scenario):
    if type(scenario) is int:
        matches = [scene for scene in active_scenarios(config)
                   if scene.simulation_params.get('desired_targets') == scenario]
        if len(matches) != 1:
            raise ValueError('目标数不能唯一确定场景，请明确选择场景 ID')
        scenario = matches[0]
    if (not isinstance(scenario, SimcReferenceSimulationScenario) or not scenario.pk
            or scenario.settings_id != config.settings_id or not scenario.is_enabled):
        raise ValueError('模拟场景已停用或不属于当前设置')
    return scenario


def public_combination_keys(config, *, spec=None):
    """公开装备 × 天赋 × APL；缺 APL 时保留待配置行，不回退天赋默认值。"""
    if spec is None:
        spec = public_spec(config.spec_key, use_ptr=config.use_ptr)
    apl_ids = [row['id'] for row in spec.get('apls', [])] or [None]
    return [(profile['id'], talent['id'], apl_id)
            for profile in spec.get('profiles', []) if profile['use_ptr'] == config.use_ptr
            for talent in spec.get('talents', []) for apl_id in apl_ids]


def is_public_combination(config, combination):
    spec = public_spec(config.spec_key, use_ptr=config.use_ptr)
    profile_id, talent_id, apl_id = combination
    return (any(row['id'] == profile_id and row['use_ptr'] == config.use_ptr for row in spec.get('profiles', []))
            and any(row['id'] == talent_id for row in spec.get('talents', []))
            and apl_id in ([row['id'] for row in spec.get('apls', [])] or [None]))


def _public_resources(config, profile, talent, apl, published_resources=None):
    if not all((profile, talent, apl)):
        raise ValueError('请在公开配置管理中选择完整的装备、天赋和 APL')
    published = (all(resource.pk in published_resources.get(kind, ()) for kind, resource in
                     (('profiles', profile), ('talents', talent), ('apls', apl)))
                 if published_resources is not None else SimcReferencePublication.objects.filter(
                     spec_key=config.spec_key, use_ptr=config.use_ptr, is_published=True, profiles=profile, talents=talent, apls=apl,
                 ).exists())
    if not published:
        raise ValueError('该方案包含未在前台公开范围中指定的资料')
    if not profile.is_active or profile.user_id is not None or profile.use_ptr != config.use_ptr:
        raise ValueError('装备不属于当前分支的共享配置')
    if profile.player_config_mode != 'manual_equipment':
        raise ValueError('共享装备须使用固定装备输入，不能使用动态角色导入')
    if not talent.is_active or not talent.is_selectable:
        raise ValueError('天赋已停用或不再公开')
    if not apl.is_active or not apl.is_selectable or not apl.is_system or apl.owner_user_id is not None:
        raise ValueError('APL 已停用或不再公开')

    if (talent.is_ptr != config.use_ptr
            or (apl.source in SimcApl.PTR_SOURCES) != config.use_ptr):
        raise ValueError('天赋或 APL 与公开分支不一致')
    for resource in (profile, talent, apl):
        if canonical_simc_profile_key(resource.spec, getattr(resource, 'class_name', '')) != config.spec_key:
            raise ValueError('装备、天赋和 APL 必须属于同一专精')


def snapshot(config, profile, talent, apl, scenario, *, published_resources=None):
    validate_config(config)
    _public_resources(config, profile, talent, apl, published_resources)
    scenario = _resolve_scenario(config, scenario)
    return {
        'spec': config.spec_key, 'use_ptr': config.use_ptr,
        'resources': {
            'profile': [profile.pk, tasks._compute_content_hash(tasks._build_profile_payload(profile))],
            'talent': [talent.pk, tasks._compute_content_hash(tasks._build_talent_payload(talent))],
            'apl': [apl.pk, tasks._compute_content_hash(tasks._build_apl_payload(apl, talent))],
            'template': [config.template_id, tasks._compute_content_hash(tasks._build_template_payload(config.template))],
        },
        'backend': [config.backend_id],
        'simulation_params': scenario_simulation_params(scenario),
    }


def normalized_snapshot(frozen):
    """Compare legacy inputs without rewriting their frozen snapshot or signature."""
    value = deepcopy(frozen)
    if isinstance(value.get('backend'), list):
        value['backend'] = value['backend'][:1]
    return value


def matching_simulations(config, frozen):
    """Match complete frozen inputs in SQL, independent of historical signature format."""
    return SimcReferenceSimulation.objects.filter(
        config=config, snapshot__spec=frozen['spec'], snapshot__use_ptr=frozen['use_ptr'],
        snapshot__resources=frozen['resources'],
        snapshot__simulation_params=frozen['simulation_params'],
        snapshot__backend__0=frozen['backend'][0],
    )


def enqueue_configs(config_ids, user_id, *, force=False, combination=None, scenario_id=None):
    """在短事务内登记矩阵，实际任务由 Worker 分批派发。重复点击不会重复排队。"""
    directories = {}
    result = {'created': 0, 'skipped': 0, 'errors': []}
    for config_id in config_ids:
        with transaction.atomic():
            config = SimcReferenceSimulationConfig.objects.select_related('settings__backend', 'settings__template').select_for_update().get(pk=config_id)
            if config.use_ptr not in directories:
                directories[config.use_ptr] = catalog(use_ptr=config.use_ptr)
            spec = directories[config.use_ptr].get(config.spec_key, {})
            try:
                validate_config(config)
            except ValueError as exc:
                result['errors'].append(f'{config.spec_key}：{exc}')
                continue
            scenes = active_scenarios(config)
            if scenario_id is not None:
                scenes = [scene for scene in scenes if scene.pk == scenario_id]
            if not scenes:
                result['errors'].append('请先在模拟配置中启用场景')
                continue
            profiles = SimcProfile.objects.in_bulk(r['id'] for r in spec.get('profiles', []) if r['use_ptr'] == config.use_ptr)
            talents = SimcTalentString.objects.in_bulk(r['id'] for r in spec.get('talents', []))
            apls = SimcApl.objects.in_bulk(r['id'] for r in spec.get('apls', []))
            for profile_id, talent_id, apl_id in public_combination_keys(config, spec=spec):
                if combination and (profile_id, talent_id, apl_id) != combination:
                    continue
                profile, talent, apl = profiles.get(profile_id), talents.get(talent_id), apls.get(apl_id)
                try:
                    snapshots = [(scene, execution_snapshot(config, profile, talent, apl, scene))
                                 for scene in scenes]
                except ValueError as exc:
                    result['errors'].append(f'{getattr(profile, "name", profile_id)} / {getattr(talent, "name", talent_id)}：{exc}')
                    continue
                for scene, frozen in snapshots:
                    signature = tasks._compute_content_hash(frozen)
                    states = ACTIVE if force else (*ACTIVE, 'completed')
                    if matching_simulations(config, frozen).filter(
                            Q(selection__isnull=True) | Q(selection__legacy=True) | Q(selection__winner=True),
                            status__in=states).exists():
                        result['skipped'] += 1
                        continue
                    SimcReferenceSimulation.objects.create(
                        config=config, scenario=scene, profile=profile, talent=talent, apl=apl,
                        requested_by_id=user_id, signature=signature, snapshot=frozen,
                    )
                    result['created'] += 1
    return result


def _fail(row_id, message, *, claim=None):
    query = SimcReferenceSimulation.objects.filter(pk=row_id, status__in=ACTIVE)
    if claim is not None:
        query = query.filter(status='preparing', updated_at=claim)
    query.update(
        status='failed', error=str(message), updated_at=timezone.now(),
    )


def dispatch_snapshot(config, row, scene):
    if not row.selection:
        return execution_snapshot(config, row.profile, row.talent, row.apl, scene)
    from botend.services.simc_scene_selection import candidate_snapshot, identity, same_engine
    pinned = row.selection['identity']
    if not same_engine(pinned, identity(config, pinned['agent'])):
        raise ValueError('模拟器版本已变化')
    if row.selection.get('source', {}).get('release71601'):
        from botend.services.simc_release_71601 import release_snapshot
        return release_snapshot(row, scene)[0]
    return candidate_snapshot(config, row.profile, row.talent, row.apl, scene,
                              row.selection['baseline'], row.selection['stage'],
                              row.selection.get('source', {}).get('agent_probe'))


def maintain_simulations(batch_size=5):
    """沿用现有 Worker 生命周期，失败留档、失去进程的准备项可恢复。"""
    now = timezone.now()
    SimcReferenceSimulation.objects.filter(
        status='preparing', task__isnull=True, updated_at__lt=now - timedelta(minutes=15),
    ).update(status='queued', updated_at=now)
    for row in SimcReferenceSimulation.objects.filter(status='submitted').filter(
        Q(task__current_status__gte=2) | Q(task__is_active=False) | Q(task__isnull=True),
    ).select_related('task').order_by('pk')[:100]:
        task = row.task
        if not task or not task.is_active or task.current_status == 3:
            detail = task.error_detail if task else None
            if task and task.current_status == 3 and not detail:
                detail = task.simulation_runs.filter(status='failed').order_by('-pk').values_list(
                    'error_detail', flat=True).first()
            _fail(row.pk, detail or '模拟任务失败或已停用，请查看任务记录后重新生成')
        elif task.current_status == 2:
            runs = list(task.simulation_runs.values(
                'status', 'result_summary__dps', 'result_summary__valid',
            )[:2])
            dps = runs[0]['result_summary__dps'] if len(runs) == 1 else None
            valid = bool(runs and runs[0]['status'] == 'completed' and runs[0]['result_summary__valid'] is not False)
            if not valid or not isinstance(dps, (int, float)) or isinstance(dps, bool) or not math.isfinite(dps) or dps <= 0:
                _fail(row.pk, '任务未产生唯一、有效的 DPS 结果')
            else:
                # Publication and its lightweight ranking pointer commit together.
                # Match dispatch's lock order; no HTTP reader rebuilds this index.
                from botend.services.simc_reference_ranking_index import sync_result
                with transaction.atomic():
                    config = SimcReferenceSimulationConfig.objects.select_for_update().get(pk=row.config_id)
                    SimcReferenceSimulationSettings.objects.select_for_update().get(pk=config.settings_id)
                    published = SimcReferenceSimulation.objects.filter(pk=row.pk, status='submitted').update(
                        status='completed', dps=dps, updated_at=now, error='',
                    )
                    if published:
                        sync_result(row.pk)
    ids = list(SimcReferenceSimulation.objects.filter(status='queued').order_by('pk').values_list('pk', flat=True)[:batch_size])
    for row_id in ids:
        claim = timezone.now()
        if not SimcReferenceSimulation.objects.filter(pk=row_id, status='queued').update(status='preparing', updated_at=claim):
            continue
        try:
            row = SimcReferenceSimulation.objects.select_related('config__settings__backend', 'config__settings__template', 'profile', 'talent', 'apl').get(pk=row_id)
            config = row.config
            scene = (SimcReferenceSimulationScenario.objects.filter(pk=row.scenario_id).first()
                     if row.scenario_id else scenario_for_snapshot(config, row.snapshot))
            current = dispatch_snapshot(config, row, scene)
            if current != normalized_snapshot(row.snapshot):
                raise ValueError('配置已更新，请重新生成当前组合')
            probe = (row.selection or {}).get('source', {}).get('agent_probe')
            # 保留原有的公开资源权限检查。仅专用任务允许替换冻结的候选天赋。
            talent_id = row.selection['baseline'] if probe else row.talent_id
            kwargs = dict(user_id=row.requested_by_id, profile_id=row.profile_id, talent_string_id=talent_id,
                          apl_id=row.apl_id, template_id=config.template_id, backend_id=config.backend_id, is_admin=True)
            prepared = tasks.prepare_task_creation(**kwargs)
            with transaction.atomic():
                locked = SimcReferenceSimulation.objects.select_for_update().get(pk=row_id)
                if locked.status != 'preparing' or locked.updated_at != claim:
                    continue
                # Fence settings edits occurring while task inputs were prepared.
                config = SimcReferenceSimulationConfig.objects.select_for_update().get(pk=locked.config_id)
                config.settings = SimcReferenceSimulationSettings.objects.select_for_update().select_related('backend', 'template').get(pk=config.settings_id)
                scene = SimcReferenceSimulationScenario.objects.select_for_update().filter(pk=scene.pk).first()
                if dispatch_snapshot(config, row, scene) != normalized_snapshot(row.snapshot):
                    raise ValueError('全局模拟条件已更新，请重新生成当前组合')
                task = tasks.create_task_from_prepared(
                    prepared=prepared, **kwargs, name=f'公开配置 · {config.spec_key} · {row.pk}',
                    mode='normal', simulation_params=row.snapshot['simulation_params'],
                    is_benchmark_task=True, benchmark_queue_priority=20, ptr_reference=config.use_ptr,
                )
                if probe:
                    talent = SimcTalentString.objects.select_for_update().get(pk=locked.talent_id)
                    task.talent_string = talent
                    task.talent_version = tasks._create_or_reuse_version(
                        'talent', talent.pk, tasks._build_talent_payload(talent))
                    fields = ['talent_string', 'talent_version']
                    if locked.selection['source'].get('release71601'):
                        from botend.services.simc_release_71601 import release_snapshot
                        _, payload = release_snapshot(locked, scene)
                        task.apl_version = tasks._create_or_reuse_version('apl', locked.apl_id, payload)
                        fields.append('apl_version')
                    task.save(update_fields=fields)
                actual = {kind: [getattr(task, f'{kind}_version').resource_id,
                                 getattr(task, f'{kind}_version').content_hash]
                          for kind in ('profile', 'talent', 'apl', 'template')}
                if actual != row.snapshot['resources']:
                    raise ValueError('任务创建期间资源版本发生变化，请重新生成')
                if config.use_ptr or row.selection:
                    SimcTask.objects.filter(pk=task.pk).update(execution_owner=SimcTask.EXECUTION_OWNER_AGENT)
                locked.task, locked.status, locked.scenario = task, 'submitted', scene
                locked.save(update_fields=['task', 'status', 'scenario', 'updated_at'])
        except Exception as exc:
            logger.exception('公开配置模拟派发失败：%s', row_id)
            _fail(row_id, exc, claim=claim)


def public_results(spec_key, profile, talent, apl):
    """仅返回写入端已校验的当前公开索引，复用榜单的有效性与排名口径。"""
    if not all((profile, talent, apl)):
        return []
    config = SimcReferenceSimulationConfig.objects.select_related('settings__template').only(
        'id', 'spec_key', 'use_ptr', 'settings_id', 'settings__id', 'settings__use_ptr', 'settings__backend_id',
        'settings__template_id', 'settings__is_enabled', 'settings__template__id', 'settings__template__content',
    ).filter(
        spec_key=spec_key, use_ptr=profile.use_ptr, settings__is_enabled=True,
    ).first()
    if not config:
        return []
    from botend.services.simc_reference_rankings import configuration_results
    return configuration_results(config, profile.pk, talent.pk, apl.pk)

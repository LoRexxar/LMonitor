"""面向内测用户的现行 SimC 资料投影；只读取全局资源和本地展示元数据。"""

import re
from contextlib import contextmanager, nullcontext
from time import perf_counter
from uuid import uuid4

from django.db.models import F, Q
from django.http import Http404

from utils.log import logger

from botend.constants.wow import CLASS_CN, CLASS_SPEC_MAP, SPEC_CN, SPEC_ICON
from botend.models import SimcApl, SimcProfile, SimcTalentString, WowTalentVersion, SimcReferencePublication
from botend.services.simc_db_timing import StageTimings, measure_stage
from botend.services.simc_player_config import (
    SUPPORTED_SIMC_SPEC_IDENTITIES, build_player_config_detail, canonical_simc_profile_key,
)
from botend.services.simc_reference_cache import cache_digest, get_or_build_shared
from botend.services.simc_reference_display import equipment_display, reference_trees
from botend.services.simc_apl.readable import display_symbols, readable_apl
from botend.services.simc_reference_heroes import (
    hero_selection, filter_talent_rows, filter_tree_panels, tree_hero_ids,
)
from . import simc_ptr_plans as plans
from botend.services.simc_talent_titles import _without_heroes, apply_talent_display_names, talent_display_name


_REFERENCE_SPEC_KEYS = frozenset(f'{class_key}_{spec_key}' for class_key, spec_key in SUPPORTED_SIMC_SPEC_IDENTITIES)
SLOW_PAGE_STAGE_SECONDS = 1


class ReferenceTimings:
    """记录资料页处理阶段，超时排查无需打印天赋代码、请求凭据或用户信息。"""

    def __init__(self, params, *, surface='portal'):
        self.request_id = uuid4().hex[:12]
        self.surface = surface
        spec = str(params.get('spec', ''))
        self.identity = {'spec': spec if spec in _REFERENCE_SPEC_KEYS else ''}
        for key in ('profile', 'talent', 'apl'):
            value = str(params.get(key, ''))
            self.identity[key] = value if len(value) <= 20 and value.isascii() and value.isdigit() else ''
        self.started = self.previous = perf_counter()
        self.stages = {}
        logger.info('[SimcReference] request=%s surface=%s event=start selection=%r',
                    self.request_id, self.surface, self.identity)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, error, traceback):
        self.finish(error)

    def mark(self, stage):
        now = perf_counter()
        elapsed = now - self.previous
        self.stages[stage] = round(elapsed, 3)
        self.previous = now
        if elapsed >= SLOW_PAGE_STAGE_SECONDS:
            logger.warning('[SimcReference] request=%s surface=%s stage=%s seconds=%.3f',
                           self.request_id, self.surface, stage, elapsed)

    @contextmanager
    def catalog_measurement(self):
        timings = StageTimings()
        try:
            with timings.measure('catalog', database=False):
                yield timings
        finally:
            elapsed = timings.seconds('catalog')
            if elapsed >= SLOW_PAGE_STAGE_SECONDS:
                logger.warning('[SimcReference] request=%s surface=%s stage=catalog_detail seconds=%.3f parts=%s',
                               self.request_id, self.surface, elapsed, timings.details())

    def finish(self, error=None):
        logger.info('[SimcReference] request=%s surface=%s event=finish seconds=%.3f stages=%r error=%s',
                    self.request_id, self.surface, perf_counter() - self.started, self.stages,
                    type(error).__name__ if error else '')


def reference_spec_catalog():
    """只构建专精导航，无须查询装备、天赋和 APL。"""
    groups, by_key = [], {}
    for class_name, specs in CLASS_SPEC_MAP.items():
        group = {'name': CLASS_CN[class_name], 'specs': []}
        for spec_name in specs:
            key = canonical_simc_profile_key(
                'beast_mastery' if spec_name == 'BeastMastery' else spec_name.lower(),
                class_name,
            )
            row = {
                'key': key, 'class_name': class_name, 'spec_name': spec_name,
                'label': f'{CLASS_CN[class_name]} · {SPEC_CN[spec_name]}',
                'icon': SPEC_ICON.get((class_name, spec_name), ''),
                'profiles': [], 'talents': [], 'apls': [],
            }
            group['specs'].append(row)
            by_key[key] = row
        groups.append(group)
    return groups, by_key


PTR_TALENT_PREFIXES = SimcTalentString.PTR_SYSTEM_KEY_PREFIXES


def ptr_talents(prefix=''):
    condition = Q(**{prefix + 'use_ptr': True})
    for key in PTR_TALENT_PREFIXES:
        condition |= Q(**{prefix + 'system_key__startswith': key})
    return condition


def reference_branch(params):
    branch = params.get('branch', 'live')
    if branch not in ('live', 'ptr'):
        raise Http404('游戏分支不存在')
    return branch == 'ptr'


def reference_catalog(*, use_ptr=False, public_only=True, project_talent_titles=True, include_talent_codes=True,
                      published_spec_key=None, timings=None):
    """读取目录；页面可延后标题投影，或只读取一个已公开专精。"""
    with measure_stage(timings, 'catalog_setup', database=False):
        groups, by_key = reference_spec_catalog()
    querysets = {
        'profiles': SimcProfile.objects.filter(is_active=True, user_id__isnull=True).values(
            'id', 'name', 'spec', 'class_name', 'system_key', 'source', 'version', 'profile_set', 'use_ptr', 'sync_version',
        ),
        'talents': SimcTalentString.objects.filter(
            is_active=True, is_selectable=True,
        ).values('id', 'name', 'spec', 'system_key', 'default_apl_id', 'hero_talent_names', 'is_system', 'use_ptr',
                 *(['talent'] if include_talent_codes else [])),
        'apls': SimcApl.objects.filter(
            is_active=True, is_selectable=True, is_system=True, owner_user_id__isnull=True,
        ).values('id', 'name', 'spec', 'class_name', 'source'),
    }
    talent_filter = ptr_talents()
    apl_filter = Q(source__in=SimcApl.PTR_SOURCES)
    querysets['profiles'] = querysets['profiles'].filter(use_ptr=use_ptr)
    querysets['talents'] = querysets['talents'].filter(talent_filter if use_ptr else ~talent_filter)
    querysets['apls'] = querysets['apls'].filter(apl_filter if use_ptr else ~apl_filter)
    allowed = {}
    if timings is not None:
        timings.ensure_initial_connection()
    join_publications = public_only and not project_talent_titles
    if join_publications:
        filters = {'simcreferencepublication__is_published': True, 'simcreferencepublication__use_ptr': use_ptr}
        if published_spec_key is not None:
            filters['simcreferencepublication__spec_key'] = published_spec_key
    elif public_only:
        published = SimcReferencePublication.objects.filter(is_published=True, use_ptr=use_ptr)
        if published_spec_key is not None:
            published = published.filter(spec_key=published_spec_key)
        for kind in querysets:
            allowed[kind] = {}
            for spec_key, resource_id in published.values_list('spec_key', f'{kind}__pk'):
                allowed[kind].setdefault(spec_key, set()).add(resource_id)
            querysets[kind] = querysets[kind].filter(pk__in=published.values_list(f'{kind}__pk', flat=True))
    for kind, queryset in querysets.items():
        with measure_stage(timings, f'{kind}_read'):
            if join_publications:
                queryset = queryset.filter(**filters).annotate(
                    publication_spec_key=F('simcreferencepublication__spec_key'),
                )
            resources = list(queryset.order_by('name', 'id'))
        with measure_stage(timings, f'{kind}_project', database=kind == 'talents' and project_talent_titles):
            if kind == 'talents' and project_talent_titles:
                apply_talent_display_names(resources)
            for resource in resources:
                key = canonical_simc_profile_key(resource['spec'], resource.get('class_name', ''))
                if join_publications:
                    # 专精发布键唯一，中间表也约束了同一绑定。只认资源自身专精的发布。
                    if resource.pop('publication_spec_key') != key:
                        continue
                elif public_only and resource['id'] not in allowed[kind].get(key, ()):
                    continue
                if key in by_key:
                    by_key[key][kind].append(resource)
    if use_ptr and public_only and 'demonhunter_devourer' in by_key:
        # 816 缺少前置，保留旧报告与绑定，发布合规替代后从可选项移出。
        devourer = by_key['demonhunter_devourer']
        if any(r['id'] == 816 for r in devourer['talents']):
            if any((r['system_key'] or '').startswith((plans.PLAN, plans.LEGACY)) for r in devourer['talents']):
                devourer['talents'] = [r for r in devourer['talents'] if r['id'] != 816]
    for row in by_key.values():
        row['has_data'] = any(row[kind] for kind in querysets)
    return groups, by_key


def _select(rows, raw_id, preferred_id=None):
    if raw_id:
        if not raw_id.isascii() or not raw_id.isdigit():
            raise Http404('资料不存在')
        selected = next((row for row in rows if str(row['id']) == raw_id), None)
        if selected is None:
            raise Http404('资料不存在')
        return selected
    return next((row for row in rows if row['id'] == preferred_id), rows[0] if rows else None)


_GUIDE_PURPOSES = (
    (r'\bsingle[- ]target\b', '单体'),
    (r'\braid\b', '团本'),
    (r'\b(?:beginner(?:[- ]friendly)?|starter)\b', '入门'),
    (r'\bassist\b', '战斗助手'),
    (r'\bdelves?\b', '地下堡'),
)


def _guide_caption(label, hero, spec_key):
    # 只清理冻结标题，不用当前攻略覆盖历史来源或重新推断用途。
    label = talent_display_name({'name': label})
    spec = spec_key.partition('_')[2].replace('_', ' ')
    pieces = []
    for part in label.split('·'):
        # 冻结来源可能在导入摘要后又附加了构建说明。
        if re.fullmatch(r'[0-9a-f]{8}(?:[0-9a-f]{56})?', part.strip(), re.I):
            continue
        text = _without_heroes(part.strip(), [hero])
        if '[Icy Veins]' in label:
            text = text.removeprefix(hero).strip()
        if spec:
            text = re.sub(r'^' + re.escape(spec) + r'\s+', '', text, flags=re.I)
        for pattern, term in _GUIDE_PURPOSES:
            text = re.sub(pattern, term, text, flags=re.I)
        text = re.sub(r'\s+(?:build|talents?)$', '', text, flags=re.I)
        if text:
            pieces.append(text)
    return ' · '.join(pieces)


def _recommendation_caption(pick, spec_key):
    """前台只展示胜者来源，不传递批次诊断和执行环境。"""
    decision = pick['result__selection']
    hero = decision['hero']
    label = decision['source']['label']
    if not hero:
        return label
    if label.startswith('世界之核 PTR · '):
        return f'{hero} · 世界之核'
    if label.startswith('PTR 限时 +'):
        return f"{hero} · {label.split(' · ')[0]}"
    if label.startswith('站内统计 · ') and '个场地合计' in label:
        return f'{hero} · 站内统计'
    if label.removeprefix('原方案 · ').startswith(('[Icy Veins]', '[Maxroll]')):
        label = _guide_caption(label, hero, spec_key)
    elif not decision['source'].get('statistical') and not decision['source'].get('report'):
        label = label.replace(hero, '').replace(spec_key, '')
    title, separator, suffix = label.rpartition(' - ')
    if separator and suffix and hero.startswith(suffix):
        label = title
    parts = [part.strip() for part in label.split('·') if part.strip()]
    if len(decision.get('finalists', [])) == 1 and pick['talent_id'] == decision['baseline']:
        if parts and parts[0] == '原方案':
            parts.pop(0)
        parts.append('仅原方案可用')
    return ' · '.join([hero, *parts])


def reference_context(params, *, timings=None, use_cache=False):
    from botend.services.simc_reference_simulations import public_results
    def mark(stage):
        if timings is not None:
            timings.mark(stage)

    use_ptr = reference_branch(params)
    section = params.get('view') or 'reference-talents'
    if section not in ('reference-talents', 'reference-equipment', 'reference-apl'):
        raise Http404('资料章节不存在')
    with (timings.catalog_measurement() if timings is not None else nullcontext()) as catalog_timings:
        groups, specs = reference_catalog(use_ptr=use_ptr, project_talent_titles=False, include_talent_codes=False, timings=catalog_timings)
    mark('catalog')
    key = params.get('spec') or next(
        (key for key, row in specs.items() if row['has_data']), next(iter(specs)),
    )
    if key not in specs:
        raise Http404('专精不存在')
    spec = dict(specs[key])
    talent_ids = [row['id'] for row in spec['talents']]
    codes = dict(SimcTalentString.objects.filter(pk__in=talent_ids).values_list('pk', 'talent'))
    titles = {}
    from .simc_reference_rankings import _read_queryset
    for row in _read_queryset(use_ptr=use_ptr).filter(talent_id__in=talent_ids).exclude(
            talent_display_name='').order_by('-updated_at', '-pk').values('talent_id', 'talent_display_name'):
        titles.setdefault(row['talent_id'], row['talent_display_name'])
    for row in spec['talents']:
        row['talent'] = codes.get(row['id'], '')
        if row['id'] in titles and not (use_ptr and (row['system_key'] or '').startswith(SimcTalentString.PTR_SYSTEM_KEY_PREFIXES)):
            row['display_name'] = titles[row['id']]
    apply_talent_display_names([row for row in spec['talents'] if not row.get('display_name')])
    mark('talent_titles')
    heroes = hero_selection(params, spec)
    stable_key = f'simc_upstream:{key}'
    profile_default = next((r['id'] for r in spec['profiles'] if r['system_key'] == stable_key), None)
    talent_default = next((r['id'] for r in spec['talents'] if r['system_key'] == stable_key), None)
    if use_ptr:
        profile_default = next((r['id'] for r in spec['profiles'] if r['source'] == SimcProfile.SOURCE_PTR_PREPARED), None)
        profile_row_version = next((r.get('sync_version') for r in spec['profiles'] if r['id'] == profile_default), None)
        defaults = [r for r in spec['talents'] if plans.eligible_default(r['system_key'], profile_row_version)]
        talent_default = next((r['id'] for r in defaults
                               if (r['system_key'] or '').startswith(SimcTalentString.PTR_PREPARED_PREFIX)), None)
    profile_row = _select(spec['profiles'], params.get('profile', ''), profile_default)
    selectable = defaults if use_ptr and not params.get('talent') else spec['talents']
    talent_row = _select(selectable, params.get('talent', ''), talent_default)
    profile = SimcProfile.objects.filter(
        pk=profile_row['id'], is_active=True, use_ptr=use_ptr, user_id__isnull=True,
        simcreferencepublication__spec_key=key, simcreferencepublication__is_published=True,
        simcreferencepublication__use_ptr=use_ptr,
    ).first() if profile_row else None
    talent_version = WowTalentVersion.objects.filter(
        is_active=True, branch='ptr' if use_ptr else 'retail',
    ).order_by('-is_default_simulator', '-updated_at', '-id').first()
    spec['talents'], cached_displays = filter_talent_rows(spec['talents'], heroes['ids'], spec, talent_version)
    if heroes['ids']:
        preserved_id = talent_row['id'] if talent_row and talent_row in spec['talents'] else talent_default
        filtered = [r for r in spec['talents'] if r in selectable]
        talent_row = _select(filtered, '', preserved_id)
    manual = bool(params.get('talent'))
    target = params.get('targets', '')
    from botend.models import SimcReferenceSimulationScenario
    enabled = SimcReferenceSimulationScenario.objects.filter(
        settings__use_ptr=use_ptr, is_enabled=True,
    ).order_by('display_order', 'pk').values_list('simulation_params__desired_targets', flat=True)
    targets = list(dict.fromkeys(enabled)) or [1, 8]
    if target and target not in {str(n) for n in targets}:
        raise Http404('模拟场景不存在')
    scenario = params.get('scenario', '')
    choices = _read_queryset(use_ptr=use_ptr).filter(spec_key=key, profile=profile,
                                      talent_id__in=[r['id'] for r in spec['talents']]).exclude(
        recommended_revision='').order_by()
    explicit = params.get('apl')
    dedicated = explicit and not any(str(r['id']) == explicit for r in spec['apls'])
    if explicit and not dedicated:
        choices = choices.filter(apl_id=_select(spec['apls'], explicit)['id'])
    if manual and talent_row:
        choices = choices.filter(talent_id=talent_row['id'])
    recommendations = list(choices.values('scenario_id', 'scenario__simulation_params', 'talent_id',
                                           'apl_id', 'apl__source', 'result_id', 'result__dps', 'result__selection'))
    if dedicated:
        recommendations = [r for r in recommendations if str(r['apl_id']) == explicit
                           and r['apl__source'] in SimcApl.RESULT_SOURCES
                           and (not manual or str(r['talent_id']) == params['talent'])]
    recommendations.sort(key=lambda r: (r['scenario__simulation_params']['desired_targets'], -r['result__dps'], r['result_id']))
    pick = next((r for r in recommendations
                 if (not scenario or str(r['scenario_id']) == scenario)
                 and (not target or str(r['scenario__simulation_params']['desired_targets']) == target)), None)
    if dedicated and not pick:
        raise Http404('方案专用 APL 不匹配')
    if pick and not manual:
        talent_row = _select(spec['talents'], str(pick['talent_id']))
        target = str(pick['scenario__simulation_params']['desired_targets'])
    elif not manual and recommendations and (target or scenario):
        # 同树只有另一个场景已发布时，优先回到该批次的原方案。
        baseline = recommendations[0]['result__selection']['baseline']
        talent_row = _select(spec['talents'], '', baseline)
    # 天赋显式绑定的默认 APL 不可用时，不冒充继承了其他 APL。
    linked_apl_id = talent_row['default_apl_id'] if talent_row else None
    preferred = SimcApl.SOURCE_PTR_PREPARED if use_ptr else SimcApl.SOURCE_SIMC_UPSTREAM
    upstream_apls = [r for r in spec['apls'] if r['source'] == preferred]
    default_apl_id = linked_apl_id or (upstream_apls[0]['id'] if len(upstream_apls) == 1 else None)
    if default_apl_id is None and len(spec['apls']) == 1:
        default_apl_id = spec['apls'][0]['id']
    apl_missing = bool(linked_apl_id and not any(r['id'] == linked_apl_id for r in spec['apls']))
    scoped = None
    if pick and pick['apl__source'] in SimcApl.RESULT_SOURCES:
        scoped = choices.get(result_id=pick['result_id'], apl_id=pick['apl_id'])
    if scoped:
        from .simc_reference_rankings import entry_apl_name
        label = entry_apl_name(scoped)
        spec = dict(spec, apls=[*spec['apls'], dict(id=scoped.apl_id, name=label,
                                                   source=scoped.apl.source, spec=key)])
        apl_row = spec['apls'][-1]
    elif pick and not manual:
        apl_row = _select(spec['apls'], str(pick['apl_id']))
    elif params.get('apl') or default_apl_id and not apl_missing:
        apl_row = _select(spec['apls'], params.get('apl', ''), default_apl_id)
    else:
        apl_row = None

    # 再次约束可见性，避免目录读取后资源被停用或转为个人资源。
    talent = SimcTalentString.objects.filter(
        pk=talent_row['id'], is_active=True, is_selectable=True,
        simcreferencepublication__spec_key=key, simcreferencepublication__is_published=True,
        simcreferencepublication__use_ptr=use_ptr,
    ).first() if talent_row else None
    apl = scoped.apl if scoped else SimcApl.objects.filter(
        pk=apl_row['id'], is_active=True, is_selectable=True,
        is_system=True, owner_user_id__isnull=True,
        simcreferencepublication__spec_key=key, simcreferencepublication__is_published=True,
        simcreferencepublication__use_ptr=use_ptr,
    ).first() if apl_row else None
    if talent and talent.is_ptr != use_ptr:
        raise Http404('天赋分支已变更')
    if apl and (apl.source in SimcApl.PTR_SOURCES) != use_ptr:
        raise Http404('APL 分支已变更')
    if apl and apl.source == SimcApl.SOURCE_PTR_PREPARED:
        if not talent:
            apl, apl_missing = None, True
        else:
            apl.content = apl.content_for_talent(talent.talent)
    from .simc_5ed import is_reference
    managed = (use_ptr and pick and is_reference(pick['result__selection']) and apl and talent
               and apl.pk == pick['apl_id'] and talent.pk == pick['talent_id'])
    if managed:
        apl.content = choices.get(result_id=pick['result_id']).result.task.apl_version.payload['content']
    mark('selection')
    detail = {}
    equipment_code = ''
    if profile and section == 'reference-equipment':
        from simc_equipment_control import SLOTS
        allowed_keys = set(SLOTS) | {key.lower() for key in CLASS_CN} | {
            'spec', 'race', 'level', 'role', 'position', 'professions', 'food', 'flask', 'potion',
            'augmentation', 'temporary_enchant', 'main_hand', 'off_hand',
        }
        equipment_code = '\n'.join(line for line in profile.player_equipment.splitlines()
                                   if line.partition('=')[0].strip().lower() in allowed_keys)
        detail = build_player_config_detail(
            use_ptr=use_ptr,
            mode=profile.player_config_mode, spec=profile.spec,
            player_equipment=profile.player_equipment, talent=talent.talent if talent else '',
            battlenet_region=profile.battlenet_region, battlenet_realm=profile.battlenet_realm,
            battlenet_character=profile.battlenet_character,
            **{field: getattr(profile, field) for field in (
                'gear_strength', 'gear_crit', 'gear_haste', 'gear_mastery', 'gear_versatility',
            )},
        )
    mark('equipment')
    # 装备中的内嵌天赋不具有发布授权，不能作为未勾选天赋的回退来源。
    if detail and not talent:
        detail['talents'] = {'build_code': ''}
    talent_code = talent.talent if talent else ''
    tree_display = cached_displays.get(talent.id) if talent else None
    if tree_display is None and section == 'reference-talents':
        tree_display = reference_trees(talent_code, spec, talent_version, use_cache=use_cache)
    tree_display = tree_display or {'trees': []}
    if heroes['ids'] and not talent and not tree_hero_ids(tree_display) & heroes['ids']:
        talent_code = ''
        tree_display = {'trees': [], 'message': '暂无符合所选英雄天赋的天赋方案。'}
    tree_display = filter_tree_panels(tree_display, heroes['ids'])
    mark('talent_tree')
    class_key, spec_key = key.split('_', 1)
    apl_context = {}
    if apl and section == 'reference-apl':
        from botend.models import SimcSkillDamageSnapshot
        build = apl.validation_game_build
        if not build:
            build = SimcSkillDamageSnapshot.objects.filter(
                data_branch='ptr' if use_ptr else 'retail', status='succeeded',
            ).order_by('-completed_at', '-pk').values_list('game_build', flat=True).first()
        apl_context = dict(game_build=build or '', simc_revision=apl.validation_revision or apl.sync_version)
        if managed:
            identity = pick['result__selection']['identity']
            apl_context = dict(game_build=identity['build'], simc_revision=identity['revision'])
    if section == 'reference-apl' and apl and apl.content:
        hero_option_ids = [int(o['id']) for o in heroes['options']]
        def _build_apl_display():
            return readable_apl(apl.content, display_symbols(
                class_key, spec_key, talent_version, source=apl.content,
                branch='ptr' if use_ptr else 'retail', **apl_context,
            ), hero_id=heroes['apl_id'], hero_ids=hero_option_ids)
        if use_cache:
            tv_stamp = (
                f"{talent_version.pk}:{talent_version.updated_at.timestamp()}"
                if talent_version and talent_version.updated_at else str(getattr(talent_version, 'pk', ''))
            )
            apl_digest = cache_digest(
                'apl_v1', 'ptr' if use_ptr else 'retail', class_key, spec_key, tv_stamp,
                apl_context.get('game_build', ''), apl_context.get('simc_revision', ''),
                heroes['apl_id'], ','.join(str(x) for x in hero_option_ids), apl.content,
            )
            apl_display, _hit = get_or_build_shared('apl', apl_digest, _build_apl_display, ttl=1800)
        else:
            apl_display = _build_apl_display()
    else:
        apl_display = {'groups': [], 'unsupported': [], 'count': 0}
    mark('apl')
    overrides = []
    if profile:
        for field, label in (
            ('gear_strength', '力量'), ('gear_crit', '暴击'), ('gear_haste', '急速'),
            ('gear_mastery', '精通'), ('gear_versatility', '全能'),
        ):
            if getattr(profile, field) is not None:
                overrides.append({'label': label, 'value': getattr(profile, field)})
    simulation_results = public_results(key, profile, talent, apl)
    if target or scenario:
        simulation_results = [r for r in simulation_results
                              if (not target or str(r['desired_targets']) == target)
                              and (not scenario or str(r['scenario_id']) == scenario)
                              and (manual or not pick or r['result_id'] == pick['result_id'])]
    if pick and not any(r['result_id'] == pick['result_id'] for r in simulation_results):
        pick = None
    if use_ptr and talent:
        spec['talents'] = plans.choices(spec['talents'], talent.pk, talent_version, public=True)
        if pick and is_reference(pick['result__selection']):
            from .simc_reference_rankings import _ranking_hero
            hero = _ranking_hero(talent.hero_talent_names)
            pick = {**pick, 'result__selection': {**pick['result__selection'], 'hero': hero,
                    'source': {'label': talent_row['display_name']}}}
        elif pick and pick['result__selection']['source'].get('release71601'):
            pick = {**pick, 'result__selection': {**pick['result__selection'], 'source': {
                'label': talent_row['display_name']}}}
    mark('results')
    from urllib.parse import urlencode
    selected_params = {'spec': key}
    if use_ptr:
        selected_params['branch'] = 'ptr'
    for name, resource in (('profile', profile), ('talent', talent), ('apl', apl)):
        if resource:
            selected_params[name] = resource.pk
    if heroes['ids']:
        selected_params['hero'] = sorted(heroes['ids'])
    if heroes['apl_value']:
        selected_params['apl_hero'] = heroes['apl_value']
    if params.get('scenario'):
        selected_params['scenario'] = params.get('scenario')
    if target:
        selected_params['targets'] = target
    if not manual:
        selected_params.pop('talent', None)
    scene_params = dict(selected_params, view=section)
    scene_params.pop('scenario', None)
    if scoped:
        scene_params.pop('apl', None)
    if not params.get('apl') and not manual:
        scene_params.pop('apl', None)
        selected_params.pop('apl', None)
    labels = {1: '单体', 5: '五目标', 8: '八目标'}
    switches = [dict(label=labels.get(n, f'{n}目标'), active=str(n) == target or any(
        r['desired_targets'] == n for r in simulation_results if scenario),
        url='?' + urlencode(dict(scene_params, targets=n), doseq=True))
        for n in targets]
    scene_params.pop('targets', None)
    restore = '?' + urlencode(scene_params, doseq=True)
    scene_params.pop('talent', None)
    scene_params.pop('apl', None)
    if target:
        scene_params['targets'] = target
    section_urls = {name: '?' + urlencode(dict(selected_params, view=name), doseq=True) + '#' + name
                    for name in ('reference-talents', 'reference-equipment', 'reference-apl')}
    equipment = equipment_display(detail)
    combat = [row for row in equipment if row['slot'] not in ('shirt', 'tabard')]
    levels = [row.get('item_level') for row in combat]
    if use_ptr and profile and profile.source == SimcProfile.SOURCE_PTR_PREPARED and section != 'reference-equipment':
        # 其余章节仅读已载入的装备串，不触发物品目录和说明查询。
        from botend.services.simc_ptr_inputs import _equipment_slots
        try:
            levels = [level for _, level in _equipment_slots(profile.player_equipment).values()]
        except ValueError:
            levels = []
    return {
        'combat_slots': len(combat),
        'average_level': round(sum(levels) / len(levels), 1) if levels and all(levels) else None,
        'use_ptr': use_ptr, 'active_section': section, 'section_urls': {key.replace('-', '_'): value for key, value in section_urls.items()},
        'canonical_query': urlencode(dict(selected_params, view=section), doseq=True),
        'spec_groups': groups, 'selected_spec': spec,
        'heroes': heroes,
        'profile': profile, 'talent': talent, 'apl': apl, 'player_detail': detail,
        'equipment_code': equipment_code,
        'talent_code': talent_code, 'talent_version': talent_version.key if talent_version else '',
        'talent_display': tree_display, 'equipment_rows': equipment,
        'apl_display': apl_display,
        'apl_missing': apl_missing, 'apl_is_default': bool(apl and apl.id == default_apl_id),
        'apl_scene_label': labels.get(pick['scenario__simulation_params']['desired_targets'])
        if scoped and pick and not params.get('apl') else None,
        'attribute_overrides': overrides,
        'simulation_results': simulation_results,
        'scene_switches': switches, 'scene_target': target, 'manual_choice': manual,
        'scene_restore': restore, 'scene_auto': '?' + urlencode(scene_params, doseq=True),
        'recommendation': _recommendation_caption(pick, key) if pick else None,
        'source_detail': pick['result__selection']['source']['label'] if pick and talent and
                         (talent.system_key or '').startswith(SimcTalentString.SCENE_PREFIXES) else '',
        'scene_filtered': bool(target or scenario),
    }

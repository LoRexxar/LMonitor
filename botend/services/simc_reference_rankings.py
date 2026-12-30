"""当前公开组合的双维度排名；同路由、同条件，单体与多目标分别比较。"""

import math
from collections import defaultdict
from types import SimpleNamespace
from functools import lru_cache
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.http import Http404
from django.db.models import Case, Exists, F, IntegerField, OuterRef, Q, Value, When

from botend.constants.wow import specialization_catalog, SPEC_ROLE
from botend.constants.hero_talents import HERO_SUBTREE_ID_TO_NAME, hero_subtree_name_zh, HERO_SUBTREE_NAME_ZH, normalize_hero_subtree_names_zh
from botend.models import SimulationRun, SimcApl, SimcReferencePublication, SimcReferenceRankingEntry
from botend.services.simc_player_config import canonical_simc_profile_key
from botend.services.simc_scenario_display import scenario_label, scheme_apl_name
from botend.services.simc_reference_ranking_index import comparison_key
from botend.services.simc_reference_simulations import active_scenarios, scenario_simulation_params


ROLE_LABELS = {'dps': '输出', 'tank': '坦克', 'healer': '治疗', 'unknown': '未识别'}


@lru_cache(maxsize=1)
def _spec_metadata():
    """Local authoritative labels/icons/roles; never load the resource catalog."""
    metadata = {}
    for spec in specialization_catalog():
        key = canonical_simc_profile_key(
            'beast_mastery' if spec['spec_name'] == 'BeastMastery' else spec['spec_name'].lower(),
            spec['class_name'],
        )
        if key:
            role = SPEC_ROLE.get((spec['class_name'], spec['spec_name']), 'unknown')
            metadata[key] = dict(spec=spec['label'], icon=spec['icon'], role=role,
                                 role_label=ROLE_LABELS[role])
    return metadata


def ranking_spec_metadata(spec_key):
    return dict(_spec_metadata().get(spec_key, dict(
        spec=spec_key, icon='', role='unknown', role_label=ROLE_LABELS['unknown'],
    )))


def validate_ranking_role(role):
    if role is not None and role not in ROLE_LABELS:
        raise Http404('排行榜职责不存在')
    return role


def ranking_role_url(url, role):
    """Retain the original path, query identities and fragment when adding role."""
    validate_ranking_role(role)
    if not url or role is None:
        return url
    parts = urlsplit(url)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != 'role']
    return urlunsplit(parts._replace(query=urlencode(query + [('role', role)])))


def apply_ranking_role(board, role, path):
    """Pure projection: one role per page, while retaining the anchor card."""
    validate_ranking_role(role)
    entries = board.get('entries', [])
    current = board.get('current')
    present = {entry['role'] for entry in entries}
    if role is None:
        role = next((key for key in ROLE_LABELS if key in present), 'dps')
        if 'dps' not in present and current and not board.get('admin_ranking'):
            role = current['role']
    board.update(
        entries=[entry for entry in entries if entry['role'] == role],
        selected_role=role, role_label=ROLE_LABELS[role],
        role_options=[dict(label=label, url=ranking_role_url(path, key), selected=key == role)
                      for key, label in ROLE_LABELS.items() if key != 'unknown' or key in present or key == role],
        current_in_ranking=bool(current and current['role'] == role and
                                any(entry['is_current'] for entry in entries)),
    )
    board['empty_ranking'] = not board['entries']
    best = max((row['dps'] for row in board['entries']), default=0)
    for row in board['entries']:
        row['relative_dps'] = f"{100 * row['dps'] / best:.1f}" if best > 0 else '0.0'
    for name in ('scope_options', 'scene_options', 'settings_options'):
        board[name] = [dict(option, url=ranking_role_url(option.get('url'), role))
                       for option in board.get(name, [])]
    if board.get('module_rankings_url'):
        board['module_rankings_url'] = ranking_role_url(board['module_rankings_url'], role)
    return board


def _read_queryset(*, archived_id=None, use_ptr=None, archived_single=False):
    entries = _authorized_entries(archived_id=archived_id, use_ptr=use_ptr, archived_single=archived_single)
    if archived_id is not None:
        return entries
    return _current_entries(entries)


def _current_entries(entries):
    return entries.filter(result__scheme_trial__published=True,
        result__scheme_trial__version__slot__current_id=F('result_id'),
        result__scheme_trial__version__slot__scene_id=F('scenario_id'),
        result__scheme_trial__version__slot__scheme__config_id=F('config_id')).annotate(
            scheme_number=F('result__scheme_trial__version__number'))


def _authorized_entries(*, archived_id=None, use_ptr=None, archived_single=False):
    """Read only index identities, names and the result's authoritative facts.

    Currentness is maintained by writers. No frozen input, resource payload,
    binary version or player/tooltip resolution belongs on this path.
    """
    from botend.services.simc_reference import ptr_talents
    ptr_code = ptr_talents('talent__')
    ptr_apl = Q(apl__source__in=SimcApl.PTR_SOURCES)
    publication = SimcReferencePublication.objects.filter(
        use_ptr=OuterRef('config__use_ptr'),
        is_published=True, spec_key=OuterRef('spec_key'),
        profiles=OuterRef('profile_id'), talents=OuterRef('talent_id'), apls=OuterRef('apl_id'),
    )
    # 已发布的版本取自验收后的索引。节点维护和其他模块的升级不应撤回已发布成绩。
    runs = SimulationRun.objects.filter(task_id=OuterRef('result__task_id')).order_by()
    from .simc_warlock9 import local_filter
    verified = runs.filter(status='completed', lease_agent_id=OuterRef('recommended_agent_id'))
    from .simc_single_apl import scoped_filter
    allowed = Q(Exists(publication), apl__is_selectable=True)
    if archived_id is None and use_ptr is not False:
        allowed |= scoped_filter()
    elif archived_single and use_ptr and archived_id:
        allowed = scoped_filter(archived_id)
    if archived_id is None:
        from .simc_scheme_publication import managed_filter
        allowed |= managed_filter()
    verified_run = Q(Exists(verified))
    if use_ptr is not False:
        verified_run |= local_filter()
    return SimcReferenceRankingEntry.objects.filter(
        Q(recommended_revision='') | (
            Q(result__task__current_status=2, result__task__is_active=True)
            & ~Q(recommended_sha256='') & ~Q(recommended_build='')
            & verified_run & ~Exists(runs[1:])),
        allowed,
        (Q(config__use_ptr=True) & ptr_code & ptr_apl) | (Q(config__use_ptr=False) & ~ptr_code & ~ptr_apl),
        **({} if use_ptr is None else {'config__use_ptr': use_ptr}),
        **({'is_current': True} if archived_id is None else {'result_id': archived_id}),
        config__settings__is_enabled=True,
        config__settings__use_ptr=F('config__use_ptr'),
        config__settings__backend__is_active=True,
        config__settings__template__is_active=True,
        config__settings__template__is_selectable=True,
        config__settings__template__owner_user_id__isnull=True,
        config__settings__template__spec__in=('default', 'all', '*'),
        scenario__is_enabled=True, scenario__settings_id=F('config__settings_id'),
        profile__is_active=True, profile__user_id__isnull=True,
        profile__use_ptr=F('config__use_ptr'),
        talent__is_active=True, talent__is_selectable=True,
        apl__is_active=True,
        apl__owner_user_id__isnull=True, apl__is_system=True,
        result__status='completed', result__dps__gt=0,
    ).select_related('config', 'scenario', 'profile', 'talent', 'apl', 'result').only(
        'id', 'comparison_key', 'talent_display_name', 'config_id', 'scenario_id', 'profile_id', 'talent_id', 'apl_id', 'result_id',
        'config__id', 'config__spec_key', 'config__use_ptr', 'config__settings_id',
        'scenario__id', 'scenario__settings_id', 'scenario__name', 'scenario__simulation_params',
        'profile__id', 'profile__name', 'talent__id', 'talent__name', 'talent__is_system', 'talent__system_key', 'talent__talent', 'talent__hero_talent_names', 'apl__id', 'apl__name', 'apl__source',
        'result__id', 'result__signature', 'result__dps', 'recommended_revision', 'recommended_sha256', 'recommended_build',
    )


def entry_apl_name(entry):
    number = getattr(entry, 'scheme_number', None)
    if not number or entry.apl.source not in SimcApl.RESULT_SOURCES:
        return entry.apl.name
    return scheme_apl_name(_ranking_hero(entry.talent.hero_talent_names),
                           entry.scenario.simulation_params.get('desired_targets'), number)


def _ranking_hero(names):
    heroes = normalize_hero_subtree_names_zh(names)
    return heroes[0] if len(heroes) == 1 and heroes[0] in HERO_SUBTREE_NAME_ZH.values() else ''


def _project(entry, params):
    from .simc_ptr_plans import title
    talent = entry.talent
    projected = title(entry.config.spec_key, talent.talent,
                      talent.hero_talent_names, talent.system_key, talent.name)
    return SimpleNamespace(
        recommended=bool(entry.recommended_revision), revision=(entry.recommended_revision, entry.recommended_sha256, entry.recommended_build),
        pk=entry.result_id, has_report=getattr(entry, 'has_report', None), signature=entry.result.signature, dps=entry.result.dps,
        config_id=entry.config_id, config=entry.config,
        profile_id=entry.profile_id, profile=entry.profile,
        talent_id=entry.talent_id, talent=entry.talent,
        talent_display_name=projected or entry.talent_display_name or entry.talent.name,
        hero=_ranking_hero(entry.talent.hero_talent_names),
        apl_id=entry.apl_id, apl=entry.apl, scheme_number=getattr(entry, 'scheme_number', None),
        current_scenario=entry.scenario, snapshot={'simulation_params': params},
    )


def _current_cohorts(config, *, positions_only=False):
    """Current indexed results, separated by every comparable scene parameter."""
    if not config.backend_id or not config.template_id or not config.is_enabled:
        return []
    scenes = {}
    for scene in active_scenarios(config):
        try:
            params = scenario_simulation_params(scene)
            key = comparison_key(config, params)
        except ValueError:
            continue
        scenes.setdefault(key, []).append(params)
    # Ambiguous identical scenarios were never valid snapshot matches.
    keys = [key for key, matches in scenes.items() if len(matches) == 1]
    if not keys:
        return []
    cohorts = defaultdict(list)
    entries = _read_queryset(use_ptr=config.use_ptr).filter(
        comparison_key__in=keys,
        config__settings__backend_id=config.backend_id,
    )
    if positions_only:
        rows = entries.values_list(
            'comparison_key', 'result_id', 'result__signature', 'result__dps',
            'config_id', 'config__spec_key', 'profile_id', 'talent_id', 'apl_id', 'talent__hero_talent_names',
            'recommended_revision', 'recommended_sha256', 'recommended_build',
        )
        for key, pk, signature, dps, config_id, spec_key, profile_id, talent_id, apl_id, heroes, revision, digest, build in rows.iterator(chunk_size=1000):
            if math.isfinite(dps):
                cohorts[key].append(SimpleNamespace(
                    pk=pk, signature=signature, dps=dps, recommended=bool(revision), revision=(revision, digest, build),
                    config_id=config_id, config=SimpleNamespace(spec_key=spec_key),
                    profile_id=profile_id, talent_id=talent_id, apl_id=apl_id, hero=_ranking_hero(heroes),
                ))
    else:
        for entry in entries:
            if math.isfinite(entry.result.dps):
                cohorts[entry.comparison_key].append(_project(entry, scenes[entry.comparison_key][0]))
    return [group for key in keys for group in _comparable_groups(cohorts[key])]


def _comparable_groups(rows):
    # 未择优的公开组合留在同场景榜，已知二进制不同的优胜分别比较。
    original = []
    from .simc_warlock9 import group_keys
    from simc_patches.variants.enhancement125 import variant
    approved = group_keys(rows)
    engines = defaultdict(list)
    for row in rows:
        if row.recommended:
            if row.revision[1] == variant.BINARY:
                if row.pk not in approved:
                    continue
                row.frequency_estimate = True
            engines[approved.get(row.pk, row.revision)].append(row)
        else:
            original.append(row)
    if not engines:
        return [original] if original else []
    # 兼容旧签名，默认摘要与反向查找均优先最近的可比组。
    return [original + group for group in sorted(engines.values(), key=lambda g: max(r.pk for r in g))]


def _hero_winners(rows):
    """每个专精、每棵英雄树保留一个最高 DPS 组合；同分按稳定的配置标识取舍。"""
    winners = {}
    replaced = {(r.config_id, r.profile_id, r.apl_id, r.hero) for r in rows if r.recommended}
    rows = [r for r in rows if r.recommended or (r.config_id, r.profile_id, r.apl_id, r.hero) not in replaced]
    for row in sorted(rows, key=lambda item: (-item.dps, item.config_id, item.profile_id,
                                             item.talent_id, item.apl_id, item.pk)):
        if row.hero:
            winners.setdefault((row.config.spec_key, row.hero), row)
    return list(winners.values())


def _positions(rows):
    """按职责分别计算竞赛排名，摘要与榜单使用完全相同的并列规则。"""
    positions, counts, previous = {}, defaultdict(int), {}
    for row in sorted(rows, key=lambda item: (-item.dps, item.pk)):
        role = ranking_spec_metadata(row.config.spec_key)['role']
        counts[role] += 1
        last_dps, last_rank = previous.get(role, (None, 0))
        rank = last_rank if row.dps == last_dps else counts[role]
        previous[role] = row.dps, rank
        positions[row.pk] = rank
    return positions, counts


def _cohort_rankings(cohorts):
    """同一批索引结果同时生成 DPS 和名次，避免重复读取。"""
    rankings = {}
    for rows in cohorts:
        by_spec = defaultdict(list)
        overall_positions, overall_counts = _positions(_hero_winners(rows))
        for row in rows:
            by_spec[row.config.spec_key].append(row)
        for group in by_spec.values():
            spec_positions, _ = _positions(group)
            for row in group:
                role = ranking_spec_metadata(row.config.spec_key)['role']
                rankings[(row.config_id, row.signature)] = dict(
                    overall_rank=overall_positions.get(row.pk), overall_total=overall_counts[role],
                    spec_rank=spec_positions[row.pk], spec_total=len(group),
                )
    return rankings


def current_rankings(config):
    """两个维度的名次摘要，与完整榜单共用候选和排序规则。"""
    return _cohort_rankings(_current_cohorts(config, positions_only=True))


def _scenario_conditions(params, build=''):
    """按已核验的场景展示，职业默认增益随参榜职业变化。"""
    from botend.services.simc_composer import SIMC_RAID_BUFF_VALUES

    selected = set(params['raid_buffs'])
    if selected == set(SIMC_RAID_BUFF_VALUES):
        buffs = '全团队增益'
    elif selected == {'bloodlust'}:
        buffs = '嗜血 / 英勇及职业默认增益' if params['use_class_raid_buff'] else '嗜血 / 英勇'
    elif params['use_class_raid_buff']:
        buffs = '部分团队增益及职业默认增益' if selected else '仅职业默认增益'
    else:
        buffs = '部分团队增益' if selected else '无团队增益'
    if build:
        buffs += ' · 模拟构建 ' + build
    if params['fight_style'] == 'Patchwerk':
        return ('固定时长站桩' if not params['vary_combat_length'] else '站桩') + ' · ' + buffs
    return buffs


def _issue_scope(row):
    revision, digest, build = getattr(row, 'revision', ('', '', ''))
    return [row.pk, row.config.spec_key, row.config.use_ptr, row.hero,
            row.snapshot['simulation_params']['desired_targets'], build, revision, digest]


def configuration_results(config, profile_id, talent_id, apl_id):
    """配置页仅消费现行索引，不重建输入或扫描历史结果 JSON。"""
    cohorts = _current_cohorts(config)
    rankings = _cohort_rankings(cohorts)
    results = {}
    for rows in cohorts:
        for row in rows:
            if (row.config_id, row.profile_id, row.talent_id, row.apl_id) != (
                    config.pk, profile_id, talent_id, apl_id):
                continue
            scene = row.current_scenario
            params = row.snapshot['simulation_params']
            results[row.pk] = dict(params, frequency_estimate=getattr(row, 'frequency_estimate', False), issue_scope=_issue_scope(row), result_id=row.pk, dps=row.dps, ranking=rankings[(row.config_id, row.signature)],
                config_id=row.config_id, signature=row.signature, scenario_id=scene.pk,
                spec_key=config.spec_key, profile_id=profile_id, talent_id=talent_id, apl_id=apl_id,
                ranking_role=ranking_spec_metadata(config.spec_key)['role'],
                scenario_name=scene.name, name=scene.name, scenario_conditions=_scenario_conditions(params, row.revision[2]),
                targets=params['desired_targets'], duration=params['max_time'])
    return list(results.values())


def _talent_link(row):
    from .simc_5ed import REV
    if not row.recommended or not row.hero or (
            row.revision[0] == REV and row.config.use_ptr and ranking_spec_metadata(row.config.spec_key)['role'] == 'tank'):
        return {'talent': row.talent_id}
    hero = next(sid for sid, name in HERO_SUBTREE_ID_TO_NAME.items() if hero_subtree_name_zh(name) == row.hero)
    return {'hero': hero, 'targets': row.snapshot['simulation_params']['desired_targets']}


def _row_labels(spec, hero, profile, talent, apl, *, system_targets=None):
    """表内已标明专精和英雄树，完整资源名仍用于详情和无障碍说明。"""
    cls, _, specialization = spec.partition(' · ')
    prefix = specialization + cls
    gear, rotation = profile, apl
    if specialization:
        for name in (prefix, 'PTR ' + prefix):
            if profile == name:
                gear = '标准'
            else:
                gear = gear.removeprefix(name + ' · ')
            rotation = rotation.removeprefix(name + ' · ')

    if gear.startswith('MID2 世界第一实战装备 · '):
        gear = '世界第一'

    source = ''
    for guide in ('Icy Veins', 'Maxroll'):
        if talent.startswith(f'[{guide}] '):
            source = guide
            talent = talent[len(guide) + 3:]
            break
    option = talent.removeprefix(hero + ' · ') if hero else talent
    if source:
        option = option.removeprefix(specialization + ' ').rstrip('（(')
        option = option.replace('单目标天赋', '单体')
        option = option.replace('团队副本', '团本').replace('单体目标', '单体').replace('单体天赋', '单体')
        option = option.replace('快速入门', '入门').replace('团本 · 单体', '单体')
        option = option.replace(' · 方案', ' #')
        if option == hero:
            option = ''
        option = ' · '.join(filter(None, (source, option)))
    elif option != talent:
        option = option.removeprefix('PTR ')
    if hero and talent in (hero + '单体', hero + '多目标', hero + '通用'):
        option = talent.removeprefix(hero)
    usage = {1: '单体', 8: '八目标'}.get(system_targets)
    if usage and hero and talent == f'{hero} · 站内模拟择优 · {usage}' and not source:
        option = '站内择优'
    return dict(profile=gear, talent=option or talent, apl=rotation)


def _ranked_entries(rows, anchor_pk=None):
    """One formatter for public contextual rankings and admin condition groups."""
    from django.urls import reverse
    from urllib.parse import urlencode
    entries = []
    from botend.models import SimcTaskArtifact
    rows = list(rows)
    reported = {row.pk for row in rows if row.has_report}
    reported.update(SimcTaskArtifact.objects.filter(
        Q(task__reference_simulation__selection__isnull=True) | Q(task__reference_simulation__selection__winner=True)
        | Q(task__reference_simulation__scheme_trial__published=True),
        task__reference_simulation__pk__in=[row.pk for row in rows if row.has_report is None], artifact_type='html_report',
        run__task_id=F('task_id'), run__status='completed',
    ).values_list('task__reference_simulation__pk', flat=True))
    positions, _ = _positions(rows)
    for row in sorted(rows, key=lambda item: (-item.dps, item.pk)):
        metadata = ranking_spec_metadata(row.config.spec_key)
        detail_url = reverse('portal_simc_reference') + '?' + urlencode({
            'spec': row.config.spec_key, 'profile': row.profile_id, **_talent_link(row), 'apl': row.apl_id,
            'scenario': row.current_scenario.pk, **({'branch': 'ptr'} if row.config.use_ptr else {}),
        })
        targets = row.snapshot['simulation_params'].get('desired_targets')
        labels = _row_labels(metadata['spec'], row.hero, row.profile.name, row.talent_display_name, row.apl.name,
                             system_targets=targets if row.config.use_ptr and row.talent.is_system else None)
        apl_name = row.apl.name
        if getattr(row, 'scheme_number', None) and row.apl.source in SimcApl.RESULT_SOURCES:
            apl_name = scheme_apl_name(row.hero, targets, row.scheme_number)
            labels['apl'] = f'v{row.scheme_number}'
        entries.append({
            'result_id': row.pk, 'issue_scope': _issue_scope(row), 'frequency_estimate': getattr(row, 'frequency_estimate', False),
            'rank': positions[row.pk], **metadata, 'hero': row.hero,
            'class_key': row.config.spec_key.partition('_')[0],
            'labels': labels, 'apl_original': row.apl.name,
            'profile': row.profile.name, 'talent': row.talent_display_name, 'apl': apl_name,
            'dps': row.dps, 'is_current': row.pk == anchor_pk,
            'detail_url': detail_url,
            'report_url': (reverse('portal_simc_reference_report', args=[row.pk]) +
                           ('?branch=ptr' if row.config.use_ptr else '')) if row.pk in reported else '',
            'admin_report_url': reverse('simc_reference_report', args=[row.pk]) if row.pk in reported else '',
            'resource_links': {kind: detail_url + '#' + section for kind, section in (
                ('profile', 'reference-equipment'), ('talent', 'reference-talents'), ('apl', 'reference-apl'),
            )},
            'preview_links': {
                kind: reverse('simc_reference_resource_preview', kwargs={
                    'spec_key': row.config.spec_key, 'kind': kind, 'resource_id': resource.pk,
                }) + '?' + urlencode({'config': row.config_id, 'profile': row.profile_id,
                                     'talent': row.talent_id, 'apl': row.apl_id})
                for kind, resource in (('profile', row.profile), ('talent', row.talent), ('apl', row.apl))
            },
        })
    return entries


def leaderboard(config, signature, scope):
    """按当前组合定位比较组，不允许借榜单读取历史或未公开资料。"""
    if scope not in ('overall', 'spec'):
        return None
    cohorts = list(_current_cohorts(config))
    for candidates in reversed(cohorts):
        anchor = next((row for row in candidates if row.config_id == config.pk and row.signature == signature), None)
        if anchor is None:
            continue
        rows = _hero_winners(candidates) if scope == 'overall' else [row for row in candidates if row.config.spec_key == config.spec_key]
        entries = _ranked_entries(rows, anchor.pk)
        current = next((entry for entry in entries if entry['is_current']), None)
        if current is None:
            current = _ranked_entries([anchor], anchor.pk)[0]
            current['rank'] = None
        scene_signatures = {
            row.current_scenario.pk: row.signature
            for cohort in cohorts for row in cohort
            if not row.recommended and (row.config_id, row.profile_id, row.talent_id, row.apl_id) ==
               (anchor.config_id, anchor.profile_id, anchor.talent_id, anchor.apl_id)
        }
        if anchor.recommended:
            # 同树多个坦克方案先保留手选，另一场没有原方案时取该树最高分。
            alternatives = [row for cohort in cohorts for row in cohort
                            if row.recommended and (row.config_id, row.profile_id, row.apl_id, row.hero) ==
                            (anchor.config_id, anchor.profile_id, anchor.apl_id, anchor.hero)]
            scene_signatures = {}
            for row in sorted(alternatives, key=lambda r: (r.talent_id != anchor.talent_id, -r.dps, r.pk)):
                scene_signatures.setdefault(row.current_scenario.pk, row.signature)
        return {'entries': entries, 'scope_label': '全职业' if scope == 'overall' else '本专精',
                'hero_winners_only': scope == 'overall',
                'scenario_conditions': _scenario_conditions(anchor.snapshot['simulation_params'], anchor.revision[2]),
                'targets': anchor.snapshot['simulation_params']['desired_targets'],
                'duration': anchor.snapshot['simulation_params']['max_time'], 'iterations': anchor.snapshot['simulation_params']['iterations'],
                'scenario_id': anchor.current_scenario.pk, 'scenario_name': anchor.current_scenario.name,
                'current': current, 'recommended': anchor.recommended, 'talent_link': _talent_link(anchor),
                'scene_signatures': scene_signatures,
                'profile_id': anchor.profile_id, 'talent_id': anchor.talent_id, 'apl_id': anchor.apl_id}
    return None


def _ranking_settings():
    from botend.models import SimcReferenceSimulationSettings

    return list(SimcReferenceSimulationSettings.objects.filter(
        is_enabled=True, backend__is_active=True, template__is_active=True,
        template__is_selectable=True, template__owner_user_id__isnull=True,
        template__spec__in=('default', 'all', '*'),
    ).select_related('template').only(
        'id', 'use_ptr', 'backend_id', 'template_id', 'template__id', 'template__content',
    ).order_by('use_ptr', 'pk'))


def _scene_rows(selected, scene):
    from botend.models import SimcTaskArtifact

    reports = SimcTaskArtifact.objects.filter(
        task_id=OuterRef('result__task_id'), run__task_id=F('task_id'),
        run__status='completed', artifact_type='html_report')

    try:
        params = scenario_simulation_params(scene)
    except ValueError:
        return None
    routing = SimpleNamespace(use_ptr=selected.use_ptr, backend_id=selected.backend_id, template=selected.template)
    key = comparison_key(routing, params)
    rows = [_project(entry, params) for entry in _read_queryset(use_ptr=selected.use_ptr).filter(
        config__settings_id=selected.pk, scenario_id=scene.pk, comparison_key=key,
    ).annotate(has_report=Case(
        When(Q(result__selection__isnull=True) | Q(result__selection__winner=True) | Q(result__scheme_trial__published=True), then=Exists(reports)),
        default=False,
    )) if math.isfinite(entry.result.dps)]
    groups = _comparable_groups(rows)
    return params, groups[-1] if groups else []


def portal_ranking_url(use_ptr, scenario=None, spec=None, scope='overall', highlight=None):
    from django.urls import reverse
    query = {}
    if scenario:
        query['scenario'] = scenario
    if use_ptr:
        query['branch'] = 'ptr'
    if spec:
        query['spec'] = spec
    if scope == 'spec':
        query['scope'] = scope
    if highlight:
        query.update(highlight)
    return reverse('portal_simc_reference_rankings_entry') + ('?' + urlencode(query) if query else '')


def _scene_ranking_snapshot(settings, scene):
    cohort = _scene_rows(settings, scene)
    if cohort is None:
        return None
    params, rows = cohort
    build = next((r.revision[2] for r in rows if r.recommended), '')
    conditions = _scenario_conditions(params, build)
    overall_rows = _hero_winners(rows)
    overall_sorted = sorted(overall_rows, key=lambda item: (-item.dps, item.pk))
    overall_entries = [
        {**entry, '_id': [r.config.spec_key, r.profile_id, r.talent_id, r.apl_id, r.pk]}
        for entry, r in zip(_ranked_entries(overall_rows), overall_sorted)
    ]
    rows_by_spec = {}
    for row in rows:
        rows_by_spec.setdefault(row.config.spec_key, []).append(row)
    by_spec = {}
    for sk, spec_rows in rows_by_spec.items():
        spec_sorted = sorted(spec_rows, key=lambda item: (-item.dps, item.pk))
        by_spec[sk] = [
            {**entry, '_id': [r.config.spec_key, r.profile_id, r.talent_id, r.apl_id, r.pk]}
            for entry, r in zip(_ranked_entries(spec_rows), spec_sorted)
        ]
    return {'params': params, 'conditions': conditions, 'overall': overall_entries, 'by_spec': by_spec}


def portal_ranking_page_context(use_ptr=False, scenario_id=None, *, scope='overall', spec_key=None, highlight=None,
                                cache_version=None):
    from django.urls import reverse
    from botend.models import SimcReferenceSimulationConfig

    if scope not in ('overall', 'spec') or (scope == 'spec' and not spec_key):
        raise Http404
    if spec_key is not None and (not spec_key or not SimcReferenceSimulationConfig.objects.filter(
            use_ptr=use_ptr, spec_key=spec_key).exists()):
        raise Http404
    settings = next((item for item in _ranking_settings() if item.use_ptr == use_ptr), None)
    scenes = list(settings.scenarios.filter(is_enabled=True).order_by('display_order', 'pk')) if settings else []
    scene = next((item for item in scenes if scenario_id in (None, item.pk)), None)
    if scenario_id is not None and not scene:
        raise Http404

    def url(selected, mode):
        return portal_ranking_url(use_ptr, selected, spec_key, mode, highlight)

    selected = scene.pk if scene else None
    board = dict(use_ptr=use_ptr, module_section='rankings', module_rankings_url=url(selected, scope),
                 scope=scope, scope_label='本专精' if scope == 'spec' else '全职业',
                 hero_winners_only=scope == 'overall', current=None, entries=[], empty_ranking=True,
                 return_label='返回当前配置' if spec_key else '查看专精模拟资料',
                 scope_options=[dict(label=label, selected=scope == mode, url=url(selected, mode))
                                for mode, label in [('overall', '全职业'), ('spec', '当前专精')]] if spec_key else [],
                 scene_options=[dict(label=scenario_label(item.name, item.simulation_params.get('desired_targets'),
                                                           item.simulation_params.get('max_time')),
                                     selected=item.pk == selected, scenario_id=item.pk, url=url(item.pk, scope))
                                for item in scenes])
    query = {'branch': 'ptr'} if use_ptr else {}
    if spec_key:
        query['spec'] = spec_key
    if scene:
        if cache_version:
            from botend.services.simc_reference_cache import cache_digest, get_or_build_shared
            digest = cache_digest('rank_scene_v4', 'ptr' if use_ptr else 'live', settings.pk, scene.pk, cache_version)
            snap, _hit = get_or_build_shared(
                'rank_scene', digest, lambda: _scene_ranking_snapshot(settings, scene), ttl=1800,
            )
            if snap is None:
                raise Http404
            params = snap['params']
            target_triple = (
                [highlight['profile'], highlight['talent'], highlight['apl']] if highlight else None
            )
            pool = snap['by_spec'].get(spec_key, []) if spec_key else [
                e for lst in snap['by_spec'].values() for e in lst
            ]
            matches = [e for e in pool if target_triple and e['_id'][1:4] == target_triple]
            anchor = matches[0] if len(matches) == 1 else None
            anchor_pk = anchor['_id'][4] if anchor else None
            raw_entries = snap['overall'] if scope == 'overall' else snap['by_spec'].get(spec_key, [])
            entries = [
                {**{k: v for k, v in e.items() if k != '_id'}, 'is_current': e['_id'][4] == anchor_pk}
                for e in raw_entries
            ]
            current = next((entry for entry in entries if entry['is_current']), None)
            if anchor and not current:
                current = {**{k: v for k, v in anchor.items() if k != '_id'}, 'is_current': True, 'rank': None}
            if current and spec_key:
                query.update(highlight)
            board.update(entries=entries, current=current, empty_ranking=not entries, scenario_id=scene.pk,
                         scenario_name=scene.name, targets=params['desired_targets'], duration=params['max_time'],
                         iterations=params['iterations'], scenario_conditions=snap['conditions'])
        else:
            cohort = _scene_rows(settings, scene)
            if cohort is None:
                raise Http404
            params, rows = cohort
            matches = [r for r in rows if highlight and (not spec_key or r.config.spec_key == spec_key)
                       and (r.profile_id, r.talent_id, r.apl_id) == tuple(highlight[k] for k in ('profile','talent','apl'))]
            anchor = matches[0] if len(matches) == 1 else None
            ranked = _hero_winners(rows) if scope == 'overall' else [r for r in rows if r.config.spec_key == spec_key]
            entries = _ranked_entries(ranked, anchor.pk if anchor else None)
            current = next((entry for entry in entries if entry['is_current']), None)
            if anchor and not current:
                current = dict(_ranked_entries([anchor], anchor.pk)[0], rank=None)
            if current and spec_key:
                query.update(highlight)
            build = next((r.revision[2] for r in rows if r.recommended), '')
            board.update(entries=entries, current=current, empty_ranking=not entries, scenario_id=scene.pk,
                         scenario_name=scene.name, targets=params['desired_targets'], duration=params['max_time'],
                         iterations=params['iterations'], scenario_conditions=_scenario_conditions(params, build))
    board['module_reference_url'] = board['return_url'] = reverse('portal_simc_reference') + (
        '?' + urlencode(query) if query else '')
    return board


def admin_ranking_page_context(settings_id=None, scenario_id=None, *, use_ptr=None):
    """A complete settings/scenario leaderboard, independent of any result/spec."""
    from urllib.parse import urlencode
    from django.urls import reverse
    available = _ranking_settings()
    root = reverse('simc_reference_rankings_entry')
    base = {'entries': [], 'current': None, 'scope_options': [], 'settings_options': [], 'hero_winners_only': True,
            'scene_options': [], 'empty_ranking': True, 'admin_ranking': True,
            'module_section': 'rankings', 'module_reference_url': reverse('simc_schemes'),
            'module_rankings_url': root, 'return_url': reverse('simc_schemes'),
            'return_label': '返回方案管理', 'scope_label': '全部方案'}
    if use_ptr is None:
        use_ptr = next((item.use_ptr for item in available if item.pk == settings_id), False)
    settings_options = available
    available = [item for item in settings_options if item.use_ptr == use_ptr]
    base['use_ptr'] = use_ptr
    if use_ptr:
        for field in ('module_reference_url', 'module_rankings_url', 'return_url'):
            base[field] += '?branch=ptr'
    if not available:
        return None if settings_id is not None or scenario_id is not None else base
    selected = next((item for item in available if item.pk == settings_id), None) if settings_id is not None else available[0]
    if selected is None:
        return None
    def url(setting, scene=None):
        params = {'settings': setting.pk, **({'branch': 'ptr'} if setting.use_ptr else {})}
        if scene is not None:
            params['scenario'] = scene.pk
        return root + '?' + urlencode(params)
    base['settings_options'] = [dict(label='PTR' if item.use_ptr else '正式服',
        selected=item.pk == selected.pk, url=url(item)) for item in settings_options]
    scenes = list(selected.scenarios.filter(is_enabled=True).order_by('display_order', 'pk'))
    scene = next((item for item in scenes if item.pk == scenario_id), None) if scenario_id is not None else (scenes[0] if scenes else None)
    if scene is None:
        return None if scenario_id is not None else base
    cohort = _scene_rows(selected, scene)
    if cohort is None:
        return None
    params, candidates = cohort
    rows = _hero_winners(candidates)
    build = next((r.revision[2] for r in rows if r.recommended), '')
    base.update(entries=_ranked_entries(rows), empty_ranking=not rows,
                use_ptr=selected.use_ptr, targets=params['desired_targets'], duration=params['max_time'],
                scenario_conditions=_scenario_conditions(params, build),
                iterations=params['iterations'], scenario_id=scene.pk, scenario_name=scene.name,
                settings_id=selected.pk, module_rankings_url=url(selected, scene))
    base['scene_options'] = [dict(label=scenario_label(item.name, item.simulation_params.get('desired_targets'), item.simulation_params.get('max_time')), scenario_id=item.pk,
        selected=item.pk == scene.pk, url=url(selected, item)) for item in scenes]
    return base


def ranking_page_context(config, signature, scope, *, admin=False):
    """独立榜单的范围、场景切换和返回配置链接。"""
    from urllib.parse import urlencode
    from django.urls import reverse

    if len(signature) != 64 or any(c not in '0123456789abcdef' for c in signature):
        return None
    if admin:
        scene_id = _read_queryset().filter(config_id=config.pk, result__signature=signature).values_list('scenario_id', flat=True).first()
        return admin_ranking_page_context(config.settings_id, scene_id)
    board = leaderboard(config, signature, scope)
    if board is None:
        return None
    route = 'simc_reference_rankings' if admin else 'portal_simc_reference_rankings'
    suffix = '?branch=ptr' if config.use_ptr else ''
    board['scope_options'] = [
        {'label': label, 'selected': key == scope, 'url': reverse(route, args=[config.pk, signature, key]) + suffix}
        for key, label in (('overall', '全职业'), ('spec', '当前专精'))
    ]
    board['scene_options'] = [
        {'label': scenario_label(scene.name, scene.simulation_params['desired_targets'], scene.simulation_params['max_time']),
         'scenario_id': scene.pk, 'selected': scene.pk == board['scenario_id'],
         'url': reverse(route, args=[config.pk, board['scene_signatures'][scene.pk], scope]) + suffix
                if scene.pk in board['scene_signatures'] else None}
        for scene in active_scenarios(config)
    ]
    board['return_url'] = (reverse('simc_reference_spec_results', args=[config.spec_key]) + '?' + urlencode({'config': config.pk})
                           if admin else reverse('portal_simc_reference') + '?' + urlencode({
                               **({'branch': 'ptr'} if config.use_ptr else {}), 'spec': config.spec_key, 'profile': board['profile_id'],
                               **board['talent_link'], 'apl': board['apl_id'],
                               **({'scenario': board['scenario_id']} if board['recommended'] else {}),
                           }))
    board.update(return_label='返回方案管理' if admin else '返回当前配置', use_ptr=config.use_ptr,
                 admin_ranking=admin, module_section='rankings', module_reference_url=board['return_url'],
                 module_rankings_url=reverse(route, args=[config.pk, signature, scope]) + suffix)
    return board


def ranking_entry(preferred_config_id=None, *, use_ptr=False, role=None):
    """Choose a public indexed default directly; never rebuild the leaderboard."""
    try:
        preferred = int(preferred_config_id)
    except (TypeError, ValueError, OverflowError):
        preferred = None
    preferred_specs = [key for key, spec in _spec_metadata().items() if spec['role'] == (role or 'dps')]
    entries = _read_queryset(use_ptr=use_ptr).annotate(
        recommendation_order=Case(When(recommended_revision='', then=Value(1)), default=Value(0)),
        role_order=Case(When(config__spec_key__in=preferred_specs, then=Value(0)),
                        default=Value(1), output_field=IntegerField()),
        preferred_order=Case(When(config_id=preferred, then=Value(0)), default=Value(1), output_field=IntegerField()),
        single_order=Case(When(scenario__simulation_params__desired_targets=1, then=Value(0)),
                          default=Value(1), output_field=IntegerField()),
    ).order_by('preferred_order', 'role_order', 'recommendation_order', 'config__use_ptr', 'config__spec_key', 'config_id',
               'single_order', 'profile__name', 'talent__name', 'result_id')
    entry = entries.first()
    if entry is not None and math.isfinite(entry.result.dps):
        return entry.config_id, entry.result.signature, 'overall'
    return None

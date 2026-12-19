"""PTR 同修订资源的双树对比。只登记任务或读取执行结果，不在命令进程运行 SimC。"""

from collections import defaultdict
from hashlib import sha256
from math import exp, isfinite, log
import re

from django.db import transaction
from django.utils import timezone

from botend.models import (
    SimcApl, SimcBackendBinary, SimcContentTemplate, SimcProfile, SimcSkillDamageSnapshot,
    SimcTalentString, SimcTask,
)
from botend.services.simc_resource_names import spec_title
from botend.services import simc_task_service as tasks
from botend.services.simc_ptr_inputs import ALL_SPECS, PREFIX, SOURCE

NORMALIZED = 'ptr_normalized'
MID3 = 'simc_upstream_ptr'
MID2 = 'simc_upstream_mid2'
SOURCES = (NORMALIZED, MID3, MID2)
SELECTION = 'ptr_apl_selection'
PARAMS = dict(fight_style='Patchwerk', max_time=300, target_error=0.5, iterations=500)


def _single(rows, label):
    found = list(rows[:2])
    if len(found) != 1:
        raise ValueError(f'{label}缺失或不唯一')
    return found[0]


def ptr_snapshot(snapshot_id):
    snapshot = SimcSkillDamageSnapshot.objects.defer('payload').filter(
        pk=snapshot_id, data_branch='ptr', game_build__startswith='12.2.',
        status=SimcSkillDamageSnapshot.STATUS_SUCCEEDED,
    ).first()
    if (not snapshot or not re.fullmatch(r'12\.2\.\d+\.\d+', snapshot.game_build)
            or not re.fullmatch(r'[0-9a-f]{40}', snapshot.simc_revision)):
        raise ValueError('需要成功的 12.2 PTR 快照和完整修订')
    return snapshot


def ptr_resources(spec, revision, *, lock=False):
    """命令共用同一套可执行范围，排除仅资料、私有及其他修订的记录。"""
    def rows(model):
        return model.objects.select_for_update() if lock else model.objects.all()

    profile = _single(rows(SimcProfile).filter(
        spec=spec, sync_version=revision, source=SOURCE, user_id=None, is_active=True,
        use_ptr=True, player_config_mode='manual_equipment',
    ), f'{spec} 配装')
    apl = _single(rows(SimcApl).filter(
        spec=spec, sync_version=revision, source=SOURCE, owner_user_id=None,
        is_active=True, is_system=True, is_selectable=True,
    ), f'{spec} 已验证 APL')
    talents = {}
    for talent in rows(SimcTalentString).filter(
        spec=spec, system_key__startswith=f'{PREFIX}{revision}:{spec}:',
        owner_user_id=None, is_system=True, is_selectable=True, is_active=True,
    ):
        hero = int(talent.system_key.rsplit(':', 1)[-1])
        if hero in talents or not apl.ptr_prepared_allows_talent(talent.talent):
            raise ValueError(f'{spec} 英雄树重复或未经 APL 校验')
        talents[hero] = talent
    if len(talents) != 2 or len({t.talent for t in talents.values()}) != 2:
        raise ValueError(f'{spec} 需要两份不同的已验证英雄天赋')
    return profile, talents, apl


def executable_specs(revision, specs):
    if specs:
        return sorted(set(specs))
    keys = SimcProfile.objects.filter(
        source=SOURCE, is_active=True, user_id=None, use_ptr=True, spec__in=ALL_SPECS, sync_version=revision,
    ).values_list('spec', flat=True)
    selected = sorted(set(keys))
    if len(selected) != 33:
        raise ValueError(f'预期 33 个可执行专精，实际 {len(selected)} 个，请核对或用 --spec 限定')
    return selected


def _sources(spec, revision, prepared):
    upstream = SimcApl.objects.filter(
        spec=spec, owner_user_id=None, is_system=True, is_active=True,
    ).exclude(content='')
    # MID3 是内部生成基线，作为候选内容冻结，不直接用作任务的可选 APL。
    mid3 = _single(upstream.filter(source=SimcApl.SOURCE_SIMC_UPSTREAM_PTR, sync_version=revision),
                   f'{spec} 同修订 PTR 原生 APL')
    result = {NORMALIZED: prepared, MID3: mid3}
    skipped = {}
    try:
        result[MID2] = _single(upstream.filter(source=SimcApl.SOURCE_SIMC_UPSTREAM, is_selectable=True), '正式服上游默认 APL')
    except ValueError as exc:
        skipped[MID2] = str(exc)
    return result, skipped


def _candidates(sources, talent):
    return [dict(candidate_key=key, candidate_label=key, candidate_params={
        'candidate_type': 'apl_override', 'is_base': key == MID3,
        'apl_override': tasks._build_apl_payload(apl, talent)['content'],
    }) for key, apl in sources.items()]


def _identity(snapshot, backend, template):
    return dict(snapshot_id=snapshot.pk, revision=snapshot.simc_revision, game_build=snapshot.game_build,
                backend_id=backend.pk, template_id=template.pk)


def _execution(snapshot, backend_id, template_id):
    backend = _single(SimcBackendBinary.objects.filter(
        pk=backend_id, is_active=True, is_updating=False, current_version=snapshot.simc_revision,
    ), '同修订后端')
    templates = SimcContentTemplate.objects.filter(
        is_active=True, is_selectable=True, owner_user_id=None, spec__in=('default', 'all', '*'))
    return backend, _single(templates.filter(pk=template_id) if template_id else templates, '全局共享模板')


@transaction.atomic
def submit(snapshot_id, user_id, *, specs=(), targets=(1, 5), backend_name='production', template_id=None):
    snapshot = ptr_snapshot(snapshot_id)
    revision = snapshot.simc_revision
    backend_id = SimcBackendBinary.objects.filter(identifier=backend_name).values_list('pk', flat=True).first()
    backend, template = _execution(snapshot, backend_id, template_id)
    identity = _identity(snapshot, backend, template)
    result = {**identity, 'tasks': [], 'skipped': {}}
    for spec in executable_specs(revision, specs):
        profile, talents, prepared = ptr_resources(spec, revision, lock=True)
        if any(d.get('code') == SELECTION and d['winner'] != NORMALIZED for d in prepared.validation_diagnostics):
            raise ValueError(f'{spec} 已替换为原生胜者，请先用 --refresh-apls-only 恢复归一化基线')
        sources, skipped = _sources(spec, revision, prepared)
        if skipped:
            result['skipped'][spec] = skipped
        for hero, talent in sorted(talents.items()):
            candidates = _candidates(sources, talent)
            for count in targets:
                coordinate = dict(spec=spec, hero_id=hero, targets=count)
                request = dict(kind=SELECTION, **identity, **coordinate, skipped=skipped,
                               sources={key: row.pk for key, row in sources.items()})
                task = tasks.create_task(
                    user_id=user_id, name=f'PTR 循环择优 · {spec} · {hero} · {count} 目标',
                    profile_id=profile.pk, talent_string_id=talent.pk, apl_id=prepared.pk,
                    template_id=template.pk, backend_id=backend.pk, mode='comparison', is_admin=True,
                    simulation_params=dict(PARAMS, desired_targets=count), candidates=candidates,
                    mode_params={'request_manifest': request},
                )
                # 事务提交前限定由独立 Agent 领取，本机 Worker 不参与这组对比。
                SimcTask.objects.filter(pk=task.pk).update(execution_owner=SimcTask.EXECUTION_OWNER_AGENT)
                result['tasks'].append(dict(task_id=task.pk, **coordinate))
    return result


def _measure(task, identity, coordinate, profile, talent, prepared, template, sources):
    params = dict(PARAMS, desired_targets=coordinate['targets'])
    request = (task.mode_params or {}).get('request_manifest', {})
    if (task.mode != 'comparison' or not task.is_active or task.execution_owner != SimcTask.EXECUTION_OWNER_AGENT
            or task.backend_id != identity['backend_id'] or task.simulation_params != params
            or any(request.get(k) != v for k, v in dict(kind=SELECTION, **identity, **coordinate).items())):
        raise ValueError(f'任务 {task.pk} 分支、坐标或参数不符')
    for kind, row, payload in (
        ('profile', profile, tasks._build_profile_payload(profile)),
        ('talent', talent, tasks._build_talent_payload(talent)),
        ('template', template, tasks._build_template_payload(template)),
        ('apl', prepared, tasks._build_apl_payload(prepared, talent)),
    ):
        version = getattr(task, kind + '_version')
        if not version or version.resource_id != row.pk or version.payload != payload:
            raise ValueError(f'任务 {task.pk} 的 {kind} 冻结资源已变更')
    expected = {row['candidate_key']: row['candidate_params'] for row in _candidates(sources, talent)}
    if request.get('sources') != {key: row.pk for key, row in sources.items()}:
        raise ValueError(f'任务 {task.pk} 候选来源已变化')
    result = dict(task_id=task.pk, **coordinate, dps={}, errors=dict(request.get('skipped', {})))
    if task.current_status not in (2, 3):
        result['pending'] = True
        return result
    for run in task.simulation_runs.all():
        key = run.candidate_key
        if key not in expected or expected.pop(key) != run.candidate_params:
            raise ValueError(f'任务 {task.pk} 候选内容不匹配或重复')
        summary = run.result_summary or {}
        dps = summary.get('dps')
        if (run.status == 'completed' and summary.get('valid') is not False and
                type(dps) in (int, float) and isfinite(dps) and dps > 0):
            result['dps'][key] = dps
        else:
            result['errors'][key] = run.status if run.status != 'completed' else 'DPS 无效'
    result['errors'].update({key: '缺少执行记录' for key in expected})
    return result


def score(rows):
    """每格以本格最优为 1。缺一格仍列出分数，但不发布未全过的循环。"""
    scores = {}
    for key in SOURCES:
        ratios = [row['dps'][key] / max(row['dps'].values()) for row in rows if key in row['dps']]
        scores[key] = dict(passed=len(ratios), score=exp(sum(map(log, ratios)) / len(ratios)) if ratios else None)
    valid = [key for key in SOURCES if scores[key]['passed'] == 4]
    return scores, max(valid, key=lambda key: scores[key]['score'], default=None)


def _publish(apl, winner, evidence):
    scope = dict(apl._ptr_hero_coverage())
    if evidence['winner'] != NORMALIZED:
        scope.pop('talent_content_variants', None)
        scope.pop('inactive_hero_buff_conditions', None)
        scope.pop('unavailable_talent_conditions', None)
        scope.pop('unavailable_buff_conditions', None)
        apl.name = spec_title(apl.spec, True) + ' · 优选'
    apl.content = winner.content
    apl.validated_content_hash = sha256(apl.content.encode()).hexdigest()
    apl.validation_status = SimcApl.VALIDATION_VALID
    apl.validation_stale_reason = ''
    apl.validation_revision = evidence['revision']
    apl.validation_game_build = evidence['game_build']
    apl.validated_at = timezone.now()
    apl.validation_diagnostics = [scope, dict(code=SELECTION, severity='info', message='双树单体与五目标对比', **evidence)]
    apl.save()


@transaction.atomic
def collect(manifests, *, apply=False):
    first = manifests[0]
    snapshot = ptr_snapshot(first['snapshot_id'])
    backend, template = _execution(snapshot, first['backend_id'], first['template_id'])
    identity = _identity(snapshot, backend, template)
    grouped = defaultdict(dict)
    for manifest in manifests:
        if any(manifest.get(k) != v for k, v in identity.items()):
            raise ValueError('对比清单版本、后端或模板不一致')
        for item in manifest['tasks']:
            spec, hero, count = item['spec'], item['hero_id'], item['targets']
            if spec not in ALL_SPECS or count not in (1, 5) or (hero, count) in grouped[spec]:
                raise ValueError('对比坐标无效或重复')
            grouped[spec][hero, count] = item['task_id']
    result = {**identity, 'specs': {}}
    for spec, mapping in sorted(grouped.items()):
        profile, talents, prepared = ptr_resources(spec, snapshot.simc_revision, lock=apply)
        sources, _ = _sources(spec, snapshot.simc_revision, prepared)
        rows = []
        tasks_by_id = SimcTask.objects.select_related(
            'profile_version', 'talent_version', 'template_version', 'apl_version',
        ).prefetch_related('simulation_runs').in_bulk(mapping.values())
        for (hero, count), pk in sorted(mapping.items()):
            if hero not in talents or pk not in tasks_by_id:
                raise ValueError(f'{spec} 任务或英雄树不存在')
            coordinate = dict(spec=spec, hero_id=hero, targets=count)
            rows.append(_measure(tasks_by_id[pk], identity, coordinate, profile, talents[hero], prepared, template, sources))
        scores, winner = score(rows)
        evidence = dict(**identity, winner=winner, scores=scores, results=rows)
        if apply and winner:
            _publish(prepared, sources[winner], evidence)
        result['specs'][spec] = dict(**evidence, applied=bool(apply and winner))
    return result

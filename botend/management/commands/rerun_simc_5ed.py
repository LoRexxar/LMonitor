"""只暂存 71601 旧榜和 34 号面板，绝不自动发布。"""
from collections import Counter
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from botend.models import SimcSceneBatch as Batch, SimcTask, SimcBackendBinary
from botend.services import simc_5ed as compat, simc_release_71601 as src, simc_trinket34 as panel
from botend.services.simc_trinket34 import require, hash_of
from botend.services.simc_heavy_job_lock import acquire_simc_heavy_job_lock, SimcHeavyJobLockBusy
from .kernel_simc_5ed import digest

KEY = compat.REFERENCE
TANKS = {
    'deathknight_blood': (1625, 272, {5884: 811, 5886: 1334, 5888: 810, 5890: 894}),
    'demonhunter_vengeance': (1630, 277, {8372: 820, 8374: 1428, 8376: 821}),
    'druid_guardian': (1633, 280, {8388: 826, 8390: 1431, 8392: 827, 8394: 1424}),
    'monk_brewmaster': (1644, 289, {8418: 848, 8420: 1238, 8422: 1447, 8424: 849, 8426: 1240}),
    'warrior_protection': (1664, 304, {8484: 1455, 8486: 888, 8488: 1308, 8490: 889, 8492: 1312}),
    'paladin_protection': (1648, 291, {2345: 856, 2347: 857}),
}
tasks = src.sim.tasks


def tanks():
    return {n+i: (spec, p, t, a, 3+i) for spec, (p, a, codes) in TANKS.items()
            for n, t in codes.items() for i in range(1 if a == 291 else 2)}


def identity():
    backend = SimcBackendBinary.objects.get(pk=1, is_active=True, is_updating=False)
    proof = Batch.objects.get(key=compat.KEY, coordinate__active=True).plan
    require(proof['chain'] == compat.CHAIN and digest(backend.simc_path) == proof['sha256'], '后端凭据变化')
    version = src.scenes.identity(src.Config.objects.filter(settings_id=2, use_ptr=True).first(), 13)
    require(version['backend'] == version['revision'] == compat.REV and version.get('patch') == compat.PATCH
            and version['build'] == src.BUILD and version['ptr'] and 'talent_build' not in version
            and version['agent'] == 13, '13 号节点未实测指定内核')
    return version


def reference_plan(*, published_ids=None, before=None):
    source = Batch.objects.get(pk=308, key=src.KEY, coordinate__active=True)
    ids = set(source.plan['rows'])
    tank = tanks()
    visible = set(src._read_queryset().filter(config__use_ptr=True).values_list('result_id', flat=True))
    require(len(ids) == 108 and visible == (published_ids if published_ids is not None else ids | tank.keys()), '原公开索引变化')
    rows = src.originals().filter(pk__in=ids | tank.keys()).select_related(
        'task__profile_version', 'task__talent_version', 'task__apl_version', 'task__template_version')
    slots = {}
    for r in rows:
        key = (r.config.spec_key, r.profile_id, r.talent_id, r.apl_id, r.scenario_id)
        if r.pk in tank:
            require(key == tank[r.pk], f'{r.pk} 坦克坐标不符')
        else:
            require(r.selection['batch'] == src.KEY and r.selection['winner']
                    and r.selection['identity'] == source.plan['identity'], '308 来源不符')
        require(r.requested_by_id and r.config.settings_id == 2 and r.config.template_id == 3
                and compat.compatible(r.config.backend, r.profile, r.talent, r.apl), f'{r.pk} 未经新版预检')
        if before is not None and r.scenario_id == 4:
            r.scenario.simulation_params = before
        snap = src.sim.snapshot(r.config, r.profile, r.talent, r.apl, r.scenario)
        params = snap['simulation_params']
        require(snap == src.sim.normalized_snapshot(r.snapshot) and params['iterations'] == 10000
                and not params.get('target_error') and (params['desired_targets'], params['max_time'])
                == {3: (1, 300), 4: (8, 120)}[r.scenario_id], f'{r.pk} 冻结参数变化')
        require(all([getattr(r.task, k+'_version').resource_id, getattr(r.task, k+'_version').content_hash] == v
                    for k, v in snap['resources'].items()), f'{r.pk} 原任务与报告资源不符')
        payload = compat.revised(r.task.apl_version.payload)
        snap['resources']['apl'] = [r.apl_id, tasks._compute_content_hash(payload)]
        slots[str(r.pk)] = (r, snap, payload)
    require(len(slots) == 152 and len({r.talent_id for r in rows}) == 126, '原榜组合不全')
    return slots


def freeze(task, payload):
    if task.apl_version.payload != payload:
        task.apl_version = tasks._create_or_reuse_version('apl', task.apl_id, payload)
        task.save(update_fields=['apl_version'])
    return {k: [getattr(task, k+'_version').resource_id, getattr(task, k+'_version').content_hash]
            for k in ('profile', 'talent', 'template', 'apl')}


def submit(r, snapshot, payload, version, key=KEY):
    kwargs = dict(user_id=r.requested_by_id, profile_id=r.profile_id, talent_string_id=r.talent_id,
                  apl_id=r.apl_id, template_id=src.TEMPLATE, backend_id=src.BACKEND, is_admin=True)
    task = tasks.create_task_from_prepared(prepared=tasks.prepare_task_creation(**kwargs), **kwargs,
            name=f'新版暂存 · {r.config.spec_key} · {r.pk}', mode='normal', is_benchmark_task=True,
            simulation_params=snapshot['simulation_params'], benchmark_queue_priority=20, ptr_reference=True)
    require(freeze(task, payload) == snapshot['resources'], '创建期间资源变化')
    SimcTask.objects.filter(pk=task.pk).update(execution_owner=SimcTask.EXECUTION_OWNER_AGENT)
    if key == compat.REFERENCE8:
        compose8(task, r.config.spec_key)
    return src.Result.objects.create(config=r.config, profile=r.profile, talent=r.talent, apl=r.apl,
        requested_by_id=r.requested_by_id, scenario=r.scenario, task=task, status='submitted', snapshot=snapshot,
        signature=hash_of([snapshot, version, r.pk]), selection=dict(batch=key, identity=version, stage='final',
            winner=False, baseline=r.talent_id, source=dict(agent_probe=True, original=r.pk)))


def planned(slots, version):
    return dict(identity=version, originals={k: [r.task_id, r.requested_by_id, r.signature, snap]
                for k, (r, snap, _) in slots.items()})


def withdraw(row, task):
    from django.utils import timezone
    if (row.status != 'submitted' or task.current_status != 0 or not task.is_active
            or task.started_at or task.completed_at or task.simulation_runs.exists()):
        return False
    now = timezone.now()
    changed = SimcTask.objects.filter(pk=task.pk, current_status=0, is_active=True,
        started_at=None, completed_at=None).update(current_status=5, completed_at=now, modified_time=now)
    if changed:
        row.status, row.updated_at = 'cancelled', now
        row.save(update_fields=['status', 'updated_at'])
    return bool(changed)


def compose8(task, spec, run=None, preview=None, *, single=False):
    from types import SimpleNamespace
    from hashlib import sha256
    from botend.services.simc_run_control import build_frozen_run_input, _output_filename
    from botend.services.task_resolver import resolve_task
    resolved = resolve_task(task)
    if preview is not None:
        resolved.simulation_params = preview
    code, _ = build_frozen_run_input(task, run or SimpleNamespace(candidate_params={}),
        _output_filename(run) if run else 'preview.html', enrich_hero=False, scene_strict=True, resolved=resolved)
    compat.check_reference8_input(code, spec, single=single)
    if run:
        require(sha256(code.encode()).hexdigest() == run.input_hash, '实际领取输入摘要变化')


def replacement(slots, version, action, confirm):
    from botend.services.simc_composer import SIMC_RAID_BUFF_VALUES
    base = Batch.objects.select_for_update().get(pk=312, key=KEY, coordinate__active=False)
    ids = base.coordinate['ids']
    require(base.plan == planned(slots, version) and ids.keys() == slots.keys()
            and len(set(ids.values())) == 152, '312 原计划或节点身份变化')
    subset = {k: v for k, v in slots.items() if v[0].scenario_id == 4}
    require(len(subset) == 75, '非预期八目标数量')
    prior = {k: ids[k] for k in subset}
    rows = src.originals().select_for_update().in_bulk(prior.values())
    require(len(rows) == 75, '旧八目标报告不全')
    result = {}
    locked = {}
    for k, (r, snap, payload) in subset.items():
        row = rows[prior[k]]
        params = snap['simulation_params']
        require(set(params['raid_buffs']) == set(SIMC_RAID_BUFF_VALUES)
                and params['use_class_raid_buff'] is False and row.snapshot == snap
                and row.signature == hash_of([snap, version, r.pk])
                and row.selection == dict(batch=KEY, identity=version, stage='final', winner=False,
                    baseline=r.talent_id, source=dict(agent_probe=True, original=r.pk))
                and (row.config_id, row.profile_id, row.talent_id, row.apl_id, row.scenario_id, row.requested_by_id)
                == (r.config_id, r.profile_id, r.talent_id, r.apl_id, 4, r.requested_by_id),
                f'{k} 旧八目标绑定或指纹不符')
        task = SimcTask.objects.select_for_update().get(pk=row.task_id)
        require(task.user_id == r.requested_by_id and task.is_benchmark_task and task.mode == 'normal'
                and task.execution_owner == SimcTask.EXECUTION_OWNER_AGENT and task.backend_id == src.BACKEND
                and task.simulation_params == params and task.apl_version.payload == payload
                and (task.profile_id, task.talent_string_id, task.apl_id, task.template_id)
                == (r.profile_id, r.talent_id, r.apl_id, src.TEMPLATE)
                and all([getattr(task, kind+'_version').resource_id, getattr(task, kind+'_version').content_hash]
                        == bound for kind, bound in snap['resources'].items()), f'{k} 旧任务资源变化')
        locked[row.pk] = task
        result[k] = (r, dict(snap, simulation_params=src.sim.ptr_combat_params(params)), payload)
        if action == 'preview':
            compose8(task, r.config.spec_key, preview=result[k][1]['simulation_params'])
    plan = dict(planned(result, version), replaces=prior, parent=hash_of(base.plan))
    if action == 'withdraw':
        require(hash_of(plan) == confirm, '请确认八目标预演摘要')
        cancelled = [row.pk for row in rows.values() if withdraw(row, locked[row.pk])]
        return dict(cancelled=cancelled, skipped=75-len(cancelled))
    return result, plan


def references(action, version, batch, confirm, *, replace=False):
    slots = reference_plan()
    key = compat.REFERENCE8 if replace else KEY
    if replace:
        replacement_plan = replacement(slots, version, action, confirm)
        if action == 'withdraw':
            return replacement_plan
        slots, plan = replacement_plan
    else:
        require(batch and batch.pk == 312, '原批次仅支持既有312单体续办')
        plan = planned(slots, version)
    token = hash_of(plan)
    if action == 'preview':
        return dict(confirm=token, identity=version, slots=len(slots) if replace else 77)
    require(token == confirm, '请确认资料预演摘要')
    if not batch:
        require(action == 'queue', '还未投递')
        ids = {k: submit(*args, version, key).pk for k, args in slots.items()}
        batch = Batch.objects.create(key=key, name=key, plan=plan,
                                     coordinate=dict(active=False, ids=ids, retries=[]))
    require(batch.plan == plan and batch.coordinate['ids'].keys() == slots.keys(), '资料批次变化')
    ids = batch.coordinate['ids']
    if not replace:
        slots = {k: v for k, v in slots.items() if v[0].scenario_id == 3}
        require(len(slots) == 77, '312 单体数量不符')
    rows = src.originals().select_for_update().filter(pk__in=[ids[k] for k in slots]).in_bulk()
    counts = Counter()
    for k, (r, snap, payload) in slots.items():
        row = rows[ids[k]]
        require(row.requested_by_id == r.requested_by_id and row.signature == hash_of([snap, version, r.pk])
                and row.selection['source']['original'] == r.pk and row.selection['identity'] == version
                and row.selection['batch'] == key and not row.selection['winner'] and row.snapshot == snap
                and (row.config_id, row.profile_id, row.talent_id, row.apl_id, row.scenario_id)
                == (r.config_id, r.profile_id, r.talent_id, r.apl_id, r.scenario_id), f'{k} 暂存绑定不符')
        if action == 'retry' and row.status in ('failed', 'cancelled'):
            require(not row.task.simulation_runs.filter(status='running').exists(), '任务仍在执行')
            batch.coordinate['retries'].append(row.pk)
            row = submit(r, snap, payload, version, key)
            ids[k] = row.pk
        if action == 'verify':
            task = row.task
            if replace:
                run = task.simulation_runs.filter(status='completed').first()
                require(run, f'{k} 尚无完成的执行')
                compose8(task, r.config.spec_key, run)
            require(src.scenes.score(src.Result.objects.filter(pk=row.pk), version, snap, agent_probe=True)
                    and task.apl_version.payload == payload and task.simulation_params == snap['simulation_params']
                    and task.artifacts.filter(artifact_type='html_report', run__task=task, run__status='completed',
                                              file_size__gt=0, content_hash__regex='^[0-9a-f]{64}$').exists()
                    and all([getattr(task, kind+'_version').resource_id, getattr(task, kind+'_version').content_hash]
                            == bound for kind, bound in snap['resources'].items()), f'{k} 结果或凭据未就绪')
        counts[row.status] += 1
    if action == 'retry':
        batch.save(update_fields=['coordinate'])
    return dict(counts=dict(counts), confirm=token, ids={k: ids[k] for k in slots}, verified=action == 'verify')


def trinkets(action, version, batch, confirm):
    target = panel.SimcBenchmarkPanel.objects.select_for_update().get(pk=34)
    previous = Batch.objects.get(pk=310, key=panel.KEY, coordinate__phase='staging', coordinate__active=False)
    require(previous.coordinate['ids'] == [322] and panel.Execution.objects.filter(
        pk=322, panel=target, status='partial', completed_at__isnull=False).exists(), '旧暂存状态变化')
    if batch and action in ('queue', 'preview'):
        ids = batch.coordinate['ids']
        token = hash_of(batch.plan)
        require(version == batch.plan['identity'] and batch.coordinate['phase'] == 'staging'
                and (action == 'preview' or confirm == token) and ids and 322 not in ids
                and panel.Execution.objects.filter(panel=target, pk__in=ids,
                    config_snapshot__trinket34=version).count() == len(ids), '已投递批次身份或确认摘要变化')
        return dict(ids=ids, confirm=token, identity=version)
    require(not panel.Execution.objects.filter(panel=target, completed_at__isnull=True).exists(),
            '面板已有未完成执行')
    info, plan = panel.prepare(target, True, prior=previous.plan)
    panel.surface(plan, 2148)
    frozen = panel.Execution.objects.get(pk=322).config_snapshot
    current = panel.bench._safe_snapshot(target, plan, execution_mode='full')
    for field in ('cases', 'run_count', 'case_count'):
        require(frozen[field] == current[field], f'与322的冻结范围不同 {field}')
    require({r['key']: r['params'] for r in frozen['candidates']} ==
            {r['key']: r['params'] for r in current['candidates']}, '实物参数变化')
    proof = Batch.objects.get(key=compat.KEY, coordinate__active=True).plan['bindings']
    info['identity'] = version
    info['actions'] = {}
    for spec, (p, t, a) in info['selected'].items():
        row = tasks.SimcProfile.objects.get(pk=p)
        apl, talent = src.SimcApl.objects.get(pk=a), src.SimcTalentString.objects.get(pk=t)
        require(compat.compatible(target.specs.get(spec_key=spec).backend, row, talent, apl), '面板绑定未核准')
        info['actions'][spec] = proof[compat.fingerprint(row, talent, apl)][-1]
    token = hash_of(info)
    if action == 'preview':
        panel.compose_preview(target, plan, transform=compat.revised)
        return dict(confirm=token, identity=version, selected=info['selected'], slots=2148)
    require(confirm == token and (batch is None or hash_of(batch.plan) == token), '面板预演或绑定变化')
    if not batch:
        require(action == 'queue', '还未投递')
        panel.check_projection(target, 2136)
        panel.install(info['new'])
        ex = panel.bench.create_execution(target, requested_by=target.created_by_id, execution_mode='full',
                                          expected_plan_hash=info['after'], _stage_5ed=True)
        ex.config_snapshot['trinket34'] = version
        ex.config_hash = hash_of(ex.config_snapshot)
        ex.save(update_fields=['config_snapshot', 'config_hash'])
        panel.pin(ex, version)
        for case in ex.cases.select_related('task__apl_version'):
            freeze(case.task, compat.revised(case.task.apl_version.payload))
        panel.validate_tasks(ex, plan, version, complete=True)
        panel.install(info['old'])
        batch = Batch.objects.create(key=panel.NEXT, name=panel.NEXT, plan=info,
                                    coordinate=dict(phase='staging', active=False, ids=[ex.pk]))
    ids = batch.coordinate['ids']
    last = panel.Execution.objects.get(pk=ids[-1], panel=target)
    if action == 'retry':
        require(last.completed_at and last.status in ('partial', 'failed', 'cancelled'), '没有可补投的执行')
        panel.install(info['new'])
        last = panel.bench.rerun_failed_cases(last, requested_by=target.created_by_id, staged_retry=True)
        panel.validate_tasks(last, plan, version)
        panel.install(info['old'])
        ids.append(last.pk)
        batch.save(update_fields=['coordinate'])
    result = dict(confirm=token, ids=ids, status=last.status)
    if action == 'verify':
        result['proof'] = panel.verify_results(ids, plan, version)
        panel.check_projection(target, 2136)
    return result


class Command(BaseCommand):
    help = '新版暂存重算，资料与饰品分开确认，不切换公开索引'

    def add_arguments(self, parser):
        parser.add_argument('scope', choices=['reference', 'reference8', 'trinket'])
        parser.add_argument('action', choices=['preview', 'queue', 'retry', 'verify', 'status', 'withdraw'])
        parser.add_argument('--confirm', default='')

    def handle(self, scope, action, confirm='', **kwargs):
        if scope != 'trinket' and action in ('queue', 'retry', 'withdraw'):
            raise CommandError('旧成绩批次写入已关闭，请在方案管理中试跑并采用')
        key = {'reference': KEY, 'reference8': compat.REFERENCE8, 'trinket': panel.NEXT}[scope]
        if action == 'withdraw' and scope != 'reference8':
            raise CommandError('仅可撤回312旧八目标未领取任务')
        try:
            with acquire_simc_heavy_job_lock(), transaction.atomic():
                batch = Batch.objects.select_for_update().filter(key=key).first()
                if action == 'status':
                    require(batch, '未投递')
                    ids = batch.coordinate['ids']
                    if scope == 'reference':
                        ids = {k: v for k, v in ids.items() if
                               batch.plan['originals'][k][-1]['simulation_params']['desired_targets'] == 1}
                    result = dict(confirm=hash_of(batch.plan), identity=batch.plan['identity'], ids=ids)
                    if scope != 'trinket':
                        result['counts'] = dict(Counter(src.Result.objects.filter(
                            pk__in=ids.values()).values_list('status', flat=True)))
                    else:
                        result['status'] = panel.Execution.objects.get(pk=ids[-1]).status
                else:
                    if scope == 'trinket':
                        result = trinkets(action, identity(), batch, confirm)
                    else:
                        result = references(action, identity(), batch, confirm, replace=scope == 'reference8')
                self.stdout.write(str(result))
        except (ValueError, KeyError, SimcHeavyJobLockBusy) as exc:
            raise CommandError(str(exc)) from exc

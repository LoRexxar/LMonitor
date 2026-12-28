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


def reference_plan():
    source = Batch.objects.get(pk=308, key=src.KEY, coordinate__active=True)
    ids = set(source.plan['rows'])
    tank = tanks()
    visible = set(src._read_queryset().filter(config__use_ptr=True).values_list('result_id', flat=True))
    require(len(ids) == 108 and visible == ids | tank.keys(), '原公开索引变化')
    rows = src.originals().filter(pk__in=visible).select_related(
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


def submit(r, snapshot, payload, version):
    kwargs = dict(user_id=r.requested_by_id, profile_id=r.profile_id, talent_string_id=r.talent_id,
                  apl_id=r.apl_id, template_id=src.TEMPLATE, backend_id=src.BACKEND, is_admin=True)
    task = tasks.create_task_from_prepared(prepared=tasks.prepare_task_creation(**kwargs), **kwargs,
            name=f'新版暂存 · {r.config.spec_key} · {r.pk}', mode='normal', is_benchmark_task=True,
            simulation_params=snapshot['simulation_params'], benchmark_queue_priority=20, ptr_reference=True)
    require(freeze(task, payload) == snapshot['resources'], '创建期间资源变化')
    SimcTask.objects.filter(pk=task.pk).update(execution_owner=SimcTask.EXECUTION_OWNER_AGENT)
    return src.Result.objects.create(config=r.config, profile=r.profile, talent=r.talent, apl=r.apl,
        requested_by_id=r.requested_by_id, scenario=r.scenario, task=task, status='submitted', snapshot=snapshot,
        signature=hash_of([snapshot, version, r.pk]), selection=dict(batch=KEY, identity=version, stage='final',
            winner=False, baseline=r.talent_id, source=dict(agent_probe=True, original=r.pk)))


def references(action, version, batch, confirm):
    slots = reference_plan()
    plan = dict(identity=version, originals={k: [r.task_id, r.requested_by_id, r.signature, snap]
                for k, (r, snap, _) in slots.items()})
    token = hash_of(plan)
    if action == 'preview':
        return dict(confirm=token, identity=version, slots=len(slots))
    require(token == confirm, '请确认资料预演摘要')
    if not batch:
        require(action == 'queue', '还未投递')
        ids = {k: submit(*args, version).pk for k, args in slots.items()}
        batch = Batch.objects.create(key=KEY, name=KEY, plan=plan,
                                     coordinate=dict(active=False, ids=ids, retries=[]))
    require(batch.plan == plan and batch.coordinate['ids'].keys() == slots.keys(), '资料批次变化')
    ids = batch.coordinate['ids']
    rows = src.originals().select_for_update().filter(pk__in=ids.values()).in_bulk()
    counts = Counter()
    for k, (r, snap, payload) in slots.items():
        row = rows[ids[k]]
        require(row.selection['source']['original'] == r.pk and row.selection['identity'] == version
                and row.selection['batch'] == KEY and not row.selection['winner'] and row.snapshot == snap
                and (row.config_id, row.profile_id, row.talent_id, row.apl_id, row.scenario_id)
                == (r.config_id, r.profile_id, r.talent_id, r.apl_id, r.scenario_id), f'{k} 暂存绑定不符')
        if action == 'retry' and row.status in ('failed', 'cancelled'):
            require(not row.task.simulation_runs.filter(status='running').exists(), '任务仍在执行')
            batch.coordinate['retries'].append(row.pk)
            row = submit(r, snap, payload, version)
            ids[k] = row.pk
        if action == 'verify':
            task = row.task
            require(src.scenes.score(src.Result.objects.filter(pk=row.pk), version, snap, agent_probe=True)
                    and task.apl_version.payload == payload and task.simulation_params == snap['simulation_params']
                    and task.artifacts.filter(artifact_type='html_report', run__task=task, run__status='completed',
                                              file_size__gt=0, content_hash__regex='^[0-9a-f]{64}$').exists()
                    and all([getattr(task, kind+'_version').resource_id, getattr(task, kind+'_version').content_hash]
                            == bound for kind, bound in snap['resources'].items()), f'{k} 结果或凭据未就绪')
        counts[row.status] += 1
    if action == 'retry':
        batch.save(update_fields=['coordinate'])
    return dict(counts=dict(counts), confirm=token, ids=ids, verified=action == 'verify')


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
        parser.add_argument('scope', choices=['reference', 'trinket'])
        parser.add_argument('action', choices=['preview', 'queue', 'retry', 'verify', 'status'])
        parser.add_argument('--confirm', default='')

    def handle(self, scope, action, confirm='', **kwargs):
        key = KEY if scope == 'reference' else panel.NEXT
        try:
            with acquire_simc_heavy_job_lock(), transaction.atomic():
                batch = Batch.objects.select_for_update().filter(key=key).first()
                if action == 'status':
                    require(batch, '未投递')
                    ids = batch.coordinate['ids']
                    result = dict(confirm=hash_of(batch.plan), identity=batch.plan['identity'], ids=ids)
                    if scope == 'reference':
                        result['counts'] = dict(Counter(src.Result.objects.filter(
                            pk__in=ids.values()).values_list('status', flat=True)))
                    else:
                        result['status'] = panel.Execution.objects.get(pk=ids[-1]).status
                else:
                    fn = references if scope == 'reference' else trinkets
                    result = fn(action, identity(), batch, confirm)
                self.stdout.write(str(result))
        except (ValueError, KeyError, SimcHeavyJobLockBusy) as exc:
            raise CommandError(str(exc)) from exc

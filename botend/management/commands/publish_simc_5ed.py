"""只切换本批 PTR 专精资料的公开投影，保留原任务、方案及饰品执行。"""
import json
import re

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import F

from botend.services import simc_5ed as compat, simc_reference_ranking_index as index
from botend.services import simc_reference_rankings as rankings
from botend.services.simc_composer import SIMC_RAID_BUFF_VALUES
from botend.services.simc_heavy_job_lock import acquire_simc_heavy_job_lock, SimcHeavyJobLockBusy
from . import rerun_simc_5ed as stage
from .rerun_simc_5ed import Batch, hash_of, require, src


def mapping(base, eight):
    ids = base.coordinate['ids']
    fresh = eight.coordinate['ids']
    prior = eight.plan['replaces']
    require(len(ids) == len(set(ids.values())) == 152 and len(fresh) == 75
            and fresh.keys() == prior.keys() <= ids.keys()
            and all(ids[k] == v for k, v in prior.items())
            and len(set(fresh.values())) == 75 and set(fresh.values()).isdisjoint(ids.values()),
            '分场最终映射不符')
    return {**ids, **fresh}


def evidence(slots, ids, version, active):
    rows = src.originals().select_for_update().select_related(
        'task__profile_version', 'task__talent_version', 'task__apl_version', 'task__template_version'
    ).in_bulk(ids.values())
    require(len(rows) == len(ids), '最终报告不全')
    checks = {}
    for k, (r, snap, payload) in slots.items():
        row = rows[ids[k]]
        task = row.task
        key = compat.REFERENCE8 if r.scenario_id == 4 else compat.REFERENCE
        decision = dict(batch=key, identity=version, stage='final', winner=active,
                        baseline=r.talent_id, source=dict(agent_probe=True, original=r.pk))
        require(row.selection == decision and row.snapshot == snap
                and row.signature == hash_of([snap, version, r.pk])
                and (row.config_id, row.profile_id, row.talent_id, row.apl_id, row.scenario_id, row.requested_by_id)
                == (r.config_id, r.profile_id, r.talent_id, r.apl_id, r.scenario_id, r.requested_by_id)
                and task.user_id == r.requested_by_id and task.is_benchmark_task and task.mode == 'normal'
                and (task.profile_id, task.talent_string_id, task.apl_id, task.template_id, task.backend_id)
                == (r.profile_id, r.talent_id, r.apl_id, src.TEMPLATE, src.BACKEND), f'{k} 绑定或署名变化')
        run = task.simulation_runs.select_for_update().get(status='completed')
        artifact = task.artifacts.select_for_update().filter(
            artifact_type='html_report', run=run).order_by('-created_at', '-pk').first()
        require(artifact and artifact.file_size > 0 and re.fullmatch('[0-9a-f]{64}', artifact.content_hash)
                and src.scenes.score(src.Result.objects.filter(pk=row.pk), version, snap, agent_probe=True)
                and task.apl_version.payload == payload and task.simulation_params == snap['simulation_params']
                and all([getattr(task, kind+'_version').resource_id, getattr(task, kind+'_version').content_hash]
                        == bound for kind, bound in snap['resources'].items()), f'{k} 实跑凭据不符')
        stage.compose8(task, r.config.spec_key, run, single=r.scenario_id == 3)
        if r.scenario_id == 3:
            require(set(task.simulation_params['raid_buffs']) == set(SIMC_RAID_BUFF_VALUES), '单体不是全团辅')
        checks[k] = [row.pk, task.pk, run.pk, run.input_hash, artifact.pk, artifact.content_hash, row.dps]
    return list(rows.values()), checks


def switch(receipt, rows, scene, configs, active):
    params = receipt.plan['after' if active else 'before']
    index.Scenario.objects.filter(pk=scene.pk).update(simulation_params=params)
    for row in rows:
        row.selection = dict(row.selection, winner=active)
    src.Result.objects.bulk_update(rows, ['selection'])
    receipt.coordinate['active'] = active
    receipt.save(update_fields=['coordinate'])
    index.refresh_configs(configs)


def check_public(ids, version, active):
    expected = set(ids.values()) if active else set(map(int, ids))
    visible = src._read_queryset().filter(config__use_ptr=True)
    bound = visible.filter(result__config_id=F('config_id'), result__scenario_id=F('scenario_id'),
                           result__profile_id=F('profile_id'), result__talent_id=F('talent_id'),
                           result__apl_id=F('apl_id'))
    matched = {n for n, spec, actual in bound.values_list('result_id', 'spec_key', 'config__spec_key')
               if spec == actual}
    require(visible.count() == 152 and matched == expected,
            '公开结果或原绑定漂移')
    if active:
        require(visible.filter(recommended_revision=version['revision'], recommended_agent_id=13,
                recommended_sha256=version['sha256'], recommended_backend=version['backend'],
                recommended_build=version['build']).count() == 152, '推荐身份不符')
    for scene, count, heroes in ((3, 77, 66), (4, 75, 64)):
        obj = index.Scenario.objects.select_related('settings__template').get(pk=scene)
        _, projected = rankings._scene_rows(obj.settings, obj)
        require(len(projected) == count and len(rankings._hero_winners(projected)) == heroes,
                f'场景 {scene} 底表或英雄树不符')


@transaction.atomic
def release(action, confirm):
    configs = list(index.Config.objects.select_for_update().filter(
        use_ptr=True, settings_id=2).order_by('pk').values_list('pk', flat=True))
    index.Settings.objects.select_for_update().get(pk=2, use_ptr=True)
    scenes = index.Scenario.objects.select_for_update().filter(settings_id=2, is_enabled=True).in_bulk()
    require(set(scenes) == {3, 4}, '场景变化')
    publications = index.SimcReferencePublication.objects.select_for_update().filter(use_ptr=True, is_published=True)
    pubs = list(publications.values_list('pk', flat=True))
    for field in ('profiles', 'talents', 'apls'):
        through = getattr(index.SimcReferencePublication, field).through
        list(through.objects.select_for_update().filter(simcreferencepublication_id__in=pubs).values_list('pk', flat=True))
    locked = Batch.objects.select_for_update()
    legacy = locked.get(pk=308, key=src.KEY, coordinate__active=True)
    locked.get(pk=311, key=compat.KEY, coordinate__active=True)
    base = locked.get(pk=312, key=compat.REFERENCE, coordinate__active=False)
    eight = locked.get(pk=314, key=compat.REFERENCE8, coordinate__active=False)
    receipt = locked.filter(key=compat.PUBLIC).first()
    active = bool(receipt and receipt.coordinate['active'])
    version = base.plan['identity']
    require(version['backend'] == version['revision'] == compat.REV and version['ptr'] is True
            and version['build'] == src.BUILD and version['agent'] == 13 and version['patch'] == compat.PATCH
            and re.fullmatch('[0-9a-f]{64}', version['sha256']), '冻结身份不符')
    ids = mapping(base, eight)
    before = receipt.plan['before'] if receipt else scenes[4].simulation_params
    after = src.sim.ptr_combat_params(before)
    require(scenes[4].simulation_params == (after if active else before), '八目标参数漂移')
    originals = set(map(int, ids))
    list(src.originals().select_for_update().select_related('task').filter(pk__in=originals).order_by('pk'))
    list(index.Entry.objects.select_for_update().filter(config_id__in=configs).values_list('pk', flat=True))
    history = set(legacy.coordinate['archive'])
    require(len(history) == 251 and history.isdisjoint(originals) and set(src.OWNED_SCENES) <= history,
            '308 归档范围变化')
    check_public(ids, version, active)
    slots = stage.reference_plan(published_ids=set(ids.values()) if active else None, before=before)
    corrected, plan8 = stage.replacement(slots, version, 'verify', '')
    require(plan8 == eight.plan and set(slots) == set(ids), '314 与 312 原计划不符')
    rows, checks = evidence({**slots, **corrected}, ids, version, active)
    archive = {}
    for k, (r, _, _) in slots.items():
        require(r.status == 'completed' and (not r.selection or r.selection.get('winner'))
                and r.task.current_status == 2 and r.task.is_active and r.task.artifacts.filter(
                    artifact_type='html_report', run__task=r.task, run__status='completed').exists(),
                f'{k} 原报告不可读')
        archive[k] = compat.seal(r)
    plan = dict(before=before, after=after, checks=checks, parent=hash_of(plan8), archive=archive)
    state = dict(active=active, ids=ids, archive=archive)
    token = hash_of(plan)
    require(not receipt or (receipt.plan == plan and receipt.coordinate == state), '发布凭据漂移')
    if action == 'verify':
        require(active, '未发布')
    if action in ('publish', 'rollback'):
        require(confirm == token, '请确认预演摘要')
        desired = action == 'publish'
        if active != desired:
            if not receipt:
                receipt = Batch.objects.create(key=compat.PUBLIC, name='PTR 单体及八目标资料', plan=plan, coordinate=state)
            switch(receipt, rows, scenes[4], configs, desired)
            active = desired
            check_public(ids, version, active)
    require(index.Entry.objects.filter(result_id__in=history).count() == len(history)
            and all(src.archived_reports(pk).exists() for pk in src.OWNED_SCENES), '308 归档槽位或归属发生变化')
    return dict(active=active, confirm=token, identity=version, single=77, eight=75, ids=ids)


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument('action', choices=['preview', 'publish', 'verify', 'rollback'])
        parser.add_argument('--confirm', default='')

    def handle(self, action, confirm='', **kwargs):
        if action in ('publish', 'rollback'):
            raise CommandError('旧成绩批次写入已关闭，请在方案管理中试跑并采用')
        try:
            with acquire_simc_heavy_job_lock():
                result = release(action, confirm)
        except (ValueError, SimcHeavyJobLockBusy) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result, ensure_ascii=False, sort_keys=True))

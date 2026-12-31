"""方案试跑与公开资料之间的发布边界。"""
from hashlib import file_digest

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q

from botend.models import SchemeTrial, SchemeEvent, SimcApl
from .simc_schemes import (KEY, locked, index, sim, tasks, digest, release, visible, _read_queryset,
                           fingerprint, signature, require, content_hash, composed)
from .simc_reference_proof import evidence
from .simc_artifacts import _validated_result
from . import simc_agent_oss as storage


def check_file(task, run, artifact):
    require(run.task_id == task.pk and run.status == 'completed' and artifact.task_id == task.pk
            and artifact.run_id == run.pk and artifact.artifact_type == 'html_report'
            and artifact.file_size > 0 and storage.SHA256_RE.fullmatch(artifact.content_hash),
            '报告不属于本次执行或摘要缺失')
    if artifact.file_path.startswith('simc_warlock9/'):
        from . import simc_warlock9
        require(task.execution_owner == 'local' and run.lease_agent_id is None
                and task.reference_simulation.selection.get('batch') == simc_warlock9.KEY
                and simc_warlock9.report_bytes(artifact), '历史专用报告归属或内容不符')
        return
    if artifact.file_path.startswith('simc_agent_results/'):
        try:
            require(artifact.file_path == storage.object_key_for_run(run) and run.lease_token_hash,
                    '节点报告路径或租约不符')
            html, verified = storage.download_report_html(artifact.file_path, expected_size=artifact.file_size,
                expected_sha256=artifact.content_hash, expected_lease_fence=run.lease_token_hash)
            require(html and verified == artifact.content_hash, '节点报告摘要不符')
        except storage.ReportStorageError as exc:
            raise ValueError('节点报告无法下载或验真失败，未切换。请稍后重试。') from exc
        return
    require(artifact.file_path.startswith('simc_results/'), '未知报告来源')
    location = _validated_result(task, task.result_file, run)
    require(location and location[1] == artifact.file_path and location[0].stat().st_size == artifact.file_size,
            '原生报告缺失或路径变化')
    with location[0].open('rb') as stream:
        require(file_digest(stream, 'sha256').hexdigest() == artifact.content_hash, '原生报告摘要变化')


def frozen_for(trial):
    row, version = trial.result, trial.version
    slot = version.slot
    require(row.config_id == slot.scheme.config_id and row.scenario_id == slot.scene_id
            and row.talent.is_system and row.talent.owner_user_id is None, '方案场景或天赋归属变化')
    frozen = sim.execution_snapshot(row.config, row.profile, row.talent, version.source_apl, row.scenario)
    require(version.fingerprint == fingerprint(frozen, version.content)
            and row.apl.active_unique_key == f'system:global:scheme:{version.pk}'
            and row.apl.source == (SimcApl.SOURCE_PTR_RESULT if row.config.use_ptr else 'retail_result')
            and row.apl.is_active and row.apl.is_system and not row.apl.is_selectable
            and row.apl.owner_user_id is None and row.apl.content.strip() == version.content.strip()
            and row.apl.validated_content_hash == content_hash(row.apl.content), '资源、权限或有效循环已变化')
    frozen['resources']['apl'] = [row.apl_id, digest(tasks._build_apl_payload(row.apl, row.talent))]
    require(frozen == row.snapshot and row.signature == signature(row, version, trial.baseline_id,
            trial.generation, trial.request_key, trial.input_hash), '试跑冻结输入或绑定已变化')
    engine = row.selection['identity']
    options = row.task.mode_params or {}
    if not trial.published and 'dw_fit' in engine:
        from .simc_enhancement125 import matches_scope
        require(type(engine['dw_fit']) is bool and matches_scope(frozen, row.talent), '拟合参数与原场景不一致')
    require(options.get('dw_fit') is engine.get('dw_fit') and ('dw_fit' in options) == ('dw_fit' in engine),
            '任务拟合选项与预演不一致')
    return frozen


def receipt(trial):
    row = trial.result
    frozen = frozen_for(trial)
    measured = evidence(row, row.selection['identity'], frozen)
    run = row.task.simulation_runs.get(pk=measured[1])
    engine = row.selection['identity']
    if 'dw_fit' in engine:
        require(run.resource_manifest.get('dw_fit') is engine['dw_fit'], '实际拟合参数与预演不一致')
    if 'dw_fit' in engine or engine.get('variant'):
        require(run.lease_token_hash and run.artifacts.filter(pk=measured[3],
                file_path__startswith='simc_agent_results/').exists(), '缺少租约报告')
    require(content_hash(composed(row.task, run=run)) == trial.input_hash, '执行与预验输入不一致')
    return dict(seal=release.seal(row), measured=measured)


def managed_filter():
    # 必须仍有同一条公开授权，专用循环本身不进入公开组合矩阵。
    publication = index.SimcReferencePublication.objects.filter(is_published=True,
        spec_key=OuterRef('result__config__spec_key'), use_ptr=OuterRef('result__config__use_ptr'),
        profiles=OuterRef('result__profile_id'), talents=OuterRef('result__talent_id'),
        apls=OuterRef('version__source_apl_id'))
    trials = SchemeTrial.objects.filter(Exists(publication), published=True, imported=False,
        result_id=OuterRef('result_id'), version__slot__current_id=F('result_id'),
        version__slot__scheme__config_id=OuterRef('config_id'), version__slot__scene_id=OuterRef('scenario_id'),
        version__source_apl__is_active=True, version__source_apl__is_selectable=True,
        version__source_apl__owner_user_id=None, version__source_apl__is_system=True)
    return Q(Exists(trials), result__selection__batch=KEY, result__apl_id=F('apl_id'),
             result__talent_id=F('talent_id'), result__profile_id=F('profile_id'),
             talent__is_system=True, talent__owner_user_id=None,
             apl__is_selectable=False, apl__source__in=SimcApl.RESULT_SOURCES)


def projection(row):
    try:
        trial = row.scheme_trial
        if (not trial.published or trial.imported or trial.version.slot.current_id != row.pk
                or trial.receipt.get('seal') != release.seal(row)):
            return None
        return frozen_for(trial)
    except (ValueError, KeyError, TypeError, ObjectDoesNotExist):
        return None


def archive(result_id, use_ptr):
    trial = SchemeTrial.objects.filter(result_id=result_id, published=True, result__config__use_ptr=use_ptr,
        result__status='completed', result__task__is_active=True, result__task__current_status=2).first()
    if not trial or not trial.result.talent_id or trial.receipt.get('seal') != release.seal(trial.result):
        return None
    row = trial.result
    if trial.imported:
        return _read_queryset(archived_id=result_id, use_ptr=use_ptr,
            archived_single=row.apl.source == SimcApl.SOURCE_PTR_RESULT).first()
    # 同版多次采用会复用同一个索引位置；逐次核对已采用的签章和执行记录。
    try:
        frozen_for(trial)
        task, run, code, artifact, html = trial.receipt['measured']
        if not row.task.simulation_runs.filter(task_id=task, pk=run, status='completed',
                input_hash=code, lease_agent_id=row.selection['identity']['agent'],
                artifacts__pk=artifact, artifacts__task_id=task, artifacts__content_hash=html,
                artifacts__artifact_type='html_report').exists():
            return None
    except (ValueError, KeyError, ObjectDoesNotExist):
        return None
    return index.Entry(result=row, config=row.config, scenario=row.scenario, profile=row.profile,
                       talent=row.talent, apl=row.apl, spec_key=row.config.spec_key, is_current=False)


def report_binding(row, verify=False):
    runs = row.task.simulation_runs
    artifacts = row.task.artifacts
    if not verify:
        runs = runs.select_for_update()
        artifacts = artifacts.select_for_update()
    run = runs.get(status='completed')
    artifact = artifacts.get(run=run, artifact_type='html_report')
    if verify:
        check_file(row.task, run, artifact)
    return (row.pk, row.task_id, run.pk, run.lease_token_hash, run.input_hash, artifact.pk,
            artifact.file_path, artifact.file_size, artifact.content_hash)


def decide(slot, user, trial_id, action, generation, reason):
    # 先在事务外下载，锁内复核所有归属字段，网络等待不占用全局场景设置锁。
    checked = None
    if action in ('adopt', 'rollback'):
        trial = SchemeTrial.objects.get(pk=trial_id, version__slot=slot, result__status='completed')
        require(trial.version.slot.generation == generation and not trial.declined and
                (trial.published if action == 'rollback' else trial.generation == generation and not trial.published),
                '试跑基线已变化或状态不允许切换')
        checked = report_binding(trial.result, verify=True)
    return switch(slot, user, trial_id, action, generation, reason, checked)


@transaction.atomic
def switch(slot, user, trial_id, action, generation, reason, checked):
    slot = locked(slot)
    config = slot.scheme.config
    trial = SchemeTrial.objects.select_for_update().get(pk=trial_id, version__slot=slot)
    row = index.Result.objects.select_for_update().get(pk=trial.result_id)
    trial.result = row
    require(reason.strip() and len(reason) <= 300, '请填写本次决定的原因')
    require(slot.generation == generation and not trial.declined, '当前版已切换或该尝试已保留原版，请刷新')
    previous = slot.current
    if action in ('adopt', 'keep'):
        require(not trial.published and trial.baseline_id == slot.current_id and trial.generation == generation,
                '试跑基线已经变化，请重新比较')
    if action == 'keep':
        trial.declined = True
        trial.save(update_fields=['declined'])
    else:
        require(action in ('adopt', 'rollback') and row.pk != slot.current_id, '无效的切换')
        require(report_binding(row) == checked, '验真后报告或执行发生变化')
        if previous:
            require(visible(config).filter(result=previous).exists() and
                    previous.scheme_trial.receipt['seal'] == release.seal(previous), '当前成绩或授权已变化')
        if action == 'rollback':
            require(trial.published and archive(row.pk, config.use_ptr), '未发布或旧凭据已经失效')
            if not trial.imported:
                require(receipt(trial) == trial.receipt, '原执行证据发生变化')
        else:
            trial.receipt = receipt(trial)
            trial.published = True
            trial.save(update_fields=['receipt', 'published'])
        slot.current = row
        slot.generation += 1
        slot.save(update_fields=['current', 'generation'])
        index.refresh_configs([config.pk])
        require(visible(config).filter(result=row).exists()
                and not visible(config).filter(result__scheme_trial__version__slot=slot).exclude(result=row).exists(),
                '切换后未得到唯一可见的成绩，请检查授权、场景和节点')
    SchemeEvent.objects.create(slot=slot, actor=user, previous=previous, trial=trial,
        action={'adopt':'采用', 'keep':'保留当前', 'rollback':'回退'}[action], reason=reason.strip())

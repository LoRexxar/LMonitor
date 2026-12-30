"""同一已发布 PTR 方案换独立循环。预演、单次实跑、验收、切换和回退分别确认。"""
import json
import re
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from botend.models import SimcApl, SimcSceneBatch, SimcTask
from botend.services import simc_5ed as release, simc_reference_ranking_index as index
from botend.services import simc_single_apl as single, simc_release_71601 as src
from botend.services.simc_apl.authoritative_validator import RestrictedSimcValidator
from botend.services.simc_apl.publish import content_hash
from botend.services.simc_apl.validation import validate_payload
from botend.services.simc_heavy_job_lock import acquire_simc_heavy_job_lock, SimcHeavyJobLockBusy
from botend.services.simc_run_control import build_frozen_run_input, _output_filename
from botend.services.simc_trinket34 import require
from botend.services.task_resolver import resolve_task
from . import rerun_simc_5ed as stage

tasks = src.sim.tasks
digest = single.digest


def composed(task, content=None, run=None):
    resolved = resolve_task(task)
    if content is not None:
        resolved.apl_content = content
    code, _ = build_frozen_run_input(task, run or SimpleNamespace(candidate_params={}),
                                     'validation.html', enrich_hero=False, scene_strict=True, resolved=resolved)
    return code


def non_actions(code):
    return [line for line in code.splitlines() if line.strip() and not line.lstrip().startswith(('#', 'actions'))]


def validate(old, content, engine, code):
    backend = old.config.backend
    proof = SimcSceneBatch.objects.get(key=release.KEY, coordinate__active=True).plan
    require(backend.is_active and not backend.is_updating and proof['chain'] == release.CHAIN
            and stage.digest(backend.simc_path) == proof['sha256']
            and backend.current_version == engine['revision'] == release.REV
            and src.scenes.identity(old.config, engine['agent']) == engine, '原节点或后端实测身份不一致')
    release.check_reference8_input(code, old.config.spec_key, single=old.snapshot['simulation_params']['desired_targets'] == 1)
    validator = RestrictedSimcValidator(backend.simc_path, catalog_revision=engine['revision'],
        binary_revision=backend.current_version, temp_root=getattr(settings, 'SIMC_APL_VALIDATION_TEMP_ROOT', None))
    result = validate_payload(content, mode='both', authoritative_validator=validator,
                              validation_context={'validation_input': code})
    require(result['structural_valid'] and result['authoritative_valid'],
            '新循环未通过结构或原生验证：' + str(result.get('authoritative_status')))
    return result['diagnostics']


def evidence(row, engine, frozen):
    task = row.task
    require(task.is_benchmark_task and task.mode == 'normal' and task.user_id == row.requested_by_id
            and task.simulation_params == frozen['simulation_params'] and task.backend_id == row.config.backend_id
            and task.profile_id == row.profile_id and task.talent_string_id == row.talent_id
            and task.apl_id == row.apl_id and task.template_id == row.config.template_id, '任务绑定漂移')
    for k, bound in frozen['resources'].items():
        version = getattr(task, k + '_version')
        require([version.resource_id, version.content_hash] == bound and digest(version.payload) == version.content_hash,
                '冻结版本不符：' + k)
    require(row.snapshot == frozen and src.scenes.score(index.Result.objects.filter(pk=row.pk), engine, frozen,
                                                       agent_probe=True), '成绩未完成或执行凭据不符')
    run = task.simulation_runs.select_for_update().get(status='completed')
    require(run.resource_manifest.get('output_filename', _output_filename(run)) == _output_filename(run),
            '原生报告文件名变化')
    stage.compose8(task, row.config.spec_key, run, single=frozen['simulation_params']['desired_targets'] == 1)
    html = task.artifacts.select_for_update().get(run=run, artifact_type='html_report')
    require(html.file_size > 0 and re.fullmatch('[0-9a-f]{64}', html.content_hash), '缺少原生报告')
    return [task.pk, run.pk, run.input_hash, html.pk, html.content_hash]


def submit(old, plan, diagnostics, code):
    engine = plan['identity']
    original = plan.get('prior', {}).get('new', old.pk)
    apl = SimcApl.objects.create(name=plan['name'], source=SimcApl.SOURCE_PTR_RESULT,
        spec=old.apl.spec, class_name=old.apl.class_name, content=plan['content'], is_system=True,
        is_selectable=False, sync_version=engine['revision'], validation_revision=engine['revision'],
        validation_game_build=engine['build'], validated_content_hash=content_hash(plan['content']),
        validation_status=SimcApl.VALIDATION_VALID, validated_at=timezone.now(),
        validation_diagnostics=[*diagnostics, dict(code='ptr_result_origin', report=original)])
    # 原组合走完整资源锁和兼容校验。事务内仅替换新任务的循环及其版本，提交前不可领取。
    args = dict(user_id=old.requested_by_id, profile_id=old.profile_id, template_id=old.task.template_id,
                talent_string_id=old.talent_id, apl_id=old.apl_id, backend_id=old.task.backend_id, is_admin=True)
    frozen = deepcopy(old.snapshot)
    task = tasks.create_task_from_prepared(prepared=tasks.prepare_task_creation(**args), **args,
        name=f'单方案循环 · {original}', simulation_params=frozen['simulation_params'],
        is_benchmark_task=True, ptr_reference=True, benchmark_queue_priority=old.task.queue_priority)
    require(all(getattr(task, k + '_version_id') == getattr(old.task, k + '_version_id')
                for k in ('profile', 'talent', 'template')), '原版本变化')
    payload = tasks._build_apl_payload(apl, old.talent)
    task.apl = apl
    task.apl_version = tasks._create_or_reuse_version('apl', apl.pk, payload)
    task.execution_owner = SimcTask.EXECUTION_OWNER_AGENT
    task.save(update_fields=['apl', 'apl_version', 'execution_owner'])
    frozen['resources']['apl'] = [apl.pk, digest(payload)]
    require(task.simulation_params == frozen['simulation_params'] and composed(task) == code,
            '新任务最终输入与原生验证不一致')
    return index.Result.objects.create(config=old.config, profile=old.profile, talent=old.talent, apl=apl,
        requested_by_id=old.requested_by_id, scenario=old.scenario, task=task, status='submitted', snapshot=frozen,
        signature=stage.hash_of([frozen, engine, original]), selection=decision(old, engine, False))


def decision(old, engine, active):
    return dict(batch=single.KEY, identity=engine, stage='final', winner=active, baseline=old.talent_id,
                source=dict(agent_probe=True, original=old.pk))


def visible():
    return set(src._read_queryset().filter(config__use_ptr=True).values_list('result_id', flat=True))


@transaction.atomic
def execute(action, original, name, content, confirm):
    config = index._locked_config(index.Result.objects.get(pk=original).config_id)
    rows = src.originals().select_for_update().select_related('task')
    before = rows.get(pk=original, config__use_ptr=True, selection__winner=True)
    old = before
    if before.selection.get('batch') == single.KEY:
        old = rows.get(pk=before.selection['source']['original'], config=config, selection__winner=True)
    key = f'{single.KEY}-{original}'
    batch = SimcSceneBatch.objects.select_for_update().filter(key=key).first()
    state = batch.coordinate if batch else {}
    active = state.get('active', False)
    previous = str(old.selection.get('source', {}).get('original'))
    require(release.publication().get('ids', {}).get(previous) == old.pk and
            old.selection['batch'] in (release.REFERENCE, release.REFERENCE8)
            and old.talent.is_system and old.talent.owner_user_id is None, '只接受已发布的 PTR 系统方案')
    engine = old.selection['identity']
    current = visible()
    current_id = state.get('new') if active else original
    require(current_id in current and not state.get('superseded_by'), '原方案或已发布后继不再可见')
    frozen = src.sim.execution_snapshot(config, old.profile, old.talent, old.apl, old.scenario)
    release.project_apl(frozen, old.apl, old.talent)
    require(old.signature == stage.hash_of([frozen, engine, int(previous)]), '原签名不符')
    proof = evidence(old, engine, frozen)
    require(composed(old.task, run=old.task.simulation_runs.get()) == composed(old.task),
            '原任务存在额外候选覆盖')
    prior = None
    if original != old.pk:
        # 授权和资源仍取自最初的公开组合；上一版必须是本槽相邻且凭据完整的已发布结果。
        chain = next((c for c in single.chains() if c[0]['new'] == current_id), [])
        pos = int(active)
        require(len(chain) > pos, '缺少上一版发布凭据')
        item = chain[pos]
        parent_key = f"{single.KEY}-{item.get('prior', {}).get('new', old.pk)}"
        parent = SimcSceneBatch.objects.select_for_update().get(key=parent_key)
        prior = single.predecessor(parent.key, item)
        bound = deepcopy(frozen)
        bound['resources']['apl'] = [before.apl_id, digest(tasks._build_apl_payload(before.apl, old.talent))]
        require(parent.coordinate['receipt'] == item and item['new'] == original and item['old'] == old.pk
                and (not active or single.previous_entry(original) is not None)
                and item['original_seal'] == release.seal(old) and item['new_seal'] == release.seal(before)
                and item['identity'] == engine and single.slot(item, old) and single.slot(item, before)
                and item['apl'] == before.apl_id and item['version'] == before.task.apl_version_id
                and before.apl.source == SimcApl.SOURCE_PTR_RESULT and before.apl.is_active
                and before.apl.is_system and not before.apl.is_selectable and before.apl.owner_user_id is None
                and before.apl.has_current_validation((engine['revision'], engine['build']))
                and item['measured'] == evidence(before, engine, bound)
                and composed(before.task, run=before.task.simulation_runs.get()) == composed(old.task, before.apl.content),
                '上一版绑定或执行证据已变化')
    if batch:
        name = name or batch.plan['name']
        content = content or batch.plan['content']
    require(name and name != before.apl.name and len(name) <= 120 and content
            and src.actions(content) != src.actions(before.task.apl_version.payload['content'])
            and all(line.startswith('actions') for line in content.splitlines()), '请给出独立名称和纯动作文件')
    code = composed(old.task, content)
    require(src.actions(code) == src.actions(content) and non_actions(code) == non_actions(composed(old.task)),
            '合成动作不一致或非动作参数变化')
    plan = dict(name=name, content=content, old=old.pk, original_seal=release.seal(old), identity=engine,
                proof=proof, validation_input=content_hash(code))
    if prior:
        plan['prior'] = prior
    token = digest(plan)
    if not batch:
        require(action in ('preview', 'submit'), '尚未提交')
        require(not SimcApl.objects.filter(active_unique_key=SimcApl.result_key(original)).exists(),
                '该报告已有专用循环')
        diagnostics = validate(old, content, engine, code)
        if action == 'preview':
            return dict(confirm=token, original=original, root=old.pk, prior=prior, proof=proof, identity=engine, content=content_hash(content),
                        validation_input=plan['validation_input'], non_actions=len(non_actions(code)))
        require(confirm == token, '须确认原输入和新循环摘要')
        row = submit(old, plan, diagnostics, code)
        state = dict(active=False, new=row.pk, apl=row.apl_id, task=row.task_id, scoped_key=True)
        batch = SimcSceneBatch.objects.create(key=key, name=key, coordinate=state, plan=plan)
    require(plan == batch.plan, '计划变化，禁止重复投递')
    row = rows.get(pk=state['new'], apl_id=state['apl'], task_id=state['task'])
    expected_key = (SimcApl.result_key(original) if state.get('scoped_key')
                    else f'system:global:{SimcApl.SOURCE_PTR_RESULT}:{old.apl.spec.strip().lower()}')
    require(row.apl.active_unique_key == row.apl._compute_active_unique_key() == expected_key,
            '专用循环与原报告不匹配')
    summary = dict(original=original, root=old.pk, new=row.pk, apl=row.apl_id, task=row.task_id, status=row.status, active=active)
    if action in ('preview', 'submit') and row.status != 'completed':
        return dict(summary, confirm=token)
    apl = row.apl
    slot = dict(config_id=config.pk, scenario_id=old.scenario_id, talent_id=old.talent_id, profile_id=old.profile_id)
    require(single.slot({'slot': slot}, row) and row.selection == decision(old, engine, active)
            and row.requested_by_id == old.requested_by_id and apl.source == SimcApl.SOURCE_PTR_RESULT
            and apl.is_system and apl.is_active and not apl.is_selectable and apl.owner_user_id is None
            and apl.content == content and apl.name == name and apl.spec == old.apl.spec
            and apl.has_current_validation((engine['revision'], engine['build'])), '新方案或专用循环变化')
    frozen['resources']['apl'] = [apl.pk, digest(tasks._build_apl_payload(apl, old.talent))]
    require(row.signature == stage.hash_of([frozen, engine, original]), '新签名不符')
    measured = evidence(row, engine, frozen)
    require(composed(row.task, run=row.task.simulation_runs.get()) == code, '领取输入与原生验证不一致')
    row.selection = decision(old, engine, True)
    receipt = dict(slot=slot, old=old.pk, new=row.pk, original_apl=old.apl_id, apl=apl.pk, task=row.task_id,
                   signature=row.signature, original_signature=old.signature, content=content_hash(content),
                   version=row.task.apl_version_id, owner=old.requested_by_id,
                   original_seal=plan['original_seal'], new_seal=release.seal(row), identity=engine, measured=measured)
    if prior:
        receipt['prior'] = prior
    seal = digest(receipt)
    require(not state.get('receipt') or (receipt == state['receipt'] and seal == state['seal']), '发布凭据漂移')
    if action in ('publish', 'rollback'):
        require(confirm == seal, '须确认实跑验收摘要')
        desired = action == 'publish'
        if desired != active:
            row.selection['winner'] = desired
            index.Result.objects.filter(pk=row.pk).update(selection=row.selection)
            if prior:
                parent.coordinate['active'] = not desired
                if desired:
                    parent.coordinate['superseded_by'] = row.pk
                else:
                    parent.coordinate.pop('superseded_by')
                parent.save(update_fields=['coordinate'])
            batch.coordinate = dict(state, active=desired, receipt=receipt, seal=seal)
            batch.save(update_fields=['coordinate'])
            index.refresh_configs([config.pk])
            expected = (current - {original if desired else row.pk}) | {row.pk if desired else original}
            require(visible() == expected and release.archived(int(previous))
                    and (not desired or release.archived(original))
                    and (not prior or release.archived(old.pk)), '切换后公开范围或历史回读不符')
            summary['active'] = desired
            transaction.on_commit(lambda: cache.delete('simc_ref_ver:ptr'))
    return dict(summary, confirm=seal, dps=row.dps, proof=measured)


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument('action', choices=['preview', 'submit', 'verify', 'publish', 'rollback'])
        parser.add_argument('--original', required=True, type=int)
        parser.add_argument('--name', default='')
        parser.add_argument('--apl', type=Path)
        parser.add_argument('--confirm', default='')

    def handle(self, action, original, name, apl, confirm, **kwargs):
        try:
            content = apl.read_text(encoding='utf-8-sig').strip() if apl else ''
            with acquire_simc_heavy_job_lock():
                result = execute(action, original, name.strip(), content, confirm)
        except (ValueError, OSError, SimcHeavyJobLockBusy, ObjectDoesNotExist, tasks.TaskCreationError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result, ensure_ascii=False))

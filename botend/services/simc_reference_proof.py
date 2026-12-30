"""单场资料共用的原生校验与冻结回执核对。"""
import re
from types import SimpleNamespace

from django.conf import settings

from botend.services import simc_reference_ranking_index as index, simc_release_71601 as src
from botend.services.simc_single_apl import digest
from botend.services.simc_apl.authoritative_validator import RestrictedSimcValidator
from botend.services.simc_apl.validation import validate_payload
from botend.services.simc_run_control import build_frozen_run_input, _output_filename
from botend.services.simc_trinket34 import require
from botend.services.task_resolver import resolve_task


def composed(task, content=None, run=None):
    resolved = resolve_task(task)
    if content is not None:
        resolved.apl_content = content
    code, _ = build_frozen_run_input(task, run or SimpleNamespace(candidate_params={}),
                                     'validation.html', enrich_hero=False, scene_strict=True, resolved=resolved)
    return code


def non_actions(code):
    return [line for line in code.splitlines() if line.strip() and not line.lstrip().startswith(('#', 'actions'))]


def native(backend, content, engine, code):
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
    code, _ = build_frozen_run_input(task, run, _output_filename(run), enrich_hero=False, scene_strict=True)
    require(src.digest(code) == run.input_hash, '领取输入已变化')
    html = task.artifacts.select_for_update().get(run=run, artifact_type='html_report')
    require(html.file_size > 0 and re.fullmatch('[0-9a-f]{64}', html.content_hash), '缺少原生报告')
    return [task.pk, run.pk, run.input_hash, html.pk, html.content_hash]

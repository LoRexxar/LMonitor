"""仅供两场已授权风暴使者方案试跑。引擎归属和榜单可比性分别验真。"""
from hashlib import file_digest, sha256
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db.models import F

from botend.models import SchemeTrial, SimcAgent
from simc_patches.variants.enhancement125 import variant as v
from . import simc_5ed as release, simc_scene_selection as scenes
from .simc_reference_simulations import normalized_snapshot
from .simc_trinket34 import require

KEY = 'enhancement125'
SPEC = 'shaman_enhancement'
CODES = {
    (1, 300): 'ab07e995180382a2cd763143ecaffed2a55fec9e1fe92d410419cf9899f4bae6',
    (8, 120): '2a621d31bfb8c7c5d8828fa208878f561704ec3201172500aae1c2e38c76e992',
}


def eligible(slot):
    config = slot.scheme.config
    if not (config.use_ptr and config.spec_key == SPEC and slot.current_id and config.backend.current_version == v.REV):
        return False
    root = roots(slot).select_related('result__talent', 'version').first()
    return bool(root and matches_scope(root.version.inputs, root.result.talent))


def roots(slot):
    return SchemeTrial.objects.filter(version__slot=slot, imported=True, published=True,
        result__config_id=slot.scheme.config_id, result__scenario_id=slot.scene_id,
        result__selection__identity__sha256=v.PARENT, result__selection__winner=True,
        result__selection__batch__in=[release.REFERENCE, release.REFERENCE8])


def matches_scope(inputs, talent):
    params = inputs['simulation_params']
    code = CODES.get((params.get('desired_targets'), params.get('max_time')))
    return (talent is not None and inputs['spec'] == SPEC and inputs['use_ptr'] is True and params.get('iterations') == 10000
            and code == sha256(talent.talent.strip().encode()).hexdigest())


def origin(slot, inputs, talent):
    require(matches_scope(inputs, talent), '专用引擎仅接受已核两场原天赋')
    root = roots(slot).select_related('version', 'result__config', 'result__task', 'result__talent').first()
    require(root and root.receipt.get('seal') == release.seal(root.result)
            and root.result.talent_id == talent.pk and root.version.inputs == inputs
            and normalized_snapshot(root.result.snapshot) == inputs,
            '原公开槽、资源、授权凭据或场景参数不符')
    engine = root.result.selection['identity']
    require(engine['revision'] == v.REV and engine['build'] == v.BUILD and engine.get('patch') == release.PATCH
            and engine['ptr'] is True, '原场景父引擎不符')
    return root.result_id


def identity(slot, inputs, talent):
    parent = origin(slot, inputs, talent)
    backend = slot.scheme.config.backend
    agent = backend.agents.filter(host_identifier=v.HOST, task_scope=SimcAgent.TASK_SCOPE_BENCHMARK_ONLY).first()
    engine = agent and scenes.measured_claim(agent, True)
    require(engine and agent.is_online() and engine['revision'] == v.REV and engine['build'] == v.BUILD
            and engine['sha256'] == v.BINARY and engine.get('patch') == v.PATCH,
            '专用节点离线、任务范围或构建凭据不符，未改用默认节点')
    return dict(engine, backend=backend.current_version, variant=KEY, parent=parent)


def check_trial(trial):
    row = trial.result
    engine = row.selection['identity']
    require(engine.get('variant') == KEY and engine['sha256'] == v.BINARY and engine['revision'] == v.REV
            and engine['ptr'] is True and engine['build'] == v.BUILD and engine.get('patch') == v.PATCH
            and engine.get('parent') == origin(trial.version.slot, trial.version.inputs, row.talent),
            '专用试跑与原场景不符')


def validator_path():
    path = Path(settings.BASE_DIR) / 'var' / 'simc_enhancement125' / 'simc'
    require(path.is_file() and not path.is_symlink() and not path.parent.is_symlink(), '缺少专用原生验证程序')
    with path.open('rb') as stream:
        require(file_digest(stream, 'sha256').hexdigest() == v.BINARY, '专用原生验证程序摘要不符')
    return str(path)


def comparable(engine, state):
    return (state and tuple(state['prior']) == (v.REV, v.PARENT, v.BUILD)
            and engine.get('parent') in state['others'])


def approved(rows, state):
    # 只在冷读涉及专版时核对至多两个槽。历史验真不依赖当前心跳。
    ids = {r.pk for r in rows if r.recommended and r.revision == (v.REV, v.BINARY, v.BUILD)}
    if not ids or not state:
        return set()
    accepted = set()
    trials = SchemeTrial.objects.filter(result_id__in=ids, imported=False, published=True,
        version__slot__current_id=F('result_id')).select_related(
        'version__slot__scheme', 'result__task', 'result__config', 'result__talent')
    for trial in trials:
        row = trial.result
        try:
            check_trial(trial)
            engine = row.selection['identity']
            if (not comparable(engine, state) or row.scenario_id != trial.version.slot.scene_id
                    or row.config_id != trial.version.slot.scheme.config_id
                    or trial.receipt.get('seal') != release.seal(row)):
                continue
            task, run_id, code, artifact, html = trial.receipt['measured']
            run = row.task.simulation_runs.get(pk=run_id, task_id=task, status='completed', input_hash=code,
                lease_agent__host_identifier=v.HOST, artifacts__pk=artifact, artifacts__task_id=task,
                artifacts__content_hash=html, artifacts__artifact_type='html_report')
            if (run.lease_token_hash and run.resource_manifest.get('scene_strict') is True
                    and run.result_summary.get('valid') is True and run.result_summary.get('dps') == row.dps
                    and scenes.verified_run(run.resource_manifest.get('scene_claim'), run.lease_agent_id,
                                            run.result_summary, engine)):
                accepted.add(row.pk)
        except (ValueError, KeyError, TypeError, ObjectDoesNotExist):
            continue
    return accepted

"""按当前公开基线独立补缺，初筛与未发布成绩不进入公共索引。"""
from hashlib import sha256
import math
from pathlib import Path
from types import SimpleNamespace
import re

from django.db import transaction

from botend.constants.hero_talents import HERO_SUBTREE_ID_TO_NAME, hero_subtree_name_zh
from botend.models import (SimcAgent, SimcSceneBatch, SimcApl, SimcReferencePublication, SimcReferenceSimulation as Result,
                           SimcReferenceSimulationConfig as Config, SimcTalentString)
from botend.services import simc_reference_simulations as sim, simc_scene_validation as validation
from botend.services.simc_hero_talents import _simc_spec_identity
from botend.services.simc_ptr_native import CHOICE_NODE_ERROR, check_observed_parents, observed_selection
from botend.services.simc_reference_ranking_index import refresh_configs
from botend.services.simc_scene_sources import sources
from botend.services.simc_resource_names import scene_title, unique_title
from botend.wow.talents.build_code import TalentBuildCodeDecoder, TalentBuildCodeEncoder, _build_node_key
from botend.wow.talents.metadata import TalentMetadataProvider
from botend.wow.talents.versioning import TalentVersionResolver


def talent_version(ptr):
    # 编解码器只取本分支的活动元数据，不切换全站默认槽位。
    return TalentVersionResolver.get_active_by_key('ptr' if ptr else 'retail')


def scene_capabilities(agent):
    caps = agent.capabilities
    scene = caps.get('scene_binary') if isinstance(caps, dict) else None
    return scene if isinstance(scene, dict) else {}


def matches_agent(agent, version):
    cap = scene_capabilities(agent)
    return (agent.pk == version['agent'] and agent.binary_available and agent.is_active
            and agent.task_scope != SimcAgent.TASK_SCOPE_REGULAR_ONLY
            and (not version.get('dw_fit') or cap.get('dw_fit') is True)
            and cap.get('binary_identity_status') == 'ok'
            and cap.get('binary_revision') == agent.current_version == version['revision']
            and cap.get('binary_sha256') == version['sha256']
            and ('patch' not in version or agent.capabilities.get('native_patchset_sha256') == version['patch'])
            and cap.get('ptr_dbc_build' if version['ptr'] else 'dbc_build') == version['build'])


def measured_claim(agent, ptr):
    cap = scene_capabilities(agent)
    revision = cap.get('binary_revision') or ''
    digest = cap.get('binary_sha256') or ''
    build = cap.get('ptr_dbc_build' if ptr else 'dbc_build') or ''
    proof = dict(agent=agent.pk, revision=revision, ptr=ptr, sha256=digest, build=build)
    if (re.fullmatch('[0-9a-f]{40}', revision) and re.fullmatch('[0-9a-f]{64}', digest)
            and build and matches_agent(agent, proof)):
        patch = agent.capabilities.get('native_patchset_sha256')
        if ptr and re.fullmatch('[0-9a-f]{64}', str(patch)):
            proof['patch'] = patch
        return proof


def verified_run(claim, agent_id, summary, version):
    # 认领清单来自当时节点的实测，完成摘要来自该租约实际进程，两者必须独立吻合。
    if not claim or agent_id != claim.get('agent') or summary.get('scene_sha256') != claim.get('sha256'):
        return False
    if any(claim.get(k) != version[k] for k in ('agent', 'revision', 'build', 'ptr', 'sha256')):
        return False
    if 'patch' in version and claim.get('patch') != version['patch']:
        return False
    observed = summary.get('simc_identity') or {}
    prefix = observed.get('revision') or ''
    return (bool(re.fullmatch('[0-9a-f]{7,40}', prefix)) and claim['revision'].startswith(prefix)
            and observed.get('build') == claim['build'] and observed.get('ptr') is claim['ptr'])


def identity(config, agent_id=None, *, scheme=False, fit=None):
    """采用本分支在线节点的最新实测构建。后台版本和天赋库仅记作来源。"""
    metadata = None if scheme else talent_version(config.use_ptr).current_build
    pattern = r'\d+\.\d+\.\d+\.\d+'
    if not scheme and not re.fullmatch(pattern, metadata or ''):
        raise ValueError('分支天赋版本缺少完整构建')
    agents = config.backend.agents.filter(is_active=True, binary_available=True).exclude(
        task_scope=SimcAgent.TASK_SCOPE_REGULAR_ONLY).order_by('pk')
    from simc_patches.variants.enhancement125 import variant
    eligible = []
    for agent in agents:
        if agent.host_identifier == variant.HOST or scene_capabilities(agent).get('binary_sha256') == variant.BINARY:
            continue
        proof = measured_claim(agent, config.use_ptr)
        if not proof or not agent.is_online() or not re.fullmatch(pattern, proof['build']):
            continue
        if scheme:
            # 按能力选取，领取和验收仍核对这次冻结的完整身份。
            if agent_id and agent.pk != agent_id:
                continue
            if fit and (scene_capabilities(agent).get('dw_fit') is not True or 'patch' not in proof):
                continue
            if fit is not None:
                proof.update(dw_fit=fit)
            return dict(proof, backend=config.backend.current_version)
        # 不把正式服的 DBC 当成 PTR，也不因同一资料片的小版本差异而修改全站天赋库。
        if proof['build'].split('.')[:2] != metadata.split('.')[:2]:
            continue
        eligible.append(proof)
    if scheme:
        raise ValueError('没有已实测拟合开关的普通节点' if fit else '没有可执行本分支试跑的在线节点')
    if not eligible:
        raise ValueError(f'没有可执行的已核验节点，天赋库 {metadata}，请核对分支、任务范围、心跳和二进制探测')
    latest = max(eligible, key=lambda v: tuple(map(int, v['build'].split('.'))))['build']
    current = [v for v in eligible if v['build'] == latest and (not agent_id or v['agent'] == agent_id)]
    if not current:
        raise ValueError(f'指定节点没有可执行的已核验构建，当前最新为 {latest}')
    if len({v['sha256'] for v in current}) > 1:
        raise ValueError('在线执行节点存在不同引擎，请用 --agent 指定已验证节点')
    version = dict(current[0], backend=config.backend.current_version)
    if metadata != latest:
        version['talent_build'] = metadata
    return version


def same_engine(version, current):
    if 'patch' in version and current.get('patch') != version['patch']:
        return False
    # 后端安装标记和解码数据可独立更新。每次计算仍须匹配冻结节点及完整二进制身份。
    return all(version.get(k) == current[k] for k in ('agent', 'revision', 'build', 'ptr', 'sha256'))


def observed_version(version):
    return {k: version[k] for k in ('build', 'revision', 'ptr')}


def candidate_snapshot(config, profile, talent, apl, scene, baseline, stage, agent_probe=False):
    if agent_probe:
        # 只从公开原方案取得已授权的同树 APL 变体，候选本身不取得选择权限。
        base = SimcTalentString.objects.get(pk=baseline)
        frozen = sim.execution_snapshot(config, profile, base, apl, scene)
        prefix = SimcTalentString.SCENE_PREFIXES[int(config.use_ptr)]
        key = prefix + str(apl.pk) + ':' + sha256(talent.talent.encode()).hexdigest()
        if (not talent.is_system or not talent.is_active or talent.owner_user_id is not None
                or sim.canonical_simc_profile_key(talent.spec, '') != config.spec_key
                or talent.is_ptr != config.use_ptr
                or talent.default_apl_id not in (None, apl.pk)
                or not re.fullmatch(r'[A-Za-z0-9+/]{26,2000}', talent.talent)
                or [hero_subtree_name_zh(h) for h in talent.hero_talent_names] !=
                   [hero_subtree_name_zh(h) for h in base.hero_talent_names]):
            raise ValueError('节点校验候选与原方案不匹配')
        if talent.system_key != key:
            if not talent.is_selectable or not SimcReferencePublication.objects.filter(
                    spec_key=config.spec_key, use_ptr=config.use_ptr, is_published=True, talents=talent).exists():
                raise ValueError('候选已撤回')
        if apl.ptr_prepared_allows_talent(talent.talent) and (
                apl.content_for_talent(talent.talent) != apl.content_for_talent(base.talent)):
            raise ValueError('候选 APL 变体已变化')
        frozen['resources']['talent'] = [talent.pk, sim.tasks._compute_content_hash(
            sim.tasks._build_talent_payload(talent))]
        if stage == 'screen':
            frozen['simulation_params']['iterations'] = 1500
        return frozen
    scope = None
    if (talent.system_key or '').startswith(SimcTalentString.SCENE_PREFIXES):
        if not SimcReferencePublication.objects.filter(
                spec_key=config.spec_key, use_ptr=config.use_ptr, is_published=True,
                profiles=profile, talents=baseline, apls=apl).exists():
            raise ValueError('原方案已撤回')
        scope = dict(profiles=[profile.pk], talents=[talent.pk], apls=[apl.pk])
    frozen = sim.execution_snapshot(config, profile, talent, apl, scene, published_resources=scope)
    if stage == 'screen':
        frozen['simulation_params']['iterations'] = 1500
    return frozen


def verify_code(spec, code, nodes):
    if not re.fullmatch(r'[A-Za-z0-9+/]{26,2000}', code) or not TalentBuildCodeDecoder.decode_node_states(
            code, nodes, strict=True):
        raise ValueError('无效天赋串')
    return observed_selection(spec, code, nodes)


def validation_input(config, profile, code, content, scene):
    from botend.services.simc_run_control import build_frozen_run_input
    resolved = SimpleNamespace(
        profile_payload=sim.tasks._build_profile_payload(profile), talent_payload={'talent': code},
        resource_metadata={'profile': {'spec': config.spec_key}}, template_content=config.template.content,
        apl_content=content, simulation_params=dict(sim.execution_params(scene), iterations=2))
    body, _ = build_frozen_run_input(SimpleNamespace(user_id=None), SimpleNamespace(candidate_params={}),
                                     output_filename='validation.html', resolved=resolved, enrich_hero=False)
    return '\n'.join(line for line in body.splitlines() if not line.startswith(('html=', 'json2=', 'threads='))) + (
        '\nitem_db_source=local\nstrict_parsing=1\nthreads=1\n')


def native_check(binary, config, profile, code, content, scene, version, receipts=None):
    """使用与派发相同的合成器，保留场景、装备、模板、增益和套装。"""
    from botend.controller.plugins.simc.SimcMonitor import SimcMonitor
    body = validation_input(config, profile, code, content, scene)
    result = (validation.read_receipt(receipts, body, version) if receipts else
              validation.execute(Path('.cache/scene-validation'), Path(binary), body, version))
    summary = SimcMonitor.validate_simulation_semantics(result['stdout'])
    observed = summary.get('simc_identity') or {}
    if observed and len(observed['revision']) < 40 and version['revision'].startswith(observed['revision']):
        observed['revision'] = version['revision']
    if observed != observed_version(version):
        raise RuntimeError(f'预检引擎不匹配，实测 {observed}，冻结 {observed_version(version)}')
    if result['returncode'] or not summary['valid']:
        raise ValueError(f"原生验证失败，实测 {summary.get('simc_identity')}，目标 {observed_version(version)}")


def bind(apl, code, content):
    if apl.source != SimcApl.SOURCE_PTR_PREPARED or apl.ptr_prepared_allows_talent(code):
        if apl.content_for_talent(code) != content:
            raise ValueError('分树 APL 不一致')
        return
    scope = apl._ptr_hero_coverage()
    key = sha256(code.encode()).hexdigest()
    scope['verified_talent_hashes'].append(key)
    if content != apl.content:
        scope.setdefault('talent_content_variants', {})[key] = content
    apl.save(update_fields=['validation_diagnostics'])


def candidates(config, pub, profile, base, apl, scene, version, evidence, binary, apply, warnings, export_dir, receipts, agent_validation):
    targets = scene.simulation_params['desired_targets']
    spec = config.spec_key
    provider = TalentMetadataProvider(talent_version=talent_version(config.use_ptr))
    nodes = provider.get_decoder_node_list(_simc_spec_identity(spec)[0])
    hero, points = verify_code(spec, base.talent, nodes)
    label = hero_subtree_name_zh(HERO_SUBTREE_ID_TO_NAME[hero])
    if [hero_subtree_name_zh(n) for n in base.hero_talent_names] != [label]:
        raise ValueError('原方案英雄树标签不符')
    content = apl.content_for_talent(base.talent)
    public = {t.talent: t for t in pub.talents.filter(is_active=True, is_selectable=True,
                                                       is_system=True, owner_user_id=None).order_by('-pk')}
    public[base.talent] = base
    pool = dict(sources(config, targets, evidence, version, warnings))
    for code, talent in sorted(public.items(), key=lambda pair: (
            not (pair[1].system_key or '').startswith('guide:'),
            not (pair[1].system_key or '').startswith(('simc_upstream:', 'ptr_prepared:')), pair[1].pk)):
        if not (talent.system_key or '').startswith(SimcTalentString.SCENE_PREFIXES):
            pool.setdefault(code, dict(label=talent.name))
    cross_build = 'talent_build' in version
    if cross_build and not agent_validation:
        raise ValueError('天赋库与执行构建不同，请指定执行节点并启用严格节点校验')
    baseline_source = pool.pop(base.talent, {})
    if not baseline_source or baseline_source.get('statistical'):
        baseline_source = dict(label='原方案 · ' + base.name)
    if cross_build:
        baseline_source = dict(baseline_source, agent_probe=True)
    result = []
    try:
        if config.use_ptr:
            check_observed_parents(points, nodes)
        result.append((base, baseline_source))
    except ValueError as exc:
        warnings.append(f'原方案仅用于确认英雄树与点数，排除出候选：{exc}')
    # 先保护当前同场景同树的正式优胜和攻略席位，再按观测证据补齐。
    previous = config.ranking_entries.filter(profile=profile, apl=apl, scenario=scene, is_current=True,
        talent__hero_talent_names=base.hero_talent_names).order_by('-result__dps', 'pk').values_list(
            'talent__talent', flat=True)
    protected = []
    for code in previous:
        if code != base.talent and code in public:
            pool.setdefault(code, dict(label=public[code].name))
            protected.append(code)
            break
    guides = [code for code, t in public.items() if code in pool and (t.system_key or '').startswith('guide:')
              and t.hero_talent_names == base.hero_talent_names]
    tags = ('单体', '单目标') if targets == 1 else ('大秘境', '多目标', '范围')
    guides.sort(key=lambda code: not any(tag in public[code].name for tag in tags))
    protected.extend(guides[:1])
    used_names = set(SimcTalentString.objects.filter(spec=spec, is_system=True, owner_user_id=None)
                     .values_list('name', flat=True))
    attempted = len(result)
    for code in dict.fromkeys([*protected, *pool]):
        source = pool[code]
        if attempted == 5:
            break
        try:
            other, selected = verify_code(spec, code, nodes)
            if config.use_ptr:
                check_observed_parents(selected, nodes)
            if other != hero or sum(selected.values()) != sum(points.values()):
                continue
            talent = public.get(code)
            if talent and (talent.default_apl_id not in (None, apl.pk) or
                           [hero_subtree_name_zh(n) for n in talent.hero_talent_names] != [label]):
                continue
            if not talent:
                prefix = SimcTalentString.SCENE_PREFIXES[int(config.use_ptr)]
                key = prefix + str(apl.pk) + ':' + sha256(code.encode()).hexdigest()
                talent = SimcTalentString.objects.filter(system_key=key).first()
                if not talent:
                    title = scene_title(label, config.use_ptr, targets)
                    if config.use_ptr:
                        usage = '单体' if targets == 1 else f'{targets}目标'
                        origin = 'WCL' if source.get('report') else '站内模拟'
                        title = f'{label} · {origin} · {usage}'
                    name = unique_title(title, used_names)
                    used_names.add(name)
                    talent = SimcTalentString(name=name, spec=spec, talent=code,
                                              is_system=True, default_apl=apl, hero_talent_names=[label], system_key=key)
            if talent.talent != code or not talent.is_active:
                continue
            if not talent.is_selectable and not (talent.system_key or '').startswith(SimcTalentString.SCENE_PREFIXES):
                continue
            needs_check = (cross_build or not talent.pk or source.get('statistical') or
                           (talent.system_key or '').startswith(SimcTalentString.SCENE_PREFIXES) or
                           apl.source == SimcApl.SOURCE_PTR_PREPARED and not apl.ptr_prepared_allows_talent(code))
            attempted += 1
            if needs_check:
                if agent_validation:
                    source = dict(source, agent_probe=True)
                elif not apply:
                    warnings.append('待原生验证：' + source['label'])
                    if export_dir:
                        validation.export(export_dir, validation_input(config, profile, code, content, scene), version)
                elif not binary and not receipts:
                    raise RuntimeError('新增或统计候选需提供 --binary 或 --validation-results 对应版本原生校验')
                else:
                    native_check(binary, config, profile, code, content, scene, version, receipts)
            if apl.ptr_prepared_allows_talent(code) and apl.content_for_talent(code) != content:
                continue
            result.append((talent, source))
        except (ValueError, KeyError) as exc:
            warnings.append(str(exc))
    if not result:
        raise ValueError("没有符合前置条件的同树候选")
    return label, result


def score(rows, version, frozen, agent_probe=False):
    for row in rows.filter(status='completed', dps__gt=0, task__is_active=True, task__current_status=2):
        if row.selection and row.selection.get('identity', {}).get('sha256') != version['sha256']:
            continue
        if sim.normalized_snapshot(row.snapshot) != frozen:
            continue
        runs = list(row.task.simulation_runs.values('status', 'result_summary', 'lease_agent_id', 'resource_manifest')[:2])
        if len(runs) != 1 or runs[0]['status'] != 'completed':
            continue
        summary = runs[0]['result_summary'] or {}
        manifest = runs[0]['resource_manifest'] or {}
        if agent_probe and manifest.get('scene_strict') is not True:
            continue
        claim = manifest.get('scene_claim')
        if (summary.get('valid') is True and verified_run(claim, runs[0]['lease_agent_id'], summary, version)
                and math.isfinite(row.dps) and summary.get('dps') == row.dps):
            error = summary.get('dps_error')
            row.margin = error if isinstance(error, (float, int)) and math.isfinite(error) and error >= 0 else row.dps * 0.001
            return row


def corrected_choice(spec, nodes, code, trait, hero_label, baseline, references):
    """仅移除已被实跑否定的选择位。同树公开码须证实同位置、同条目为单选。"""
    matches = [n for n in nodes if n.get('talent_id') == trait]
    if len(matches) != 1:
        raise ValueError('无法定位唯一的冲突节点')
    node = matches[0]
    key = _build_node_key(node)
    states = TalentBuildCodeDecoder.decode_node_states(code, nodes, strict=True)
    state = states.get(key, {})
    options = node.get('choice_options') or []
    index = state.get('choice_selection')
    if (not state.get('purchased') or not state.get('is_choice_node') or node.get('apex_entries')
            or node.get('tree_type') not in ('class', 'spec', 'hero')
            or len(options) < 2 or index >= len(options)
            or any(o.get('talent_id') != trait for o in options)
            or sum(o.get('node_id') == node.get('node_id') for o in options) != 1
            or options[index].get('node_id') != node.get('node_id')):
        raise ValueError('原方案与冲突选项无法证明同一可见单选条目')
    expected = verify_code(spec, code, nodes)
    # 批次冻结中文名称，原码、失败码和佐证码解出的是数字子树 ID。
    hero, _ = verify_code(spec, baseline, nodes)
    if (hero != expected[0] or hero not in HERO_SUBTREE_ID_TO_NAME
            or hero_subtree_name_zh(HERO_SUBTREE_ID_TO_NAME[hero]) != hero_label):
        raise ValueError('纠正候选与原方案英雄树不一致')
    for reference in references:
        other = TalentBuildCodeDecoder.decode_node_states(reference, nodes, strict=True).get(key, {})
        if not other.get('purchased') or other.get('is_choice_node') is not False:
            continue
        try:
            ref_hero, ranks = verify_code(spec, reference, nodes)
        except ValueError:
            continue
        if ref_hero == hero and node['node_id'] in ranks:
            break
    else:
        raise ValueError('缺少同树公开单选码佐证')

    def encode():
        selected = [dict(node_id=n['node_id'], tree_type=n['tree_type'], **states[_build_node_key(n)])
                    for n in nodes if _build_node_key(n) in states]
        return TalentBuildCodeEncoder.encode_node_states(code, nodes, selected)

    if encode() != code:
        raise ValueError('无法无损回写原始天赋串')
    state.update(is_choice_node=False, choice_selection=0)
    fixed = encode()
    if (not fixed or TalentBuildCodeDecoder.decode_node_states(fixed, nodes, strict=True) != states
            or verify_code(spec, fixed, nodes) != expected):
        raise ValueError('纠正后的天赋选点或英雄树发生变化')
    return fixed, states


def native_rejection(rows, talent, version):
    """仅接受本批节点严格执行后回传的明确天赋错误，断连与未知失败仍须续办。"""
    row = rows.filter(status='failed').first()
    if not row or not row.task_id:
        return None
    run = row.task.simulation_runs.filter(status='failed', lease_agent_id=version['agent']).first()
    if not run or not run.completion_id:
        return None
    manifest = run.resource_manifest or {}
    claim = manifest.get('scene_claim') or {}
    if not manifest.get('scene_strict') or any(claim.get(k) != version[k] for k in (
            'revision', 'build', 'ptr', 'sha256', 'agent')):
        return None
    error = run.error_detail or ''
    if re.search(r'timed? out|timeout|cancelled|lease expired', error, re.I):
        return None
    reason = re.search(r"Hash '" + re.escape(talent.talent) + r"': ([^\r\n]+)", error)
    if CHOICE_NODE_ERROR.search(error):
        diagnostic = reason and CHOICE_NODE_ERROR.fullmatch(reason[1].strip())
        if not diagnostic or len(CHOICE_NODE_ERROR.findall(error)) != 1:
            return None
        from botend.services.simc_run_control import build_frozen_run_input
        if (manifest.get('scene_required') is not True or manifest.get('scene_strict') is not True
                or row.selection.get('stage') != 'screen' or row.selection.get('identity') != version
                or run.task.talent_string_id != talent.pk or run.task.simulation_runs.count() != 1
                or run.task.talent_version.payload.get('talent') != talent.talent
                or not manifest.get('output_filename') or error.count("Hash '") != 1):
            return None
        body, _ = build_frozen_run_input(run.task, run, manifest['output_filename'], enrich_hero=False)
        if sha256(body.encode()).hexdigest() != run.input_hash:
            return None
        return dict(talent=talent.pk, run=run.pk, reason=reason[1], trait=int(diagnostic[1]))
    if reason and not re.search(r'wrong specialization|invalid|malformed|unknown (?:node|trait)|'
                                r'not found|does not match|out of range|too (?:many|few)|insufficient|'
                                r'unsupported (?:version|serialization)', reason[1], re.I):
        return None
    if not reason:
        reason = re.search(r'(invalid talent string|talent node \d+ has invalid choice index)', error, re.I)
    if reason:
        return dict(talent=talent.pk, run=run.pk, reason=reason[1][:300])


def advance(config_id, scene_id, profile_id, apl_id, baseline, *, action='preview', user_id=None,
            evidence=None, binary=None, retry=False, batch='default', agent_id=None,
            export_dir=None, receipts=None, agent_validation=False):
    if agent_validation and (not agent_id or binary or receipts or export_dir):
        raise ValueError('节点校验须单独使用并指定执行节点')
    coordinate = [config_id, scene_id, profile_id, apl_id, baseline]
    key = sim.tasks._compute_content_hash([batch, coordinate])
    if action == 'rollback':
        with transaction.atomic():
            config = Config.objects.select_for_update().get(pk=config_id)
            ids = []
            for old in Result.objects.filter(config=config, scenario_id=scene_id, profile_id=profile_id,
                    apl_id=apl_id, selection__winner=True, selection__batch=key):
                old.selection['winner'] = False
                old.save(update_fields=['selection'])
                ids.append(old.pk)
            refresh_configs([config.pk])
            return dict(status='已撤回', results=ids)
    config = Config.objects.select_related('settings__backend', 'settings__template').get(pk=config_id)
    scene = config.settings.scenarios.get(pk=scene_id, is_enabled=True)
    params = sim.execution_params(scene)
    if params['desired_targets'] < 1 or params['iterations'] != 10000:
        raise ValueError('场景必须为 10000 次且至少有一个目标')
    saved = SimcSceneBatch.objects.filter(key=key).first()
    if saved:
        pinned = saved.plan['identity']['agent']
        if agent_id and agent_id != pinned:
            raise ValueError('续办不能更换执行节点')
        agent_id = pinned
    version = identity(config, agent_id)
    if saved and not same_engine(saved.plan['identity'], version):
        raise ValueError('执行节点或引擎版本已变化，请另起批次')
    if saved:
        version = saved.plan['identity']
    prepared = None
    if not saved:
        if action == 'publish':
            raise ValueError('批次未冻结，须先执行 run')
        pub = SimcReferencePublication.objects.get(spec_key=config.spec_key, use_ptr=config.use_ptr, is_published=True)
        profile, apl, base = pub.profiles.get(pk=profile_id), pub.apls.get(pk=apl_id), pub.talents.get(pk=baseline)
        if base.default_apl_id not in (None, apl.pk):
            raise ValueError('原方案已绑定其他 APL')
        original = sim.execution_snapshot(config, profile, base, apl, scene)
        warnings = []
        if version['revision'] != version['backend']:
            warnings.append(f"执行节点 {version['agent']} 使用 {version['revision']}，后台为 {version['backend']}")
        hero, choices = candidates(config, pub, profile, base, apl, scene, version, evidence, binary,
                                   action == 'run', warnings, export_dir, receipts, agent_validation)
        prepared = original, hero, choices, warnings
    return _advance_locked(coordinate, batch, key, version, prepared, action, user_id, retry)


@transaction.atomic
def _advance_locked(coordinate, batch, key, version, prepared, action, user_id, retry):
    config_id, scene_id, profile_id, apl_id, baseline = coordinate
    config = Config.objects.select_for_update().get(pk=config_id)
    config.settings = sim.SimcReferenceSimulationSettings.objects.select_for_update().get(pk=config.settings_id)
    if not same_engine(version, identity(config, version['agent'])):
        raise ValueError('准备期间运行环境已变化')
    slot = Result.objects.filter(config=config, scenario_id=scene_id, profile_id=profile_id,
                                 apl_id=apl_id, selection__winner=True)
    scene = config.settings.scenarios.select_for_update().get(pk=scene_id, is_enabled=True)
    params = sim.execution_params(scene)
    targets = params['desired_targets']
    if (targets < 1 or params['iterations'] != 10000
            or sim.scenario_for_snapshot(config, {'simulation_params': params}) != scene):
        raise ValueError('请选择唯一的 10000 次有效场景')
    pub = SimcReferencePublication.objects.select_for_update().get(
        spec_key=config.spec_key, use_ptr=config.use_ptr, is_published=True)
    profile = pub.profiles.select_for_update().get(pk=profile_id)
    apl = pub.apls.select_for_update().get(pk=apl_id)
    base = pub.talents.select_for_update().get(pk=baseline)
    if base.default_apl_id not in (None, apl.pk):
        raise ValueError('原方案已绑定其他 APL')
    current = sim.execution_snapshot(config, profile, base, apl, scene)
    frozen_batch = SimcSceneBatch.objects.select_for_update().filter(key=key).first()
    if frozen_batch:
        plan = frozen_batch.plan
        if plan['identity'] != version:
            raise ValueError('批次版本不一致')
        hero, warnings = plan['hero'], plan['warnings']
        resources = SimcTalentString.objects.select_for_update().in_bulk(item['id'] for item in plan['candidates'])
        choices = []
        for item in plan['candidates']:
            talent = resources.get(item['id'])
            if (not talent or talent.default_apl_id not in (None, apl.pk) or
                    candidate_snapshot(config, profile, talent, apl, scene, baseline, 'final', item['source'].get('agent_probe')) != item['input']):
                raise ValueError('本批冻结资源或场景已变化，请另起批次')
            choices.append((talent, item['source']))
    else:
        original, hero, choices, warnings = prepared
        if 'talent_build' in version and not all(src.get('agent_probe') for _, src in choices):
            raise ValueError('跨构建方案必须逐项严格解析')
        if current != original:
            raise ValueError('原生预检期间基线已变化')
        if len(choices) < 3:
            warnings.append('同树可验证候选不足三套')
        if action == 'run':
            entries = []
            for talent, source in choices:
                if talent.pk:
                    locked = SimcTalentString.objects.select_for_update().get(pk=talent.pk)
                    if (sim.tasks._build_talent_payload(locked) != sim.tasks._build_talent_payload(talent)
                            or locked.default_apl_id not in (None, apl.pk)):
                        raise ValueError('候选在原生预检期间发生变化')
                    talent = locked
                else:
                    talent.is_selectable = not source.get('agent_probe')
                    talent.save()
                if not source.get('agent_probe'):
                    bind(apl, talent.talent, apl.content_for_talent(base.talent))
                    if not talent.is_selectable:
                        talent.is_selectable = True
                        talent.save(update_fields=['is_selectable'])
                entries.append(dict(id=talent.pk, source=source, input=candidate_snapshot(
                    config, profile, talent, apl, scene, baseline, 'final', source.get('agent_probe'))))
            SimcSceneBatch.objects.create(key=key, name=batch, coordinate=coordinate,
                plan=dict(identity=version, hero=hero, candidates=entries, warnings=warnings))
    apply = action == 'run'
    out = dict(batch=batch, coordinate=coordinate, config=config_id, scenario=scene_id, targets=targets,
               warnings=warnings, queued=[], reused=[], rejected=[], identity=version, hero=hero,
               candidates=[dict(id=t.pk, **s) for t, s in choices])
    if any(not t.pk or (not s.get('agent_probe') and apl.source == SimcApl.SOURCE_PTR_PREPARED
                        and not apl.ptr_prepared_allows_talent(t.talent)) for t, s in choices):
        return dict(out, status='待校验')

    def lookup(talent, source, stage, enqueue):
        probe = source.get('agent_probe', False)
        frozen = candidate_snapshot(config, profile, talent, apl, scene, baseline, stage, probe)
        rows = sim.matching_simulations(config, frozen).filter(
            scenario=scene, profile=profile, talent=talent, apl=apl).order_by('-pk')
        hit = score(rows, version, frozen, probe)
        if hit:
            out['reused'].append(hit.pk)
            return hit
        if not enqueue and not probe:
            return
        own = rows.filter(selection__identity__revision=version['revision'],
                          selection__identity__build=version['build'], selection__identity__agent=version['agent'],
                          selection__identity__sha256=version['sha256'])
        if own.filter(status__in=sim.ACTIVE).exists() or rows.filter(selection__isnull=True, status__in=sim.ACTIVE).exists():
            return
        if probe:
            own = own.filter(selection__source__agent_probe=True)
            rejection = native_rejection(own.filter(selection__batch=key), talent, version)
            if rejection:
                out['rejected'].append(rejection)
                warnings.append(f"{talent.pk} 节点拒绝：{rejection['reason']}")
                return
        if not enqueue:
            return
        if not retry and own.filter(status__in=['failed', 'completed']).exists():
            warnings.append(f'{talent.pk} 失败或版本证据不足，需显式重试')
            return
        out['queued'].append([talent.pk, stage])
        if apply:
            Result.objects.create(config=config, scenario=scene, profile=profile, talent=talent, apl=apl,
                                  requested_by_id=user_id, snapshot=frozen, signature=sim.tasks._compute_content_hash(frozen),
                                  selection=dict(batch=key, identity=version, baseline=baseline, hero=hero, stage=stage,
                                                 source=source, winner=False))

    formal = {t.pk: lookup(t, s, 'final', False) for t, s in choices}
    # 正式跑分的随机波动不能反过来改变已完成初筛的晋级顺序。
    screened = []
    for t, source in choices:
        if any(r['talent'] == t.pk for r in out['rejected']):
            continue
        result = lookup(t, source, 'screen', not formal[t.pk]) or formal[t.pk]
        if not any(r['talent'] == t.pk for r in out['rejected']):
            screened.append(result)
    # 补选由原批失败回执确定，冻结清单和失败记录均不改写。
    repairs = [r for r in out['rejected'] if r.get('trait')]
    if repairs:
        spec = config.spec_key
        provider = TalentMetadataProvider(talent_version=talent_version(config.use_ptr))
        nodes = provider.get_decoder_node_list(_simc_spec_identity(spec)[0])
        failed = {r['talent'] for r in out['rejected']}
        # 不能只比条目点数，购买位和未激活树赠点也必须完全一致。
        equivalents = [(TalentBuildCodeDecoder.decode_node_states(t.talent, nodes, strict=True), t.pk)
                       for t, _ in choices if t.pk not in failed]
        references = pub.talents.filter(is_active=True, is_selectable=True, is_system=True,
                                        owner_user_id=None).values_list('talent', flat=True)
        for rejection in repairs:
            original, source = next(pair for pair in choices if pair[0].pk == rejection['talent'])
            fixed, selected = corrected_choice(
                spec, nodes, original.talent, rejection['trait'], hero, base.talent, references)
            same = next((pk for states, pk in equivalents if states == selected), None)
            if same:
                rejection['equivalent'] = same
                continue
            prefix = SimcTalentString.SCENE_PREFIXES[int(config.use_ptr)]
            system_key = prefix + str(apl.pk) + ':' + sha256(fixed.encode()).hexdigest()
            talent = SimcTalentString.objects.select_for_update().filter(system_key=system_key).first()
            if not talent:
                if not apply:
                    return dict(out, status='待补选')
                used_names = set(SimcTalentString.objects.filter(spec=spec, is_system=True, owner_user_id=None)
                                 .values_list('name', flat=True))
                title = scene_title(hero, config.use_ptr, targets)
                if config.use_ptr:
                    usage = '单体' if targets == 1 else f'{targets}目标'
                    title = f'{hero} · 站内模拟 · {usage}'
                name = unique_title(title, used_names)
                talent = SimcTalentString.objects.create(system_key=system_key, talent=fixed,
                    name=name, spec=spec, hero_talent_names=original.hero_talent_names,
                    is_system=True, is_selectable=False, default_apl=apl)
            if talent.talent != fixed or talent.pk in failed:
                raise ValueError('纠正候选与已有资源冲突')
            rejection['replacement'] = talent.pk
            equivalents.append((selected, talent.pk))
            source = dict(source, corrected_from=original.pk, correction_run=rejection['run'])
            choices.append((talent, source))
            out['candidates'].append(dict(id=talent.pk, **source))
            formal[talent.pk] = lookup(talent, source, 'final', False)
            result = lookup(talent, source, 'screen', not formal[talent.pk]) or formal[talent.pk]
            if not any(r['talent'] == talent.pk for r in out['rejected']):
                screened.append(result)
    if not all(screened):
        return dict(out, status='初筛')
    top = sorted(screened, key=lambda r: (-r.dps, r.talent_id))[:2]
    finalists = {r.talent_id for r in top}
    # 独立更新引擎后，旧版在榜成绩不可复用。用同版复赛重新测量原赢家。
    if any(t.pk == baseline and source.get('incumbent') for t, source in choices):
        if not any(r.talent_id == baseline for r in screened):
            raise ValueError('原赢家未通过新版初筛')
        finalists.add(baseline)
    finalists.update(pk for pk, hit in formal.items() if hit)
    for t, s in choices:
        if t.pk in finalists and not formal[t.pk]:
            formal[t.pk] = lookup(t, s, 'final', True)
    if not all(formal[pk] for pk in finalists):
        return dict(out, status='正式比较')
    ranked = sorted((formal[pk] for pk in finalists), key=lambda r: (-r.dps, r.talent_id))
    best = ranked[0]
    tied = [r for r in ranked if best.dps - r.dps <= math.hypot(best.margin, r.margin)]
    winner = min(tied, key=lambda r: (r.talent_id != baseline, r.talent_id))
    out.update(result=winner.pk, dps=winner.dps, tied=[r.talent_id for r in tied])
    if len(tied) > 1:
        warnings.append('差距在合并误差内，优先原方案，再按天赋编号')
    if action != 'publish':
        return dict(out, status='待发布')
    for old in slot.filter(selection__hero=hero).exclude(pk=winner.pk):
        old.selection['winner'] = False
        old.save(update_fields=['selection'])
    winning_talent, winning_source = next((t, s) for t, s in choices if t.pk == winner.talent_id)
    if winning_source.get('agent_probe'):
        bind(apl, winning_talent.talent, apl.content_for_talent(base.talent))
        if not winning_talent.is_selectable:
            winning_talent.is_selectable = True
            winning_talent.save(update_fields=['is_selectable'])
    if not pub.talents.filter(pk=winner.talent_id).exists():
        pub.talents.add(winner.talent_id)
    decision = dict(batch=key, identity=version, baseline=baseline, hero=hero, stage='final', winner=True,
                    legacy=not winner.selection or winner.selection.get('legacy', False),
                    source=winning_source,
                    finalists=[r.pk for r in ranked], warnings=warnings)
    if winner.selection == decision and config.ranking_entries.filter(result=winner, is_current=True).exists():
        return dict(out, status='已发布')
    winner.selection = decision
    winner.save(update_fields=['selection'])
    refresh_configs([config.pk])
    if not config.ranking_entries.filter(result=winner, is_current=True).exists():
        raise ValueError('当前索引已有更新成绩，请核查')
    return dict(out, status='已发布')

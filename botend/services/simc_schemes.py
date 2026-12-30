"""模拟资料方案。场景是写锁与采用单位，试跑只引用不可变版本。"""
from copy import deepcopy
from hashlib import file_digest
from uuid import uuid4

from django.core import signing
from django.db import transaction
from django.utils import timezone

from botend.constants.hero_talents import normalize_hero_subtree_names_zh, spec_hero_subtree_names
from botend.models import (ReferenceScheme, SchemeScene, SchemeVersion, SchemeTrial, SchemeEvent,
                           SimcApl, SimcSceneBatch, SimcTask)
from . import simc_5ed as release, simc_single_apl as single, simc_reference_ranking_index as index
from . import simc_reference_simulations as sim, simc_scene_selection as scenes
from .simc_reference_proof import composed, non_actions, native
from .simc_reference_rankings import _read_queryset
from .simc_apl.publish import content_hash
from .simc_apl.validation import validate_payload
from .simc_release_71601 import actions
from .simc_trinket34 import require

tasks = sim.tasks
digest = single.digest
KEY = 'reference-scheme'


def hero(talent):
    return '、'.join(normalize_hero_subtree_names_zh(talent.hero_talent_names))


def fingerprint(inputs, content):
    # 引擎与场景参数属于试跑；不因重测增加配装版本。
    return digest([inputs['spec'], inputs['use_ptr'], *[inputs['resources'][k]
                  for k in ('profile', 'talent', 'apl')], content.strip()])


def version_for(slot, user, apl, inputs, content, note, parent):
    return SchemeVersion.objects.get_or_create(slot=slot, fingerprint=fingerprint(inputs, content),
        defaults=dict(number=slot.versions.count()+1, author=user, parent=parent, note=note,
                      source_apl=apl, content=content, inputs=inputs))[0]


def visible(config):
    return _read_queryset(use_ptr=config.use_ptr).filter(config=config)


def history(row):
    if (row.selection or {}).get('batch') != single.KEY:
        return [row]
    chain = next((c for c in single.chains() if c[0]['new'] == row.pk), None)
    require(chain, '缺少已发布的专用方案凭据')
    rows = [single.previous_entry(i) for i in [chain[0]['old'], *[r['new'] for r in reversed(chain[1:])]]]
    require(all(rows), '专用方案历史授权已变化')
    return [r.result for r in rows] + [row]


@transaction.atomic
def create(user, config_id, title, scene_ids, reports):
    config = index._locked_config(config_id)
    sim.validate_config(config)
    require(0 < len(title) <= 100 and scene_ids, '请填写方案名并勾选场景')
    scheme = ReferenceScheme.objects.create(config=config, title=title, author=user)
    return attach(user, scheme, scene_ids, reports)


@transaction.atomic
def attach(user, scheme, scene_ids, reports):
    config = index._locked_config(scheme.config_id)
    sim.validate_config(config)
    require(scene_ids, '请勾选需要补充的场景')
    title = scheme.title
    for scene_id in scene_ids:
        scene = config.settings.scenarios.get(pk=scene_id, is_enabled=True)
        slot = SchemeScene.objects.create(scene=scene, scheme=scheme)
        report = reports.get('take_' + str(scene_id))
        trial = None
        if report:
            row = visible(config).get(scenario=scene, result_id=report).result
            require(not SchemeTrial.objects.filter(result=row).exists(), '已接入另一方案')
            chain = history(row)
            apl = chain[0].apl
            parent = previous = None
            for old in chain:
                require(old.scenario_id == scene.pk and old.config_id == config.pk and old.task_id
                        and old.task.apl_version_id, '原报告缺少冻结版本')
                sim._public_resources(config, old.profile, old.talent, apl)
                inputs = sim.normalized_snapshot(old.snapshot)
                inputs['resources']['apl'] = chain[0].snapshot['resources']['apl']
                parent = version_for(slot, user, apl, inputs, old.task.apl_version.payload['content'],
                                     '接入既有公开成绩', parent)
                trial = SchemeTrial.objects.create(version=parent, result=old, baseline=previous,
                    generation=0, request_key=digest(['import', old.pk]), input_hash=old.signature,
                    imported=True, published=True, receipt={'seal': release.seal(old)})
                previous = old
            slot.current = row
            slot.save(update_fields=['current'])
        SchemeEvent.objects.create(slot=slot, actor=user, trial=trial, action='接入' if trial else '创建', reason=title)
    return scheme


def binding(slot, data):
    config = slot.scheme.config
    profile = index.SimcProfile.objects.get(pk=data.get('profile'))
    talent = index.SimcTalentString.objects.get(pk=data.get('talent'))
    apl = SimcApl.objects.get(pk=data.get('apl'))
    inputs = sim.execution_snapshot(config, profile, talent, apl, slot.scene)
    require(talent.is_system and talent.owner_user_id is None, '只接受授权系统天赋')
    allowed = normalize_hero_subtree_names_zh(list(spec_hero_subtree_names(*config.spec_key.split('_', 1))))
    require(hero(talent) and hero(talent) in allowed, '天赋未能确定唯一有效的英雄树')
    tasks.check_planner_coverage(config.backend, profile, apl, talent)
    payload = tasks._build_apl_payload(apl, talent)
    if config.use_ptr and config.backend.current_version == release.REV and apl.source == SimcApl.SOURCE_PTR_PREPARED:
        payload = release.revised(payload)
    require(data.get('mode') in ('library', 'edit'), '请选择本次使用的循环来源')
    content = payload['content'] if data.get('mode') == 'library' else data.get('content', '')
    content = content.replace('\r\n', '\n').strip()
    lines = [s.strip() for s in content.splitlines() if s.strip() and not s.lstrip().startswith('#')]
    require(lines and all(s.startswith('actions') for s in lines), '请提供非空 APL，仅支持动作行和注释')
    check = validate_payload(content)
    require(check['structural_valid'], '动作语法未通过：' + str(check['diagnostics'][:2]))
    return profile, talent, apl, inputs, content


def context(slot, user, data):
    config = slot.scheme.config
    profile, talent, apl, inputs, content = binding(slot, data)
    note = data.get('note', '').strip()
    require(0 < len(note) <= 300, '请填写变更或复测说明')
    engine = scenes.identity(config)
    require(engine['revision'] == config.backend.current_version and not config.backend.is_updating,
            '后端和节点修订不一致或正在更新')
    state = [user.pk, slot.pk, slot.generation, slot.current_id, inputs, content, engine, note]
    if slot.current_id:
        require(visible(config).filter(result_id=slot.current_id).exists(), '当前发布授权或资源已变化，请先核查')
        state.append(release.seal(slot.current))
    return dict(profile=profile, talent=talent, apl=apl, inputs=inputs, content=content, note=note,
                engine=engine, seal=digest(state))


def preview(slot, user, data):
    plan = context(slot, user, data)
    plan['token'] = signing.dumps([user.pk, slot.pk, plan['seal'], uuid4().hex], salt=KEY)
    return plan


def validate_engine(config, plan, code):
    backend, engine = config.backend, plan['engine']
    if config.use_ptr and engine['revision'] == release.REV:
        proof = SimcSceneBatch.objects.get(key=release.KEY, coordinate__active=True).plan
        with open(backend.simc_path, 'rb') as f:
            require(proof['chain'] == release.CHAIN and file_digest(f, 'sha256').hexdigest() == proof['sha256'],
                    '后端构建与已验凭据不一致')
    return native(backend, plan['content'], engine, code)


def locked(slot):
    config = index._locked_config(slot.scheme.config_id)
    slot = SchemeScene.objects.select_for_update().get(pk=slot.pk)
    slot.scheme.config = config
    return slot


def signature(row, version, baseline, generation, key, code_hash):
    return digest([row.snapshot, row.selection, row.task_id, row.requested_by_id, version.pk,
                   version.fingerprint, baseline, generation, key, code_hash])


@transaction.atomic
def submit(slot, user, data):
    slot = locked(slot)
    actor, slot_id, seal, nonce = signing.loads(data['token'], salt=KEY, max_age=1800)
    require((actor, slot_id) == (user.pk, slot.pk), '预览不属于本次操作')
    key = digest([actor, slot_id, nonce])
    existing = SchemeTrial.objects.filter(request_key=key).first()
    if existing:
        return existing
    plan = context(slot, user, data)
    require(plan['seal'] == seal, '预览后输入、节点或基线发生变化，请重新预览')
    config = slot.scheme.config
    current = slot.current
    profile, talent, source = plan['profile'], plan['talent'], plan['apl']
    content, engine, inputs = plan['content'], plan['engine'], plan['inputs']
    version = version_for(slot, user, source, inputs, content, plan['note'],
                          current.scheme_trial.version if current else None)
    require(not version.trials.filter(result__status__in=['submitted', 'queued', 'preparing']).exists(),
            '相同版本正在模拟，请等待本轮完成')
    args = dict(user_id=user.pk, profile_id=profile.pk, template_id=config.template_id,
                talent_string_id=talent.pk, apl_id=source.pk, backend_id=config.backend_id, is_admin=True)
    task = tasks.create_task_from_prepared(prepared=tasks.prepare_task_creation(**args), **args,
        name=f'资料方案 {slot.scheme_id} · 第 {version.number} 版', simulation_params=inputs['simulation_params'],
        is_benchmark_task=True, ptr_reference=config.use_ptr, benchmark_queue_priority=20)
    for kind, pair in inputs['resources'].items():
        frozen = getattr(task, kind + '_version')
        require([frozen.resource_id, frozen.content_hash] == pair, '任务资源版本已变化')
    code = composed(task, content)
    require(actions(code) == actions(content) and non_actions(code) == non_actions(composed(task)),
            '合成的动作或非动作输入与预览不一致')
    diagnostics = validate_engine(config, plan, code)
    require(scenes.identity(config, engine['agent']) == engine, '节点身份变化')
    apl, _ = SimcApl.objects.get_or_create(active_unique_key=f'system:global:scheme:{version.pk}',
        defaults=dict(name=f'{slot.scheme.title} · {slot.scene.name} · 第{version.number}版'[:120],
            source=SimcApl.SOURCE_PTR_RESULT if config.use_ptr else 'retail_result', spec=source.spec,
            class_name=source.class_name, content=content, is_system=True, is_selectable=False,
            sync_version=engine['revision'], validation_revision=engine['revision'],
            validation_game_build=engine['build'], validated_content_hash=content_hash(content),
            validation_status=SimcApl.VALIDATION_VALID, validated_at=timezone.now(),
            validation_diagnostics=[*diagnostics, dict(code='scheme_version', version=version.pk)]))
    require(apl.is_system and apl.is_active and not apl.is_selectable and apl.owner_user_id is None
            and apl.content.strip() == content and apl.source in SimcApl.RESULT_SOURCES,
            '专用循环已变化')
    payload = tasks._build_apl_payload(apl, talent)
    task.apl = apl
    task.apl_version = tasks._create_or_reuse_version('apl', apl.pk, payload)
    task.execution_owner = SimcTask.EXECUTION_OWNER_AGENT
    task.save(update_fields=['apl', 'apl_version', 'execution_owner'])
    snapshot = deepcopy(inputs)
    snapshot['resources']['apl'] = [apl.pk, digest(payload)]
    require(composed(task) == code and task.simulation_params == inputs['simulation_params'], '最终输入与预验不一致')
    row = index.Result(config=config, scenario=slot.scene, profile=profile, talent=talent, apl=apl,
        requested_by_id=user.pk, task=task, status='submitted', snapshot=snapshot,
        selection=dict(batch=KEY, identity=engine, stage='final', winner=False, baseline=talent.pk,
                       hero=hero(talent), source=dict(agent_probe=True, label=slot.scheme.title)))
    code_hash = content_hash(code)
    row.signature = signature(row, version, slot.current_id, slot.generation, key, code_hash)
    row.save()
    trial = SchemeTrial.objects.create(version=version, result=row, baseline=current, generation=slot.generation,
                                       request_key=key, input_hash=code_hash)
    SchemeEvent.objects.create(slot=slot, actor=user, trial=trial, previous=current, action='试跑', reason=plan['note'])
    return trial

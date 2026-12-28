"""仅用于 34 号 PTR 饰品面板的冻结重算。分数只能来自 Benchmark 正式执行。"""
from collections import Counter
from copy import deepcopy
from types import SimpleNamespace

from django.db import transaction

from botend.models import (SimcBenchmarkPanel, SimcBenchmarkProfile, SimcBenchmarkCandidate,
                           SimcBenchmarkExecution as Execution, SimcBenchmarkCase as Case,
                           SimcSceneBatch, SimcTask)
from . import simc_release_71601 as release, simc_benchmark_execution as bench
from .simc_benchmark_config import build_execution_plan, _freeze_trinket_benchmark_preset

OLD_KEY = 'trinket34-71601-320'
KEY = 'trinket34-71601-eight-320'
NEXT = 'trinket34-71601-5ed15ac'
BINARY = '4c5fa7927ca24846f00c2ce274a195be250b2b154244634ad7c79fce70c199b7'
SOURCES = (5919, 5946, 5973, 5979, 5989, 5997, 6002, 6039, 6059, 6079, 6103, 6104,
           6134, 6143, 6154, 8344, 8352, 8371, 8385, 8402, 8404, 8433, 8448, 8455, 8461, 8471, 8479)
# 同装备、同修订循环、单八乘积决选后保留的原公开天赋。
KEEP = {
    6059: (853, '9173a54b305e4d624b298ef0eb526961e59c984592cb275dd4a28f03080e7c0b'),
    6134: (1325, 'c7b04206abd730937015ca28d77e877b65ccfdac0b50c798924c61b8c9168488'),
}
TANKS = {
    'deathknight_blood': [1625, 1334, 272], 'demonhunter_vengeance': [1630, 821, 277],
    'druid_guardian': [1633, 1424, 280], 'monk_brewmaster': [1644, 1240, 289],
    'warrior_protection': [1664, 889, 304],
}
ADD = ['demonhunter_vengeance', 'druid_guardian', 'monk_brewmaster']
OLD_SCENES = {'castingpatchwerk': (1, 300), 'castingpatchwerk5': (5, 60)}
SCENES = {'castingpatchwerk': (1, 300), 'castingpatchwerk8': (8, 120)}
hash_of = bench._canonical_hash


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def hidden():
    extra = SimcSceneBatch.objects.filter(key=NEXT).values_list('coordinate', flat=True).first() or {}
    state = SimcSceneBatch.objects.filter(key=KEY).values_list('coordinate', flat=True).first()
    if not state or not state['active']:
        old = SimcSceneBatch.objects.filter(key=OLD_KEY).values_list('coordinate', flat=True).first()
        return (old or {}).get('ids', []) + (state or {}).get('ids', []) + extra.get('ids', [])
    return Execution.objects.filter(panel_id=34, pk__lt=state['ids'][0]).values_list('pk', flat=True)


def guard(source=None, *, staging=False):
    if staging:
        if SimcSceneBatch.objects.filter(key=NEXT).exists():
            raise bench.BenchmarkExecutionConflict('已投递新版重算')
        return
    if SimcSceneBatch.objects.filter(key=NEXT, coordinate__phase='staging').exists():
        raise bench.BenchmarkExecutionConflict('新版重算暂存中')
    state = SimcSceneBatch.objects.filter(key=KEY).values_list('coordinate', flat=True).first()
    if not state:
        state = SimcSceneBatch.objects.filter(key=OLD_KEY).values_list('coordinate', flat=True).first()
    if source and source.pk == 321:
        raise bench.BenchmarkExecutionConflict('五目标批次已封存')
    if state and (state['phase'] == 'staging' or source and (
            source.pk in state['ids'] or state['active'] and source.pk < state['ids'][0])):
        raise bench.BenchmarkExecutionConflict('请使用 trinket34 的分批验收及补缺流程')


def guard_sync(panel, payload):
    if SimcSceneBatch.objects.filter(key__in=[KEY, OLD_KEY, NEXT], coordinate__phase='staging').exists():
        raise ValueError('34号面板正在暂存，禁止同步覆盖')
    if panel.scenarios.filter(key='castingpatchwerk8', is_enabled=True).exists():
        for row in payload['scenarios']:
            if not row.get('is_enabled', True):
                continue
            params = row['simulation_params']
            pair = params.get('desired_targets'), params.get('max_time')
            if (row['key'] == 'castingpatchwerk5' or pair[0] == 5
                    or row['key'] in SCENES and pair != SCENES[row['key']]):
                raise ValueError('不能以旧场景覆盖34号面板的单体和八目标')


def pin(execution, identity):
    for case in execution.cases.select_related('task'):
        require(case.task_id, f'{case.spec_key} 预检失败 {case.error_detail[:240]}')
        task = case.task
        task.mode_params['trinket34'] = identity
        task.execution_owner = SimcTask.EXECUTION_OWNER_AGENT
        task.save(update_fields=['mode_params', 'execution_owner'])


def task_identity(task):
    return (task.mode_params or {}).get('trinket34')


def check_input(code, resolved, run):
    from .simc_composer import SIMC_RAID_BUFF_VALUES, SIMC_CLASS_RAID_BUFFS
    fields = {}
    for line in code.splitlines():
        k, sep, v = line.strip().partition('=')
        if sep and not k.startswith('#'):
            fields.setdefault(k.strip(), []).append(v.strip().lstrip(','))
    params = resolved.simulation_params
    want = {'iterations': '10000', 'max_time': str(params['max_time']), 'fight_style': 'Patchwerk',
            'desired_targets': str(params['desired_targets']), 'optimal_raid': '0',
            'talents': resolved.talent_payload['talent'], 'trinket2': run.candidate_params['equipment_preset']['trinket2']}
    buffs = SIMC_CLASS_RAID_BUFFS.get(resolved.profile_payload['spec'].split('_')[0], ())
    want.update({f'override.{k}': str(int(k in buffs)) for k in SIMC_RAID_BUFF_VALUES})
    require(all(fields.get(k) == [v] for k, v in want.items())
            and not {'vary_combat_length', 'fixed_time', 'target_error', 'set_bonus'} & fields.keys()
            and release.actions(code) == release.actions(resolved.apl_content), '实跑场景、天赋、装备或循环变化')
    gear = run.candidate_params.get('gear_swap')
    require(fields.get('trinket1', ['']) == [gear['raw_value'].lstrip(',') if gear else ''], '第一饰品槽不符')


def sources(bindings):
    batch = SimcSceneBatch.objects.get(pk=308, key=release.KEY, coordinate__active=True)
    rows = batch.plan['rows']
    items = release.manifest()
    require(len(rows) == 108 and release._read_queryset().filter(
        result_id__in=rows, recommended_sha256=BINARY).count() == 108, '308 当前索引不完整')
    refs = {r.selection['source']['release71601']: r for r in
            release.originals().filter(pk__in=rows).select_related('task__apl_version', 'task__talent_version', 'task__profile_version')}
    require(set(refs) == set(items), '308 报告映射变化')
    identity = release.engine(refs[5997].config)
    require(identity == batch.plan['identity'] and identity['sha256'] == BINARY, '节点实测不符')
    picked = {}
    for n in SOURCES:
        r, item = refs[n], items[n]
        spec = item['spec']
        b = bindings[spec]
        require(r.config.spec_key == spec and r.profile_id == b.profile_id == item['profile']
                and r.apl_id == item['apl'] and r.talent.talent == item['code']
                and r.task.profile_version.payload == release.sim.tasks._build_profile_payload(r.profile)
                and r.selection['winner'] and r.selection['identity'] == identity and r.selection['batch'] == release.KEY
                and r.task.talent_version.payload['talent'] == item['code']
                and release.actions(r.task.apl_version.payload['content']) == item['after']
                and r.scenario_id == item['scenario'], f'{n} 来源与实跑不符')
        talent = r.talent
        if n in KEEP:
            talent = b.talent_string
            require((talent.pk, release.digest(talent.talent)) == KEEP[n], f'{n} 旧码不符')
        release.sim._public_resources(r.config, r.profile, talent, r.apl)
        payload = release.sim.tasks._build_apl_payload(r.apl, talent)
        require(payload['content'] == r.task.apl_version.payload['content'], f'{n} 按码循环不符')
        picked[spec] = [r.profile_id, talent.pk, r.apl_id]
    require(len(picked) == 27, '来源重复')
    provider = release.scenes.TalentMetadataProvider(talent_version=release.scenes.talent_version(True))
    for n in KEEP:
        spec = items[n]['spec']
        nodes = provider.get_decoder_node_list(release.scenes._simc_spec_identity(spec)[0])
        _, points = release.scenes.verify_code(spec, bindings[spec].talent_string.talent, nodes)
        release.scenes.check_observed_parents(points, nodes)
    return identity, picked


def surface(plan, size, scenes=SCENES):
    require(Counter(c['scenario_key'] for c in plan['cases']) == {key: 32 for key in scenes},
            '场景分组变化')
    require(len(plan['cases']) == 64 and len(plan['candidates']) == 74, '专精场景或装备档数变化')
    slots = {}
    for c in plan['cases']:
        sp, key = c['spec_key'], c['scenario_key']
        targets, duration = scenes[key]
        require(c['simulation_params'] == dict(iterations=10000, max_time=duration, desired_targets=targets,
                fight_style='Patchwerk', use_class_raid_buff=True) and c['backend_id'] == 1
                and c['template_id'] == 3 and c['talent_string_id'] != 816, f'{sp} 参数变化')
        preset = _freeze_trinket_benchmark_preset(sp, {'item_level': 380})
        for row in c['candidates']:
            params = row['candidate_params']
            require(params.get('equipment_preset') == preset, f'{sp} 饰品白板变化')
            slots[sp, key, row['candidate_key']] = hash_of(params)
    require(len(slots) == plan['run_count'] == size and sum(k[2] == 'baseline' for k in slots) == 64,
            '执行位置或白板数不符')
    return slots


def sealed():
    old = SimcSceneBatch.objects.filter(pk=309, key=OLD_KEY).values_list('coordinate', flat=True).first()
    require(old and old['phase'] == 'rolled_back' and old['active'] is False and old['ids'] == [321]
            and Execution.objects.filter(pk=321, panel_id=34, status='cancelled', completed_at__isnull=False).exists(),
            '须先取消321并用旧版回退封存309')


def scenario_changes(panel):
    require(dict(panel.scenarios.filter(is_enabled=True).values_list('pk', 'key')) ==
            {392: 'castingpatchwerk', 393: 'castingpatchwerk5'}, '原场景变化')
    scene = panel.scenarios.get(pk=393)
    old = dict(description=panel.description, scene=dict(key=scene.key, name=scene.name,
               simulation_params=scene.simulation_params))
    new = dict(description='12.2 PTR 32 专精，主装 389，单体 300 秒 / 八目标 120 秒，每场 10000 次，'
               '同专精共用天赋与职业光环，对比 S3 团本与大秘境饰品相对 380 全能白板的 DPS 收益。'
               '代表档为英雄 367、神话 380、尾王 389。',
               scene=dict(key='castingpatchwerk8', name='Patchwerk · 8 目标 / 120 秒',
                          simulation_params=dict(scene.simulation_params, desired_targets=8, max_time=120)))
    return old, new


def apply_to_snapshot(panel, specs, scenarios, candidates, changes):
    panel.description = changes['description']
    for row in scenarios:
        if row.pk == 393:
            for field, value in changes['scene'].items():
                setattr(row, field, value)
    for s in specs:
        for b in s._snapshot_profiles:
            t, a = changes['profiles'][str(b.pk)]
            if t != b.talent_string_id:
                b.talent_string = release.SimcTalentString.objects.get(pk=t)
            if a != b.apl_id:
                b.apl = release.SimcApl.objects.get(pk=a) if a else None
    for c in candidates:
        if str(c.pk) in changes['items']:
            c.spec_keys = changes['items'][str(c.pk)]


def install(changes):
    panel = SimcBenchmarkPanel.objects.get(pk=34)
    require(panel.scenarios.filter(pk=393, is_enabled=True).update(**changes['scene']) == 1, '场景已变化')
    SimcBenchmarkPanel.objects.filter(pk=34).update(description=changes['description'])
    for pk, (t, a) in changes['profiles'].items():
        require(SimcBenchmarkProfile.objects.filter(pk=pk, panel_spec__panel_id=34).update(
            talent_string_id=t, apl_id=a) == 1, '面板绑定已变化')
    for pk, specs in changes['items'].items():
        require(SimcBenchmarkCandidate.objects.filter(pk=pk, panel_id=34).update(
            spec_keys=specs) == 1, '候选档位已变化')


def compose_preview(panel, plan, *, transform=lambda payload: payload):
    """复用领取端合成，逐个检查真实档位。仅在预演时计算，投递与验收核资源指纹。"""
    from .simc_run_control import build_frozen_run_input
    tasks = release.sim.tasks
    template = panel.specs.filter(is_enabled=True).first().template
    task = SimpleNamespace(user_id=panel.created_by_id, result_file='preview.html')
    for c in plan['cases']:
        profile = tasks.SimcProfile.objects.get(pk=c['profile_id'])
        talent = release.SimcTalentString.objects.get(pk=c['talent_string_id'])
        apl = release.SimcApl.objects.get(pk=c['apl_id'])
        resolved = SimpleNamespace(profile_payload=tasks._build_profile_payload(profile),
            talent_payload=tasks._build_talent_payload(talent), resource_metadata={'profile': {'spec': profile.spec}},
            simulation_params=c['simulation_params'], template_content=template.content,
            apl_content=transform(tasks._build_apl_payload(apl, talent))['content'])
        for row in c['candidates']:
            run = SimpleNamespace(candidate_params=row['candidate_params'])
            try:
                code, _ = build_frozen_run_input(task, run, enrich_hero=False, resolved=resolved)
                check_input(code, resolved, run)
            except ValueError as exc:
                raise ValueError(f"{c['spec_key']} {c['scenario_key']} {row['candidate_key']} {exc}") from exc


def prepare(panel, lock, *, prior=None):
    from .simc_ptr_inputs import _equipment_slots
    rows = SimcBenchmarkProfile.objects.filter(panel_spec__panel=panel, is_enabled=True,
        panel_spec__is_enabled=True).select_related('panel_spec', 'talent_string', 'profile')
    before = build_execution_plan(panel, lock=lock)
    bindings = {b.panel_spec.spec_key: b for b in rows}
    require(len(bindings) == len(rows) == 32 and not panel.schedule_enabled and panel.is_active
            and panel.is_public and panel.aggregate_baseline_execution_id == panel.published_execution_id == 320
            and not panel.active_execution_id, '面板34已变化或在执行')
    require(not panel.specs.filter(spec_key='paladin_protection', is_enabled=True).exists()
            and not panel.candidates.filter(pk__in=[7011, 7012], is_enabled=True).exists(), '停用项已变化')
    for sp, b in bindings.items():
        require(all(level == 389 for slot, (_, level) in _equipment_slots(b.profile.player_equipment).items()
                    if slot not in ('trinket1', 'trinket2')), f'{sp} 主装不是389')
    if prior is None:
        identity, picked = sources(bindings)
    else:
        identity = prior['identity']
        picked = {s: ids for s, ids in prior['selected'].items() if s not in TANKS}
        require(len(picked) == 27, '输出绑定数量错误')
    old, new = scenario_changes(panel)
    old.update(profiles={str(b.pk): [b.talent_string_id, b.apl_id] for b in rows}, items={})
    new.update(profiles=deepcopy(old['profiles']), items={})
    for sp, (_, t, a) in picked.items():
        new['profiles'][str(bindings[sp].pk)] = [t, a]
    for pk, level in [(6961, 367), (6962, 380)]:
        row = panel.candidates.get(pk=pk, is_enabled=True)
        gear = row.params['gear_swap']
        require(gear['item_id'] == 133206 and f'ilevel={level}' in gear['raw_value']
                and len(set(row.spec_keys)) == 10 and set(row.spec_keys) <= set(picked), '133206 档位不符')
        old['items'][str(pk)] = row.spec_keys
        new['items'][str(pk)] = row.spec_keys + ADD
    after = build_execution_plan(panel, lock=False, _preview=lambda *args: apply_to_snapshot(*args, new))
    first = {(sp, 'castingpatchwerk8' if key == 'castingpatchwerk5' else key, slot): digest
             for (sp, key, slot), digest in surface(before, 2136, OLD_SCENES).items()}
    second = surface(after, 2148)
    keys = set(panel.candidates.filter(pk__in=[6961, 6962]).values_list('key', flat=True))
    require(second.items() >= first.items() and second.keys() - first.keys() == {
        (s, k, i) for s in ADD for k in SCENES for i in keys}, '补充范围超出12位')
    require(len({c['params']['gear_swap']['item_id'] for c in after['candidates']}) == 37
            and all(c['params']['gear_swap']['item_id'] != 282515 for c in after['candidates']), '装备池变化')
    levels = Counter()
    for item in after['candidates']:
        params = item['params']
        swap = params['gear_swap']
        require(swap['slot'] == 'trinket1' and params['benchmark_profile'] == {
            'item_level': 380, 'kind': 'trinket_standard_reference'}, '档位基准变化')
        levels.update(v[7:] for v in swap['raw_value'].split(',') if v.startswith('ilevel='))
    require(levels == {'367': 33, '380': 37, '389': 4}, '实物档位变化')
    expected = {**picked, **TANKS}
    for c in after['cases']:
        require([c['profile_id'], c['talent_string_id'], c['apl_id']] == expected[c['spec_key']],
                f"{c['spec_key']} 绑定不符")
    resources = {}
    tasks = release.sim.tasks
    for sp, (_, t, a) in expected.items():
        b = bindings[sp]
        talent = release.SimcTalentString.objects.get(pk=t)
        apl = release.SimcApl.objects.get(pk=a)
        resources[sp] = hash_of([tasks._build_profile_payload(b.profile), tasks._build_talent_payload(talent),
                                 tasks._build_apl_payload(apl, talent), tasks._build_template_payload(b.panel_spec.template)])
    if prior is not None:
        require(old == prior['old'] and new == prior['new'] and prior['selected'] == expected
                and resources == prior['resources'], '310 冻结绑定或原料变化')
    return dict(identity=identity, resources=resources, old=old, new=new, previous=panel.aggregate_baseline_execution_id,
                before=hash_of(before), after=hash_of(after), selected=expected), after


def validate_tasks(execution, plan, identity, *, complete=False):
    from .simc_5ed import REV, revised
    transform = revised if identity.get('revision') == REV else lambda payload: payload
    tasks = release.sim.tasks
    coords = {(c['spec_key'], c['scenario_key']): c for c in plan['cases']}
    cases = execution.cases.select_related('task__profile_version', 'task__talent_version',
        'task__apl_version', 'task__template_version', 'task__profile', 'task__talent_string',
        'task__apl', 'task__template')
    require(hash_of(execution.config_snapshot) == execution.config_hash
            and execution.config_snapshot['trinket34'] == identity, '冻结执行摘要不一致')
    seen = set()
    for case in cases:
        task = case.task
        key = case.spec_key, case.scenario_key
        c = coords[key]
        require(task and key not in seen and task.is_benchmark_task and task.mode == 'comparison'
                and task_identity(task) == identity and task.execution_owner == SimcTask.EXECUTION_OWNER_AGENT
                and task.simulation_params == c['simulation_params'] and task.backend_id == c['backend_id']
                and task.template_id == c['template_id'] and task.apl_id == c['apl_id']
                and task.profile_id == c['profile_id'] and task.talent_string_id == c['talent_string_id']
                and task.apl_version.payload == transform(tasks._build_apl_payload(task.apl, task.talent_string))
                and task.profile_version.payload == tasks._build_profile_payload(task.profile)
                and task.talent_version.payload == tasks._build_talent_payload(task.talent_string)
                and task.template_version.payload == tasks._build_template_payload(task.template),
                f'{key} 任务冻结不符')
        seen.add(key)
        wanted = {r['candidate_key']: r['candidate_params'] for r in c['candidates']}
        runs = task.mode_params['initial_candidates']
        actual = {r['candidate_key']: r['candidate_params'] for r in runs}
        require(actual and len(actual) == len(runs) and actual.items() <= wanted.items()
                and (not complete or actual == wanted), f'{key} 候选冻结不符')
    require(seen and (not complete or seen == coords.keys()), '任务缺失')


def verify_results(ids, plan, identity):
    expected = surface(plan, 2148)
    found = {}
    executions = list(Execution.objects.filter(panel_id=34, pk__in=ids).order_by('pk'))
    require([ex.pk for ex in executions] == ids and executions[-1].status == Execution.STATUS_SUCCESS,
            '执行记录缺失或仍有失败项')
    for ex in executions:
        require(ex.completed_at, '存在未结束的执行')
        validate_tasks(ex, plan, identity)
        for case in ex.cases.select_related('task').prefetch_related('results'):
            results = {r.candidate_key: r.dps for r in case.results.all()}
            if not results:
                continue
            # 租约恢复会将 Case 重新绑定至仅含缺项的新 Task；原成功项必须追溯到真正的 Run。
            task = case.task
            seen = set()
            while results and task and task.pk not in seen:
                seen.add(task.pk)
                require(all(getattr(task, k) == getattr(case.task, k) for k in (
                    'profile_version_id', 'talent_version_id', 'apl_version_id', 'template_version_id',
                    'backend_id', 'simulation_params')), '重试资源不符')
                reports = set(task.artifacts.filter(artifact_type='html_report', file_size__gt=0,
                    content_hash__regex='^[0-9a-f]{64}$').values_list('run_id', flat=True))
                for run in task.simulation_runs.filter(status='completed', candidate_key__in=list(results)):
                    slot = case.spec_key, case.scenario_key, run.candidate_key
                    proof, summary = run.resource_manifest or {}, run.result_summary or {}
                    require(run.pk in reports and run.input_hash and proof.get('scene_required')
                            and release.scenes.verified_run(proof.get('scene_claim'),
                                summary.get('trinket34_agent'), summary, identity)
                            and expected.get(slot) == hash_of(run.candidate_params)
                            and summary.get('dps') == results.pop(run.candidate_key) > 0
                            and found.get(slot, run.pk) == run.pk, f'{slot} 非唯一或实跑凭据不符')
                    found[slot] = run.pk
                task = task.source_task if results else None
            require(not results, '缺少源 Run')
    require(found.keys() == expected.keys(), f'合格位置 {len(found)}/2148')
    return hash_of(sorted(found.values()))


def valid_scene(c, scenes):
    detail = c['scenario_detail']
    return scenes.get(c['scenario_key']) == (detail['desired_targets'], detail['max_time'])


def check_projection(panel, size):
    counts = bench.summarize_panel_coverage_counts([panel])[34]
    require(counts['available_results'] == counts['current_plan_runs'] == size, '后台覆盖数不一致')
    data = bench.serialize_incremental_panel_results(panel, include_details=False)
    coords = data['coordinates']
    scenes = SCENES if size == 2148 else OLD_SCENES
    require(len(coords) == 64 and Counter(c['scenario_key'] for c in coords) == {k: 32 for k in scenes}
            and all(valid_scene(c, scenes) for c in coords) and sum(len(c['candidates']) for c in coords) == size
            and all(any(r['key'] == 'baseline' for r in c['candidates']) for c in coords),
            '汇总投影缺项')


@transaction.atomic
def execute(action='preview', confirm=''):
    write = action in ('queue', 'retry', 'publish', 'rollback')
    if write and SimcSceneBatch.objects.filter(key=NEXT).exists():
        raise ValueError('新批次已创建，不可更改原暂存批次')
    panels = SimcBenchmarkPanel.objects
    panel = (panels.select_for_update() if write else panels).get(pk=34)
    sealed()
    batch = SimcSceneBatch.objects.filter(key=KEY).first()
    if batch is None:
        require(action in ('preview', 'queue'), '尚未投递')
        info, plan = prepare(panel, write)
        token = hash_of(info)
        if not write:
            compose_preview(panel, plan)
            return dict(confirm=token, selected=info['selected'], identity=info['identity'], slots=2148)
        require(token == confirm, '请确认最新预演摘要')
        check_projection(panel, 2136)
        install(info['new'])
        ex = bench.create_execution(panel, requested_by=panel.created_by_id, execution_mode='full')
        ex.config_snapshot['trinket34'] = info['identity']
        ex.config_hash = hash_of(ex.config_snapshot)
        ex.save(update_fields=['config_snapshot', 'config_hash'])
        pin(ex, info['identity'])
        validate_tasks(ex, plan, info['identity'], complete=True)
        install(info['old'])
        batch = SimcSceneBatch.objects.create(key=KEY, name=KEY, plan=info,
            coordinate=dict(active=False, phase='staging', ids=[ex.pk]))
    state, info = batch.coordinate, batch.plan
    ids = state['ids']
    token = hash_of(info)
    if write:
        require(confirm == token, '预演摘要不符')
    last = Execution.objects.get(panel=panel, pk=ids[-1])
    if action == 'verify' and state['active']:
        require(verify_results(ids, build_execution_plan(panel, lock=False), info['identity']) == state['proof'],
                '发布后凭据不一致')
        check_projection(panel, 2148)
    if action in ('retry', 'verify', 'publish') and not state['active']:
        require(state['phase'] == 'staging' and last.completed_at, '本批未结束或已回退')
        current, plan = prepare(panel, write)
        require(hash_of(current) == token, '配置或资源已变化')
        if action == 'retry' and last.status in ('partial', 'failed', 'cancelled'):
            install(info['new'])
            last = bench.rerun_failed_cases(last, requested_by=panel.created_by_id, staged_retry=True)
            validate_tasks(last, plan, info['identity'])
            install(info['old'])
            ids.append(last.pk)
            batch.save(update_fields=['coordinate'])
        elif action in ('verify', 'publish'):
            proof = verify_results(ids, plan, info['identity'])
            if action == 'publish':
                if len(ids) == 1:
                    require(last.results_finalized_at and last.result_hash, '单次执行缺少全量签章')
                install(info['new'])
                state.update(active=True, phase='published', proof=proof)
                # 补缺后的发布是多次执行的合并投影，不给部分执行挂全量签章。
                panel.published_execution_id = last.pk if len(ids) == 1 else None
                panel.aggregate_baseline_execution_id = ids[0]
    if action == 'rollback' and state['active']:
        require(not panel.active_execution_id and panel.published_execution_id == (last.pk if len(ids) == 1 else None)
                and not panel.executions.filter(pk__gt=last.pk).exists()
                and hash_of(build_execution_plan(panel)) == info['after'], '切换后配置或执行已变化')
        install(info['old'])
        require(hash_of(build_execution_plan(panel)) == info['before'], '原配置已变化')
        state.update(active=False, phase='rolled_back')
        panel.published_execution_id = 320
        panel.aggregate_baseline_execution_id = info['previous']
    if action == 'rollback' and state['phase'] == 'staging':
        require(last.completed_at and not panel.active_execution_id and panel.published_execution_id == 320,
                '请先结束本次执行，原面板仍保持不变')
        state.update(phase='rolled_back')
    if action in ('publish', 'rollback'):
        panel.save(update_fields=['published_execution', 'aggregate_baseline_execution'])
        batch.save(update_fields=['coordinate'])
        check_projection(panel, 2148 if state['active'] else 2136)
    return dict(confirm=token, state=state, status=last.status,
                verified=action in ('verify', 'publish'),
                cases=dict(Counter(last.cases.values_list('status', flat=True))))

"""术士九项 PTR 实跑及发布。独立进程，不提交队列，不修改任何现役节点。"""
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import uuid

from django.core.management.base import BaseCommand, CommandError
from django.db import connections, transaction
from django.utils import timezone

from botend.models import SimcSceneBatch as Batch, SimcTask, SimulationRun, SimcTaskArtifact
from botend.services import simc_5ed as compat, simc_warlock9 as wl, simc_release_71601 as src
from botend.services import simc_reference_ranking_index as index, simc_reference_rankings as rankings
from botend.services.simc_run_control import build_frozen_run_input, _output_filename
from botend.services.simc_result_analysis import parse_simc_html_report
from botend.services.simc_heavy_job_lock import acquire_simc_heavy_job_lock, SimcHeavyJobLockBusy
from botend.services.simc_trinket34 import require, hash_of
from simc_patches.variants.warlock9 import variant
from .kernel_simc_5ed import SOURCE, digest

VERSIONS = ('profile', 'talent', 'apl', 'template')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def candidate(root, binary_hash):
    exe, source = root / 'simc', root / 'source'
    require(digest(exe) == binary_hash == wl.BINARY and digest(root / 'build.log') == wl.BUILD_LOG
            and digest(root / 'ledger.json') == wl.LEDGER, '指定构建、日志或原账本不符')
    patch = variant.verify(source, 'backend')
    ledger = json.loads((root / 'ledger.json').read_bytes())
    files = ledger['files']
    require(len(ledger['patches']) == 88 and len(files) == 70
            and sha(''.join(f'{name} {h}\n' for name, h in sorted(files.items())).encode()) == SOURCE,
            '原88件源码凭据不符')
    for name, expected in files.items():
        path = (source / name).resolve()
        if name in variant.FILES['backend']:
            original, updated = variant.FILES['backend'][name]
            require(original == expected, '与旧后像不一致')
            expected = updated
        require(source in path.parents and digest(path) == expected, f'补丁后像变化 {name}')
    for ptr, build in enumerate(('12.1.7.71586', src.BUILD)):
        text = subprocess.check_output([exe, f'ptr={ptr}', 'spell_query=spell.id=1329239'],
                                       cwd=root, timeout=60, stderr=subprocess.STDOUT).decode(errors='replace')
        require(build in text and compat.REV in text.splitlines()[0], '原生修订或双服不符')
        if ptr:
            require(all(x in text for x in ('1368619', '1368620')) and text.count('Drain Soul (198590)') >= 2,
                    '暗影精通原生白名单变化')
    return dict(backend=compat.REV, revision=compat.REV, build=src.BUILD, ptr=True, patch=patch,
                chain=compat.CHAIN, sha256=binary_hash, source=SOURCE, ledger=digest(root / 'ledger.json'),
                build_log=digest(root / 'build.log'), executor='local')


def frozen(row):
    t, scene, profile, apl = wl.SLOTS[row.pk]
    task = row.task
    spec = 'warlock_affliction' if apl == 305 else 'warlock_demonology'
    require(row.config.use_ptr and row.config.settings_id == 2 and row.config.spec_key == spec
            and (row.talent_id, row.scenario_id, row.profile_id, row.apl_id) == (t, scene, profile, apl)
            and (task.talent_string_id, task.profile_id, task.apl_id, task.template_id, task.backend_id)
            == (t, profile, apl, 3, 1) and task.user_id == row.requested_by_id and task.is_benchmark_task
            and (task.talent_version_id, task.profile_version_id, task.apl_version_id, task.template_version_id)
            == (2728+t-1500, 2627 if apl == 305 else 2628, 2445 if apl == 305 else 1924, 32)
            and row.selection['winner'] and row.selection['batch'] ==
            (compat.REFERENCE if scene == 3 else compat.REFERENCE8), f'{row.pk} 原绑定不符')
    snap = src.sim.snapshot(row.config, row.profile, row.talent, row.apl, row.scenario)
    require(snap == row.snapshot and task.simulation_params == snap['simulation_params']
            and all(getattr(task, k+'_version').content_hash == snap['resources'][k][1] for k in VERSIONS)
            and src.scenes.score(src.Result.objects.filter(pk=row.pk), row.selection['identity'], snap,
                                 agent_probe=True), f'{row.pk} 原凭据变化')
    run = task.simulation_runs.get(status='completed')
    code, _ = build_frozen_run_input(task, run, _output_filename(run), enrich_hero=False, scene_strict=True)
    require(sha(code.encode()) == run.input_hash and re.findall(r'(?m)^threads=(\d+)$', code) == ['4']
            and re.findall(r'(?m)^iterations=(\d+)$', code) == ['10000']
            and not snap['simulation_params']['vary_combat_length'], f'{row.pk} 原始输入变化')
    compat.check_reference8_input(code, spec, single=scene == 3)
    name = f'warlock9-{row.pk}.html'
    actual, _ = build_frozen_run_input(task, run, name, enrich_hero=False, scene_strict=True)
    require(actual == code.replace('html='+_output_filename(run), 'html='+name)
            and actual.count('html='+name) == 1 and not re.search(r'(?mi)^\s*(json2?|output|log)\s*=', actual),
            '只允许改变报告输出')
    return code, actual, name


def check_iterations(sim, count):
    # 共享队列在每轮结束后取号，停止时最多还有其余三个线程在途。各线程第零轮不采样。
    opts = sim['options']
    total = opts['iterations']
    require(opts['threads'] == 4 and 10000 <= total <= 10003
            and count == total - 4 == sim['statistics']['simulation_length']['count'], '四线程有效样本不符')
    return total


def measured(html, raw, row):
    data = json.loads(raw)
    options = data['sim']['options']
    players = data['sim']['players']
    revision = data['git_revision']
    require(re.fullmatch('[0-9a-f]{7,40}', revision) and compat.REV.startswith(revision)
            and options['dbc']['version_used'] == 'PTR' and options['dbc']['PTR']['wow_version'] == src.BUILD
            and options['vary_combat_length'] == 0
            and (options['desired_targets'], options['max_time']) == ((1, 300) if row.scenario_id == 3 else (8, 120))
            and len(players) == 1 and players[0]['talents'] == row.talent.talent and players[0]['bugs'],
            '实跑版本、天赋或场景不符')
    stats = players[0]['collected_data']['dps']
    dps = stats['mean']
    report = parse_simc_html_report(html.decode('utf-8'))
    require(report.get('game_build') == src.BUILD and math.isfinite(dps) and dps > 0
            and abs(report['dps']-dps) <= 1, '报告实测值不符')
    total = check_iterations(data['sim'], stats['count'])
    return dict(valid=True, dps=dps, requested_iterations=10000, actual_iterations=total, samples=stats['count'], dps_error=stats['mean_std_dev'] * 1.96,
                simc_identity=dict(revision=revision, ptr=True, build=src.BUILD))


def execute(root, engine, row):
    code, actual, name = frozen(row)
    work = root / 'runs' / f'{row.pk}-{uuid.uuid4().hex}'
    work.mkdir(parents=True)
    (work / 'input.simc').write_bytes(actual.encode())
    exe = root / 'simc'
    require(digest(exe) == engine['sha256'] and (root / 'inputs' / f'{row.pk}.simc').read_bytes() == code.encode(),
            '候选或原输入变化')
    start = timezone.now()
    with (work / 'output.log').open('xb') as log:
        subprocess.run([exe, 'input.simc', 'json2=result.json'], cwd=work, check=True, timeout=3600,
                       stdout=log, stderr=subprocess.STDOUT)
    end = timezone.now()
    require(digest(exe) == engine['sha256'] and digest(work / 'input.simc') == sha(actual.encode()),
            '执行期间产物变化')
    html, raw = (work / name).read_bytes(), (work / 'result.json').read_bytes()
    summary = measured(html, raw, row)
    return html, raw, start, end, summary, actual


def register(old, engine, result):
    html, raw, start, end, summary, actual = result
    task = SimcTask.objects.create(
        **{k: getattr(old.task, k) for k in ('user_id', 'simc_profile_id', 'profile_id', 'talent_string_id',
           'template_id', 'backend_id', 'apl_id', 'simulation_params', 'queue_priority',
           'profile_version_id', 'talent_version_id', 'template_version_id', 'apl_version_id')},
        name=f'术士修订 · {old.pk}', mode='normal', is_benchmark_task=True, execution_owner='local',
        current_status=2, started_at=start, completed_at=end, result_summary=json.dumps(summary))
    manifest = dict(warlock9=engine, original=old.pk, scene_strict=True, html=sha(html), json=sha(raw),
                    original_input=old.task.simulation_runs.get().input_hash,
                    versions={k: getattr(task, k+'_version_id') for k in VERSIONS})
    proof = hash_of([manifest, summary, sha(actual.encode()), start.isoformat(), end.isoformat()])
    run = SimulationRun.objects.create(task=task, sequence=1, status='completed', input_hash=sha(actual.encode()),
        resource_manifest=manifest, result_summary=dict(summary, receipt=proof), started_at=start, completed_at=end)
    path = wl.report_path(task.pk, run.pk)
    path.parent.mkdir(parents=True, exist_ok=True)
    for suffix, data in (('.html', html), ('.json', raw), ('.simc', actual.encode())):
        with path.with_suffix(suffix).open('xb') as f:
            f.write(data)
    task.result_file = path.name
    task.save(update_fields=['result_file'])
    task.artifacts.create(run=run, artifact_type='html_report', file_path='simc_warlock9/'+path.name,
                          file_size=len(html), content_hash=sha(html))
    signature = hash_of([old.pk, old.snapshot, engine, proof])
    new = src.Result.objects.create(config_id=old.config_id, scenario_id=old.scenario_id, profile_id=old.profile_id,
        talent_id=old.talent_id, apl_id=old.apl_id, task=task, requested_by_id=old.requested_by_id,
        status='completed', snapshot=old.snapshot, signature=signature, dps=summary['dps'],
        selection=dict(batch=wl.KEY, winner=False, stage='final', baseline=old.talent_id, identity=engine,
                       source=dict(original=old.pk, label='术士专项重算')))
    return dict(id=new.pk, task=task.pk, run=run.pk, input=run.input_hash, html=sha(html), signature=signature,
                proof=proof, old=compat.seal(old), dps=new.dps)


def summaries_match(task_text, stored, summary, proof, db):
    if task_text != json.dumps(summary):
        return False
    expected = dict(summary, receipt=proof)
    # 仅 Run 冗余误差按写入库的 JSON 转换复现。证明和成绩始终使用原生精度。
    if db.vendor == 'mysql' and not db.mysql_is_mariadb:
        with db.cursor() as cursor:
            cursor.execute('SELECT CAST(CAST(%s AS JSON) AS CHAR)', [json.dumps(expected)])
            expected['dps_error'] = json.loads(cursor.fetchone()[0])['dps_error']
    return stored == expected


def verify_item(old, new, item, engine, active):
    task = new.task
    run = task.simulation_runs.get()
    artifact = task.artifacts.get(run=run, artifact_type='html_report')
    path = wl.report_path(task.pk, run.pk)
    data = wl.report_bytes(artifact)
    raw = path.with_suffix('.json').read_bytes()
    _, actual, _ = frozen(old)
    require(data and path.with_suffix('.simc').read_bytes() == actual.encode()
            and run.input_hash == item['input'] == sha(actual.encode()) and sha(data) == item['html']
            and run.lease_agent_id is None and not run.lease_token_hash and task.execution_owner == 'local'
            and run.status == new.status == 'completed' and task.current_status == 2 and task.is_active
            and task.pk == item['task'] and run.pk == item['run'] and task.is_benchmark_task
            and task.user_id == new.requested_by_id == old.requested_by_id
            and (new.config_id, new.profile_id, new.apl_id, new.talent_id, new.scenario_id)
            == (old.config_id, old.profile_id, old.apl_id, old.talent_id, old.scenario_id)
            and all(getattr(task, k) == getattr(old.task, k) for k in ('profile_id','talent_string_id',
                    'apl_id','template_id','backend_id','simulation_params','profile_version_id',
                    'talent_version_id','apl_version_id','template_version_id'))
            and new.snapshot == old.snapshot and item['old'] == compat.seal(old)
            and new.selection == dict(batch=wl.KEY, winner=active, stage='final', baseline=old.talent_id,
                                     identity=engine, source=dict(original=old.pk, label='术士专项重算')),
            f'{old.pk} 执行归属或报告异常')
    summary = measured(data, raw, old)
    manifest = run.resource_manifest
    proof = hash_of([manifest, summary, run.input_hash, run.started_at.isoformat(), run.completed_at.isoformat()])
    require(manifest['warlock9'] == engine and manifest['original'] == old.pk
            and manifest['html'] == sha(data) and manifest['json'] == sha(raw)
            and item['proof'] == proof
            and summaries_match(task.result_summary, run.result_summary, summary, proof, connections[run._state.db])
            and summary['dps'] == new.dps == item['dps']
            and item['signature'] == new.signature == hash_of([old.pk, old.snapshot, engine, proof]),
            f'{old.pk} 执行证据不符')


def scoreboard(state):
    visible = src._read_queryset().filter(config__use_ptr=True)
    ids = set(state['others']) | ({v['id'] for v in state['rows'].values()} if state['active'] else set(wl.SLOTS))
    require(len(ids) == 152 and set(visible.values_list('result_id', flat=True)) == ids, '公开集合变化')
    for sid, n, h in ((3, 77, 66), (4, 75, 64)):
        scene = index.Scenario.objects.select_related('settings__template').get(pk=sid)
        _, rows = rankings._scene_rows(scene.settings, scene)
        require(len(rows) == n and len(rankings._hero_winners(rows)) == h, f'{sid} 可比组不完整')
    return hash_of(sorted(visible.filter(result_id__in=state['others']).values_list(
        'result_id', 'result__signature', 'result__dps', 'recommended_sha256', 'input_signature', 'comparison_key')))


def preflight(engine, root=None):
    previous = Batch.objects.get(key=compat.PUBLIC, coordinate__active=True)
    ids = set(previous.coordinate['ids'].values())
    require(len(ids) == 152 and wl.SLOTS.keys() <= ids, '原发布范围变化')
    rows = src.originals().filter(pk__in=wl.SLOTS).select_related('task').in_bulk()
    state = dict(active=False, rows={}, identity=engine, others=sorted(ids - wl.SLOTS.keys()))
    other_hash = scoreboard(state)
    entries = src._read_queryset().filter(result_id__in=ids)
    prior = entries.values_list('recommended_revision','recommended_sha256','recommended_build').order_by().distinct().get()
    require(prior[0] == compat.REV and prior[2] == src.BUILD and prior[1] != engine['sha256'], '非原定可比组')
    state.update(prior=list(prior), current=[engine['revision'], engine['sha256'], engine['build']])
    inputs = {}
    for pk in wl.SLOTS:
        row = rows[pk]
        code, actual, _ = frozen(row)
        if root:
            require(code.encode() == (root / 'inputs' / f'{pk}.simc').read_bytes(), f'{pk} 输入副本不符')
        inputs[str(pk)] = [compat.seal(row), sha(code.encode()), sha(actual.encode())]
    plan = dict(identity=engine, inputs=inputs, prior=hash_of(previous.coordinate), others=other_hash)
    return plan, state, rows


def run_all(root, plan, state, rows, emit):
    token = hash_of(plan)
    with transaction.atomic():
        batch, _ = Batch.objects.select_for_update().get_or_create(key=wl.KEY,
            defaults=dict(name='术士九项专项复算', plan=plan, coordinate=state))
        require(batch.plan == plan and not batch.coordinate['active'], '批次变化或已经发布')
    for pk, row in rows.items():
        k = str(pk)
        if k in batch.coordinate['rows']:
            item = batch.coordinate['rows'][k]
            verify_item(row, src.originals().get(pk=item['id']), item, plan['identity'], False)
            continue
        result = execute(root, plan['identity'], row)
        with transaction.atomic():
            batch = Batch.objects.select_for_update().get(key=wl.KEY)
            require(not batch.coordinate['active'] and batch.plan == plan and k not in batch.coordinate['rows']
                    and compat.seal(src.originals().select_for_update().get(pk=pk)) == plan['inputs'][k][0],
                    f'{pk} 运行中原组合变化')
            item = register(row, plan['identity'], result)
            batch.coordinate['rows'][k] = item
            batch.save(update_fields=['coordinate'])
        emit(f"{pk} → {item['id']}，DPS {item['dps']:.2f}")
    return dict(confirm=token, rows=batch.coordinate['rows'])


@transaction.atomic
def manage(action, confirm):
    configs = list(index.Config.objects.select_for_update().filter(settings_id=2, use_ptr=True,
        spec_key__in=['warlock_affliction', 'warlock_demonology']).order_by('pk').values_list('pk', flat=True))
    require(len(configs) == 2, '专精引用不符')
    index.Settings.objects.select_for_update().get(pk=2, use_ptr=True)
    list(index.Scenario.objects.select_for_update().filter(pk__in=(3, 4)))
    list(index.SimcReferencePublication.objects.select_for_update().filter(use_ptr=True, is_published=True,
         spec_key__in=['warlock_affliction', 'warlock_demonology']))
    previous = Batch.objects.select_for_update().get(key=compat.PUBLIC, coordinate__active=True)
    batch = Batch.objects.select_for_update().get(key=wl.KEY)
    state, plan = batch.coordinate, batch.plan
    token = hash_of(plan)
    require(plan['identity']['sha256'] == wl.BINARY and plan['identity']['ledger'] == wl.LEDGER
            and plan['identity']['build_log'] == wl.BUILD_LOG, '执行版本变化')
    require(set(state['rows']) == set(map(str, wl.SLOTS)) and hash_of(previous.coordinate) == plan['prior']
            and state['identity'] == plan['identity'] and scoreboard(state) == plan['others'], '发布范围漂移')
    public = state['active']
    if public:
        require(wl.published() == state, '发布记录不符')
    else:
        check, expected, _ = preflight(plan['identity'])
        require(check == plan and all(state[k] == v for k,v in expected.items() if k != 'rows'), '重算前置变化')
    all_ids = list(wl.SLOTS) + [r['id'] for r in state['rows'].values()]
    rows = src.originals().select_for_update().select_related('task').in_bulk(all_ids)
    list(SimulationRun.objects.select_for_update().filter(task_id__in=[r.task_id for r in rows.values()]))
    list(SimcTaskArtifact.objects.select_for_update().filter(task_id__in=[r.task_id for r in rows.values()]))
    updates = []
    for k, item in state['rows'].items():
        old, new = rows[int(k)], rows[item['id']]
        require(item['old'] == plan['inputs'][k][0], '原报告签章不符')
        verify_item(old, new, item, plan['identity'], public)
        updates.append(new)
    if action in ('publish', 'rollback'):
        require(confirm == token, '确认值不符')
        desired = action == 'publish'
        if public != desired:
            for row in updates:
                row.selection['winner'] = desired
            src.Result.objects.bulk_update(updates, ['selection'])
            state['active'] = desired
            state['receipt'] = wl.seal({k: v for k, v in state.items() if k not in ('active', 'receipt')})
            batch.save(update_fields=['coordinate'])
            index.refresh_configs(configs)
    require(scoreboard(state) == plan['others'], '非目标144项变化')
    from botend.portal.simc_reference import _resolve_public_reference_report
    for original, current in previous.coordinate['ids'].items():
        if current in wl.SLOTS:
            for rid in (int(original), current):
                _resolve_public_reference_report(rid, True)
            if state['active']:
                _resolve_public_reference_report(state['rows'][str(current)]['id'], True)
    return dict(confirm=token, active=state['active'], rows=state['rows'])


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument('action', choices=('preview', 'run', 'verify', 'publish', 'rollback'))
        parser.add_argument('--root', type=Path)
        parser.add_argument('--sha256')
        parser.add_argument('--confirm')

    def handle(self, action, root=None, sha256=None, confirm=None, **kwargs):
        if action in ('publish', 'rollback', 'run'):
            raise CommandError('旧成绩批次写入已关闭，请在方案管理中试跑并采用')
        try:
            with acquire_simc_heavy_job_lock():
                if action in ('preview', 'run'):
                    require(root and root.is_absolute() and sha256, '请给出候选绝对目录及二进制摘要')
                    root = root.resolve()
                    engine = candidate(root, sha256)
                    plan, state, rows = preflight(engine, root)
                    result = dict(confirm=hash_of(plan), **plan)
                    if action == 'run':
                        require(confirm == hash_of(plan), '确认值不符')
                        result = run_all(root, plan, state, rows, self.stdout.write)
                else:
                    result = manage(action, confirm)
            self.stdout.write(json.dumps(result, ensure_ascii=False, sort_keys=True))
        except (ValueError, OSError, SimcHeavyJobLockBusy, subprocess.SubprocessError) as exc:
            raise CommandError(str(exc)) from exc

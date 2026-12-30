"""切换两服公开成绩的管理权，不改成绩、快照、授权关系或现行索引。"""
import json
from collections import Counter, defaultdict
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from botend.dashboard.permissions import effective_dashboard_permissions
from botend.models import (ReferenceScheme, SchemeEvent, SchemeScene, SchemeTrial, SchemeVersion,
                           SimcSceneBatch, SimcResourceVersion, SimulationRun, SimcTaskArtifact)
from botend.services import simc_schemes as svc, simc_reference_ranking_index as index
from botend.services.simc_reference_rankings import _read_queryset, _authorized_entries
from botend.services.simc_single_apl import chains, digest
from botend.services import simc_release_71601 as preset
from botend.services.simc_reference import reference_spec_catalog
from botend.services.simc_trinket34 import require

KEY = 'reference-schemes-cutover'
BATCH = 200


def inventory():
    """恢复前也核对所有方案的版本、操作、待跑记录，避免撤销后续工作。"""
    return digest([list(model.objects.order_by('pk').values_list(*fields))
                   for model, fields in (
                       (ReferenceScheme, ('pk', 'config_id', 'title', 'author_id')),
                       (SchemeScene, ('pk', 'scheme_id', 'scene_id', 'current_id', 'generation')),
                       (SchemeVersion, ('pk', 'slot_id', 'number', 'fingerprint', 'parent_id', 'author_id',
                                        'source_apl_id', 'inputs', 'content', 'note')),
                       (SchemeTrial, ('pk', 'version_id', 'result_id', 'baseline_id', 'generation', 'request_key',
                                      'input_hash', 'imported', 'published', 'declined', 'receipt')),
                       (SchemeEvent, ('pk', 'slot_id', 'actor_id', 'action', 'trial_id', 'previous_id', 'reason')))])


def originals():
    return public_entries(_authorized_entries)


def public_entries(query=_read_queryset):
    return list(query().order_by('result_id').values_list(
        'result_id', 'config_id', 'profile_id', 'talent_id', 'apl_id', 'scenario_id', 'result__signature',
        'result__dps', 'input_signature', 'comparison_key', 'recommended_revision', 'recommended_sha256',
        'recommended_build', 'recommended_backend', 'recommended_agent_id', 'talent_display_name'))


def execution_evidence(rows):
    """批量核对原始任务、四份冻结资源和报告元数据，不读取对象存储。"""
    tasks = {row.task_id: row.task for row in rows.values() if row.task_id}
    require(len(tasks) == len(rows), '公开成绩缺少独立任务')
    kinds = ('profile', 'talent', 'apl', 'template')
    versions = SimcResourceVersion.objects.in_bulk({getattr(task, kind + '_version_id')
        for task in tasks.values() for kind in kinds})
    runs = defaultdict(list)
    for task, run, agent, code in SimulationRun.objects.filter(task_id__in=tasks, status='completed').values_list(
            'task_id', 'pk', 'lease_agent_id', 'input_hash'):
        runs[task].append((run, agent, code))
    reports = defaultdict(list)
    for task, run, pk, size, sha in SimcTaskArtifact.objects.filter(task_id__in=tasks,
            artifact_type='html_report').values_list('task_id', 'run_id', 'pk', 'file_size', 'content_hash'):
        reports[task, run].append((pk, size, sha))
    checks = []
    for rid, row in sorted(rows.items()):
        task = tasks[row.task_id]
        require(task.is_active and task.current_status == 2 and task.user_id == row.requested_by_id
                and row.requested_by_id and len(runs[task.pk]) == 1, f'成绩 {rid} 任务归属或执行状态不符')
        run, agent, code = runs[task.pk][0]
        html = reports[task.pk, run]
        require(len(html) == 1 and html[0][1] > 0, f'成绩 {rid} 报告缺失或重复')
        ids = []
        for kind in kinds:
            version = versions.get(getattr(task, kind + '_version_id'))
            require(version and version.resource_type == kind and
                    [version.resource_id, version.content_hash] == row.snapshot['resources'][kind],
                    f'成绩 {rid} 冻结资源与快照不符：{kind}')
            ids.append(version.pk)
        checks.append([rid, svc.release.seal(row), ids, run, agent, code, html])
    return versions, digest(checks)


def preset_key(root, manifest):
    """只识别经原授权和签章校验后的清单预设。缺少任一坐标均按普通组合处理。"""
    talent, spec = root.talent, root.config.spec_key
    if (not root.config.use_ptr or root.profile.source != root.profile.SOURCE_PTR_PREPARED
            or root.apl.source != svc.SimcApl.SOURCE_PTR_PREPARED or not talent.is_system
            or talent.owner_user_id or talent.default_apl_id != root.apl_id
            or not svc.release.is_reference(root.selection) or not root.selection.get('winner')):
        return None
    targets = root.snapshot['simulation_params']['desired_targets']
    item = manifest.get((spec, root.scenario_id, targets, root.profile_id, root.apl_id, talent.talent))
    if not item:
        return None
    tree = item['tree']
    if (talent.system_key not in (preset.plan_key(spec, tree, talent.talent), preset.PREFIX + preset.digest(talent.talent))
            or svc.hero(talent) != preset.scenes.hero_subtree_name_zh(preset.scenes.HERO_SUBTREE_ID_TO_NAME[tree])):
        return None
    return (root.config_id, root.profile_id, root.apl_id, root.requested_by_id, spec, tree)


def group_histories(histories):
    manifest = {(r['spec'], r['scenario'], r['targets'], r['profile'], r['apl'], r['code']): r
                for r in preset.manifest().values()}
    buckets, groups = defaultdict(list), defaultdict(list)
    for history in histories:
        buckets[preset_key(history[0][0], manifest)].append(history)
    pairs = []
    for key, cases in buckets.items():
        if key and len(cases) == 2 and {c[-1][0].snapshot['simulation_params']['desired_targets']
                                      for c in cases} == {1, 8}:
            group = {c[-1][0].scenario_id: c for c in cases}
            if len(group) == 2:
                groups[key].append(group)
                pairs.append([list(key), [[scene, c[0][0].pk, c[-1][0].pk, c[-1][0].talent_id,
                    preset.digest(c[-1][0].talent.talent)] for scene, c in sorted(group.items())]])
                continue
        for history in cases:
            root, row = history[0][0], history[-1][0]
            exact = (row.config_id, row.profile_id, row.talent_id, root.apl_id, row.requested_by_id,
                     digest(row.snapshot['resources']))
            group = next((g for g in groups[exact] if row.scenario_id not in g), None)
            if group is None:
                group = {}
                groups[exact].append(group)
            group[row.scenario_id] = history
    return groups, sorted(pairs)


def inspect(actor):
    entries = originals()
    ids = {entry[0] for entry in entries}
    require(len(entries) == len(ids), '公开索引重复引用同一成绩')
    linked = dict(SchemeScene.objects.exclude(current=None).values_list('current_id', 'pk'))
    existing = {r: (slot, published, seal) for r, slot, published, seal in SchemeTrial.objects.values_list(
        'result_id', 'version__slot_id', 'published', 'receipt')}
    chain_map = {c[0]['new']: [c[0]['old'], *[x['new'] for x in reversed(c)]] for c in chains()}
    all_ids = ids | {pk for head in ids for pk in chain_map.get(head, ())}
    rows = index.Result.objects.select_related('task', 'profile', 'talent', 'apl', 'scheme_trial__version__slot__scheme',
        'config__settings__template', 'config__settings__backend', 'scenario').in_bulk(all_ids)
    require(len(rows) == len(all_ids), '历史链记录缺失')
    payloads, proof = execution_evidence(rows)
    counts, cache = Counter(), {}
    titles = index._titles(rows.values())
    histories = []
    for entry in entries:
        pk, cfg, profile, talent, apl, scene = entry[:6]
        row = rows[pk]
        branch = 'PTR' if row.config.use_ptr else '正式服'
        counts[branch] += 1
        counts[f'{branch}场景{scene}'] += 1
        if cfg not in cache:
            cache[cfg] = index._scenes(row.config), index._published(row.config), {}
        scenes, published, memo = cache[cfg]
        memo['talent_title', talent] = titles['talent_title', talent]
        validator = index._validate if pk in linked else index._authorized_values
        computed = validator(row, row.config, scenes, published, memo)
        require(computed and computed['is_current'] and tuple(computed[k] for k in (
            'result_id', 'config_id', 'profile_id', 'talent_id', 'apl_id', 'scenario_id')) == entry[:6]
            and tuple(computed[k] for k in ('input_signature', 'comparison_key', 'recommended_revision',
                'recommended_sha256', 'recommended_build', 'recommended_backend', 'recommended_agent_id',
                'talent_display_name')) == entry[8:], f'成绩 {pk} 与重建结果不一致')
        if not svc.hero(row.talent):
            counts['无英雄树记录'] += 1
        if pk in linked:
            require(pk in existing and existing[pk][:2] == (linked[pk], True)
                    and existing[pk][2].get('seal') == svc.release.seal(row), f'已接入成绩 {pk} 凭据不符')
            counts['既有场景'] += 1
            continue
        history = []
        for rid in chain_map.get(pk, [pk]):
            old = rows[rid]
            require(rid not in existing and old.task_id and old.requested_by_id == old.task.user_id
                    and old.requested_by_id and old.task.apl_version_id in payloads
                    and (old.config_id, old.profile_id, old.talent_id, old.scenario_id) == (cfg, profile, talent, scene),
                    f'成绩 {rid} 已被另一场占用或缺少冻结绑定')
            if rid != pk:
                prior = index._authorized_values(old, row.config, scenes, published, memo)
                require(prior and not prior['is_current'] and _authorized_entries(archived_id=rid, use_ptr=True,
                        archived_single=old.apl.source == svc.SimcApl.SOURCE_PTR_RESULT).exists(),
                        f'历史成绩 {rid} 未获授权')
            frozen = payloads[old.task.apl_version_id]
            require(frozen.resource_id == old.apl_id and frozen.resource_type == 'apl'
                    and digest(frozen.payload) == frozen.content_hash, f'成绩 {rid} 冻结循环不符')
            history.append((old, frozen.payload['content']))
        histories.append(history)
        counts['新增场景'] += 1
        counts['附带历史'] += len(history)-1
    groups, pairs = group_histories(histories)
    counts['预设配对'] = len(pairs)
    for cases in groups.values():
        for group in cases:
            branch = 'PTR' if next(iter(group.values()))[0][0].config.use_ptr else '正式服'
            counts[branch + '新增方案'] += 1
    counts['新增双场方案'] = sum(len(g) == 2 for cases in groups.values() for g in cases)
    counts['新增试跑'] = counts['新增场景'] + counts['附带历史']
    auth = [[cfg, {k: sorted(v) for k, v in published.items()}]
            for cfg, (_, published, _) in sorted(cache.items())]
    token = digest([KEY, actor.pk, inventory(), entries, proof, auth, pairs])
    return dict(confirm=token, counts=dict(counts), public=digest(entries), evidence=proof, pairs=digest(pairs)), groups


def insert(actor, groups):
    # MySQL 批量插入不回填自增键，以事务内唯一临时标识取回。最终名称不参与关联。
    prefix = uuid4().hex
    plans = {}
    labels = reference_spec_catalog()[1]
    for key, cases in groups.items():
        cfg = key[0]
        for group in cases:
            plans[f'{prefix}-{len(plans)}'] = (cfg, group, isinstance(key[-1], int))
    if not plans:
        return []
    ReferenceScheme.objects.bulk_create([ReferenceScheme(title=k, config_id=cfg,
        author_id=next(iter(group.values()))[-1][0].requested_by_id)
        for k, (cfg, group, _) in plans.items()], batch_size=BATCH)
    schemes = list(ReferenceScheme.objects.filter(title__startswith=prefix))
    require(len(schemes) == len(plans), '无法回读方案身份')
    slots, histories = [], {}
    for scheme in schemes:
        _, group, paired = plans[scheme.title]
        row = next(iter(group.values()))[-1][0]
        scheme.title = f'{svc.hero(row.talent) or "英雄树未记录"} · {row.talent.name} · {row.apl.name}'[:100]
        if paired:
            spec = row.config.spec_key
            scheme.title = f"{labels.get(spec, {}).get('label', spec)} · {svc.hero(row.talent)}"
        for scene, history in group.items():
            current = history[-1][0]
            slots.append(SchemeScene(scheme=scheme, scene_id=scene, current=current))
            histories[current.pk] = history
    ReferenceScheme.objects.bulk_update(schemes, ['title'], batch_size=BATCH)
    SchemeScene.objects.bulk_create(slots, batch_size=BATCH)
    ids = sorted(s.pk for s in schemes)
    slots = list(SchemeScene.objects.filter(scheme_id__in=ids))
    require(len(slots) == len(histories), '场景数量不符')
    versions, bindings = {}, []
    for slot in slots:
        history = histories[slot.current_id]
        root = history[0][0]
        previous = None
        order = {}
        for row, content in history:
            inputs = svc.sim.normalized_snapshot(row.snapshot)
            inputs['resources']['apl'] = root.snapshot['resources']['apl']
            fp = svc.fingerprint(inputs, content)
            number = order.setdefault(fp, len(order)+1)
            versions.setdefault((slot.pk, number), SchemeVersion(slot=slot, number=number,
                author_id=row.requested_by_id, fingerprint=fp, content=content, inputs=inputs, source_apl_id=root.apl_id,
                note='切换前已公开'))
            bindings.append((slot, number, row, previous))
            previous = row
    SchemeVersion.objects.bulk_create(versions.values(), batch_size=BATCH)
    saved = {(v.slot_id, v.number): v for v in SchemeVersion.objects.filter(slot__scheme_id__in=ids)}
    parents, trials = [], []
    for slot, number, row, previous in bindings:
        version = saved[slot.pk, number]
        if number > 1 and not version.parent_id:
            version.parent = saved[slot.pk, number-1]
            parents.append(version)
        trials.append(SchemeTrial(version=version, result=row, baseline=previous, generation=0,
            request_key=digest(['import', row.pk]), input_hash=row.signature, imported=True, published=True,
            receipt={'seal': svc.release.seal(row)}))
    SchemeVersion.objects.bulk_update(parents, ['parent'], batch_size=BATCH)
    SchemeTrial.objects.bulk_create(trials, batch_size=BATCH)
    current = dict(SchemeTrial.objects.filter(result_id__in=list(histories)).values_list('result_id', 'pk'))
    SchemeEvent.objects.bulk_create([SchemeEvent(slot=s, trial_id=current[s.current_id], actor=actor,
        action='全量接入', reason='原成绩与执行人不变') for s in slots], batch_size=BATCH)
    return ids


@transaction.atomic
def switch(action, actor, confirm=''):
    require(actor.is_active and 'frontend.simulations' in effective_dashboard_permissions(actor), '须指定有模拟资料权限的操作员')
    states = SimcSceneBatch.objects.filter(key=KEY)
    if action in ('apply', 'restore'):
        for model in (index.Config, index.Settings, index.SimcReferencePublication, SchemeScene):
            list(model.objects.select_for_update().order_by('pk').values_list('pk', flat=True))
        states = states.select_for_update()
    state = states.first()
    active = bool(state and state.coordinate['active'])
    plan, groups = inspect(actor)
    if action == 'preview':
        return dict(plan, active=active)
    if action == 'verify' or active and action == 'apply':
        require(active and not groups and state.coordinate['seal'] == digest(state.plan)
                and plan['public'] == state.plan['public'] == digest(public_entries())
                and plan['evidence'] == state.plan['evidence'] and state.plan['after'] == inventory(), '公开清单、场景指针或接入记录与切换时不符')
        return dict(plan, active=True, pairs=state.plan['pairs'])
    if action == 'apply':
        require(plan['counts'].get('PTR') or plan['counts'].get('正式服'), '没有可接入的公开成绩，请核对原索引')
        require(confirm == plan['confirm'], '预演指纹已变化，请重新核对')
        ids = insert(actor, groups)
        plan['counts'].update(新增版本=SchemeVersion.objects.filter(slot__scheme_id__in=ids).count(),
                              新增事件=SchemeEvent.objects.filter(slot__scheme_id__in=ids).count())
        record = dict(plan, schemes=ids, after=inventory(), operator=actor.pk, at=timezone.now().isoformat())
        SimcSceneBatch.objects.update_or_create(key=KEY, defaults=dict(name='方案管理全量切换',
            plan=record, coordinate=dict(active=True, seal=digest(record))))
        require(digest(public_entries()) == plan['public'], '切换前后公开清单不同')
        return dict(plan, active=True, restore=digest(record))
    require(action == 'restore' and active and confirm == state.coordinate['seal'] == digest(state.plan),
            '恢复凭据无效')
    require(state.plan['after'] == inventory() and plan['public'] == state.plan['public']
            and plan['evidence'] == state.plan['evidence'],
            '已有后续操作或公开成绩变化，禁止撤销接入')
    ids = state.plan['schemes']
    slots = SchemeScene.objects.filter(scheme_id__in=ids)
    SchemeEvent.objects.filter(slot__in=slots).delete()
    SchemeTrial.objects.filter(version__slot__in=slots).delete()
    versions = SchemeVersion.objects.filter(slot__in=slots)
    versions.update(parent=None)
    versions.delete()
    slots.delete()
    ReferenceScheme.objects.filter(pk__in=ids).delete()
    state.coordinate = dict(state.coordinate, active=False, restored_by=actor.pk, restored_at=timezone.now().isoformat())
    state.save(update_fields=['coordinate'])
    require(digest(originals()) == plan['public'], '恢复前后公开清单不同')
    return dict(active=False, public=plan['public'])


class Command(BaseCommand):
    help = '两服已公开成绩一次性接入方案，不执行模拟'

    def add_arguments(self, parser):
        parser.add_argument('action', choices=['preview', 'apply', 'verify', 'restore'])
        parser.add_argument('--actor', required=True, help='操作员用户名')
        parser.add_argument('--confirm', default='')

    def handle(self, action, actor, confirm, **kwargs):
        try:
            user = get_user_model().objects.get(username=actor)
            return json.dumps(switch(action, user, confirm), ensure_ascii=False)
        except (ValueError, get_user_model().DoesNotExist) as exc:
            raise CommandError(str(exc)) from exc

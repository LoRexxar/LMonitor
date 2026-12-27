"""71601 专用批次。只消费站内原报告和审核清单，不接受外部成绩。"""
import json
from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

from django.db import transaction
from django.db.models import F

from botend.models import (SimcApl, SimcReferencePublication, SimcReferenceSimulation as Result,
                           SimcReferenceSimulationConfig as Config, SimcSceneBatch, SimcTalentString)
from botend.services import simc_reference_simulations as sim, simc_scene_selection as scenes
from botend.services.simc_ptr_inputs import _ptr_template
from .simc_ptr_plans import plan_key, title
from botend.services.simc_reference_rankings import _read_queryset, _ranking_hero

KEY = 'ptr-71601-6555dfda-5a98e961'
REV = '6555dfdacb616da4e57ae7e8e7b064d7cb4e3362'
BUILD = '12.2.0.71601'
PATCH = '5a98e9613fda7ba9d5fabe053c101e71a46b97b70ba187f69feaf9c26b3c0db8'
SETTINGS, TEMPLATE, AGENT, BACKEND = 2, 3, 13, 1
# 原榜唯一有归属的已公开方案。只读引用，不能据此放行同一作者的其他方案。
OWNED_REPORT, OWNED_TALENT, OWNER = 8467, 1436, 1
OWNED_SCENES = {8466: 3, 8467: 4}
PREFIX = SimcTalentString.SCENE_PREFIXES[1] + KEY + ':'


def digest(value):
    return sha256(value.encode()).hexdigest()


def manifest():
    data = json.loads((Path(__file__).parents[1] / 'data/simc_ptr_71601.json').read_bytes())
    slots = Counter((r['spec'], r['tree'], r['targets']) for r in data)
    if (len(slots) != 108 or len({r['report'] for r in data}) != 108 or
            len({r['spec'] for r in data}) != 27 or
            any(r['scenario'] != {1: 3, 8: 4}.get(r['targets']) or
                (r['spec'] == 'druid_balance' and digest(r['code']) != r['original']) for r in data) or
            any(slots[s, h, 1] != 1 or slots[s, h, 8] != 1 for s, h, _ in slots) or
            set(Counter(s for s, _, _ in slots).values()) != {4}):
        raise ValueError('清单坐标或平衡德保留码不符')
    return {r['report']: r for r in data}


def published():
    return SimcSceneBatch.objects.filter(key=KEY, coordinate__active=True).values_list(
        'coordinate', flat=True).first() or {}


def previous_engine(row, scene, cache):
    # 只拦截旧坐标上的历史任务及迟到旧内核。新场景、新资源、后续正式择优独立维护。
    if 'release' not in cache:
        cache['release'] = published()
    release = cache['release']
    scope = release.get('slots', {}).get(f'{row.config_id}:{scene.pk}')
    if not scope or row.pk in scope['rows']:
        return False
    frozen = row.snapshot
    resources = frozen.get('resources', {})
    if (row.profile_id != scope['profile'][0] or row.apl_id != scope['apl']
            or resources.get('profile') != scope['profile'] or resources.get('template') != scope['template']
            or frozen.get('simulation_params') != scope['params']):
        return False
    if row.pk <= release['cutoff']:
        return True
    if row.selection and row.selection.get('winner'):
        identity = row.selection.get('identity', {})
        return identity.get('revision') == REV and identity.get('patch') != PATCH
    if not row.task_id:
        return True
    run = row.task.simulation_runs.filter(status='completed').values('resource_manifest').first()
    if not run:
        return True
    claim = (run['resource_manifest'] or {}).get('scene_claim') or {}
    return not claim or (claim.get('revision') == REV and claim.get('patch') != PATCH)


def _owned_source(entries, item, result_id):
    return entries.filter(
        result_id=result_id, talent_id=OWNED_TALENT, talent__owner_user_id=OWNER,
        result__requested_by_id=OWNER, result__task__user_id=OWNER, talent__is_system=False, talent__use_ptr=True,
        talent__spec=item['spec'], talent__talent=item['code'], config__use_ptr=True,
        config__spec_key=item['spec'], spec_key=item['spec'], profile_id=item['profile'],
        scenario_id=OWNED_SCENES[result_id], apl_id=item['apl'], result__selection__isnull=True,
        result__config_id=F('config_id'), result__scenario_id=F('scenario_id'),
        result__profile_id=F('profile_id'), result__talent_id=F('talent_id'), result__apl_id=F('apl_id'),
        result__task__is_active=True, result__task__current_status=2,
        result__task__artifacts__artifact_type='html_report',
        result__task__artifacts__run__status='completed',
        result__task__artifacts__run__task_id=F('result__task_id')).distinct()


def _owned_archive(covered, item):
    ids = [pk for pk in OWNED_SCENES if _owned_source(covered, item, pk).exists()]
    if OWNED_REPORT not in ids:
        raise ValueError('原公开天赋发布关系已变化')
    return ids


def archived_reports(result_id):
    entries = _read_queryset(archived_id=result_id)
    if result_id not in published().get('archive', []):
        return entries.none()
    if result_id in OWNED_SCENES:
        return _owned_source(entries, manifest()[OWNED_REPORT], result_id)
    return entries.filter(result__task__current_status=2, result__task__is_active=True,
                          result__selection__isnull=True, talent__owner_user_id__isnull=True)


def engine(config):
    version = scenes.identity(config, AGENT)
    if (config.backend_id != BACKEND or version['backend'] != REV or version['revision'] != REV
            or version['build'] != BUILD or version.get('patch') != PATCH or 'talent_build' in version):
        raise ValueError(f'后台、天赋库或节点实测未就绪：{version}')
    return version


def actions(text):
    return digest('\n'.join(line for line in text.splitlines() if line.startswith('actions')))


def inputs(old, item):
    config, talent, apl = old.config, old.talent, old.apl
    if old.pk == OWNED_REPORT:
        if not _owned_source(_read_queryset(), item, old.pk).exists():
            raise ValueError(f'{old.pk} 原公开天赋归属、报告或发布关系不匹配')
    elif not talent.is_system or talent.owner_user_id is not None:
        raise ValueError(f'{old.pk} 原天赋不是无归属系统资源')
    hero = scenes.hero_subtree_name_zh(scenes.HERO_SUBTREE_ID_TO_NAME[item['tree']])
    if (not config.use_ptr or config.spec_key != item['spec'] or config.settings_id != SETTINGS
            or config.template_id != TEMPLATE or old.scenario_id != item['scenario']
            or old.profile_id != item['profile'] or old.talent_id != item['talent']
            or old.apl_id != item['apl'] or apl.source != SimcApl.SOURCE_PTR_PREPARED
            or _ranking_hero(talent.hero_talent_names) != hero
            or digest(talent.talent) != item['original'] or old.status != 'completed'):
        raise ValueError(f'{old.pk} 原报告资源或英雄树不匹配')
    frozen = sim.snapshot(config, old.profile, talent, apl, old.scenario)
    params = frozen['simulation_params']
    if (sim.normalized_snapshot(old.snapshot) != frozen or params['iterations'] != 10000
            or params['desired_targets'] != item['targets'] or params.get('target_error')
            or params['max_time'] != (300 if item['targets'] == 1 else 120)):
        raise ValueError(f'{old.pk} 原报告装备、循环或场景已漂移')
    payload = sim.tasks._build_apl_payload(apl, talent)
    edited = _ptr_template(SimpleNamespace(game_build=BUILD, simc_revision=REV), config.spec_key, payload['content'])
    if actions(payload['content']) != item['before'] or actions(edited) != item['after']:
        raise ValueError(f'{old.pk} 原循环或修订循环不一致')
    payload['content'] = edited
    frozen['resources']['apl'] = [apl.pk, sim.tasks._compute_content_hash(payload)]
    return frozen, payload, hero


def release_snapshot(row, scene):
    n = row.selection['source']['release71601']
    item = manifest()[n]
    old = originals().get(pk=n)
    frozen, payload, _ = inputs(old, item)
    talent = row.talent
    if (row.selection['batch'] != KEY or row.selection['baseline'] != old.talent_id
            or row.config_id != old.config_id or scene.pk != old.scenario_id or row.scenario_id != scene.pk
            or row.profile_id != old.profile_id or row.apl_id != old.apl_id
            or row.selection['identity'] != engine(row.config)
            or talent.talent != item['code'] or talent.system_key not in (PREFIX + digest(item['code']),
                plan_key(item['spec'], item['tree'], item['code']))
            or talent.owner_user_id or not talent.is_system or not talent.is_active or talent.is_selectable
            or talent.spec != item['spec'] or talent.default_apl_id != old.apl_id
            or talent.hero_talent_names != old.talent.hero_talent_names):
        raise ValueError(f'{n} 批次绑定已变化')
    frozen['resources']['talent'] = [talent.pk, sim.tasks._compute_content_hash(sim.tasks._build_talent_payload(talent))]
    return frozen, payload


def originals():
    return Result.objects.select_related('config__settings__backend', 'config__settings__template',
                                         'profile', 'talent', 'apl', 'scenario__settings')


def check_codes(items):
    provider = scenes.TalentMetadataProvider(talent_version=scenes.talent_version(True))
    cache = {}
    for n, item in items.items():
        spec = item['spec']
        if spec not in cache:
            cache[spec] = provider.get_decoder_node_list(scenes._simc_spec_identity(spec)[0])
        tree, entries = scenes.verify_code(spec, item['code'], cache[spec])
        if tree != item['tree']:
            raise ValueError(f'{n} 天赋树不匹配')
        scenes.check_observed_parents(entries, cache[spec])


def _trial_talent(key, name, base, code):
    # 待验项必须是同一方案的独立系统草稿，绝不借用公开、个人或其他批次的实体。
    values = dict(spec=base.config.spec_key, talent=code, use_ptr=True, is_system=True,
                  hero_talent_names=base.talent.hero_talent_names, default_apl_id=base.apl_id,
                  is_selectable=False, owner_user_id=None, is_active=True)
    row, created = SimcTalentString.objects.select_for_update().get_or_create(
        system_key=key, defaults=dict(name=name, **values))
    if not created and (any(getattr(row, k) != v for k, v in values.items())
                        or row.simcreferencepublication_set.exists()
                        or Result.objects.filter(talent=row).exists()):
        raise ValueError('同键天赋存在其他绑定，不能作为本批独立试算')
    return row


def prepare(items, version, user_id):
    check_codes(items)
    if scenes.talent_version(True).current_build != BUILD:
        raise ValueError("当前天赋库不是目标构建")
    old_rows = originals().in_bulk(items)
    if set(old_rows) != set(items):
        raise ValueError('原报告缺失')
    groups = defaultdict(list)
    for n, item in items.items():
        frozen, payload, hero = inputs(old_rows[n], item)
        groups[item['code']].append((old_rows[n], frozen, payload, hero))
    for group in groups.values():
        base, _, payload, hero = group[0]
        if any(r.apl_id != base.apl_id or p != payload or h != hero for r, _, p, h in group):
            raise ValueError('同码跨场景循环不一致')
    if not user_id:
        return dict(state='预演通过', codes=len(groups), identity=version, total=len(items))
    ids = []
    for code, group in groups.items():
        base, _, _, hero = group[0]
        label = '双场景' if len(group) > 1 else ('单体' if items[base.pk]['targets'] == 1 else '8目标')
        key = plan_key(base.config.spec_key, items[base.pk]['tree'], code)
        name = title(base.config.spec_key, code, [hero], key) or f'{hero} · 站内模拟择优 · {label}'
        talent = _trial_talent(key, name, base, code)
        for old, frozen, _, _ in group:
            frozen['resources']['talent'] = [talent.pk, sim.tasks._compute_content_hash(
                sim.tasks._build_talent_payload(talent))]
            source = dict(release71601=old.pk, agent_probe=True, label=name)
            row = Result.objects.create(
                config=old.config, profile=old.profile, talent=talent, apl=old.apl, scenario=old.scenario,
                requested_by_id=user_id, snapshot=frozen, signature=sim.tasks._compute_content_hash(frozen),
                selection=dict(batch=KEY, identity=version, baseline=old.talent_id, source=source,
                               hero=hero, stage='final', winner=False))
            ids.append(row.pk)
    return SimcSceneBatch.objects.create(key=KEY, name=KEY, coordinate=dict(active=False),
        plan=dict(identity=version, rows=ids, manifest=sim.tasks._compute_content_hash(items)))


def switch(batch, rows, configs, rollback, *, verify_only=False):
    plan = batch.plan
    by_spec = defaultdict(set)
    variants = defaultdict(dict)
    for row in rows:
        by_spec[row.config.spec_key].add(row.talent_id)
        if not rollback:
            frozen, payload = release_snapshot(row, row.scenario)
            scored = scenes.score(Result.objects.filter(pk=row.pk), plan['identity'], frozen, agent_probe=True)
            if (not scored or row.snapshot != frozen or row.task.simulation_params != frozen['simulation_params']
                    or row.task.apl_version.payload != payload
                    or row.task.talent_version.payload != sim.tasks._build_talent_payload(row.talent)
                    or not row.task.artifacts.filter(
                        artifact_type='html_report', run__task_id=row.task_id, run__status='completed',
                        file_size__gt=0, content_hash__regex='^[0-9a-f]{64}$').exists()):
                raise ValueError(f'{row.pk} 缺少合格实跑、冻结输入或报告')
            variants[row.apl_id][digest(row.talent.talent)] = payload['content']
    if verify_only:
        return
    covered = _read_queryset().filter(config_id__in=configs, scenario_id__in={r.scenario_id for r in rows},
                                      profile_id__in={r.profile_id for r in rows}, apl_id__in={r.apl_id for r in rows})
    if not rollback:
        # 仅原先已公开、当前可读的普通报告可保留旧链接，继续沿用原发布关系与权限。
        archive = list(covered.exclude(result_id__in=OWNED_SCENES).filter(result__selection__isnull=True,
            result__task__artifacts__artifact_type='html_report', result__task__is_active=True,
            result__task__current_status=2, talent__owner_user_id__isnull=True
        ).values_list('result_id', flat=True).distinct())
        if OWNED_REPORT in {row.selection['source']['release71601'] for row in rows}:
            archive.extend(_owned_archive(covered, manifest()[OWNED_REPORT]))
        plan['previous'] = {}
        plan['visible'] = list(covered.values_list('result_id', flat=True))
        slots = {}
        for row in rows:
            resources = row.snapshot['resources']
            slot = slots.setdefault(f'{row.config_id}:{row.scenario_id}', dict(
                profile=resources['profile'], apl=row.apl_id, template=resources['template'],
                params=row.snapshot['simulation_params'], rows=[]))
            slot['rows'].append(row.pk)
        batch.coordinate = dict(active=True, archive=archive, slots=slots,
                                cutoff=Result.objects.order_by('-pk').values_list('pk', flat=True).first())
    else:
        batch.coordinate = dict(active=False)
    for apl in SimcApl.objects.select_for_update().filter(pk__in={r.apl_id for r in rows}):
        key = str(apl.pk)
        if rollback:
            previous, expected = plan['previous'][key]
            if sim.tasks._compute_content_hash(apl.validation_diagnostics) != expected:
                raise ValueError(f'循环 {key} 已变化，拒绝覆盖')
            apl.validation_diagnostics = previous
        else:
            previous = deepcopy(apl.validation_diagnostics)
            scope = apl._ptr_hero_coverage()
            if not scope:
                raise ValueError(f'循环 {key} 缺英雄树验证')
            verified = scope['verified_talent_hashes']
            for code_hash, content in variants[apl.pk].items():
                if code_hash not in verified:
                    verified.append(code_hash)
                scope.setdefault('talent_content_variants', {})[code_hash] = content
            plan['previous'][key] = [previous, sim.tasks._compute_content_hash(apl.validation_diagnostics)]
        # 批次末尾统一重建索引，避免逐个信号反复扫描。
        SimcApl.objects.filter(pk=apl.pk).update(validation_diagnostics=apl.validation_diagnostics)
    for spec, ids in by_spec.items():
        pub = SimcReferencePublication.objects.select_for_update().get(spec_key=spec, use_ptr=True, is_published=True)
        if rollback:
            pub.talents.remove(*ids)
        else:
            pub.talents.add(*ids)
        SimcTalentString.objects.filter(pk__in=ids).update(is_selectable=not rollback)
    for row in rows:
        row.selection['winner'] = not rollback
        Result.objects.filter(pk=row.pk).update(selection=row.selection)
    plan['state'] = '已回退' if rollback else '已发布'
    batch.save(update_fields=['plan', 'coordinate'])
    scenes.refresh_configs(configs)
    current = covered.all()
    visible = set(current.values_list('result_id', flat=True))
    if rollback:
        if visible != set(plan['visible']):
            raise ValueError('回退后可见结果与发布前不一致，已取消操作')
    elif visible != set(plan['rows']) or current.exclude(recommended_sha256=plan['identity']['sha256']).exists():
        raise ValueError('上线后索引不完整或混入其他成绩')


@transaction.atomic
def execute(action='preview', user_id=None, binary=None):
    items = manifest()
    keys = {i['spec'] for i in items.values()}
    writing = action in ('queue', 'retry', 'publish', 'rollback')
    query = Config.objects.filter(use_ptr=True, spec_key__in=keys).order_by('pk')
    configs = list(query.select_for_update() if writing else query)
    if len(configs) != len(keys) or {c.settings_id for c in configs} != {SETTINGS}:
        raise ValueError('PTR 专精或全局设置不符')
    ids = [c.pk for c in configs]
    batches = SimcSceneBatch.objects.filter(key=KEY)
    if writing:
        sim.SimcReferenceSimulationSettings.objects.select_for_update().get(pk=SETTINGS)
        batches = batches.select_for_update()
    batch = batches.first()
    if action == 'precheck':
        if batch:
            raise ValueError('已创建批次，请使用 status')
        return prepare(items, None, None)
    if action not in ('status', 'rollback'):
        version = engine(configs[0])
        if action != 'preview' and binary != version['sha256']:
            raise ValueError('请显式确认节点二进制摘要')
        if batch and version != batch.plan['identity']:
            raise ValueError('执行节点版本与本批不符')
    if action == 'queue' and (not user_id or user_id < 1):
        raise ValueError('请传入任务申请人 ID')
    if not batch:
        if action not in ('preview', 'queue'):
            raise ValueError('尚未创建该批次')
        batch = prepare(items, version, user_id if action == 'queue' else None)
        if action == 'preview':
            return batch
    plan = batch.plan
    query = Result.objects.filter(pk__in=plan['rows']).order_by('pk')
    rows = list(query.select_for_update() if writing else query)
    if (len(rows) != len(items) or plan['manifest'] != sim.tasks._compute_content_hash(items)
            or {r.selection['source']['release71601'] for r in rows} != set(items)):
        raise ValueError('批次成员与清单不符')
    if action == 'retry':
        for row in rows:
            if row.status not in ('failed', 'cancelled'):
                continue
            if release_snapshot(row, row.scenario)[0] != row.snapshot:
                raise ValueError(f'{row.pk} 原输入已变化')
            i = plan['rows'].index(row.pk)
            plan.setdefault('retries', []).append(row.pk)
            row.pk, row.task, row.status, row.error, row.dps = None, None, 'queued', '', None
            row.save(force_insert=True)
            plan['rows'][i] = row.pk
        batch.save(update_fields=['plan'])
    if action in ('verify', 'publish') and not batch.coordinate['active']:
        switch(batch, rows, ids, False, verify_only=action == 'verify')
    if action == 'rollback' and batch.coordinate['active']:
        switch(batch, rows, ids, True)
    if action in ('verify', 'publish') and batch.coordinate['active']:
        current = _read_queryset().filter(result_id__in=plan['rows'], recommended_sha256=plan['identity']['sha256'])
        if current.count() != len(items):
            raise ValueError('当前索引已变化，请复核')
    return dict(state=plan.get('state', '待验收'), verified=action in ('verify', 'publish'), identity=plan['identity'],
                counts=dict(Counter(r.status for r in rows)), reports=plan['rows'],
                failures={r.pk: r.error[:200] for r in rows if r.status == 'failed'})

"""预演并原子更新已公开的 PTR 12.2 资料，复用专用模拟队列。"""
from copy import deepcopy
from hashlib import file_digest, sha256
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from botend.models import SimcReferencePublication, SimcReferenceSimulationConfig, SimcTalentString
from botend.services import simc_reference_simulations as simulations
from botend.services import simc_task_service as tasks
from botend.services.simc_ptr_apl_selection import ptr_resources, ptr_snapshot
from botend.services.simc_ptr_inputs import ALL_SPECS, SOURCE, _equipment_slots, _reserve_slot, _update_fields
from botend.services.simc_ptr_native import NativePtrInspector
from botend.services.simc_ptr_reference_refresh import (
    bind_verified, choose_talents, digest, ranking_batch, scene_params, upgrade_gear, variants_for,
)


def read_panel(snapshot, specs, *, lock=False):
    def rows(model):
        return model.objects.select_for_update() if lock else model.objects.all()

    publications = rows(SimcReferencePublication).filter(
        is_published=True, use_ptr=True, profiles__source=SOURCE, profiles__is_active=True,
        profiles__user_id=None, profiles__use_ptr=True, profiles__sync_version=snapshot.simc_revision)
    published = {p.spec_key: p for p in publications}
    keys = sorted(set(specs or published))
    if not keys or set(keys) - published.keys():
        raise ValueError('只允许已经公开且同修订的 PTR 系统资料')
    configs = list(rows(SimcReferenceSimulationConfig).filter(
        use_ptr=True, spec_key__in=keys).order_by('spec_key'))
    if len(configs) != len(keys):
        raise ValueError('公开专精缺少模拟配置')
    settings = rows(simulations.SimcReferenceSimulationSettings).get(pk=configs[0].settings_id)
    if lock:
        settings.backend = rows(simulations.SimcBackendBinary).get(pk=settings.backend_id)
        settings.template = rows(simulations.SimcContentTemplate).get(pk=settings.template_id)
    simulations.validate_settings(settings)
    backend = settings.backend
    if (not settings.use_ptr or backend.identifier != 'production' or backend.is_updating
            or backend.current_version != snapshot.simc_revision):
        raise ValueError('PTR 全局后端不是同修订可用 production')
    scenes = list(rows(simulations.SimcReferenceSimulationScenario).filter(
        settings=settings, is_enabled=True).order_by('pk'))
    targets = sorted(simulations.scenario_simulation_params(s)['desired_targets'] for s in scenes)
    if len(targets) != 2 or targets[0] != 1 or targets[1] <= 1:
        raise ValueError('只支持单体及多目标各一个启用场景')
    changing = any(s.simulation_params != scene_params(s.simulation_params) for s in scenes)
    if lock and changing and set(keys) != published.keys():
        raise ValueError('场景由 PTR 全局共享，首次修改须全批，之后可按专精补缺')
    resources = {}
    for config in configs:
        spec = config.spec_key
        profile, talents, apl = ptr_resources(spec, snapshot.simc_revision, lock=lock)
        public = published[spec]
        if (config.settings_id != settings.pk or apl.validation_game_build != snapshot.game_build
                or not apl.has_current_validation((snapshot.simc_revision, snapshot.game_build))
                or any(t.default_apl_id != apl.pk for t in talents.values())
                or set(public.profiles.values_list('pk', flat=True)) != {profile.pk}
                or set(public.talents.values_list('pk', flat=True)) != {t.pk for t in talents.values()}
                or set(public.apls.values_list('pk', flat=True)) != {apl.pk}):
            raise ValueError(f'{spec} 公开资源、默认绑定或验证版本不符')
        resources[spec] = profile, talents, apl
    return configs, settings, scenes, resources


def state(panel):
    configs, settings, scenes, resources = panel
    result = dict(configs=[c.pk for c in configs], backend=settings.backend_id,
                  template=[settings.template_id, tasks._compute_content_hash(tasks._build_template_payload(settings.template))],
                  scenes={str(s.pk): s.simulation_params for s in scenes}, specs={})
    for spec, (profile, talents, apl) in resources.items():
        result['specs'][spec] = dict(
            profile=profile.pk, equipment=profile.player_equipment,
            profile_hash=tasks._compute_content_hash(tasks._build_profile_payload(profile)),
            apl=apl.pk, apl_sha256=digest(apl.content), diagnostics=deepcopy(apl.validation_diagnostics),
            talents={str(h): dict(id=t.pk, code=t.talent, default=t.default_apl_id,
                                  payload=tasks._compute_content_hash(tasks._build_talent_payload(t)),
                                  apl_sha256=digest(apl.content_for_talent(t.talent))) for h, t in talents.items()})
    return result


def preview(snapshot, panel, inspector, supplement):
    before = state(panel)
    _, settings, scenes, resources = panel
    batch = ranking_batch(resources)
    build = batch[2].resolved_version.current_build
    if supplement and (supplement['branch'] != 'ptr' or supplement['build'] != build):
        raise ValueError('补证分支或观察构建不符')
    report = dict(snapshot=snapshot.pk, revision=snapshot.simc_revision, execution_build=snapshot.game_build,
                  observation_build=build, ranked_at=batch[1].isoformat(), before=before, results={},
                  agents=list(settings.backend.agents.filter(is_active=True).values(
                      'id', 'current_version', 'capabilities__binary_revision', 'capabilities__binary_sha256',
                      'capabilities__dbc_build')))
    for scene in scenes:
        scene.simulation_params = scene_params(scene.simulation_params)
    params = [simulations.scenario_simulation_params(s) for s in scenes]
    ids = {i for p, _, _ in resources.values() for i, _ in _equipment_slots(p.player_equipment).values()}
    variants = variants_for(ids)
    report['variant_hash'] = tasks._compute_content_hash(variants)
    report['batches'] = sorted({v['batch_key'] for v in variants})
    if len(report['batches']) != 1:
        raise ValueError('没有唯一的已发布 PTR 装备批次')
    for spec, (profile, talents, apl) in resources.items():
        equipment, gear = upgrade_gear(profile.player_equipment, variants)
        picks, audit = choose_talents(spec, equipment, talents, apl, params, batch, inspector,
                                      supplement.get('rows', []))
        bind_verified(apl, talents, picks)
        profile.player_equipment = equipment
        for hero, talent in talents.items():
            talent.talent = picks[hero]['code']
        report['results'][spec] = dict(gear=gear, picks=picks, audit=audit)
    report['after'] = state(panel)
    return report


def _matches(panel, plan, expected):
    # 预演时尚无新主键。只接受原槽中完全匹配的后像，且须能找到原主键、原码和原修订。
    actual = state(panel)
    if expected is plan['after']:
        for spec, (_, talents, _) in panel[-1].items():
            for hero, current in talents.items():
                old = plan['before']['specs'][spec]['talents'][str(hero)]
                if current.pk == old['id'] or current.talent == old['code']:
                    continue
                if SimcTalentString.objects.filter(
                        pk=old['id'], talent=old['code'], owner_user_id=None, is_system=True, spec=spec,
                        system_key=_archive(current, old['id'])).exists():
                    actual['specs'][spec]['talents'][str(hero)]['id'] = old['id']
    return actual == expected


def _archive(current, pk):
    prefix, tree = current.system_key.rsplit(':' + current.spec + ':', 1)
    return f'{prefix}:archive:{pk}:{current.spec}:{tree}'


def _swap(public, talent, target, rollback):
    if talent.talent == target['code']:
        return
    key = talent.system_key
    replacement = SimcTalentString.objects.select_for_update().filter(
        pk=target['id'], system_key=_archive(talent, target['id']), talent=target['code'],
        is_system=True, owner_user_id=None, spec=talent.spec, is_active=True, is_selectable=True,
    ).first() if rollback else None
    if rollback and not replacement:
        raise ValueError('没有匹配的原始天赋归档，禁止覆盖已引用的天赋')
    _reserve_slot(key, replacement, talent.spec)
    if replacement:
        _update_fields(replacement, dict(system_key=key))
    else:
        replacement = SimcTalentString.objects.create(
            system_key=key, owner_user_id=None, is_system=True, name=talent.name, spec=talent.spec,
            snapshot_name=talent.snapshot_name, talent=target['code'], use_ptr=True,
            default_apl_id=talent.default_apl_id, hero_talent_names=talent.hero_talent_names)
    public.talents.remove(talent)
    public.talents.add(replacement)


@transaction.atomic
def apply_plan(snapshot, specs, plan, user_id, rollback):
    panel = read_panel(snapshot, specs, lock=True)
    configs, _, scenes, resources = panel
    before, after = plan['before'], plan['after']
    if rollback:
        before, after = after, before
    if not _matches(panel, plan, after):
        if not _matches(panel, plan, before):
            raise ValueError('公开资料、分树绑定、场景或模板发生漂移')
        if not rollback:
            ids = {i for p, _, _ in resources.values() for i, _ in _equipment_slots(p.player_equipment).values()}
            if tasks._compute_content_hash(variants_for(ids)) != plan['variant_hash']:
                raise ValueError('PTR 装备批次或变体已变化')
        for scene in scenes:
            _update_fields(scene, dict(simulation_params=after['scenes'][str(scene.pk)]))
        for spec, (profile, talents, apl) in resources.items():
            target = after['specs'][spec]
            selected = {h: target['talents'][str(h)] for h in talents}
            bind_verified(apl, talents, selected)
            if apl.validation_diagnostics != target['diagnostics'] or digest(apl.content) != target['apl_sha256']:
                raise ValueError(f'{spec} APL 正文或验证记录不一致')
            if before['specs'][spec]['diagnostics'] != target['diagnostics']:
                apl.save(update_fields=['validation_diagnostics'])
            _update_fields(profile, dict(player_equipment=target['equipment']))
            public = SimcReferencePublication.objects.get(use_ptr=True, spec_key=spec)
            for hero, talent in talents.items():
                _swap(public, talent, selected[hero], rollback)
        if not _matches(read_panel(snapshot, specs, lock=True), plan, after):
            raise ValueError('写后回读与预演不符')
    if rollback:
        return dict(restored=len(resources))
    counts = simulations.enqueue_configs([c.pk for c in configs], user_id)
    if counts['errors'] or counts['created'] + counts['skipped'] != 4 * len(configs):
        raise ValueError(f'队列登记不完整，整批回滚 {counts}')
    return counts


class Command(BaseCommand):
    help = '预演或按已复核文件刷新 12.2 PTR 公开资料及单体、多目标队列'

    def add_arguments(self, parser):
        parser.add_argument('--snapshot-id', type=int, required=True)
        parser.add_argument('--spec', action='append', choices=ALL_SPECS)
        parser.add_argument('--plan', type=Path, required=True)
        parser.add_argument('--dbc-dir', type=Path)
        parser.add_argument('--supplement', type=Path)
        parser.add_argument('--binary-sha256', required=True)
        parser.add_argument('--expect-sha256')
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--rollback', action='store_true')
        parser.add_argument('--user-id', type=int)

    def handle(self, *args, **opts):
        if opts['apply']:
            raise CommandError('旧成绩批次写入已关闭，请在方案管理中试跑并采用')
        try:
            snapshot = ptr_snapshot(opts['snapshot_id'])
            panel = read_panel(snapshot, opts['spec'])
            binary = Path(panel[1].backend.simc_path).resolve(strict=True)
            with binary.open('rb') as stream:
                binary_hash = file_digest(stream, 'sha256').hexdigest()
            if binary_hash != opts['binary_sha256']:
                raise ValueError('二进制哈希不符')
            path = opts['plan']
            if opts['apply']:
                raw = path.read_bytes()
                if sha256(raw).hexdigest() != opts['expect_sha256']:
                    raise ValueError('须指定预演文件的准确 SHA-256')
                plan = json.loads(raw)
                if (plan['snapshot'] != snapshot.pk or plan['revision'] != snapshot.simc_revision
                        or plan['execution_build'] != snapshot.game_build or plan['binary'] != binary_hash
                        or opts['supplement'] or (not opts['rollback'] and (opts['user_id'] or 0) < 1)):
                    raise ValueError('快照、二进制、参数或投递用户不符')
                result = apply_plan(snapshot, opts['spec'], plan, opts['user_id'], opts['rollback'])
            else:
                if opts['rollback'] or not opts['dbc_dir'] or path.exists():
                    raise ValueError('预演需指定执行 DBC、新文件路径，回滚需显式 --apply')
                inspector = NativePtrInspector(str(binary), snapshot, dbc_dir=opts['dbc_dir'])
                supplement = json.loads(opts['supplement'].read_bytes()) if opts['supplement'] else {}
                plan = preview(snapshot, panel, inspector, supplement)
                plan.update(binary=binary_hash, node_entries=inspector.node_entries_sha256)
                raw = json.dumps(plan, ensure_ascii=False, indent=2).encode()
                with path.open('xb') as stream:
                    stream.write(raw)
                result = dict(sha256=sha256(raw).hexdigest(), specs=len(plan['results']),
                              retained=[f'{s}/{h}' for s, v in plan['results'].items()
                                        for h, item in v['picks'].items() if item['rank'] is None])
            self.stdout.write(json.dumps(result, ensure_ascii=False))
        except (ValueError, TypeError, KeyError, OSError) as exc:
            raise CommandError(str(exc)) from exc

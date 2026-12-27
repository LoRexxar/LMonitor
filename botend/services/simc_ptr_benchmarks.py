"""使用当前站内 PTR 资源准备 12.2 基准面板。"""

from collections import defaultdict
from math import isfinite

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q

from botend.constants.wow import SPEC_IDENTITY_MAP, SPEC_ROLE
from botend.models import SimcBenchmarkPanel, SimcBenchmarkProfile, WowItemSnapshot, WowItemVariantSnapshot
from botend.services.midnight_trinket_catalog import PTR_EXCLUDED_SPEC_KEYS, parse_ptr_12_1_catalog
from botend.services.simc_benchmark_config import (
    MAX_PROFILES_PER_SPEC, normalize_panel_payload, replace_panel_config,
    resolve_default_benchmark_resources,
)
from botend.services.simc_equipment_eligibility import EquipmentEligibility
from botend.services.simc_player_config import (
    SUPPORTED_SIMC_SPEC_IDENTITIES, canonical_simc_profile_key, normalize_battlenet_class_name,
    simc_spec_slug,
)


DPS_SLUG = 'ptr-12-2-dps-benchmark'
TRINKET_SLUG = 'ptr-12-2-trinket-benchmark'
_SUPPORTED_SPECS = {f'{actor}_{spec}' for actor, spec in SUPPORTED_SIMC_SPEC_IDENTITIES} - PTR_EXCLUDED_SPEC_KEYS
_DPS_SPECS = {
    f'{normalize_battlenet_class_name(actor)}_{simc_spec_slug(spec)}'
    for (actor, spec), role in SPEC_ROLE.items() if role == 'dps'
}
_SCENARIOS = (
    ('st_patchwerk', '单体 Patchwerk (1 Target / 300s)', 1, 300),
    ('aoe_5t', '5目标 AOE (5 Targets / 40s)', 5, 40),
    ('aoe_20t', '20目标 AOE (20 Targets / 40s)', 20, 40),
)


def _resolve_panel_specs(user_id, specs, *, dps_only, include_wcl_talents, allow_live_apl_fallback):
    if specs:
        keys = list(dict.fromkeys(canonical_simc_profile_key(value) or value for value in specs))
    else:
        keys = sorted(_SUPPORTED_SPECS & _DPS_SPECS if dps_only else _SUPPORTED_SPECS)

    configured, skipped = [], {}
    for key in keys:
        if key not in _SUPPORTED_SPECS:
            skipped[key] = '专精不在 PTR 基准范围内'
            continue
        try:
            resource = resolve_default_benchmark_resources(
                [key], user_id, use_ptr=True, include_wcl_talents=include_wcl_talents,
                allow_live_apl_fallback=allow_live_apl_fallback,
            )[key]
        except ValidationError as exc:
            skipped[key] = '；'.join(exc.messages)
            continue
        if not dps_only:
            slots = set()
            for line in resource['profile'].player_equipment.splitlines():
                if line.lstrip().startswith('###'):
                    break
                slot, separator, _ = line.partition('=')
                if separator:
                    slots.add(slot.strip().lower())
            if not {'trinket1', 'trinket2'} <= slots:
                skipped[key] = 'PTR 玩家配置缺少基准需要的两个饰品槽位'
                continue
        talents = resource.get('talents', [resource['talent']])
        if len(talents) > MAX_PROFILES_PER_SPEC:
            skipped[key] = f'共有 {len(talents)} 套天赋，超过面板每专精上限 {MAX_PROFILES_PER_SPEC}'
            continue
        configured.append({
            'class_name': key.split('_', 1)[0], 'spec_key': key,
            'apl_id': resource['apl'].pk, 'template_id': resource['template'].pk,
            'backend_id': resource['backend'].pk,
            'profiles': [{
                'profile_id': resource['profile'].pk, 'talent_string_id': talent.pk,
                'apl_id': resource['apl'].pk, 'label': talent.name,
            } for talent in talents],
        })
    return configured, skipped


def _build_payload(user_id, specs, *, name, slug, is_public, dps_only, include_20t,
                   include_wcl_talents, allow_live_apl_fallback):
    configured, skipped = _resolve_panel_specs(
        user_id, specs, dps_only=dps_only, include_wcl_talents=include_wcl_talents,
        allow_live_apl_fallback=allow_live_apl_fallback,
    )
    scenarios = [{
        'key': key, 'name': label, 'simulation_params': {
            'fight_style': 'CastingPatchwerk', 'desired_targets': targets,
            'max_time': duration, 'iterations': 10000,
        },
    } for key, label, targets, duration in _SCENARIOS[:3 if include_20t else 2]]
    return {
        'name': name, 'slug': slug, 'benchmark_type': SimcBenchmarkPanel.BENCHMARK_TYPE_STANDARD,
        'is_public': is_public, 'specs': configured, 'scenarios': scenarios, 'candidates': [],
        'comparison_config': {'allow_live_apl_fallback': True} if allow_live_apl_fallback else {},
    }, skipped


def build_ptr_dps_benchmark_payload(user_id, *, specs=(), slug=DPS_SLUG, is_public=False,
                                    include_20t=False, include_wcl_talents=True,
                                    allow_live_apl_fallback=False):
    return _build_payload(
        user_id, specs, name='[PTR] 12.2 S3 专精基准（单体 / AOE）', slug=slug,
        is_public=is_public, dps_only=True, include_20t=include_20t,
        include_wcl_talents=include_wcl_talents, allow_live_apl_fallback=allow_live_apl_fallback,
    )


def _source_labels(sources):
    for row in sources if isinstance(sources, list) else [sources]:
        if isinstance(row, dict):
            label = row.get('label') or row.get('instance_zh') or row.get('name') or row.get('instance')
            if isinstance(label, str) and label.strip():
                yield label.strip()


def _db_trinkets():
    items = {}
    levels = defaultdict(set)
    variants = WowItemVariantSnapshot.objects.filter(data_branch='ptr', item__inventory_type=12)
    variants = variants.order_by('item__item_id', '-updated_at', '-id').values_list(
        'item__item_id', 'item__name', 'item__name_zh', 'item__metadata',
        'item_level', 'source_json', 'metadata',
    )
    for ident, name, name_zh, metadata, level, sources, details in variants.iterator(chunk_size=500):
        facts = (details or {}).get('ptr_item') or (metadata or {}).get('branch_display', {}).get('ptr') or {}
        labels = ' / '.join(dict.fromkeys(_source_labels(sources))) or 'PTR 装备目录'
        items.setdefault(ident, (facts.get('name_zh') or facts.get('name') or name_zh or name, labels))
        if 1 <= level <= 1000:
            levels[ident].add(level)

    central = WowItemSnapshot.objects.filter(inventory_type=12).filter(
        Q(source__startswith='wago-ptr') | Q(metadata__ptr_preview=True),
    ).values_list('item_id', 'name', 'name_zh', 'metadata')
    for ident, name, name_zh, metadata in central.iterator(chunk_size=500):
        metadata = metadata or {}
        facts = metadata.get('branch_display', {}).get('ptr') or {}
        items.setdefault(ident, (facts.get('name_zh') or facts.get('name') or name_zh or name,
                                 'PTR 物品快照'))
        if not levels[ident]:
            level = facts.get('ref_item_level') or facts.get('db2_item_level') or metadata.get('item_level')
            if type(level) is int and 1 <= level <= 1000:
                levels[ident].add(level)
    return [(ident, name, label, levels[ident]) for ident, (name, label) in sorted(items.items())]


def _ptr_journal_drops():
    """只读活跃手册的 12.2 专区，不按副本名推测赛季。"""
    from botend.journal_models import JournalEncounter, JournalState
    from botend.services.journal_ptr_season import PTR_TIER

    release = JournalState.objects.filter(pk='wow-zhCN').values_list('active_release_id', flat=True).first()
    drops = {}
    if release:
        rows = JournalEncounter.objects.filter(instance__release_id=release).order_by().values_list(
            'instance__payload__tier_ids', 'instance__kind', 'instance__name', 'payload__loot')
        for tiers, kind, instance, loot in rows:
            if PTR_TIER['id'] not in (tiers or []):
                continue
            for entry in loot or []:
                if entry.get('slot') != 12:
                    continue
                ident = entry['item_id']
                row = drops.setdefault(ident, dict(kind=kind, name=entry.get('name'), label=instance, ids=set()))
                ids = set(entry.get('loot_spec_ids') or [])
                if ids and row['ids'] and ids != row['ids']:
                    raise ValueError(f'饰品 {ident} 手册拾取专精冲突')
                row['ids'].update(ids)
    return drops


def _journal_trinkets(configured):
    from botend.services.gear_builder_branch import PTR_SEASON

    drops = _ptr_journal_drops()
    variants = WowItemVariantSnapshot.objects.filter(
        season__season_key=PTR_SEASON, season__gear_sync_status='ready',
        batch_key=F('season__gear_batch_key'), game_build=F('season__game_build'),
        data_branch='ptr', game_build__startswith='12.2.', item__inventory_type=12,
        variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT,
    ).exclude(batch_key='').select_related('item').order_by('item__item_id', '-item_level', 'pk')
    items, returning = {}, {}
    names, restrictions = defaultdict(set), {}
    for row in variants:
        ident = row.item.item_id
        if drops and ident not in drops:
            continue
        drop = drops.get(ident, {})
        ptr = (row.item.metadata or {}).get('branch_display', {}).get('ptr') or {}
        metadata = row.metadata or {}
        translation = metadata.get('ptr_localization') or {}
        facts = metadata.get('ptr_item') or {}
        aliases = (translation.get('name_zh'), facts.get('name_zh'), ptr.get('name_zh'),
                   drop.get('name'), row.item.name_zh, facts.get('name'), ptr.get('name'), row.item.name)
        name = next((v for v in aliases if v), '')
        names[ident].update(v.strip().casefold() for v in aliases if v and v.strip())
        restrictions[ident] = set(ptr.get('loot_spec_ids') or [])
        if row.item_level < 300:
            if drop.get('kind') == 'dungeon':
                returning.setdefault(ident, (name, {drop['label']: None}, (367, 380)))
            continue
        localized = {s['instance_id']: s['instance_zh'] for s in translation.get('sources', [])
                     if s.get('instance_id') and s.get('instance_zh')}
        for source in row.source_json or []:
            kind = source.get('type')
            if kind == 'mythic_plus':
                if row.upgrade_track not in ('hero', 'myth') or not 1 <= row.track_rank <= row.track_max_rank:
                    continue
            elif kind != 'raid' or row.item_level not in (380, 389):
                continue
            levels = (380, 389) if kind == 'raid' and row.item_level == 389 else (367, 380)
            label = (source.get('instance_zh') or localized.get(source.get('instance_id'))
                     or drop.get('label') or source.get('instance') or source.get('label'))
            if not label:
                raise ValueError(f'饰品 {ident} 缺少手册来源')
            # 同一物品从最高掉落档确定代表装等，合并重复的掉落来源。
            items.setdefault(ident, (name, {}, levels))[1][label] = None
    covered = {alias for ident in items for alias in names[ident]}
    for ident in sorted(returning, reverse=True):
        if ident in items or names[ident] & covered:
            continue
        if not names[ident]:
            raise ValueError(f'回归饰品 {ident} 缺少名称，无法去重')
        items[ident] = returning[ident]
        covered.update(names[ident])

    for ident, (name, labels, levels) in items.items():
        journal = drops.get(ident, {}).get('ids')
        central = restrictions[ident]
        if journal and central and journal != central:
            raise ValueError(f'饰品 {ident} 手册与中央拾取专精不一致')
        ids = journal or central
        if not ids.intersection(SPEC_IDENTITY_MAP) or any(type(sid) is not int or sid <= 0 for sid in ids):
            raise ValueError(f'饰品 {ident} 缺少有效的 loot_spec_ids')
        allowed = {f'{normalize_battlenet_class_name(actor)}_{simc_spec_slug(spec)}'
                   for actor, spec in (SPEC_IDENTITY_MAP[sid] for sid in ids if sid in SPEC_IDENTITY_MAP)}
        if keys := sorted(configured & allowed):
            yield ident, name, ' / '.join(labels), levels, keys


def _reference_payload(specs, snapshot_id, slug, is_public):
    from botend.models import SimcReferenceSimulationSettings
    from botend.services.simc_ptr_apl_selection import SELECTION, SOURCES, executable_specs, ptr_resources, ptr_snapshot
    from botend.services.simc_ptr_inputs import _equipment_slots
    from botend.services.simc_reference_rankings import _read_queryset

    settings = SimcReferenceSimulationSettings.objects.select_related('backend').filter(
        use_ptr=True, is_enabled=True, backend__identifier='production', backend__is_active=True,
        backend__is_updating=False, template__isnull=False,
    ).first()
    if not settings:
        raise ValueError('缺少 PTR 公开模拟的 production 后端或模板')
    revision = settings.backend.current_version
    snapshot = ptr_snapshot(snapshot_id) if snapshot_id is not None else None
    if snapshot and snapshot.simc_revision != revision:
        raise ValueError('指定快照与公开模拟后端修订不一致')
    keys = executable_specs(revision, specs)
    scores = defaultdict(dict)
    rows = _read_queryset().filter(config__use_ptr=True, config__settings=settings, spec_key__in=keys)
    for spec, profile_id, apl_id, talent_id, params, dps in rows.values_list(
        'spec_key', 'profile_id', 'apl_id', 'talent_id', 'scenario__simulation_params', 'result__dps',
    ):
        targets = params.get('desired_targets')
        if targets not in (1, 8):
            continue
        pair = scores[spec, profile_id, apl_id, talent_id]
        bucket = 'single' if targets == 1 else 'multi'
        if bucket in pair or not isfinite(dps):
            raise ValueError(f'{spec} {targets} 目标成绩重复或无效')
        pair[bucket] = float(dps)

    configured = []
    for spec in keys:
        profile, talents, apl = ptr_resources(spec, revision)
        if any(level != 389 for slot, (_, level) in _equipment_slots(profile.player_equipment).items()
               if slot not in ('trinket1', 'trinket2')):
            raise ValueError(f'{spec} 公开装备并非主装 389')
        if (not apl.validation_game_build.startswith('12.2.') or apl.validation_revision != revision
                or apl.validation_status != apl.VALIDATION_VALID
                or (snapshot and snapshot.game_build != apl.validation_game_build)):
            raise ValueError(f'{spec} APL 未按当前 12.2 PTR 修订验证')
        if not any(d.get('code') == SELECTION and d.get('winner') in SOURCES
                   and d.get('revision') == revision and (snapshot_id is None or d.get('snapshot_id') == snapshot_id)
                   for d in apl.validation_diagnostics):
            raise ValueError(f'{spec} 缺少对应修订的 APL 择优记录')

        def score(talent):
            pair = scores[spec, profile.pk, apl.pk, talent.pk]
            if pair.keys() != {'single', 'multi'}:
                raise ValueError(f'{spec} 天赋 {talent.pk} 缺少当前公开配置的单体或多目标成绩')
            # 两个坐标的最大值对所有天赋相同，乘积排序与归一化几何平均等价。
            return pair['single'] * pair['multi'], pair['single'], -talent.pk

        winner = max(talents.values(), key=score)
        configured.append({
            'class_name': spec.split('_', 1)[0], 'spec_key': spec, 'apl_id': apl.pk,
            'template_id': settings.template_id, 'backend_id': settings.backend_id,
            'profiles': [{'profile_id': profile.pk, 'talent_string_id': winner.pk,
                          'apl_id': apl.pk, 'label': winner.name}],
        })
    return {
        'slug': slug, 'name': '[PTR] 12.2 S3 饰品模拟', 'is_public': is_public,
        'description': (f'基于 12.2 PTR 模拟资料 {len(keys)} 专精参考配置（主装 389 装等 + 择优 APL），'
                        '单体 300 秒 / 八目标 120 秒，对比 S3 团本与大秘境饰品相对 380 白板基准的 DPS 收益。'),
        'benchmark_type': SimcBenchmarkPanel.BENCHMARK_TYPE_STANDARD, 'specs': configured,
        'scenarios': [{
            'key': key, 'name': f'Patchwerk · {targets} 目标 / {duration} 秒',
            'simulation_params': dict(fight_style='Patchwerk', desired_targets=targets, max_time=duration,
                                      iterations=10000, use_class_raid_buff=True),
        } for key, targets, duration in (('castingpatchwerk', 1, 300), ('castingpatchwerk8', 8, 120))],
    }


def _fixture_trinkets(fixture):
    if not isinstance(fixture, dict) or not isinstance(fixture.get('items'), list):
        raise ValueError('饰品夹具需要 items 列表')
    if 'source' in fixture and 'unresolved' in fixture and 'schema_version' in fixture:
        catalog = parse_ptr_12_1_catalog(fixture)
        levels = defaultdict(set)
        for variant in catalog.variants:
            levels[variant.item_id].add(variant.item_level)
        return [(item.item_id, item.name, f'Wago DB2 {catalog.target_build}', levels[item.item_id])
                for item in catalog.items]

    result = []
    for item in fixture['items']:
        if not isinstance(item, dict) or type(item.get('item_id')) is not int or item['item_id'] <= 0:
            raise ValueError('夹具 item_id 必须为正整数')
        name, label, levels = item.get('name'), item.get('source_label', 'PTR 饰品夹具'), item.get('item_levels')
        if not isinstance(name, str) or not name.strip() or not isinstance(label, str):
            raise ValueError(f'夹具物品 {item["item_id"]} 的名称或来源无效')
        if not isinstance(levels, list) or any(type(level) is not int or not 1 <= level <= 1000 for level in levels):
            raise ValueError(f'夹具物品 {item["item_id"]} 的装等列表无效')
        result.append((item['item_id'], name.strip(), label.strip(), levels))
    return result


def build_ptr_trinket_benchmark_payload(user_id, *, specs=(), slug=TRINKET_SLUG, is_public=False,
                                        source='db', fixture=None, item_levels=(), include_wcl_talents=True,
                                        allow_live_apl_fallback=False, from_reference_publication=False,
                                        snapshot_id=None):
    if from_reference_publication:
        payload, skipped = _reference_payload(specs, snapshot_id, slug, is_public), {}
    else:
        payload, skipped = _build_payload(
            user_id, specs, name='[PTR] 12.2 S3 饰品基准', slug=slug, is_public=is_public,
            dps_only=False, include_20t=True, include_wcl_talents=include_wcl_talents,
            allow_live_apl_fallback=allow_live_apl_fallback,
        )
    if any(type(level) is not int or not 1 <= level <= 1000 for level in item_levels):
        raise ValueError('饰品装等必须是 1 至 1000 的整数')
    if source == 'db':
        items = _db_trinkets()
    elif source == 'journal':
        items = _journal_trinkets({spec['spec_key'] for spec in payload['specs']})
        payload['description'] = payload.get('description', '') + (
            '参考 12.2 冒险手册筛选。' if from_reference_publication else '严格按 12.2 冒险手册各专精真实掉落筛选。')
        if from_reference_publication and not item_levels:
            payload['description'] += '代表档为英雄 367、神话 380、尾王 389。'
    elif source == 'fixture':
        items = _fixture_trinkets(fixture)
    else:
        raise ValueError('未知饰品目录来源')
    fixed_reference = source == 'journal' or from_reference_publication
    candidates = {}
    for ident, name, label, levels, *scope in items:
        for level in sorted(set(item_levels or levels)):
            key = f'trinket-{ident}-{level}'
            candidates.setdefault(key, {
                'key': key, 'label': f'{(name or f"物品 {ident}")[:185]} · {level}',
                'source_label': label[:200], 'candidate_type': 'gear_swap',
                **({'spec_keys': scope[0]} if scope else {}),
                'params': {
                    'slot': 'trinket1', 'raw_value': f'id={ident},ilevel={level}', 'is_ptr': True,
                    'benchmark_profile': {
                        'kind': 'trinket_standard_reference', 'item_level': 380 if fixed_reference else level,
                    },
                },
            })
    payload['candidates'] = list(candidates.values())
    return payload, skipped


def _estimate_plan(snapshot):
    candidates = [row for row in snapshot['candidates'] if row['is_enabled']]
    eligibility = EquipmentEligibility([row['params'] for row in candidates])
    cases = runs = 0
    scenario_count = sum(row['is_enabled'] for row in snapshot['scenarios'])
    for spec in snapshot['specs']:
        if not spec['is_enabled']:
            continue
        applicable = [row for row in candidates if not row['spec_keys'] or spec['spec_key'] in row['spec_keys']]
        accepted, _ = eligibility.filter(applicable, spec['spec_key'], spec['class_name'])
        coords = scenario_count * sum(row['is_enabled'] for row in spec['profiles'])
        cases += coords
        runs += coords * (1 + len(accepted))
    return cases, runs


@transaction.atomic
def sync_ptr_benchmark_panel(payload, user_id, *, dry_run=False):
    queryset = SimcBenchmarkPanel.objects if dry_run else SimcBenchmarkPanel.objects.select_for_update()
    panel = queryset.filter(slug=payload['slug']).first()
    if panel is not None:
        if panel.pk == 34 and not dry_run:
            from .simc_trinket34 import guard_sync
            guard_sync(panel, payload)
        active_profiles = SimcBenchmarkProfile.objects.filter(
            panel_spec__panel=panel, panel_spec__is_enabled=True, is_enabled=True,
        )
        empty_shell = (panel.slug == TRINKET_SLUG and not panel.is_public and not panel.executions.exists()
                       and not SimcBenchmarkProfile.objects.filter(panel_spec__panel=panel).exists())
        if not empty_shell and (
            not active_profiles.filter(profile__use_ptr=True).exists()
            or active_profiles.filter(profile__use_ptr=False).exists()
        ):
            raise ValueError(f'面板 {panel.slug} 没有专属 PTR 配置，拒绝覆盖')
    if dry_run:
        snapshot = normalize_panel_payload(payload, user_id, panel=panel)
        cases, runs = _estimate_plan(snapshot)
    else:
        panel, plan = replace_panel_config(payload, user_id, panel=panel)
        cases, runs = plan['case_count'], plan['run_count']
    return {
        'slug': payload['slug'], 'panel_id': panel.pk if panel else None,
        'spec_count': len(payload['specs']), 'case_count': cases, 'run_count': runs,
        'candidate_count': len(payload['candidates']),
    }

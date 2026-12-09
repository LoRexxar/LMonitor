"""使用当前站内 PTR 资源准备 12.2 基准面板。"""

from collections import defaultdict

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from botend.constants.wow import SPEC_ROLE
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
                                        allow_live_apl_fallback=False):
    payload, skipped = _build_payload(
        user_id, specs, name='[PTR] 12.2 S3 饰品基准', slug=slug, is_public=is_public,
        dps_only=False, include_20t=True, include_wcl_talents=include_wcl_talents,
        allow_live_apl_fallback=allow_live_apl_fallback,
    )
    if any(type(level) is not int or not 1 <= level <= 1000 for level in item_levels):
        raise ValueError('饰品装等必须是 1 至 1000 的整数')
    if source == 'db':
        items = _db_trinkets()
    elif source == 'fixture':
        items = _fixture_trinkets(fixture)
    else:
        raise ValueError('未知饰品目录来源')
    candidates = {}
    for ident, name, label, levels in items:
        for level in sorted(set(item_levels or levels)):
            key = f'trinket-{ident}-{level}'
            candidates.setdefault(key, {
                'key': key, 'label': f'{(name or f"物品 {ident}")[:185]} · {level}',
                'source_label': label[:200], 'candidate_type': 'gear_swap',
                'params': {
                    'slot': 'trinket1', 'raw_value': f'id={ident},ilevel={level}', 'is_ptr': True,
                    'benchmark_profile': {'kind': 'trinket_standard_reference', 'item_level': level},
                },
            })
    payload['candidates'] = list(candidates.values())
    return payload, skipped


def _estimate_plan(snapshot):
    candidates = [
        {'key': row['key'], 'label': row['label'], 'params': row['params']}
        for row in snapshot['candidates'] if row['is_enabled']
    ]
    eligibility = EquipmentEligibility([row['params'] for row in candidates])
    cases = runs = 0
    scenario_count = sum(row['is_enabled'] for row in snapshot['scenarios'])
    for spec in snapshot['specs']:
        if not spec['is_enabled']:
            continue
        accepted, _ = eligibility.filter(candidates, spec['spec_key'], spec['class_name'])
        coords = scenario_count * sum(row['is_enabled'] for row in spec['profiles'])
        cases += coords
        runs += coords * (1 + len(accepted))
    return cases, runs


@transaction.atomic
def sync_ptr_benchmark_panel(payload, user_id, *, dry_run=False):
    queryset = SimcBenchmarkPanel.objects if dry_run else SimcBenchmarkPanel.objects.select_for_update()
    panel = queryset.filter(slug=payload['slug']).first()
    if panel is not None:
        active_profiles = SimcBenchmarkProfile.objects.filter(
            panel_spec__panel=panel, panel_spec__is_enabled=True, is_enabled=True,
        )
        if (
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

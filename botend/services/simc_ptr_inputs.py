"""以同构建证据准备可独立验收的 PTR 模拟输入。"""

from collections import Counter, defaultdict
from hashlib import sha256
from math import isfinite
from pathlib import PurePosixPath
import re
from statistics import median
import subprocess

from django.db import transaction
from django.core.exceptions import ValidationError
from django.utils import timezone

from botend.constants.hero_talents import hero_subtree_name_by_id, hero_subtree_name_zh
from botend.constants.simc_specs import SIMC_KNOWN_SPECS
from botend.constants.wow import CLASS_CN, SPEC_CN, SPEC_ROLE
from botend.models import PtrMplusSample, SimcApl, SimcProfile, SimcTalentString, WowItemSnapshot, WowTalentVersion
from botend.services.gear_builder import DUAL_WIELD_SPECS
from botend.services.simc_apl.from_skill_damage import build_apl
from botend.services.simc_hero_talents import _simc_spec_identity
from botend.services.log_talent_analysis import prepare_log_talents
from botend.services.ptr_mplus_selection import _sample_entry, get_ptr_mplus_config
from botend.services.ptr_mplus_spec_stats import _enrich_ptr_logs, _log_record
from botend.services.simc_player_config import (
    EQUIPMENT_SLOT_ALIASES, EQUIPMENT_SLOTS, SLOT_LABELS, _parse_line,
    canonical_simc_profile_key, validate_default_player_baseline,
)
from botend.services.simc_skill_actor_page import ActorDocumentParser, ActorPageError
from botend.services.simc_skill_snapshot_storage import SkillSnapshotActorStorage
from botend.services.simc_wcl_profile_recovery import serialize_wcl_actor
from botend.services.wow_item_identity import META_KEY, identity_reference, resolve_item_identity
from botend.wow.talents.build_code import TalentBuildCodeDecoder
from botend.wow.talents.metadata import TalentMetadataProvider
from botend.wow.talents.service import TalentBuildCodeService


SOURCE = SimcProfile.SOURCE_PTR_PREPARED
PREFIX = SimcTalentString.PTR_PREPARED_PREFIX
ALL_SPECS = tuple(sorted(f'{cls}_{spec}' for cls, specs in SIMC_KNOWN_SPECS.items() for spec in specs))
MIN_GEAR_SAMPLES = 3
REQUIRED_SLOTS = EQUIPMENT_SLOTS - {'shirt', 'tabard', 'off_hand'}
WEAPON_SLOTS = ('main_hand', 'off_hand')
SLOT_PAIRS = {'finger': ('finger1', 'finger2'), 'trinket': ('trinket1', 'trinket2')}
PAIRED_SLOTS = {slot for slots in SLOT_PAIRS.values() for slot in slots}
RAID_DIFFICULTY_PRIORITY = {16: 4, 15: 3, 14: 2, 17: 1}
TALENT_CODE = re.compile(r'[A-Za-z0-9+/]{26,2000}\Z')
APL_LINE = re.compile(r'\s*(?:actions|variables)(?:\.[a-zA-Z0-9_-]+)?\s*\+?=')


def read_native_profiles(source, revision, specs):
    """从冻结的 git 树读取 MID3 玩家及英雄树变体，工作区内容不参与。"""
    from botend.management.commands.import_simc_player_templates import Command as NativeImporter

    def git(*args):
        try:
            return subprocess.run(['git', '-C', str(source), *args], capture_output=True, text=True,
                                  encoding='utf-8', timeout=10, check=True).stdout
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError('无法从 SimC 源仓库读取快照对应的 MID3 修订') from error

    candidates = defaultdict(list)
    for path in git('ls-tree', '-r', '--name-only', revision, '--', 'profiles/MID3/').splitlines():
        name = PurePosixPath(path).name
        if not name.lower().startswith('mid3_') or not name.lower().endswith('.simc'):
            continue
        text = git('show', f'{revision}:{path}')
        try:
            raw = NativeImporter._extract_baseline(text)
            gear, code = NativeImporter._split_profile_and_talent(raw)
            actor = next((key for line in gear.splitlines() if
                          (key := line.partition('=')[0].strip().lower()) in SIMC_KNOWN_SPECS), '')
            spec = canonical_simc_profile_key(next((line.partition('=')[2].strip() for line in gear.splitlines()
                                                    if line.partition('=')[0].strip() == 'spec'), ''), actor)
            if spec not in specs:
                continue
            content, _ = _equipment(spec, gear)
        except ValueError:
            continue
        identity = NativeImporter._parse_filename(name, 'MID3')
        if identity and '_'.join(identity) != spec:
            continue
        candidates[spec].append({'content': content, 'talent': code, 'path': path, 'is_base': identity is not None})
    return {spec: sorted(rows, key=lambda row: (not row['is_base'], row['path'])) for spec, rows in candidates.items()}


def read_raid_observations(document, game_build):
    """区分已证构建和仅可证赛季的单体团本观察。"""
    if (not isinstance(document, dict) or document.get('branch') != 'ptr'
            or type(document.get('rows')) is not list):
        raise ValueError('团本观察清单缺少匹配的 PTR 构建或记录')
    build = document.get('game_build')
    if build != game_build and (build or document.get('season') != '12.2'):
        raise ValueError('团本观察构建不匹配，且不属于仅核实到 12.2 的来源')
    grouped = defaultdict(list)
    seen = set()
    for row in document['rows']:
        spec = row.get('spec') if isinstance(row, dict) else None
        if spec not in ALL_SPECS:
            raise ValueError('团本观察包含未知专精')
        role = SPEC_ROLE.get(_simc_spec_identity(spec))
        percentile = row.get('role_percentile')
        ranked = type(percentile) in (int, float) and 0 <= percentile <= 100
        if (row.get('single_target') is not True or row.get('role') != role
                or type(row.get('encounter_id')) is not int or row['encounter_id'] < 1
                or type(row.get('difficulty_id')) is not int or row['difficulty_id'] < 1
                or not (ranked or percentile is None and role in ('tank', 'healer'))):
            raise ValueError(f'{spec} 团本观察缺少单体、难度或同职责百分位证据')
        sample = row.get('sample_key')
        if not isinstance(sample, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', sample):
            raise ValueError(f'{spec} 缺少有效的脱敏样本键')
        key = spec, row['encounter_id'], row['difficulty_id'], sample
        if key in seen:
            raise ValueError(f'{spec} 团本观察包含重复样本')
        seen.add(key)
        grouped[spec].append({**row, 'exact_build': build == game_build})
    return grouped


def _equipment(spec, content):
    lines = []
    for line in validate_default_player_baseline(spec, content).splitlines():
        key = line.partition('=')[0].strip().lower()
        if not line.strip() or line.lstrip().startswith('#') or key in {
                'server', 'realm', 'region', 'talents', 'talent', 'omnium_talents'}:
            continue
        if key == spec.split('_', 1)[0]:
            line = f'{key}="PTR_{spec}"'
        lines.append(line.strip())
    normalized = '\n'.join(lines)
    return normalized, _equipment_slots(normalized)


def _equipment_slots(content):
    slots = {}
    for line in content.splitlines():
        key, _, values = _parse_line(line)
        slot = EQUIPMENT_SLOT_ALIASES.get(key, key)
        if slot not in REQUIRED_SLOTS and slot != 'off_hand':
            continue
        ident = values.get('id', '')
        if not re.fullmatch(r'[0-9]+', ident) or int(ident) < 1:
            raise ValueError(f'{SLOT_LABELS[slot]}缺少有效物品 ID')
        slots[slot] = (int(ident), _positive_number(values.get('ilevel'), string=True))
    missing = REQUIRED_SLOTS - slots.keys()
    if missing:
        raise ValueError('缺少必要装备槽位：' + '、'.join(SLOT_LABELS[slot] for slot in sorted(missing)))
    return slots


def _positive_number(value, *, string=False):
    if string and isinstance(value, str) and re.fullmatch(r'[0-9]+', value):
        value = int(value)
    return value if type(value) in (int, float) and isfinite(value) and value > 0 else None


def _weapon_types(build, loadouts):
    ids = {slots[slot][0] for slots in loadouts for slot in WEAPON_SLOTS if slot in slots}
    result = {}
    if not ids or not build:
        return result
    for item in WowItemSnapshot.objects.filter(item_id__in=ids).only('item_id', 'metadata'):
        try:
            entries = (item.metadata or {}).get(META_KEY) or {}
            old = entries.get(build) if isinstance(entries, dict) else None
            ref = (identity_reference(old['fact'], is_ptr=True)
                   if isinstance(old, dict) and old.get('is_ptr') is True and 'fact' in old
                   else resolve_item_identity(item, game_build=build, is_ptr=True))
        except ValidationError:
            continue
        if ref and ref['game_build'] == build and ref['item_id'] == item.item_id:
            result[item.item_id] = ref['inventory_type']
    return result


def _weapon_layout(spec, slots, types):
    main = slots['main_hand'][0]
    off = slots.get('off_hand', (None, None))[0]
    main_type, off_type = types.get(main), types.get(off)
    if main_type is not None and main_type not in {13, 15, 17, 21, 25, 26}:
        raise ValueError('同构建装备身份不允许物品用于主手')
    if off_type is not None and off_type not in {13, 14, 17, 22, 23}:
        raise ValueError('同构建装备身份不允许物品用于副手')
    if not off and main_type in {13, 21}:
        raise ValueError('已确认主手为单手武器，观察缺少副手配置')
    if off_type in {13, 22} and ':'.join(_simc_spec_identity(spec)) not in DUAL_WIELD_SPECS:
        raise ValueError('该专精无法双持此主副手武器组合')
    if off and (main_type in {15, 25, 26} or spec != 'warrior_fury' and (main_type == 17 or off_type == 17)):
        raise ValueError('同构建装备身份不允许此主副手组合')
    if main_type == 17 and off_type in {14, 23}:
        raise ValueError('双手武器不能与盾牌或副手物品同用')
    return {'main_hand': main, 'off_hand': off, 'main_inventory_type': main_type, 'off_inventory_type': off_type}


def _slot_components(slots):
    pieces = [(slot, item_id) for slot, (item_id, _) in slots.items()
              if slot not in PAIRED_SLOTS and slot not in WEAPON_SLOTS]
    for family, pair in SLOT_PAIRS.items():
        for item_id, count in Counter(slots[slot][0] for slot in pair).items():
            pieces.extend((f'{family}:{occurrence}', item_id) for occurrence in range(count))
    weapons = tuple(slots.get(slot, (0, None))[0] for slot in WEAPON_SLOTS)
    return tuple(sorted(pieces)) + (('weapons', weapons),)


def _normalize_observations(spec, samples, source, build, rejected):
    normalized = []
    for row in samples:
        if not isinstance(row.get('equipment'), str):
            continue
        try:
            # 赛季日志的装等可帮助比较原观察，导出的输入仍由目标 DBC 决定装等。
            input_text, slots = _equipment(spec, row['equipment'])
            if not row['exact_build']:
                input_text = re.sub(r',[ \t]*ilevel[ \t]*=[^,\n]*', '', input_text, flags=re.I)
        except ValueError as error:
            rejected[str(error)] += 1
            continue
        normalized.append((row, input_text, slots))
    types = _weapon_types(build, (slots for _, _, slots in normalized))
    cohorts = defaultdict(list)
    for row, content, slots in normalized:
        try:
            layout = _weapon_layout(spec, slots, types)
        except ValueError as error:
            rejected[str(error)] += 1
            continue
        observed = [level for _, level in slots.values()]
        cohort = (row.get('encounter_id'), row.get('difficulty_id')) if source == 'raid_single_target' else (None, None)
        cohorts[cohort].append({
            'content': content, 'components': _slot_components(slots), 'exact_build': row['exact_build'],
            'sample_key': row.get('sample_key'),
            'percentile': row.get('role_percentile'), 'reported_item_level': _positive_number(row.get('item_level')),
            'equipped_slot_mean': sum(observed) / len(observed) if all(observed) else None,
            'keystone_level': _positive_number(row.get('keystone_level')), 'weapon_layout': layout,
        })
    return cohorts


def _observed_profiles(spec, samples, source, build, rejected):
    cohorts = _normalize_observations(spec, samples, source, build, rejected)
    total = sum(map(len, cohorts.values()))
    for (encounter_id, difficulty_id), rows in sorted(cohorts.items(), key=lambda pair: (
            -len(pair[1]), -RAID_DIFFICULTY_PRIORITY.get(pair[0][1], 0), pair[0][0] or 0)):
        whole = Counter(row['components'] for row in rows)
        exact = Counter(row['components'] for row in rows if row['exact_build'])
        slots = Counter(component for row in rows for component in row['components'])
        use_rank = all(row['percentile'] is not None for row in rows)
        percentiles = defaultdict(list)
        if use_rank:
            for row in rows:
                percentiles[row['components']].append(row['percentile'])
        for row in rows:
            signature = row['components']
            row['set_percentile'] = median(percentiles[signature]) if use_rank else None
            row['set_support'] = whole[signature]
            row['slot_support'] = sum(slots[component] for component in signature)
        # 在证据完全相同的情况下沿用输入顺序，从未以角色名、装备串或消耗品决定优势。
        def order(row):
            return tuple(-(row[key] or 0) for key in ('set_percentile', 'set_support', 'slot_support',
                         'reported_item_level', 'equipped_slot_mean', 'keystone_level', 'percentile'))

        ranked = sorted(rows, key=order)
        tied = Counter(order(row) for row in ranked)
        for row in ranked:
            ensemble = row['components']
            yield {
                'content': row['content'], 'source': source, 'samples': row['set_support'],
                'exact_build_samples': exact[ensemble],
                'comparable_samples': len(rows), 'total_observed_loadouts': total, 'low_sample': len(rows) < MIN_GEAR_SAMPLES,
                'median_role_percentile': row['set_percentile'], 'selected_observation_exact_build': row['exact_build'],
                'comparison': {'sample_key': row['sample_key'], 'encounter_id': encounter_id, 'difficulty_id': difficulty_id,
                               'slot_consensus': row['slot_support'], 'reported_item_level': row['reported_item_level'],
                               'equipped_slot_mean': row['equipped_slot_mean'], 'keystone_level': row['keystone_level'],
                               'tied_observations': tied[order(row)], 'weapon_layout': row['weapon_layout']},
                'decision': ('同首领同难度的同职责百分位，其次整套支持度、槽位共识、实测装等及层数'
                             if use_rank else '同职责整套支持度、槽位共识、实测装等及层数，缺表现百分位'),
            }


def _profile_choices(spec, build, raid, native, native_git, mplus, rejected):
    raid_choices = tuple(_observed_profiles(spec, raid, 'raid_single_target', build, rejected))
    mplus_choices = tuple(_observed_profiles(spec, mplus, 'mplus_support', build, rejected))
    yield from (choice for choice in raid_choices if not choice['low_sample'])
    native_choices = []
    if native:
        native_choices.append({'content': native.player_equipment})
    native_choices.extend({'content': row['content'], 'source_path': row['path']} for row in native_git)
    seen = set()
    for choice in native_choices:
        try:
            content, slots = _equipment(spec, choice['content'])
            layout = _weapon_layout(spec, slots, _weapon_types(build, (slots,)))
        except ValueError as error:
            rejected[str(error)] += 1
            continue
        if content in seen:
            continue
        seen.add(content)
        yield {**choice, 'content': content, 'source': 'simc_ptr_mid3', 'samples': 0,
               'comparison': {'weapon_layout': layout},
               'decision': '同修订原生配装，缺少足够可用的单体观察，无法据日志比较优劣'}
    yield from (choice for choice in mplus_choices if not choice['low_sample'])
    yield from (choice for choice in (*raid_choices, *mplus_choices) if choice['low_sample'])


def _mplus_rows(config, cls, spec, provider):
    """取同职责的完成日志，以层数和时间筛选，不用输出量替代治疗或生存。"""
    role = SPEC_ROLE[cls, spec]
    cap = min(20, config.sample_cap_per_spec)
    rows = PtrMplusSample.objects.filter(
        class_name=cls, spec_name=spec, role=role, has_combatant_info=True,
        fight__zone_id=config.zone_id, fight__is_timed=True, fight__fetch_status='fetched',
        fight__keystone_level__gte=config.min_keystone_level,
    )
    if config.cutoff_at:
        rows = rows.filter(fight__fight_started_at__gte=config.cutoff_at)
    records = []
    seen = set()
    for sample in rows.select_related('fight').order_by('-fight__keystone_level', '-fight__fight_started_at', 'pk')[:cap * 3]:
        identity = (sample.character_name.casefold(), sample.realm.casefold(), sample.region.casefold())
        if not identity[0] or identity in seen:
            continue
        seen.add(identity)
        records.append(_log_record(_sample_entry(sample), config))
        if len(records) >= cap:
            break
    enriched = _enrich_ptr_logs(records, cls, spec) if records else ()
    matched = [row for row, source in zip(enriched, records) if row.get('wcl_actor_id') == source['wcl_actor_id']]
    if provider and matched:
        matched = prepare_log_talents(matched, cls, spec, provider=provider, encode_builds=True)
    result = []
    for row in matched:
        sample_key = f'{row["report_code"]}:{row["fight_id"]}:{row["wcl_actor_id"]}'
        item = {'exact_build': False, 'role_percentile': None, 'talent': row.get('talent_build_code'),
                'item_level': row.get('item_level'), 'keystone_level': row.get('keystone_level'),
                'sample_key': sha256(sample_key.encode()).hexdigest()}
        if row.get('gear_json') and row.get('race'):
            try:
                item['equipment'] = serialize_wcl_actor(row, cls, spec)
            except ValueError:
                pass
        result.append(item)
    return result


def _hero_details(talent_version, class_name, spec_name, code):
    if not TalentBuildCodeDecoder.matches_spec(code, class_name, spec_name):
        return None
    model = TalentBuildCodeService.build_api_view(
        talent_build_code=code, class_name=class_name, spec_name=spec_name,
        talent_version=talent_version, usage='simulator',
    )
    if model.get('talent_parse_status') != 'success':
        return None
    trees = (model.get('talent_render_model') or {}).get('trees') or []
    chosen = {node['db2_subtree_id'] for tree in trees if tree.get('tree_type') == 'hero'
              for node in tree.get('nodes') or [] if node.get('db2_subtree_id')
              and node.get('tree_type') == 'hero' and (node.get('selected') or node.get('points'))}
    return next(iter(chosen)) if len(chosen) == 1 else None


def _talent_choices(spec, talent_version, raid, native, mplus, hero_ids):
    choices = defaultdict(list)
    if not talent_version:
        return choices
    seen = set()
    for source, samples in (('raid_single_target', raid), ('simc_ptr_mid3', native),
                            ('mplus_support', mplus)):
        counts = Counter(row['talent'] for row in samples
                         if isinstance(row.get('talent'), str) and TALENT_CODE.fullmatch(row['talent']))
        for code in sorted(counts, key=lambda value: (-counts[value], value)):
            if code in seen:
                continue
            seen.add(code)
            hero = _hero_details(talent_version, *_simc_spec_identity(spec), code)
            if hero in hero_ids:
                evidence = next(row for row in samples if row.get('talent') == code)
                choices[hero].append({'code': code, 'samples': counts[code] if source != 'simc_ptr_mid3' else 0,
                                      'source': source, 'low_sample': source != 'simc_ptr_mid3' and counts[code] < 3,
                                      **({'source_path': evidence['path']} if evidence.get('path') else {})})
    return choices


def _select(choices, validate, *, missing):
    failure = ''
    seen = set()
    for choice in choices:
        value = choice.get('content') or choice.get('code')
        if value in seen:
            continue
        seen.add(value)
        if validate is None:
            return {**choice, 'validation': 'pending'}
        try:
            validate(choice)
        except ValueError as error:
            failure = str(error)
        else:
            return {**choice, 'validation': 'passed'}
    return {'validation': 'failed' if failure else 'missing', 'reason': failure or missing}


def _apl_content(snapshot, row, template, spec):
    if not row:
        raise ValueError('目标 PTR 快照没有该专精')
    if not template:
        raise ValueError('缺少同修订的 PTR 原生 APL')
    metadata = row['actor_payload'] or {}
    guards = {int(entry): guard for entry, guard in (metadata.get('apl_talent_guards') or {}).items()}
    parser = ActorDocumentParser(SkillSnapshotActorStorage.iterate_json_document(row, 'actor_payload'))
    content = build_apl(template.content, parser.actions(), metadata.get('hero_talent_trees') or [],
                        spec, talent_guards=guards, check_trait_names=not guards)
    if any(not APL_LINE.match(line) for line in content.splitlines() if line.strip() and not line.lstrip().startswith('#')):
        raise ValueError('生成内容含有 APL 以外的指令')
    return f'# PTR {snapshot.game_build} · 技能归一化快照 {snapshot.pk} · {spec}\n{content}'


def _verify_apl(content, profile, talents, validate):
    result = {'content': content, 'validation': 'pending'}
    if validate is None:
        return result
    if profile['validation'] != 'passed':
        return {**result, 'reason': '缺少已校验装备，无法验证循环'}

    checks = []
    for talent in talents:
        check = {'hero_id': talent['hero_id'], 'hero_name': talent['hero_name'], 'verified_targets': []}
        checks.append(check)
        if talent['validation'] != 'passed':
            check['reason'] = talent.get('reason') or '缺少已校验天赋串'
            continue
        for targets in (1, 5):
            try:
                validate(profile['content'], talent['code'], apl=content, targets=targets)
            except ValueError as error:
                check['failed_targets'] = targets
                check['reason'] = str(error)
            else:
                check['verified_targets'].append(targets)
        if check['verified_targets'] == [1, 5]:
            check['talent_hash'] = sha256(talent['code'].encode()).hexdigest()

    verified = [check for check in checks if check.get('talent_hash')]
    result['hero_checks'] = checks
    if verified:
        result.update(validation='passed', coverage='full' if len(verified) == len(talents) == 2 else 'partial',
                      verified_hero_ids=[check['hero_id'] for check in verified])
    elif any('failed_targets' in check for check in checks):
        result.update(validation='failed', reason='没有英雄树同时通过 1 目标和 5 目标小测')
    else:
        result['reason'] = '没有已校验天赋串，无法验证循环'
    return result


def prepare_ptr_inputs(snapshot, *, raid=None, native_source=None, include_mplus=False, specs=(), validate=None):
    revision = snapshot.simc_revision
    native = SimcProfile.objects.filter(
        user_id__isnull=True, source=SimcProfile.SOURCE_SIMC_UPSTREAM, use_ptr=True,
        is_active=True, profile_set='MID3', sync_version=revision,
    ).in_bulk(field_name='system_key')
    native_talents = dict(SimcTalentString.objects.filter(
        system_key__in=native.keys(), owner_user_id__isnull=True, is_system=True, is_active=True,
    ).values_list('system_key', 'talent'))
    templates = {row.spec: row for row in SimcApl.objects.filter(
        owner_user_id__isnull=True, is_system=True, is_active=True,
        source=SimcApl.SOURCE_SIMC_UPSTREAM_PTR, sync_version=revision,
    )}
    versions = list(WowTalentVersion.objects.filter(branch='ptr', current_build=snapshot.game_build,
                                                   is_active=True).order_by('-is_default_simulator', 'pk')[:2])
    talent_version = versions[0] if versions and (len(versions) == 1 or versions[0].is_default_simulator
                                                  and not versions[1].is_default_simulator) else None
    provider = TalentMetadataProvider(talent_version=talent_version, version_key='ptr', usage='simulator') if talent_version else None
    mplus_config = get_ptr_mplus_config(persist=False) if include_mplus else None
    if mplus_config and not re.search(r'\b12\.2\b', mplus_config.season_name):
        raise ValueError('现有 PTR 大秘境池未确认为 12.2 赛季')
    native_git = read_native_profiles(native_source, revision, specs or ALL_SPECS) if native_source else {}
    report = {'game_build': snapshot.game_build, 'simc_revision': revision, 'snapshot_id': snapshot.pk,
              'snapshot_schema': snapshot.schema_revision, 'talent_version': talent_version.key if talent_version else None,
              'specializations': []}
    for spec in specs or ALL_SPECS:
        cls, name = _simc_spec_identity(spec)
        class_key, spec_key = spec.split('_', 1)
        key = f'simc_upstream:ptr:{spec}'
        samples = (raid or {}).get(spec, ())
        mplus = _mplus_rows(mplus_config, cls, name, provider) if mplus_config else ()
        actor = snapshot.actor_rows.filter(class_name=class_key, specialization=spec_key).values(
            'id', 'class_name', 'specialization', 'actor_payload', 'payload_storage',
        ).first()
        metadata = (actor['actor_payload'] or {}) if actor else {}
        hero_ids = {tree['id'] for tree in (metadata.get('hero_talent_trees') or ())
                    if isinstance(tree, dict) and type(tree.get('id')) is int and tree['id'] > 0}
        if provider:
            hero_ids.update(node['db2_subtree_id'] for node in provider.get_full_tree_nodes(cls, name)
                            if node.get('tree_type') == 'hero' and node.get('db2_subtree_id'))
        native_rows = native_git.get(spec, [])
        rejected = Counter()
        profile = _select(_profile_choices(spec, snapshot.game_build, samples, native.get(key), native_rows, mplus, rejected),
                          (lambda choice: validate(choice['content'])) if validate else None,
                          missing='无同修订 MID3 完整装备，也没有可用的团本或大秘境套装观察')
        if rejected:
            profile['rejected_loadouts'] = dict(rejected)
        choices = _talent_choices(spec, talent_version, samples, [{'talent': native_talents.get(key)}, *native_rows],
                                  mplus, hero_ids)
        talents = []
        for hero in sorted(hero_ids):
            label = hero_subtree_name_zh(hero_subtree_name_by_id(hero)) or str(hero)
            if not talent_version:
                pick = {'validation': 'missing', 'reason': '缺少唯一可用于解码的同构建 PTR 天赋目录'}
            else:
                pick = _select(choices[hero], (lambda choice: validate(profile['content'], choice['code']))
                               if validate and profile.get('content') else None,
                               missing='这棵英雄树暂无可由同构建目录解码的真实天赋串')
            talents.append({'hero_id': hero, 'hero_name': label, **pick})

        try:
            content = _apl_content(snapshot, actor, templates.get(spec), spec)
            apl = _verify_apl(content, profile, talents, validate)
        except (ValueError, TypeError, KeyError, ActorPageError) as error:
            apl = {'validation': 'failed', 'reason': str(error)}
        report['specializations'].append({
            'spec': spec, 'label': f'{CLASS_CN.get(cls, cls)} · {SPEC_CN.get(name, name)}',
            'role': SPEC_ROLE.get((cls, name)), 'raid_samples': len(samples), 'mplus_samples': len(mplus),
            'profile': profile, 'hero_talents': talents, 'apl': apl,
            'hero_catalog_reason': '' if len(hero_ids) == 2 else f'已确认 {len(hero_ids)} 棵英雄树，需核对同构建目录',
        })
    return report


def _write(model, lookup, identity, values):
    row, created = model.objects.select_for_update().get_or_create(**lookup, defaults={**identity, **values})
    if any(getattr(row, field) != value for field, value in identity.items()):
        raise ValueError(f'{model.__name__} 的 PTR 资源键被其他资源占用')
    changes = {field: value for field, value in values.items() if getattr(row, field) != value}
    if not created and changes:
        for field, value in changes.items():
            setattr(row, field, value)
        row.save()
    return row, created or bool(changes)


@transaction.atomic
def publish_ptr_inputs(report):
    revision, build = report['simc_revision'], report['game_build']
    for entry in report['specializations']:
        spec = entry['spec']
        class_name = spec.split('_', 1)[0]
        title = f'[PTR 12.2 单体] {spec}'
        profile, apl = entry['profile'], entry['apl']
        if profile['validation'] == 'passed':
            evidence = {'raid_single_target': '团本观察', 'simc_ptr_mid3': 'MID3 基线',
                        'mplus_support': '大秘境观察'}[profile['source']]
            confidence = '，低样本' if profile.get('low_sample') else ''
            _write(SimcProfile, {'system_key': PREFIX + spec}, {'source': SOURCE, 'user_id': None, 'use_ptr': True}, {
                'name': f'{title} 配装（{evidence}{confidence}）', 'class_name': class_name, 'spec': spec, 'version': '12.2',
                'profile_set': 'PTR_RAID', 'player_equipment': profile['content'], 'sync_version': revision,
                'player_config_mode': 'manual_equipment', 'is_active': True,
            })
        saved_apl = None
        if apl['validation'] == 'passed':
            lookup = {'active_unique_key': f'system:global:{SOURCE}:{spec}'}
            content = apl['content']
            digest = sha256(content.encode()).hexdigest()
            partial = apl['coverage'] == 'partial'
            scope = {'code': SimcApl.PTR_HERO_COVERAGE, 'severity': 'info', 'source': 'ptr_preparation',
                     'message': '记录已通过 1 目标和 5 目标验证的英雄树及天赋串',
                     'coverage': apl['coverage'], 'verified_hero_ids': apl['verified_hero_ids'],
                     'verified_talent_hashes': [check['talent_hash'] for check in apl['hero_checks'] if check.get('talent_hash')]}
            verified_names = '、'.join(check['hero_name'] for check in apl['hero_checks'] if check.get('talent_hash'))
            label = f'（已验 {verified_names}）' if partial else ''
            saved_apl, updated = _write(SimcApl, lookup, {'source': SOURCE, 'owner_user_id': None, 'is_system': True}, {
                'name': title + ' 归一化 APL' + label, 'class_name': class_name, 'spec': spec, 'content': content,
                'is_active': True, 'is_selectable': True, 'sync_version': revision,
                'validated_content_hash': digest, 'validation_revision': revision, 'validation_game_build': build,
                'validation_status': SimcApl.VALIDATION_VALID, 'validation_diagnostics': [scope], 'validation_stale_reason': '',
            })
            if updated or not saved_apl.validated_at:
                SimcApl.objects.filter(pk=saved_apl.pk).update(validated_at=timezone.now())
        else:
            saved_apl = SimcApl.objects.filter(spec=spec, source=SOURCE, is_system=True, owner_user_id__isnull=True,
                                               sync_version=revision, is_active=True, is_selectable=True).first()
        for talent in entry['hero_talents']:
            if talent['validation'] != 'passed':
                continue
            lookup = {'system_key': f'{PREFIX}{revision}:{spec}:{talent["hero_id"]}'}
            _write(SimcTalentString, lookup, {'owner_user_id': None, 'is_system': True}, {
                'name': f'{title} {talent["hero_name"]}', 'spec': spec, 'talent': talent['code'],
                'hero_talent_names': [talent['hero_name']], 'is_active': True, 'is_selectable': True,
                'default_apl_id': saved_apl.pk if saved_apl and saved_apl.ptr_prepared_allows_talent(talent['code']) else None,
            })
            SimcTalentString.objects.filter(
                system_key__startswith=PREFIX, system_key__endswith=f':{spec}:{talent["hero_id"]}',
                owner_user_id__isnull=True, is_system=True, is_active=True,
            ).exclude(**lookup).update(is_active=False, is_selectable=False)

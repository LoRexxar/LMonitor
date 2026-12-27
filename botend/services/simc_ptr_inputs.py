"""以同构建证据准备可独立验收的 PTR 模拟输入。"""

from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import isfinite
from pathlib import PurePosixPath
import re
from statistics import median
import subprocess
import tarfile

from django.db import transaction
from django.core.exceptions import ValidationError
from django.utils import timezone

from botend.constants.hero_talents import hero_subtree_name_by_id, hero_subtree_name_zh, spec_hero_subtree_ids
from botend.constants.simc_specs import SIMC_KNOWN_SPECS
from botend.constants.wow import CLASS_CN, SPEC_CN, SPEC_ROLE
from botend.models import PtrMplusSample, SimcApl, SimcProfile, SimcTalentString, WowItemSnapshot, WowTalentVersion
from botend.services.simc_resource_names import spec_title
from botend.services.gear_builder import DUAL_WIELD_SPECS
from botend.services.simc_apl.from_skill_damage import build_apl
from botend.services.simc_hero_talents import _simc_spec_identity
from botend.services.log_talent_analysis import prepare_log_talents
from botend.services.ptr_mplus_selection import get_ptr_mplus_config, select_spec_samples
from botend.services.ptr_mplus_spec_stats import _enrich_ptr_logs, _log_record
from botend.services.simc_player_config import (
    EQUIPMENT_SLOT_ALIASES, EQUIPMENT_SLOTS, SLOT_LABELS, _parse_line,
    canonical_simc_profile_key, validate_default_player_baseline,
)
from botend.services.simc_ptr_native import (
    check_observed_parents, derive_hero_entries, incompatible_choice_node, missing_buff_token, missing_talent_token,
    observed_selection, resolve_absent_buff_conditions, resolve_absent_talent_conditions, resolve_inactive_hero_buff, selection_matches,
)
from botend.services.simc_skill_actor_page import ActorDocumentParser, ActorPageError
from botend.services.simc_skill_snapshot_storage import SkillSnapshotActorStorage
from botend.services.simc_wcl_profile_recovery import _gear_by_slot, observed_wcl_race_token, serialize_wcl_actor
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
        if not line.strip() or line.lstrip().startswith('#') or key.startswith('gear_') or key in {
                'server', 'realm', 'region', 'ptr', 'talents', 'talent', 'omnium_talents'}:
            continue
        if key == spec.split('_', 1)[0]:
            line = f'{key}="PTR_{spec}"'
        lines.append(line.strip())
    normalized = '\n'.join(lines)
    return normalized, _equipment_slots(normalized)


def normalize_equipment_ilevel(content, ilevel=380):
    """只覆盖战斗装备的装等选项，保留输入的换行、注释与其他选项。"""
    if type(ilevel) is not int or ilevel <= 0:
        raise ValueError('统一装等必须为正整数')
    output = []
    for line in content.splitlines(keepends=True):
        key, sep, _ = line.partition('=')
        key = key.strip().lower()
        if sep and EQUIPMENT_SLOT_ALIASES.get(key, key) in REQUIRED_SLOTS | {'off_hand'}:
            item = line.partition('#')[0].rstrip()
            updated, count = re.subn(r'(?i)(,\s*ilevel\s*=\s*)[^,\s]*', rf'\g<1>{ilevel}', item)
            line = updated + ('' if count else f',ilevel={ilevel}') + line[len(item):]
        output.append(line)
    return ''.join(output)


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


def read_frozen_observations(document, snapshot):
    """只导入脱敏观察；冻结文件中的 APL 和未取证回退不参与发布。"""
    identity = {'id': snapshot.pk, 'build': snapshot.game_build, 'revision': snapshot.simc_revision,
                'schema': snapshot.schema_revision}
    if (document.get('scope') != 'offline_diagnostic_only' or document.get('normalization_snapshot') != identity
            or not re.fullmatch(r'12\.2\.\d+\.\d+', document.get('talent_projection') or '')):
        raise ValueError('冻结观察来源与目标 PTR 快照身份不一致')
    groups = {}
    for spec, record in document['specs'].items():
        if spec not in ALL_SPECS or record['role'] != SPEC_ROLE[_simc_spec_identity(spec)]:
            raise ValueError('冻结观察包含不符的专精或职责')
        gear = record.get('gear_candidate') or {}
        rows = []
        if gear:
            content, slots = _equipment(spec, gear['gear_actor'])
            observed = {slot: (item['id'], item['itemLevel']) for slot, item in gear['gear'].items()
                        if slot in REQUIRED_SLOTS or slot == 'off_hand'}
            if observed != slots or not all(level for _, level in observed.values()):
                raise ValueError(f'{spec} 冻结逐槽装备身份或装等不一致')
            rows.append({'equipment': content, 'exact_build': gear.get('log_client_build') == snapshot.game_build,
                         'frozen_slots': observed, 'observed_set_pieces': gear.get('S3_set_pieces') or [],
                         'set_catalog_build': (record.get('S3_set') or {}).get('catalog_build'),
                         'observed_date': gear.get('date'), 'keystone_level': gear.get('level'),
                         'sample_key': f'frozen-rank-{gear["rank"]}', 'observation_origin': 'frozen_mplus',
                         'race_origin': 'frozen_serializer_unverified'})
        for candidate in record.get('log_talent_candidates') or ():
            if (candidate.get('talent_metadata_build') != document['talent_projection']
                    or candidate.get('source') != 'retained_ptr_mplus_projection'
                    or not TALENT_CODE.fullmatch(candidate.get('code') or '')
                    or not TalentBuildCodeDecoder.matches_spec(candidate['code'], *_simc_spec_identity(spec))
                    or not _positive_number(candidate.get('count'))):
                raise ValueError(f'{spec} 冻结天赋缺少一致的观察来源')
            rows.append({'talent': candidate['code'], 'talent_count': candidate['count'],
                         'hero_sample_total': candidate.get('group_total'), 'observed_hero_id': candidate['hero_id'],
                         'observation_origin': 'frozen_mplus'})
        groups[spec] = {'rows': rows, 'heroes': {tree['id']: tree['zh'] or tree['en']
                                                 for tree in record['hero_trees'].values()}}
    return groups


def read_native_replay_bundle(path, snapshot_id):
    try:
        with tarfile.open(path, 'r:gz') as archive:
            manifest = json.load(archive.extractfile('SHA256.json'))

            def read(name):
                raw = archive.extractfile(name).read()
                if sha256(raw).hexdigest() != manifest[name]:
                    raise ValueError(f'原生回放成员哈希不符：{name}')
                return json.loads(raw)

            apl = read('normalization-apls.json')
            samples = read('mplus-replay.json')
            baseline = read('native-proof.json')
    except tarfile.TarError as error:
        raise ValueError('原生回放留档无法读取') from error
    if apl['display'] != snapshot_id:
        raise ValueError('回放包对应的快照 ID 不一致')
    snapshot = next((row for row in apl['snapshots'] if row['id'] == snapshot_id and row['status'] == 'succeeded'), None)
    if not snapshot or not re.fullmatch(r'12\.2\.\d+\.\d+', snapshot['game_build']):
        raise ValueError('回放包缺少目标 PTR 快照身份')
    return snapshot, apl, samples, baseline


def replay_native_apls(specs, apl, samples, baseline, inspector):
    receipts = {(row['spec'], row['hero'], row['mode']): row for row in baseline['results']}
    results = []
    groups = defaultdict(list)
    for row in samples['inputs']:
        spec, hero, code = row['spec'], row['hero'], row['talents']
        if specs and spec not in specs:
            continue
        if spec not in ALL_SPECS or not TalentBuildCodeDecoder.matches_spec(code, *_simc_spec_identity(spec)):
            raise ValueError('回放样本的专精和天赋串不符')
        gear, wanted = _equipment(spec, row['profile'])
        items = {EQUIPMENT_SLOT_ALIASES.get(slot, slot): (item['id'], item['itemLevel'])
                 for slot, item in row['items'].items()}
        if wanted != items:
            raise ValueError(f'{spec} 回放观察的逐槽物品或装等不符')
        for mode, bucket in (('actor_noop', None), ('default_apl', 'defaults'), ('derived_apl', 'derived')):
            previous = receipts.get((spec, hero, mode))
            if not previous:
                continue
            actions = apl[bucket][spec]['actions'] if bucket else ['actions=/wait,sec=1']
            if any(not APL_LINE.match(line) or '\n' in line or '\r' in line for line in actions):
                raise ValueError(f'{spec} 回放包含不支持的 APL 指令')
            content = '\n'.join(actions)
            changes = {}
            result = {'spec': spec, 'hero_id': hero, 'mode': mode, 'before': previous['status'],
                      'unavailable_talent_conditions': changes}
            results.append(result)
            groups[spec, mode, content].append((gear, code, wanted, result))

    for (spec, mode, content), cases in groups.items():
        while True:
            for gear, code, wanted, result in cases:
                _replay_native_case(inspector, spec, gear, code, content, wanted, result)
            if (spec != 'monk_windwalker' or {case[3]['hero_id'] for case in cases} != {64, 65}
                    or any(case[3]['status'] != 'init_rejected' for case in cases)):
                break
            content, changes = resolve_absent_buff_conditions(
                spec, content, (case[3]['reason'] for case in cases),
                revision=inspector.revision, build=inspector.build,
            )
            if not changes:
                break
            for _, _, _, result in cases:
                result.pop('reason')
                result.setdefault('unavailable_buff_conditions', {}).update(changes)
    return results


def _replay_native_case(inspector, spec, gear, code, content, wanted, result):
    changes = result['unavailable_talent_conditions']
    while True:
        try:
            actual = inspector.replay_initialization(gear, code, content)
        except ValueError as error:
            content, substitutions = resolve_absent_talent_conditions(
                spec, content, inspector.catalog, missing_talent_token(str(error)),
            )
            if substitutions:
                changes.update(substitutions)
                continue
            buff = missing_buff_token(str(error))
            if buff and spec == 'monk_brewmaster':
                try:
                    actual_hero = inspector.inspect_activated_hero(spec, gear, code)
                except ValueError as activation_error:
                    result['hero_activation_reason'] = str(activation_error)
                else:
                    content, scoped = resolve_inactive_hero_buff(spec, content, inspector.catalog, buff, [actual_hero])
                    if scoped:
                        result['inactive_hero_buff_conditions'] = scoped
                        continue
            result.update(status='init_rejected', reason=str(error))
            if node := incompatible_choice_node(str(error)):
                result['incompatible_choice_node'] = node
            break
        if actual['slots'] != {slot: {'id': item, 'ilevel': level} for slot, (item, level) in wanted.items()}:
            result.update(status='init_rejected', reason='原生保存的物品或装等不符')
        elif not actual['talent_text_equal']:
            result.update(status='init_rejected', reason='原生保存的导入文本不符')
        else:
            result.update(status='init_pass', native_readback=actual)
        break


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
    seen = set()
    for row in samples:
        if not isinstance(row.get('equipment'), str):
            continue
        sample_key = row.get('sample_key')
        if sample_key and sample_key in seen:
            continue
        try:
            observed_content, slots = _equipment(spec, row['equipment'])
            input_text = observed_content
            if not row['exact_build']:
                input_text = re.sub(r',[ \t]*ilevel[ \t]*=[^,\n]*', '', input_text, flags=re.I)
        except ValueError as error:
            rejected[str(error)] += 1
            continue
        if sample_key:
            seen.add(sample_key)
        normalized.append((row, input_text, slots, observed_content))
    types = _weapon_types(build, (slots for _, _, slots, _ in normalized))
    cohorts = defaultdict(list)
    for row, content, slots, observed_content in normalized:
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
            'percentile': row.get('role_percentile'), 'observed_slots': slots,
            'equipped_slot_mean': sum(observed) / len(observed) if all(observed) else None,
            'keystone_level': _positive_number(row.get('keystone_level')), 'weapon_layout': layout,
            'observed_content': observed_content,
            'allow_observed_ilevel': bool(row.get('frozen_slots') or row.get('observation_origin') == 'live_mplus') and all(observed),
            'observed_set_pieces': row.get('observed_set_pieces'),
            'set_catalog_build': row.get('set_catalog_build'), 'observed_date': row.get('observed_date'),
            'observation_origin': row.get('observation_origin') or source,
            'race_origin': row.get('race_origin'),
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
                         'equipped_slot_mean', 'keystone_level', 'percentile'))

        ranked = sorted(rows, key=order)
        tied = Counter(order(row) for row in ranked)
        for row in ranked:
            ensemble = row['components']
            yield {
                'content': row['content'], 'source': source, 'samples': row['set_support'],
                'exact_build_samples': exact[ensemble],
                'comparable_samples': len(rows), 'total_observed_loadouts': total, 'low_sample': len(rows) < MIN_GEAR_SAMPLES,
                'median_role_percentile': row['set_percentile'], 'selected_observation_exact_build': row['exact_build'],
                **{key: row[key] for key in ('observed_content', 'observed_slots', 'allow_observed_ilevel',
                                            'observed_set_pieces', 'set_catalog_build', 'observed_date',
                                            'observation_origin', 'race_origin')},
                'comparison': {'sample_key': row['sample_key'], 'encounter_id': encounter_id, 'difficulty_id': difficulty_id,
                               'slot_consensus': row['slot_support'],
                               'equipped_slot_mean': row['equipped_slot_mean'], 'keystone_level': row['keystone_level'],
                               'tied_observations': tied[order(row)], 'weapon_layout': row['weapon_layout']},
                'decision': ('同首领同难度的同职责百分位，其次整套支持度、槽位共识、实测装等及层数'
                             if use_rank else '同职责整套支持度、槽位共识、实测装等及层数，缺表现百分位'),
            }


def _profile_choices(spec, build, raid, native, native_git, mplus, rejected, *, frozen_mplus=()):
    raid_choices = tuple(_observed_profiles(spec, raid, 'raid_single_target', build, rejected))
    mplus_choices = tuple(_observed_profiles(spec, mplus, 'mplus_support', build, rejected))
    yield from (choice for choice in raid_choices if not choice['low_sample'])
    yield from (choice for choice in mplus_choices if not choice['low_sample'])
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
    yield from (choice for choice in (*raid_choices, *mplus_choices) if choice['low_sample'])
    yield from _observed_profiles(spec, ({**row, 'observation_origin': 'frozen_mplus'} for row in frozen_mplus),
                                  'mplus_support', build, rejected)


def _mplus_rows(config, cls, spec, provider, *, as_of, baseline=''):
    """取同职责的完成日志，以层数和时间筛选，不用输出量替代治疗或生存。"""
    role = SPEC_ROLE[cls, spec]
    cap = min(20, config.sample_cap_per_spec)
    rows = PtrMplusSample.objects.filter(
        class_name=cls, spec_name=spec, role=role,
        fight__zone_id=config.zone_id, fight__is_timed=True, fight__fetch_status='fetched',
        fight__keystone_level__gte=config.min_keystone_level,
    )
    if config.cutoff_at:
        rows = rows.filter(fight__fight_started_at__gte=config.cutoff_at)
    if config.min_item_level is not None:
        rows = rows.filter(item_level__gte=config.min_item_level)
    selected = select_spec_samples(rows.select_related('fight').iterator(), as_of=as_of, sample_cap=cap,
                                   min_keystone_level=config.min_keystone_level,
                                   min_item_level=config.min_item_level, decay_factor=config.decay_factor,
                                   decay_cap_days=config.decay_cap_days, cutoff_at=config.cutoff_at,
                                   rank_by_damage=role == 'dps')
    records = [_log_record(row, config) for row in selected.get((cls, spec), ())]
    enriched = _enrich_ptr_logs(records, cls, spec) if records else ()
    matched = [row for row, source in zip(enriched, records)
               if all(row.get(key) == source[key] for key in ('report_code', 'fight_id', 'wcl_actor_id'))
               and (_gear_by_slot(row.get('gear_json') or ()) or row.get('talents_json') or row.get('talent_build_code'))]
    if provider and matched:
        matched = prepare_log_talents(matched, cls, spec, provider=provider, encode_builds=True)
    result = []
    baseline_race = next((value for line in baseline.splitlines() for key, value, _ in [_parse_line(line)]
                          if key == 'race' and observed_wcl_race_token(value)), '')
    for row in matched:
        code = row.get('talent_build_code')
        has_code = isinstance(code, str) and TalentBuildCodeDecoder.matches_spec(code, cls, spec)
        has_talent = has_code or (row.get('_log_talent_status') == 'ok' and bool(row.get('talents_json')))
        has_gear = bool(_gear_by_slot(row.get('gear_json') or ()))
        if not (has_talent or has_gear):
            continue
        sample_key = f'{row["report_code"]}:{row["fight_id"]}:{row["wcl_actor_id"]}'
        item = {'exact_build': False, 'role_percentile': None, 'talent': code if has_code else None,
                'has_talent_fact': has_talent, 'has_gear_fact': has_gear,
                'keystone_level': row.get('keystone_level'), 'observation_origin': 'live_mplus',
                'observed_date': row.get('fight_started_at'),
                'sample_key': sha256(sample_key.encode()).hexdigest()}
        if has_gear:
            try:
                item['equipment'] = serialize_wcl_actor(row, cls, spec, f'race={baseline_race}')
                item['race_origin'] = ('observed' if observed_wcl_race_token(row.get('race')) else
                                       'same_spec_ptr_baseline' if baseline_race else 'class_default')
            except ValueError:
                pass
        result.append(item)
    return result, len(records)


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
    nodes = [node for tree in trees for node in tree.get('nodes') or []]
    try:
        check_observed_parents({node['node_id']: node['points'] for node in nodes
                                if node.get('node_id') and node.get('points')}, nodes)
    except ValueError:
        return None
    chosen = {node['db2_subtree_id'] for tree in trees if tree.get('tree_type') == 'hero'
              for node in tree.get('nodes') or [] if node.get('db2_subtree_id')
              and node.get('tree_type') == 'hero' and (node.get('selected') or node.get('points'))}
    return next(iter(chosen)) if len(chosen) == 1 else None


def _talent_choices(spec, talent_version, raid, native, mplus, hero_ids):
    choices = defaultdict(list)
    if not talent_version:
        return choices
    seen = set()
    for source, samples in (('raid_single_target', raid), ('mplus_support', mplus),
                            ('simc_ptr_mid3', native)):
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
                                      'observation_origin': evidence.get('observation_origin'),
                                      **({'source_path': evidence['path']} if evidence.get('path') else {})})
    return choices


def _native_gear_choice(choices, role, inspector):
    fallback, reference, failures = None, None, Counter()
    checked = set()
    for choice in choices:
        if choice.get('observation_origin') == 'frozen_mplus' and fallback:
            return fallback
        observed_content = choice.get('observed_content') if choice.get('allow_observed_ilevel') else None
        if choice.get('uniform_ilevel') and observed_content:
            observed_content = choice['content']
        variants = tuple(dict.fromkeys(filter(None, (choice['content'], observed_content))))
        for content in variants:
            wanted = choice['observed_slots'] if observed_content and not choice.get('uniform_ilevel') else _equipment_slots(content)
            identity = (content, tuple(sorted(wanted.items())))
            if identity in checked:
                continue
            checked.add(identity)
            attempt = {'observed_ilevel_override': content != choice['content']}
            choice.setdefault('native_attempts', []).append(attempt)
            try:
                native = inspector.inspect_gear(content, role=role)
                attempt['native_readback'] = native
                actual = native['slots']
                if actual.keys() != wanted.keys() or any(actual[slot]['id'] != ident for slot, (ident, _) in wanted.items()):
                    raise ValueError('原生装备槽位或物品 ID 与输入不符')
                if all((ilevel is None or actual[slot]['ilevel'] == ilevel) and actual[slot]['ilevel']
                       for slot, (_, ilevel) in wanted.items()):
                    result = {**choice, **attempt, 'content': content, 'validation': 'passed'}
                    tokens = native['active_4pc_tokens']
                    s3 = tokens is not None and bool({'mid3', 'midnight_season_3'}.intersection(tokens))
                    result['s3_4pc_active'] = s3 if tokens is not None else None
                    if s3:
                        return result
                    fallback = fallback or result
                    break
                raise ValueError('原生装备装等与已取证观察不符')
            except ValueError as error:
                attempt['reason'] = str(error)
                failures[str(error)] += 1
                if role == 'healer' and observed_content and 'No active players in sim!' in str(error):
                    reference = reference or {**choice, 'content': observed_content, 'validation': 'reference',
                                              'reason': '目标 SimC 未启用该治疗专精，保留实测装备供查阅'}
    if fallback:
        return fallback
    if reference:
        return {**reference, 'native_rejections': dict(failures)}
    return {'validation': 'failed' if failures else 'missing', 'native_rejections': dict(failures),
            'reason': next(iter(failures), '缺少同修订原生装备及可用的完整观察套装')}


def _peer_hero_choices(spec, hero, peer_rows, nodes):
    cls, _ = _simc_spec_identity(spec)
    support = Counter()
    for peer, row in peer_rows:
        code = row.get('talent')
        if code:
            support[peer, code, row.get('observation_origin')] += row.get('talent_count', 1)
    seen = set()
    for peer, row in sorted(peer_rows, key=lambda pair: (
            pair[1].get('observation_origin') != 'live_mplus',
            -support[pair[0], pair[1].get('talent'), pair[1].get('observation_origin')])):
        code = row.get('talent') or ''
        if peer == spec or _simc_spec_identity(peer)[0] != cls or not TALENT_CODE.fullmatch(code) or code in seen:
            continue
        if row.get('observed_hero_id', hero) != hero:
            continue
        seen.add(code)
        try:
            tree, entries = observed_selection(peer, code, nodes)
        except ValueError:
            continue
        if tree == hero:
            yield peer, code, entries


def _native_talent_picks(spec, equipment, provider, groups, heroes, inspector, *, peer_rows=()):
    cls, name = _simc_spec_identity(spec)
    nodes = provider.get_decoder_node_list(cls) if provider else []
    picks, actual_by_hero, seen = {}, {}, set()
    failures = defaultdict(Counter)
    for source, rows in groups:
        counts = Counter()
        for row in rows:
            if TALENT_CODE.fullmatch(row.get('talent') or ''):
                counts[row['talent']] += row.get('talent_count', 1)
        for code, count in counts.most_common():
            if len(picks) == len(heroes) or code in seen:
                continue
            seen.add(code)
            row = next(row for row in rows if row.get('talent') == code)
            hero = row.get('observed_hero_id')
            try:
                if source == 'simc_ptr_mid3':
                    actual = inspector.inspect_talent(spec, equipment, code)
                    hero, final_code, method = actual['hero_id'], code, 'native_upstream'
                else:
                    decoded_hero, expected = observed_selection(spec, code, nodes)
                    if hero is not None and hero != decoded_hero:
                        raise ValueError('观察的英雄树与构建解码不符')
                    hero = decoded_hero
                    if hero in picks:
                        continue
                    final_code, method = code, 'direct_import'
                    try:
                        actual = inspector.inspect_talent(spec, equipment, code)
                    except ValueError:
                        actual = None
                    if actual is None or not selection_matches(actual, hero, expected):
                        final_code = inspector.encode(equipment, expected)
                        actual = inspector.inspect_talent(spec, equipment, final_code)
                        method = 'entry_rank_remap'
                    if not selection_matches(actual, hero, expected):
                        raise ValueError('目标二进制实际选点与观察的条目或阶数不符')
                if (nodes and getattr(inspector, 'edges', None) is None and
                        getattr(inspector, 'build', None) and provider.resolved_version.current_build == inspector.build):
                    check_observed_parents(actual['ranks'], nodes)
                if hero not in heroes:
                    raise ValueError('原生实际英雄树不在该专精目录中')
            except ValueError as error:
                failures[hero][str(error)] += 1
                continue
            if hero in picks:
                continue
            actual_by_hero[hero] = actual
            picks[hero] = {'code': final_code, 'source': source, 'method': method,
                           'samples': count if source != 'simc_ptr_mid3' else 0,
                           'observation_origin': row.get('observation_origin'),
                           'hero_sample_total': row.get('hero_sample_total'),
                           'validation': 'passed', 'observed_code': code if source != 'simc_ptr_mid3' else None,
                           'observation_talent_build': provider.resolved_version.current_build if source != 'simc_ptr_mid3' else None,
                           'native_ranks': actual['ranks'], 'inactive_native_hero_grants': actual.get('inactive_hero_grants', [])}

    donor = next(iter(actual_by_hero), None)
    missing = heroes - picks.keys()
    if donor and provider and missing:
        tree_nodes = provider.get_full_tree_nodes(cls, name)
        try:
            constraints = inspector.hero_constraints(spec, tree_nodes, provider.resolved_version.current_build)
        except ValueError as error:
            for hero in missing:
                failures[hero][str(error)] += 1
            return picks, failures
        for hero in sorted(missing):
            peers = tuple(_peer_hero_choices(spec, hero, peer_rows, nodes)) or ((None, None, {}),)
            seen_plans = set()
            for peer, peer_code, preferred in peers:
                try:
                    expected, evidence = derive_hero_entries(spec, actual_by_hero[donor], hero, tree_nodes,
                                                             inspector.catalog, inspector.node_entries, constraints, preferred)
                    plan_key = frozenset(expected.items())
                    if plan_key in seen_plans:
                        continue
                    seen_plans.add(plan_key)
                    code = inspector.encode(equipment, expected)
                    actual = inspector.inspect_talent(spec, equipment, code)
                    if not selection_matches(actual, hero, expected):
                        raise ValueError('目标二进制实际选点与推导不符')
                    actual_hero = {entry for entry in actual['ranks'] if inspector.catalog[entry]['tree_index'] == 3}
                    if actual_hero - expected.keys():
                        raise ValueError('目标二进制出现推导范围外的本树点数')
                except ValueError as error:
                    failures[hero][str(error)] += 1
                    continue
                picks[hero] = {'code': code, 'source': 'inferred_hero_swap', 'samples': 0, 'validation': 'passed',
                               'method': 'same_hero_observation' if peer else 'target_hero_graph',
                               'donor_hero_id': donor, 'donor_code_sha256': sha256(picks[donor]['code'].encode()).hexdigest(),
                               'peer_spec': peer, 'peer_code_sha256': sha256(peer_code.encode()).hexdigest() if peer else None,
                               'native_ranks': actual['ranks'], **evidence}
                break
    return picks, failures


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


def _ptr_template(snapshot, spec, text):
    """只在生成新 PTR 资源时匹配已知上游原句，不改用户循环或历史快照。"""
    if (snapshot.game_build != '12.2.0.71601' or
            snapshot.simc_revision != '6555dfdacb616da4e57ae7e8e7b064d7cb4e3362'):
        return text
    if spec == 'deathknight_unholy':
        old = ('actions.aoe+=/soul_reaper,target_if=is_boss,if=buff.dark_transformation.up'
               '&cooldown.dark_transformation.remains<38|target.health.pct<35')
        new = old.replace('target_if=is_boss', 'target_if=target.is_boss')
    elif spec == 'druid_feral':
        old = 'actions.builder=prowl,if=!buff.shadowmeld.up&(action.rake.pmultiplier<1.6|dot.rake.refreshable)'
        new = 'actions.builder=swipe_cat,if=buff.void_slash.up\n' + old.replace('builder=', 'builder+=/')
    elif spec == 'warlock_destruction':
        old = ('actions.aoe_dia+=/soul_fire,target_if=min:(dot.immolate.remains+100*debuff.havoc.remains),'
               'if=soul_shard<4&(talent.avatar_of_destruction&active_enemies<=10|active_enemies<=5)')
        new = old.replace('talent.avatar_of_destruction', '(talent.avatar_of_destruction|set_bonus.mid3_2pc)')
    else:
        return text
    return ''.join(new + line[len(old):] if line.rstrip('\r\n') == old else line
                   for line in text.splitlines(keepends=True))


def _apl_content(snapshot, row, template, spec):
    if not row:
        raise ValueError('目标 PTR 快照没有该专精')
    if not template:
        raise ValueError('缺少同修订的 PTR 原生 APL')
    metadata = row['actor_payload'] or {}
    guards = {int(entry): guard for entry, guard in (metadata.get('apl_talent_guards') or {}).items()}
    parser = ActorDocumentParser(SkillSnapshotActorStorage.iterate_json_document(row, 'actor_payload'))
    source = _ptr_template(snapshot, spec, template.content)
    content = build_apl(source, parser.actions(), metadata.get('hero_talent_trees') or [],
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
        failures = []
        for targets in (1, 5):
            try:
                validate(profile['content'], talent['code'], apl=content, targets=targets)
            except ValueError as error:
                failures.append(str(error))
                check['failed_targets'] = targets
                check['reason'] = str(error)
            else:
                check['verified_targets'].append(targets)
        if failures:
            check['errors'] = failures
        if check['verified_targets'] == [1, 5]:
            check['talent_hash'] = sha256(talent['code'].encode()).hexdigest()

    return _summarize_apl_checks(content, checks)


def _summarize_apl_checks(content, checks):
    result = {'content': content, 'validation': 'pending', 'hero_checks': checks}
    verified = [check for check in checks if check.get('talent_hash')]
    if verified:
        result.update(validation='passed', coverage='full' if len(verified) == len(checks) == 2 else 'partial',
                      verified_hero_ids=[check['hero_id'] for check in verified])
    elif any('failed_targets' in check for check in checks):
        result.update(validation='failed', reason='没有英雄树同时通过 1 目标和 5 目标小测')
    else:
        result['reason'] = '没有已校验天赋串，无法验证循环'
    return result


def _verify_native_apl(spec, content, profile, talents, validate, catalog, *, revision=None, build=None):
    substitutions = {}
    buffs = {}
    while True:
        result = _verify_apl(content, profile, talents, validate)
        checked = [row for row in result.get('hero_checks', ()) if row.get('errors') or row['verified_targets']]
        if not checked or any(row['verified_targets'] for row in checked):
            break
        rejected = {missing_talent_token(error) for row in checked for error in row.get('errors', ())}
        if len(rejected) == 1:
            content, changes = resolve_absent_talent_conditions(spec, content, catalog, rejected.pop())
            if changes:
                substitutions.update(changes)
                continue
        if len(checked) == 2 and {row['hero_id'] for row in checked} == {64, 65}:
            content, changes = resolve_absent_buff_conditions(
                spec, content, (error for row in checked for error in row['errors']), revision=revision, build=build,
            )
            if changes:
                buffs.update(changes)
                continue
        break
    if buffs:
        result['unavailable_buff_conditions'] = buffs
    if spec == 'monk_brewmaster':
        result = _retry_brewmaster_hero(result, profile, talents, validate, catalog)
    if substitutions:
        result['unavailable_talent_conditions'] = substitutions
    return result


def _retry_brewmaster_hero(result, profile, talents, validate, catalog):
    checks = result.get('hero_checks', ())
    shado_pan = next((row for row in checks if row['hero_id'] == 65), None)
    if not shado_pan or 'talent_hash' in shado_pan:
        return result
    tokens = {missing_buff_token(error) for error in shado_pan.get('errors', ())}
    if len(tokens) != 1:
        return result
    content = result['content']
    variant, substitutions = resolve_inactive_hero_buff('monk_brewmaster', content, catalog, tokens.pop(), [65])
    if not substitutions:
        return result
    talent = next(row for row in talents if row['hero_id'] == 65)
    retry = _verify_apl(variant, profile, [talent], validate)['hero_checks'][0]
    if 'talent_hash' not in retry:
        return result
    result = _summarize_apl_checks(content, [retry if row is shado_pan else row for row in checks])
    result['talent_content_variants'] = {retry['talent_hash']: variant}
    result['inactive_hero_buff_conditions'] = substitutions
    return result


def prepare_ptr_inputs(snapshot, *, raid=None, native_source=None, include_mplus=False, specs=(), validate=None,
                       frozen=None, observation_build=None, inspector=None, uniform_ilevel=None):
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
    versions = list(WowTalentVersion.objects.filter(branch='ptr', current_build=observation_build or snapshot.game_build,
                                                   is_active=True).order_by('-is_default_simulator', 'pk')[:2])
    if not versions and not observation_build and include_mplus:
        versions = list(WowTalentVersion.objects.filter(branch='ptr', is_active=True, is_default_simulator=True,
                                                       current_build__regex=r'^12\.2\.\d+\.\d+$').order_by('pk')[:2])
    talent_version = versions[0] if versions and (len(versions) == 1 or versions[0].is_default_simulator
                                                  and not versions[1].is_default_simulator) else None
    provider = TalentMetadataProvider(talent_version=talent_version, version_key='ptr', usage='simulator') if talent_version else None
    mplus_config = get_ptr_mplus_config(persist=False) if include_mplus else None
    if mplus_config and not re.search(r'\b12\.2\b', mplus_config.season_name):
        raise ValueError('现有 PTR 大秘境池未确认为 12.2 赛季')
    requested = specs or ALL_SPECS
    classes = {_simc_spec_identity(spec)[0] for spec in requested}
    comparison_specs = (tuple(spec for spec in ALL_SPECS if _simc_spec_identity(spec)[0] in classes)
                        if inspector and provider else requested)
    native_git = read_native_profiles(native_source, revision, comparison_specs) if native_source else {}
    as_of = timezone.now()
    live_observations, peer_rows = {}, defaultdict(list)
    for spec in comparison_specs:
        cls, _ = _simc_spec_identity(spec)
        key = f'simc_upstream:ptr:{spec}'
        upstream = native_git.get(spec, ())
        baseline = native[key].player_equipment if key in native else (upstream[0]['content'] if upstream else '')
        live_observations[spec] = (_mplus_rows(mplus_config, *_simc_spec_identity(spec), provider, as_of=as_of, baseline=baseline)
                                   if mplus_config else ((), 0))
        if inspector and provider:
            sources = (*live_observations[spec][0], *(frozen or {}).get(spec, {}).get('rows', ()))
            peer_rows[cls].extend((spec, row) for row in sources if row.get('talent'))
    report = {'game_build': snapshot.game_build, 'simc_revision': revision, 'snapshot_id': snapshot.pk,
              'snapshot_schema': snapshot.schema_revision, 'talent_version': talent_version.key if talent_version else None,
              'talent_metadata_build': talent_version.current_build if talent_version else None,
              'mplus_sampled_at': as_of.isoformat() if mplus_config else None,
              'specializations': []}
    for spec in requested:
        cls, name = _simc_spec_identity(spec)
        class_key, spec_key = spec.split('_', 1)
        key = f'simc_upstream:ptr:{spec}'
        samples = (raid or {}).get(spec, ())
        retained = (frozen or {}).get(spec, {})
        native_rows = native_git.get(spec, [])
        observed_mplus, selected_count = live_observations[spec]
        frozen_mplus = [row for row in retained.get('rows', []) if row.get('equipment')]
        frozen_talents = [row for row in retained.get('rows', []) if row.get('talent')]
        actor = snapshot.actor_rows.filter(class_name=class_key, specialization=spec_key).values(
            'id', 'class_name', 'specialization', 'actor_payload', 'payload_storage',
        ).first()
        metadata = (actor['actor_payload'] or {}) if actor else {}
        hero_ids = {tree['id'] for tree in (metadata.get('hero_talent_trees') or ())
                    if isinstance(tree, dict) and type(tree.get('id')) is int and tree['id'] > 0}
        # 天赋目录会保留整职业的候选节点，英雄树归属以专精选择器为准。
        hero_ids = hero_ids or set(retained.get('heroes', {})) or set(spec_hero_subtree_ids(cls, name))
        rejected = Counter()
        role = SPEC_ROLE.get((cls, name))
        gear_choices = list(_profile_choices(spec, snapshot.game_build, samples, native.get(key), native_rows,
                                             observed_mplus, rejected, frozen_mplus=frozen_mplus))
        if uniform_ilevel is not None:
            report['uniform_ilevel'] = uniform_ilevel
            for choice in gear_choices:
                choice['uniform_ilevel'] = uniform_ilevel
                choice['content'] = normalize_equipment_ilevel(choice['content'], uniform_ilevel)
                choice['allow_observed_ilevel'] = True
        if inspector:
            profile = _native_gear_choice(gear_choices, role, inspector)
        else:
            profile = _select(gear_choices, (lambda choice: validate(choice['content'])) if validate else None,
                              missing='无同修订 MID3 完整装备，也没有可用的团本或大秘境套装观察')
        if rejected:
            profile['rejected_loadouts'] = dict(rejected)
        stored_talents = [{'talent': native_talents.get(key)}, *native_rows]
        # 单体团本来源按执行构建解析，目录来自不同构建时不套用位序。
        raid_talents = samples if talent_version and talent_version.current_build == snapshot.game_build else ()
        if inspector and profile['validation'] == 'passed':
            picks, failures = _native_talent_picks(spec, profile['content'], provider, (
                ('raid_single_target', raid_talents), ('mplus_support', observed_mplus), ('mplus_support', frozen_talents),
                ('simc_ptr_mid3', stored_talents),
            ), hero_ids, inspector, peer_rows=peer_rows[cls])
        else:
            picks, failures = {}, {}
        choices = (_talent_choices(spec, talent_version, raid_talents, stored_talents, observed_mplus, hero_ids)
                   if not inspector or role == 'healer' and not actor else {})
        talents = []
        for hero in sorted(hero_ids):
            label = (retained.get('heroes', {}).get(hero) or hero_subtree_name_zh(hero_subtree_name_by_id(hero)) or str(hero))
            retained_pick = next(({'code': row['talent'], 'source': 'mplus_support', 'samples': row['talent_count'],
                                   'hero_sample_total': row.get('hero_sample_total'),
                                   'observation_origin': 'frozen_mplus', 'observation_talent_build': observation_build}
                                  for row in frozen_talents if row['observed_hero_id'] == hero), None)
            if inspector:
                reasons = failures.get(hero, failures.get(None, {}))
                pick = picks.get(hero) or {'validation': 'failed' if reasons else 'missing',
                                          'reason': next(iter(reasons), '缺少可在目标二进制回读的本树候选'),
                                          'native_rejections': dict(reasons)}
                if role == 'healer' and not actor and pick['validation'] != 'passed':
                    observed_pick = next((row for row in choices.get(hero, ()) if row['source'] != 'simc_ptr_mid3'), retained_pick)
                    if observed_pick:
                        pick = {**pick, **observed_pick, 'validation': 'reference',
                                'reason': profile.get('reason') or pick['reason']}
                        if profile.get('content'):
                            try:
                                inspector.replay_initialization(profile['content'], pick['code'], 'actions=/wait,sec=1')
                            except ValueError as error:
                                if node := incompatible_choice_node(str(error)):
                                    pick.update(incompatible_choice_node=node,
                                                reason=f'执行构建节点 {node} 不接受观测构建的选择索引，仅保留原串查阅')
                                pick['reference_initialization_error'] = str(error)
            elif retained_pick and not choices.get(hero):
                pick = {**retained_pick, 'validation': 'pending'}
            elif not talent_version:
                pick = {'validation': 'missing', 'reason': '缺少唯一可用于解码的同构建 PTR 天赋目录'}
            else:
                pick = _select(choices[hero], (lambda choice: validate(profile['content'], choice['code']))
                               if validate and profile.get('content') else None,
                               missing='这棵英雄树暂无可由同构建目录解码的真实天赋串')
            talents.append({'hero_id': hero, 'hero_name': label, **pick})

        if role == 'healer' and not actor:
            if inspector and profile['validation'] == 'passed':
                profile.update(validation='reference', reason='原生可初始化装备，缺少验证通过的治疗循环')
            for talent in talents:
                if talent['validation'] == 'passed':
                    talent.update(validation='reference', reason='原生选点已核，缺少验证通过的治疗循环')
            apl = {'validation': 'missing', 'reason': '无目标 PTR 治疗归一化及已验证的纯治疗循环，装备与天赋独立取证'}
        else:
            try:
                content = _apl_content(snapshot, actor, templates.get(spec), spec)
                if inspector:
                    apl = _verify_native_apl(
                        spec, content, profile, talents, validate, inspector.catalog,
                        revision=revision, build=snapshot.game_build,
                    )
                else:
                    apl = _verify_apl(content, profile, talents, validate)
            except (ValueError, TypeError, KeyError, ActorPageError) as error:
                apl = {'validation': 'failed', 'reason': str(error)}
        observed_loadouts = [{k: row.get(k) for k in ('source', 'observation_origin', 'observed_slots', 'comparison',
                                                     'race_origin', 'native_attempts')}
                             for row in gear_choices if row.get('observed_slots')]
        live_loadouts = [row for row in observed_loadouts if row['observation_origin'] == 'live_mplus']
        live_keys = {row['comparison']['sample_key'] for row in live_loadouts}
        report['specializations'].append({
            'spec': spec, 'label': f'{CLASS_CN.get(cls, cls)} · {SPEC_CN.get(name, name)}',
            'role': role, 'raid_samples': len(samples), 'mplus_selected_samples': selected_count,
            'mplus_samples': len(observed_mplus), 'mplus_gear_samples': len(live_loadouts),
            'mplus_gear_fact_samples': sum(row['has_gear_fact'] for row in observed_mplus),
            'mplus_talent_fact_samples': sum(row['has_talent_fact'] for row in observed_mplus),
            'mplus_gear_and_talent_samples': sum(bool(row['talent']) and row['sample_key'] in live_keys for row in observed_mplus),
            'frozen_mplus_loadouts': len(frozen_mplus), 'observed_loadouts': observed_loadouts,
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


def _write_apl(spec, apl, revision, build, title):
    lookup = {'active_unique_key': f'system:global:{SOURCE}:{spec}'}
    content = apl['content']
    digest = sha256(content.encode()).hexdigest()
    partial = apl['coverage'] == 'partial'
    scope = {'code': SimcApl.PTR_HERO_COVERAGE, 'severity': 'info', 'source': 'ptr_preparation',
             'message': '记录已通过 1 目标和 5 目标验证的英雄树及天赋串',
             'coverage': apl['coverage'], 'verified_hero_ids': apl['verified_hero_ids'],
             'verified_talent_hashes': [check['talent_hash'] for check in apl['hero_checks'] if check.get('talent_hash')]}
    if apl.get('unavailable_talent_conditions'):
        scope['unavailable_talent_conditions'] = apl['unavailable_talent_conditions']
    if apl.get('unavailable_buff_conditions'):
        scope['unavailable_buff_conditions'] = apl['unavailable_buff_conditions']
    if apl.get('inactive_hero_buff_conditions'):
        scope['inactive_hero_buff_conditions'] = apl['inactive_hero_buff_conditions']
    if apl.get('talent_content_variants'):
        scope['talent_content_variants'] = apl['talent_content_variants']
    verified_names = '、'.join(check['hero_name'] for check in apl['hero_checks'] if check.get('talent_hash'))
    label = f'（已验 {verified_names}）' if partial else ''
    saved_apl, updated = _write(SimcApl, lookup, {'source': SOURCE, 'owner_user_id': None, 'is_system': True}, {
        'name': title + ' · 标准' + label, 'class_name': spec.split('_', 1)[0], 'spec': spec, 'content': content,
        'is_active': True, 'is_selectable': True, 'sync_version': revision,
        'validated_content_hash': digest, 'validation_revision': revision, 'validation_game_build': build,
        'validation_status': SimcApl.VALIDATION_VALID, 'validation_diagnostics': [scope], 'validation_stale_reason': '',
    })
    if updated or not saved_apl.validated_at:
        SimcApl.objects.filter(pk=saved_apl.pk).update(validated_at=timezone.now())
    return saved_apl


def _check_refresh_inputs(spec, role, profile, talents, inspector):
    reference = profile['validation'] == 'reference'
    for item in [profile, *talents]:
        if item['validation'] == 'missing':
            continue
        if not inspector:
            item['validation'] = 'reference' if reference else 'pending'
            continue
        try:
            if item is profile:
                expected = _equipment_slots(profile['content'])
                actual = inspector.inspect_gear(profile['content'], role=role)
                item['native_readback'] = actual
                slots = actual['slots']
                if slots.keys() != expected.keys() or any(
                    slots[key]['id'] != ident or not slots[key]['ilevel'] or
                    (level is not None and slots[key]['ilevel'] != level)
                    for key, (ident, level) in expected.items()
                ):
                    raise ValueError('原生装备槽位、物品或装等不符')
            else:
                actual = inspector.inspect_talent(spec, profile['content'], item['code'])
                if actual['hero_id'] != item['hero_id']:
                    raise ValueError('原生回读的英雄树不符')
                item['native_ranks'] = actual['ranks']
            item['native_validation'] = 'passed'
        except ValueError as exc:
            item.update(native_validation='failed', reason=str(exc))
            if not reference:
                item['validation'] = 'failed'


def prepare_ptr_apl_refresh(snapshot, *, specs=(), inspector=None, validate=None, uniform_ilevel=None):
    """按装备的来源修订取配套天赋，换版或改装等后必须重新核对原生回读。"""
    revision = snapshot.simc_revision
    templates = {row.spec: row for row in SimcApl.objects.filter(
        owner_user_id__isnull=True, is_system=True, is_active=True,
        source=SimcApl.SOURCE_SIMC_UPSTREAM_PTR, sync_version=revision,
    )}
    requested = specs or ALL_SPECS
    report = {'game_build': snapshot.game_build, 'simc_revision': revision, 'snapshot_id': snapshot.pk,
              'snapshot_schema': snapshot.schema_revision, 'refresh_apls_only': True, 'specializations': []}
    for spec in requested:
        cls, name = _simc_spec_identity(spec)
        class_key, spec_key = spec.split('_', 1)
        role = SPEC_ROLE.get((cls, name))
        actor = snapshot.actor_rows.filter(class_name=class_key, specialization=spec_key).values(
            'id', 'class_name', 'specialization', 'actor_payload', 'payload_storage',
        ).first()
        metadata = (actor['actor_payload'] or {}) if actor else {}
        hero_ids = {tree['id'] for tree in (metadata.get('hero_talent_trees') or ())
                    if isinstance(tree, dict) and type(tree.get('id')) is int and tree['id'] > 0}
        hero_ids = hero_ids or set(spec_hero_subtree_ids(cls, name))

        reference = role == 'healer'
        pool = SimcProfile.objects.filter(
            user_id__isnull=True, source=SOURCE, use_ptr=True, spec=spec, is_active=not reference,
            player_config_mode='manual_equipment',
        )
        if reference:
            pool = pool.filter(system_key__startswith=SimcProfile.PTR_REFERENCE_PREFIX)
        existing = pool.filter(sync_version=revision).first() or pool.order_by('-pk').first()
        source_revision = existing.sync_version if existing else revision
        recheck = source_revision != revision or uniform_ilevel is not None
        status = 'reference' if reference else 'passed'
        if existing:
            content = existing.player_equipment
            profile = dict(validation=status, source='existing', existing_id=existing.pk,
                           source_revision=source_revision, source_hash=sha256(content.encode()).hexdigest(),
                           recheck=recheck, uniform_ilevel=uniform_ilevel, existing_name=existing.name,
                           content=normalize_equipment_ilevel(content, uniform_ilevel) if uniform_ilevel is not None else content)
        else:
            profile = {'validation': 'missing', 'reason': '缺少现有已发布 PTR 配装'}
        talents = []
        prefix = SimcTalentString.PTR_REFERENCE_PREFIX if reference else PREFIX
        for hero in sorted(hero_ids):
            label = hero_subtree_name_zh(hero_subtree_name_by_id(hero)) or str(hero)
            row = SimcTalentString.objects.filter(
                owner_user_id__isnull=True, is_system=True, spec=spec, is_active=not reference,
                is_selectable=not reference, system_key=f'{prefix}{source_revision}:{spec}:{hero}',
            ).first()
            if row:
                talents.append(dict(hero_id=hero, hero_name=label, code=row.talent, validation=status,
                                    source='existing', samples=0, existing_id=row.pk, source_key=row.system_key))
            else:
                talents.append(dict(hero_id=hero, hero_name=label, validation='missing', reason='缺少现有已发布英雄天赋'))
        if existing and recheck:
            _check_refresh_inputs(spec, role, profile, talents, inspector)

        if reference:
            apl = {'validation': 'missing', 'reason': '治疗保留既有仅资料装备及天赋，不自动启用'}
        else:
            try:
                content = _apl_content(snapshot, actor, templates.get(spec), spec)
                if inspector:
                    apl = _verify_native_apl(
                        spec, content, profile, talents, validate, inspector.catalog,
                        revision=revision, build=snapshot.game_build,
                    )
                else:
                    apl = _verify_apl(content, profile, talents, validate)
            except (ValueError, TypeError, KeyError, ActorPageError) as error:
                apl = {'validation': 'failed', 'reason': str(error)}

        report['specializations'].append({
            'spec': spec, 'label': f'{CLASS_CN.get(cls, cls)} · {SPEC_CN.get(name, name)}',
            'role': role, 'raid_samples': 0, 'mplus_selected_samples': 0, 'mplus_samples': 0,
            'mplus_gear_samples': 0, 'frozen_mplus_loadouts': 0,
            'profile': profile, 'hero_talents': talents, 'apl': apl,
            'hero_catalog_reason': '' if len(hero_ids) == 2 else f'已确认 {len(hero_ids)} 棵英雄树',
        })
    return report


@transaction.atomic
def publish_ptr_apl_refresh(report):
    """锁定原始资源，保留外键和资料属性，校验通过后原子切换修订。"""
    revision, build = report['simc_revision'], report['game_build']
    for entry in report['specializations']:
        spec = entry['spec']
        title = spec_title(spec, True)
        apl = entry['apl']
        gear, talents = entry['profile'], entry['hero_talents']
        if not gear.get('existing_id'):
            raise ValueError(f'{spec} 缺少现有 PTR 配装，无法刷新')
        reference = gear['validation'] == 'reference'
        if gear['recheck']:
            if len(talents) != 2 or any(not row.get('native_validation') for row in [gear, *talents]):
                raise ValueError(f'{spec} 需要完整原生校验')
            if not reference and (apl.get('coverage') != 'full' or
                                  any(row['native_validation'] != 'passed' for row in [gear, *talents])):
                raise ValueError(f'{spec} 原生回读或双树校验未通过，保留旧版')
        profile = SimcProfile.objects.select_for_update().get(
            pk=gear['existing_id'], user_id__isnull=True, source=SOURCE, use_ptr=True, spec=spec,
            sync_version=gear['source_revision'], is_active=not reference,
        )
        if sha256(profile.player_equipment.encode()).hexdigest() != gear['source_hash']:
            raise ValueError(f'{spec} 预览后装备已变化')
        values = dict(name=title + (' · 资料' if reference else ''),
                      sync_version=revision, player_equipment=gear['content'],
                      profile_set='PTR_REFERENCE' if reference else 'PTR_PREPARED')
        if reference:
            values['system_key'] = f'{SimcProfile.PTR_REFERENCE_PREFIX}{revision}:{spec}'
        _update_fields(profile, values)
        saved = _write_apl(spec, apl, revision, build, title) if apl['validation'] == 'passed' else None
        prefix = SimcTalentString.PTR_REFERENCE_PREFIX if reference else PREFIX
        for choice in talents:
            if not choice.get('existing_id'):
                continue
            talent = SimcTalentString.objects.select_for_update().get(
                pk=choice['existing_id'], owner_user_id__isnull=True, is_system=True, spec=spec,
                system_key=choice['source_key'], talent=choice['code'], is_active=not reference,
                is_selectable=not reference,
            )
            suffix = f":{spec}:{choice['hero_id']}"
            _reserve_slot(f'{prefix}{revision}{suffix}', talent, spec)
            values = dict(system_key=f'{prefix}{revision}{suffix}')
            if saved:
                values['default_apl_id'] = saved.pk if saved.ptr_prepared_allows_talent(talent.talent) else None
            _update_fields(talent, values)


def _reserve_slot(key, candidate, spec):
    """修订槽仅供执行校验。旧码移出默认槽，原主键、名称、权限与引用不变。"""
    old = SimcTalentString.objects.select_for_update().filter(system_key=key).first()
    if not old or candidate and old.pk == candidate.pk:
        return
    if not old.is_system or old.owner_user_id is not None or old.spec != spec:
        raise ValueError('PTR 天赋槽被其他资源占用')
    prefix, tree = key.rsplit(':' + spec + ':', 1)
    _update_fields(old, {'system_key': f'{prefix}:archive:{old.pk}:{spec}:{tree}'})


def _publish_talent(prefix, revision, spec, talent, apl):
    reference = prefix == SimcTalentString.PTR_REFERENCE_PREFIX
    suffix = f":{spec}:{talent['hero_id']}"
    key = prefix + revision + suffix
    code = talent['code']
    pool = SimcTalentString.objects.select_for_update().filter(
        system_key__startswith=prefix, system_key__endswith=suffix, spec=spec,
        owner_user_id=None, is_system=True, talent=code, is_active=not reference,
        is_selectable=not reference)
    if not reference:
        pool = pool.exclude(system_key__startswith=SimcTalentString.PTR_REFERENCE_PREFIX)
    matches = [r for r in pool if r.talent == code]
    row = min(matches, key=lambda r: (r.system_key != key, r.pk), default=None)
    _reserve_slot(key, row, spec)
    default = apl.pk if not reference and apl and apl.ptr_prepared_allows_talent(code) else None
    if row:
        _update_fields(row, dict(system_key=key, default_apl_id=default))
        return row
    source = {'raid_single_target': 'WCL 团本 · 单体', 'mplus_support': 'WCL 大秘境',
              'simc_ptr_mid3': 'SimC 官方 · 通用', 'inferred_hero_swap': '站内换树 · 通用'}
    label = 'PTR 资料' if reference else source.get(talent.get('source'), 'PTR 基准')
    return SimcTalentString.objects.create(
        system_key=key, is_system=True, use_ptr=True, name=f"{talent['hero_name']} · {label}",
        spec=spec, talent=code, hero_talent_names=[talent['hero_name']], is_active=not reference,
        is_selectable=not reference, default_apl_id=default)


def _update_fields(row, values):
    changed = [key for key, value in values.items() if getattr(row, key) != value]
    if changed:
        for key in changed:
            setattr(row, key, values[key])
        row.save(update_fields=changed)


@transaction.atomic
def publish_ptr_inputs(report):
    revision, build = report['simc_revision'], report['game_build']
    for entry in report['specializations']:
        spec = entry['spec']
        class_name = spec.split('_', 1)[0]
        title = spec_title(spec, True)
        profile, apl = entry['profile'], entry['apl']
        if profile['validation'] in ('passed', 'reference'):
            reference = profile['validation'] == 'reference'
            system_key = f'{SimcProfile.PTR_REFERENCE_PREFIX}{revision}:{spec}' if reference else PREFIX + spec
            profile_title = title + (' · 资料' if reference else '')
            _write(SimcProfile, {'system_key': system_key}, {'source': SOURCE, 'user_id': None, 'use_ptr': True}, {
                'name': profile_title, 'class_name': class_name, 'spec': spec, 'version': '12.2',
                'profile_set': 'PTR_REFERENCE' if reference else 'PTR_PREPARED', 'player_equipment': profile['content'],
                'sync_version': revision, 'player_config_mode': 'manual_equipment', 'is_active': not reference,
            })
        saved_apl = None
        if apl['validation'] == 'passed':
            saved_apl = _write_apl(spec, apl, revision, build, title)
        else:
            saved_apl = SimcApl.objects.filter(spec=spec, source=SOURCE, is_system=True, owner_user_id__isnull=True,
                                               sync_version=revision, is_active=True, is_selectable=True).first()
        for talent in entry['hero_talents']:
            if talent['validation'] not in ('passed', 'reference'):
                continue
            reference = talent['validation'] == 'reference'
            prefix = SimcTalentString.PTR_REFERENCE_PREFIX if reference else PREFIX
            _publish_talent(prefix, revision, spec, talent, saved_apl)

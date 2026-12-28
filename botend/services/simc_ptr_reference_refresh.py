"""按已发布 PTR 排名和同修订原生回读刷新公开资料，不生成 APL。"""
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
import re

from django.db.models import F

from botend.constants.wow import SPEC_ROLE
from botend.models import PtrMplusSample, WowItemVariantSnapshot
from botend.services import ptr_mplus_selection as selection
from botend.services.gear_builder_branch import PTR_SEASON
from botend.services.log_talent_analysis import prepare_log_talents
from botend.services.ptr_mplus_spec_stats import (
    _log_record, load_ptr_spec_index, load_ptr_spec_summary, resolve_ptr_talent_provider,
)
from botend.services.simc_composer import (
    PTR_REFERENCE_4PC, SIMC_RAID_BUFF_VALUES, SimcComposer, render_simc_extra_option_lines,
)
from botend.services.simc_player_config import EQUIPMENT_SLOT_ALIASES, _parse_line
from botend.services.simc_ptr_inputs import _equipment_slots, _simc_spec_identity
from botend.services.simc_ptr_native import _spec_id, observed_selection, selection_matches
from botend.services.wcl_combatant_snapshot import enrich_dungeon_records
from botend.wow.talents.build_code import TalentBuildCodeDecoder, _build_node_key


def digest(text):
    return sha256(text.encode()).hexdigest()


def scene_params(params):
    result = dict(params)
    if result['desired_targets'] == 1:
        result['raid_buffs'] = list(SIMC_RAID_BUFF_VALUES)
    elif result['desired_targets'] > 1:
        buffs = set(params.get('raid_buffs') or []) | {'bloodlust'}
        result['raid_buffs'] = [buff for buff in SIMC_RAID_BUFF_VALUES if buff in buffs]
    options = [v for v in params.get('extra_options', []) if v not in ('force_current_tier_4pc', PTR_REFERENCE_4PC)]
    result['extra_options'] = [*options, PTR_REFERENCE_4PC]
    from .simc_reference_simulations import ptr_combat_params
    return ptr_combat_params(result)


def variants_for(ids):
    return list(WowItemVariantSnapshot.objects.filter(
        season__season_key=PTR_SEASON, season__gear_sync_status='ready', data_branch='ptr',
        batch_key=F('season__gear_batch_key'), game_build=F('season__game_build'),
        game_build__startswith='12.2.', item__item_id__in=ids,
        variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT,
    ).exclude(batch_key='').order_by('pk').values(
        'item__item_id', 'batch_key', 'variant_key', 'upgrade_track', 'track_rank', 'track_max_rank',
        'item_level', 'bonus_ids'))


# 12.2.0.71371 的 CraftingData → SpellEffect(288) → ModifiedCraftingSpellSlot。
# 这批配方同时允许火花槽 401/500 和纹章槽 392。稀有配方 237917 只有 470。
SHADOW_RECIPES = {
    237828, 237834, 237837, 237847, 237850, 239648, 239649, 239656,
    240949, 244569, 244572, 244573, 244576, 244581, 244584, 251513,
}

# 同版 ItemXBonusTree 及 JournalEncounterItem 交叉核对。组 618 的 8/9 阶
# 不可常规升级，须分别具备突破资格或尾王来源，不能套用给组内所有物品。
ELEVATED_MYTH = {268207, 268215, 268265, 270173, 270175, 271093}
S2_REGULAR_MYTH = {268227, 268233, 268247, 268249, 268252, 272246, 272254, 281029}


def upgrade_bonuses(ident, bonuses, variants):
    if ident in SHADOW_RECIPES and {12497, 13751, 13836} <= set(bonuses):
        # 两季火花奖励树的相同 InventoryTypeSlotMask 对应同一槽位。
        # 13852 是旧赛季突破，不随重铸迁移。保留独立的附加效果、属性与插槽。
        replacements = {13751: 14087, 13836: 14089, 14001: 14097, 14004: 14096}
        return [replacements.get(v, v) for v in bonuses if v != 13852]
    if ident in (286483, 286520) and 12889 in bonuses:
        # 两件的 ItemXBonusTree 6333 → 6332，情境 116 直连神话组 630。
        return [12902 if v == 12889 else v for v in bonuses]
    if ident in ELEVATED_MYTH and set(bonuses).intersection({12854, 12856}):
        return [{12854: 13848, 12856: 13848, 13334: 13335}.get(v, v) for v in bonuses]
    if 12897 in bonuses and any(r['upgrade_track'] == 'myth' and 13335 in r['bonus_ids'] for r in variants):
        return [{12897: 12902, 13334: 13335}.get(v, v) for v in bonuses]
    return bonuses


def item_level(ident, bonuses, rows, baseline):
    for row in sorted(rows, key=lambda r: -r['item_level']):
        level, key = row['item_level'], row['variant_key']
        if row['upgrade_track'] == 'fabled':
            if level != 389 or sorted(row['bonus_ids']) != sorted(bonuses) or 13955 not in bonuses:
                raise ValueError(f'{ident} 异闻形态与已审变体不符')
            return level, key, True
        if key == 'ptr2-tooltip:389' and level == 389 and 13955 in bonuses:
            return level, key + '+13955', True
        if row['upgrade_track'] == 'myth' and row['track_max_rank'] == row['track_rank'] > 0:
            return level, key, True
    if ident in SHADOW_RECIPES and {14087, 14089, 12497} <= set(bonuses):
        if 13852 in bonuses:
            raise ValueError(f'{ident} 暗影制造不能沿用旧赛季突破')
        return 376, 'S3 神话制造 14087/14089+12497', True
    if ident == 237917 and {14088, 12497} <= set(bonuses):
        return 337, 'S3 老兵制造 14088+12497', True
    if 12902 in bonuses:
        return 380, 'S3 神话 630 组 6/6 12902', True
    if 13848 in bonuses and (ident in ELEVATED_MYTH or ident == 271510):
        return 344, 'S2 神话 618 组特殊 9 阶 13848', True
    if 12856 in bonuses and ident in (270165, 281215):
        return 341, 'S2 非尾王饰品 618 组突破 8 阶 12856', True
    if 12854 in bonuses and ident in S2_REGULAR_MYTH:
        return 334, 'S2 非突破槽位 618 组 6/6 12854', True
    if ident == 249374 and 12806 in bonuses:
        return 289, 'S1 奇美鲁斯腰带 5725→5742→612 组 6/6 12806', True
    return baseline, '同物品无可证实的 S3 上限，沿用原模拟基线', False


def upgrade_gear(content, rows):
    variants = defaultdict(list)
    for row in rows:
        variants[row['item__item_id']].append(row)
    slots = _equipment_slots(content)
    audit, output = {}, []
    for line in content.splitlines(keepends=True):
        key, _, values = _parse_line(line.partition('#')[0])
        slot = EQUIPMENT_SLOT_ALIASES.get(key, key)
        if slot in slots:
            ident, old = slots[slot]
            if slot in audit or not old:
                raise ValueError(f'{slot} 重复或缺装等')
            original = [int(v) for v in values.get('bonus_id', '').split('/') if v]
            bonuses = upgrade_bonuses(ident, original, variants[ident])
            level, source, proven = item_level(ident, bonuses, variants[ident], old)
            if bonuses != original:
                line = line.replace(values['bonus_id'], '/'.join(map(str, bonuses)), 1)
            audit[slot] = dict(id=ident, old=old, ilevel=level, source=source, cap_verified=proven,
                               old_bonus=original, bonus=bonuses)
            line = re.sub(r'(?i)(,\s*ilevel\s*=\s*)\d+', rf'\g<1>{level}', line, count=1)
        output.append(line)
    return ''.join(output), audit


def ranking_batch(specs):
    index = load_ptr_spec_index()
    config = selection.get_ptr_mplus_config(persist=False)
    provider = resolve_ptr_talent_provider()
    if (not index or index['branch'] != 'ptr' or index['zone_id'] != config.zone_id or not provider
            or provider.resolved_version.branch != 'ptr'
            or not provider.resolved_version.current_build.startswith('12.2.')):
        raise ValueError('缺少同批 PTR 榜单或观察构建')
    as_of = datetime.fromisoformat(index['generated_at'])
    ranked = selection.rank_ptr_spec_samples_from_db(config, as_of=as_of)
    for spec in specs:
        identity = _simc_spec_identity(spec)
        summary = load_ptr_spec_summary(*identity)
        if (not summary or datetime.fromisoformat(summary['generated_at']) != as_of
                or summary['zone_id'] != config.zone_id
                or (summary['selected_runs'] and (summary.get('talent_version') or {}).get('current_build')
                    != provider.resolved_version.current_build)):
            raise ValueError(f'{spec} 站内排名与观察构建不同批')
        top = ranked.get(identity, [])[:config.sample_cap_per_spec]
        runs = summary['selected_runs']
        if len(top) != len(runs) or any(
            run['rank'] != rank or any(run[k] != row[k] for k in ('report_code', 'fight_id', 'character_name', 'realm'))
            for rank, (row, run) in enumerate(zip(top, runs), 1)
        ):
            raise ValueError(f'{spec} 站内排名与全榜重放不符，请核实采集批次')
    return config, as_of, provider, ranked


def raw_ranking(cls, name, config, as_of):
    """逐场沿用站内评分，保留同角色在另一英雄树的场次。"""
    pool = PtrMplusSample.objects.select_related('fight').filter(
        class_name=cls, spec_name=name, role=SPEC_ROLE[cls, name],
        fight__zone_id=config.zone_id, fight__fetch_status='fetched', fight__is_timed=True, created_at__lte=as_of,
        fight__keystone_level__gte=config.min_keystone_level,
        fight__encounter_id__in=config.dungeon_timers_json or selection.DEFAULT_PTR_DUNGEON_TIMERS)
    if config.min_item_level is not None:
        pool = pool.filter(item_level__gte=config.min_item_level)
    rows = []
    for sample in pool.iterator():
        group = selection.select_spec_samples(
            [sample], as_of=as_of, min_keystone_level=config.min_keystone_level,
            min_item_level=config.min_item_level, decay_factor=config.decay_factor,
            decay_cap_days=config.decay_cap_days, cutoff_at=config.cutoff_at)
        rows.extend(group.get((cls, name), []))
    return sorted(rows, key=lambda r: (-r['effective_level'], -r['keystone_level'],
                                      as_of - r['fight_started_at'], -r[r['metric']],
                                      r['report_code'], r['fight_id'], r['actor_id']))


def ranked_logs(spec, batch, *, raw=False):
    cls, name = _simc_spec_identity(spec)
    config, as_of, provider, ranked = batch
    rows = raw_ranking(cls, name, config, as_of) if raw else ranked.get((cls, name), [])
    records = [_log_record(row, config) for row in rows]
    facts = enrich_dungeon_records(records, cls, name, require_actor_id=True) if records else []
    decoded = prepare_log_talents(facts, cls, name, provider=provider)
    for rank, (row, fact, parsed) in enumerate(zip(rows, facts, decoded, strict=True), 1):
        ident = row['report_code'], row['fight_id'], row['actor_id']
        record = dict(rank=rank, report=ident[0], fight=ident[1], actor=ident[2], level=row['keystone_level'],
                      effective_level=row['effective_level'], source='去重前' if raw else '全榜',
                      original=fact.get('talent_build_code') or '', code=parsed['talent_build_code'])
        if (row['role'] != SPEC_ROLE[cls, name] or
                (fact.get('report_code'), fact.get('fight_id'), fact.get('wcl_actor_id')) != ident):
            record['reason'] = '同场角色或职责不符'
        elif parsed['_log_talent_status'] != 'ok' or not record['code']:
            record['reason'] = '日志条目不能无损编码 ' + parsed['_log_talent_status']
        else:
            record['entries'] = {int(t['entry_id']): int(t['points']) for t in fact['talents_json'] if t['points']}
        yield record


def verify_entries(expected, raw, nodes, code):
    # 顶峰在日志中可记为其中一个 Entry 的累计阶数；二选一绝不合并。
    remaining = dict(expected)
    states = TalentBuildCodeDecoder.decode_node_states(code, nodes, strict=True)
    if not states:
        raise ValueError('观察码不完整或选择位无效')
    for node in nodes:
        if node.get('tree_type') == 'hero_anchor' and not node.get('apex_entries'):
            state = states.get(_build_node_key(node))
            options = node.get('choice_options') or []
            if state and options and state['is_choice_node']:
                anchor = options[state['choice_selection']]['node_id']
                if anchor in raw:
                    remaining[anchor] = 1
        apex = node.get('apex_entries') or []
        ids = {v['node_id'] for v in apex}
        chosen = ids.intersection(raw)
        if len(chosen) == 1:
            remaining[chosen.pop()] = sum(remaining.pop(i, 0) for i in ids)
    if remaining != raw:
        raise ValueError('日志与观察码的选项或阶数不一致')


def validate_execution(inspector, spec, equipment, code, hero, content, scenes):
    gear = inspector.inspect_gear(equipment, code, force_s3=True)
    if gear['active_4pc_tokens'] != ['midnight_season_3']:
        raise ValueError(f'{spec}/{hero} 原生未激活 S3 四件套')
    expected = _equipment_slots(equipment)
    actual = {k: (v['id'], v['ilevel']) for k, v in gear['slots'].items() if k not in ('shirt', 'tabard')}
    if actual != expected:
        raise ValueError(f'{spec}/{hero} 原生槽位、物品或装等不符 {actual.items() ^ expected.items()}')
    for params in scenes:
        request = dict(params, use_ptr=True, spec=spec)
        options = SimcComposer(None)._resolve_simulation_options(request).value.content
        buffs = [line for line in options.splitlines() if line.startswith(('optimal_raid=', 'override.'))]
        extras = [line for key in params['extra_options'] for line in render_simc_extra_option_lines(key, request)]
        inspector.validate_apl(equipment, code, targets=params['desired_targets'],
                               apl='\n'.join([*buffs, *extras, content]))
    return gear


def supplement_logs(spec, batch, rows):
    for row in sorted((v for v in rows if v['spec'] == spec), key=lambda v: v['rank']):
        if (not row['report'] or not row['source'] or min(row['rank'], row['fight'], row['actor']) < 1
                or not re.fullmatch('[0-9a-f]{64}', row['evidence_sha256'])):
            raise ValueError('补充日志缺少同场坐标、排名或证据')
        entries = dict(row.get('entry_points') or [])
        code = row.get('code') or ''
        result = dict(row, original=code, source='补证：' + row['source'], entries=entries)
        if entries and not code:
            record = dict(talents_json=[dict(entry_id=i, points=n) for i, n in entries.items()])
            code = prepare_log_talents([record], *_simc_spec_identity(spec), provider=batch[2])[0]['talent_build_code']
        result['code'] = code
        yield result


def choose_talents(spec, equipment, talents, apl, scenes, batch, inspector, supplement=()):
    nodes = batch[2].get_decoder_node_list(_simc_spec_identity(spec)[0])
    version = batch[2].resolved_version
    metadata = version.granted_entries_json or {}
    grants = set(metadata.get('specs', {}).get(str(_spec_id(spec)), ()))
    if not grants or metadata.get('build') != version.current_build:
        raise ValueError(f'{spec} 缺少观察构建的赠送条目')
    selected, audit, seen = {}, [], set()
    for logs in (ranked_logs(spec, batch), ranked_logs(spec, batch, raw=True),
                 supplement_logs(spec, batch, supplement)):
        if selected.keys() == talents.keys():
            break
        for row in logs:
            identity = row['report'], row['fight'], row['actor']
            if identity in seen:
                continue
            seen.add(identity)
            audit.append(row)
            if row.get('reason'):
                continue
            try:
                code = row['original'] or row['code']
                if not re.fullmatch(r'[A-Za-z0-9+/]{26,2000}', code):
                    raise ValueError('缺少完整日志天赋码')
                hero, expected = observed_selection(spec, code, nodes)
                if row.get('hero', hero) != hero:
                    raise ValueError('日志标注与实际英雄树不符')
                row['hero'] = hero
                if hero not in talents:
                    raise ValueError('英雄树不属于公开专精')
                if hero in selected:
                    row['reason'] = '该树已有更高名次'
                    continue
                verify_entries(expected, row['entries'] or expected, nodes, code)
                # 12.2 满级的 82 个分配点不含选择器和专精赠点。
                if not grants <= expected.keys() or sum(expected.values()) != 82 + len(grants):
                    raise ValueError('12.2 满级日志点数或赠点不符')
                try:
                    actual = inspector.inspect_talent(spec, equipment, code)
                except ValueError as exc:
                    row['direct_error'] = str(exc)
                    actual = None
                if not actual or not selection_matches(actual, hero, expected):
                    code = inspector.encode(equipment, expected)
                    actual = inspector.inspect_talent(spec, equipment, code)
                    row['remapped'] = True
                if not selection_matches(actual, hero, expected):
                    raise ValueError('原生回读与观察码不等价')
                content = apl.content_for_talent(talents[hero].talent)
                gear = validate_execution(inspector, spec, equipment, code, hero, content, scenes)
            except ValueError as exc:
                row['reason'] = str(exc)
                continue
            selected[hero] = dict(code=code, rank=row['rank'], source=row['source'], gear=gear,
                                  ranks=actual['ranks'], apl_sha256=digest(content))
            if selected.keys() == talents.keys():
                break
    for hero, talent in talents.items():
        if hero in selected:
            continue
        actual = inspector.inspect_talent(spec, equipment, talent.talent)
        if actual['hero_id'] != hero:
            raise ValueError(f'{spec} 保留码与原树不符')
        content = apl.content_for_talent(talent.talent)
        gear = validate_execution(inspector, spec, equipment, talent.talent, hero, content, scenes)
        selected[hero] = dict(code=talent.talent, rank=None, source='缺样保留', gear=gear,
                              ranks=actual['ranks'], apl_sha256=digest(content))
    return selected, audit


def bind_verified(apl, talents, selected):
    """仅迁移已验证串的索引，保留逐树正文与验证顺序。"""
    scope = apl._ptr_hero_coverage()
    hashes = scope['verified_talent_hashes']
    variants = scope.get('talent_content_variants', {})
    for hero, row in talents.items():
        target = selected[hero]
        old, new = digest(row.talent.strip()), digest(target['code'].strip())
        if digest(apl.content_for_talent(row.talent)) != target['apl_sha256']:
            raise ValueError('原分树 APL 已变化')
        if old != new:
            if new in hashes or new in variants:
                raise ValueError('新天赋与已有绑定冲突')
            hashes[hashes.index(old)] = new
            if old in variants:
                variants[new] = variants.pop(old)
        if (not apl.ptr_prepared_allows_talent(target['code'])
                or digest(apl.content_for_talent(target['code'])) != target['apl_sha256']):
            raise ValueError('新分树 APL 绑定失效')

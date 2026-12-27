"""把已选中的 12.2 PTR 战斗事实恢复为可执行的 SimC 资源。"""

import re
from hashlib import sha256
import subprocess
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from django.db import transaction

from botend.constants.wow import RACE_CN, SPEC_ROLE
from botend.models import SimcProfile, SimcTalentString
from botend.services.simc_resource_names import spec_title
from botend.services.log_talent_analysis import prepare_log_talents
from botend.services.ptr_mplus_selection import get_ptr_mplus_config, select_all_spec_samples_from_db
from botend.services.ptr_mplus_spec_stats import _enrich_ptr_logs, _log_record, resolve_ptr_talent_provider
from botend.services.simc_hero_talents import HeroTalentAnalysisError, resolve_hero_talent_names
from botend.services.simc_player_config import (
    canonical_simc_profile_key, normalize_battlenet_class_name, simc_spec_slug, validate_player_baseline,
)
from botend.services.wcl_combatant_snapshot import WCL_SLOTS


_RACE_ALIASES = {
    'scourge': 'undead', 'dracthyr': 'dracthyr_alliance', 'earthen': 'earthen_alliance',
    'haranir': 'haranir_alliance',
}
_RACES = {
    **{name: _RACE_ALIASES.get(name, name) for name in (
        re.sub(r'[^a-z0-9_]', '', raw.casefold().replace(' ', '_')) for raw in RACE_CN
    )},
    **{f'{race}_{faction}': f'{race}_{faction}' for race in ('dracthyr', 'earthen', 'haranir', 'pandaren')
       for faction in ('alliance', 'horde')},
    **_RACE_ALIASES,
}
_CONSUMABLE_KEYS = ('flask', 'potion', 'food', 'augmentation', 'temporary_enchant')
# WCL 的观测值是法术编号；一条饱餐记录可能对应数种料理，只映射能确认的品种。
_OBSERVED_TOKENS = {
    'flask': {
        1235057: 'flask_of_thalassian_resistance_2', 1235108: 'flask_of_the_magisters_2',
        1235110: 'flask_of_the_blood_knights_2', 1235111: 'flask_of_the_shattered_sun_2',
    },
    'potion': {
        1236616: 'lights_potential_2', 1236994: 'potion_of_recklessness_2',
        1236998: 'draught_of_rampant_abandon_2', 1295132: 'liquid_luster',
    },
    'food': {1233400: 'bloodthistle_wrapped_cutlets', 1233726: 'bloodthistle_wrapped_cutlets'},
    'augmentation': {1264426: 'void_touched'},
}
_WEAPON_TOKENS = {8051: 'thalassian_phoenix_oil_1', 8052: 'thalassian_phoenix_oil_2'}
_MELEE_SPECS = {'feral', 'enhancement', 'windwalker', 'retribution', 'survival', 'havoc'}


def _positive_id(value):
    if isinstance(value, dict):
        value = value.get('id')
    if isinstance(value, (int, str)) and str(value).isascii() and str(value).isdigit():
        return int(value) or None
    return None


def _gear_by_slot(gear):
    slots = {}
    for index, item in enumerate(gear):
        if not isinstance(item, dict) or not _positive_id(item.get('id')):
            continue
        slot = item.get('slot', index)
        if type(slot) is int and 0 <= slot < len(WCL_SLOTS):
            slot = WCL_SLOTS[slot]
        if slot in WCL_SLOTS:
            slots.setdefault(slot, item)
    return slots


def _observed_consumables(observed, gear, baseline):
    values = {key: baseline[key] for key in _CONSUMABLE_KEYS if baseline.get(key)}
    for key, tokens in _OBSERVED_TOKENS.items():
        counts = Counter(token for ident in observed.get(key) or ()
                         if (token := tokens.get(_positive_id(ident))))
        if counts:
            values[key] = counts.most_common(1)[0][0]
    oils = []
    for slot in ('main_hand', 'off_hand'):
        token = _WEAPON_TOKENS.get(_positive_id(gear.get(slot, {}).get('temporaryEnchant')))
        if token:
            oils.append(f'{slot}:{token}')
    if oils:
        values['temporary_enchant'] = '/'.join(oils)
    return values


def observed_wcl_race_token(value):
    race_name = str(value or '').strip()
    race_name = next((name for name, label in RACE_CN.items() if label == race_name), race_name)
    return _RACES.get(re.sub(r'[^a-z0-9_]', '', race_name.casefold().replace(' ', '_')))


def serialize_wcl_actor(record, class_name, spec_name, baseline_equipment=''):
    """保留日志装备的上下文 ID，同时使用同专精 PTR 基线补齐缺项。"""
    actor = normalize_battlenet_class_name(class_name)
    spec = simc_spec_slug(spec_name)
    baseline = {key.strip(): value.strip() for key, _, value in
                (line.partition('=') for line in baseline_equipment.splitlines())}
    default_race = {'demonhunter': 'blood_elf', 'druid': 'night_elf', 'evoker': 'dracthyr_alliance',
                    'shaman': 'orc'}.get(actor, 'human')
    race = observed_wcl_race_token(record.get('race')) or _RACES.get(baseline.get('race')) or default_race
    role = {'tank': 'tank', 'healer': 'heal'}.get(SPEC_ROLE.get((class_name, spec_name)))
    if not role:
        melee = actor in ('warrior', 'deathknight', 'rogue') or spec in _MELEE_SPECS
        role = 'attack' if melee else 'spell'
    level = _positive_id(record.get('level')) or 90
    lines = [f'{actor}="PTR_WCL_{spec}"', f'level={level}', f'race={race}', f'role={role}', f'spec={spec}']
    gear = _gear_by_slot(record.get('gear_json') or ())
    consumables = _observed_consumables(record.get('consumables') or {}, gear, baseline)
    lines.extend(f'{key}={value}' for key, value in consumables.items())
    for slot in WCL_SLOTS:
        item = gear.get(slot)
        if not item:
            continue
        options = [f'id={_positive_id(item["id"])}']
        for field, option in (('itemLevel', 'ilevel'), ('permanentEnchant', 'enchant_id')):
            if ident := _positive_id(item.get(field)):
                options.append(f'{option}={ident}')
        for field, option in (('bonusIDs', 'bonus_id'), ('gems', 'gem_id')):
            ids = [str(ident) for raw in item.get(field) or () if (ident := _positive_id(raw))]
            if ids:
                options.append(f'{option}={"/".join(ids)}')
        # SimC 的选项名为复数，WCL 槽位名为单数。
        simc_slot = {'shoulder': 'shoulders', 'wrist': 'wrists'}.get(slot, slot)
        lines.append(f'{simc_slot}=,{",".join(options)}')
    return validate_player_baseline('\n'.join(lines))


def validate_with_simc(binary_path, actor_text, talent_code='', *, game_build=None, apl='', targets=1):
    """实跑一次，仅接受二进制确认其使用 12.2 PTR 的结果。"""
    input_text = 'ptr=1\nstrict_parsing=1\niterations=1\nthreads=1\nmax_time=1\nitem_db_source=local\n'
    if game_build:
        input_text += f'fixed_time=1\nvary_combat_length=0\ndesired_targets={int(targets)}\n'
    input_text += actor_text + '\n'
    if talent_code:
        input_text += f'talents={talent_code}\n'
    if apl:
        input_text += apl.rstrip() + '\n'
    with TemporaryDirectory(prefix='lmonitor-simc-ptr-') as directory:
        profile = Path(directory) / 'profile.simc'
        profile.write_text(input_text, encoding='utf-8')
        try:
            result = subprocess.run([str(Path(binary_path).resolve()), f'input={profile}'],
                                    cwd=directory, capture_output=True, encoding='utf-8',
                                    errors='replace', timeout=60)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f'SimC 校验无法完成：{exc}') from exc
    output = result.stdout + '\n' + result.stderr
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise ValueError(f'SimC 退出码 {result.returncode}：{detail[-500:]}')
    version = re.search(r'World of Warcraft\s+(12\.2\.\d+\.\d+)\s+PTR\b', output)
    if not version:
        raise ValueError('SimC 未确认使用 12.2 PTR 数据')
    if game_build and version.group(1) != game_build:
        raise ValueError(f'SimC PTR 构建 {version.group(1)} 与目标 {game_build} 不符')


def _recover_spec(records, class_name, spec_name, spec_key, baseline, provider, max_talents):
    gear_rows = sorted(
        records, key=lambda row: (
            len(_gear_by_slot(row.get('gear_json') or ()).keys() - {'shirt', 'tabard'}),
            row['selection_score'],
        ), reverse=True,
    )
    actor_text = ''
    for row in gear_rows:
        try:
            actor_text = serialize_wcl_actor(row, class_name, spec_name, baseline)
        except ValueError:
            continue
        break
    talents = []
    if provider is not None:
        prepared = prepare_log_talents(records, class_name, spec_name, provider=provider, encode_builds=True)
        counts = Counter(row['talent_build_code'] for row in prepared if row.get('talent_build_code'))
        for code, _ in counts.most_common(max_talents):
            try:
                heroes = resolve_hero_talent_names(code, spec_key, use_ptr=True)
            except HeroTalentAnalysisError:
                heroes = []
            talents.append((code, heroes))
    return actor_text, talents


def recover_ptr_profiles(*, specs=(), max_talents_per_spec=2, min_samples=1, dry_run=False, validate=None):
    config = get_ptr_mplus_config(persist=False)
    selected = select_all_spec_samples_from_db(config)
    provider = resolve_ptr_talent_provider()
    if provider and not (provider.resolved_version.current_build or '').startswith('12.2.'):
        provider = None
    baselines = dict(SimcProfile.objects.filter(
        user_id__isnull=True, is_active=True, use_ptr=True, source=SimcProfile.SOURCE_SIMC_UPSTREAM,
    ).values_list('spec', 'player_equipment'))
    found = set()
    report = {'profiles': 0, 'talents': 0, 'skipped': {}, 'validation_failures': {}}
    for (class_name, spec_name), rows in selected.items():
        spec_key = canonical_simc_profile_key(simc_spec_slug(spec_name), class_name)
        if not spec_key or (specs and spec_key not in specs):
            continue
        found.add(spec_key)
        records = [_log_record(row, config) for row in rows]
        enriched = _enrich_ptr_logs(records, class_name, spec_name)
        matched = [dict(log, selection_score=row['selection_score']) for log, row in zip(enriched, rows)
                   if log.get('wcl_actor_id') == row['actor_id']
                   and (log.get('gear_json') or log.get('talents_json'))]
        if len(matched) < min_samples:
            report['skipped'][spec_key] = f'已匹配战斗成员的样本 {len(matched)} 场，至少需要 {min_samples} 场'
            continue
        actor, talents = _recover_spec(matched, class_name, spec_name, spec_key,
                                       baselines.get(spec_key, ''), provider, max_talents_per_spec)
        if not actor or not talents:
            reasons = []
            if not actor:
                reasons.append('日志缺少可用的装备组合')
            if not talents:
                reasons.append('缺少可编码的 PTR 天赋' if provider else '缺少可用的 12.2 PTR 天赋版本')
            report['skipped'][spec_key] = '，'.join(reasons)
        if validate:
            if not actor:
                continue
            try:
                for code in [code for code, _ in talents] or ['']:
                    validate(actor, code)
            except ValueError as exc:
                report['validation_failures'][spec_key] = str(exc)
                continue
        if not dry_run:
            _save_recovery(spec_key, normalize_battlenet_class_name(class_name), actor, talents)
        report['profiles'] += bool(actor)
        report['talents'] += len(talents)
    for spec_key in sorted(set(specs) - found):
        report['skipped'][spec_key] = '没有符合条件的 PTR 样本'
    return report


@transaction.atomic
def _save_recovery(spec_key, class_name, actor, talents):
    key = f'wcl_ptr:{spec_key}'
    if actor:
        SimcProfile.objects.update_or_create(
            system_key=key, user_id=None, source=SimcProfile.SOURCE_WCL,
            defaults={'spec': spec_key, 'class_name': class_name, 'version': '12.2', 'profile_set': 'MID3',
                      'use_ptr': True, 'name': spec_title(spec_key, True) + ' · 日志',
                      'player_equipment': actor, 'talent': '', 'is_active': True,
                      'player_config_mode': 'manual_equipment'},
        )
    if talents:
        # 排名只反映本次取样，不可用作长期身份。复用已有同码，历史项留给原绑定。
        existing = SimcTalentString.objects.select_for_update().filter(
            system_key__startswith=f'{key}:', owner_user_id=None, is_system=True, spec=spec_key)
        for code, heroes in talents:
            current = existing.filter(talent=code).order_by('-is_active', 'pk').first()
            if current and current.talent == code:
                continue
            hero_label = ' / '.join(heroes) or '构筑'
            SimcTalentString.objects.create(
                system_key=f'{key}:{sha256(code.encode()).hexdigest()}', owner_user_id=None,
                is_system=True, spec=spec_key, talent=code, hero_talent_names=heroes, use_ptr=True,
                name=f'{hero_label} · WCL 实战 · 通用', is_active=True, is_selectable=True)

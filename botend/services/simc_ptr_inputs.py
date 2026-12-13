"""以同构建证据准备可独立验收的 PTR 模拟输入。"""

from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import PurePosixPath
import re
from statistics import median
import subprocess

from django.db import transaction
from django.utils import timezone

from botend.constants.hero_talents import hero_subtree_name_by_id, hero_subtree_name_zh
from botend.constants.simc_specs import SIMC_KNOWN_SPECS
from botend.constants.wow import CLASS_CN, SPEC_CN, SPEC_ROLE
from botend.models import PtrMplusSample, SimcApl, SimcProfile, SimcTalentString, WowTalentVersion
from botend.services.simc_apl.from_skill_damage import build_apl
from botend.services.simc_hero_talents import _simc_spec_identity
from botend.services.log_talent_analysis import prepare_log_talents
from botend.services.ptr_mplus_selection import _sample_entry, get_ptr_mplus_config
from botend.services.ptr_mplus_spec_stats import _enrich_ptr_logs, _log_record
from botend.services.simc_player_config import canonical_simc_profile_key, validate_default_player_baseline
from botend.services.simc_skill_actor_page import ActorDocumentParser, ActorPageError
from botend.services.simc_skill_snapshot_storage import SkillSnapshotActorStorage
from botend.services.simc_wcl_profile_recovery import serialize_wcl_actor
from botend.wow.talents.build_code import TalentBuildCodeDecoder
from botend.wow.talents.metadata import TalentMetadataProvider
from botend.wow.talents.service import TalentBuildCodeService


SOURCE = SimcProfile.SOURCE_PTR_PREPARED
PREFIX = SimcTalentString.PTR_PREPARED_PREFIX
ALL_SPECS = tuple(sorted(f'{cls}_{spec}' for cls, specs in SIMC_KNOWN_SPECS.items() for spec in specs))
MIN_GEAR_SAMPLES = 3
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
            content = _equipment(spec, gear)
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


def _equipment(spec, content, *, exact_build=True):
    lines = []
    for line in validate_default_player_baseline(spec, content).splitlines():
        key = line.partition('=')[0].strip().lower()
        if not line.strip() or line.lstrip().startswith('#') or key in {
                'server', 'realm', 'region', 'talents', 'talent', 'omnium_talents'}:
            continue
        if key == spec.split('_', 1)[0]:
            line = f'{key}="PTR_{spec}"'
        if not exact_build:
            # 赛季观察只重用装备身份，具体装等由目标 SimC 的本地数据计算。
            line = re.sub(r',\s*ilevel\s*=[^,]*', '', line, flags=re.I)
        lines.append(line.strip())
    return '\n'.join(lines)


def _observed_profiles(spec, samples, source):
    groups = defaultdict(list)
    for row in samples:
        if not isinstance(row.get('equipment'), str):
            continue
        try:
            equipment = _equipment(spec, row['equipment'], exact_build=row['exact_build'])
        except ValueError:
            continue
        groups[equipment].append(row)
    coverage = sum(map(len, groups.values()))

    def rank(rows):
        percentiles = [row['role_percentile'] for row in rows if row['role_percentile'] is not None]
        return median(percentiles) if len(percentiles) == len(rows) else None

    use_rank = all(rank(rows) is not None for rows in groups.values())
    if coverage >= MIN_GEAR_SAMPLES:
        for content, rows in sorted(groups.items(), key=lambda pair: (-(rank(pair[1]) if use_rank else 0),
                                                                     -len(pair[1]), pair[0])):
            decision = '同职责百分位中位数，其次样本支持度' if use_rank else '装备支持度，缺治疗或生存评价指标'
            if source == 'mplus_support':
                decision = '同职责大秘境装备支持度，未验证团本单体表现'
            yield {'content': content, 'source': source, 'samples': len(rows),
                   'exact_build_samples': sum(row['exact_build'] for row in rows),
                   'comparable_samples': coverage, 'median_role_percentile': rank(rows) if use_rank else None,
                   'decision': decision}


def _profile_choices(spec, raid, native, native_git, mplus):
    yield from _observed_profiles(spec, raid, 'raid_single_target')
    if native:
        try:
            content = _equipment(spec, native.player_equipment)
        except ValueError:
            pass
        else:
            yield {'content': content, 'source': 'simc_ptr_mid3', 'samples': 0,
                   'decision': '同修订原生配装，缺少足够可用的单体观察，无法据日志比较优劣'}
    if native_git:
        choice = native_git[0]
        yield {'content': choice['content'], 'source': 'simc_ptr_mid3', 'source_path': choice['path'],
               'samples': 0, 'decision': '同修订 MID3 源文件，无法据日志比较单体配装效果'}
    yield from _observed_profiles(spec, mplus, 'mplus_support')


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
        item = {'exact_build': False, 'role_percentile': None, 'talent': row.get('talent_build_code')}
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
    for choice in choices:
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
        profile = _select(_profile_choices(spec, samples, native.get(key), native_rows, mplus),
                          (lambda choice: validate(choice['content'])) if validate else None,
                          missing='无同修订 MID3 完整装备，团本或大秘境有效装备观察均不足三份')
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
            apl = {'content': content, 'validation': 'pending'}
            if validate and profile.get('content') and len(hero_ids) == 2 and all(
                    talent['validation'] == 'passed' for talent in talents):
                for talent in talents:
                    for targets in (1, 5):
                        validate(profile['content'], talent['code'], apl=content, targets=targets)
                apl['validation'] = 'passed'
            elif validate:
                apl['reason'] = '缺少已校验装备或两棵英雄树的有效天赋，无法完整验证循环'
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
            _write(SimcProfile, {'system_key': PREFIX + spec}, {'source': SOURCE, 'user_id': None, 'use_ptr': True}, {
                'name': title + ' 配装', 'class_name': class_name, 'spec': spec, 'version': '12.2',
                'profile_set': 'PTR_RAID', 'player_equipment': profile['content'], 'sync_version': revision,
                'player_config_mode': 'manual_equipment', 'is_active': True,
            })
        saved_apl = None
        if apl['validation'] == 'passed':
            lookup = {'active_unique_key': f'system:global:{SOURCE}:{spec}'}
            content = apl['content']
            digest = sha256(content.encode()).hexdigest()
            saved_apl, updated = _write(SimcApl, lookup, {'source': SOURCE, 'owner_user_id': None, 'is_system': True}, {
                'name': title + ' 归一化 APL', 'class_name': class_name, 'spec': spec, 'content': content,
                'is_active': True, 'is_selectable': True, 'sync_version': revision,
                'validated_content_hash': digest, 'validation_revision': revision, 'validation_game_build': build,
                'validation_status': SimcApl.VALIDATION_VALID, 'validation_diagnostics': [], 'validation_stale_reason': '',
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
                'default_apl_id': saved_apl.pk if saved_apl else None,
            })
            SimcTalentString.objects.filter(
                system_key__startswith=PREFIX, system_key__endswith=f':{spec}:{talent["hero_id"]}',
                owner_user_id__isnull=True, is_system=True, is_active=True,
            ).exclude(**lookup).update(is_active=False, is_selectable=False)

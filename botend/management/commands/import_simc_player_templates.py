"""Import sanitized per-spec player baselines from a SimC profile set."""
import os
import re

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from botend.constants.simc_specs import (
    SIMC_KNOWN_SPECS as KNOWN_SPECS,
    SIMC_REQUIRED_PROFILE_SPECS as REQUIRED_PROFILE_SPECS,
)
from botend.models import SimcProfile, SimcTalentString, SimcReferenceSimulationConfig
from botend.services.simc_resource_names import spec_title
from botend.services.simc_player_config import validate_default_player_baseline, validate_player_baseline
from botend.services.simc_hero_talents import resolve_hero_talent_names


DEFAULT_SOURCE_DIR = '/home/lighthouse/simc/profiles/MID1'
PROFILE_VERSIONS = {'MID1': '12.0', 'MID2': '12.1', 'MID3': '12.2'}
CLASS_NAMES = sorted(KNOWN_SPECS, key=len, reverse=True)
ALLOWED_SCALARS = {
    'level', 'race', 'region', 'server', 'realm', 'role', 'position', 'professions',
    'spec', 'talents', 'talent', 'omnium_talents', 'flask', 'food', 'potion',
    'augmentation', 'temporary_enchant', 'gear_strength', 'gear_crit', 'gear_haste',
    'gear_mastery', 'gear_versatility', 'gear_crit_rating', 'gear_haste_rating',
    'gear_mastery_rating', 'gear_versatility_rating',
}
EQUIPMENT = {
    'head', 'neck', 'shoulder', 'shoulders', 'back', 'chest', 'shirt', 'tabard',
    'wrist', 'wrists', 'hands', 'waist', 'legs', 'feet', 'finger1', 'finger2',
    'trinket1', 'trinket2', 'main_hand', 'off_hand',
}


class Command(BaseCommand):
    help = '从 SimC profiles 导入每个专精的默认玩家装备模板'

    def add_arguments(self, parser):
        parser.add_argument('--source-dir', default=DEFAULT_SOURCE_DIR)
        parser.add_argument('--sync-version', default='')
        parser.add_argument('--profile-set', default='', help='上游 Profile 集合，如 MID1/MID2/MID3')
        parser.add_argument('--fallback-source-dir', action='append', help='按优先级重复指定回退目录')
        parser.add_argument('--fallback-profile-set', action='append', help='按相同顺序指定各回退目录的 Profile 集合')
        parser.add_argument('--profile-version', default='', help='Profile 游戏版本，如 12.0/12.1/12.2')
        parser.add_argument('--use-ptr', action='store_true', help='将本次导入的 Profile 显式标记为 PTR')
        parser.add_argument('--dry-run', action='store_true')

    @staticmethod
    def _parse_filename(filename, profile_set='MID1'):
        """Accept exactly <profile_set>_Class_Spec.simc; hero suffixes cannot alias base specs."""
        normalized = filename.lower()
        prefix = str(profile_set or 'MID1').lower()
        class_tokens = {
            'deathknight': 'death_knight', 'demonhunter': 'demon_hunter',
        }
        for class_name, specs in KNOWN_SPECS.items():
            class_token = class_tokens.get(class_name, class_name)
            for spec in sorted(specs, key=len, reverse=True):
                if normalized == f'{prefix}_{class_token}_{spec}.simc':
                    return class_name, spec
        return None

    @staticmethod
    def _normalize_equipment_line(line):
        key, sep, raw_value = line.partition('=')
        if not sep or key.strip().lower() not in EQUIPMENT:
            return line
        match = re.fullmatch(r'\s*(\d+)\s*(,.*)?', raw_value)
        if not match:
            return line
        suffix = match.group(2) or ''
        return f'{key.strip()}=,id={match.group(1)}{suffix}'

    @staticmethod
    def _extract_baseline(content):
        lines = []
        actor_seen = False
        for raw in str(content or '').splitlines():
            line = raw.strip()
            if not line or line.startswith('#'):
                continue
            key, sep, _ = line.partition('=')
            if not sep:
                continue
            key = key.strip().lower()
            if key in CLASS_NAMES:
                if actor_seen:
                    raise ValueError('包含多个玩家 actor')
                actor_seen = True
                lines.append(line)
            elif key in ALLOWED_SCALARS or key in EQUIPMENT:
                lines.append(Command._normalize_equipment_line(line))
        return validate_player_baseline('\n'.join(lines))

    @staticmethod
    def _split_profile_and_talent(baseline):
        talent = ''
        profile_lines = []
        for line in str(baseline or '').splitlines():
            key, sep, value = line.partition('=')
            normalized_key = key.strip().lower()
            if sep and normalized_key in {'talents', 'talent', 'omnium_talents'}:
                candidate = value.strip()
                if candidate and not talent:
                    talent = candidate
                continue
            profile_lines.append(line)
        if not talent:
            raise ValueError('缺少独立天赋字符串')
        return '\n'.join(profile_lines), talent

    @staticmethod
    def _fallback_values(value):
        # 命令行可重复传参，既有 call_command 调用仍传单值。
        values = value if isinstance(value, (list, tuple)) else [value]
        if len(values) == 1 and not str(values[0] or '').strip():
            return []
        return values

    def handle(self, *args, **options):
        source_dir = options['source_dir']
        profile_set = str(options.get('profile_set') or 'MID1').upper()
        if profile_set not in PROFILE_VERSIONS:
            raise CommandError(f'不支持的 Profile 集合: {profile_set}')
        use_ptr = bool(options.get('use_ptr', False))
        profile_version = str(options.get('profile_version') or PROFILE_VERSIONS[profile_set])
        profile_sources = []
        primary_available = os.path.isdir(source_dir)
        if primary_available:
            profile_sources.append((source_dir, profile_set, profile_version))

        directories = self._fallback_values(options.get('fallback_source_dir'))
        sets = self._fallback_values(options.get('fallback_profile_set'))
        if len(directories) == 1 and not sets:
            sets = ['MID1']
        if directories and len(directories) != len(sets):
            raise CommandError('回退目录与 Profile 集合必须逐一对应')
        for directory, name in zip(directories, sets):
            directory = str(directory).strip()
            name = str(name or 'MID1').upper()
            if name not in PROFILE_VERSIONS:
                raise CommandError(f'不支持的回退 Profile 集合: {name}')
            if not os.path.isdir(directory):
                if not use_ptr:
                    raise CommandError(f'回退 Profile 目录不存在: {directory}')
                self.stderr.write(self.style.WARNING(f'跳过不存在的 {name} 回退目录：{directory}'))
                continue
            profile_sources.append((directory, name, PROFILE_VERSIONS[name]))
        if not profile_sources:
            raise CommandError(f'Profile 目录不存在: {source_dir}')
        if not primary_available:
            self.stderr.write(self.style.WARNING(f'{profile_set} 的 Profile 目录不存在，使用 {profile_sources[0][1]}'))
        key_prefix = 'simc_upstream:ptr:' if use_ptr else 'simc_upstream:'
        imported = skipped = errors = 0
        validated = []
        seen = set()
        for current_source_dir, current_profile_set, current_profile_version in profile_sources:
            for filename in sorted(os.listdir(current_source_dir)):
                parsed = self._parse_filename(filename, current_profile_set)
                if not parsed:
                    if filename.lower().endswith('.simc'):
                        skipped += 1
                    continue
                class_name, spec = parsed
                if parsed in seen:
                    skipped += 1
                    continue
                try:
                    with open(os.path.join(current_source_dir, filename), encoding='utf-8') as source:
                        baseline = self._extract_baseline(source.read())
                    baseline = validate_default_player_baseline(f'{class_name}_{spec}', baseline)
                    profile_baseline, talent_string = self._split_profile_and_talent(baseline)
                except (OSError, ValueError) as exc:
                    errors += 1
                    self.stderr.write(self.style.ERROR(f'{filename}: {exc}'))
                    continue
                hero_talent_names = self._resolve_hero_talent_names(
                    talent_string,
                    f'{class_name}_{spec}',
                    use_ptr=use_ptr,
                    filename=filename,
                )
                seen.add(parsed)
                spec_key = f'{class_name}_{spec}'
                validated.append((
                    spec_key, class_name, profile_baseline, talent_string,
                    current_profile_set, current_profile_version, hero_talent_names,
                ))
                if options['dry_run']:
                    self.stdout.write(f'[DRY] {spec_key}: {len(baseline.splitlines())} 行')
                imported += 1
        missing_specs = REQUIRED_PROFILE_SPECS - seen
        if missing_specs:
            missing = ', '.join(f'{class_name}_{spec}' for class_name, spec in sorted(missing_specs))
            errors += len(missing_specs)
            self.stderr.write(f'缺少专精基线: {missing}')
        if not options['dry_run'] and errors == 0:
            with transaction.atomic():
                active_system_keys = {
                    f'{key_prefix}{spec_key}' for spec_key, *_rest in validated
                }
                retired_profiles = SimcProfile.objects.filter(
                    user_id__isnull=True,
                    source=SimcProfile.SOURCE_SIMC_UPSTREAM,
                    system_key__startswith=key_prefix,
                    is_active=True,
                    use_ptr=use_ptr,
                ).exclude(system_key__in=active_system_keys)
                retired_talents = SimcTalentString.objects.filter(
                    owner_user_id__isnull=True,
                    is_system=True,
                    system_key__startswith=key_prefix,
                ).exclude(system_key__in=active_system_keys).filter(Q(is_active=True) | Q(is_selectable=True))
                if use_ptr:
                    # 历史上游码仍供已保存的显式选择使用。
                    retired_talents = retired_talents.exclude(system_key__contains=':archive:').exclude(
                        simcreferencepublication__use_ptr=True)
                if not use_ptr:
                    retired_profiles = retired_profiles.exclude(system_key__startswith='simc_upstream:ptr:')
                    retired_talents = retired_talents.exclude(system_key__startswith='simc_upstream:ptr:')
                # Freeze affected references before these bulk updates change the filters.
                ranking_config_ids = list(SimcReferenceSimulationConfig.objects.filter(
                    Q(simulations__profile_id__in=retired_profiles.values('pk')) |
                    Q(simulations__talent_id__in=retired_talents.values('pk')),
                ).order_by().values_list('pk', flat=True).distinct())
                retired_profiles.update(is_active=False, system_key=None)
                retired_talents.update(is_active=False, is_selectable=False)
                if ranking_config_ids:
                    from botend.services.simc_reference_ranking_index import invalidate_configs
                    invalidate_configs(ranking_config_ids)
                for (
                    spec_key, class_name, profile_baseline, talent_string,
                    current_profile_set, current_profile_version, hero_talent_names,
                ) in validated:
                    talent_system_key = f'{key_prefix}{spec_key}'
                    existing_talent = SimcTalentString.objects.select_for_update().filter(
                        system_key=talent_system_key,
                    ).first()
                    if existing_talent and (
                        existing_talent.owner_user_id is not None
                        or not existing_talent.is_system
                    ):
                        raise CommandError(
                            f'系统天赋键已被非系统资源占用: {talent_system_key}'
                        )
                    existing_profile = SimcProfile.objects.select_for_update().filter(
                        system_key=talent_system_key,
                    ).first()
                    if existing_profile and (
                        existing_profile.user_id is not None
                        or existing_profile.source != SimcProfile.SOURCE_SIMC_UPSTREAM
                        or existing_profile.use_ptr != use_ptr
                    ):
                        raise CommandError(
                            f'系统 Profile 键已被不同分支或非上游资源占用: {talent_system_key}'
                        )
                    SimcProfile.objects.update_or_create(
                        system_key=talent_system_key,
                        defaults={
                            'user_id': None,
                            'source': SimcProfile.SOURCE_SIMC_UPSTREAM,
                            'name': f'{spec_title(spec_key, use_ptr)} · {current_profile_set}',
                            'class_name': class_name,
                            'version': current_profile_version,
                            'profile_set': current_profile_set,
                            'spec': spec_key,
                            'player_config_mode': 'manual_equipment',
                            'use_ptr': use_ptr,
                            'player_equipment': profile_baseline,
                            'talent': '',
                            'gear_strength': None,
                            'gear_crit': None,
                            'gear_haste': None,
                            'gear_mastery': None,
                            'gear_versatility': None,
                            'sync_version': options['sync_version'],
                            'is_active': True,
                        },
                    )
                    if use_ptr and existing_talent:
                        if existing_talent.spec != spec_key:
                            raise CommandError('PTR 上游天赋专精不一致')
                        if existing_talent.talent == talent_string:
                            continue
                        existing_talent.system_key = f'{talent_system_key}:archive:{existing_talent.pk}'
                        existing_talent.save(update_fields=['system_key'])
                        restored = SimcTalentString.objects.select_for_update().filter(
                            system_key__startswith=f'{talent_system_key}:archive:', is_system=True,
                            owner_user_id=None, spec=spec_key, talent=talent_string, is_active=True,
                            is_selectable=True).first()
                        if restored and restored.talent == talent_string:
                            restored.system_key = talent_system_key
                            restored.save(update_fields=['system_key'])
                            continue
                    SimcTalentString.objects.update_or_create(
                        system_key=talent_system_key,
                        defaults={
                            'owner_user_id': None,
                            'is_system': True,
                            'name': f'{" / ".join(hero_talent_names) or spec_title(spec_key)} · {"PTR " if use_ptr else ""}{current_profile_set}',
                            'spec': spec_key,
                            'talent': talent_string,
                            'hero_talent_names': hero_talent_names,
                            'is_active': True,
                            'is_selectable': True,
                        },
                    )
        action = '预览' if options['dry_run'] else '导入'
        if errors:
            raise CommandError(f'{action}失败: {imported} 成功, {skipped} 跳过, {errors} 错误')
        self.stdout.write(self.style.SUCCESS(f'{action}完成: {imported} 成功, {skipped} 跳过, {errors} 错误'))

    def _resolve_hero_talent_names(self, talent_string, spec_key, *, use_ptr, filename):
        """解析上游天赋字符串对应的英雄天赋树，失败时以空列表落库并提示。"""
        try:
            return resolve_hero_talent_names(
                talent_string,
                spec_key,
                use_ptr=use_ptr,
            )
        except Exception as exc:
            self.stderr.write(self.style.WARNING(
                f'{filename}: 无法解析英雄天赋树，将写入空归属: {exc}'
            ))
            return []

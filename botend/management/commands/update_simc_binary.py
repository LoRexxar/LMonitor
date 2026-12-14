#!/usr/bin/env python
# encoding: utf-8
"""
管理命令：编译/更新服务器端 SimC 二进制
用法：
  python manage.py update_simc_binary                 # 自动保存 tracked 改动 + git pull --rebase + 编译
  python manage.py update_simc_binary --no-pull       # 仅编译（不拉代码）
  python manage.py update_simc_binary --check         # 仅检查版本
  python manage.py update_simc_binary --apply-patches # 有新本地补丁时才编译
  python manage.py update_simc_binary --threads 1     # 降低编译并行度
"""
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import json
import hashlib
from pathlib import Path
from datetime import datetime, timezone as datetime_timezone

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from botend.management.commands.import_simc_player_templates import Command as PlayerTemplateCommand
from botend.models import (SimcApl, SimcBackendBinary,
                           SimcContentTemplate, SimcProfile,
                           WowSpellSnapshotState, WowTalentVersion)
from botend.services.simc_apl.authoritative_validator import RestrictedSimcValidator
from botend.services.simc_apl.publish import content_hash
from botend.services.simc_apl.validation import validate_payload
from botend.services.simc_composer import SimcComposer
from botend.services.simc_player_config import canonical_simc_spec_identity
from botend.services.simc_heavy_job_lock import (
    SimcHeavyJobLockBusy,
    acquire_simc_heavy_job_lock,
)
from botend.services.simc_skill_damage import SimcSkillDamageSnapshotService
from botend.services.simc_build_resources import read_budget, run_build


DEFAULT_SIMC_SOURCE_DIR = '/home/lighthouse/simc'


def order_patch_entries(patch_entries, previous_chain):
    """Keep the persisted patch order and append only genuinely new patches.

    Patch filenames are normally numeric, but a later release can add a patch
    whose filename sorts before an already persisted entry (for example a new
    ``0059`` after an existing ``0059-*``).  The ledger is the authoritative
    order for patches already applied; accepting only exact name+digest matches
    preserves the fail-closed behavior for deletion, rename, or rewrite.
    """
    if not previous_chain:
        return list(patch_entries)

    entries_by_key = {}
    for entry in patch_entries:
        key = (entry['name'], entry['sha256'])
        if key in entries_by_key:
            raise ValueError(f"补丁重复: {entry['name']}")
        entries_by_key[key] = entry

    ordered_previous = []
    previous_keys = set()
    for persisted in previous_chain:
        if not isinstance(persisted, dict):
            raise ValueError('补丁 ledger 条目结构无效')
        key = (persisted.get('name'), persisted.get('sha256'))
        entry = entries_by_key.get(key)
        if entry is None:
            raise ValueError('已应用补丁被删除、改名或改写')
        ordered_previous.append(entry)
        previous_keys.add(key)

    appended = [
        entry for entry in patch_entries
        if (entry['name'], entry['sha256']) not in previous_keys
    ]
    return ordered_previous + appended


class Command(BaseCommand):
    help = '在服务器上编译/更新 SimulationCraft 二进制'

    def add_arguments(self, parser):
        parser.add_argument('--no-pull', action='store_true', help='不执行 git pull，仅编译当前代码')
        parser.add_argument('--check', action='store_true', help='仅检查当前版本，不执行编译')
        parser.add_argument('--sync-inputs-only', action='store_true', help='仅同步默认模板和默认 APL，不执行拉取/编译')
        parser.add_argument('--sync-ptr', action='store_true', help='同时同步并校验 PTR 默认玩家和 APL')
        parser.add_argument('--apply-patches', action='store_true', help='应用仓库补丁，仅在源码变化时编译')
        parser.add_argument('--threads', type=int, default=1, help='兼容旧参数；共享生产主机固定单任务并强制限制资源')
        parser.add_argument('--wow-build', default='', help='本次 APL/symbol 发布对应的明确 WoW build')

    def handle(self, *args, **options):
        try:
            with acquire_simc_heavy_job_lock():
                self._handle_exclusive(options)
        except SimcHeavyJobLockBusy as exc:
            raise CommandError('另一个 SimC 重型作业正在运行') from exc

    def _handle_exclusive(self, options):
        self.platform = 'linux64'
        self.simc_source_dir, self.simc_build_dir, self.simc_binary_path = self._resolve_paths()
        self.wow_build_override = str(options.get('wow_build') or '').strip()
        self.sync_ptr = options.get('sync_ptr', False)
        self.row = self._get_row()

        if options['check']:
            self._check_version()
            return
        if options['sync_inputs_only']:
            git_hash = self._get_git_hash()
            current_version = self.row.current_version
            if not self._revision_matches_git_hash(current_version, git_hash):
                raise CommandError('当前 SimC 二进制 revision 与源码 HEAD 不一致，拒绝仅同步输入')
            self._sync_generated_inputs(git_hash=git_hash,
                                        binary_path=self.simc_binary_path,
                                        binary_revision=git_hash)
            if current_version != git_hash:
                # Promote legacy metadata only after the entire transactional
                # corpus/symbol publication has succeeded.
                self.row.current_version = git_hash
                self.row.save(update_fields=['current_version'])
            self._set_status(progress=100, status='默认模板和 APL 同步完成', error='', updating=False)
            return
        if options['apply_patches']:
            self._apply_patches_only(threads=max(1, int(options['threads'] or 1)))
            return

        self._update_binary(
            do_pull=not options['no_pull'],
            threads=max(1, int(options['threads'] or 1)),
        )

    def _resolve_paths(self):
        cfg = getattr(settings, 'SIMC_CONFIG', {}) or {}
        source_dir = str(cfg.get('simc_source_dir') or DEFAULT_SIMC_SOURCE_DIR).rstrip('/')
        build_dir = str(cfg.get('simc_build_dir') or os.path.join(source_dir, 'build-cli')).rstrip('/')
        binary_path = str(cfg.get('simc_path') or os.path.join(build_dir, 'simc'))
        return source_dir, build_dir, binary_path

    def _patch_compatibility(self, patch_dir, revision=None):
        """Select reviewed replay images without rewriting historical patches."""
        patch_dir = Path(patch_dir)
        compatibility = patch_dir / 'compatibility'
        if not compatibility.exists():
            return {}
        if revision is None:
            result = subprocess.run(
                ['git', 'rev-parse', 'HEAD'], cwd=self.simc_source_dir,
                capture_output=True, text=True, timeout=30,
            )
            if result.returncode:
                raise CommandError('SimC 补丁兼容清单无法读取源码 revision')
            revision = result.stdout.strip()
        if not isinstance(revision, str) or not re.fullmatch(r'[0-9a-f]{40}', revision):
            raise CommandError('SimC 补丁兼容清单要求完整源码 revision')
        directory = compatibility / revision
        manifest_path = directory / 'manifest.json'
        if not manifest_path.exists():
            return {}
        try:
            if (compatibility.is_symlink() or directory.is_symlink()
                    or manifest_path.is_symlink()):
                raise ValueError('清单不能使用符号链接')
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
            if (not isinstance(manifest, dict) or type(manifest.get('schema_version')) is not int
                    or manifest['schema_version'] != 1 or manifest.get('revision') != revision
                    or not isinstance(manifest.get('patches'), list) or not manifest['patches']):
                raise ValueError('清单结构或 revision 不匹配')
            header = subprocess.run(
                ['git', 'show', f'{revision}:engine/dbc/generated/client_data_version.inc'],
                cwd=self.simc_source_dir, capture_output=True, text=True, timeout=30,
            )
            build = re.search(r'^#define CLIENT_DATA_WOW_VERSION "([0-9.]+)"$',
                              header.stdout, re.MULTILINE)
            if header.returncode or not build or manifest.get('game_build') != build.group(1):
                raise ValueError('清单 game build 与源码不匹配')
            overrides = {}
            for entry in manifest['patches']:
                if not isinstance(entry, dict):
                    raise ValueError('补丁条目结构无效')
                name, replacement = entry.get('original_name'), entry.get('replacement')
                for value in (name, replacement):
                    if (not isinstance(value, str) or not value.endswith('.patch')
                            or '/' in value or '\\' in value or value in {'.', '..'}):
                        raise ValueError('补丁路径必须是当前目录内文件名')
                if name in overrides:
                    raise ValueError('重复补丁替代')
                original_path, replacement_path = patch_dir / name, directory / replacement
                if original_path.is_symlink() or replacement_path.is_symlink():
                    raise ValueError('补丁不能使用符号链接')
                original, adapted = original_path.read_bytes(), replacement_path.read_bytes()
                if hashlib.sha256(original).hexdigest() != entry.get('original_sha256'):
                    raise ValueError(f'历史补丁摘要不匹配: {name}')
                if hashlib.sha256(adapted).hexdigest() != entry.get('replacement_sha256'):
                    raise ValueError(f'兼容补丁摘要不匹配: {name}')
                overrides[name] = adapted
            appended = manifest.get('append_patches', [])
            if not isinstance(appended, list):
                raise ValueError('追加补丁清单结构无效')
            last_name = max((p.name for p in patch_dir.glob('*.patch')), default='')
            for entry in appended:
                if not isinstance(entry, dict):
                    raise ValueError('追加补丁条目结构无效')
                name, filename = entry.get('name'), entry.get('path')
                for value in (name, filename):
                    if (not isinstance(value, str) or not value.endswith('.patch')
                            or '/' in value or '\\' in value):
                        raise ValueError('追加补丁路径必须是当前目录内文件名')
                if name <= last_name or name in overrides or (patch_dir / name).exists():
                    raise ValueError('版本专用补丁必须追加且不能覆盖现有补丁')
                path = directory / filename
                if path.is_symlink():
                    raise ValueError('追加补丁不能使用符号链接')
                content = path.read_bytes()
                if hashlib.sha256(content).hexdigest() != entry.get('sha256'):
                    raise ValueError('追加补丁摘要不匹配')
                overrides[name] = content
                last_name = name
            return overrides
        except (OSError, ValueError, TypeError) as exc:
            raise CommandError(f'SimC 补丁兼容清单校验失败: {exc}') from exc

    def _patchset_digest(self, revision=None):
        cfg = getattr(settings, 'SIMC_CONFIG', {}) or {}
        patch_dir = Path(str(
            cfg.get('simc_patch_dir') or os.path.join(settings.BASE_DIR, 'simc_patches')
        ))
        overrides = self._patch_compatibility(patch_dir, revision)
        digest = hashlib.sha256()
        names = {p.name for p in patch_dir.glob('*.patch')} | set(overrides)
        for name in sorted(names):
            content = overrides[name] if name in overrides else (patch_dir / name).read_bytes()
            digest.update(name.encode('utf-8'))
            digest.update(b'\\0')
            digest.update(content)
            digest.update(b'\\0')
        return digest.hexdigest()

    def _candidate_paths(self, revision):
        root = Path(settings.BASE_DIR) / '.cache' / 'simc-candidates'
        label = f'{revision}-{self._patchset_digest(revision)[:16]}'
        artifact_root = root / label
        return str(artifact_root / 'source'), str(artifact_root / 'build-cli')

    def _remove_candidate_worktree(self, source_dir):
        if not os.path.lexists(source_dir):
            return
        result = subprocess.run(
            ['git', 'worktree', 'remove', '--force', source_dir],
            cwd=self.simc_source_dir, capture_output=True, text=True, timeout=120,
        )
        if result.returncode != 0 and os.path.lexists(source_dir):
            shutil.rmtree(source_dir)

    def _prepare_patched_candidate(self, revision, apply_patches=True):
        source_dir, build_dir = self._candidate_paths(revision)
        os.makedirs(os.path.dirname(source_dir), exist_ok=True)
        self._remove_candidate_worktree(source_dir)
        self._run(
            ['git', 'worktree', 'add', '--detach', source_dir, revision],
            cwd=self.simc_source_dir, timeout=180,
            status='创建 SimC 隔离构建源码', progress=18,
        )
        # Test doubles may replace git worktree without materializing the path;
        # real git has already created it, so this is a no-op in production.
        os.makedirs(source_dir, exist_ok=True)
        upstream_source_dir = self.simc_source_dir
        self.simc_source_dir = source_dir
        try:
            if apply_patches:
                self._last_candidate_patch_changed = bool(self._apply_local_patches())
            else:
                self._last_candidate_patch_changed = False
        except BaseException:
            self.simc_source_dir = upstream_source_dir
            self._remove_candidate_worktree(source_dir)
            raise
        self.simc_source_dir = upstream_source_dir
        os.makedirs(build_dir, exist_ok=True)
        return source_dir, build_dir

    def _promote_candidate_binary(self, candidate_binary):
        destination = Path(self.simc_binary_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix='.simc-candidate-', dir=destination.parent)
        os.close(fd)
        backup = ''
        try:
            with open(candidate_binary, 'rb') as source, open(temporary, 'wb') as target:
                shutil.copyfileobj(source, target)
                target.flush()
                os.fsync(target.fileno())
            os.chmod(temporary, os.stat(candidate_binary).st_mode & 0o777)
            if destination.exists():
                fd, backup = tempfile.mkstemp(prefix='.simc-previous-', dir=destination.parent)
                os.close(fd)
                os.unlink(backup)
                os.replace(destination, backup)
            os.replace(temporary, destination)
            directory_fd = os.open(destination.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
            return backup
        except BaseException:
            if os.path.exists(temporary):
                os.unlink(temporary)
            if backup and os.path.exists(backup) and not destination.exists():
                os.replace(backup, destination)
            raise

    def _restore_promoted_binary(self, backup):
        destination = Path(self.simc_binary_path)
        if backup and os.path.exists(backup):
            if destination.exists():
                destination.unlink()
            os.replace(backup, destination)
        elif destination.exists():
            destination.unlink()

    def _discard_promoted_backup(self, backup):
        if backup and os.path.exists(backup):
            os.unlink(backup)

    def _get_row(self):
        row, _ = SimcBackendBinary.objects.get_or_create(
            identifier='production',
            defaults={
                'name': '正式服',
                'platform': self.platform,
                'simc_path': self._stored_simc_path(),
                'current_version': '',
                'latest_version': '',
                'auto_update': True,
            }
        )
        return row

    def _stored_simc_path(self):
        """Return the operational path bounded for the database field."""
        return str(self.simc_binary_path)[:500]

    def _set_status(self, progress=None, status=None, error='', updating=None, updated=False):
        now = timezone.now()
        fields = ['last_checked_at']
        self.row.last_checked_at = now
        if progress is not None:
            self.row.update_progress = int(progress)
            fields.append('update_progress')
        if status is not None:
            self.row.update_status = str(status)[:255]
            fields.append('update_status')
        if error is not None:
            self.row.last_error = str(error)[:500]
            fields.append('last_error')
        if updating is not None:
            self.row.is_updating = bool(updating)
            fields.append('is_updating')
        if updated:
            self.row.last_updated_at = now
            fields.append('last_updated_at')
        self.row.save(update_fields=fields)

    def _fail(self, status, message, progress=0):
        self._set_status(progress=progress, status=status, error=message, updating=False)
        raise CommandError(message)

    def _run(self, cmd, cwd, timeout, status, progress):
        self._set_status(progress=progress, status=status, error='', updating=True)
        self.stdout.write(status)
        try:
            result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            self._fail(f'{status}超时', f'{status}超时: {exc}', progress=progress)
        except Exception as exc:
            self._fail(f'{status}失败', f'{status}失败: {exc}', progress=progress)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or '').strip()[-1000:]
            self._fail(f'{status}失败', detail or f'{status}失败，退出码 {result.returncode}', progress=progress)
        return result

    def _probe_binary(self, binary_path=None):
        """运行无参数探针；由调用方按场景处理失败状态。"""
        path = binary_path or self.simc_binary_path
        result = subprocess.run([path], capture_output=True, text=True, timeout=10)
        output = result.stdout + result.stderr
        return result, output

    def _check_version(self):
        if not os.path.isfile(self.simc_binary_path):
            msg = f'二进制不存在: {self.simc_binary_path}'
            self.row.simc_path = self._stored_simc_path()
            self.row.current_version = ''
            self.row.last_error = msg[:500]
            self.row.is_updating = False
            self.row.update_progress = 0
            self.row.update_status = '二进制不存在'
            self.row.last_checked_at = timezone.now()
            self.row.save(update_fields=[
                'simc_path', 'current_version', 'last_error', 'is_updating',
                'update_progress', 'update_status', 'last_checked_at'
            ])
            self.stdout.write(self.style.WARNING(msg))
            return

        try:
            result, output = self._probe_binary()
        except subprocess.TimeoutExpired as exc:
            msg = f'二进制验证超时: {exc}'
            self._set_status(progress=0, status='二进制验证超时', error=msg, updating=False)
            self.stdout.write(self.style.WARNING(msg))
            return
        except Exception as exc:
            msg = f'二进制验证失败: {exc}'
            self._set_status(progress=0, status='二进制验证失败', error=msg, updating=False)
            self.stdout.write(self.style.WARNING(msg))
            return
        if result.returncode != 0 or 'SimulationCraft' not in output:
            msg = f'二进制验证失败: {output[:500]}'
            self._set_status(progress=0, status='二进制验证失败', error=msg, updating=False)
            self.stdout.write(self.style.WARNING(msg))
            return
        display_version = self._parse_version(output) or '未知'
        self.row.simc_path = self._stored_simc_path()
        self.row.last_error = ''
        self.row.is_updating = False
        self.row.update_progress = 100
        self.row.update_status = f'二进制可用 {display_version}'
        now = timezone.now()
        self.row.last_checked_at = now
        self.row.save(update_fields=['simc_path', 'last_error', 'is_updating', 'update_progress', 'update_status', 'last_checked_at'])
        self.stdout.write(f'二进制版本: {display_version}')
        self.stdout.write(f'路径: {self.simc_binary_path}')

    @transaction.atomic
    def _sync_default_template(self, git_hash=''):
        cfg = getattr(settings, 'SIMC_CONFIG', {}) or {}
        template_path = str(cfg.get('simc_template') or 'LMonitor/simc_template.txt')
        if not os.path.isabs(template_path):
            template_path = os.path.join(settings.BASE_DIR, template_path)
        if not os.path.isfile(template_path):
            self.stdout.write(self.style.WARNING(f'默认模板文件不存在，跳过同步: {template_path}'))
            return

        with open(template_path, encoding='utf-8') as f:
            content = f.read()
        if not content.strip():
            self.stdout.write(self.style.WARNING(f'默认模板文件为空，跳过同步: {template_path}'))
            return

        template, created = SimcContentTemplate.objects.update_or_create(
            source=SimcContentTemplate.SOURCE_SIMC_UPSTREAM,
            spec='default',
            name='基础模板 default',
            defaults={
                'class_name': '',
                'content': content,
                'is_active': True,
                'is_selectable': True,
                'sync_version': git_hash or '',
            }
        )
        from django.db.models import Q
        from botend.models import SimcReferenceSimulationConfig
        retired_templates = SimcContentTemplate.objects.filter(
            source=SimcContentTemplate.SOURCE_SIMC_UPSTREAM,
        ).exclude(id=template.id).filter(Q(is_active=True) | Q(is_selectable=True))
        ranking_config_ids = list(SimcReferenceSimulationConfig.objects.filter(
            settings__template_id__in=retired_templates.values('pk'),
        ).order_by().values_list('pk', flat=True))
        retired_templates.update(is_active=False, is_selectable=False)
        if ranking_config_ids:
            from botend.services.simc_reference_ranking_index import invalidate_configs
            invalidate_configs(ranking_config_ids)
        action = '创建' if created else '更新'
        self.stdout.write(self.style.SUCCESS(f'{action}默认 SimC 基础模板: spec=default'))

    def _sync_default_apl(self, git_hash):
        source_dir = os.path.join(self.simc_source_dir, 'ActionPriorityLists', 'default')
        call_command('import_simc_apl', source_dir=source_dir, sync_version=git_hash, strict=True)

    @staticmethod
    def _parse_game_build(output):
        match = re.search(r'World of Warcraft\s+(\d+\.\d+\.\d+\.\d+)', str(output or ''))
        return match.group(1) if match else ''

    def _resolve_wow_build(self, override=''):
        """Resolve one authoritative build: CLI/config, then the current binary identity."""
        explicit = str(override or '').strip()
        if explicit:
            return explicit
        cfg = getattr(settings, 'SIMC_CONFIG', {}) or {}
        configured = str(cfg.get('wow_build') or '').strip()
        if configured:
            return configured
        candidates = set(WowSpellSnapshotState.objects.filter(
            branch='wow').exclude(snapshot_build='').values_list('snapshot_build', flat=True))
        candidates.update(WowTalentVersion.objects.filter(
            is_active=True, is_default_simulator=True).exclude(current_build='')
                          .values_list('current_build', flat=True))
        candidates = {str(value).strip() for value in candidates if str(value).strip()}

        binary_build = ''
        binary_path = str(getattr(self, 'simc_binary_path', '') or '').strip()
        if binary_path:
            try:
                result, output = self._probe_binary(binary_path)
                if result.returncode == 0 and 'SimulationCraft' in output:
                    binary_build = self._parse_game_build(output)
            except (OSError, subprocess.SubprocessError):
                binary_build = ''
        if binary_build:
            return binary_build
        if len(candidates) == 1:
            return candidates.pop()
        detail = '未找到' if not candidates else f'存在多个候选: {sorted(candidates)}'
        raise CommandError(
            f'无法从当前 SimC 二进制解析 wow_build，且数据库{detail}；请传 --wow-build'
        )

    def _validate_system_apl(self, apl, baseline, git_hash, binary_path, binary_revision):
        """Run one staged upstream APL against its same-revision player baseline."""
        class_name, short_spec = canonical_simc_spec_identity(apl.spec)
        profile = type('SystemAplProfile', (), {
            'id': 0, 'user_id': 0, 'spec': short_spec, 'class_name': class_name,
            'player_config_mode': 'manual_equipment',
            'player_equipment': baseline.content, 'talent': '',
            'use_ptr': baseline.use_ptr,
            'battlenet_region': '', 'battlenet_realm': '', 'battlenet_character': '',
            'gear_crit': 0, 'gear_haste': 0, 'gear_mastery': 0,
            'gear_versatility': 0,
        })()
        validation_input = SimcComposer(0).compose_validation_input(profile, apl.content)
        validator = RestrictedSimcValidator(
            binary_path, catalog_revision=git_hash,
            binary_revision=binary_revision,
            temp_root=getattr(settings, 'SIMC_APL_VALIDATION_TEMP_ROOT', None),
        )
        context = SimcComposer.validation_context(
            profile, catalog_revision=git_hash, binary_revision=binary_revision,
            validation_input=validation_input,
        )
        return validate_payload(
            apl.content, mode='both', authoritative_validator=validator,
            validation_context=context,
        )

    @staticmethod
    def _validation_baseline_for_spec(spec, baselines):
        exact = baselines.get(spec)
        if exact is not None:
            return type('ValidationBaseline', (), {
                'content': exact.player_equipment, 'spec': exact.spec,
                'class_name': exact.class_name, 'use_ptr': exact.use_ptr,
            })()
        class_name, short_spec = canonical_simc_spec_identity(spec)
        source = next((row for row in baselines.values()
                       if row.class_name == class_name), None)
        if source is None:
            return None
        content = re.sub(r'(?m)^spec\s*=.*$', f'spec={short_spec}', source.player_equipment, count=1)
        content = re.sub(r'(?m)^talents\s*=.*\n?', '', content)
        return type('ValidationBaseline', (), {
            'content': content, 'spec': spec, 'class_name': class_name, 'use_ptr': source.use_ptr,
        })()

    def _publish_system_apl_corpus(self, git_hash, wow_build, binary_path, binary_revision, *, use_ptr=False):
        source = SimcApl.SOURCE_SIMC_UPSTREAM_PTR if use_ptr else SimcApl.SOURCE_SIMC_UPSTREAM
        apls = list(SimcApl.objects.filter(
            source=source, is_system=True,
            owner_user_id=None, is_active=True, sync_version=git_hash,
        ).order_by('spec'))
        if not apls:
            raise CommandError('本次 revision 没有可发布的系统 APL')
        baselines = {
            row.spec: row for row in SimcProfile.objects.filter(
                user_id__isnull=True,
                source=SimcProfile.SOURCE_SIMC_UPSTREAM,
                is_active=True, sync_version=git_hash, use_ptr=use_ptr,
            )
        }
        failures = []
        results = []
        for apl in apls:
            baseline = None
            if not use_ptr or apl.spec in baselines:
                baseline = self._validation_baseline_for_spec(apl.spec, baselines)
            if baseline is None:
                failures.append(f'{apl.spec}: 缺少同 revision 默认玩家基线')
                continue
            try:
                result = self._validate_system_apl(
                    apl, baseline, git_hash, binary_path, binary_revision)
            except (ValueError, TypeError, AttributeError, OSError) as exc:
                failures.append(f'{apl.spec}: {exc}')
                continue
            if not (result.get('structural_valid') and result.get('authoritative_valid')):
                detail = result.get('authoritative_error', {}).get('code') or 'SimC rejected APL'
                failures.append(f'{apl.spec}: {detail}')
                continue
            results.append((apl, result))
        if failures:
            if not use_ptr:
                raise CommandError('系统 APL corpus 权威校验失败: ' + '; '.join(failures[:10]))
            for failure in failures:
                self.stderr.write(self.style.WARNING(f'PTR APL 未发布：{failure}'))

        validated_at = timezone.now()
        for apl, result in results:
            apl.validation_status = SimcApl.VALIDATION_VALID
            apl.validated_content_hash = content_hash(apl.content)
            apl.validation_revision = git_hash
            apl.validation_game_build = wow_build
            apl.validation_stale_reason = ''
            apl.validation_diagnostics = result.get('diagnostics') or []
            apl.validated_at = validated_at
            apl.is_selectable = True
            apl.save(update_fields=[
                'validation_status', 'validated_content_hash', 'validation_revision',
                'validation_game_build', 'validation_stale_reason',
                'validation_diagnostics', 'validated_at', 'is_selectable',
            ])

    def _sync_generated_inputs(self, wow_build_override=None, git_hash=None,
                               binary_path=None, binary_revision=None):
        git_hash = git_hash or self._get_git_hash()
        if not re.fullmatch(r'[0-9a-fA-F]{40}', str(git_hash or '')):
            raise CommandError('无法取得有效的 40 位 hexadecimal SimC git SHA')
        override = (self.wow_build_override if wow_build_override is None and
                    hasattr(self, 'wow_build_override') else wow_build_override)
        wow_build = self._resolve_wow_build(override)
        binary_path = binary_path or getattr(self, 'simc_binary_path', '/tmp/simc')
        binary_revision = binary_revision or (
            getattr(self.row, 'current_version', '') if hasattr(self, 'row') else git_hash)
        if binary_revision != git_hash:
            raise CommandError('SimC binary revision 与待发布 corpus revision 不一致')
        if hasattr(self, 'row'):
            self._set_status(progress=95, status='同步默认模板和 APL', error='', updating=True)
        with transaction.atomic():
            self._sync_default_template(git_hash)
            player_root = os.path.join(self.simc_source_dir, 'profiles')
            profile_dir = os.path.join(player_root, 'MID2')
            fallback_profile_dir = os.path.join(player_root, 'MID1')
            call_command('import_simc_player_templates', source_dir=profile_dir,
                         profile_set='MID2', profile_version='12.1',
                         fallback_source_dir=fallback_profile_dir, fallback_profile_set='MID1',
                         sync_version=git_hash)
            self._sync_default_apl(git_hash)
            manifest_path = self._export_runtime_manifest(
                git_hash, wow_build, binary_path=binary_path)
            try:
                call_command(
                    'sync_simc_apl_symbols', simc_revision=git_hash, wow_build=wow_build,
                    runtime_manifest=manifest_path,
                )
                self._publish_system_apl_corpus(
                    git_hash, wow_build, binary_path, binary_revision)
                if hasattr(self, 'row') and self.row.game_build != wow_build:
                    self.row.game_build = wow_build
                    self.row.save(update_fields=['game_build'])
            finally:
                try:
                    os.unlink(manifest_path)
                except FileNotFoundError:
                    pass

        if getattr(self, 'sync_ptr', False):
            try:
                result = subprocess.run(
                    [binary_path, 'ptr=1', 'display_build=2'], capture_output=True, text=True, timeout=10,
                )
                match = re.search(
                    r'World of Warcraft\s+(12\.2\.\d+\.\d+)\s+PTR\b',
                    result.stdout + result.stderr, re.IGNORECASE,
                )
                if result.returncode != 0 or not match:
                    raise CommandError('无法从当前 SimC 二进制确认 12.2 PTR 数据版本')
                self._sync_ptr_generated_inputs(git_hash, match.group(1), binary_path, binary_revision)
            except (CommandError, OSError, subprocess.SubprocessError) as exc:
                self.stderr.write(self.style.WARNING(f'PTR 资源同步失败：{exc}'))

    def _sync_ptr_generated_inputs(self, git_hash, wow_build, binary_path, binary_revision):
        player_root = os.path.join(self.simc_source_dir, 'profiles')
        apl_source = os.path.join(self.simc_source_dir, 'ActionPriorityLists', 'default')
        fallback_sets = ('MID2', 'MID1')
        with transaction.atomic():
            call_command('import_simc_player_templates', source_dir=os.path.join(player_root, 'MID3'),
                         profile_set='MID3', profile_version='12.2',
                         fallback_source_dir=[os.path.join(player_root, name) for name in fallback_sets],
                         fallback_profile_set=fallback_sets,
                         use_ptr=True, sync_version=git_hash)
            call_command('import_simc_apl', source_dir=apl_source, sync_version=git_hash,
                         strict=True, use_ptr=True)
            self._publish_system_apl_corpus(git_hash, wow_build, binary_path, binary_revision, use_ptr=True)

    def _export_runtime_manifest(self, git_hash, wow_build, binary_path=None):
        handle = tempfile.NamedTemporaryFile(prefix='lmonitor-simc-apl-', suffix='.json', delete=False)
        path = handle.name
        handle.close()
        generated_profiles = []
        try:
            profile_dir = os.path.join(self.simc_source_dir, 'profiles', 'MID2')
            if not os.path.isdir(profile_dir):
                profile_dir = os.path.join(self.simc_source_dir, 'profiles', 'MID1')
            profiles = sorted(
                os.path.join(profile_dir, name)
                for name in os.listdir(profile_dir)
                if name.endswith('.simc') and os.path.isfile(os.path.join(profile_dir, name))
            ) if os.path.isdir(profile_dir) else []
            # Keep every primary profile (including hero variants), but measure
            # base-spec coverage from the files actually passed to SimC, not DB rows.
            available_specs = set()
            for profile in profiles:
                parsed = PlayerTemplateCommand._parse_filename(
                    os.path.basename(profile), os.path.basename(profile_dir))
                if parsed:
                    available_specs.add('_'.join(parsed))
            fallback_dir = os.path.join(self.simc_source_dir, 'profiles', 'MID1')
            if profile_dir != fallback_dir and os.path.isdir(fallback_dir):
                for name in sorted(os.listdir(fallback_dir)):
                    parsed = PlayerTemplateCommand._parse_filename(name, 'MID1')
                    fallback = os.path.join(fallback_dir, name)
                    if not parsed or not os.path.isfile(fallback):
                        continue
                    spec = '_'.join(parsed)
                    if spec not in available_specs:
                        profiles.append(fallback)
                        available_specs.add(spec)
            if not profiles:
                self._fail(
                    'SimC runtime manifest 缺少 actor profile',
                    f'未找到可初始化的 MID1 profile: {profile_dir}',
                    progress=92,
                )
            baseline_rows = list(SimcProfile.objects.filter(
                user_id__isnull=True,
                source=SimcProfile.SOURCE_SIMC_UPSTREAM,
                is_active=True, sync_version=git_hash, use_ptr=False,
            ))
            baselines = {row.spec: row for row in baseline_rows}
            required_specs = set(SimcApl.objects.filter(
                source=SimcApl.SOURCE_SIMC_UPSTREAM, is_system=True,
                is_active=True, sync_version=git_hash,
            ).values_list('spec', flat=True))
            for spec in sorted(required_specs - available_specs):
                baseline = self._validation_baseline_for_spec(spec, baselines)
                if baseline is None:
                    continue
                generated = tempfile.NamedTemporaryFile(
                    mode='w', prefix='lmonitor-simc-manifest-profile-',
                    suffix='.simc', delete=False, encoding='utf-8')
                with generated:
                    generated.write(baseline.content)
                generated_profiles.append(generated.name)
            profiles.extend(generated_profiles)
            primary_prefix = f'{os.path.basename(profile_dir)}_'
            fallback_prefix = f'{os.path.basename(fallback_dir)}_'
            substituted = set()
            while True:
                try:
                    self._run(
                        [binary_path or self.simc_binary_path, *profiles,
                         f'apl_metadata_export={path}',
                         f'apl_metadata_revision={git_hash}',
                         f'apl_metadata_game_build={wow_build}'],
                        cwd=self.simc_source_dir, timeout=120,
                        status='导出 SimC runtime APL manifest', progress=92,
                    )
                    break
                except CommandError as exc:
                    if profile_dir == fallback_dir or not os.path.isdir(fallback_dir):
                        raise
                    match = re.search(r"Player '([^']+)'", str(exc))
                    if not match:
                        raise
                    failed_name = match.group(1)
                    if not failed_name.startswith(primary_prefix):
                        raise
                    failed_file = os.path.join(profile_dir, f'{failed_name}.simc')
                    if failed_file not in profiles or failed_file in substituted:
                        raise
                    fallback_file = os.path.join(
                        fallback_dir,
                        f'{fallback_prefix}{failed_name[len(primary_prefix):]}.simc',
                    )
                    if not os.path.isfile(fallback_file):
                        raise
                    substituted.add(failed_file)
                    profiles = [
                        fallback_file if item == failed_file else item
                        for item in profiles
                    ]
                    if hasattr(self, 'row'):
                        self._set_status(
                            progress=92,
                            status='导出 SimC runtime APL manifest',
                            error='',
                            updating=True,
                        )
            if not os.path.isfile(path):
                self._fail('SimC runtime manifest 缺失', 'SimC 导出未生成 manifest', progress=92)
            with open(path, encoding='utf-8') as manifest:
                payload = json.load(manifest)
            if payload.get('simc_revision') != git_hash or payload.get('game_build') != wow_build:
                self._fail('SimC runtime manifest 不匹配', 'manifest revision/build 与本次发布不一致', progress=92)
            return path
        except Exception:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            raise
        finally:
            for generated_profile in generated_profiles:
                try:
                    os.unlink(generated_profile)
                except FileNotFoundError:
                    pass

    def _preserve_tracked_changes_before_pull(self):
        """Commit tracked source edits only; leave generated and credential files untracked."""
        try:
            result = subprocess.run(
                ['git', 'status', '--porcelain', '--untracked-files=no'],
                cwd=self.simc_source_dir,
                capture_output=True,
                text=True,
                timeout=30,
            )
        except Exception as exc:
            self._fail('检查本地 SimC 源码改动失败', str(exc), progress=7)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or '').strip()
            self._fail('检查本地 SimC 源码改动失败', detail or 'git status 失败', progress=7)
        if not (result.stdout or '').strip():
            return False

        timestamp = datetime.now(datetime_timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        self._run(
            ['git', 'add', '-u'], cwd=self.simc_source_dir, timeout=30,
            status='保存本地 SimC 源码改动', progress=8,
        )
        self._run(
            ['git', 'commit', '-m', f'auto-save local changes before upstream sync ({timestamp})'],
            cwd=self.simc_source_dir, timeout=60,
            status='提交本地 SimC 源码改动', progress=9,
        )
        return True

    def _managed_patch_added_paths(self):
        cfg = getattr(settings, 'SIMC_CONFIG', {}) or {}
        patch_dir = Path(str(
            cfg.get('simc_patch_dir') or os.path.join(settings.BASE_DIR, 'simc_patches')
        ))
        added = set()
        for patch_path in sorted(patch_dir.glob('*.patch')):
            try:
                lines = patch_path.read_text(encoding='utf-8', errors='replace').splitlines()
            except OSError:
                continue
            for index, line in enumerate(lines[:-1]):
                if line != '--- /dev/null':
                    continue
                target = lines[index + 1]
                if target.startswith('+++ b/'):
                    relative = target[6:].split('\t', 1)[0]
                    if relative and not os.path.isabs(relative) and '..' not in relative.split('/'):
                        added.add(relative)
        return sorted(added)

    def _remove_legacy_managed_untracked_paths(self):
        paths = self._managed_patch_added_paths()
        if not paths:
            return
        result = subprocess.run(
            ['git', 'ls-files', '--others', '--exclude-standard', '-z', '--', *paths],
            cwd=self.simc_source_dir, capture_output=True, timeout=60,
        )
        if result.returncode != 0:
            self._fail('检查旧 SimC 补丁文件失败', 'git 路径检查失败', progress=10)
        untracked = [path for path in result.stdout.decode('utf-8').split('\0') if path]
        if untracked:
            self._run(
                ['git', 'clean', '-f', '--', *untracked],
                cwd=self.simc_source_dir, timeout=60,
                status='清理旧的 SimC 补丁文件', progress=10,
            )

    def _discard_managed_local_commits(self):
        """Drop only commits previously created by this updater before a large upstream jump."""
        result = subprocess.run(
            ['git', 'log', 'origin/midnight..HEAD', '--format=%s'],
            cwd=self.simc_source_dir, capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            return False
        messages = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        managed = all(
            message.startswith('auto-save local changes before upstream sync (')
            or message.startswith('sync upstream midnight ')
            for message in messages
        )
        if not messages or not managed:
            return False
        dirty = subprocess.run(
            ['git', 'status', '--porcelain', '--untracked-files=no'],
            cwd=self.simc_source_dir, capture_output=True, text=True, timeout=30,
        )
        if dirty.returncode != 0:
            self._fail('检查旧 SimC 源码改动失败', 'git status 失败', progress=10)
        if (dirty.stdout or '').strip():
            self._fail(
                '拒绝覆盖 SimC 本地改动',
                'upstream checkout 存在未提交 tracked 改动；请迁移为 LMonitor 补丁后再更新。',
                progress=10,
            )
        self._run(
            ['git', 'reset', '--hard', 'origin/midnight'],
            cwd=self.simc_source_dir, timeout=1800,
            status='清理旧的 SimC 自动同步提交', progress=10,
        )
        git_dir_result = subprocess.run(
            ['git', 'rev-parse', '--git-dir'],
            cwd=self.simc_source_dir, capture_output=True, text=True, timeout=30,
        )
        if git_dir_result.returncode != 0:
            detail = (git_dir_result.stderr or git_dir_result.stdout or '').strip()[-1000:]
            self._fail('清理旧的 SimC 补丁状态失败', detail or '无法定位 SimC git 目录', progress=10)
        git_dir = git_dir_result.stdout.strip()
        if not os.path.isabs(git_dir):
            git_dir = os.path.join(self.simc_source_dir, git_dir)
        ledger_path = os.path.join(git_dir, 'lmonitor-applied-patches.json')
        try:
            os.unlink(ledger_path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            self._fail('清理旧的 SimC 补丁状态失败', str(exc), progress=10)
        return True

    def _pull_rebase(self):
        self._set_status(progress=10, status='拉取 SimC 源码', error='', updating=True)
        self.stdout.write('拉取 SimC 源码')
        try:
            fetch = subprocess.run(
                ['git', 'fetch', '--prune', 'origin', 'midnight'],
                cwd=self.simc_source_dir, capture_output=True, text=True, timeout=300,
            )
        except subprocess.TimeoutExpired as exc:
            self._fail('拉取 SimC 源码超时', f'拉取 SimC 源码超时: {exc}', progress=10)
        except Exception as exc:
            self._fail('拉取 SimC 源码失败', f'拉取 SimC 源码失败: {exc}', progress=10)
        if fetch.returncode != 0:
            detail = (fetch.stderr or fetch.stdout or '').strip()[-1000:]
            self._fail('拉取 SimC 源码失败', detail or 'git fetch 失败', progress=10)

        tracked = subprocess.run(
            ['git', 'ls-tree', '-r', '--name-only', '-z', 'refs/remotes/origin/midnight'],
            cwd=self.simc_source_dir, capture_output=True, timeout=60,
        )
        untracked = subprocess.run(
            ['git', 'ls-files', '--others', '--exclude-standard', '-z'],
            cwd=self.simc_source_dir, capture_output=True, timeout=60,
        )
        if tracked.returncode != 0 or untracked.returncode != 0:
            detail = (tracked.stderr or untracked.stderr or b'').decode('utf-8', errors='replace').strip()[-1000:]
            self._fail('检查 SimC 未跟踪文件失败', detail or 'git 路径检查失败', progress=10)
        tracked_paths = set(filter(None, tracked.stdout.decode('utf-8').split('\0')))
        untracked_paths = set(filter(None, untracked.stdout.decode('utf-8').split('\0')))
        conflicts = sorted(tracked_paths & untracked_paths)
        if conflicts:
            if any(os.path.isabs(path) or '..' in path.split('/') for path in conflicts):
                self._fail('清理 SimC 未跟踪文件失败', '检测到越界路径', progress=10)
            self._run(
                ['git', 'clean', '-f', '--', *conflicts],
                cwd=self.simc_source_dir, timeout=60,
                status='清理已纳入上游的 SimC 生成文件', progress=10,
            )

        self._set_status(progress=10, status='同步 SimC 源码', error='', updating=True)
        self.stdout.write('同步 SimC 源码')
        if self._discard_managed_local_commits():
            self._remove_legacy_managed_untracked_paths()
            return subprocess.CompletedProcess([], 0, stdout='已对齐远端 SimC 源码', stderr='')
        rebase_cmd = ['git', 'rebase', 'refs/remotes/origin/midnight']
        try:
            result = subprocess.run(
                rebase_cmd,
                cwd=self.simc_source_dir,
                capture_output=True,
                text=True,
                timeout=1800,
            )
        except subprocess.TimeoutExpired as exc:
            subprocess.run(
                ['git', 'rebase', '--abort'],
                cwd=self.simc_source_dir,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self._fail('同步 SimC 源码超时', f'同步 SimC 源码超时: {exc}', progress=10)
        except Exception as exc:
            self._fail('同步 SimC 源码失败', f'同步 SimC 源码失败: {exc}', progress=10)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or '').strip()[-1000:]
            subprocess.run(
                ['git', 'rebase', '--abort'],
                cwd=self.simc_source_dir,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self._fail('同步 SimC 源码失败', detail or 'git rebase 失败', progress=10)
        return result

    def _apply_local_patches(self):
        """Apply repository-owned SimC patches, skipping patches already present."""
        cfg = getattr(settings, 'SIMC_CONFIG', {}) or {}
        patch_dir = str(
            cfg.get('simc_patch_dir') or os.path.join(settings.BASE_DIR, 'simc_patches')
        )
        if not os.path.isdir(patch_dir):
            return False

        git_dir_result = subprocess.run(
            ['git', 'rev-parse', '--git-dir'],
            cwd=self.simc_source_dir, capture_output=True, text=True, timeout=30,
        )
        if git_dir_result.returncode != 0:
            detail = (git_dir_result.stderr or git_dir_result.stdout or '').strip()[-1000:]
            self._fail('读取 SimC 补丁状态失败', detail or '无法定位 SimC git 目录', progress=20)
        git_dir = git_dir_result.stdout.strip()
        if not os.path.isabs(git_dir):
            git_dir = os.path.join(self.simc_source_dir, git_dir)
        ledger_path = os.path.join(git_dir, 'lmonitor-applied-patches.json')
        try:
            with open(ledger_path, 'r', encoding='utf-8') as ledger_file:
                ledger = json.load(ledger_file)
        except FileNotFoundError:
            ledger = None
        except (json.JSONDecodeError, UnicodeError, OSError) as exc:
            self._fail('读取 SimC 补丁状态失败', f'补丁 ledger 损坏或不可读: {exc}', progress=20)
        if ledger is not None and (
            not isinstance(ledger, dict)
            or set(ledger) != {'patches', 'files'}
            or not isinstance(ledger.get('patches'), list)
            or not isinstance(ledger.get('files'), dict)
        ):
            self._fail('读取 SimC 补丁状态失败', '补丁 ledger 结构无效。', progress=20)
        had_ledger = ledger is not None
        ledger_backup_content = None
        if had_ledger:
            try:
                with open(ledger_path, 'rb') as ledger_backup_file:
                    ledger_backup_content = ledger_backup_file.read()
            except OSError as exc:
                self._fail('读取 SimC 补丁状态失败', f'无法备份补丁 ledger: {exc}', progress=20)
        ledger = ledger or {}

        source_root = os.path.realpath(self.simc_source_dir)

        def safe_path_parts(path):
            parts = path.split('/') if isinstance(path, str) else []
            if (
                not parts or os.path.isabs(path)
                or any(part in {'', '.', '..'} for part in parts)
                or os.path.normpath(path) != path
            ):
                self._fail('读取 SimC 补丁状态失败', f'补丁路径越界: {path}', progress=20)
            return parts

        def open_source_parent(path, create=False):
            parts = safe_path_parts(path)
            flags = os.O_RDONLY | os.O_DIRECTORY
            if hasattr(os, 'O_NOFOLLOW'):
                flags |= os.O_NOFOLLOW
            try:
                current_fd = os.open(source_root, flags)
            except OSError as exc:
                self._fail('读取 SimC 补丁状态失败', f'无法打开源码根目录: {exc}', progress=20)
            for part in parts[:-1]:
                try:
                    next_fd = os.open(part, flags, dir_fd=current_fd)
                except FileNotFoundError:
                    if not create:
                        os.close(current_fd)
                        return None, parts[-1]
                    try:
                        os.mkdir(part, 0o755, dir_fd=current_fd)
                        os.fsync(current_fd)
                        next_fd = os.open(part, flags, dir_fd=current_fd)
                    except OSError as exc:
                        os.close(current_fd)
                        self._fail(
                            '写入 SimC 补丁源码失败',
                            f'无法安全创建补丁目录 {path}: {exc}', progress=20,
                        )
                except OSError as exc:
                    os.close(current_fd)
                    self._fail(
                        '读取 SimC 补丁状态失败',
                        f'补丁路径包含符号链接或非目录组件 {path}: {exc}', progress=20,
                    )
                os.close(current_fd)
                current_fd = next_fd
            return current_fd, parts[-1]

        def read_source_state(path):
            parent_fd, name = open_source_parent(path)
            if parent_fd is None:
                return None
            flags = os.O_RDONLY
            if hasattr(os, 'O_NOFOLLOW'):
                flags |= os.O_NOFOLLOW
            try:
                try:
                    source_fd = os.open(name, flags, dir_fd=parent_fd)
                except FileNotFoundError:
                    return None
                except OSError as exc:
                    self._fail(
                        '读取 SimC 补丁状态失败',
                        f'补丁管理路径不是普通文件 {path}: {exc}', progress=20,
                    )
                source_stat = os.fstat(source_fd)
                if not stat.S_ISREG(source_stat.st_mode):
                    os.close(source_fd)
                    self._fail(
                        '读取 SimC 补丁状态失败',
                        f'补丁管理路径不是普通文件: {path}', progress=20,
                    )
                with os.fdopen(source_fd, 'rb') as source_file:
                    return source_file.read(), source_stat.st_mode & 0o777
            finally:
                os.close(parent_fd)

        def file_digest(path):
            state = read_source_state(path)
            return hashlib.sha256(state[0]).hexdigest() if state is not None else None

        def snapshot_source_files(paths):
            return {path: read_source_state(path) for path in paths}

        def replace_source_files(files):
            for path, state in files.items():
                parent_fd, name = open_source_parent(path, create=state is not None)
                if parent_fd is None:
                    continue
                temp_name = None
                try:
                    if state is None:
                        try:
                            os.unlink(name, dir_fd=parent_fd)
                            os.fsync(parent_fd)
                        except FileNotFoundError:
                            pass
                        except OSError as exc:
                            self._fail(
                                '写入 SimC 补丁源码失败',
                                f'无法安全删除补丁文件 {path}: {exc}', progress=20,
                            )
                        continue
                    content, mode = state
                    temp_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                    if hasattr(os, 'O_NOFOLLOW'):
                        temp_flags |= os.O_NOFOLLOW
                    for _attempt in range(100):
                        temp_name = f'.lmonitor-simc-source.{secrets.token_hex(12)}'
                        try:
                            source_fd = os.open(
                                temp_name, temp_flags, 0o600, dir_fd=parent_fd,
                            )
                            break
                        except FileExistsError:
                            continue
                    else:
                        self._fail(
                            '写入 SimC 补丁源码失败',
                            f'无法创建补丁临时文件: {path}', progress=20,
                        )
                    with os.fdopen(source_fd, 'wb') as temp_source:
                        os.fchmod(temp_source.fileno(), mode)
                        temp_source.write(content)
                        temp_source.flush()
                        os.fsync(temp_source.fileno())
                    os.replace(
                        temp_name, name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd,
                    )
                    temp_name = None
                    os.fsync(parent_fd)
                finally:
                    if temp_name is not None:
                        try:
                            os.unlink(temp_name, dir_fd=parent_fd)
                        except FileNotFoundError:
                            pass
                    os.close(parent_fd)

        overrides = self._patch_compatibility(patch_dir)
        patch_entries = []
        touched_paths = set()
        patch_names = {name for name in os.listdir(patch_dir) if name.endswith('.patch')} | set(overrides)
        for patch_name in sorted(patch_names):
            patch_content = (overrides[patch_name] if patch_name in overrides
                             else (Path(patch_dir) / patch_name).read_bytes())
            digest = hashlib.sha256(patch_content)
            if re.search(br'(?m)^\+\+\+ /dev/null(?:\t[^\r\n]*)?\r?$', patch_content):
                self._fail(
                    f'读取 SimC 补丁失败 {patch_name}',
                    '暂不支持补丁删除文件。',
                    progress=20,
                )
            numstat = subprocess.run(
                ['git', 'apply', '-z', '--numstat', '-'],
                cwd=self.simc_source_dir,
                input=patch_content,
                capture_output=True,
                timeout=30,
            )
            if numstat.returncode != 0:
                detail = (numstat.stderr or numstat.stdout or b'').decode(
                    'utf-8', errors='replace'
                ).strip()[-1000:]
                self._fail(f'读取 SimC 补丁失败 {patch_name}', detail, progress=20)
            numstat_output = numstat.stdout
            if isinstance(numstat_output, str):
                numstat_output = numstat_output.encode('utf-8')
            numstat_output = numstat_output or b''
            paths = []
            for record in numstat_output.split(b'\0'):
                if not record:
                    continue
                parts = record.split(b'\t', 2)
                if len(parts) != 3 or not parts[2]:
                    self._fail(
                        f'读取 SimC 补丁失败 {patch_name}',
                        '补丁包含无法安全解析的路径或 rename 记录。',
                        progress=20,
                    )
                try:
                    path = os.fsdecode(parts[2])
                except UnicodeDecodeError:
                    self._fail(
                        f'读取 SimC 补丁失败 {patch_name}',
                        '补丁路径编码无效。',
                        progress=20,
                    )
                if any(0xDC80 <= ord(character) <= 0xDCFF for character in path):
                    self._fail(
                        f'读取 SimC 补丁失败 {patch_name}',
                        '补丁路径不是有效 UTF-8。',
                        progress=20,
                    )
                safe_path_parts(path)
                paths.append(path)
                touched_paths.add(path)
            patch_entries.append({
                'name': patch_name,
                'sha256': digest.hexdigest(),
                'content': patch_content,
                'paths': paths,
            })

        current_chain = [
            {'name': entry['name'], 'sha256': entry['sha256']}
            for entry in patch_entries
        ]
        migrated_legacy_state = False
        migrated_hybrid_state = False
        migrated_replay_state = False
        migrated_trusted_prefix = 0
        legacy_backup = None
        migrated_expected_fingerprints = None
        legacy_patch_dir = str(
            cfg.get('simc_legacy_patch_dir')
            or os.path.join(settings.BASE_DIR, 'simc_legacy_patches')
        )
        if not had_ledger and os.path.isdir(legacy_patch_dir):
            revision_result = subprocess.run(
                ['git', 'rev-parse', 'HEAD'], cwd=self.simc_source_dir,
                capture_output=True, text=True, timeout=30,
            )
            if revision_result.returncode != 0:
                detail = (revision_result.stderr or revision_result.stdout or '').strip()[-1000:]
                self._fail('读取 SimC 旧补丁状态失败', detail or '无法读取源码 revision', progress=20)
            source_revision = revision_result.stdout.strip()
            revision_legacy_states = []
            matching_legacy_states = []
            for manifest_name in sorted(
                name for name in os.listdir(legacy_patch_dir) if name.endswith('.json')
            ):
                manifest_path = os.path.join(legacy_patch_dir, manifest_name)
                try:
                    with open(manifest_path, 'r', encoding='utf-8') as manifest_file:
                        manifest = json.load(manifest_file)
                except (json.JSONDecodeError, UnicodeError, OSError) as exc:
                    self._fail('读取 SimC 旧补丁状态失败', f'{manifest_name}: {exc}', progress=20)
                if (
                    not isinstance(manifest, dict)
                    or set(manifest) != {'base_revision', 'patch', 'files'}
                    or not re.fullmatch(r'[0-9a-fA-F]{40}', str(manifest.get('base_revision') or ''))
                    or not isinstance(manifest.get('patch'), str)
                    or os.path.basename(manifest['patch']) != manifest['patch']
                    or not isinstance(manifest.get('files'), dict)
                    or not manifest['files']
                    or not all(
                        isinstance(path, str) and path
                        and isinstance(digest, str)
                        and re.fullmatch(r'[0-9a-f]{64}', digest)
                        for path, digest in manifest['files'].items()
                    )
                ):
                    self._fail('读取 SimC 旧补丁状态失败', f'{manifest_name}: manifest 结构无效', progress=20)
                if manifest['base_revision'].lower() != source_revision.lower():
                    continue
                revision_legacy_states.append((manifest_name, manifest))
                if all(file_digest(path) == digest for path, digest in manifest['files'].items()):
                    matching_legacy_states.append((manifest_name, manifest))
            if len(matching_legacy_states) > 1:
                self._fail('读取 SimC 旧补丁状态失败', '多个旧补丁状态同时匹配。', progress=20)
            if matching_legacy_states:
                manifest_name, manifest = matching_legacy_states[0]
                legacy_patch_path = os.path.join(legacy_patch_dir, manifest['patch'])
                try:
                    with open(legacy_patch_path, 'rb') as legacy_patch_file:
                        legacy_patch_content = legacy_patch_file.read()
                except OSError as exc:
                    self._fail('读取 SimC 旧补丁状态失败', f'{manifest_name}: {exc}', progress=20)
                if re.search(
                    br'(?m)^(?:---|\+\+\+) /dev/null(?:\t[^\r\n]*)?\r?$',
                    legacy_patch_content,
                ):
                    self._fail('读取 SimC 旧补丁状态失败', '旧补丁不得新增或删除文件。', progress=20)
                numstat = subprocess.run(
                    ['git', 'apply', '-z', '--numstat', '-'], cwd=self.simc_source_dir,
                    input=legacy_patch_content, capture_output=True, timeout=30,
                )
                if numstat.returncode != 0:
                    detail = (numstat.stderr or numstat.stdout or b'').decode(
                        'utf-8', errors='replace'
                    ).strip()[-1000:]
                    self._fail('读取 SimC 旧补丁状态失败', detail, progress=20)
                legacy_paths = set()
                for record in (numstat.stdout or b'').split(b'\0'):
                    if not record:
                        continue
                    parts = record.split(b'\t', 2)
                    if len(parts) != 3 or not parts[2]:
                        self._fail('读取 SimC 旧补丁状态失败', '旧补丁路径无法安全解析。', progress=20)
                    path = os.fsdecode(parts[2])
                    if any(0xDC80 <= ord(character) <= 0xDCFF for character in path):
                        self._fail('读取 SimC 旧补丁状态失败', '旧补丁路径不是有效 UTF-8。', progress=20)
                    legacy_paths.add(path)
                if legacy_paths != set(manifest['files']):
                    self._fail('读取 SimC 旧补丁状态失败', '旧补丁路径与 manifest 不一致。', progress=20)

                def run_staged(args, cwd, patch_content=None):
                    result = subprocess.run(
                        args, cwd=cwd, input=patch_content,
                        capture_output=True, timeout=60,
                    )
                    if result.returncode != 0:
                        detail = (result.stderr or result.stdout or b'')
                        if isinstance(detail, bytes):
                            detail = detail.decode('utf-8', errors='replace')
                        self._fail('迁移 SimC 旧补丁状态失败', str(detail).strip()[-1000:], progress=20)

                final_paths = sorted(legacy_paths | touched_paths)
                with tempfile.TemporaryDirectory(prefix='lmonitor-simc-legacy-') as staged_dir:
                    base_files = {}
                    for path in final_paths:
                        base_result = subprocess.run(
                            ['git', 'show', f'{source_revision}:{path}'],
                            cwd=self.simc_source_dir, capture_output=True, timeout=30,
                        )
                        base_mode_result = subprocess.run(
                            ['git', 'ls-tree', source_revision, '--', path],
                            cwd=self.simc_source_dir, capture_output=True, text=True, timeout=30,
                        )
                        if base_result.returncode != 0 or base_mode_result.returncode != 0:
                            detail = (
                                base_result.stderr or base_result.stdout
                                or base_mode_result.stderr or base_mode_result.stdout or b''
                            )
                            if isinstance(detail, bytes):
                                detail = detail.decode('utf-8', errors='replace')
                            self._fail(
                                '迁移 SimC 旧补丁状态失败', str(detail).strip()[-1000:], progress=20,
                            )
                        mode_token = base_mode_result.stdout.split(None, 1)[0] if base_mode_result.stdout else ''
                        if mode_token not in {'100644', '100755'}:
                            self._fail(
                                '迁移 SimC 旧补丁状态失败',
                                f'HEAD 中的补丁管理路径不是普通文件: {path}', progress=20,
                            )
                        base_mode = int(mode_token[-3:], 8)
                        base_files[path] = (base_result.stdout, base_mode)
                        staged_path = os.path.join(staged_dir, path)
                        os.makedirs(os.path.dirname(staged_path), exist_ok=True)
                        with open(staged_path, 'wb') as staged_file:
                            staged_file.write(base_result.stdout)
                        os.chmod(staged_path, base_mode)
                    run_staged(['git', 'apply', '-'], cwd=staged_dir, patch_content=legacy_patch_content)

                    def staged_digest(path):
                        with open(os.path.join(staged_dir, path), 'rb') as staged_file:
                            return hashlib.sha256(staged_file.read()).hexdigest()

                    if not all(
                        staged_digest(path) == digest
                        for path, digest in manifest['files'].items()
                    ):
                        self._fail('迁移 SimC 旧补丁状态失败', '旧补丁与 manifest 指纹不一致', progress=20)
                    for path, (content, mode) in base_files.items():
                        staged_path = os.path.join(staged_dir, path)
                        with open(staged_path, 'wb') as staged_file:
                            staged_file.write(content)
                        os.chmod(staged_path, mode)
                    for entry in patch_entries:
                        compatibility_args = (
                            ['--ignore-space-change']
                            if entry['name'] == '0031-allow-partial-monk-hero-talent-probes.patch'
                            else []
                        )
                        run_staged(
                            ['git', 'apply', *compatibility_args, '-'],
                            cwd=staged_dir, patch_content=entry['content'],
                        )

                    mode_index_fd, mode_index = tempfile.mkstemp(
                        prefix='.lmonitor-simc-legacy-mode-index.',
                    )
                    os.close(mode_index_fd)
                    os.unlink(mode_index)
                    mode_env = os.environ.copy()
                    mode_env['GIT_INDEX_FILE'] = mode_index
                    current_modes = {}
                    try:
                        mode_read_tree = subprocess.run(
                            ['git', 'read-tree', source_revision], cwd=self.simc_source_dir,
                            env=mode_env, capture_output=True, timeout=30,
                        )
                        if mode_read_tree.returncode != 0:
                            detail = (mode_read_tree.stderr or mode_read_tree.stdout or b'').decode(
                                'utf-8', errors='replace'
                            ).strip()[-1000:]
                            self._fail(
                                '迁移 SimC 旧补丁状态失败', detail or '无法创建模式校验 index',
                                progress=20,
                            )
                        for entry in patch_entries:
                            compatibility_args = (
                                ['--ignore-space-change']
                                if entry['name'] == '0031-allow-partial-monk-hero-talent-probes.patch'
                                else []
                            )
                            mode_apply = subprocess.run(
                                ['git', 'apply', '--cached', *compatibility_args, '-'],
                                cwd=self.simc_source_dir, env=mode_env,
                                input=entry['content'], capture_output=True, timeout=30,
                            )
                            if mode_apply.returncode != 0:
                                detail = (mode_apply.stderr or mode_apply.stdout or b'').decode(
                                    'utf-8', errors='replace'
                                ).strip()[-1000:]
                                self._fail('迁移 SimC 旧补丁状态失败', detail, progress=20)
                        for path in final_paths:
                            mode_result = subprocess.run(
                                ['git', 'ls-files', '--stage', '--', path],
                                cwd=self.simc_source_dir, env=mode_env,
                                capture_output=True, text=True, timeout=30,
                            )
                            mode_token = (
                                mode_result.stdout.split(None, 1)[0]
                                if mode_result.returncode == 0 and mode_result.stdout else ''
                            )
                            if mode_token not in {'100644', '100755'}:
                                self._fail(
                                    '迁移 SimC 旧补丁状态失败',
                                    f'补丁重放后的路径不是普通文件: {path}', progress=20,
                                )
                            current_modes[path] = int(mode_token[-3:], 8)
                    finally:
                        for path in (mode_index, mode_index + '.lock'):
                            try:
                                os.unlink(path)
                            except FileNotFoundError:
                                pass

                    staged_files = {}
                    for path in final_paths:
                        staged_path = os.path.join(staged_dir, path)
                        if read_source_state(path) is None:
                            self._fail(
                                '迁移 SimC 旧补丁状态失败',
                                f'旧补丁管理路径不存在: {path}', progress=20,
                            )
                        with open(staged_path, 'rb') as staged_file:
                            staged_files[path] = (
                                staged_file.read(), current_modes[path],
                            )
                    migrated_expected_fingerprints = {
                        path: hashlib.sha256(staged_files[path][0]).hexdigest()
                        for path in touched_paths
                    }

                if not all(file_digest(path) == digest for path, digest in manifest['files'].items()):
                    self._fail('迁移 SimC 旧补丁状态失败', '源码指纹已变化', progress=20)
                legacy_backup = snapshot_source_files(final_paths)
                if any(state is None for state in legacy_backup.values()):
                    self._fail(
                        '迁移 SimC 旧补丁状态失败',
                        '旧补丁管理路径缺失。', progress=20,
                    )

                try:
                    replace_source_files(staged_files)
                except BaseException:
                    replace_source_files(legacy_backup)
                    raise
                migrated_legacy_state = True
                migrated_trusted_prefix = len(current_chain)
            elif revision_legacy_states:
                known_paths = sorted({
                    path
                    for _, manifest in revision_legacy_states
                    for path in manifest['files']
                })
                source_status = subprocess.run(
                    ['git', 'status', '--porcelain', '--untracked-files=no', '--', *known_paths],
                    cwd=self.simc_source_dir, capture_output=True, text=True, timeout=30,
                )
                if source_status.returncode != 0 or source_status.stdout.strip():
                    self._fail(
                        'SimC 旧补丁状态无法识别',
                        '源码 revision 命中已知旧部署，但完整文件指纹不匹配。',
                        progress=20,
                    )
        previous_chain = list(ledger.get('patches') or []) if had_ledger else []
        previous_files = dict(ledger.get('files') or {}) if had_ledger else {}
        if had_ledger:
            try:
                patch_entries = order_patch_entries(patch_entries, previous_chain)
            except ValueError as exc:
                self._fail('SimC 补丁链发生非追加变更', str(exc), progress=20)
            current_chain = [
                {'name': entry['name'], 'sha256': entry['sha256']}
                for entry in patch_entries
            ]
        trusted_prefix = migrated_trusted_prefix
        replay_states_by_prefix = {}
        live_states = {}
        final_files = None
        recovered_preapplied_suffix = False
        if not migrated_legacy_state:
            # Older updater revisions did not persist a patch ledger.  A simple
            # per-patch reverse check cannot identify an applied add-file patch
            # once a later patch has changed that new file.  Replay the chain in
            # an isolated Git index and trust only the longest prefix whose
            # complete touched-file fingerprints match the live checkout.
            index_fd, replay_index = tempfile.mkstemp(prefix='.lmonitor-simc-replay-index.')
            os.close(index_fd)
            os.unlink(replay_index)
            replay_env = os.environ.copy()
            replay_env['GIT_INDEX_FILE'] = replay_index
            managed_paths = {
                path for entry in patch_entries for path in entry['paths']
            }
            live_files = snapshot_source_files(managed_paths)

            def normalized_state(state):
                if state is None:
                    return None
                content, mode = state
                git_mode = 0o755 if mode & 0o111 else 0o644
                return hashlib.sha256(content).hexdigest(), git_mode

            live_states = {
                path: normalized_state(state) for path, state in live_files.items()
            }
            known_states = {path: set() for path in managed_paths}
            replay_states_by_prefix = {}

            def replay_index_files():
                files = {}
                for path in managed_paths:
                    expected = subprocess.run(
                        ['git', 'show', f':{path}'], cwd=self.simc_source_dir,
                        env=replay_env, capture_output=True, timeout=30,
                    )
                    if expected.returncode != 0:
                        files[path] = None
                        continue
                    index_entry = subprocess.run(
                        ['git', 'ls-files', '-s', '--', path], cwd=self.simc_source_dir,
                        env=replay_env, capture_output=True, text=True, timeout=30,
                    )
                    if index_entry.returncode != 0 or not index_entry.stdout.strip():
                        self._fail(
                            '识别 SimC 已应用补丁失败',
                            f'无法读取临时 index 文件模式: {path}',
                            progress=20,
                        )
                    mode_token = index_entry.stdout.split(None, 1)[0]
                    if mode_token not in {'100644', '100755'}:
                        self._fail(
                            '识别 SimC 已应用补丁失败',
                            f'补丁管理路径不是普通文件: {path}',
                            progress=20,
                        )
                    files[path] = (expected.stdout, int(mode_token[-3:], 8))
                return files

            def record_replay_state(files):
                states = {path: normalized_state(state) for path, state in files.items()}
                for path, state in states.items():
                    known_states[path].add(state)
                return states

            matching_prefix = None
            final_files = None
            replayed_count = 0
            preapplied_replay_observed = False

            def apply_replay_entry(entry):
                nonlocal preapplied_replay_observed
                compatibility_args = (
                    ['--ignore-space-change']
                    if entry['name'] == '0031-allow-partial-monk-hero-talent-probes.patch'
                    else []
                )
                args = ['git', 'apply', '--cached', *compatibility_args, '-']
                result = subprocess.run(
                    args,
                    cwd=self.simc_source_dir, env=replay_env,
                    input=entry['content'], capture_output=True, timeout=30,
                )
                if result.returncode == 0:
                    return result
                reverse = subprocess.run(
                    [
                        'git', 'apply', '--cached', '--reverse',
                        *compatibility_args, '--check', '-',
                    ],
                    cwd=self.simc_source_dir, env=replay_env,
                    input=entry['content'], capture_output=True, timeout=30,
                )
                if reverse.returncode == 0:
                    preapplied_replay_observed = True
                    return subprocess.CompletedProcess(
                        args, 0, stdout=b'', stderr=b'upstream already contains patch result',
                    )
                return result

            def reset_replay_index():
                result = subprocess.run(
                    ['git', 'read-tree', 'HEAD'], cwd=self.simc_source_dir,
                    env=replay_env, capture_output=True, timeout=30,
                )
                if result.returncode != 0:
                    detail = (result.stderr or result.stdout or b'').decode(
                        'utf-8', errors='replace'
                    ).strip()[-1000:]
                    self._fail(
                        '识别 SimC 已应用补丁失败', detail or '无法创建临时 Git index',
                        progress=20,
                    )

            try:
                replay_start = 0
                if had_ledger and current_chain[:len(previous_chain)] == previous_chain:
                    head_expected_paths = {
                        path
                        for entry in patch_entries[:len(previous_chain)]
                        for path in entry['paths']
                    }
                    head_ledger_shape_valid = (
                        set(previous_files) == head_expected_paths
                        and all(
                            isinstance(digest, str)
                            and re.fullmatch(r'[0-9a-f]{64}', digest)
                            for digest in previous_files.values()
                        )
                    )
                    head_ledger_files_match = head_ledger_shape_valid and all(
                        file_digest(path) == digest
                        for path, digest in previous_files.items()
                    )
                    if previous_chain and head_ledger_files_match:
                        candidate_starts = []
                        for candidate_start in range(len(previous_chain) + 1):
                            reset_replay_index()
                            candidate_valid = True
                            for entry in patch_entries[candidate_start:len(previous_chain)]:
                                if apply_replay_entry(entry).returncode != 0:
                                    candidate_valid = False
                                    break
                            if candidate_valid:
                                candidate_files = replay_index_files()
                                candidate_states = {
                                    path: normalized_state(state)
                                    for path, state in candidate_files.items()
                                }
                                if candidate_states == live_states:
                                    candidate_starts.append(candidate_start)
                        if len(candidate_starts) > 1:
                            if preapplied_replay_observed:
                                candidate_starts = [max(candidate_starts)]
                            else:
                                self._fail(
                                    '识别 SimC 已应用补丁失败',
                                    'ledger 对应多个可能的 HEAD 补丁前缀，拒绝猜测。', progress=20,
                                )
                        if candidate_starts:
                            # HEAD may already contain an updater-owned prefix.
                            # Reconstruct the declared ledger state from that
                            # exact prefix, then replay only the append-only suffix.
                            replay_start = candidate_starts[0]
                    elif had_ledger and previous_chain:
                        suffix_entries = patch_entries[len(previous_chain):]
                        suffix_paths = {
                            path for entry in suffix_entries for path in entry['paths']
                        }
                        previous_path_set = set(previous_files)
                        if suffix_entries and suffix_paths <= previous_path_set:
                            with tempfile.TemporaryDirectory(
                                prefix='lmonitor-simc-ledger-recovery-'
                            ) as recovery_dir:
                                for path in suffix_paths:
                                    source_state = read_source_state(path)
                                    if source_state is None:
                                        break
                                    recovery_path = os.path.join(recovery_dir, *path.split('/'))
                                    os.makedirs(os.path.dirname(recovery_path), exist_ok=True)
                                    with open(recovery_path, 'wb') as recovery_file:
                                        recovery_file.write(source_state[0])
                                    os.chmod(recovery_path, source_state[1])
                                else:
                                    recovery_valid = True
                                    for entry in reversed(suffix_entries):
                                        compatibility_args = (
                                            ['--ignore-space-change']
                                            if entry['name'] == '0031-allow-partial-monk-hero-talent-probes.patch'
                                            else []
                                        )
                                        reverse_check = subprocess.run(
                                            [
                                                'git', 'apply', '--reverse',
                                                *compatibility_args, '--check', '-',
                                            ],
                                            cwd=recovery_dir,
                                            input=entry['content'],
                                            capture_output=True,
                                            timeout=30,
                                        )
                                        if reverse_check.returncode != 0:
                                            recovery_valid = False
                                            break
                                        reverse_apply = subprocess.run(
                                            [
                                                'git', 'apply', '--reverse',
                                                *compatibility_args, '-',
                                            ],
                                            cwd=recovery_dir,
                                            input=entry['content'],
                                            capture_output=True,
                                            timeout=30,
                                        )
                                        if reverse_apply.returncode != 0:
                                            recovery_valid = False
                                            break
                                    if recovery_valid:
                                        for path, expected_digest in previous_files.items():
                                            recovery_path = os.path.join(recovery_dir, *path.split('/'))
                                            if not os.path.isfile(recovery_path):
                                                recovery_valid = False
                                                break
                                            with open(recovery_path, 'rb') as recovery_file:
                                                actual_digest = hashlib.sha256(
                                                    recovery_file.read()
                                                ).hexdigest()
                                            if actual_digest != expected_digest:
                                                recovery_valid = False
                                                break
                                        if recovery_valid:
                                            recovered_preapplied_suffix = True

                reset_replay_index()
                replay_files = replay_index_files()
                replay_states = record_replay_state(replay_files)
                replayed_count = replay_start
                replay_states_by_prefix[replay_start] = replay_states
                if replay_states == live_states:
                    matching_prefix = replay_start
                for index, entry in enumerate(
                    patch_entries[replay_start:], start=replay_start,
                ):
                    replay = apply_replay_entry(entry)
                    if replay.returncode != 0:
                        break
                    replayed_count = index + 1
                    replay_files = replay_index_files()
                    replay_states = record_replay_state(replay_files)
                    replay_states_by_prefix[replayed_count] = replay_states
                    if replay_states == live_states:
                        matching_prefix = replayed_count
                if replayed_count == len(patch_entries):
                    final_files = replay_files
            finally:
                for path in (replay_index, replay_index + '.lock'):
                    try:
                        os.unlink(path)
                    except FileNotFoundError:
                        pass
            if matching_prefix is None:
                if not had_ledger:
                    unknown_paths = sorted(
                        path for path, state in live_states.items()
                        if state not in known_states[path]
                    )
                    if unknown_paths or final_files is None:
                        detail = (
                            f'存在未知内容: {", ".join(unknown_paths)}'
                            if unknown_paths else '当前补丁链无法完整重放'
                        )
                        self._fail(
                            '识别 SimC 已应用补丁失败',
                            f'当前补丁涉及的源码文件不匹配 HEAD、完整前缀或已知阶段；{detail}',
                            progress=20,
                        )
                    legacy_backup = live_files
                    try:
                        replace_source_files(final_files)
                    except BaseException:
                        replace_source_files(legacy_backup)
                        raise
                    migrated_expected_fingerprints = {
                        path: hashlib.sha256(state[0]).hexdigest()
                        for path, state in final_files.items()
                        if state is not None
                    }
                    migrated_hybrid_state = True
                    trusted_prefix = len(current_chain)
            else:
                trusted_prefix = matching_prefix
                if trusted_prefix:
                    self.stdout.write(f'识别 SimC 已应用补丁前缀 {trusted_prefix}')
        if had_ledger:
            if current_chain[:len(previous_chain)] != previous_chain:
                self._fail(
                    'SimC 补丁链发生非追加变更',
                    '已应用补丁被删除、改名或改写；请先人工重置 SimC checkout 后重新应用补丁。',
                    progress=20,
                )
            expected_previous_paths = {
                path
                for entry in patch_entries[:len(previous_chain)]
                for path in entry['paths']
            }
            ledger_shape_valid = (
                isinstance(previous_files, dict)
                and set(previous_files) == expected_previous_paths
                and all(
                    isinstance(digest, str)
                    and re.fullmatch(r'[0-9a-f]{64}', digest)
                    for digest in previous_files.values()
                )
            )
            expected_previous_states = replay_states_by_prefix.get(len(previous_chain))
            ledger_files_match = ledger_shape_valid and all(
                file_digest(path) == digest for path, digest in previous_files.items()
            )
            if (
                not ledger_shape_valid
                or expected_previous_states is None
                or expected_previous_states != live_states
                or not ledger_files_match
            ):
                mismatch_parts = []
                if not ledger_shape_valid:
                    mismatch_parts.append('ledger 结构')
                if expected_previous_states is None:
                    mismatch_parts.append('声明前缀不存在')
                elif expected_previous_states != live_states:
                    mismatch_parts.append('完整内容或 Git mode')
                if not ledger_files_match:
                    mismatch_parts.append('文件指纹')
                self._fail(
                    'SimC 补丁 ledger 与源码不一致',
                    f'{"、".join(mismatch_parts)}不一致，拒绝继续。',
                    progress=20,
                )
            trusted_prefix = len(previous_chain)

        if (
            not migrated_legacy_state
            and not migrated_hybrid_state
            and trusted_prefix < len(current_chain)
        ):
            if final_files is None:
                self._fail(
                    '应用 SimC 补丁失败', '当前补丁链无法完整重放。', progress=20,
                )
            legacy_backup = snapshot_source_files(touched_paths)
            try:
                replace_source_files(final_files)
            except BaseException:
                replace_source_files(legacy_backup)
                raise
            migrated_expected_fingerprints = {
                path: hashlib.sha256(state[0]).hexdigest()
                for path, state in final_files.items()
                if state is not None
            }
            migrated_replay_state = True
            trusted_prefix = len(current_chain)

        changed = migrated_legacy_state or migrated_hybrid_state or migrated_replay_state
        for index, entry in enumerate(patch_entries):
            patch_name = entry['name']
            patch_content = entry['content']
            if index < trusted_prefix:
                continue
            compatibility_args = (
                ['--ignore-space-change']
                if patch_name == '0031-allow-partial-monk-hero-talent-probes.patch'
                else []
            )
            check = subprocess.run(
                ['git', 'apply', *compatibility_args, '--check', '-'],
                cwd=self.simc_source_dir,
                input=patch_content,
                capture_output=True,
                timeout=30,
            )
            if check.returncode == 0:
                applied = subprocess.run(
                    ['git', 'apply', *compatibility_args, '-'],
                    cwd=self.simc_source_dir,
                    input=patch_content,
                    capture_output=True,
                    timeout=30,
                )
                if applied.returncode != 0:
                    detail = (applied.stderr or applied.stdout or b'').decode(
                        'utf-8', errors='replace'
                    ).strip()[-1000:]
                    self._fail(
                        f'应用 SimC 补丁失败 {patch_name}',
                        detail or f'git apply 失败: {patch_name}',
                        progress=20,
                    )
                self.stdout.write(f'应用 SimC 补丁 {patch_name}')
                changed = True
                continue

            reverse = subprocess.run(
                ['git', 'apply', *compatibility_args, '--reverse', '--check', '-'],
                cwd=self.simc_source_dir,
                input=patch_content,
                capture_output=True,
                timeout=30,
            )
            if reverse.returncode == 0:
                continue
            detail = (check.stderr or check.stdout or b'').decode(
                'utf-8', errors='replace'
            ).strip()[-1000:]
            self._fail(
                f'SimC 补丁冲突 {patch_name}',
                detail or f'无法应用或识别 SimC 补丁: {patch_name}',
                progress=20,
            )

        def persist_patch_ledger():
            file_fingerprints = {path: file_digest(path) for path in sorted(touched_paths)}
            if (
                migrated_expected_fingerprints is not None
                and file_fingerprints != migrated_expected_fingerprints
            ):
                self._fail('记录 SimC 补丁状态失败', '迁移后的源码指纹已变化。', progress=20)
            missing_paths = [path for path, digest in file_fingerprints.items() if digest is None]
            if missing_paths:
                self._fail(
                    '记录 SimC 补丁状态失败',
                    f'暂不支持补丁删除文件: {", ".join(missing_paths)}',
                    progress=20,
                )
            next_ledger = {
                'patches': current_chain,
                'files': file_fingerprints,
            }
            fd, temp_path = tempfile.mkstemp(
                prefix='.lmonitor-applied-patches.', suffix='.tmp', dir=git_dir, text=True,
            )
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, 'w', encoding='utf-8') as ledger_file:
                    json.dump(next_ledger, ledger_file, ensure_ascii=False, indent=2, sort_keys=True)
                    ledger_file.write('\n')
                    ledger_file.flush()
                    os.fsync(ledger_file.fileno())
                os.replace(temp_path, ledger_path)
                directory_fd = os.open(git_dir, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            finally:
                if os.path.exists(temp_path):
                    os.unlink(temp_path)

        try:
            persist_patch_ledger()
        except BaseException:
            if legacy_backup is not None:
                replace_source_files(legacy_backup)
                if ledger_backup_content is not None:
                    fd, rollback_ledger_path = tempfile.mkstemp(
                        prefix='.lmonitor-ledger-rollback.', suffix='.tmp', dir=git_dir,
                    )
                    try:
                        os.fchmod(fd, 0o600)
                        with os.fdopen(fd, 'wb') as rollback_ledger:
                            rollback_ledger.write(ledger_backup_content)
                            rollback_ledger.flush()
                            os.fsync(rollback_ledger.fileno())
                        os.replace(rollback_ledger_path, ledger_path)
                    finally:
                        if os.path.exists(rollback_ledger_path):
                            os.unlink(rollback_ledger_path)
                else:
                    try:
                        os.unlink(ledger_path)
                    except FileNotFoundError:
                        pass
            raise
        if migrated_legacy_state:
            self.stdout.write(f'迁移 SimC 旧补丁状态 {manifest_name}')
        if migrated_hybrid_state:
            self.stdout.write('恢复 SimC 已知跨前缀补丁状态')
        return changed

    def _apply_patches_only(self, threads=1):
        if not hasattr(self, 'simc_source_dir'):
            self.simc_source_dir, self.simc_build_dir, self.simc_binary_path = self._resolve_paths()
        binary_stale = self._binary_needs_patch_rebuild()
        revision_unpromoted = False
        publication_incomplete = False
        catalog_build_differs = False
        row = getattr(self, 'row', None)
        current_version = getattr(row, 'current_version', None)
        target_build = str(getattr(self, 'wow_build_override', '') or '').strip()
        git_hash = (
            self._get_git_hash()
            if isinstance(current_version, str) or target_build else ''
        )
        revision_unpromoted = (
            isinstance(current_version, str)
            and not self._revision_matches_git_hash(current_version, git_hash)
        )
        update_progress = getattr(row, 'update_progress', None)
        publication_incomplete = (
            getattr(row, 'is_updating', None) is True
            or (isinstance(update_progress, int) and update_progress < 100)
        )
        if target_build and re.fullmatch(r'[0-9a-fA-F]{40}', str(git_hash or '')):
            catalog_build_differs = str(getattr(row, 'game_build', '') or '').strip() != target_build
        if (not binary_stale and not revision_unpromoted
                and not publication_incomplete and not catalog_build_differs):
            self.stdout.write('SimC 本地补丁已存在，无需重新编译')
            return False
        self._update_binary(do_pull=False, threads=threads, apply_patches=True)
        return True

    def _binary_needs_patch_rebuild(self):
        """Recover from a missing/stale/broken binary after a prior patch application."""
        if not os.path.isfile(self.simc_binary_path):
            return True
        cfg = getattr(settings, 'SIMC_CONFIG', {}) or {}
        patch_dir = str(
            cfg.get('simc_patch_dir') or os.path.join(settings.BASE_DIR, 'simc_patches')
        )
        binary_mtime = os.path.getmtime(self.simc_binary_path)
        if os.path.isdir(patch_dir):
            for patch_name in os.listdir(patch_dir):
                if patch_name.endswith('.patch') and os.path.getmtime(
                    os.path.join(patch_dir, patch_name)
                ) > binary_mtime:
                    return True
        try:
            result, output = self._probe_binary(self.simc_binary_path)
        except (OSError, subprocess.SubprocessError):
            return True
        return result.returncode != 0 or 'simulationcraft' not in str(output or '').lower()

    def _update_binary(self, do_pull=True, threads=1, apply_patches=True):
        self._set_status(progress=1, status='准备更新 SimC', error='', updating=True)
        upstream_source_dir = self.simc_source_dir
        upstream_build_dir = self.simc_build_dir
        active_binary_path = self.simc_binary_path
        candidate_source_dir = None
        promoted_backup = ''
        try:
            if not os.path.isdir(upstream_source_dir):
                self._fail('源码目录不存在', f'SimC 源码目录不存在: {upstream_source_dir}', progress=0)

            if do_pull:
                # The upstream checkout is never used as a patch/build tree.  In
                # particular, do not auto-commit its local changes before pulling.
                result = self._pull_rebase()
                self.stdout.write((result.stdout or '').strip())

            git_hash = self._get_git_hash()
            if not re.fullmatch(r'[0-9a-fA-F]{40}', str(git_hash or '')):
                self._fail('源码版本无效', '无法取得有效的 40 位 hexadecimal SimC git SHA', progress=1)
            version = self._get_git_version()
            self.stdout.write(f'编译版本: {version}')

            candidate_source_dir, candidate_build_dir = self._prepare_patched_candidate(
                git_hash, apply_patches=apply_patches,
            )
            self.simc_source_dir = candidate_source_dir
            self.simc_build_dir = candidate_build_dir
            candidate_binary_path = os.path.join(candidate_build_dir, 'simc')

            if threads != 1:
                self.stdout.write('共享生产主机固定单任务编译，已忽略较高并行度请求')
            self._compile_binary(candidate_source_dir, candidate_build_dir)

            self._set_status(progress=90, status='验证 SimC 二进制', error='', updating=True)
            if not os.path.isfile(candidate_binary_path):
                self._fail('编译产物不存在', f'编译产物不存在: {candidate_binary_path}', progress=90)
            result, binary_output = self._probe_binary(candidate_binary_path)
            if result.returncode != 0 or 'SimulationCraft' not in binary_output:
                self._fail('二进制验证失败', f'二进制验证失败: {binary_output[:500]}', progress=90)

            parsed_version = self._parse_version(binary_output)
            if parsed_version:
                version = f'{parsed_version}-{git_hash}'

            # Publish only after compilation and ordinary binary validation.  The
            # old binary is kept until resource import and DB promotion succeed.
            promoted_backup = self._promote_candidate_binary(candidate_binary_path)
            self.simc_binary_path = candidate_binary_path
            self._sync_generated_inputs(
                git_hash=git_hash, binary_path=candidate_binary_path,
                binary_revision=git_hash)

            self.simc_source_dir = upstream_source_dir
            self.simc_build_dir = upstream_build_dir
            self.simc_binary_path = active_binary_path
            self.row.simc_path = self._stored_simc_path()
            self.row.current_version = git_hash
            self.row.latest_version = git_hash
            self.row.last_error = ''
            self.row.is_updating = False
            self.row.update_progress = 100
            self.row.update_status = f'编译完成 {version}'
            now = timezone.now()
            self.row.last_checked_at = now
            self.row.last_updated_at = now
            self.row.save(update_fields=[
                'simc_path', 'current_version', 'latest_version', 'last_error', 'is_updating',
                'update_progress', 'update_status', 'last_checked_at', 'last_updated_at'
            ])
            self._discard_promoted_backup(promoted_backup)
            promoted_backup = ''
            self._refresh_skill_damage_after_dbc_update()
            self.stdout.write(self.style.SUCCESS(f'编译完成！版本: {version}, 路径: {self.simc_binary_path}'))
        except CommandError:
            if promoted_backup:
                self.simc_binary_path = active_binary_path
                self._restore_promoted_binary(promoted_backup)
                promoted_backup = ''
            raise
        except Exception as exc:
            if promoted_backup:
                self.simc_binary_path = active_binary_path
                self._restore_promoted_binary(promoted_backup)
                promoted_backup = ''
            self._fail('SimC 更新失败', str(exc), progress=0)
        finally:
            self.simc_source_dir = upstream_source_dir
            self.simc_build_dir = upstream_build_dir
            self.simc_binary_path = active_binary_path
            if candidate_source_dir:
                self._remove_candidate_worktree(candidate_source_dir)


    def _compile_binary(self, source_dir=None, build_dir=None):
        source_dir = source_dir or self.simc_source_dir
        build_dir = build_dir or self.simc_build_dir
        budget = read_budget()
        status = f'编译 SimC：单任务，内存预算 {budget.memory // (1024 ** 2)}MB，优先使用资源隔离'
        self._set_status(progress=30, status=status, error='', updating=True)
        self.stdout.write(status)
        for warning in budget.warnings:
            self.stdout.write(warning)
        os.makedirs(build_dir, exist_ok=True)
        log_path = run_build(
            source_dir, build_dir,
            os.path.join(settings.BASE_DIR, '.cache', 'simc-build-logs'), budget,
        )
        self.stdout.write(f'编译日志：{log_path}')

    def _refresh_skill_damage_after_dbc_update(self):
        try:
            snapshot = SimcSkillDamageSnapshotService.refresh_after_dbc_update()
        except Exception as exc:
            self.stderr.write(self.style.WARNING(f'技能伤害 DBC 快照刷新失败: {exc}'))
            return None
        if snapshot:
            self.stdout.write(
                self.style.SUCCESS(
                    f'技能伤害 DBC 快照已刷新: {snapshot.game_build} / {snapshot.simc_revision}'
                )
            )
        else:
            self.stdout.write('技能伤害 DBC 未变化，无需刷新快照')
        return snapshot

    @staticmethod
    def _revision_matches_git_hash(current_version, git_hash):
        """Accept canonical SHA or one legacy version string ending in its git prefix."""
        current = str(current_version or '').strip().lower()
        revision = str(git_hash or '').strip().lower()
        if not re.fullmatch(r'[0-9a-f]{40}', revision):
            return False
        if current == revision:
            return True
        match = re.search(r'(?:^|[-.])([0-9a-f]{7,39})$', current)
        return bool(match and revision.startswith(match.group(1)))

    def _get_git_hash(self):
        try:
            # Revision-keyed APL and symbol facts require the collision-resistant
            # canonical commit id, not a presentation abbreviation.
            r = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=self.simc_source_dir, capture_output=True, text=True, timeout=10)
            return r.stdout.strip() if r.returncode == 0 else ''
        except Exception:
            return ''

    def _get_git_version(self):
        git_hash = self._get_git_hash()
        try:
            cmake_path = os.path.join(self.simc_source_dir, 'CMakeLists.txt')
            version = git_hash or 'unknown'
            if os.path.isfile(cmake_path):
                with open(cmake_path, encoding='utf-8', errors='ignore') as f:
                    content = f.read()
                major = re.search(r'SC_MAJOR_VERSION\s*=\s*"?(\d+)"?', content)
                minor = re.search(r'SC_MINOR_VERSION\s*=\s*"?(\d+)"?', content)
                if major and minor:
                    version = f'{major.group(1)}.{minor.group(1)}-{git_hash}' if git_hash else f'{major.group(1)}.{minor.group(1)}'
            return version
        except Exception:
            return git_hash or 'unknown'

    def _parse_version(self, text):
        m = re.search(r'SimulationCraft\s+([^\s]+)', text or '')
        return m.group(1) if m else None

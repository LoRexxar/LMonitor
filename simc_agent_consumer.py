#!/usr/bin/env python3
"""Standalone SimC execution agent.

Requires only Python 3 and a SimulationCraft binary. It never imports Django or
opens the LMonitor database; all coordination goes through the control-plane API.
"""
from __future__ import annotations

import argparse
import base64
import errno
import shutil
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
import hashlib
import ipaddress
import json
import logging
import locale
import math
import os
import platform as platform_module
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import random
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

VERSION = '1.4.0'
PROTOCOL_VERSION = 1
MAX_REPORT_BYTES = 20 * 1024 * 1024
COMPLETION_TEXT_MAX_BYTES = 256 * 1024
# A short foreground retry only covers a brief response loss.  Durable delivery
# is handled by the local completion outbox before the Agent can claim again.
COMPLETION_ATTEMPTS = 3
COMPLETION_RETRY_DELAY_SECONDS = 0.25
COMPLETION_RETRY_MAX_DELAY_SECONDS = 2.0
# A control-plane restart can briefly return a 5xx or close the connection
# before the web process is ready again. Registration must survive that window
# in the long-running Agent process instead of becoming a fatal exit.
CONTROL_PLANE_RETRY_DELAY_SECONDS = 1.0
CONTROL_PLANE_RETRY_MAX_DELAY_SECONDS = 30.0
TRUSTED_REPOSITORY_URLS = {
    'git@github.com:LoRexxar/LMonitor.git',
    'https://github.com/LoRexxar/LMonitor.git',
}
# LMonitor itself is updated from master. SimC is a separate checkout and its
# production branch is midnight; never infer this from the checkout's current
# branch (an old agent may have been initialized on master).
UPDATE_BRANCH = 'master'
SIMC_UPDATE_BRANCH = 'midnight'
TRUSTED_SIMC_REPOSITORY_URLS = {
    'git@github.com:simulationcraft/simc.git',
    'https://github.com/simulationcraft/simc.git',
}
# SimC's HTML report renderer itself requires an installed ``en_US`` locale.
# Do not overwrite the host locale here: setting ``LC_ALL=C`` makes the renderer
# attempt unavailable POSIX ``en_US`` locale names and fail before producing HTML.
LOGGER_NAME = 'lmonitor.simc_agent'
SIMC_HTML_REPORT_SOURCE = Path('engine') / 'report' / 'report_html_sim.cpp'
SIMC_HTML_LOCALE_PATCH_VERSION = 1
# This application-owned allowlist deliberately excludes Backend exporter patches.
# No config, task or control-plane payload may supply a patch path.
SIMC_NATIVE_PATCH = Path('simc_patches') / '0063-luminescent-phoenixblade.patch'
SIMC_NATIVE_PATCH_COMPAT_FALLBACK = (
    Path('simc_patches') / 'compatibility' / '3071974863886fe9e79f88f6c6b2dad9f69034e3'
    / '0063-3071974-compatible.patch'
)
SIMC_HTML_LOCALE_FALLBACK = '''  catch ( const std::runtime_error& )
  {
    // backup spelling for CI
    try
    {
      std::locale::global( std::locale( "en_US.utf8" ) );
    }
    catch ( const std::runtime_error& )
    {
      std::locale::global( std::locale::classic() );
    }
  }'''


def _read_simc_native_patch(revision: str | None = None) -> bytes:
    """仅加载随 Agent 发布的 0063 或对应修订清单中绑定的替代补丁。"""
    return _native_patch_binding(revision)[0]


def _native_patch_binding(revision: str | None) -> tuple[bytes, bool]:
    """返回补丁及其是否由精确修订独占绑定，不能按内容是否相同推断绑定。"""
    path = Path(__file__).resolve().parent / SIMC_NATIVE_PATCH
    try:
        if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
            raise APIError(f'managed SimC native patch is missing or unsafe: {SIMC_NATIVE_PATCH}')
        contents = path.read_bytes()
        if not contents.strip():
            raise APIError(f'managed SimC native patch is empty: {SIMC_NATIVE_PATCH}')
        if revision is None:
            return contents, False
        if not re.fullmatch(r'[0-9a-f]{40}', revision):
            raise APIError('invalid SimC native patch revision')
        compatibility = path.parent / 'compatibility'
        directory = compatibility / revision
        manifest_path = directory / 'manifest.json'
        for entry in (compatibility, directory, manifest_path):
            try:
                mode = entry.lstat().st_mode
            except FileNotFoundError:
                return contents, False
            if (entry.is_symlink() or getattr(entry, 'is_junction', lambda: False)()
                    or not (stat.S_ISREG(mode) if entry == manifest_path else stat.S_ISDIR(mode))):
                raise APIError('unsafe SimC native patch manifest path')
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        if (not isinstance(manifest, dict) or type(manifest.get('schema_version')) is not int
                or manifest['schema_version'] != 1 or manifest.get('revision') != revision
                or not isinstance(manifest.get('patches'), list) or not manifest['patches']):
            raise APIError('invalid SimC native patch manifest')
        overrides = {}
        for item in manifest['patches']:
            if not isinstance(item, dict):
                raise APIError('invalid SimC native patch entry')
            name, replacement = item.get('original_name'), item.get('replacement')
            for filename in (name, replacement):
                if (not isinstance(filename, str) or '..' in filename
                        or not re.fullmatch(r'[A-Za-z0-9_.-]+\.patch', filename)):
                    raise APIError('unsafe SimC native patch filename')
            if name in overrides or not all(
                    isinstance(item.get(field), str) and re.fullmatch(r'[0-9a-f]{64}', item[field])
                    for field in ('original_sha256', 'replacement_sha256')):
                raise APIError('invalid SimC native patch binding')
            overrides[name] = item
        binding = overrides.get(path.name)
        if binding is None:
            return contents, False
        if hashlib.sha256(contents.replace(b'\r\n', b'\n')).hexdigest() != binding['original_sha256']:
            raise APIError('SimC native patch original hash mismatch')
        replacement_path = directory / binding['replacement']
        if replacement_path.is_symlink() or not replacement_path.is_file():
            raise APIError('unsafe SimC native patch replacement')
        adapted = replacement_path.read_bytes().replace(b'\r\n', b'\n')
        if not adapted.strip() or hashlib.sha256(adapted).hexdigest() != binding['replacement_sha256']:
            raise APIError('SimC native patch replacement hash mismatch')
        if revision == '5ed15ac26a4bc46af5a8047d27c13142d4461f63':
            from simc_patches.variants.enhancement125 import variant
            variants = path.parent / 'variants'
            for suffix in (variants / 'enhancement125' / 'default.patch',
                           variants / 'midnight71601' / 'combined.patch'):
                if suffix.is_symlink() or not suffix.is_file():
                    raise APIError('missing managed 71601 patch')
                adapted += suffix.read_bytes().replace(b'\r\n', b'\n')
            if hashlib.sha256(adapted).hexdigest() != variant.DEFAULT_PATCH:
                raise APIError('71601 native patch digest mismatch')
        return adapted, True
    except ValueError as exc:
        raise APIError('invalid SimC native patch manifest JSON') from exc
    except OSError as exc:
        raise APIError(f'cannot read managed SimC native patch: {exc}') from exc


def _native_patch_candidates(revision: str | None):
    contents, bound = _native_patch_binding(revision)
    yield contents
    if bound:
        return
    path = Path(__file__).resolve().parent
    try:
        for part in SIMC_NATIVE_PATCH_COMPAT_FALLBACK.parts:
            path /= part
            if path.is_symlink() or getattr(path, 'is_junction', lambda: False)():
                raise APIError('unsafe SimC native patch fallback path')
        if path.is_file():
            fallback = path.read_bytes().replace(b'\r\n', b'\n')
            if fallback.strip():
                yield fallback
    except OSError as exc:
        raise APIError(f'cannot read SimC native patch fallback: {exc}') from exc


def _git_native_patch(source: Path, contents: bytes, *flags: str) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            ['git', '-C', str(source), 'apply', *flags, '-'],
            input=contents, capture_output=True, timeout=60, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise APIError(f'SimC native patch command failed: {exc}') from exc


_PHOENIX_REVISION = '6555dfdacb616da4e57ae7e8e7b064d7cb4e3362'
_PHOENIX_PATCH = 'ffc3435e5722ff517bad10352dbb44c40d2b417a21b7f395bdcdc18f5488a9b9'
_PHOENIX_FILE = 'engine/player/unique_gear_midnight.cpp'
_PHOENIX_RESULT = '3ac39ac7a9578d558f16b80fdea4a73674a52f77d15816d5d143b86298f0f108'


def _phoenix_upgrade(source: Path, contents: bytes) -> bytes:
    """仅接受已完整应用旧 0063 的文件，后续仍须整包反向校验。"""
    split = contents.find(b'\ndiff --git ') + 1
    if not split or hashlib.sha256(contents[:split]).hexdigest() != _PHOENIX_PATCH:
        return b''
    path = source / _PHOENIX_FILE
    if (not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(source.resolve())
            or hashlib.sha256(path.read_bytes().replace(b'\r\n', b'\n')).hexdigest() != _PHOENIX_RESULT):
        return b''
    if _git_native_patch(source, contents[:split], '--reverse', '--check').returncode:
        raise APIError('SimC native patch conflicts (0063): known legacy file matched; legacy reverse check failed')
    if _git_native_patch(source, contents[split:], '--check').returncode:
        raise APIError('SimC native patch conflicts (0063): known legacy file matched; remaining patch check failed')
    return contents[split:]


def _select_simc_native_patch(source: Path, revision: str | None) -> tuple[bytes, bytes]:
    """只读探测，返回完整补丁与隔离副本待应用的差分。"""
    for contents in _native_patch_candidates(revision):
        checked = _git_native_patch(source, contents, '--check')
        if checked.returncode == 0:
            return contents, contents
        if _git_native_patch(source, contents, '--reverse', '--check').returncode == 0:
            return contents, b''
        if revision == _PHOENIX_REVISION:
            pending = _phoenix_upgrade(source, contents)
            if pending:
                return contents, pending
    if revision == _PHOENIX_REVISION:
        raise APIError('SimC native patch conflicts (0063): target patch check failed; no exact legacy match')
    raise APIError('SimC native patch conflicts with the build source: ' +
                   checked.stderr.decode('utf-8', errors='replace')[-4000:])


def _resolve_simc_native_patch(source: Path, revision: str | None = None) -> bytes:
    return _select_simc_native_patch(source, revision)[0]


def _apply_simc_native_patch(build_source: Path, *, revision: str | None = None) -> str:
    """Apply a single frozen patch to the isolated copy, never the upstream tree."""
    contents, pending = _select_simc_native_patch(build_source, revision)
    if pending:
        applied = _git_native_patch(build_source, pending)
        if applied.returncode != 0:
            raise APIError('SimC native patch application failed: ' +
                           applied.stderr.decode('utf-8', errors='replace')[-4000:])
        reverse = _git_native_patch(build_source, contents, '--reverse', '--check')
        if reverse.returncode != 0:
            raise APIError('SimC native patch conflicts with the build source: ' +
                           reverse.stderr.decode('utf-8', errors='replace')[-4000:])
    return hashlib.sha256(contents).hexdigest()


def prepare_simc_html_build_source(source: Path, build_source: Path, *, revision: str | None = None) -> str:
    """Copy source, apply the managed native patch, then the optional locale fix.

    An absent HTML renderer only disables the locale workaround, not the native
    patch. Return the digest of the exact bytes successfully replayed/checked.
    """
    shutil.copytree(source, build_source, symlinks=True, copy_function=shutil.copyfile)
    native_digest = _apply_simc_native_patch(build_source, revision=revision)
    report_path = build_source / SIMC_HTML_REPORT_SOURCE
    if not report_path.is_file():
        return native_digest
    try:
        report = report_path.read_text(encoding='utf-8')
    except (OSError, UnicodeError) as exc:
        raise APIError(f'cannot read SimC HTML report renderer: {exc}') from exc
    original = '''  catch ( const std::runtime_error& )
  {
    // backup spelling for CI
    std::locale::global( std::locale( "en_US.utf8" ) );
  }'''
    if original not in report:
        raise APIError('SimC HTML locale fallback source is not recognized')
    report_path.write_text(report.replace(original, SIMC_HTML_LOCALE_FALLBACK, 1), encoding='utf-8')
    return native_digest


def agent_revision(repository: Path | None = None) -> str:
    repository = (repository or Path(__file__).resolve().parent).expanduser().resolve()
    try:
        result = subprocess.run(
            ['git', '-C', str(repository), 'rev-parse', 'HEAD'],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ''
    revision = result.stdout.strip().lower()
    return revision if result.returncode == 0 and re.fullmatch(r'[0-9a-f]{40}', revision) else ''


def agent_upstream_revision(repository: Path | None = None) -> str:
    """Report the checked-out trusted upstream revision, not a local merge commit.

    Automatic updates may commit operator changes locally and merge the deployed
    upstream revision.  The local merge commit is intentionally not deployable
    identity: the control plane must gate this Agent on the exact upstream
    source revision it incorporated.
    """
    repository = (repository or Path(__file__).resolve().parent).expanduser().resolve()
    try:
        result = subprocess.run(
            ['git', '-C', str(repository), 'rev-parse', '--verify', f'origin/{UPDATE_BRANCH}'],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return agent_revision(repository)
    revision = result.stdout.strip().lower()
    return revision if result.returncode == 0 and re.fullmatch(r'[0-9a-f]{40}', revision) else agent_revision(repository)


def agent_revision_contains(required_revision: str, repository: Path | None = None) -> bool:
    """Return whether the required control-plane commit is in this checkout."""
    required_revision = str(required_revision).strip().lower()
    if not re.fullmatch(r'[0-9a-f]{40}', required_revision):
        return False
    repository = (repository or Path(__file__).resolve().parent).expanduser().resolve()
    current_revision = agent_revision(repository)
    if not current_revision:
        return False
    try:
        result = subprocess.run(
            ['git', '-C', str(repository), 'merge-base', '--is-ancestor',
             required_revision, current_revision],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def configure_logging(log_path: str, *, max_bytes: int = 10 * 1024 * 1024,
                      backup_count: int = 5) -> logging.Logger:
    """Create a process-local rotating log without exposing Agent credentials."""
    path = Path(log_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)
    file_handler = RotatingFileHandler(
        path, maxBytes=max_bytes, backupCount=backup_count, encoding='utf-8',
    )
    if not _is_windows():
        os.chmod(path, 0o600)
    formatter = logging.Formatter('%(asctime)s %(levelname)s %(message)s')
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)
    return logger


def _scene_file(binary):
    info = binary.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _scene_hash(binary):
    digest = hashlib.sha256()
    with binary.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _probe_dw(binary, build=None):
    from simc_patches.variants.enhancement125 import variant
    for flag in (0, 1):
        try:
            check = subprocess.run([str(binary), 'ptr=1', 'strict_parsing=1', 'item_db_source=local',
                'iterations=1', 'max_time=1', 'threads=1', 'shaman=Probe', 'spec=enhancement', 'level=90',
                f'{variant.OPTION}={flag}', 'actions=/auto_attack'], capture_output=True,
                timeout=15, stdin=subprocess.DEVNULL)
        except (subprocess.TimeoutExpired, OSError):
            return False
        if check.returncode or ((build or variant.BUILD) + ' PTR').encode() not in check.stdout:
            return False
    return True


def _activate_pair(target, temporary, metadata):
    """先备妥同代文件。标记替换失败时旧标记仍在，用备份副本恢复程序。"""
    marker = Path(str(target) + '.lmonitor-build.json')
    if marker.is_symlink() or (marker.exists() and not marker.is_file()):
        raise APIError('unsafe SimC build marker')
    stage = marker.with_name(f'.{marker.name}.{uuid.uuid4().hex}')
    stage.write_text(json.dumps(metadata), encoding='utf-8')
    if not _is_windows():
        os.chmod(stage, 0o600)
    backup = None
    if target.exists():
        backup = Path(tempfile.mkdtemp(prefix=f'.{target.name}.previous-', dir=target.parent))
        shutil.copy2(target, backup / target.name)
        if marker.exists():
            shutil.copy2(marker, backup / marker.name)
        logging.getLogger(LOGGER_NAME).info('SimC previous build: %s', backup)
    os.replace(temporary, target)
    try:
        os.replace(stage, marker)
    except OSError:
        if backup:
            restore = backup / 'restore'
            shutil.copy2(backup / target.name, restore)
            os.replace(restore, target)
        else:
            os.replace(target, temporary)
        raise


def _scene_probe(binary, ptr):
    """仅供场景择优。旧版无参探测没有修订号，必须实际运行最小本地角色。"""
    check = subprocess.run([str(binary), f'ptr={int(ptr)}', 'item_db_source=local', 'iterations=1',
                            'max_time=1', 'threads=1', 'warrior=Probe', 'spec=fury', 'level=80',
                            'actions=/auto_attack'], capture_output=True, timeout=15, stdin=subprocess.DEVNULL)
    banners = re.findall(rb'(?m)^SimulationCraft [^\r\n]*', check.stdout + b'\n' + check.stderr)
    if check.returncode or len(banners) != 1:
        return None
    match = re.search(rb'World of Warcraft (\d+\.\d+\.\d+\.\d+) (Live|PTR)\b'
                      rb'[^\r\n]*?git build \S+ ([0-9a-fA-F]{7,40})(?=[,)\s]|$)', banners[0])
    if match and (match[2] == b'PTR') == ptr:
        return match[1].decode(), match[3].decode().lower()


def _completion_output(text, limit):
    """截尾时保留唯一的引擎横幅。重复横幅不能截成单份可信证据。"""
    if len(text.encode('utf-8')) <= limit:
        return text
    pattern = r'(?m)^(?:Nothing to sim! )?SimulationCraft [^\r\n]*World of Warcraft [^\r\n]*'
    lines = re.findall(pattern, text)
    prefix = lines[0] + '\n' if len(lines) == 1 and len(lines[0]) <= 1024 else ''
    return prefix + _utf8_tail(re.sub(pattern, '', text), limit - len(prefix.encode('utf-8')))


def _utf8_tail(value: str, max_bytes: int) -> str:
    encoded = value.encode('utf-8', errors='replace')
    if len(encoded) <= max_bytes:
        return encoded.decode('utf-8')
    return encoded[-max_bytes:].decode('utf-8', errors='ignore')


class ConfigError(ValueError):
    pass


class APIError(RuntimeError):
    def __init__(self, message: str, status: int | None = None,
                 details: dict[str, Any] | None = None):
        self.status = status
        self.details = details or {}
        super().__init__(message)


class RunCancelled(APIError):
    """控制端已明确确认 Run 取消，必须停止上传和回传。"""


def _raise_if_run_cancelled(exc: APIError) -> None:
    # 兼容旧控制端的明确错误文案；不能把普通 409 或其他 4xx 当作取消。
    if exc.status == 409 and (
        exc.details.get('code') == 'run_cancelled'
        or exc.details.get('error') == 'Run was cancelled'
    ):
        raise RunCancelled('Run was cancelled', 409, exc.details) from exc


def _is_transient_control_plane_error(exc: Exception) -> bool:
    """Return whether an API failure is safe to retry without changing state."""
    return isinstance(exc, APIError) and (exc.status is None or 500 <= exc.status < 600)


def _is_windows() -> bool:
    return os.name == 'nt'


def _is_executable_regular_file(path: Path) -> bool:
    """Validate an execution target without applying POSIX mode bits on Windows."""
    return path.is_file() and (_is_windows() or os.access(path, os.X_OK))


def _simc_binary_name() -> str:
    return 'simc.exe' if _is_windows() else 'simc'


def _fsync_directory(path: Path) -> None:
    """Persist a directory entry where the platform exposes POSIX directory fsync."""
    if _is_windows():
        return
    directory_fd = os.open(path, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def _stable_host_identifier() -> str:
    for path in ('/etc/machine-id', '/var/lib/dbus/machine-id'):
        try:
            value = Path(path).read_text(encoding='ascii').strip()
            if value:
                return hashlib.sha256(value.encode('ascii')).hexdigest()
        except OSError:
            pass
    material = f'{platform_module.node()}:{uuid.getnode()}'
    return hashlib.sha256(material.encode('utf-8')).hexdigest()


def _default_agent_name(host_identifier: str) -> str:
    """Return a server-valid, stable display name without exposing host data."""
    return f'simc-agent-{host_identifier[:12]}'


def _discover_simc_source_path(simc_path: str) -> Path | None:
    """Find the Git checkout containing a configured build output, if any."""
    binary = Path(simc_path).expanduser()
    for candidate in (binary.parent, *binary.parent.parents):
        git_entry = candidate / '.git'
        if git_entry.exists() and not git_entry.is_symlink():
            return candidate
    return None


@dataclass(frozen=True)
class AgentConfig:
    simc_path: str
    server_url: str = 'https://wowdaily.cn'
    backend_identifier: str = ''
    token_path: str = ''
    enrollment_token: str = ''
    name: str = ''
    platform: str = ''
    host_identifier: str = ''
    poll_interval_seconds: float = 5.0
    request_timeout_seconds: float = 30.0
    max_run_seconds: float = 7200.0
    allow_insecure_http: bool = False
    auto_update: bool = True
    repository_path: str = ''
    simc_source_path: str = ''
    auto_update_simc: bool = True
    simc_update_interval_seconds: float = 1800.0
    simc_compile_threads: int = 2
    # Preserve the existing one-Run behavior by default.  Higher values are
    # an explicit deployment choice and are advertised to the control plane.
    max_concurrent_runs: int = 1
    log_path: str = ''

    @classmethod
    def from_dict(cls, values: dict[str, Any]) -> 'AgentConfig':
        if not isinstance(values, dict):
            raise ConfigError('configuration must be a JSON object')
        allowed = set(cls.__dataclass_fields__)
        unknown = set(values) - allowed
        if unknown:
            raise ConfigError(f'unknown configuration field: {sorted(unknown)[0]}')
        required = {'simc_path'}
        missing = required - set(values)
        if missing:
            raise ConfigError(f'missing configuration field: {sorted(missing)[0]}')
        string_fields = {
            'server_url', 'backend_identifier', 'simc_path', 'token_path',
            'enrollment_token', 'name', 'platform', 'host_identifier', 'repository_path',
            'simc_source_path', 'log_path',
        }
        for field in string_fields & set(values):
            if type(values[field]) is not str:
                raise ConfigError(f'{field} must be a string')
        for field in ('allow_insecure_http', 'auto_update', 'auto_update_simc'):
            if field in values and type(values[field]) is not bool:
                raise ConfigError(f'{field} must be a boolean')
        for field in ('poll_interval_seconds', 'request_timeout_seconds', 'max_run_seconds',
                      'simc_update_interval_seconds'):
            if field in values:
                value = values[field]
                if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                    raise ConfigError(f'{field} must be a positive finite number')
        if ('simc_compile_threads' in values
                and (type(values['simc_compile_threads']) is not int
                     or values['simc_compile_threads'] < 1 or values['simc_compile_threads'] > 64)):
            raise ConfigError('simc_compile_threads must be an integer between 1 and 64')
        if ('max_concurrent_runs' in values
                and (type(values['max_concurrent_runs']) is not int
                     or values['max_concurrent_runs'] < 1 or values['max_concurrent_runs'] > 64)):
            raise ConfigError('max_concurrent_runs must be an integer between 1 and 64')
        config = cls(**values)
        # The execution entry must always be an explicit binary path.  A
        # missing file is allowed only when a source checkout is configured so
        # the first maintenance cycle can build it; an existing entry must be
        # a regular executable file (directories and symlinks are rejected).
        binary = Path(config.simc_path).expanduser()
        if binary.exists():
            if binary.is_symlink() or not _is_executable_regular_file(binary):
                raise ConfigError('simc_path must point to an executable SimC binary file')
        elif not config.simc_source_path:
            raise ConfigError('simc_path must point to an executable SimC binary file')
        if not config.token_path:
            state_dir = (Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData/Local'))
                         / 'LMonitorSimCAgent' if _is_windows()
                         else Path.home() / '.local/state/lmonitor-simc-agent')
            config = cls(**{
                **config.__dict__,
                'token_path': str(state_dir / 'agent.token'),
            })
        parsed = urlparse(config.server_url)
        if parsed.scheme not in ({'https'} if not config.allow_insecure_http else {'http', 'https'}):
            raise ConfigError('server_url must use HTTPS (or explicitly enable allow_insecure_http)')
        if not parsed.netloc or parsed.query or parsed.fragment:
            raise ConfigError('server_url is invalid')
        if len(config.backend_identifier) > 64:
            raise ConfigError('backend_identifier is invalid')
        host = config.host_identifier or _stable_host_identifier()
        if len(host) < 32 or len(host) > 128 or any(ch not in '0123456789abcdef' for ch in host):
            raise ConfigError('host_identifier must be 32-128 lowercase hexadecimal characters')
        return cls(**{**config.__dict__, 'server_url': config.server_url.rstrip('/'),
                      'host_identifier': host,
                      'name': config.name or _default_agent_name(host),
                      'platform': config.platform or platform_module.system().lower()})

    @classmethod
    def load(cls, path: str) -> 'AgentConfig':
        config_path = Path(path).expanduser().resolve()
        try:
            raw = json.loads(config_path.read_text(encoding='utf-8'))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ConfigError(f'cannot load configuration: {exc}') from exc
        if not isinstance(raw, dict):
            raise ConfigError('configuration root must be a JSON object')
        if 'token_path' not in raw:
            raw['token_path'] = str(config_path.with_suffix('.token'))
        if 'log_path' not in raw:
            raw['log_path'] = str(config_path.with_suffix('.log'))
        if 'simc_source_path' not in raw:
            discovered_source = _discover_simc_source_path(str(raw.get('simc_path', '')))
            raw['simc_source_path'] = str(
                discovered_source or (config_path.parent / 'simc-source')
            )
        config = cls.from_dict(raw)
        # A first-run config intentionally contains only its two required
        # fields.  On each successful load, materialize every omitted example
        # field so operators can inspect and edit the effective settings.
        if set(raw) != set(cls.__dataclass_fields__):
            _write_private_json(config_path, config.__dict__)
        return config


def _write_private_json(path: Path, value: dict[str, Any]) -> None:
    """Atomically replace an Agent-owned JSON config with private permissions."""
    if path.is_symlink() or not path.is_file():
        raise ConfigError('configuration path must be a regular file')
    fd, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', dir=str(path.parent))
    try:
        if not _is_windows():
            os.fchmod(fd, 0o600)
        payload = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8') + b'\n'
        written = 0
        while written < len(payload):
            count = os.write(fd, payload[written:])
            if count <= 0:
                raise OSError('short write while saving configuration')
            written += count
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    except OSError as exc:
        raise ConfigError(f'cannot save configuration defaults: {exc}') from exc
    finally:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def ensure_configuration(path: str, *, interactive: bool) -> bool:
    """Create the first-run minimal config only after collecting both required values.

    Returns True when a new file was created.  Non-interactive callers fail closed
    rather than blocking a service/Task Scheduler launch waiting for stdin.
    """
    config_path = Path(path).expanduser().resolve()
    if config_path.exists():
        if config_path.is_symlink() or not config_path.is_file():
            raise ConfigError('configuration path must be a regular file')
        return False
    if not interactive:
        raise ConfigError(
            f'configuration does not exist: {config_path}; create it from simc_agent.example.json '
            'or start interactively once to initialize it'
        )
    try:
        enrollment_token = input('首次注册验证码（enrollment_token，必填）：').strip()
        simc_path = input('SimC 可执行文件完整路径（simc_path，必填）：').strip()
    except (EOFError, KeyboardInterrupt) as exc:
        raise ConfigError('首次配置已取消，未写入配置文件') from exc
    if not enrollment_token:
        raise ConfigError('enrollment token is required; configuration was not written')
    if not simc_path:
        raise ConfigError('simc_path is required; configuration was not written')

    config_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f'.{config_path.name}.', dir=str(config_path.parent))
    try:
        if not _is_windows():
            os.fchmod(fd, 0o600)
        payload = json.dumps(
            {'enrollment_token': enrollment_token, 'simc_path': simc_path},
            ensure_ascii=False, indent=2,
        ).encode('utf-8') + b'\n'
        written = 0
        while written < len(payload):
            count = os.write(fd, payload[written:])
            if count <= 0:
                raise OSError('short write while saving configuration')
            written += count
        os.fsync(fd)
        os.close(fd)
        fd = -1
        if config_path.exists() or config_path.is_symlink():
            raise ConfigError('configuration appeared while initializing; refusing to overwrite it')
        os.replace(temporary, config_path)
        _fsync_directory(config_path.parent)
    finally:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    print(
        '已生成最小配置。可选配置及说明见 simc_agent.example.json 和 docs/windows-simc-agent.md。',
        flush=True,
    )
    return True


class _NoRedirectHandler(HTTPRedirectHandler):
    """Reject redirects instead of forwarding a credentialed request."""

    def redirect_request(self, req: Request, fp: Any, code: int, msg: str,
                         headers: Any, newurl: str) -> None:
        return None


class HTTPTransport:
    def __init__(self, server_url: str, timeout: float):
        self.server_url = server_url.rstrip('/') + '/'
        self.timeout = timeout
        self._opener = build_opener(_NoRedirectHandler())

    def _request(self, request: Request) -> bytes | None:
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                if response.status == 204:
                    return None
                return response.read()
        except HTTPError as exc:
            detail = exc.read(65536).decode('utf-8', errors='replace')
            try:
                parsed_detail = json.loads(detail)
            except (json.JSONDecodeError, TypeError):
                parsed_detail = None
            details = parsed_detail if isinstance(parsed_detail, dict) else {}
            message = details.get('error') if isinstance(details.get('error'), str) else detail
            raise APIError(
                f'control plane returned HTTP {exc.code}: {message}', exc.code, details,
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise APIError(f'control plane request failed: {exc}') from exc

    def json(self, *, path: str, payload: dict[str, Any], authorization: str) -> dict[str, Any] | None:
        body = json.dumps(payload, separators=(',', ':'), ensure_ascii=False,
                          allow_nan=False).encode('utf-8')
        request = Request(urljoin(self.server_url, path.lstrip('/')), data=body, method='POST', headers={
            'Authorization': authorization, 'Content-Type': 'application/json',
            'Accept': 'application/json', 'User-Agent': f'LMonitor-SimC-Agent/{VERSION}',
        })
        raw = self._request(request)
        if raw is None:
            return None
        try:
            result = json.loads(raw.decode('utf-8'))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise APIError('control plane returned malformed JSON') from exc
        if not isinstance(result, dict):
            raise APIError('control plane returned a non-object JSON response')
        return result

    def put_bytes(self, *, url: str, body: bytes, headers: dict[str, str]) -> None:
        parsed = urlparse(url)
        if (parsed.scheme != 'https' or not parsed.netloc or parsed.username or parsed.password
                or parsed.fragment or not parsed.hostname):
            raise APIError('control plane returned an unsafe OSS upload URL')
        try:
            address = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            address = None
        if address and (address.is_private or address.is_loopback or address.is_link_local
                        or address.is_reserved or address.is_unspecified):
            raise APIError('control plane returned an unsafe OSS upload URL')
        forbidden_headers = {
            'authorization', 'cookie', 'proxy-authorization', 'host',
            'transfer-encoding', 'connection', 'proxy-connection', 'upgrade', 'te', 'trailer',
        }
        if type(headers) is not dict or any(
            type(key) is not str or type(value) is not str
            or key.lower() in forbidden_headers
            or (key.lower() == 'content-length' and value != str(len(body)))
            for key, value in headers.items()
        ):
            raise APIError('control plane returned unsafe OSS upload headers')
        request = Request(url, data=body, method='PUT', headers={
            **headers, 'User-Agent': f'LMonitor-SimC-Agent/{VERSION}',
        })
        try:
            self._request(request)
        except Exception:
            # Presigned URLs and storage error bodies are private.
            raise APIError('OSS upload failed') from None


class AgentAlreadyRunning(ConfigError):
    """Raised when another Consumer already owns this local Agent identity."""


class AgentProcessLock:
    """Hold an OS-level lock so one local identity has only one Consumer.

    The lock path is derived from the private long-lived token path.  It therefore
    fences duplicate Task Scheduler/manual launches that would otherwise share a
    Bearer identity while reporting different instance IDs and multiplying HTTP
    connections until Windows returns WSAENOBUFS (10055).
    """

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        self._handle = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = None
        try:
            handle = self.path.open('a+b')
            handle.seek(0, os.SEEK_END)
            if os.name == 'nt':
                import msvcrt
                if handle.tell() == 0:
                    handle.write(b'0')
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, IOError) as exc:
            if handle is not None:
                handle.close()
            busy_codes = {errno.EACCES, errno.EAGAIN, 13, 33, 36}
            if getattr(exc, 'errno', None) in busy_codes or getattr(exc, 'winerror', None) in busy_codes:
                raise AgentAlreadyRunning(
                    f'SimC Agent is already running for token path {self.path.with_suffix("")}'
                ) from exc
            raise ConfigError(f'cannot acquire Agent process lock: {exc}') from exc
        self._handle = handle

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            handle.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


class SimcAgentConsumer:
    def __init__(self, config: AgentConfig, transport: HTTPTransport | None = None,
                 *, config_path: str | None = None):
        self.config = config
        self.config_path = Path(config_path).expanduser().resolve() if config_path else None
        self.transport = transport or HTTPTransport(config.server_url, config.request_timeout_seconds)
        self.instance_id = uuid.uuid4().hex
        self.agent_token = self._read_token()
        self.heartbeat_interval = 30.0
        self._last_heartbeat = (None, 0.0)
        self.lease_seconds = 90.0
        self.stop_event = threading.Event()
        self.logger = logging.getLogger(LOGGER_NAME)
        self._last_simc_check = 0.0
        self._binary_identity_lock = threading.RLock()
        self._binary_identity_key = None
        self._binary_identity: dict[str, str] = {}
        self._binary_identity_diagnostics: dict[str, Any] = {}
        self._binary_identity_retry_at = 0.0
        self._server_required_revision = ''
        self._maintenance_slot_path = Path(self.config.token_path).with_name('simc-maintenance-slots.json')
        self._completed_maintenance_slots = self._load_completed_maintenance_slots()
        self._maintenance_policy: dict[str, Any] | None = None
        self._blocked_patch_slot = None
        self._lease_block_until = 0.0
        self._active_jobs: dict[int, Future[None]] = {}
        self._active_jobs_lock = threading.Lock()
        self.completion_outbox_path = Path(self.config.token_path).with_name('completion-outbox')
        self._outbox_delivery_lock = threading.RLock()

    @property
    def authorization(self) -> str:
        if not self.agent_token:
            raise ConfigError('agent has not been registered')
        return 'Bearer ' + self.agent_token

    def _read_token(self) -> str:
        path = Path(self.config.token_path)
        try:
            if path.is_symlink():
                raise ConfigError('token file must not be a symbolic link')
            fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
            try:
                file_stat = os.fstat(fd)
                if not stat.S_ISREG(file_stat.st_mode):
                    raise ConfigError('token file must be a regular file')
                if not _is_windows() and stat.S_IMODE(file_stat.st_mode) & 0o077:
                    raise ConfigError('token file permissions must be 0600 or stricter')
                with os.fdopen(fd, 'r', encoding='ascii') as token_file:
                    fd = -1
                    return token_file.read().strip()
            finally:
                if fd >= 0:
                    os.close(fd)
        except FileNotFoundError:
            return ''
        except (OSError, UnicodeError) as exc:
            raise ConfigError(f'cannot read token file: {exc}') from exc

    def _save_token(self, token: str) -> None:
        path = Path(self.config.token_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            raise ConfigError('token file must not be a symbolic link')
        fd, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', dir=str(path.parent))
        try:
            if not _is_windows():
                os.fchmod(fd, 0o600)
            encoded = token.encode('ascii')
            written = 0
            while written < len(encoded):
                count = os.write(fd, encoded[written:])
                if count <= 0:
                    raise OSError('short write while saving token')
                written += count
            os.fsync(fd)
            os.close(fd)
            fd = -1
            if path.is_symlink():
                raise ConfigError('token file must not be a symbolic link')
            os.replace(temporary, path)
            _fsync_directory(path.parent)
        finally:
            if fd >= 0:
                os.close(fd)
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass

    def _probe_binary_identity(self) -> dict[str, str]:
        """Observe the installed executable; never infer identity from its marker.

        Successful observations live only while the file identity is unchanged.
        Failed probes have a short backoff, not a stale successful fallback. This
        is telemetry, not a conditional contract, relation or execution binding.
        """
        binary = Path(self.config.simc_path)

        def identity(file_stat):
            return (str(binary), file_stat.st_dev, file_stat.st_ino,
                    file_stat.st_size, file_stat.st_mtime_ns,
                    file_stat.st_ctime_ns, file_stat.st_mode)

        def failed(reason):
            self._binary_identity = {}
            self._binary_identity_diagnostics.update(
                binary_identity_status='failed', binary_identity_reason=reason,
            )
            return {}

        def identity_changed(observed, comparison_stage, expected, expected_source, *, cross_api=False):
            # Windows path stat synthesizes executable bits; CPython 3.12's
            # path ctime is birthtime while fstat can expose ChangeTime.
            # Only cross-API comparisons exclude these non-comparable values.
            # Same-API observations (and the path cache key) remain complete.
            windows_cross_api = cross_api and _is_windows()
            fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns', 'st_mode')
            differences = {}
            for name, before, after in zip(fields, expected[1:], observed[1:]):
                if windows_cross_api and name == 'st_ctime_ns':
                    continue
                if windows_cross_api and name == 'st_mode':
                    equal = (before & ~0o111) == (after & ~0o111)
                else:
                    equal = before == after
                if not equal:
                    differences[name] = {'expected': before, 'observed': after}
            if not differences:
                return False
            # Never include paths or arbitrary exception/output text.
            self._binary_identity_diagnostics.update(
                binary_identity_comparison_stage=comparison_stage,
                binary_identity_expected_source=expected_source,
                binary_identity_stat_differences=differences,
            )
            return True

        def output_facts(stdout, stderr):
            for name, data in (('stdout', stdout), ('stderr', stderr)):
                if isinstance(data, bytes):
                    self._binary_identity_diagnostics[f'binary_identity_{name}_bytes'] = len(data)
                    self._binary_identity_diagnostics[f'binary_identity_{name}_sha256'] = hashlib.sha256(data).hexdigest()

        with self._binary_identity_lock:
            stage = 'not_available'
            try:
                if not _is_executable_regular_file(binary):
                    self._binary_identity_key = None
                    self._binary_identity_diagnostics = {}
                    return failed('not_available')
                key = identity(binary.stat())
                now = time.monotonic()
                if key == self._binary_identity_key and (
                    self._binary_identity or now < self._binary_identity_retry_at
                ):
                    return dict(self._binary_identity)
                self._binary_identity_key = key
                self._binary_identity = {}
                self._binary_identity_retry_at = now + 60.0
                self._binary_identity_diagnostics = {}
                stage = 'hash_io_error'
                digest = hashlib.sha256()
                with binary.open('rb') as source:
                    fd_before = identity(os.fstat(source.fileno()))
                    if identity_changed(fd_before, 'fstat_before_hash', key,
                                        'path_before_hash', cross_api=True):
                        return failed('file_changed')
                    for chunk in iter(lambda: source.read(1024 * 1024), b''):
                        if time.monotonic() - now > 30.0:
                            return failed('hash_timeout')
                        digest.update(chunk)
                    if identity_changed(identity(os.fstat(source.fileno())), 'fstat_after_hash',
                                        fd_before, 'fstat_before_hash'):
                        return failed('file_changed')
                # SimC has no --version flag. No arguments prints its own banner
                # and exits without running a simulation or writing reports.
                stage = 'probe_os_error'
                probe = subprocess.run(
                    [str(binary)], capture_output=True, text=False,
                    timeout=5, check=False, stdin=subprocess.DEVNULL,
                )
                output_facts(probe.stdout, probe.stderr)
                self._binary_identity_diagnostics['binary_identity_returncode'] = probe.returncode
                # Match subprocess text=True's encoding and universal newlines;
                # never replace invalid bytes or guess a Windows encoding.
                encoding = 'utf-8' if sys.flags.utf8_mode else locale.getencoding()
                stdout, stderr = (
                    (data.decode(encoding, errors='strict') if isinstance(data, bytes) else data)
                    .replace('\r\n', '\n').replace('\r', '\n')
                    for data in (probe.stdout, probe.stderr)
                )
                if probe.returncode != 0:
                    return failed('nonzero_exit')
                stage = 'file_changed'
                self._binary_identity_diagnostics['binary_identity_comparison_stage'] = 'path_after_probe'
                self._binary_identity_diagnostics['binary_identity_expected_source'] = 'path_before_hash'
                if identity_changed(identity(binary.stat()), 'path_after_probe', key, 'path_before_hash'):
                    return failed('file_changed')
                self._binary_identity_diagnostics.pop('binary_identity_comparison_stage', None)
                self._binary_identity_diagnostics.pop('binary_identity_expected_source', None)
                banners = re.findall(
                    r'(?:^|\n)(?:Nothing to sim! )?SimulationCraft [^\r\n]+',
                    stdout + '\n' + stderr,
                )
                self._binary_identity_diagnostics['binary_identity_banner_count'] = len(banners)
                if len(banners) != 1:
                    return failed('banner_count')
                build = re.search(
                    r'for World of Warcraft (\d+\.\d+\.\d+\.\d+) (?:Live|PTR)\b',
                    banners[0],
                )
                if not build:
                    return failed('build_missing')
                observed = {'binary_sha256': digest.hexdigest(), 'dbc_build': build.group(1)}
                revision = re.search(r'\bgit build \S+ ([0-9a-fA-F]{40})(?=[,)\s]|$)', banners[0])
                if revision:
                    observed['binary_revision'] = revision.group(1).lower()
                self._binary_identity = observed
                self._binary_identity_diagnostics = {'binary_identity_status': 'ok'}
                return dict(observed)
            except subprocess.TimeoutExpired as exc:
                output_facts(exc.stdout, exc.stderr)
                return failed('probe_timeout')
            except UnicodeError:
                return failed('decode_error')
            except OSError:
                if stage == 'not_available':
                    self._binary_identity_diagnostics = {}
                return failed(stage)

    def _reported_revision(self) -> str:
        return agent_upstream_revision()

    def _report(self, status: str = 'online') -> dict[str, Any]:
        binary = Path(self.config.simc_path)
        binary_available = _is_executable_regular_file(binary)
        marker_revision = ''
        html_locale_patch_version = 0
        metadata = None
        marker = Path(str(binary) + '.lmonitor-build.json')
        if binary_available:
            try:
                metadata = json.loads(marker.read_text(encoding='utf-8'))
                revision = metadata.get('revision') if isinstance(metadata, dict) else None
                if isinstance(revision, str) and re.fullmatch(r'[0-9a-fA-F]{7,64}', revision):
                    marker_revision = revision.lower()
                patch_version = metadata.get('html_locale_patch_version') if isinstance(metadata, dict) else None
                if type(patch_version) is int and patch_version >= 0:
                    html_locale_patch_version = patch_version
            except (OSError, UnicodeError, json.JSONDecodeError):
                pass
        with self._binary_identity_lock:
            measured = self._probe_binary_identity()
            diagnostics = dict(self._binary_identity_diagnostics)
            scene = {}
            if len(marker_revision) == 40 and measured.get('binary_revision', marker_revision) == marker_revision:
                try:
                    before = _scene_file(binary)
                    marker_digest = metadata.get('binary_sha256')
                    key = (before, marker_revision, marker_digest)
                    now = time.monotonic()
                    if key != getattr(self, '_scene_key', None) or now >= self._scene_retry:
                        self._scene_key, self._scene_caps, self._scene_retry = key, {}, now + 60
                        digest = _scene_hash(binary)
                        for ptr in (False, True):
                            probe = _scene_probe(binary, ptr)
                            if probe and marker_revision.startswith(probe[1]) and (
                                    len(probe[1]) == 40 or marker_digest == digest):
                                self._scene_caps['ptr_dbc_build' if ptr else 'dbc_build'] = probe[0]
                        if ('ptr_dbc_build' in self._scene_caps and marker_digest == digest
                                and _probe_dw(binary, self._scene_caps['ptr_dbc_build'])):
                            self._scene_caps['dw_fit'] = True
                        if self._scene_caps and _scene_file(binary) == before and _scene_hash(binary) == digest:
                            self._scene_caps.update(binary_sha256=digest, binary_revision=marker_revision,
                                                    binary_identity_status='ok')
                            if 'dbc_build' in self._scene_caps and 'ptr_dbc_build' in self._scene_caps:
                                self._scene_retry = float('inf')
                        else:
                            self._scene_caps = {}
                    scene = self._scene_caps
                except (OSError, subprocess.TimeoutExpired):
                    self._scene_caps = {}
        native_patch = {}
        if isinstance(metadata, dict):
            digest = metadata.get('native_patchset_sha256')
            if (isinstance(digest, str) and re.fullmatch(r'[0-9a-f]{64}', digest)
                    and measured.get('binary_sha256')
                    and metadata.get('binary_sha256') == measured['binary_sha256']):
                # Telemetry of a successful local build, not independent approval.
                native_patch['native_patchset_sha256'] = digest
        return {
            'status': status, 'platform': self.config.platform,
            'agent_version': VERSION, 'agent_revision': self._reported_revision(), 'protocol_version': PROTOCOL_VERSION,
            'capabilities': {
                'max_concurrent_runs': self.config.max_concurrent_runs,
                # Transport support is distinct from server-side contract approval.
                'conditional_evidence_protocol_version': 1,
                **({'scene_binary': scene} if scene else {}),
                **measured,
                **diagnostics,
                **native_patch,
            },
            'instance_id': self.instance_id, 'current_version': marker_revision,
            'binary_available': binary_available,
            'html_locale_patch_version': html_locale_patch_version,
        }

    @staticmethod
    def _command(command: list[str], *, timeout: float) -> subprocess.CompletedProcess[str]:
        try:
            result = subprocess.run(
                command, capture_output=True, text=True, timeout=timeout, check=False,
                stdin=subprocess.DEVNULL,
                env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'},
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise APIError(f'command failed: {exc}') from exc
        if result.returncode != 0:
            detail = _utf8_tail((result.stderr or result.stdout).strip(), 4000)
            raise APIError(f'command failed ({command[0]}): {detail or "unsuccessful exit"}')
        return result

    def _maintain_simc(self, *, force: bool = False,
                       required_revision: str | None = None) -> bool:
        """Check upstream and build a verified replacement while no Run lease is held."""
        if time.monotonic() < self._lease_block_until:
            self.logger.info('skipping SimC maintenance while a Run lease may still be live')
            return False
        # `auto_update_simc` controls proactive periodic updates. An exact
        # revision demanded by the control plane is mandatory for claiming a
        # frozen Run and must not be silently ignored because periodic updates
        # were disabled.
        report = self._report()
        needs_html_locale_patch = (
            report['binary_available']
            and report['html_locale_patch_version'] < SIMC_HTML_LOCALE_PATCH_VERSION
        )
        if not self.config.simc_source_path:
            return False
        current_rev = str(report.get('current_version') or '').lower()
        source_entry = Path(self.config.simc_source_path).expanduser()
        if source_entry.is_symlink():
            raise APIError('SimC automatic update refused for a symlink source checkout')
        current_rev = current_rev if re.fullmatch(r'[0-9a-f]{40}', current_rev) else None
        if required_revision is not None:
            # 标记描述的是现役二进制。工作区可能已在另一提交，归位后再做上下文探测。
            target = str(required_revision).strip().lower()
            if not re.fullmatch(r'[0-9a-f]{40}', target):
                raise APIError('control plane returned an invalid required SimC revision')
            current_patch = _read_simc_native_patch(target)
        elif current_rev and (source_entry / '.git').is_dir():
            current_patch = _resolve_simc_native_patch(source_entry, current_rev)
        else:
            current_patch = _read_simc_native_patch(current_rev)
        current_native_digest = hashlib.sha256(current_patch).hexdigest()
        needs_native_patch = report['capabilities'].get('native_patchset_sha256') != current_native_digest
        if (not self.config.auto_update_simc and required_revision is None
                and not needs_html_locale_patch and not needs_native_patch):
            return False
        now = time.monotonic()
        if (required_revision is None and not force and not needs_html_locale_patch and not needs_native_patch
                and now - self._last_simc_check < self.config.simc_update_interval_seconds):
            return False
        self._last_simc_check = now
        binary_entry = Path(self.config.simc_path).expanduser()
        if binary_entry.is_symlink():
            raise APIError('SimC automatic update refused for a symlink binary entry')
        source = source_entry.resolve()
        if not source.is_dir() or not (source / '.git').exists():
            if required_revision is None:
                raise APIError('SimC automatic update requires a local Git checkout')
            if source.exists() and (not source.is_dir() or any(source.iterdir())):
                raise APIError('managed SimC source path must be absent or empty')
            source.parent.mkdir(parents=True, exist_ok=True)
            self.logger.info('creating managed SimC source checkout at %s', source)
            self._command([
                'git', 'clone', '--branch', SIMC_UPDATE_BRANCH, '--single-branch',
                'https://github.com/simulationcraft/simc.git', str(source),
            ], timeout=600)
        if not (source / '.git').is_dir() or (source / '.git').is_symlink():
            raise APIError('SimC automatic update requires a local Git checkout')

        def git(*arguments: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
            return self._command(['git', '-C', str(source), *arguments], timeout=timeout)

        remote = git('config', '--get', 'remote.origin.url').stdout.strip()
        if remote not in TRUSTED_SIMC_REPOSITORY_URLS:
            raise APIError('SimC automatic update refused because origin is not trusted')
        branch = git('branch', '--show-current').stdout.strip()
        if branch != SIMC_UPDATE_BRANCH:
            raise APIError(
                f'SimC automatic update requires the {SIMC_UPDATE_BRANCH} branch',
            )
        git('fetch', '--prune', 'origin', SIMC_UPDATE_BRANCH, timeout=300)
        local_revision = git('rev-parse', 'HEAD').stdout.strip().lower()
        upstream_revision = git('rev-parse', f'origin/{SIMC_UPDATE_BRANCH}').stdout.strip().lower()
        if not re.fullmatch(r'[0-9a-f]{7,64}', upstream_revision):
            raise APIError('SimC upstream returned an invalid revision')

        target_revision = upstream_revision
        if required_revision is not None:
            target_revision = target
            try:
                git('merge-base', '--is-ancestor', target_revision, f'origin/{branch}')
            except APIError as exc:
                raise APIError(
                    'required SimC revision is not available on the trusted upstream branch',
                ) from exc

        if local_revision != target_revision:
            self.logger.info('updating SimC source %s -> %s', local_revision, target_revision)
            if required_revision is None:
                git('pull', '--ff-only', '--force', 'origin', SIMC_UPDATE_BRANCH, timeout=300)
            else:
                if git('status', '--porcelain', '--untracked-files=no').stdout.strip():
                    raise APIError('SimC source checkout has tracked changes')
                git('checkout', '--no-overwrite-ignore', '-B', branch, target_revision, timeout=300)
        revision = git('rev-parse', 'HEAD').stdout.strip().lower()
        if revision != target_revision:
            raise APIError('SimC source update did not reach the required revision')

        if revision == _PHOENIX_REVISION:
            changed = git('diff', '--name-only', 'HEAD', '--').stdout.splitlines()
            if changed:
                legacy = _phoenix_upgrade(source, _read_simc_native_patch(revision))
                if changed != [_PHOENIX_FILE] or not legacy:
                    state = 'matched' if legacy else 'not matched'
                    raise APIError(f'SimC native patch conflicts (0063): tracked changes after checkout; legacy {state}')
        native_digest = hashlib.sha256(_resolve_simc_native_patch(source, revision)).hexdigest()
        report = self._report()
        if (report['binary_available'] and report['current_version'] == revision
                and report['html_locale_patch_version'] >= SIMC_HTML_LOCALE_PATCH_VERSION
                and report['capabilities'].get('native_patchset_sha256') == native_digest):
            self.logger.info('SimC is current at %s', revision)
            return False

        target = Path(self.config.simc_path).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        self.logger.info('compiling SimC revision %s native patch %s', revision, native_digest)
        with tempfile.TemporaryDirectory(
            prefix='.lmonitor-simc-build-', dir=str(source.parent),
        ) as build:
            build_source = Path(build) / 'source'
            built_native_digest = prepare_simc_html_build_source(source, build_source, revision=revision)
            if built_native_digest != native_digest:
                raise APIError('SimC native patch changed while preparing the build')
            self._command([
                'cmake', '-S', str(build_source), '-B', build, '-G', 'Ninja',
                '-DBUILD_GUI=OFF', '-DCMAKE_BUILD_TYPE=Release',
                '-DCMAKE_CXX_FLAGS_RELEASE=-O1 -DNDEBUG',
            ], timeout=300)
            self._command([
                'cmake', '--build', build, '--target', 'simc', '-j',
                str(self.config.simc_compile_threads),
            ], timeout=3600)
            candidate = Path(build) / _simc_binary_name()
            if not _is_executable_regular_file(candidate):
                raise APIError('SimC build did not produce an executable binary')
            probe = self._command([str(candidate)], timeout=30)
            if 'SimulationCraft' not in (probe.stdout + probe.stderr):
                raise APIError('compiled SimC binary failed its version probe')
            try:
                verified_patch = _resolve_simc_native_patch(source, revision)
            except APIError as exc:
                raise APIError(f'SimC native patch changed or failed verification during the build: {exc}') from exc
            if hashlib.sha256(verified_patch).hexdigest() != built_native_digest:
                raise APIError('SimC native patch changed during the build')
            fd, temporary = tempfile.mkstemp(prefix=f'.{target.name}.', dir=str(target.parent))
            binary_digest = hashlib.sha256()
            try:
                with os.fdopen(fd, 'wb') as output, candidate.open('rb') as source_binary:
                    while True:
                        chunk = source_binary.read(1024 * 1024)
                        if not chunk:
                            break
                        output.write(chunk)
                        binary_digest.update(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                if not _is_windows():
                    os.chmod(temporary, 0o755)
                if revision == '5ed15ac26a4bc46af5a8047d27c13142d4461f63' and not _probe_dw(candidate):
                    raise APIError('compiled SimC binary failed PTR Doom Winds option probe')
                _activate_pair(target, temporary, {
                    'revision': revision,
                    'html_locale_patch_version': SIMC_HTML_LOCALE_PATCH_VERSION,
                    'native_patchset_sha256': built_native_digest,
                    'binary_sha256': binary_digest.hexdigest(),
                })
            finally:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass
        self.logger.info('SimC revision %s compiled and activated', revision)
        return True

    def _load_completed_maintenance_slots(self) -> set[tuple[int, str]]:
        try:
            raw = json.loads(self._maintenance_slot_path.read_text(encoding='utf-8'))
            if not isinstance(raw, list):
                return set()
            return {
                (item[0], item[1]) for item in raw
                if isinstance(item, list) and len(item) == 2 and type(item[0]) is int
                and isinstance(item[1], str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', item[1])
            }
        except (OSError, UnicodeError, json.JSONDecodeError):
            return set()

    def _save_completed_maintenance_slots(self) -> None:
        self._maintenance_slot_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps([list(slot) for slot in sorted(self._completed_maintenance_slots)[-32:]])
        temporary = self._maintenance_slot_path.with_name(
            f'.{self._maintenance_slot_path.name}.{uuid.uuid4().hex}'
        )
        try:
            temporary.write_text(payload, encoding='utf-8')
            if not _is_windows():
                os.chmod(temporary, 0o600)
            os.replace(temporary, self._maintenance_slot_path)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    def _set_maintenance_policy(self, response: dict[str, Any]) -> None:
        policy = response.get('agent_maintenance_policy')
        self._maintenance_policy = policy if isinstance(policy, dict) else None

    @staticmethod
    def _maintenance_task(response: dict[str, Any]) -> tuple[int, str | None] | None:
        task = response.get('agent_maintenance_task')
        if (not isinstance(task, dict) or set(task) - {'id', 'action', 'target_revision'}
                or type(task.get('id')) is not int or task['id'] <= 0
                or task.get('action') != 'update_simc'):
            return None
        revision = task.get('target_revision')
        if 'target_revision' in task:
            if not isinstance(revision, str) or not re.fullmatch(r'[0-9a-fA-F]{40}', revision):
                return None
            revision = revision.lower()
        return task['id'], revision

    def _maintenance_error(self, exc: Exception) -> str:
        message = str(exc)
        for secret in (self.agent_token, self.config.enrollment_token):
            if secret:
                message = message.replace(secret, '[redacted]')
        message = re.sub(r'(?i)https?://\S+', '[url]', message)
        message = re.sub(r'(?i)(bearer\s+|(?:token|password|secret|api[_-]?key)\s*[:=]\s*)\S+',
                         r'\1[redacted]', message)
        return ' '.join(message.split())[:480].rstrip() or type(exc).__name__

    def _report_maintenance_task(self, task_id: int, status: str, *, error: str = '') -> None:
        path = f'/api/simc-agent/v1/maintenance-tasks/{task_id}/'
        payload = {'status': status}
        if status == 'failed' and error:
            payload['error'] = error
        try:
            self.transport.json(path=path, payload=payload, authorization=self.authorization)
        except APIError as exc:
            if exc.status != 400 or 'error' not in payload:
                raise
            self.transport.json(path=path, payload={'status': status}, authorization=self.authorization)

    def _run_dispatched_maintenance(self, response: dict[str, Any]) -> None:
        task = self._maintenance_task(response)
        if task is None:
            return
        task_id, revision = task
        self._report_maintenance_task(task_id, 'running')
        try:
            if revision:
                self._maintain_simc_with_heartbeats(force=True, required_revision=revision)
            else:
                self._maintain_simc_with_heartbeats(force=True)
        except Exception as exc:
            try:
                self._report_maintenance_task(task_id, 'failed', error=self._maintenance_error(exc))
            except Exception:
                self.logger.exception('failed to report dispatched SimC maintenance failure')
            raise
        self._report_maintenance_task(task_id, 'success')

    @staticmethod
    def _maintenance_slot(policy: dict[str, Any], now: datetime) -> tuple[int, str] | None:
        if policy.get('enabled') is not True:
            return None
        if policy.get('timezone') != 'Asia/Shanghai':
            return None
        daily_time = policy.get('daily_time')
        window_minutes = policy.get('window_minutes')
        revision = policy.get('policy_revision')
        if (not isinstance(daily_time, str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', daily_time)
                or type(window_minutes) is not int or not 1 <= window_minutes <= 180
                or type(revision) is not int or revision < 1):
            return None
        local = now.astimezone(ZoneInfo('Asia/Shanghai'))
        hour, minute = (int(part) for part in daily_time.split(':'))
        start = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if not start <= local < start + timedelta(minutes=window_minutes):
            return None
        return revision, start.date().isoformat()

    @staticmethod
    def _scheduled_revision(policy):
        revision = policy.get('target_revision')
        if isinstance(revision, str) and re.fullmatch(r'[0-9a-fA-F]{40}', revision):
            return revision.lower()
        return None

    def _should_run_scheduled_maintenance(self, policy: dict[str, Any] | None = None,
                                          *, now: datetime | None = None) -> bool:
        policy = policy or self._maintenance_policy or {}
        slot = self._maintenance_slot(policy, now or datetime.now().astimezone())
        return (slot is not None and slot not in self._completed_maintenance_slots
                and (slot, self._scheduled_revision(policy)) != self._blocked_patch_slot)

    def _mark_scheduled_maintenance_complete(self, policy: dict[str, Any] | None = None,
                                             *, now: datetime | None = None) -> None:
        slot = self._maintenance_slot(policy or self._maintenance_policy or {}, now or datetime.now().astimezone())
        if slot is not None:
            self._completed_maintenance_slots.add(slot)
            # Policy revisions and dates are tiny, but keep this process-local
            # cache bounded for agents that run unattended for many months.
            if len(self._completed_maintenance_slots) > 64:
                self._completed_maintenance_slots = set(sorted(self._completed_maintenance_slots)[-32:])
            self._save_completed_maintenance_slots()

    def _run_scheduled_maintenance_if_due(self) -> None:
        # 编译期间心跳可能刷新策略，按启动时的窗口与修订记账。
        policy = self._maintenance_policy or {}
        now = datetime.now().astimezone()
        if not self._should_run_scheduled_maintenance(policy, now=now):
            return
        revision = self._scheduled_revision(policy)
        try:
            if revision:
                self._maintain_simc_with_heartbeats(force=True, required_revision=revision)
            else:
                self._maintain_simc_with_heartbeats(force=True)
        except APIError as exc:
            if re.search(r'native patch (?:conflicts|application failed|.*hash mismatch|.*failed verification)'
                         r'|^(?:invalid|unsafe) SimC native patch', str(exc), re.I):
                self._blocked_patch_slot = (self._maintenance_slot(policy, now), revision)
                self.logger.error('SimC 补丁冲突或校验失败，本窗口暂停重试 %s：%s',
                                  revision or 'midnight', self._maintenance_error(exc))
            raise
        self._mark_scheduled_maintenance_complete(policy, now=now)

    def register(self) -> None:
        payload = {**self._report(), 'host_identifier': self.config.host_identifier,
                   'name': self.config.name}
        if self.config.backend_identifier:
            payload['backend_identifier'] = self.config.backend_identifier
        payload.pop('status')
        had_persisted_token = bool(self.agent_token)
        if not self.agent_token and not self.config.enrollment_token:
            raise ConfigError('enrollment_token is required for first registration')
        try:
            response = self.transport.json(
                path='/api/simc-agent/v1/register/', payload=payload,
                authorization=self.authorization if self.agent_token else 'Enrollment ' + self.config.enrollment_token,
            )
        except APIError as exc:
            # Only a rejected Bearer credential permits enrollment recovery.
            # A configured code is intentionally ignored while the existing
            # long-lived token remains valid, so normal Agents are unaffected
            # by an expired or stale enrollment_token left in their config.
            if exc.status != 401 or not had_persisted_token:
                raise
            if not self.config.enrollment_token:
                raise ConfigError(
                    'persisted agent token was rejected and enrollment_token is not configured',
                ) from exc
            self.logger.warning('persisted Agent token was rejected; attempting enrollment recovery')
            try:
                response = self.transport.json(
                    path='/api/simc-agent/v1/register/', payload=payload,
                    authorization='Enrollment ' + self.config.enrollment_token,
                )
            except APIError as enrollment_error:
                if enrollment_error.status == 401:
                    raise ConfigError(
                        'persisted agent token was rejected and enrollment_token is invalid or expired',
                    ) from enrollment_error
                raise
        if not response:
            raise APIError('registration returned an empty response')
        issued = response.get('agent_token')
        if not had_persisted_token and (type(issued) is not str or not issued):
            raise APIError('enrollment registration returned an invalid agent token')
        if issued is not None:
            if self.agent_token and not had_persisted_token:
                raise APIError('control plane unexpectedly rotated an existing token')
            if type(issued) is not str or not issued:
                raise APIError('registration returned an invalid agent token')
            self._save_token(issued)
            self.agent_token = issued
        self.heartbeat_interval = self._positive_number(
            response.get('heartbeat_interval_seconds', 30), 'heartbeat_interval_seconds')
        self.lease_seconds = self._positive_number(response.get('lease_seconds', 90), 'lease_seconds')
        self._set_maintenance_policy(response)

    def register_until_available(self, *, once: bool = False) -> None:
        """Register while the control plane is restarting.

        Authentication and protocol errors remain fatal. Only transport/5xx
        failures are retried because they do not change Agent credentials.
        """
        delay = CONTROL_PLANE_RETRY_DELAY_SECONDS
        while not self.stop_event.is_set():
            try:
                self.register()
                return
            except Exception as exc:
                if (isinstance(exc, APIError) and exc.status == 426
                        and exc.details.get('code') == 'agent_update_required'):
                    required_revision = exc.details.get('required_revision')
                    if (isinstance(required_revision, str)
                            and agent_revision(Path(self.config.repository_path)) != required_revision.lower()
                            and agent_revision_contains(required_revision, Path(self.config.repository_path))):
                        self._server_required_revision = required_revision.lower()
                        self.logger.error(
                            'Agent revision %s is ahead of control plane revision %s; stopping until deployment',
                            agent_revision(Path(__file__).resolve().parent),
                            required_revision.lower(),
                        )
                        raise APIError(
                            'Agent revision is ahead of the deployed control plane', 426,
                            {'code': 'agent_ahead_of_control_plane',
                             'required_revision': required_revision.lower()},
                        )
                if not _is_transient_control_plane_error(exc) or once:
                    raise
                self.logger.warning(
                    'control plane unavailable during registration; retrying in %.1fs: %s',
                    delay, exc,
                )
                self.stop_event.wait(delay)
                delay = min(CONTROL_PLANE_RETRY_MAX_DELAY_SECONDS, delay * 2)
        raise APIError('Agent stopped while waiting for control plane registration')

    @staticmethod
    def _positive_number(value: Any, name: str) -> float:
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise APIError(f'{name} must be a positive finite number')
        return float(value)

    def heartbeat(self, status: str = 'online', *, maintenance: str | None = None) -> dict[str, Any]:
        payload = self._report(status)
        if maintenance is not None:
            payload['capabilities']['maintenance'] = maintenance
        response = self.transport.json(path='/api/simc-agent/v1/heartbeat/', payload=payload,
                                       authorization=self.authorization)
        if isinstance(response, dict):
            self._set_maintenance_policy(response)
        self._last_heartbeat = (status, time.monotonic())
        return response if isinstance(response, dict) else {}

    def _idle_heartbeat(self, status):
        previous, sent = self._last_heartbeat
        if previous != status or time.monotonic() - sent >= min(30, self.heartbeat_interval):
            self._run_dispatched_maintenance(self.heartbeat(status))

    def claim(self) -> dict[str, Any] | None:
        return self.transport.json(path='/api/simc-agent/v1/jobs/claim/',
                                   payload={
                                       'instance_id': self.instance_id,
                                       'agent_version': VERSION,
                                       'agent_revision': self._reported_revision(),
                                       'protocol_version': PROTOCOL_VERSION,
                                   },
                                   authorization=self.authorization)

    def _self_update(self, required_version: Any = None, *, required_revision: Any = None) -> None:
        if required_revision is not None:
            if type(required_revision) is not str or not re.fullmatch(r'[0-9a-f]{40}', required_revision):
                raise APIError('control plane returned an invalid required Agent revision')
        elif (type(required_version) is not str
                or not re.fullmatch(r'[0-9A-Za-z][0-9A-Za-z._+-]{0,63}', required_version)):
            raise APIError('control plane returned an invalid required agent version')
        repository = Path(
            self.config.repository_path or Path(__file__).resolve().parent
        ).expanduser().resolve()
        target = repository / 'simc_agent_consumer.py'
        if (not repository.is_dir() or not (repository / '.git').exists()
                or not target.is_file() or target.is_symlink()):
            raise APIError(
                'automatic update requires a Git checkout containing simc_agent_consumer.py; '
                'set repository_path or update the Agent manually',
            )
        if Path(__file__).resolve() != target.resolve():
            raise APIError(
                'automatic update refused because the running Agent is not the managed '
                'simc_agent_consumer.py checkout entry point',
            )

        def git(*arguments: str, timeout: float) -> subprocess.CompletedProcess[str]:
            try:
                result = subprocess.run(
                    ['git', '-C', str(repository), *arguments],
                    capture_output=True, text=True, timeout=timeout, check=False,
                    stdin=subprocess.DEVNULL,
                    env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'},
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise APIError(f'automatic Agent update failed: {exc}') from exc
            if result.returncode != 0:
                detail = (result.stderr or result.stdout).strip()
                raise APIError(f'automatic Agent update failed: {detail or "git exited unsuccessfully"}')
            return result

        remote_url = git('config', '--get', 'remote.origin.url', timeout=30).stdout.strip()
        if remote_url not in TRUSTED_REPOSITORY_URLS:
            raise APIError('automatic Agent update refused because origin is not the trusted repository')
        branch = git('branch', '--show-current', timeout=30).stdout.strip()
        if branch != UPDATE_BRANCH:
            raise APIError(f'automatic Agent update requires the {UPDATE_BRANCH} branch')
        # Runtime state stays untracked and is never touched.  For modified
        # tracked files, make a local-only checkpoint before merging upstream:
        # this preserves the operator's branch history without push, while
        # allowing an ordinary Git merge to combine non-conflicting changes.
        changes = git('status', '--porcelain', '--untracked-files=no', timeout=30).stdout
        if changes.strip():
            self.logger.warning('committing tracked local Agent changes before automatic update')
            git('add', '--update', timeout=30)
            git('commit', '--message',
                'chore(simc-agent): preserve local changes before automatic update', timeout=120)
        self.logger.info('fetching Agent update target %s', required_revision or required_version)
        git('fetch', 'origin', UPDATE_BRANCH, timeout=120)
        if required_revision is not None:
            fetched_revision = git('rev-parse', f'origin/{UPDATE_BRANCH}', timeout=30).stdout.strip()
            if fetched_revision != required_revision:
                raise APIError(
                    f'Git update completed but origin/{UPDATE_BRANCH} is {fetched_revision or "unknown"}, '
                    f'expected {required_revision}',
                )
            target_revision = required_revision
        else:
            target_revision = f'origin/{UPDATE_BRANCH}'
        self.logger.info('merging Agent update against %s', target_revision)
        git('merge', '--no-edit', target_revision, timeout=120)
        try:
            source = target.read_text(encoding='utf-8')
        except (OSError, UnicodeError) as exc:
            raise APIError(f'cannot verify updated Agent: {exc}') from exc
        actual_revision = agent_revision(repository)
        if required_revision is not None:
            try:
                git('merge-base', '--is-ancestor', required_revision, actual_revision, timeout=30)
            except APIError as exc:
                raise APIError(
                    f'Git update completed but Agent checkout {actual_revision or "unknown"} does not contain '
                    f'required revision {required_revision}',
                ) from exc
        match = re.search(r"^VERSION\s*=\s*['\"]([^'\"]+)['\"]\s*$", source, re.MULTILINE)
        if required_revision is None and (not match or match.group(1) != required_version):
            actual = match.group(1) if match else 'unknown'
            raise APIError(
                f'Git update completed but Agent version is {actual}, expected {required_version}',
            )
        self.logger.info('Agent update verified; restarting')
        try:
            os.execv(sys.executable, [sys.executable, str(target), *sys.argv[1:]])
        except OSError as exc:
            raise APIError(f'updated Agent could not restart: {exc}') from exc

    @staticmethod
    def _stop_process(process: subprocess.Popen[Any]) -> None:
        if process.poll() is not None:
            return
        try:
            process.terminate()
            process.wait(timeout=2)
        except (subprocess.TimeoutExpired, OSError):
            try:
                process.kill()
            except OSError:
                pass
            # kill() only requests termination. Reap before callers remove the
            # work directory; Windows can retain file/directory locks until exit.
            process.wait()

    @staticmethod
    def _lease_deadline(value: Any) -> float:
        if type(value) is not str or not value:
            raise APIError('lease_expires_at must be a timezone-aware timestamp')
        try:
            expires = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if expires.tzinfo is None:
                raise ValueError('timestamp has no timezone')
            remaining = expires.timestamp() - time.time()
        except (OverflowError, OSError, ValueError) as exc:
            raise APIError('lease_expires_at must be a timezone-aware timestamp') from exc
        if not math.isfinite(remaining) or remaining <= 0:
            raise APIError('claim lease has already expired')
        return time.monotonic() + remaining

    def _lease_heartbeat_loop(self, job: dict[str, Any], stopped: threading.Event,
                              lease_lost: threading.Event,
                              process: subprocess.Popen[Any], deadline: float,
                              on_renew=None) -> None:
        interval = max(1.0, min(self.heartbeat_interval, self.lease_seconds / 3))
        delay = min(interval, max(0.0, deadline - time.monotonic()))
        while not stopped.wait(delay):
            if time.monotonic() >= deadline:
                lease_lost.set()
                self._stop_process(process)
                return
            try:
                response = self.transport.json(
                    path=f"/api/simc-agent/v1/jobs/{job['run_id']}/heartbeat/",
                    payload={'lease_token': job['lease_token'], 'instance_id': self.instance_id},
                    authorization=self.authorization,
                )
                if not response:
                    raise APIError('lease heartbeat returned an empty response')
                deadline = self._lease_deadline(response.get('lease_expires_at'))
                if on_renew is not None:
                    on_renew(deadline)
                delay = min(interval, max(0.0, deadline - time.monotonic()))
            except Exception as exc:
                if isinstance(exc, APIError) and exc.status in (403, 404, 409):
                    lease_lost.set()
                    self._stop_process(process)
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    lease_lost.set()
                    self._stop_process(process)
                    return
                delay = min(1.0, remaining)

    @staticmethod
    def _text(value: Any) -> str:
        if isinstance(value, bytes):
            return value.decode('utf-8', errors='replace')
        return value if isinstance(value, str) else str(value or '')

    @staticmethod
    def _bounded_read(path: Path, limit: int) -> bytes:
        try:
            with path.open('rb') as source:
                if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    raise APIError('artifact is not a regular file')
                data = source.read(limit + 1)
            if len(data) > limit:
                raise APIError('artifact byte limit exceeded')
            return data
        except OSError:
            raise APIError('artifact unavailable') from None

    def _deliver_conditional(self, path, run_id, metadata, report_name, report_bytes, evidence):
        """Resume exactly the persisted lease/instance, never adopt a new lease."""
        try:
            if metadata.get('conditional_evidence') is None:
                payload = {
                    'lease_token': metadata['lease_token'], 'instance_id': metadata['instance_id'],
                    'size': len(evidence), 'sha256': hashlib.sha256(evidence).hexdigest(),
                    'content_md5': base64.b64encode(hashlib.md5(evidence, usedforsecurity=False).digest()).decode('ascii'),
                }
                try:
                    ticket = self.transport.json(
                        path=f'/api/simc-agent/v1/jobs/{run_id}/evidence-upload/',
                        payload=payload, authorization=self.authorization,
                    )
                except APIError as exc:
                    _raise_if_run_cancelled(exc)
                    raise
                if isinstance(ticket, dict) and ticket.get('already_completed') is True:
                    self._discard_cancelled_completion(run_id, path)
                    return True
                if (not isinstance(ticket, dict) or ticket.get('protocol_version') != 1
                        or ticket.get('method') != 'PUT' or not isinstance(ticket.get('object_key'), str)
                        or not ticket['object_key'].startswith('simc_conditional_evidence/')
                        or not isinstance(ticket.get('headers'), dict)
                        or not isinstance(ticket.get('url'), str)):
                    raise APIError('invalid private evidence ticket')
                # No credentials/fence metadata are constructed by this client.
                # A raw lease must never enter the private object metadata.
                if any(metadata['lease_token'] == value for key, value in ticket['headers'].items()
                       if key.lower().startswith('x-oss-meta-')):
                    raise APIError('unsafe evidence metadata')
                try:
                    self.transport.put_bytes(url=ticket['url'], body=evidence, headers=ticket['headers'])
                except Exception:
                    # PUT response loss / forbid-overwrite retries are resolved
                    # by the server's authoritative private HEAD/GET validation.
                    pass
                metadata['conditional_evidence'] = {
                    'protocol_version': 1, 'object_key': ticket['object_key'],
                    'size': len(evidence), 'sha256': payload['sha256'],
                }
                self._save_completion_outbox(run_id, metadata, report_name, report_bytes, evidence_bytes=evidence)
            if metadata.get('report') is None:
                report = self._upload_report(run_id, metadata['lease_token'], report_bytes, report_name,
                                             instance_id=metadata['instance_id'])
                if report is None:
                    self._discard_cancelled_completion(run_id, path)
                    return True
                metadata['report'] = report
                self._save_completion_outbox(run_id, metadata, report_name, report_bytes, evidence_bytes=evidence)
            if not self._completion_json(run_id, metadata):
                # Neither descriptor proves its PUT succeeded without completion's
                # authoritative validation. Retry both with forbid-overwrite;
                # lost successful completions retain their idempotent identity.
                metadata['conditional_evidence'] = None
                metadata['report'] = None
                self._save_completion_outbox(run_id, metadata, report_name, report_bytes, evidence_bytes=evidence)
                return False
            path.unlink()
            _fsync_directory(self.completion_outbox_path)
            return True
        except RunCancelled:
            self._discard_cancelled_completion(run_id, path)
            return True
        except Exception:
            # Do not log ticket URLs, raw reports, or provider error bodies.
            self.logger.warning('conditional completion remains pending for Run %s', run_id)
            return False

    def _completion_outbox_file(self, run_id: int, completion_id: str) -> Path:
        if type(run_id) is not int or run_id <= 0 or not re.fullmatch(r'[0-9a-f]{32}', completion_id):
            raise APIError('completion outbox identity is invalid')
        return self.completion_outbox_path / f'run-{run_id}-{completion_id}.json'

    def _save_completion_outbox(self, run_id: int, metadata: dict[str, Any],
                                report_name: str | None = None,
                                report_bytes: bytes | None = None, *,
                                evidence_bytes: bytes | None = None) -> None:
        """Durably preserve an unacknowledged terminal completion before idling."""
        completion_id = metadata.get('completion_id')
        if not isinstance(completion_id, str):
            raise APIError('completion outbox identity is invalid')
        path = self._completion_outbox_file(run_id, completion_id)
        if set(metadata) - {'conditional_evidence', 'scene_sha256'} != {'lease_token', 'instance_id', 'completion_id', 'status', 'stdout', 'stderr', 'report'}:
            raise APIError('completion outbox payload is invalid')
        if (report_name is None) != (report_bytes is None):
            raise APIError('completion outbox report is invalid')
        if report_bytes is not None and (not report_name or len(report_bytes) > MAX_REPORT_BYTES):
            raise APIError('completion outbox report is invalid')
        if evidence_bytes is not None:
            from simc_conditional_evidence import decode
            decode(evidence_bytes)
            if metadata.get('status') != 'completed' or 'conditional_evidence' not in metadata:
                raise APIError('invalid conditional completion')
        self.completion_outbox_path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.completion_outbox_path.is_symlink() or not self.completion_outbox_path.is_dir():
            raise APIError('completion outbox must be a directory')
        encoded = json.dumps(
            {
                'run_id': run_id, 'metadata': metadata, 'report_name': report_name,
                **({'evidence_bytes': base64.b64encode(evidence_bytes).decode('ascii')}
                   if evidence_bytes is not None else {}),
                'report_bytes': (base64.b64encode(report_bytes).decode('ascii')
                                 if report_bytes is not None else None),
            }, separators=(',', ':'), ensure_ascii=False, allow_nan=False,
        ).encode('utf-8')
        fd, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', dir=str(self.completion_outbox_path))
        try:
            if not _is_windows():
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'wb', closefd=False) as output:
                output.write(encoded)
                output.flush()
            os.fsync(fd)
            os.close(fd)
            fd = -1
            os.replace(temporary, path)
            _fsync_directory(self.completion_outbox_path)
        finally:
            if fd >= 0:
                os.close(fd)
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass

    def _load_completion_outbox(self, path: Path, *, include_evidence=False):
        if path.is_symlink() or not path.is_file():
            raise APIError('completion outbox entry must be a regular file')
        if not _is_windows() and stat.S_IMODE(path.stat().st_mode) & 0o077:
            raise APIError('completion outbox entry permissions must be 0600 or stricter')
        try:
            value = json.loads(self._bounded_read(path, 40 * 1024 * 1024).decode('utf-8'))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise APIError(f'cannot read completion outbox entry: {exc}') from exc
        if not isinstance(value, dict) or set(value) - {'evidence_bytes'} != {'run_id', 'metadata', 'report_name', 'report_bytes'}:
            raise APIError('completion outbox entry is invalid')
        run_id, metadata = value['run_id'], value['metadata']
        report_name, encoded_report = value['report_name'], value['report_bytes']
        if type(run_id) is not int or run_id <= 0 or not isinstance(metadata, dict):
            raise APIError('completion outbox entry is invalid')
        if (report_name is None) != (encoded_report is None) or (report_name is not None and not isinstance(report_name, str)):
            raise APIError('completion outbox report is invalid')
        report_bytes = None
        if encoded_report is not None:
            if not isinstance(encoded_report, str):
                raise APIError('completion outbox report is invalid')
            try:
                report_bytes = base64.b64decode(encoded_report.encode('ascii'), validate=True)
            except (UnicodeError, ValueError) as exc:
                raise APIError('completion outbox report is invalid') from exc
            if len(report_bytes) > MAX_REPORT_BYTES:
                raise APIError('completion outbox report is invalid')
        completion_id = metadata.get('completion_id')
        if not isinstance(completion_id, str):
            raise APIError('completion outbox entry is invalid')
        expected = self._completion_outbox_file(run_id, completion_id)
        if path.name != expected.name:
            raise APIError('completion outbox entry identity is invalid')
        evidence = None
        if 'evidence_bytes' in value:
            from simc_conditional_evidence import decode
            try:
                evidence = base64.b64decode(value['evidence_bytes'], validate=True)
                decode(evidence)
            except Exception:
                raise APIError('invalid outbox evidence') from None
        if ('conditional_evidence' in metadata) != (evidence is not None):
            raise APIError('missing outbox evidence')
        result = (run_id, metadata, report_name, report_bytes)
        return (*result, evidence) if include_evidence else result

    def flush_completion_outbox(self) -> bool:
        # Concurrent execution slots must not drain/delete the same entry.
        with self._outbox_delivery_lock:
            return self._flush_completion_outbox()

    def _flush_completion_outbox(self) -> bool:
        """Try all durable completions before claiming new work; retain failures."""
        if not self.completion_outbox_path.exists():
            return True
        if self.completion_outbox_path.is_symlink() or not self.completion_outbox_path.is_dir():
            raise APIError('completion outbox must be a directory')
        delivered = True
        for path in sorted(self.completion_outbox_path.glob('*.json')):
            run_id, metadata, report_name, report_bytes, evidence = self._load_completion_outbox(path, include_evidence=True)
            if evidence is not None:
                delivered = self._deliver_conditional(path, run_id, metadata, report_name, report_bytes, evidence) and delivered
                continue
            if report_bytes is not None and metadata.get('report') is None:
                if report_name is None:
                    raise APIError('completion outbox report is invalid')
                try:
                    report = self._upload_report(
                        run_id, metadata['lease_token'], report_bytes, report_name,
                    )
                except RunCancelled:
                    self._discard_cancelled_completion(run_id, path)
                    continue
                except Exception as exc:
                    self.logger.warning('completion outbox report upload still pending for Run %s: %s', run_id, exc)
                    delivered = False
                    continue
                if report is None:
                    path.unlink()
                    self.logger.info('discarded already-completed outbox entry for Run %s', run_id)
                    continue
                metadata['report'] = report
                self._save_completion_outbox(
                    run_id, metadata, report_name=report_name, report_bytes=report_bytes,
                )
            try:
                acknowledged = self._completion_json(run_id, metadata)
            except RunCancelled:
                self._discard_cancelled_completion(run_id, path)
                continue
            if not acknowledged:
                self.logger.warning('completion outbox delivery still pending for Run %s', run_id)
                delivered = False
                continue
            path.unlink()
            self.logger.info('delivered completion outbox entry for Run %s', run_id)
        return delivered

    def _discard_cancelled_completion(self, run_id: int, path: Path) -> None:
        path.unlink()
        _fsync_directory(self.completion_outbox_path)
        self.logger.info('Run %s 已取消，已移除本地 outbox 并停止回传', run_id)

    def _completion_json(self, run_id: int, metadata: dict[str, Any]) -> bool:
        for attempt in range(COMPLETION_ATTEMPTS):
            try:
                self.transport.json(
                    path=f'/api/simc-agent/v1/jobs/{run_id}/complete/',
                    payload=metadata, authorization=self.authorization,
                )
                return True
            except Exception as exc:
                if isinstance(exc, APIError):
                    _raise_if_run_cancelled(exc)
                if (isinstance(exc, APIError) and exc.status is not None
                        and 400 <= exc.status < 500):
                    self.logger.warning('Run %s 完成回传被拒绝，保留待重试记录（HTTP %s）', run_id, exc.status)
                    return False
                if attempt + 1 == COMPLETION_ATTEMPTS:
                    return False
                self.stop_event.wait(min(
                    COMPLETION_RETRY_MAX_DELAY_SECONDS,
                    COMPLETION_RETRY_DELAY_SECONDS * (2 ** attempt),
                ))
        return False

    def _upload_report(self, run_id: int, lease_token: str,
                       report_bytes: bytes, report_name: str, *, instance_id=None) -> dict[str, Any] | None:
        sha256 = hashlib.sha256(report_bytes).hexdigest()
        content_md5 = base64.b64encode(
            hashlib.md5(report_bytes, usedforsecurity=False).digest()
        ).decode('ascii')
        payload = {
            'lease_token': lease_token, 'instance_id': instance_id or self.instance_id,
            'size': len(report_bytes), 'sha256': sha256, 'content_md5': content_md5,
        }
        last_error: Exception | None = None
        descriptor: dict[str, Any] | None = None
        for attempt in range(COMPLETION_ATTEMPTS):
            try:
                try:
                    ticket = self.transport.json(
                        path=f'/api/simc-agent/v1/jobs/{run_id}/report-upload/',
                        payload=payload, authorization=self.authorization,
                    )
                except APIError as exc:
                    # 只有控制端的取消响应可信，OSS 上传失败不能触发清理。
                    _raise_if_run_cancelled(exc)
                    raise
                if isinstance(ticket, dict) and ticket.get('already_completed') is True:
                    return None
                if not isinstance(ticket, dict):
                    raise APIError('control plane returned an invalid OSS upload ticket')
                object_key = ticket.get('object_key')
                expected_key = 'simc_agent_results/' + report_name
                if object_key != expected_key or ticket.get('method') != 'PUT':
                    raise APIError('control plane returned an invalid OSS report identity')
                url, headers = ticket.get('url'), ticket.get('headers')
                if type(url) is not str or type(headers) is not dict:
                    raise APIError('control plane returned an invalid OSS upload ticket')
                descriptor = {'object_key': object_key, 'size': len(report_bytes), 'sha256': sha256}
                self.transport.put_bytes(url=url, body=report_bytes, headers=headers)
                return descriptor
            except RunCancelled:
                raise
            except Exception as exc:
                last_error = exc
                if isinstance(exc, APIError) and exc.status in (403, 404):
                    break
                if attempt + 1 < COMPLETION_ATTEMPTS:
                    self.stop_event.wait(min(
                        COMPLETION_RETRY_MAX_DELAY_SECONDS,
                        COMPLETION_RETRY_DELAY_SECONDS * (2 ** attempt),
                    ))
        # A PUT response can be lost after OSS persisted the object. Returning the
        # descriptor lets completion's authoritative HEAD check resolve that case.
        if descriptor is not None:
            return descriptor
        raise APIError(f'OSS report upload failed: {last_error}')

    def _complete(self, run_id: int, lease_token: str, completion_id: str,
                  status: str, stdout: str, stderr: str,
                  report_bytes: bytes | None, report_name: str | None, *, scene_sha256=None) -> None:
        report = None
        upload_pending = False
        if status == 'completed':
            if report_bytes is None or not report_name:
                raise APIError('completed SimC run has no report')
            try:
                report = self._upload_report(
                    run_id, lease_token, report_bytes, report_name,
                )
                if report is None:
                    self.logger.info('Run %s was already completed; discarding duplicate completion', run_id)
                    return
            except RunCancelled:
                self.logger.info('Run %s 已取消，停止报告上传和完成回传', run_id)
                return
            except Exception as exc:
                # Preserve the successful simulation and its report locally.  A
                # later outbox drain retries the upload before reporting terminal
                # completion; it must never convert a network failure to failed.
                upload_pending = True
                self.logger.warning('report upload deferred in durable outbox for Run %s: %s', run_id, exc)

        # Keep the bounded proof prefix when noisy SimC output needs truncation.
        # The existing tail-only protocol would otherwise silently discard it.
        from simc_equipment_control import NATIVE_PROOF_MARKER, extract_native_proof, native_proof_marker
        if stdout.startswith(NATIVE_PROOF_MARKER):
            proof_prefix = native_proof_marker(extract_native_proof(stdout))
            _, _, output_body = stdout.partition('\n')
            completion_stdout = proof_prefix + _completion_output(
                output_body, COMPLETION_TEXT_MAX_BYTES - len(proof_prefix.encode('utf-8')),
            )
        else:
            completion_stdout = _completion_output(stdout, COMPLETION_TEXT_MAX_BYTES)
        metadata = {
            'lease_token': lease_token, 'instance_id': self.instance_id,
            'completion_id': completion_id, 'status': status,
            'stdout': completion_stdout,
            **({'scene_sha256': scene_sha256} if scene_sha256 and status == 'completed' else {}),
            'stderr': _utf8_tail(stderr, COMPLETION_TEXT_MAX_BYTES),
            'report': report if status == 'completed' else None,
        }
        if not upload_pending:
            try:
                if self._completion_json(run_id, metadata):
                    return
            except RunCancelled:
                self.logger.info('Run %s 已取消，停止完成回传', run_id)
                return
        # A response can be lost after the server committed this same completion.
        # Persist the exact payload and fixed completion_id, then let a future
        # idle cycle retry it before any new claim or maintenance can run.
        self._save_completion_outbox(
            run_id, metadata,
            report_name=report_name if status == 'completed' else None,
            report_bytes=report_bytes if status == 'completed' else None,
        )
        self.logger.warning('completion delivery deferred in durable outbox for Run %s', run_id)

    def execute_job(self, job: dict[str, Any]) -> None:
        # A valid run identity is the minimum needed to report malformed claims.
        if type(job) is not dict or type(job.get('run_id')) is not int or job['run_id'] <= 0:
            raise APIError('claim returned an invalid run_id')
        run_id = job['run_id']
        lease_token = job.get('lease_token')
        if type(lease_token) is not str or not lease_token:
            raise APIError('claim returned an invalid lease_token')
        completion_id = uuid.uuid4().hex
        scene_sha256 = None
        stdout = ''
        stderr = ''
        report_bytes: bytes | None = None
        output_name: str | None = None
        status = 'failed'
        conditional = 'conditional_authorization' in job
        conditional_saved = False
        lease_lost = threading.Event()
        heartbeat_stop: threading.Event | None = None
        heartbeat_thread: threading.Thread | None = None

        try:
            output_name = job.get('output_filename')
            if type(output_name) is not str or Path(output_name).name != output_name:
                raise APIError('claim returned an unsafe output filename')
            suffix = f'_run_{run_id}.html'
            task_id_text = output_name.removeprefix('simc_task_').removesuffix(suffix)
            if (not output_name.startswith('simc_task_') or not output_name.endswith(suffix)
                    or not task_id_text.isdigit() or int(task_id_text) <= 0):
                raise APIError('claim returned an unsafe output filename')
            input_text = job.get('input')
            if type(input_text) is not str:
                raise APIError('claim input must be a string')
            expected_hash = job.get('input_hash')
            if (type(expected_hash) is not str or len(expected_hash) != 64
                    or any(ch not in '0123456789abcdef' for ch in expected_hash)):
                raise APIError('claim input_hash must be 64 lowercase hexadecimal characters')
            actual_hash = hashlib.sha256(input_text.encode('utf-8')).hexdigest()
            if expected_hash != actual_hash:
                raise APIError('claim input hash mismatch')
            # Old control planes omitted this field: retain their input semantics.
            threads = job.get('threads')
            if 'threads' in job and (type(threads) is not int or threads <= 0):
                raise APIError('claim returned invalid threads')
            if conditional and threads is not None:
                values = re.findall(r'^\s*threads\s*=\s*([^\r\n]*)', input_text, re.MULTILINE)
                if values != [str(threads)]:
                    raise APIError('conditional threads differ from frozen input')
            timeout = min(
                self._positive_number(job.get('timeout_seconds'), 'timeout_seconds'),
                self.config.max_run_seconds,
            )
            lease_deadline = self._lease_deadline(job.get('lease_expires_at'))

            with tempfile.TemporaryDirectory(prefix=f'simc-agent-run-{run_id}-') as work:
                work_path = Path(work)
                input_path = work_path / f'run-{run_id}.simc'
                native_proof_text = ''
                if conditional or '# lmonitor_equipment_control_v1=' in input_text:
                    from simc_equipment_control import prepare_control_input, extract_native_proof, native_proof_marker
                    deadline = time.monotonic() + timeout
                    lease_lock = threading.Lock()

                    def record_probe_lease(confirmed_deadline):
                        nonlocal lease_deadline
                        # A late response from the preceding probe must not
                        # overwrite a newer confirmed renewal.
                        with lease_lock:
                            lease_deadline = max(lease_deadline, confirmed_deadline)

                    def probe_budget():
                        with lease_lock:
                            return min(lease_deadline, deadline) - time.monotonic()

                    def renew_probe_lease():
                        while not lease_lost.is_set():
                            if probe_budget() <= 0:
                                break
                            try:
                                response = self.transport.json(
                                    path=f'/api/simc-agent/v1/jobs/{run_id}/heartbeat/',
                                    payload={'lease_token': lease_token, 'instance_id': self.instance_id},
                                    authorization=self.authorization,
                                )
                                if not response:
                                    raise APIError('lease heartbeat returned an empty response')
                                record_probe_lease(self._lease_deadline(response.get('lease_expires_at')))
                            except Exception as exc:
                                if isinstance(exc, APIError) and exc.status in (403, 404, 409):
                                    lease_lost.set()
                                    raise
                                if not _is_transient_control_plane_error(exc):
                                    raise
                                remaining = probe_budget()
                                if remaining <= 0:
                                    break
                                time.sleep(min(1.0, remaining))
                                continue
                            if not lease_lost.is_set() and probe_budget() > 0:
                                return
                            break
                        lease_lost.set()
                        raise APIError('装备对照初始化期间任务租约失效或任务时限耗尽')

                    def execute_probe(command):
                        renew_probe_lease()
                        probe = subprocess.Popen(command, cwd=work, stdout=subprocess.PIPE,
                                                 stderr=subprocess.PIPE, env=os.environ.copy())
                        stopped = threading.Event()
                        thread = threading.Thread(
                            target=self._lease_heartbeat_loop,
                            args=(job, stopped, lease_lost, probe, lease_deadline), daemon=True,
                            kwargs={'on_renew': record_probe_lease},
                        )
                        thread.start()
                        try:
                            out, err = probe.communicate(timeout=max(0.1, min(60, deadline - time.monotonic())))
                            if lease_lost.is_set():
                                raise APIError('装备对照初始化期间任务租约失效')
                            return subprocess.CompletedProcess(command, probe.returncode, out, err)
                        finally:
                            self._stop_process(probe)
                            stopped.set()
                            thread.join(timeout=3)

                    input_text = prepare_control_input(
                        input_text, self.config.simc_path, work_path, execute=execute_probe,
                        **({'conditional_authorization': job['conditional_authorization']} if conditional else {}),
                    )
                    proof = extract_native_proof(input_text)
                    if proof is not None:
                        native_proof_text = native_proof_marker(proof)
                    renew_probe_lease()
                    timeout = deadline - time.monotonic()
                    if timeout <= 0:
                        raise APIError('装备对照初始化超出任务时限')
                if conditional:
                    input_path.write_bytes(input_text.encode('utf-8'))
                else:
                    input_path.write_text(input_text, encoding='utf-8')
                if job.get('scene_sha256'):
                    scene_binary = Path(self.config.simc_path)
                    scene_stat = _scene_file(scene_binary)
                    scene_sha256 = _scene_hash(scene_binary)
                    if scene_sha256 != job['scene_sha256']:
                        raise ValueError('场景二进制已变化，拒绝执行')
                json_name = f'run-{run_id}.json'
                process = subprocess.Popen(
                    [self.config.simc_path, input_path.name,
                     *([f'html={output_name}', f'json2={json_name}'] if conditional else []),
                     *([f'threads={threads}'] if threads is not None else [])], cwd=work,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    env=os.environ.copy(),
                )
                heartbeat_stop = threading.Event()
                heartbeat_thread = threading.Thread(
                    target=self._lease_heartbeat_loop,
                    args=(job, heartbeat_stop, lease_lost, process, lease_deadline),
                    name=f'simc-lease-{run_id}', daemon=True,
                )
                heartbeat_thread.start()
                try:
                    raw_stdout, raw_stderr = process.communicate(timeout=timeout)
                except subprocess.TimeoutExpired:
                    self._stop_process(process)
                    raw_stdout, raw_stderr = process.communicate()
                    raw_stderr = self._text(raw_stderr) + '\nSimC execution timed out'
                stdout, stderr = native_proof_text + self._text(raw_stdout), self._text(raw_stderr)
                if scene_sha256 and (_scene_file(scene_binary) != scene_stat or _scene_hash(scene_binary) != scene_sha256):
                    raise ValueError('场景执行期间二进制发生变化')
                if 'SimulationCraft has not been built with PTR data' in f'{stdout}\n{stderr}':
                    stderr = (stderr + '\nCurrent SimC binary does not support PTR data; refusing Live fallback').strip()
                    process.returncode = process.returncode or 1
                if lease_lost.is_set():
                    heartbeat_stop.set()
                    heartbeat_thread.join(timeout=3)
                    return  # Never complete work after losing its fencing lease.

                report_path = work_path / output_name
                if process.returncode == 0 and report_path.is_file():
                    size = report_path.stat().st_size
                    if size > MAX_REPORT_BYTES:
                        stderr = (stderr + '\nSimC report exceeds the 20 MiB client limit').strip()
                    else:
                        report_bytes = self._bounded_read(report_path, MAX_REPORT_BYTES)
                        if len(report_bytes) > MAX_REPORT_BYTES:
                            report_bytes = None
                            stderr = (stderr + '\nSimC report exceeds the 20 MiB client limit').strip()
                        elif report_bytes.lstrip().lower().startswith((b'<!doctype html', b'<html')):
                            status = 'completed'
                        else:
                            report_bytes = None
                            stderr = (stderr + '\nSimC report is not HTML').strip()
                elif process.returncode == 0:
                    stderr = (stderr + '\nSimC did not create the requested HTML report').strip()
                if conditional and status == 'completed':
                    from simc_conditional_evidence import encode, MAX_PREPARED_BYTES, MAX_REPORT_BYTES as JSON_LIMIT
                    evidence = encode(
                        self._bounded_read(input_path, MAX_PREPARED_BYTES).decode('utf-8'),
                        self._bounded_read(work_path / json_name, JSON_LIMIT).decode('utf-8'),
                    )
                    # Both artifacts reach the atomic, fsynced outbox before cleanup.
                    self._save_completion_outbox(run_id, {
                        'lease_token': lease_token, 'instance_id': self.instance_id,
                        'completion_id': completion_id, 'status': 'completed',
                        'stdout': _completion_output(stdout, COMPLETION_TEXT_MAX_BYTES),
                        'stderr': _utf8_tail(stderr, COMPLETION_TEXT_MAX_BYTES),
                        'report': None, 'conditional_evidence': None,
                    }, output_name, report_bytes, evidence_bytes=evidence)
                    conditional_saved = True
        except Exception as exc:
            if conditional:
                status, report_bytes = 'failed', None
                stdout, stderr = '', 'Conditional execution or evidence preparation failed'
            else:
                stderr = (stderr + f'\nSimC agent error: {exc}').strip()

        if lease_lost.is_set():
            if conditional_saved:
                self._discard_cancelled_completion(run_id, self._completion_outbox_file(run_id, completion_id))
            if heartbeat_stop is not None:
                heartbeat_stop.set()
            if heartbeat_thread is not None:
                heartbeat_thread.join(timeout=3)
            return
        try:
            if conditional_saved:
                self.flush_completion_outbox()
            else:
                self._complete(run_id, lease_token, completion_id, status, stdout, stderr,
                               report_bytes, output_name, **({'scene_sha256': scene_sha256} if scene_sha256 else {}))
        finally:
            if heartbeat_stop is not None:
                heartbeat_stop.set()
            if heartbeat_thread is not None:
                heartbeat_thread.join(timeout=3)

    def _maintain_simc_with_heartbeats(self, *, force: bool = False,
                                       required_revision: str | None = None) -> bool:
        stopped = threading.Event()

        def report_while_building() -> None:
            while not stopped.wait(max(1.0, self.heartbeat_interval)):
                try:
                    self.heartbeat('degraded', maintenance='simc_compile')
                except Exception as exc:
                    self.logger.warning('status heartbeat failed during SimC maintenance: %s', exc)

        thread = threading.Thread(
            target=report_while_building, name='simc-maintenance-heartbeat', daemon=True,
        )
        thread.start()
        try:
            return self._maintain_simc(
                force=force, required_revision=required_revision,
            )
        finally:
            stopped.set()
            thread.join(timeout=2)

    def run(self, once: bool = False) -> None:
        self.register_until_available(once=once)
        failures = 0
        self.logger.info(
            'Agent %s registered; instance=%s backend=%s',
            VERSION, self.instance_id, self.config.backend_identifier or 'enrollment-bound',
        )
        while not self.stop_event.is_set():
            outbox_failed = False
            try:
                if not self.flush_completion_outbox():
                    # Backlog delivery is deliberately non-blocking: a later Run
                    # completion gives it another batch retry opportunity, while
                    # an outage must not strand the whole Agent idle forever.
                    self.logger.warning('completion outbox still has pending entries; continuing to claim work')
            except Exception as exc:
                outbox_failed = True
                self.logger.exception('completion outbox delivery failed: %s', exc)
                if once:
                    raise
            lease_wait = self._lease_block_until - time.monotonic()
            if lease_wait > 0:
                try:
                    self.heartbeat('busy')
                except Exception as exc:
                    self.logger.warning('status heartbeat failed while waiting for lease expiry: %s', exc)
                if once:
                    return
                self.stop_event.wait(min(self.config.poll_interval_seconds, lease_wait))
                continue
            # Existing binaries remain usable even if the next scheduled
            # maintenance window later fails.  A task claim never triggers a
            # version check or rebuild.
            maintenance_error = None
            try:
                self._run_scheduled_maintenance_if_due()
            except Exception as exc:
                maintenance_error = exc
                self.logger.exception('SimC maintenance failed: %s', exc)
            try:
                self._idle_heartbeat('degraded' if maintenance_error else 'online')
                claimed = False
                capacity = 1 if once else self.config.max_concurrent_runs
                with ThreadPoolExecutor(max_workers=capacity,
                                        thread_name_prefix='simc-agent-run') as executor:
                    while not self.stop_event.is_set():
                        while (not self.stop_event.is_set()
                               and len(self._active_jobs) < capacity):
                            # Once the daily window opens, stop refilling free
                            # slots. Existing Runs drain normally; maintenance
                            # then executes from the outer idle cycle instead of
                            # being starved forever by a continuously non-empty
                            # queue.
                            if (self._should_run_scheduled_maintenance()
                                    and maintenance_error is None):
                                break
                            job = self.claim()
                            if not job:
                                break
                            claimed = True
                            self.logger.info('claimed Task %s Run %s', job.get('task_id'), job.get('run_id'))
                            run_id = job.get('run_id')
                            future = executor.submit(self.execute_job, job)
                            if isinstance(run_id, int):
                                self._active_jobs[run_id] = future
                            # 先登记已领取的任务，让独立续租不依赖节点探测和状态上报。
                            self.heartbeat('busy')
                        if not self._active_jobs:
                            break
                        completed, _ = wait(tuple(self._active_jobs.values()),
                                            return_when=FIRST_COMPLETED)
                        for run_id, future in list(self._active_jobs.items()):
                            if future not in completed:
                                continue
                            try:
                                future.result()
                            except Exception:
                                self._lease_block_until = time.monotonic() + self.lease_seconds
                                raise
                            finally:
                                self._active_jobs.pop(run_id, None)
                        if once:
                            break
                    self._lease_block_until = 0.0
                if self._active_jobs:
                    self.heartbeat('busy')
                elif claimed:
                    self._run_dispatched_maintenance(self.heartbeat('online'))
                failures = min(failures + 1, 8) if maintenance_error or outbox_failed else 0
                if once:
                    return
            except APIError as exc:
                failures = min(failures + 1, 8)
                self.logger.error('control-plane operation failed: %s', exc)
                if exc.status == 426 and exc.details.get('code') == 'agent_ahead_of_control_plane':
                    raise
                if exc.status == 426 and exc.details.get('code') == 'agent_update_required':
                    failures = 0
                    required_revision = exc.details.get('required_revision')
                    if (isinstance(required_revision, str)
                            and agent_revision(Path(self.config.repository_path)) != required_revision.lower()
                            and agent_revision_contains(required_revision, Path(self.config.repository_path))):
                        raise APIError(
                            'Agent revision is ahead of the deployed control plane', 426,
                            {'code': 'agent_ahead_of_control_plane',
                             'required_revision': required_revision.lower()},
                        )
                    self._self_update(
                        exc.details.get('required_version'),
                        required_revision=exc.details.get('required_revision'),
                    )
                if once:
                    raise
            except Exception:
                failures = min(failures + 1, 8)
                self.logger.exception('unexpected Agent runtime failure')
                if once:
                    raise
            if once:
                return
            delay = self.config.poll_interval_seconds
            if failures:
                delay = min(60, max(1, delay) * 2 ** (failures - 1) * random.uniform(1, 1.2))
            self.stop_event.wait(delay)

    def stop(self, *_args: Any) -> None:
        self.stop_event.set()


def main(consumer_class=None) -> int:
    parser = argparse.ArgumentParser(description='Standalone LMonitor SimC Agent')
    parser.add_argument(
        '--config', default=str(Path(__file__).resolve().with_name('simc_agent.json')),
        help='Path to agent JSON configuration (default: simc_agent.json beside this script)',
    )
    parser.add_argument('--once', action='store_true', help='Claim at most one Run and exit')
    args = parser.parse_args()
    try:
        ensure_configuration(args.config, interactive=sys.stdin.isatty())
        config = AgentConfig.load(args.config)
        log_path = config.log_path or str(
            Path(config.token_path).with_name('simc-agent.log')
        )
        logger = configure_logging(log_path)
        process_lock = AgentProcessLock(
            Path(config.token_path).with_name('.simc-agent-process.lock')
        )
        process_lock.acquire()
        try:
            consumer = (consumer_class or SimcAgentConsumer)(config, config_path=args.config)
            signal.signal(signal.SIGINT, consumer.stop)
            signal.signal(signal.SIGTERM, consumer.stop)
            consumer.run(once=args.once)
        finally:
            process_lock.release()
    except AgentAlreadyRunning as exc:
        active_logger = logging.getLogger(LOGGER_NAME)
        if active_logger.handlers:
            active_logger.error('%s', exc)
        else:
            print(f'[simc-agent] fatal: {exc}', flush=True)
        return 75
    except (ConfigError, APIError) as exc:
        active_logger = logging.getLogger(LOGGER_NAME)
        if active_logger.handlers:
            active_logger.exception('fatal Agent error: %s', exc)
        else:
            print(f'[simc-agent] fatal: {exc}', flush=True)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

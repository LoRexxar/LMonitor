"""Bounded cross-worker L1 (Django cache) + L2 (atomic disk) cache for SimC reference views.

Shares compressed JSON payloads across Gunicorn workers and survives max_requests worker
recycles without requiring external Redis or touching settings.py.
"""

from contextlib import contextmanager
from collections import OrderedDict
import hashlib
import json
import os
from pathlib import Path
import threading
import time
import zlib

from django.conf import settings
from django.core.cache import cache

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows local test environment
    fcntl = None

_CACHE_DIR_NAME = 'simc-reference-shared'
_INFLIGHT_GUARD = threading.Lock()
_INFLIGHT_LOCKS = OrderedDict()
_MAX_INFLIGHT_LOCKS = 512
_LOCK_STATE = threading.local()
_LOCK_WAIT_SECONDS = 8.0
_LOCK_POLL_INTERVAL = 0.05
_PRUNE_LOCK = threading.Lock()
_WRITE_COUNTER = 0
_PRUNE_INTERVAL = 150
_DEFAULT_MAX_FILES = 1500
_DEFAULT_MAX_BYTES = 32 * 1024 * 1024


def cache_digest(*parts):
    raw = '|'.join(str(part) for part in parts).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()[:32]


def _pack(payload):
    return zlib.compress(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8'), 6)


def _unpack(raw):
    if isinstance(raw, (bytes, bytearray)):
        return json.loads(zlib.decompress(raw).decode('utf-8'))
    return raw


def _disk_root():
    return Path(settings.BASE_DIR) / '.cache' / _CACHE_DIR_NAME


def _inflight_lock(cache_key):
    with _INFLIGHT_GUARD:
        lock = _INFLIGHT_LOCKS.get(cache_key)
        if lock is None:
            lock = threading.Lock()
            _INFLIGHT_LOCKS[cache_key] = lock
            if len(_INFLIGHT_LOCKS) > _MAX_INFLIGHT_LOCKS:
                _INFLIGHT_LOCKS.popitem(last=False)
        else:
            _INFLIGHT_LOCKS.move_to_end(cache_key)
        return lock


@contextmanager
def _process_lock(root, namespace, key_name, *, timeout=_LOCK_WAIT_SECONDS):
    if fcntl is None:
        yield True
        return
    lock_dir = root / '.locks'
    try:
        lock_dir.mkdir(parents=True, exist_ok=True)
        # 按命名空间分桶且严格使用非阻塞轮询+超时，避免跨层级共享锁桶或永久阻塞工作线程。
        safe_ns = ''.join(ch for ch in str(namespace) if ch.isalnum() or ch in ('_', '-'))[:24] or 'shared'
        bucket = hashlib.sha256(key_name.encode('ascii')).hexdigest()[:2]
        lock_path = lock_dir / f'{safe_ns}_{bucket}.lock'
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        yield False
        return
    acquired = False
    deadline = time.monotonic() + max(0.0, float(timeout))
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(_LOCK_POLL_INTERVAL)
            except OSError:
                break
        yield acquired
    finally:
        try:
            if acquired:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _read_disk(path, ttl):
    try:
        stat = path.stat()
        if ttl and (time.time() - stat.st_mtime) > ttl:
            return None
        return path.read_bytes()
    except OSError:
        return None


def _write_disk(root, path, packed, *, max_files=_DEFAULT_MAX_FILES, max_bytes=_DEFAULT_MAX_BYTES):
    global _WRITE_COUNTER
    try:
        root.mkdir(parents=True, exist_ok=True)
        tmp = root / f'.{path.name}.{os.getpid()}.{threading.get_ident()}.tmp'
        tmp.write_bytes(packed)
        os.replace(tmp, path)
    except OSError:
        return
    _WRITE_COUNTER += 1
    if _WRITE_COUNTER % _PRUNE_INTERVAL == 0:
        _prune_disk(root, max_files=max_files, max_bytes=max_bytes)


def _prune_disk(root, *, max_files=_DEFAULT_MAX_FILES, max_bytes=_DEFAULT_MAX_BYTES):
    if not _PRUNE_LOCK.acquire(blocking=False):
        return
    try:
        entries = []
        total_bytes = 0
        for item in root.iterdir():
            if not item.is_file() or item.suffix != '.zlib':
                continue
            try:
                st = item.stat()
            except OSError:
                continue
            entries.append((st.st_mtime, st.st_size, item))
            total_bytes += st.st_size
        if len(entries) <= max_files and total_bytes <= max_bytes:
            return
        entries.sort(key=lambda pair: pair[0])
        target_files = max(1, int(max_files * 0.75))
        target_bytes = max(1, int(max_bytes * 0.75))
        count = len(entries)
        for _, size, item in entries:
            if count <= target_files and total_bytes <= target_bytes:
                break
            try:
                item.unlink(missing_ok=True)
            except OSError:
                continue
            count -= 1
            total_bytes -= size
    except OSError:
        return
    finally:
        _PRUNE_LOCK.release()


def _build_and_store(cache_key, root, disk_path, builder, *, ttl, max_files, max_bytes):
    payload = builder()
    packed = _pack(payload)
    cache.set(cache_key, packed, ttl)
    _write_disk(root, disk_path, packed, max_files=max_files, max_bytes=max_bytes)
    return payload, False


def get_or_build_shared(namespace, digest, builder, *, ttl=1800,
                        max_files=_DEFAULT_MAX_FILES, max_bytes=_DEFAULT_MAX_BYTES,
                        lock_timeout=_LOCK_WAIT_SECONDS):
    """Return `(payload, hit)` from L1 LocMemCache -> L2 atomic disk -> bounded-lock builder."""
    cache_key = f'simc_shared:{namespace}:{digest}'
    raw = cache.get(cache_key)
    if raw is not None:
        return _unpack(raw), True

    root = _disk_root()
    disk_path = root / f'{namespace}_{digest}.zlib'
    disk_raw = _read_disk(disk_path, ttl)
    if disk_raw is not None:
        try:
            payload = _unpack(disk_raw)
        except (zlib.error, ValueError, UnicodeDecodeError):
            disk_raw = None
        else:
            cache.set(cache_key, disk_raw, ttl)
            return payload, True

    # 嵌套调用（如 page 内构建 tree/apl，或 rank_page 内构建 rank_scene）绝不再抢第二把锁，
    # 从数学上彻底杜绝单线程同桶 flock 自死锁与多线程 AB-BA 死锁；os.replace 写入本身保持原子性。
    depth = getattr(_LOCK_STATE, 'depth', 0)
    if depth > 0:
        return _build_and_store(
            cache_key, root, disk_path, builder, ttl=ttl, max_files=max_files, max_bytes=max_bytes,
        )

    lock = _inflight_lock(cache_key)
    lock_acquired = lock.acquire(timeout=max(0.0, float(lock_timeout)))
    _LOCK_STATE.depth = depth + 1
    try:
        raw = cache.get(cache_key)
        if raw is not None:
            return _unpack(raw), True
        with _process_lock(root, namespace, cache_key, timeout=lock_timeout):
            disk_raw = _read_disk(disk_path, ttl)
            if disk_raw is not None:
                try:
                    payload = _unpack(disk_raw)
                except (zlib.error, ValueError, UnicodeDecodeError):
                    disk_raw = None
                else:
                    cache.set(cache_key, disk_raw, ttl)
                    return payload, True
            return _build_and_store(
                cache_key, root, disk_path, builder, ttl=ttl, max_files=max_files, max_bytes=max_bytes,
            )
    finally:
        _LOCK_STATE.depth = depth
        if lock_acquired:
            lock.release()

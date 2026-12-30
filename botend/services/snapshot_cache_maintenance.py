"""Idle cache maintenance; deliberately independent of snapshot rebuild eligibility."""
import os
from pathlib import Path
import re
import stat
import threading
import time

from django.conf import settings
from django.db import close_old_connections
from utils.log import logger
from botend.services.snapshot_cache_gc import maintain_snapshot_caches
from .class_guide_snapshot import prune_class_guide_snapshots
from .raiderio_profile_cache import maintain_profile_cache
from .player_profile_storage import maintain_top_player_storage
from .spec_work_retention import maintain_work_cache

_APP_LOG_RE = re.compile(r'^\d{10}\.log$')


def prune_old_app_logs(*, apply=False, keep_days=30):
    """保守回收超过保留期的按天 Unix 时间戳应用日志，不触碰当天及未知日志。"""
    root = Path(settings.BASE_DIR) / 'logs'
    report = {
        'kind': 'app_logs', 'apply': bool(apply), 'status': 'ok',
        'deleted': 0, 'deleted_bytes': 0, 'error': '',
    }
    if not root.exists() or root.is_symlink() or not root.is_dir():
        return report
    cutoff = time.time() - max(1, int(keep_days)) * 86400
    with os.scandir(root) as entries:
        for entry in entries:
            if not _APP_LOG_RE.fullmatch(entry.name):
                continue
            try:
                info = Path(entry.path).lstat()
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                continue
            if info.st_mtime >= cutoff:
                continue
            if apply:
                try:
                    Path(entry.path).unlink()
                except FileNotFoundError:
                    continue
                report['deleted'] += 1
            report['deleted_bytes'] += info.st_size
    return report

_guard = threading.Lock()
_thread = None
_work_cursor = ''
_profile_cursor = 0
_player_cursor = 0


def run_maintenance_once():
    global _work_cursor, _profile_cursor, _player_cursor
    # Opt in after an operator reviews a production dry-run. Publishers retain
    # history even while automatic deletion is disabled.
    snapshot_apply = getattr(settings, 'SNAPSHOT_CACHE_GC_AUTO_APPLY', False) is True
    try:
        results = maintain_snapshot_caches(apply=snapshot_apply)
    except Exception as exc:
        results = [dict(kind='snapshot', apply=False, status='error',
                        deleted=0, deleted_bytes=0, error=str(exc))]
    try:
        results.append(prune_class_guide_snapshots(apply=snapshot_apply))
    except Exception as exc:
        results.append(dict(kind='class_guides', apply=snapshot_apply, status='error',
                            deleted=0, deleted_bytes=0, error=str(exc)))
    try:
        keep_days = int(getattr(settings, 'APP_LOG_RETENTION_DAYS', 30))
        results.append(prune_old_app_logs(apply=snapshot_apply, keep_days=keep_days))
    except Exception as exc:
        results.append(dict(kind='app_logs', apply=snapshot_apply, status='error',
                            deleted=0, deleted_bytes=0, error=str(exc)))
    try:
        from .combat_log_archive import maintain_archives
        deleted = maintain_archives()
        results.append(dict(kind='combat_logs', apply=True, status='ok', deleted=deleted, deleted_bytes=0))
    except Exception as exc:
        results.append(dict(kind='combat_logs', apply=True, status='error', deleted=0, deleted_bytes=0, error=str(exc)))
    if getattr(settings, 'SPEC_AGGREGATION_WORK_GC_ENABLED', True):
        try:
            result = maintain_work_cache(
                apply=getattr(settings, 'SPEC_AGGREGATION_WORK_GC_AUTO_APPLY', True) is True,
                after=_work_cursor)
            if result['status'] != 'busy':
                _work_cursor = result['next_cursor'] if result['has_more'] else ''
            results.append(result)
        except Exception as exc:
            results.append(dict(kind='aggregation_work', apply=False, status='error',
                                deleted=0, deleted_bytes=0, error=str(exc)))
    if getattr(settings, 'TOP_PLAYER_STORAGE_GC_ENABLED', True):
        apply = getattr(settings, 'TOP_PLAYER_STORAGE_GC_AUTO_APPLY', True) is True
        try:
            result = maintain_top_player_storage(apply=apply, after=_player_cursor)
            _player_cursor = result['next_cursor'] if result['has_more'] else 0
            if result['scanned']:
                results.append(result)
        except Exception as exc:
            results.append(dict(kind='top_player_storage', apply=apply, status='error',
                                deleted=0, deleted_bytes=0, error=str(exc)))
    if getattr(settings, 'RAIDERIO_PROFILE_CACHE_GC_ENABLED', True):
        apply = getattr(settings, 'RAIDERIO_PROFILE_CACHE_GC_AUTO_APPLY', True) is True
        try:
            result = maintain_profile_cache(apply=apply, after=_profile_cursor)
            _profile_cursor = result['next_cursor']
            results.append(result)
        except Exception as exc:
            results.append(dict(kind='raiderio_profile_cache', apply=apply, status='error',
                                deleted=0, deleted_bytes=0, error=str(exc)))
    try:
        from .storage_lifecycle_maintenance import run_extended_maintenance
        results.extend(run_extended_maintenance())
    except Exception as exc:
        # 一个领域的导入或检查失败，不能掩盖其他领域的回收结果。
        results.append(dict(kind='lifecycle', apply=False, status='error',
                            deleted=0, deleted_bytes=0, error=str(exc)))
    if getattr(settings, 'VARIANT_TEXT_MAINTENANCE_ENABLED', True):
        try:
            from .variant_text import maintain_variant_text
            results.append(maintain_variant_text())
        except Exception as exc:
            results.append(dict(kind='variant_text', apply=True, status='error',
                                deleted=0, deleted_bytes=0, error=str(exc)))
    for result in results:
        logger.info('[Snapshot Cache Maintenance] kind=%s apply=%s status=%s deleted=%s bytes=%s error=%s',
                    result['kind'], result['apply'], result['status'], result['deleted'],
                    result['deleted_bytes'], result.get('error', ''))
        if result.get('compacted'):
            logger.info('角色资料缓存压缩：写入=%s，行数=%s，预计节省字节=%s',
                        result['apply'], result['compacted'], result['compacted_bytes_saved'])
        if result.get('reasons'):
            logger.info('[Snapshot Cache Maintenance] kind=%s paused=%s read_bytes=%s reasons=%s',
                        result['kind'], result.get('paused_scopes', 0),
                        result.get('bytes_read', 0), result['reasons'])
        if result['kind'] == 'variant_text' and 'items' in result:
            logger.info('装备共享文本维护：检查物品=%s，修改变体=%s，下次起点=%s，错误数=%s',
                        result['items'], result['variants'], result.get('next_cursor', ''), len(result['errors']))
    return results


def _loop(lifecycle=None):
    from botend.backend_lifecycle import worker_cycles
    interval = lambda: max(60, int(getattr(settings, 'SNAPSHOT_CACHE_GC_INTERVAL_SECONDS', 3600)))
    for _ in worker_cycles(lifecycle, interval=interval, label='snapshot-cache-maintenance'):
        close_old_connections()
        try:
            run_maintenance_once()
        except Exception:
            logger.exception('[Snapshot Cache Maintenance] cycle failed')
        finally:
            close_old_connections()



def start_snapshot_cache_maintenance_worker(*, lifecycle=None):
    global _thread
    if not getattr(settings, 'SNAPSHOT_CACHE_GC_WORKER_ENABLED', True):
        return None
    with _guard:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_loop, kwargs={'lifecycle': lifecycle},
                                       name='snapshot-cache-maintenance', daemon=True)
            _thread.start()
        return _thread

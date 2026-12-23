"""WCL 不可变文档追加分包、存量外置及引用安全回收。"""
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from datetime import timedelta
import json
import os
from pathlib import Path
import re
import stat
import struct
import threading
import zlib

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.db.models.deletion import ProtectedError
from django.utils import timezone

from botend.models import (
    PtrAtlasSample, PtrMplusFight, SpecDungeonRanking, SpecRaidRanking, WclCollectionCycle,
    WclCombatantDocument, WclCombatantFact, WclConsumableObservation,
)
from .wcl_combatant_store import _hash, _json

_PACK = re.compile(r'pack-([0-9]{6})\.bin')
_MARKER = '.wcl-combatant-docs-v1'
_LOCK = threading.Lock()
_HEADER = struct.Struct('>4sBI')
_CRC = struct.Struct('>I')


def external_storage_enabled():
    enabled = getattr(settings, 'WCL_DOCUMENT_EXTERNAL_STORAGE_ENABLED', None)
    if isinstance(enabled, bool):
        return enabled
    name = str(settings.DATABASES['default']['NAME'])
    # Django 测试运行器会把 :memory: 转成共享内存 URI。
    return name != ':memory:' and not (name.startswith('file:') and 'mode=memory' in name)


def _root():
    root = Path(getattr(settings, 'WCL_DOCUMENT_STORAGE_DIR',
                        Path(settings.BASE_DIR) / 'var' / 'wcl-combatant-docs'))
    if '..' in root.parts:
        raise ValueError('文档目录不可包含上级路径')
    root = root.absolute()
    if any(p.is_symlink() or getattr(p, 'is_junction', lambda: False)() for p in (root, *root.parents)):
        raise ValueError('文档目录不可包含链接或上级路径')
    return root


def _open(path, mode):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError('文档存储只允许普通文件')
    def opener(name, flags):
        return os.open(name, flags | getattr(os, 'O_NOFOLLOW', 0), 0o600)

    stream = open(path, mode, opener=opener)
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        stream.close()
        raise ValueError('文档文件类型或链接数异常')
    return stream


def _check_marker(root):
    with _open(root / _MARKER, 'rb') as marker:
        if marker.read(5) != b'WDOC':
            raise ValueError('文档目录标记无效')


@contextmanager
def _writer(root):
    root.mkdir(parents=True, exist_ok=True)
    with _LOCK, _open(root / 'pack.lock', 'ab') as lock:
        if os.name == 'posix':
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        if not (root / _MARKER).exists():
            if any(p.name != 'pack.lock' for p in root.iterdir()):
                raise ValueError('拒绝初始化非空且无标记的文档目录')
            with _open(root / _MARKER, 'xb') as marker:
                marker.write(b'WDOC')
                marker.flush()
                os.fsync(marker.fileno())
        _check_marker(root)
        yield
        if os.name == 'posix':
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)


def _frame(raw):
    data = zlib.compress(raw, level=6)
    return _HEADER.pack(b'WDOC', 1, len(data)) + data + _CRC.pack(zlib.crc32(data) & 0xffffffff)


def append_documents(items):
    """输入为摘要到 (种类, 正文) 的映射。数据库回滚只会留下不可见的无引用帧。"""
    frames = {}
    for digest, (kind, payload) in items.items():
        if _hash([kind, payload]) != digest:
            raise ValueError('文档内容摘要不符')
        frames[digest] = _frame(_json(payload).encode())
    return _append_frames(frames)


def _append_frames(frames):
    if not frames:
        return {}
    root = _root()
    limit = getattr(settings, 'WCL_DOCUMENT_PACK_MAX_BYTES', 32 * 1024 * 1024)
    if type(limit) is not int or limit <= 0:
        raise ValueError('分包大小须为正整数')
    index = {}
    with _writer(root), ExitStack() as stack:
        number = max((int(m[1]) for p in root.iterdir() if (m := _PACK.fullmatch(p.name))), default=1)
        stream = None
        for digest, frame in frames.items():
            while True:
                if stream is None:
                    if number > 999999:
                        raise ValueError('文档包序号已耗尽')
                    name = f'pack-{number:06d}.bin'
                    stream = stack.enter_context(_open(root / name, 'ab'))
                offset = stream.tell()
                if not offset or offset + len(frame) <= limit:
                    break
                stream.flush()
                os.fsync(stream.fileno())
                stack.close()
                stream = None
                number += 1
            stream.write(frame)
            index[digest] = (name, offset, len(frame))
        stream.flush()
        os.fsync(stream.fileno())
    return index


def _decode(frame, doc):
    magic, version, size = _HEADER.unpack_from(frame)
    if magic != b'WDOC' or version != 1 or size != len(frame) - _HEADER.size - _CRC.size:
        raise ValueError('文档帧头或长度异常')
    data = frame[_HEADER.size:-_CRC.size]
    if zlib.crc32(data) & 0xffffffff != _CRC.unpack_from(frame, len(frame) - _CRC.size)[0]:
        raise ValueError('文档帧 CRC 校验失败')
    decoder = zlib.decompressobj()
    raw = decoder.decompress(data)
    if not decoder.eof or decoder.unused_data:
        raise ValueError('文档压缩流异常')
    value = json.loads(raw.decode('utf-8'))
    if _hash([doc.kind, value]) != doc.content_hash:
        raise ValueError('文档内容摘要不符')
    return value


def read_document_payloads(docs):
    """按包和偏移批读，结果以内容摘要为键。外置文档损坏时绝不回退到空列表。"""
    result, groups = {}, defaultdict(list)
    for doc in docs:
        if doc.storage_pack == '':
            result[doc.content_hash] = doc.payload
            continue
        if not _PACK.fullmatch(doc.storage_pack):
            raise ValueError('文档包名非法')
        if (type(doc.storage_offset) is not int or doc.storage_offset < 0
                or type(doc.storage_length) is not int or doc.storage_length <= _HEADER.size + _CRC.size):
            raise ValueError('文档索引非法')
        groups[doc.storage_pack].append(doc)
    if not groups:
        return result
    root = _root()
    _check_marker(root)
    for name, group in groups.items():
        with _open(root / name, 'rb') as stream:
            size = os.fstat(stream.fileno()).st_size
            for doc in sorted(group, key=lambda d: d.storage_offset):
                offset, length = doc.storage_offset, doc.storage_length
                if offset + length > size:
                    raise ValueError('文档索引超出文件范围')
                if hasattr(os, 'pread'):
                    frame = os.pread(stream.fileno(), length, offset)
                else:
                    stream.seek(offset)
                    frame = stream.read(length)
                if len(frame) != length:
                    raise ValueError('文档帧读取不完整')
                result[doc.content_hash] = _decode(frame, doc)
    return result


def _protected_fights(cutoff, codes=None):
    from .wcl_collection_cycle import frozen_combatant_records

    protected = set()
    for model in (SpecDungeonRanking, SpecRaidRanking, PtrMplusFight, PtrAtlasSample,
                  WclCombatantFact, WclConsumableObservation):
        query = model.objects.filter(fight_id__gt=0).exclude(report_code='').exclude(report_code=None)
        if codes is not None:
            query = query.filter(report_code__in=codes)
        if model in (WclCombatantFact, WclConsumableObservation):
            query = query.filter(fetched_at__gte=cutoff)
        protected.update(query.order_by().values_list('report_code', 'fight_id').distinct().iterator())
    for cycle in WclCollectionCycle.objects.exclude(phase='published').iterator(chunk_size=10):
        for row in frozen_combatant_records(cycle):
            key = (row['report_code'], row['fight_id'])
            if codes is None or key[0] in codes:
                protected.add(key)
    return protected


def _old_ids(model, cutoff, protected, after, limit):
    """只扫描轻量主键和战斗键，避免向 SQL 填充全量保护集合。"""
    ids = []
    query = model.objects.filter(fetched_at__lt=cutoff).order_by('pk')
    while len(ids) <= limit:
        page = list(query.filter(pk__gt=after).values_list('pk', 'report_code', 'fight_id')[:10000])
        ids.extend(pk for pk, code, fight in page if (code, fight) not in protected)
        if len(page) < 10000:
            break
        after = page[-1][0]
    return ids[:limit], len(ids) > limit


def _orphan_docs(cutoff):
    facts = WclCombatantFact.objects
    return WclCombatantDocument.objects.filter(
        ~Exists(facts.filter(gear_document_id=OuterRef('pk'))),
        ~Exists(facts.filter(talent_document_id=OuterRef('pk'))),
        created_at__lt=cutoff,
    ).order_by('pk')


def _collect_documents(result, cutoff, limit, after):
    query = _orphan_docs(cutoff).filter(pk__gt=after)
    ids = list(query.values_list('pk', flat=True)[:limit + 1])
    result['has_more_documents'] = len(ids) > limit
    ids = ids[:limit]
    if not ids:
        return None

    def count(rows):
        result['deleted_documents'] = len(rows)
        result['deleted_document_inline_bytes'] = sum(
            len(_json(doc.payload).encode()) for doc in rows if not doc.storage_pack)

    if not result['apply']:
        count(list(query.filter(pk__in=ids).only('payload', 'storage_pack')))
    else:
        with transaction.atomic():
            locked = list(WclCombatantDocument.objects.select_for_update().filter(pk__in=ids)
                          .order_by('pk').values_list('pk', flat=True))
            rows = list(query.filter(pk__in=locked).only('payload', 'storage_pack'))
            try:
                with transaction.atomic():
                    WclCombatantDocument.objects.filter(pk__in=[doc.pk for doc in rows]).delete()
            except ProtectedError:
                # 整批回滚后保留并发引用的文档，未处理行留待下一次维护。
                rows = []
            count(rows)
    return ids[-1] if result['has_more_documents'] else None


def gc_wcl_combatant_storage(*, apply=False, grace_days=14, fact_limit=2000, doc_limit=2000,
                             now=None, _scan=None):
    """单批回收。命令内共享只读候选快照和游标；实际删除前重新读取活跃引用。"""
    if type(grace_days) is not int or grace_days < 7:
        raise ValueError('宽限期至少 7 天')
    _validate_limit(fact_limit, 10000)
    _validate_limit(doc_limit, 10000)
    cutoff = (now or timezone.now()) - timedelta(days=grace_days)
    scan = {} if _scan is None else _scan
    if 'protected' not in scan:
        scan['protected'] = _protected_fights(cutoff)
    result = dict(apply=apply, grace_days=grace_days, protected_fights=len(scan['protected']),
                  deleted_documents=0, deleted_document_inline_bytes=0, has_more_documents=False)
    candidates = {}
    for key, model in (('facts', WclCombatantFact), ('consumables', WclConsumableObservation)):
        cursor = scan.get(key, 0)
        ids, more = (_old_ids(model, cutoff, scan['protected'], cursor, fact_limit)
                     if cursor is not None else ([], False))
        scan[key] = ids[-1] if more else None
        result['has_more_' + key] = more
        result['deleted_' + key] = len(ids)
        if ids and apply:
            candidates[key] = model.objects.filter(pk__in=ids, fetched_at__lt=cutoff)
    if candidates:
        with transaction.atomic():
            locked = {key: list(query.select_for_update().order_by('pk').values_list(
                'pk', 'report_code', 'fight_id')) for key, query in candidates.items()}
            codes = {code for rows in locked.values() for _, code, _ in rows}
            protected = _protected_fights(cutoff, codes)
            for key, rows in locked.items():
                ids = [pk for pk, code, fight in rows if (code, fight) not in protected]
                result['deleted_' + key] = candidates[key].filter(pk__in=ids).delete()[0]
    # 事实扫描结束时从头复查一次，覆盖此前游标之后才解除引用的旧文档。
    if apply and not result['has_more_facts'] and scan.get('revisit'):
        scan['documents'] = 0
        scan['revisit'] = False
    if result['has_more_facts']:
        scan['revisit'] = True
    if scan.get('documents', 0) is not None:
        scan['documents'] = _collect_documents(result, cutoff, doc_limit, scan.get('documents', 0))
    return result


def _validate_limit(value, maximum):
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f'每批数量须为 1 至 {maximum} 的整数')


def externalize_wcl_documents(*, apply=False, limit=1000, after=0):
    _validate_limit(limit, 5000)
    if type(after) is not int or after < 0:
        raise ValueError('起始主键须为非负整数')
    query = WclCombatantDocument.objects.filter(pk__gt=after, storage_pack='').order_by('pk')
    batch = list(query[:limit + 1])
    docs = batch[:limit]
    result = dict(apply=apply, scanned=len(docs), externalized=0, inline_bytes=0, compressed_bytes=0,
                  pack_bytes=0, has_more=len(batch) > limit, next_cursor=docs[-1].pk if docs else after)
    frames = {}
    for doc in docs:
        if _hash([doc.kind, doc.payload]) != doc.content_hash:
            raise ValueError(f'内联文档 {doc.pk} 摘要不符')
        raw = _json(doc.payload).encode()
        frames[doc.content_hash] = _frame(raw)
        result['inline_bytes'] += len(raw)
    result['pack_bytes'] = sum(map(len, frames.values()))
    result['compressed_bytes'] = result['pack_bytes'] - len(docs) * (_HEADER.size + _CRC.size)
    if not apply or not docs:
        return result
    index = _append_frames(frames)
    for doc in docs:
        doc.storage_pack, doc.storage_offset, doc.storage_length = index[doc.content_hash]
    read_document_payloads(docs)
    with transaction.atomic():
        originals = {doc.pk: doc for doc in docs}
        locked = WclCombatantDocument.objects.select_for_update().filter(
            pk__in=originals, storage_pack='').order_by('pk')
        changes = []
        for row in locked.iterator(chunk_size=100):
            doc = originals[row.pk]
            if row.content_hash != doc.content_hash or _hash([row.kind, row.payload]) != doc.content_hash:
                raise ValueError(f'内联文档 {row.pk} 已变更')
            doc.payload = []
            changes.append(doc)
        WclCombatantDocument.objects.bulk_update(
            changes, ['storage_pack', 'storage_offset', 'storage_length', 'payload'], batch_size=100)
        result['externalized'] = len(changes)

    return result

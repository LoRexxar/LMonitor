"""下载固定正式服版本的 Wago 表，验证完整性并保存可重放的来源清单。"""
import csv
import hashlib
import html
import io
import json
import logging
import re
from urllib.parse import urlencode
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import BoundedSemaphore, RLock

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from botend.services.download_checkpoint import (PartDownload, atomic_bytes, atomic_json,
                                                read_json, valid_rows)


TABLES = (
    'JournalInstance', 'JournalEncounter', 'JournalEncounterSection', 'JournalEncounterItem',
    'JournalSectionXDifficulty', 'JournalItemXDifficulty', 'JournalTier', 'JournalTierXInstance',
    'JournalEncounterCreature', 'Map', 'MapDifficulty', 'Difficulty', 'Item', 'ItemSparse',
    'ItemSpec', 'ItemSpecOverride', 'ChrSpecialization', 'GemProperties',
    'Spell', 'SpellName', 'SpellEffect', 'SpellMisc', 'SpellDuration', 'SpellRadius',
    'SpellRange', 'SpellAuraOptions', 'SpellTargetRestrictions', 'DungeonEncounter', 'JournalEncounterXDifficulty',
)
LOCALIZED_TABLES = {'JournalInstance', 'JournalEncounter', 'JournalEncounterSection', 'JournalTier',
                    'JournalEncounterCreature', 'Map', 'Difficulty', 'ItemSparse', 'Spell', 'SpellName'}
DOWNLOAD_SLOTS = BoundedSemaphore(12)
logger = logging.getLogger(__name__)


def _maintenance(root):
    from .download_retention import maintain_download_parts
    report = maintain_download_parts(root, apply=True)
    warning = report.get('maintenance_warning') or report.get('blocked')
    if warning:
        logger.warning('Download parts maintenance warning for %s: %s', root, warning)
    return report


def http_session():
    session = requests.Session()
    # 批量 CSV 经本机系统代理会长时间卡住；直连下载不改动系统代理设置。
    session.trust_env = False
    session.headers['User-Agent'] = 'LMonitor-AdventureJournal/1.0'
    session.mount('https://', HTTPAdapter(max_retries=Retry(
        total=3, backoff_factor=1, status_forcelist=[429, 500, 502, 503, 504])))
    return session


def inertia(text):
    match = re.search(r'data-page="([^"]+)"', text)
    if not match:
        raise ValueError('Wago 未返回可识别的数据页面')
    return json.loads(html.unescape(match.group(1)))['props']


def latest_retail_build():
    with http_session() as session:
        response = session.get('https://wago.tools/builds', params={'product': 'wow'}, timeout=(10, 60))
        response.raise_for_status()
        rows = inertia(response.text)['builds']['data']
    builds = [r['version'] for r in rows if r.get('product') == 'wow']
    if not builds:
        raise ValueError('未找到正式服版本；不会使用 PTR 默认版本')
    return max(builds, key=lambda b: tuple(map(int, b.split('.'))))


def spell_name_table_missing(response):
    return response.status_code in (400, 404) and 'table not found' in response.text.casefold()


def project_spell_names(content):
    """从新版 Spell CSV 保留原始顺序，仅输出 SpellName 的两列。"""
    fields = ('ID', 'Name_lang')
    reader = csv.reader(io.StringIO(content.decode('utf-8-sig'), newline=''))
    headers = next(reader, [])
    if not set(fields).issubset(headers):
        raise ValueError('Spell 缺少投影字段 ID 或 Name_lang')
    ident, name = (headers.index(field) for field in fields)
    buffer = io.StringIO(newline='')
    writer = csv.writer(buffer)
    writer.writerow(fields)
    seen_ids = set()
    for row in reader:
        if not row:
            continue
        if len(row) != len(headers):
            raise ValueError('Spell 返回不完整 CSV，拒绝派生 SpellName')
        spell_id = int(row[ident])
        if spell_id in seen_ids:
            raise ValueError('Spell 包含重复记录，拒绝派生 SpellName')
        seen_ids.add(spell_id)
        writer.writerow((row[ident], row[name]))
    return buffer.getvalue().encode('utf-8')


class WagoJournalSource:
    def __init__(self, build, directory, *, offline=False, refresh=False, progress=None, max_workers=6,
                 branch='unspecified', segmented=True):
        if not re.fullmatch(r'\d+\.\d+\.\d+\.\d+', build):
            raise ValueError('必须指定完整游戏版本号')
        self.build = build
        self.branch = branch
        self.directory = Path(directory) / build / 'zhCN'
        self.offline = offline
        self.refresh = refresh
        self.segmented = segmented
        self.progress = progress or (lambda message: None)
        self.max_workers = max(1, min(6, int(max_workers)))
        self.manifest = {}
        self._selected_row_ids = {}
        self._part_downloads = {}
        self._spell_lock = RLock()

    def identity(self, table, locale):
        return dict(branch=self.branch, build=self.build, table=table, locale=locale)

    def segmented_table(self, table, locale):
        from .download_retention import download_lock
        with download_lock(self.directory / f'{table}.{locale}.parts'):
            return self._segmented_table_locked(table, locale)

    def _segmented_table_locked(self, table, locale):
        """按来源行号取得 ID 边界，分段流式下载，失败仅重试未完成段。"""
        params = {'build': self.build, 'locale': locale, 'sort[ID]': 'asc'}
        with http_session() as session:
            response = session.get(f'https://wago.tools/api/db2-find/{table}', params=params, timeout=(10, 45))
            response.raise_for_status()
            page = response.json()
        total = int(page['total'])
        per_page = int(page['per_page'])
        chunk_size = 5000
        if total <= 0 or per_page <= 0 or chunk_size % per_page:
            raise ValueError(f'{table} 返回无效分页边界')
        directory = self.directory / f'{table}.{locale}.parts'
        checkpoint = PartDownload(directory, self.identity(table, locale), total, chunk_size,
                                  self.refresh, per_page=per_page)
        self._part_downloads[table, locale] = checkpoint

        def segment(offset):
            count = min(chunk_size, total - offset)
            saved = checkpoint.load(offset, count)
            if saved is not None:
                return saved
            with DOWNLOAD_SLOTS, http_session() as session:
                if offset:
                    response = session.get(f'https://wago.tools/api/db2-find/{table}',
                                           params={**params, 'page': offset // per_page + 1}, timeout=(10, 60))
                    response.raise_for_status()
                    position = response.json()
                else:
                    position = page
                if int(position['total']) != total or int(position['per_page']) != per_page:
                    raise ValueError(f'{table} 来源条数或分页布局在下载中变化，请重新同步')
                first_id = int(position['data'][0]['ID'])
                with session.get(f'https://wago.tools/db2/{table}/csv',
                                 params={**params, 'filter[ID]': f'>{first_id - 1}'},
                                 stream=True, timeout=(10, 60)) as response:
                    response.raise_for_status()
                    lines = (line.decode('utf-8-sig') + '\n' for line in response.iter_lines())
                    reader = csv.DictReader(lines)
                    rows = []
                    for row in reader:
                        if len(rows) == count:
                            break
                        rows.append(row)
                    if not valid_rows(rows, count) or int(rows[0]['ID']) != first_id:
                        raise ValueError(f'{table} 分段 {offset} 返回不完整数据')
            checkpoint.save(offset, rows)
            self.progress(f'{table} 分段完成：{offset + count}/{total}')
            return rows
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            groups = list(pool.map(segment, range(0, total, chunk_size)))
        rows = [row for group in groups for row in group]
        if not valid_rows(rows, total):
            raise ValueError(f'{table} 分段合并不完整或包含重复记录')
        buffer = io.StringIO(newline='')
        writer = csv.DictWriter(buffer, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
        return buffer.getvalue().encode('utf-8')

    def table(self, table, locale='zhCN', *, row_filter=None, required_fields=()):
        if self.offline:
            return self._table_locked(table, locale, row_filter=row_filter, required_fields=required_fields)
        if table in ('Spell', 'SpellName'):
            with self._spell_lock:
                return self._table_locked(table, locale, row_filter=row_filter, required_fields=required_fields)
        if not self.segmented or table not in ('ItemSparse', 'SpellEffect', 'SpellMisc'):
            return self._table_locked(table, locale, row_filter=row_filter, required_fields=required_fields)
        from .download_retention import download_lock

        root = self.directory / f'{table}.{locale}.parts'
        with download_lock(root):
            self._part_downloads.pop((table, locale), None)
            _maintenance(root)
            result = self._table_locked(table, locale, row_filter=row_filter, required_fields=required_fields)
            _maintenance(root)
            return result

    def _derive_spell_names(self, locale):
        key = 'Spell' if locale == 'zhCN' else f'Spell.{locale}'
        source = self.manifest.get(key)
        if source is None:
            self.table('Spell', locale, row_filter=lambda row: False, required_fields=('Name_lang',))
            source = self.manifest[key]
        content = (self.directory / f'{key}.csv').read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        if digest != source['sha256']:
            raise ValueError('Spell 来源在派生 SpellName 期间变化')
        return project_spell_names(content), source['rows'], digest

    def _table_locked(self, table, locale='zhCN', *, row_filter=None, required_fields=(), lower_id=None, range_field='ID', exact_ids=()):
        key = table if locale == 'zhCN' else f'{table}.{locale}'
        identity: dict = self.identity(table, locale)
        params = {'build': self.build, 'locale': locale}
        if lower_id is not None:
            key += f'.gt-{lower_id}' if range_field == 'ID' else f'.{range_field}.gt-{lower_id}'
            params[f'filter[{range_field}]'] = f'>{lower_id}'
            identity['lower_id'] = lower_id
            if range_field != 'ID':
                identity['range_field'] = range_field
        if exact_ids:
            joined = '|'.join(map(str, exact_ids))
            key += f'.{range_field}.in-{hashlib.sha256(joined.encode()).hexdigest()}'
            params[f'filter[{range_field}]'] = joined
            identity.update(range_field=range_field, exact_ids=list(exact_ids))
        path = self.directory / f'{key}.csv'
        url = f'https://wago.tools/db2/{table}/csv?build={self.build}&locale={locale}'
        if lower_id is not None:
            url += f'&filter%5B{range_field}%5D=%3E{lower_id}'
        if exact_ids:
            url = f'https://wago.tools/db2/{table}/csv?{urlencode(params)}'
        metadata_path = path.with_suffix('.csv.manifest.json')
        saved = read_json(metadata_path) if not self.offline or table == 'SpellName' else None
        cached = path.read_bytes() if path.exists() else None
        verified = (isinstance(saved, dict) and saved.get('identity') == identity
                    and cached is not None and saved.get('sha256') == hashlib.sha256(cached).hexdigest())
        if verified and table == 'SpellName' and saved.get('derived_from') == 'Spell':
            verified = (saved.get('url') == '' and saved.get('headers') == ['ID', 'Name_lang']
                        and type(saved.get('rows')) is int and saved['rows'] > 0
                        and bool(re.fullmatch(r'[a-f0-9]{64}', str(saved.get('source_sha256') or ''))))
        if self.offline and not path.exists():
            raise ValueError(f'离线数据缺少 {table}')
        derived_rows = None
        source_sha256 = ''
        reused_projection = False
        if not self.offline and (self.refresh or not verified):
            if lower_id is None and self.segmented and table in ('ItemSparse', 'SpellEffect', 'SpellMisc'):
                content = self.segmented_table(table, locale)
            else:
                with http_session() as session:
                    response = session.get(url, timeout=(15, 180))
                    if table == 'SpellName' and spell_name_table_missing(response):
                        content, derived_rows, source_sha256 = self._derive_spell_names(locale)
                    else:
                        response.raise_for_status()
                        content = response.content
        else:
            content = cached
            if table == 'SpellName' and verified and saved.get('derived_from') == 'Spell':
                derived_rows, source_sha256 = saved['rows'], saved['source_sha256']
                reused_projection = True
        reader = csv.DictReader(io.StringIO(content.decode('utf-8-sig'), newline=''))
        missing_fields = {'ID', *required_fields} - set(reader.fieldnames or ())
        # Wago returns an empty body (no CSV header) for a verified empty
        # exact-ID slice. Its independent page count below must still be zero.
        if missing_fields and not (exact_ids and not content.strip()):
            missing = '、'.join(sorted(missing_fields))
            raise ValueError(f'{table} 缺少投影字段 {missing}')
        rows = []
        seen_ids = set()
        total_rows = 0
        for row in reader:
            if 'ID' not in row or None in row or None in row.values():
                raise ValueError(f'{table} 返回空表或不完整 CSV，拒绝发布')
            row_id = row['ID']
            if lower_id is not None and int(row[range_field]) <= lower_id:
                raise ValueError(f'{table} 返回筛选范围外的 {range_field}')
            if row_id in seen_ids:
                raise ValueError(f'{table} 包含重复记录')
            seen_ids.add(row_id)
            total_rows += 1
            if row_filter is None or row_filter(row):
                rows.append(row)
        if not total_rows and not exact_ids:
            raise ValueError(f'{table} 返回空表或不完整 CSV，拒绝发布')
        # 联机下载额外比较页面声明总数，阻止截断但语法仍合法的 CSV。
        reused_source = (not self.offline and not self.refresh and verified and saved.get('url') == url
                         and (lower_id is not None or not self.segmented))
        if reused_source:
            if total_rows != saved.get('rows'):
                raise ValueError(f'{table} 缓存条数与清单不符')
        elif derived_rows is not None:
            if total_rows != derived_rows:
                raise ValueError('SpellName 的派生条数与 Spell 不一致')
        elif not self.offline:
            with http_session() as session:
                response = session.get(f'https://wago.tools/db2/{table}',
                                       params=params, timeout=(10, 90))
                response.raise_for_status()
                props = inertia(response.text)
            if props.get('currentVersion') != self.build or int(props['data']['total']) != total_rows:
                raise ValueError(f'{table} 的版本或完整条数校验不通过')
        metadata = {'rows': total_rows, 'sha256': hashlib.sha256(content).hexdigest(),
                    'url': '' if derived_rows is not None else url,
                    'identity': identity, 'headers': reader.fieldnames}
        if derived_rows is not None:
            metadata.update(derived_from='Spell', source_sha256=source_sha256)
        if not self.offline and not (reused_projection or reused_source):
            atomic_bytes(path, content)
            try:
                atomic_json(metadata_path, metadata)
            except BaseException:
                # A metadata failure must not leave a newly replaced CSV next
                # to the old manifest. Each write is atomic; the table lock
                # serializes cooperating writers through this rollback.
                if cached is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_bytes(path, cached)
                raise
            checkpoint = self._part_downloads.get((table, locale))
            if checkpoint is not None:
                checkpoint.complete(metadata)
        self.manifest[key] = metadata
        if row_filter is not None:
            self.manifest[key]['selected_rows'] = len(rows)
        suffix = f'（选中 {len(rows)} 条）' if row_filter is not None else ''
        self.progress(f'{table}：{total_rows} 条{suffix}')
        return rows

    def select_tail(self, table, values, *, locale, field='ID', required_fields=()):
        """核对 Wago 高位区间后，仅保留实际引用的行。"""
        if (table, field) not in {('Item', 'ID'), ('ItemSparse', 'ID'), ('Spell', 'ID'),
                                  *((name, 'SpellID') for name in ('SpellEffect', 'SpellMisc',
                                    'SpellAuraOptions', 'SpellTargetRestrictions'))}:
            raise ValueError('不支持该预览区间字段')
        ids = {int(value) for value in values}
        if not ids:
            return []
        # Legacy season drops/spells span nearly the entire ID range. Avoid
        # materializing two full client tables for a few hundred references.
        if self.branch == 'ptr' and min(ids) < 250000:
            selected = []
            ordered = sorted(ids)
            for start in range(0, len(ordered), 100):
                chunk = ordered[start:start + 100]
                # Wago uses substring search for a single bare number, but
                # pipe-delimited values select an exact set (also for one ID).
                exact = chunk if len(chunk) > 1 else chunk * 2
                group = self._table_locked(table, locale, required_fields=(field, *required_fields),
                                           exact_ids=exact, range_field=field)
                if any(int(row[field]) not in chunk for row in group):
                    raise ValueError(f'{table} 返回未请求的 PTR 记录')
                selected.extend(group)
            return selected
        lower_id = min(ids) - 1
        return self._table_locked(table, locale, row_filter=lambda row: int(row[field]) in ids,
                                  required_fields=(field, *required_fields), lower_id=lower_id, range_field=field)

    def select(self, table, values, *, field='ID', locale=None):
        """完整校验来源表，但只保留业务引用的行，避免大表常驻内存。"""
        values = {str(value) for value in values}
        locale = locale or ('zhCN' if table in LOCALIZED_TABLES else 'enUS')
        rows = self.table(
            table,
            locale,
            row_filter=lambda row: row[field] in values,
            required_fields=(field,),
        )
        key = table if locale == 'zhCN' else f'{table}.{locale}'
        selected = self._selected_row_ids.setdefault(key, set())
        selected.update(row['ID'] for row in rows)
        self.manifest[key]['selected_rows'] = len(selected)
        return rows

    def load(self, table_names=TABLES):
        table_names = tuple(table_names)
        unknown = set(table_names) - set(TABLES)
        if unknown:
            raise ValueError(f'未知冒险手册表：{", ".join(sorted(unknown))}')
        with ThreadPoolExecutor(max_workers=min(3, self.max_workers)) as pool:
            result = dict(zip(table_names, pool.map(
                lambda table: self.table(table, 'zhCN' if table in LOCALIZED_TABLES else 'enUS'), table_names)))
        return result

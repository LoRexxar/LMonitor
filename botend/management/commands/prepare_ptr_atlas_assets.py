"""从 Wago 准备同构建的 PTR 怪物库素材，既有 WCL 场次只读。"""
import csv
import hashlib
from io import BytesIO, TextIOWrapper
import json
from pathlib import Path
import re

from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_datetime
from PIL import Image
from requests import RequestException

from botend.models import PtrAtlasSample
from botend.services.download_checkpoint import atomic_bytes, atomic_json, read_json
from botend.services.download_retention import download_lock
from botend.services.journal_source import http_session
from botend.services.ptr_mplus_atlas import client_data as client
from botend.services.ptr_mplus_atlas.storage import lookup_ids, ptr_builds
from botend.services.ptr_mplus_atlas.portraits import prepare_portraits

TABLES = (*client.SUPPLEMENTAL_TABLES, 'Creature', 'SpellInterrupts')
MB = 1024 * 1024


def download(session, endpoint, limit, **params):
    if session is None:
        raise ValueError(f'离线缺少已校验的素材 {endpoint}')
    with session.get('https://wago.tools/' + endpoint, params=params, timeout=(10, 120),
                     allow_redirects=False, stream=True) as response:
        if response.status_code != 200:
            raise ValueError(f'{endpoint} HTTP {response.status_code}')
        data = bytearray()
        for chunk in response.iter_content(65536):
            data.extend(chunk)
            if len(data) > limit:
                raise ValueError(f'{endpoint} 超出下载上限')
        return data


def validate_csv(name, data):
    with TextIOWrapper(BytesIO(data), encoding='utf-8-sig', newline='') as stream:
        rows = csv.DictReader(stream, strict=True)
        required = {'Creature': 'Name_lang', 'SpellInterrupts': 'SpellID'}.get(name, 'ID')
        if not {'ID', required}.issubset(rows.fieldnames or ()):
            raise ValueError(f'{name} 表头不完整')
        if name == 'ScenarioStep' and not {'CriteriatreeID', 'CriteriaTreeID'}.intersection(rows.fieldnames):
            raise ValueError('场景步骤表缺少条件树编号')
        if name == 'JournalEncounterXDifficulty' and not {'JournalEncounterID', 'DifficultyID'} <= set(rows.fieldnames):
            raise ValueError('首领难度关系表缺列')
        seen = set()
        for row in rows:
            if None in row or None in row.values() or not row['ID'].isdigit() or row['ID'] in seen:
                raise ValueError(f'{name} 行不完整或重复')
            seen.add(row['ID'])
        if not seen:
            raise ValueError(f'{name} 返回空表')


class Assets:
    def __init__(self, build, out, session):
        self.build, self.out, self.session = build, out, session
        self.hashes = {}
        self.fetched = 0
        self.identity = dict(branch='ptr', product='wowxptr', build=build)

    def start(self):
        checkpoint = self.out / '.atlas-build.json'
        previous = read_json(checkpoint)
        if previous is None and any(p.name != '.download.lock' for p in self.out.iterdir()):
            raise ValueError('请使用新的素材目录，已有文件缺少构建凭据')
        path = self.out / 'builds.json'
        if previous and previous.get('build') != self.build:
            raise ValueError('不能跨构建复用素材目录')
        if previous and path.is_file() and client.checksum(path) == previous['sha256']:
            raw = path.read_bytes()
        else:
            raw = download(self.session, 'api/builds', 32 * MB)
        row = next((r for r in json.loads(raw)['wowxptr'] if r['version'] == self.build), None)
        if (not row or row.get('product', 'wowxptr') != 'wowxptr' or not row.get('build_config')
                or not parse_datetime(row.get('created_at', ''))):
            raise ValueError('目标 wowxptr 构建缺失或无效')
        self.identity['build_config'] = row['build_config']
        receipt = dict(self.identity, sha256=hashlib.sha256(raw).hexdigest())
        if previous and any(previous.get(k) != v for k, v in self.identity.items()):
            raise ValueError('构建配置变化，请使用新的素材目录')
        if previous != receipt or not path.exists() or client.checksum(path) != receipt['sha256']:
            atomic_json(checkpoint, receipt)
            atomic_bytes(path, raw)

    def ensure(self, path, endpoint, limit, validate, **params):
        name = path.relative_to(self.out).as_posix()
        receipt = path.with_suffix(path.suffix + '.origin.json')
        source = dict(self.identity, path=name, endpoint=endpoint, params=params)
        cache = read_json(receipt)
        if (cache and cache.get('source') == source and path.is_file()
                and path.stat().st_size <= limit and client.checksum(path) == cache.get('sha256')):
            digest = cache['sha256']
        else:
            data = download(self.session, endpoint, limit, **params)
            validate(data)
            digest = hashlib.sha256(data).hexdigest()
            atomic_bytes(path, data)
            atomic_json(receipt, dict(source=source, sha256=digest))
            self.fetched += 1
        self.hashes[name] = digest

    def image(self, path, fid, size=None):
        if fid <= 0:
            raise ValueError(f'无效文件号 {fid}')

        def validate(data):
            with Image.open(BytesIO(data), formats=['BLP', 'PNG', 'WEBP', 'JPEG']) as image:
                if max(image.size) > 4096 or (size and size != image.size):
                    raise ValueError(f'{fid} 图片尺寸错误')
                image.load()

        self.ensure(path, f'api/casc/{fid}', 16 * MB, validate, version=self.build)

    def prepare(self, db2, verified, lua=None, rotation=None):
        self.start()
        for name in TABLES:
            self.ensure(self.out / f'{name}.csv', f'db2/{name}/csv', 128 * MB,
                        lambda data: validate_csv(name, data), build=self.build, locale='zhCN')
        skipped = []
        for name in client.OPTIONAL_TABLES:
            path = self.out / f'{name}.csv'
            table = name.split('.')[0]
            try:
                self.ensure(path, f'db2/{table}/csv', 128 * MB, lambda data: validate_csv(table, data),
                            build=self.build, locale='enUS' if name == 'CriteriaTree' or name.endswith('.enUS') else 'zhCN')
            except (OSError, ValueError, RequestException, csv.Error):
                if path.exists():
                    raise
                skipped.append(name)
        supplemental = self.hashes.copy()
        legacy = self.out / 'SpellName.enUS.csv'
        if legacy.is_file():
            previous = read_json(self.out / 'atlas-source.json') or {}
            if previous.get('supplemental_db2', {}).get(legacy.name) != client.checksum(legacy):
                raise ValueError('已有英文名称表与构建清单不符')
            supplemental[legacy.name] = previous['supplemental_db2'][legacy.name]
        maps = client.map_data(db2, self.out, {}, prepare=self.image, rotation=rotation)
        if not all(any(f['image'] for f in dungeon['floors']) for dungeon in maps.values()):
            raise ValueError('轮换副本底图不完整')
        # 只借用同赛季日志的法术编号选图。描述、难度、文件号全部取目标构建。
        observations = PtrAtlasSample.objects.filter(
            dungeon__build__in=ptr_builds(),
            dungeon__map_id__in=maps).values_list('observations', flat=True).iterator(chunk_size=20)
        npcs, ids = lookup_ids(observations)
        ids.update(sid for dungeon in maps.values() for boss in dungeon['journal'] for sid in boss['spells'])
        client.spell_data(db2, self.out, ids, self.build, {}, prepare=self.image,
                          encounters=[boss for dungeon in maps.values() for boss in dungeon['journal']])
        bosses = {boss['id'] for dungeon in maps.values() for boss in dungeon['journal']}
        npcs.update(npc for npc, (jid, _) in client.JOURNAL_NPC_NAMES.items() if jid in bosses)
        portraits, missing = prepare_portraits(self, db2, npcs, lua)
        manifest = dict(self.identity, verified_db2=verified, supplemental_db2=supplemental,
                        portraits=portraits, missing_portraits=missing,
                        images={k: v for k, v in self.hashes.items() if k not in supplemental})
        path = self.out / 'atlas-source.json'
        if read_json(path) != manifest:
            atomic_json(path, manifest)
        client.build_sources(self.build, db2, self.out)
        warning = '，跳过可选表：' + '、'.join(skipped) if skipped else ''
        return f'副本 {len(maps)}，补充表 {len(supplemental)}，图片 {len(manifest["images"])}，头像 {len(portraits)}，缺图 {len(missing)}，本轮补取表和图片 {self.fetched}{warning}'


class Command(BaseCommand):
    stealth_options = ('rotation',)
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('--build', required=True)
        parser.add_argument('--db2', required=True, type=Path)
        parser.add_argument('--out', required=True, type=Path)
        parser.add_argument('--mdt-lua-dir', type=Path, help='本地 MDT 午夜副本 Lua 文件目录')
        parser.add_argument('--offline', action='store_true', help='仅使用已校验的本地素材和头像')
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument('--dry-run', action='store_true')
        mode.add_argument('--apply', action='store_true')

    def handle(self, build, db2, out, apply, **options):
        if not re.fullmatch(r'\d+\.\d+\.\d+\.\d+', build):
            raise CommandError('需要完整的 PTR 构建号')
        try:
            verified = client.verified_sources(build, db2)
            if not apply:
                if (out / 'atlas-source.json').exists():
                    client.build_sources(build, db2, out)
                return f'本地预检通过，目标 wowxptr {build}，补充表 {len(TABLES)} 张。--apply 下载并校验图片。'
            lua = options['mdt_lua_dir']
            if lua and not lua.is_dir():
                raise CommandError('MDT Lua 目录不存在')
            with download_lock(out):
                if options['offline']:
                    return Assets(build, out, None).prepare(db2, verified, lua, options.get('rotation'))
                with http_session() as session:
                    return Assets(build, out, session).prepare(db2, verified, lua, options.get('rotation'))
        except (RequestException, OSError, ValueError, KeyError, TypeError, csv.Error,
                Image.DecompressionBombError) as exc:
            raise CommandError(f'素材准备失败，修复后可在相同目录续传：{exc}') from exc

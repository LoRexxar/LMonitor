"""独立同步 MDT PTR 分支（如 ptr-12.2）作为路线规划器软合并叠加层，不触碰正式服版本。"""

import csv
import io
import logging
import re
from pathlib import Path

import requests
from django.conf import settings
from django.db import transaction
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from botend.models import (
    MythicDungeonDataVersion,
    MythicDungeonPoi,
    WowSpellSnapshot,
    WowWagoMonitorState,
)
from botend.mythic_planner.auto_update import (
    API_ROOT,
    MAX_ARCHIVE_BYTES,
    SHA_RE,
    builtin_package_path,
    extract_source,
    payload_counts,
    seed_metadata,
)
from botend.mythic_planner.icon_assets import build_wowhead_icon_url
from botend.mythic_planner.importer import import_mythic_dungeon_payload
from botend.mythic_planner.mdt_converter import (
    WORLDMAP_TILE_COLUMNS,
    WORLDMAP_TILE_ROWS,
    build_payload,
    compose_maps,
    compose_worldmap_tiles,
)
from botend.mythic_planner.wowhead_tooltips import fetch_wowhead_tooltip
from botend.services.article_image_service import _get_request_proxies


PTR_VERSION_KEY = 'mdt-ptr-12-2'
PTR_SOURCE_NAME = 'MythicDungeonToolsPTR'
PTR_DEFAULT_BRANCH = 'ptr-12.2'
PTR_DEFAULT_GROUP_KEY = 'midnight-season-3'
PTR_DEFAULT_WAGO_BUILD = '12.2.0.71601'

WORLDMAP_UIMAP_IDS = {
    'the-stonecore': 324,
    'iron-docks': 595,
    'the-underrot': 1041,
}

PTR_LOCALE_ZH_FALLBACKS = {
    'Midnight Season 3': '至暗之夜 第三赛季 (PTR)',
    'ThraegarsStand': '斯雷加坚守之地',
    'TheUnderrot': '地渊孢林',
    'IronDocks': '钢铁码头',
    'SanguineDepths': '赤红深渊',
    'TheStonecore': '巨石之核',
    'UldamanLegacyOfTyr': '奥达曼：提尔的遗产',
}

logger = logging.getLogger(__name__)


class UpstreamPtrClient:
    """只读访问 GitHub ptr 分支与 Wago DB2/CASC 地图切片。"""

    def __init__(self, request_client=None):
        self.session = requests.Session()
        self.session.headers.update({'User-Agent': 'LMonitor-MDT-PTR/1.0'})
        proxies = _get_request_proxies(request_client)
        if proxies:
            self.session.proxies.update(proxies)
        retry = Retry(
            total=3,
            backoff_factor=0.6,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=('GET',),
            respect_retry_after_header=False,
        )
        self.session.mount('https://', HTTPAdapter(max_retries=retry))

    def close(self):
        self.session.close()

    def latest_branch_commit(self, branch=PTR_DEFAULT_BRANCH):
        branch = str(branch or PTR_DEFAULT_BRANCH).strip()
        if not re.fullmatch(r'[A-Za-z0-9._/-]+', branch):
            raise ValueError(f'非法分支名：{branch}')
        with self.session.get(f'{API_ROOT}/branches/{branch}', timeout=(15, 45)) as response:
            response.raise_for_status()
            payload = response.json()
        commit = ((payload.get('commit') or {}).get('sha') or '').strip()
        if not SHA_RE.fullmatch(commit):
            raise ValueError(f'无法解析分支 {branch} 的提交哈希。')
        return {'branch': branch, 'commit': commit}

    def download_branch(self, commit, destination):
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        url = f'https://codeload.github.com/Nnoggie/MythicDungeonTools/zip/{commit}'
        total = 0
        with self.session.get(url, stream=True, timeout=(15, 60)) as response:
            response.raise_for_status()
            with destination.open('wb') as output:
                for block in response.iter_content(1024 * 1024):
                    total += len(block)
                    if total > MAX_ARCHIVE_BYTES:
                        raise ValueError('上游 PTR 压缩包超过允许的体积。')
                    output.write(block)
        return extract_source(destination, destination.parent / 'source')

    def _get_bytes(self, url, *, timeout=(15, 45)):
        with self.session.get(url, timeout=timeout) as response:
            response.raise_for_status()
            return response.content

    def fetch_wago_worldmap_tiles(self, dungeon_uimap_ids, *, build, cache_dir):
        """从 Wago DB2 + CASC 获取 4×3 客户端 WorldMap BLP 切片（带本地磁盘缓存）。"""
        cache_dir = Path(cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        needed_uimaps = {str(uimap_id) for uimap_id in dungeon_uimap_ids.values()}

        xart_cache = cache_dir / f'UiMapXMapArt-{build}.csv'
        if not xart_cache.is_file():
            xart_cache.write_bytes(self._get_bytes(f'https://wago.tools/db2/UiMapXMapArt/csv?build={build}'))
        art_by_uimap = {}
        for row in csv.DictReader(io.StringIO(xart_cache.read_text(encoding='utf-8-sig'))):
            if row.get('UiMapID') in needed_uimaps and row.get('PhaseID', '0') == '0':
                art_by_uimap[row['UiMapID']] = row['UiMapArtID']
        missing_uimaps = sorted(needed_uimaps - set(art_by_uimap))
        if missing_uimaps:
            raise RuntimeError(f'Wago UiMapXMapArt({build}) 缺少 UiMapID：{", ".join(missing_uimaps)}')

        tile_cache = cache_dir / f'UiMapArtTile-{build}.csv'
        if not tile_cache.is_file():
            tile_cache.write_bytes(self._get_bytes(f'https://wago.tools/db2/UiMapArtTile/csv?build={build}'))
        needed_arts = set(art_by_uimap.values())
        fdids_by_art = {}
        for row in csv.DictReader(io.StringIO(tile_cache.read_text(encoding='utf-8-sig'))):
            art_id = row.get('UiMapArtID')
            if art_id not in needed_arts or row.get('LayerIndex', '0') != '0':
                continue
            r_idx, c_idx = int(row['RowIndex']), int(row['ColIndex'])
            if 0 <= r_idx < WORLDMAP_TILE_ROWS and 0 <= c_idx < WORLDMAP_TILE_COLUMNS:
                fdids_by_art.setdefault(art_id, {})[(r_idx, c_idx)] = row['FileDataID']

        result = {}
        for dungeon_key, uimap_id in dungeon_uimap_ids.items():
            art_id = art_by_uimap[str(uimap_id)]
            coords = fdids_by_art.get(art_id, {})
            if len(coords) != WORLDMAP_TILE_ROWS * WORLDMAP_TILE_COLUMNS:
                raise RuntimeError(f'{dungeon_key} (UiMapArtID={art_id}) 切片数量异常：{len(coords)}')
            tiles = {}
            for coord, fdid in sorted(coords.items()):
                blp_path = cache_dir / f'{build}-{fdid}.blp'
                if not blp_path.is_file():
                    blp_path.write_bytes(self._get_bytes(f'https://wago.tools/api/casc/{fdid}?version={build}'))
                tiles[coord] = blp_path
            result[dungeon_key] = tiles
        return result


def resolve_ptr_wago_build(explicit_build=None):
    if explicit_build:
        return str(explicit_build).strip()
    state = (
        WowWagoMonitorState.objects.filter(branch__in=('wowxptr', 'wowt'), is_active=True)
        .exclude(build='')
        .order_by('-updated_at', '-id')
        .first()
    )
    if state and state.build:
        return state.build.strip()
    return PTR_DEFAULT_WAGO_BUILD


def _seed_ptr_metadata(live_version, existing_ptr_version):
    snapshots, icons, metadata = seed_metadata(live_version)
    if existing_ptr_version:
        for spell in existing_ptr_version.spells.filter(is_active=True):
            snapshots[spell.spell_id] = {
                **snapshots.get(spell.spell_id, {}),
                'name': spell.name,
                'name_zh': spell.name_zh,
                'description': spell.description_zh,
                'icon_url': spell.icon_url,
            }
        for poi in MythicDungeonPoi.objects.filter(floor__dungeon__data_version=existing_ptr_version, is_active=True):
            info = ((poi.metadata or {}).get('source') or {}).get('info') or {}
            if info.get('spellId'):
                spell_id = int(info['spellId'])
                snapshots[spell_id] = {
                    **snapshots.get(spell_id, {}),
                    **((poi.metadata or {}).get('tooltip') or {}),
                    'name_zh': poi.label,
                    'icon_url': poi.icon_url,
                }
        for dungeon in existing_ptr_version.dungeons.filter(is_active=True):
            for enemy in dungeon.enemies.filter(is_active=True):
                if enemy.icon_url:
                    icons[(dungeon.key, enemy.key)] = enemy.icon_url
    return snapshots, icons, metadata


def collect_ptr_spell_snapshots(
    spell_ids,
    poi_ids,
    *,
    live_version=None,
    existing_ptr_version=None,
    fetch_remote=True,
):
    snapshots, icons, metadata = _seed_ptr_metadata(live_version, existing_ptr_version)
    known_spell_ids = set(snapshots)
    all_ids = set(spell_ids) | set(poi_ids)

    # 先按 PTR 构建，再按正式服构建，从站内法术快照补齐中文名与说明。
    for branch_group in (('wowxptr', 'wowt'), ('wow',)):
        rows = WowSpellSnapshot.objects.filter(
            branch__in=branch_group,
            locale='zhCN',
            spell_id__in=all_ids,
        ).order_by('updated_at')
        for row in rows:
            current = snapshots.setdefault(row.spell_id, {})
            for field, value in (('name', row.name), ('name_zh', row.name_zh), ('description', row.description)):
                if not current.get(field) and value and '$' not in value:
                    current[field] = value

    remote_fetched = 0
    remote_missing = []
    if fetch_remote:
        for spell_id in sorted(all_ids):
            current = snapshots.setdefault(spell_id, {})
            required = ('name', 'name_zh') if spell_id in known_spell_ids else ('name', 'name_zh', 'icon_url')
            if spell_id in poi_ids:
                required += ('icon_url', 'description_zh', 'description')
            if all(current.get(field) for field in required):
                continue
            zh = fetch_wowhead_tooltip(spell_id, locale=4, branch='ptr', include_buff=spell_id in poi_ids)
            en = fetch_wowhead_tooltip(spell_id, locale=0, branch='ptr', include_buff=spell_id in poi_ids)
            if not (zh and zh.get('name')):
                zh = fetch_wowhead_tooltip(spell_id, locale=4, branch='live', include_buff=spell_id in poi_ids) or zh
            if not (en and en.get('name')):
                en = fetch_wowhead_tooltip(spell_id, locale=0, branch='live', include_buff=spell_id in poi_ids) or en
            zh = zh or {}
            en = en or {}
            if not zh.get('name') and not en.get('name'):
                remote_missing.append(spell_id)
                continue
            remote_fetched += 1
            current.update({
                'name': en.get('name') or current.get('name') or zh.get('name', ''),
                'name_zh': zh.get('name') or current.get('name_zh') or en.get('name', ''),
                'description': (
                    en.get('description', '')
                    if spell_id in poi_ids
                    else (zh.get('description', '') or current.get('description', ''))
                ),
                'description_zh': zh.get('description', '') or current.get('description_zh', ''),
                'icon_url': (
                    current.get('icon_url')
                    or build_wowhead_icon_url(zh.get('icon_name') or en.get('icon_name'))
                ),
                'icon_name': zh.get('icon_name') or en.get('icon_name') or current.get('icon_name', ''),
                'source': 'wowhead_ptr_tooltip',
                'data_env': 6,
                'difficulty_id': 8,
                'locales': ['enUS', 'zhCN'],
            })
    return snapshots, icons, metadata, {'remote_fetched': remote_fetched, 'remote_missing': remote_missing}


def validate_ptr_payload(payload):
    dungeons = payload.get('dungeons') or []
    if not dungeons:
        raise ValueError('PTR 叠加数据中没有任何第三赛季地下城。')
    keys = [d['key'] for d in dungeons]
    indexes = [d['external_index'] for d in dungeons]
    if len(set(keys)) != len(keys) or len(set(indexes)) != len(indexes):
        raise ValueError('PTR 叠加数据存在重复的地下城标识或索引。')
    for dungeon in dungeons:
        floors = dungeon.get('floors') or []
        floor_keys = {f['key'] for f in floors}
        if not floor_keys or not dungeon.get('enemies') or int(dungeon.get('total_enemy_forces') or 0) <= 0:
            raise ValueError(f"{dungeon['key']} 缺少地图、怪物或总进度。")
        for floor in floors:
            if not str(floor.get('background_url') or '').strip():
                raise ValueError(f"{dungeon['key']}/{floor['key']} 缺少底图地址。")
        for enemy in dungeon['enemies']:
            for spawn in enemy.get('spawns') or []:
                if spawn['floor_key'] not in floor_keys or not (0 <= spawn['x'] <= 100 and 0 <= spawn['y'] <= 100):
                    raise ValueError(f"{dungeon['key']} 存在无效刷新点。")
    return payload_counts(payload)


def sync_ptr_mdt(
    *,
    branch=PTR_DEFAULT_BRANCH,
    commit=None,
    wago_build=None,
    source_dir=None,
    group_key=PTR_DEFAULT_GROUP_KEY,
    version_key=PTR_VERSION_KEY,
    check_only=False,
    force=False,
    fetch_remote_tooltips=True,
    upload_maps=True,
    request_client=None,
):
    """同步 MDT ptr-12.2 第三赛季数据到独立非活动版本，用于前端软合并。"""
    live_version = MythicDungeonDataVersion.objects.filter(is_active=True).order_by('-imported_at', '-id').first()
    existing_ptr = (
        MythicDungeonDataVersion.objects.filter(key=version_key)
        .order_by('-imported_at', '-id')
        .first()
    )
    existing_commit = ((existing_ptr.metadata or {}).get('source_commit') or '') if existing_ptr else ''

    client = UpstreamPtrClient(request_client)
    try:
        if source_dir:
            source_path = Path(source_dir).resolve()
            resolved_commit = str(commit or 'local-ptr-source')
        else:
            if commit and SHA_RE.fullmatch(str(commit)):
                resolved_commit = str(commit)
            else:
                info = client.latest_branch_commit(branch)
                resolved_commit = info['commit']
            if not force and existing_commit and existing_commit == resolved_commit:
                return {
                    'status': 'unchanged',
                    'version_key': version_key,
                    'branch': branch,
                    'commit': resolved_commit,
                    'counts': {},
                }
            if check_only:
                return {
                    'status': 'available',
                    'version_key': version_key,
                    'branch': branch,
                    'commit': resolved_commit,
                    'existing_commit': existing_commit,
                }
            workdir = Path(settings.BASE_DIR) / '.cache' / 'mdt-ptr-sync' / resolved_commit[:12]
            workdir.mkdir(parents=True, exist_ok=True)
            source_path = client.download_branch(resolved_commit, workdir / 'source.zip')

        if source_dir:
            workdir = Path(settings.BASE_DIR) / '.cache' / 'mdt-ptr-sync' / 'local'
            workdir.mkdir(parents=True, exist_ok=True)

        # 计算与正式服活动版本冲突的副本 key（如 magisters-terrace / maisara-caverns），加 ptr- 前缀避免撞键。
        live_keys = (
            set(live_version.dungeons.filter(is_active=True).values_list('key', flat=True))
            if live_version else set()
        )
        raw_preview = build_payload(
            source_path,
            version_key=version_key,
            source_tag=branch,
            source_commit=resolved_commit,
            only_selection_group=group_key,
            locale_zh_fallbacks=PTR_LOCALE_ZH_FALLBACKS,
        )
        canonical_keys = [d['key'] for d in raw_preview['dungeons']]
        dungeon_key_overrides = {
            key: f'ptr-{key}'
            for key in canonical_keys
            if key in live_keys
        }

        poi_ids = {
            int(info['spellId'])
            for d in raw_preview['dungeons']
            for f in d['floors']
            for p in f['pois']
            for info in [p['metadata']['source'].get('info') or {}]
            if info.get('spellId')
        }
        spell_ids = {
            a['spell_id']
            for d in raw_preview['dungeons']
            for e in d['enemies']
            for a in e['abilities']
        } | poi_ids
        snapshots, icons, _meta, spell_stats = collect_ptr_spell_snapshots(
            spell_ids,
            poi_ids,
            live_version=live_version,
            existing_ptr_version=existing_ptr,
            fetch_remote=fetch_remote_tooltips,
        )

        # 拼接地图：5 个仓库自带 PNG 的副本 + 3 个客户端内置 WorldMap 切片的老副本。
        maps_dir = workdir / 'maps'
        composed = compose_maps(source_path, maps_dir, only_dungeon_keys=canonical_keys)
        composed_keys = {item['dungeon_key'] for item in composed}
        missing_map_keys = [key for key in canonical_keys if key not in composed_keys]
        resolved_build = resolve_ptr_wago_build(wago_build)
        if missing_map_keys:
            uimap_targets = {}
            for key in missing_map_keys:
                if key not in WORLDMAP_UIMAP_IDS:
                    raise RuntimeError(f'PTR 副本 {key} 既不在 Midnight/Textures 也没有 WorldMap UiMapID 映射。')
                uimap_targets[key] = WORLDMAP_UIMAP_IDS[key]
            tile_cache_dir = Path(settings.BASE_DIR) / '.cache' / 'mdt-ptr-worldmap-tiles'
            worldmap_tiles = client.fetch_wago_worldmap_tiles(
                uimap_targets,
                build=resolved_build,
                cache_dir=tile_cache_dir,
            )
            for key, tiles_by_coord in worldmap_targets_iter(worldmap_tiles):
                out_path = maps_dir / key / 'floor-1.webp'
                composed.append(compose_worldmap_tiles(key, tiles_by_coord, out_path, floor_index=1))

        floor_background_urls = {}
        if upload_maps:
            from botend.interface.ossupload import ossUploadObject
            for item in composed:
                object_key = f"mythic-planner/auto/maps/{item['sha256']}.webp"
                url = ossUploadObject(str(item['output']), object_key)
                if not url:
                    raise RuntimeError(f"PTR 地图上传失败：{item['dungeon_key']}")
                floor_background_urls[(item['dungeon_key'], f"floor-{item['floor_index']}")] = url
        else:
            for item in composed:
                floor_background_urls[(item['dungeon_key'], f"floor-{item['floor_index']}")] = (
                    f"/static/portal/mythic_planner/ptr-12.2/maps/{item['dungeon_key']}/floor-{item['floor_index']}.webp"
                )

        payload = build_payload(
            source_path,
            version_key=version_key,
            spell_snapshots=snapshots,
            floor_background_urls=floor_background_urls,
            enemy_icon_urls=icons,
            source_tag=branch,
            source_commit=resolved_commit,
            only_selection_group=group_key,
            dungeon_key_overrides=dungeon_key_overrides,
            locale_zh_fallbacks=PTR_LOCALE_ZH_FALLBACKS,
            selection_group_overrides={
                group_key: {
                    'name': 'Midnight Season 3 (PTR)',
                    'name_zh': '至暗之夜 第三赛季 (PTR)',
                    'order': 0,
                },
            },
            data_version_overrides={
                'key': version_key,
                'label': 'MythicDungeonTools PTR 12.2（第三赛季）',
                'game_version': 'Midnight PTR 12.2',
                'season': 'Midnight Season 3 (PTR)',
                'source_name': PTR_SOURCE_NAME,
                'source_reference': f'https://github.com/Nnoggie/MythicDungeonTools/tree/{resolved_commit}',
                'notes': (
                    '独立同步自上游 MythicDungeonTools ptr-12.2 分支的第三赛季叠加数据，'
                    '在接口层软合并至前台赛季下拉框；待正式服 Release 包含第三赛季后自动退役。'
                ),
                'metadata': {
                    'overlay_role': 'ptr',
                    'overlay_enabled': True,
                    'overlay_branch': branch,
                    'overlay_group_key': group_key,
                    'wago_worldmap_build': resolved_build,
                    'remapped_dungeon_keys': dungeon_key_overrides,
                },
            },
        )
        counts = validate_ptr_payload(payload)
        with transaction.atomic():
            import_mythic_dungeon_payload(payload, activate=False, replace=True)
        return {
            'status': 'updated',
            'version_key': version_key,
            'branch': branch,
            'commit': resolved_commit,
            'wago_build': resolved_build,
            'remapped_dungeon_keys': dungeon_key_overrides,
            'maps_composed': len(composed),
            'spell_stats': spell_stats,
            'counts': counts,
        }
    finally:
        client.close()


def worldmap_targets_iter(worldmap_tiles):
    for key in sorted(worldmap_tiles):
        yield key, worldmap_tiles[key]

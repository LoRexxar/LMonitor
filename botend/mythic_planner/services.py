import json
import logging
from dataclasses import dataclass

from django.db.models import Prefetch, Q

from botend.models import (
    MythicDungeon,
    MythicDungeonAbility,
    MythicDungeonDataVersion,
    MythicDungeonEnemy,
    MythicDungeonDefaultRoute,
    MythicDungeonFloor,
    MythicDungeonPoi,
    MythicDungeonRoute,
    MythicDungeonSelectionGroup,
    MythicDungeonSelectionMembership,
    MythicDungeonSpawn,
    MythicDungeonSpell,
    MythicPlannerConfig,
)
from botend.mythic_planner.spell_tooltips import spell_snapshot_provenance
from botend.mythic_planner.mdt_route_codec import (
    MAX_ROUTE_BYTES,
    DungeonRouteContext,
    decode_route_payload,
    encode_route_payload,
)


MAX_PULLS = 100
MAX_ANNOTATIONS = 500
PTR_OVERLAY_SOURCE_NAME = 'MythicDungeonToolsPTR'
MODEL_PREVIEW_BASE_URL = (
    'https://oss.wowdaily.cn/mythic-planner/model-previews'
)
MODEL_PORTRAIT_BASE_URL = (
    'https://oss.wowdaily.cn/mythic-planner/model-portraits'
)
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RouteValidationResult:
    payload: dict
    spawn_uids: set[str]


def display_name(obj):
    return getattr(obj, 'name_zh', '') or getattr(obj, 'name', '') or getattr(obj, 'key', '')


def selection_groups(metadata, *, include_dungeon_indexes=False):
    rows = (metadata or {}).get(
        'dungeon_selection_groups' if include_dungeon_indexes else 'selection_groups',
        [],
    )
    if not isinstance(rows, list):
        return []
    result = []
    for row in rows:
        if not isinstance(row, dict) or not row.get('key'):
            continue
        item = {
            'key': str(row['key']),
            'name': str(row.get('name') or row['key']),
            'name_zh': str(row.get('name_zh') or row.get('name') or row['key']),
            'order': int(row.get('order') or 0),
        }
        if include_dungeon_indexes:
            raw_indexes = row.get('dungeon_indexes', [])
            if not isinstance(raw_indexes, list):
                raw_indexes = []
            item['dungeon_indexes'] = [
                int(value)
                for value in raw_indexes
                if isinstance(value, int)
            ]
        else:
            item['dungeon_order'] = int(row.get('dungeon_order') or 0)
        result.append(item)
    return sorted(result, key=lambda item: (item['order'], item['name_zh']))


def active_data_version():
    return MythicDungeonDataVersion.objects.filter(is_active=True).order_by('-imported_at', '-id').first()


def _catalog_versions():
    rows = list(
        MythicDungeonDataVersion.objects.filter(
            Q(is_active=True) | Q(source_name=PTR_OVERLAY_SOURCE_NAME),
        ).order_by('-is_active', '-imported_at', '-id')
    )
    live = next((row for row in rows if row.is_active), None)
    overlay = next(
        (
            row for row in rows
            if not row.is_active
            and row.source_name == PTR_OVERLAY_SOURCE_NAME
            and (row.metadata or {}).get('overlay_enabled', True)
        ),
        None,
    )
    return live, overlay


def ptr_overlay_data_version(live_version=None):
    live, overlay = _catalog_versions()
    live = live_version if live_version is not None else live
    if not live or not overlay:
        return None
    overlay_group_key = str((overlay.metadata or {}).get('overlay_group_key') or 'midnight-season-3')
    if MythicDungeonSelectionGroup.objects.filter(
        data_version=live,
        key=overlay_group_key,
        is_active=True,
    ).exists():
        return None
    return overlay


def planner_config_dict():
    config = MythicPlannerConfig.objects.filter(key='default').first()
    if not config:
        return {
            'key': 'default',
            'default_dungeon_key': '',
            'default_dungeon_level': 10,
            'min_dungeon_level': 2,
            'max_dungeon_level': 35,
            'group_selection_default': True,
            'live_sync_enabled': True,
            'allow_public_route_share': True,
            'settings': {},
        }
    return {
        'key': config.key,
        'default_dungeon_key': config.default_dungeon_key,
        'default_dungeon_level': config.default_dungeon_level,
        'min_dungeon_level': config.min_dungeon_level,
        'max_dungeon_level': config.max_dungeon_level,
        'group_selection_default': config.group_selection_default,
        'live_sync_enabled': config.live_sync_enabled,
        'allow_public_route_share': config.allow_public_route_share,
        'settings': config.settings or {},
    }


def default_route_compatibility(route, *, route_context=None):
    """按路线实际引用的地下城和刷新点校验推荐路线。"""

    route_data = route.route_data if isinstance(route.route_data, dict) else {}
    try:
        if not route_data:
            raise ValueError('路线内容为空，请管理员重新发布。')
        validated = validate_route_payload(route_data, route.dungeon, route_context=route_context)
        canonical_payload = dict(validated.payload)
        canonical_payload['data_version_key'] = route.dungeon.data_version.key
        route_code = encode_share_code(canonical_payload, route_context=route_context)
    except Exception as exc:  # 单条坏路线不能拖垮整个公开目录。
        expected_error = isinstance(exc, (TypeError, ValueError, OverflowError))
        reason = str(exc).strip() if expected_error else ''
        if expected_error:
            logger.debug(
                '推荐路线已失效: route_id=%s, dungeon=%s, reason=%s',
                route.pk,
                route.dungeon.key,
                reason,
            )
        else:
            logger.exception(
                '推荐路线解析异常: route_id=%s, dungeon=%s',
                route.pk,
                route.dungeon.key,
            )
        return {
            'is_valid': False,
            'validity': 'invalid',
            'invalid_reason': reason or '路线数据无法解析，请管理员重新发布。',
            'route_code': '',
        }
    return {
        'is_valid': True,
        'validity': 'valid',
        'invalid_reason': '',
        'route_code': route.source_code or route_code,
    }


def serialize_default_route(route, *, route_context=None):
    compatibility = default_route_compatibility(route, route_context=route_context)
    return {
        'id': route.id,
        'revision': route.revision,
        'name': route.name,
        'description': route.description,
        'applicable_level': (
            route.applicable_level
            or f'{route.dungeon_level} 层'
        ),
        'dungeon_key': route.dungeon.key,
        'dungeon_name': display_name(route.dungeon),
        'dungeon_level': route.dungeon_level,
        'route_data': route.route_data or {},
        'order': route.order,
        'is_featured': route.is_featured,
        'is_active': route.is_active,
        'updated_at': (
            route.display_updated_on.isoformat()
            if route.display_updated_on
            else None
        ),
        **compatibility,
    }


def serialize_catalog():
    version, overlay = _catalog_versions()
    config = planner_config_dict()
    if not version:
        return {
            'version': None,
            'dungeons': [],
            'default_routes': [],
            'config': config,
        }
    version_ids = [version.pk, overlay.pk] if overlay else [version.pk]
    versions_by_id = {version.pk: version}
    if overlay is not None:
        versions_by_id[overlay.pk] = overlay
    all_dungeons = list(
        MythicDungeon.objects.filter(data_version_id__in=version_ids, is_active=True)
        .prefetch_related(
            Prefetch('floors', queryset=MythicDungeonFloor.objects.filter(is_active=True).only(
                'id', 'dungeon_id', 'key', 'floor_index', 'name', 'name_zh',
            )),
        )
        .order_by('order', 'name_zh', 'name')
    )
    for dungeon in all_dungeons:
        dungeon.data_version = versions_by_id[dungeon.data_version_id]
    all_default_routes = list(
        MythicDungeonDefaultRoute.objects.filter(
            dungeon__data_version_id__in=version_ids,
            dungeon__is_active=True,
            is_active=True,
        )
        .order_by('-is_featured', 'order', 'name', 'id')
    )
    all_groups = list(
        MythicDungeonSelectionGroup.objects.filter(
            data_version_id__in=version_ids,
            is_active=True,
        )
        .prefetch_related(
            Prefetch(
                'memberships',
                queryset=MythicDungeonSelectionMembership.objects.filter(
                    is_active=True,
                    dungeon__is_active=True,
                )
                .select_related('dungeon')
                .order_by('order', 'dungeon__order'),
            ),
        )
        .order_by('order', 'name_zh', 'name')
    )

    live_groups = [group for group in all_groups if group.data_version_id == version.pk]
    live_group_keys = {group.key for group in live_groups}
    overlay_active = None
    if overlay is not None:
        overlay_group_key = str((overlay.metadata or {}).get('overlay_group_key') or 'midnight-season-3')
        if overlay_group_key not in live_group_keys:
            overlay_active = overlay

    live_dungeons = [d for d in all_dungeons if d.data_version_id == version.pk]
    live_dungeon_keys = {d.key for d in live_dungeons}
    overlay_dungeons = (
        [
            d for d in all_dungeons
            if d.data_version_id == overlay_active.pk and d.key not in live_dungeon_keys
        ]
        if overlay_active else []
    )
    dungeons = live_dungeons + overlay_dungeons
    active_dungeon_ids = {d.pk for d in dungeons}
    default_routes = [route for route in all_default_routes if route.dungeon_id in active_dungeon_ids]

    # Reuse the catalog's known-active dungeon/floor objects. Load spawn facts
    # lazily only for dungeons whose recommended routes actually need them.
    dungeons_by_id = {dungeon.pk: dungeon for dungeon in dungeons}
    route_contexts = {}
    for route in default_routes:
        dungeon = dungeons_by_id.get(route.dungeon_id)
        if dungeon is None:
            # A concurrent import can add a route after the dungeon query.
            # Preserve the standalone lookup path instead of failing the catalog.
            continue
        route.dungeon = dungeon
        if route.dungeon_id not in route_contexts:
            route_contexts[route.dungeon_id] = DungeonRouteContext(
                route.dungeon, floors=list(route.dungeon.floors.all()),
            )

    overlay_groups = (
        [
            group for group in all_groups
            if group.data_version_id == overlay_active.pk and group.key not in live_group_keys
        ]
        if overlay_active else []
    )
    groups = sorted(
        live_groups + overlay_groups,
        key=lambda item: (item.order, item.display_name, item.name),
    )
    dungeon_group_map = {}
    if groups:
        catalog_groups = []
        for group in groups:
            memberships = [
                membership for membership in group.memberships.all()
                if membership.dungeon_id in active_dungeon_ids
            ]
            catalog_groups.append({
                'key': group.key,
                'name': group.name or group.key,
                'name_zh': group.display_name,
                'order': group.order,
                'dungeon_indexes': [
                    membership.dungeon.external_index
                    for membership in memberships
                    if membership.dungeon.external_index is not None
                ],
            })
            for membership in memberships:
                dungeon_group_map.setdefault(
                    membership.dungeon_id,
                    [],
                ).append({
                    'key': group.key,
                    'name': group.name or group.key,
                    'name_zh': group.display_name,
                    'order': group.order,
                    'dungeon_order': membership.order,
                })
    else:
        catalog_groups = selection_groups(
            version.metadata,
            include_dungeon_indexes=True,
        )
    payload = {
        'version': {
            'key': version.key,
            'label': version.label,
            'game_version': version.game_version,
            'season': version.season,
            'schema_version': version.schema_version,
            'source_name': version.source_name,
            'source_tag': (version.metadata or {}).get('source_tag', ''),
            'imported_at': version.imported_at.isoformat() if version.imported_at else None,
        },
        'selection_groups': catalog_groups,
        'dungeons': [
            {
                'id': dungeon.id,
                'key': dungeon.key,
                'name': dungeon.name,
                'name_zh': dungeon.name_zh,
                'display_name': display_name(dungeon),
                'short_name': dungeon.short_name,
                'map_id': dungeon.map_id,
                'total_enemy_forces': dungeon.total_enemy_forces,
                **(
                    {'data_version_key': overlay_active.key, 'is_ptr': True}
                    if overlay_active and dungeon.data_version_id == overlay_active.pk
                    else {}
                ),
                'selection_groups': (
                    sorted(
                        dungeon_group_map.get(dungeon.id, []),
                        key=lambda item: (
                            item['order'],
                            item['dungeon_order'],
                            item['name_zh'],
                        ),
                    )
                    if groups
                    else selection_groups(dungeon.metadata)
                ),
                'floors': [
                    {
                        'id': floor.id,
                        'key': floor.key,
                        'floor_index': floor.floor_index,
                        'name': floor.name,
                        'name_zh': floor.name_zh,
                        'display_name': display_name(floor),
                    }
                    for floor in dungeon.floors.all()
                ],
            }
            for dungeon in dungeons
        ],
        'default_routes': [
            serialize_default_route(route, route_context=route_contexts.get(route.dungeon_id))
            for route in default_routes
        ],
        'config': config,
    }
    if overlay_active:
        payload['ptr_overlay'] = {
            'key': overlay_active.key,
            'label': overlay_active.label,
            'game_version': overlay_active.game_version,
            'season': overlay_active.season,
            'source_branch': (overlay_active.metadata or {}).get('overlay_branch', ''),
            'source_commit': (overlay_active.metadata or {}).get('source_commit', ''),
            'imported_at': overlay_active.imported_at.isoformat() if overlay_active.imported_at else None,
        }
    return payload


def get_active_dungeon(dungeon_key):
    version, overlay = _catalog_versions()
    if not version:
        return None
    version_ids = [version.pk, overlay.pk] if overlay else [version.pk]
    floors = MythicDungeonFloor.objects.filter(is_active=True).prefetch_related(
        Prefetch('pois', queryset=MythicDungeonPoi.objects.filter(is_active=True)),
    )
    # serialize_ability consumes these snapshot fields (including provenance
    # from metadata); fetch each referenced snapshot once, not once per enemy.
    abilities = MythicDungeonAbility.objects.filter(is_active=True).prefetch_related(
        Prefetch('spell_record', queryset=MythicDungeonSpell.objects.only(
            'id', 'name', 'name_zh', 'description', 'description_zh',
            'aura_description', 'aura_description_zh', 'icon_url',
            'source_branch', 'source_locale', 'snapshot_build',
            'icon_file_data_id', 'metadata',
        )),
    )
    spawns = MythicDungeonSpawn.objects.filter(
        is_active=True,
        floor__is_active=True,
    ).select_related('floor').defer(
        # Spawn serialization uses only floor.key; keep its FK relation intact
        # for other callers without retransmitting the floor's map metadata.
        'floor__dungeon_id', 'floor__floor_index', 'floor__name', 'floor__name_zh',
        'floor__background_url', 'floor__background_color', 'floor__map_width',
        'floor__map_height', 'floor__order', 'floor__is_active', 'floor__metadata',
        'floor__created_at', 'floor__updated_at',
    )
    enemies = MythicDungeonEnemy.objects.filter(is_active=True).prefetch_related(
        Prefetch('abilities', queryset=abilities),
        Prefetch('spawns', queryset=spawns),
    )
    dungeon = (
        MythicDungeon.objects.filter(data_version_id__in=version_ids, key=dungeon_key, is_active=True)
        .select_related('data_version')
        .prefetch_related(
            Prefetch('floors', queryset=floors),
            Prefetch('enemies', queryset=enemies),
        )
        .order_by('-data_version__is_active', '-data_version__imported_at', '-data_version_id')
        .first()
    )
    if dungeon and overlay and dungeon.data_version_id == overlay.pk:
        overlay_group_key = str((overlay.metadata or {}).get('overlay_group_key') or 'midnight-season-3')
        if MythicDungeonSelectionGroup.objects.filter(
            data_version=version,
            key=overlay_group_key,
            is_active=True,
        ).exists():
            return None
    return dungeon


def _serialize_poi(poi):
    metadata = poi.metadata or {}
    source = metadata.get('source') if isinstance(metadata, dict) else {}
    source = source if isinstance(source, dict) else {}
    info = source.get('info') if isinstance(source.get('info'), dict) else {}
    tooltip = metadata.get('tooltip') if isinstance(metadata, dict) else {}
    tooltip = tooltip if isinstance(tooltip, dict) else {}

    def optional_number(value, cast):
        try:
            return cast(value) if value not in (None, '') else None
        except (TypeError, ValueError):
            return None

    return {
        'id': poi.id,
        'key': poi.key,
        'type': poi.poi_type,
        'x': poi.x,
        'y': poi.y,
        'label': poi.label,
        'icon_url': poi.icon_url,
        'target_floor_key': poi.target_floor_key,
        'texture_id': optional_number(info.get('texture'), int),
        'spell_id': optional_number(info.get('spellId'), int),
        'description': str(
            tooltip.get('description_zh')
            or tooltip.get('description')
            or ''
        ),
        'description_zh': str(tooltip.get('description_zh') or ''),
        'description_en': str(tooltip.get('description') or ''),
        'atlas': str(info.get('atlas') or ''),
        'size': optional_number(info.get('size') or source.get('sizeMult'), float),
        'font_size': optional_number(info.get('fontSize'), float),
        'assignment_index': optional_number(source.get('index'), int),
        'metadata': metadata,
    }


def _enemy_model_preview_url(enemy):
    """模型图使用稳定 OSS 键，避免依赖数据库是否重新导入过图片字段。"""

    metadata = enemy.metadata if isinstance(enemy.metadata, dict) else {}
    try:
        display_id = int(metadata.get('display_id') or 0)
    except (TypeError, ValueError):
        return ''
    if display_id <= 0:
        return ''
    icon_url = str(enemy.icon_url or '').strip()
    if '/mythic-planner/model-previews/' in icon_url:
        return icon_url
    return f'{MODEL_PREVIEW_BASE_URL}/{display_id}.webp'


def _enemy_model_portrait_url(enemy):
    """小图标使用独立轻量头像，避免下载完整模型图。"""

    metadata = enemy.metadata if isinstance(enemy.metadata, dict) else {}
    try:
        display_id = int(metadata.get('display_id') or 0)
    except (TypeError, ValueError):
        return ''
    if display_id <= 0:
        return ''
    return f'{MODEL_PORTRAIT_BASE_URL}/{display_id}.webp'


def serialize_dungeon(dungeon):
    floors = list(dungeon.floors.all())
    enemies = list(dungeon.enemies.all())
    return {
        'id': dungeon.id,
        'key': dungeon.key,
        'name': dungeon.name,
        'name_zh': dungeon.name_zh,
        'display_name': display_name(dungeon),
        'short_name': dungeon.short_name,
        'map_id': dungeon.map_id,
        'total_enemy_forces': dungeon.total_enemy_forces,
        'metadata': dungeon.metadata or {},
        'data_version': {
            'key': dungeon.data_version.key,
            'label': dungeon.data_version.label,
            'game_version': dungeon.data_version.game_version,
            'season': dungeon.data_version.season,
        },
        'floors': [
            {
                'id': floor.id,
                'key': floor.key,
                'floor_index': floor.floor_index,
                'name': floor.name,
                'name_zh': floor.name_zh,
                'display_name': display_name(floor),
                'background_url': floor.background_url,
                'background_color': floor.background_color,
                'map_width': floor.map_width,
                'map_height': floor.map_height,
                'metadata': floor.metadata or {},
                'pois': [_serialize_poi(poi) for poi in floor.pois.all()],
            }
            for floor in floors
        ],
        'enemies': [
            {
                'id': enemy.id,
                'key': enemy.key,
                'npc_id': enemy.npc_id,
                'name': enemy.name,
                'name_zh': enemy.name_zh,
                'display_name': display_name(enemy),
                'enemy_forces': enemy.enemy_forces,
                'base_health': enemy.base_health,
                'level': enemy.level,
                'creature_type': enemy.creature_type,
                'icon_url': enemy.icon_url,
                'model_preview_url': _enemy_model_preview_url(enemy),
                'model_portrait_url': _enemy_model_portrait_url(enemy),
                'marker_color': enemy.marker_color,
                'is_boss': enemy.is_boss,
                'traits': enemy.traits or {},
                'metadata': enemy.metadata or {},
                'abilities': [
                    serialize_ability(ability)
                    for ability in enemy.abilities.all()
                ],
                'spawns': [
                    {
                        'id': spawn.id,
                        'uid': f'{enemy.key}:{spawn.key}',
                        'key': spawn.key,
                        'floor_id': spawn.floor_id,
                        'floor_key': spawn.floor.key,
                        'x': spawn.x,
                        'y': spawn.y,
                        'group_key': spawn.group_key,
                        'scale': spawn.scale,
                        'patrol': spawn.patrol or [],
                        'metadata': spawn.metadata or {},
                    }
                    for spawn in enemy.spawns.all()
                ],
            }
            for enemy in enemies
        ],
        'config': planner_config_dict(),
    }


def _is_spell_placeholder(value, spell_id):
    text = str(value or '').strip()
    return not text or text in {f'Spell #{spell_id}', f'技能 #{spell_id}'}


def serialize_ability(ability):
    spell = ability.spell_record
    metadata = dict(ability.metadata or {})
    override_fields = set(metadata.get('manual_override_fields') or [])

    def overridden(field):
        return field in override_fields and bool(str(getattr(ability, field) or '').strip())

    name = (
        ability.name if overridden('name') else (spell.name if spell else '')
    )
    name_zh = (
        ability.name_zh if overridden('name_zh') else (spell.name_zh if spell else '')
    )
    name = (
        name
        or (
            ability.name
            if not _is_spell_placeholder(ability.name, ability.spell_id)
            else ''
        )
        or f'Spell #{ability.spell_id}'
    )
    name_zh = (
        name_zh
        or (
            ability.name_zh
            if not _is_spell_placeholder(ability.name_zh, ability.spell_id)
            else ''
        )
        or f'技能 #{ability.spell_id}'
    )
    description = (
        (ability.description if overridden('description') else '')
        or (spell.description if spell else '')
        or (spell.aura_description if spell else '')
        or ability.description
    )
    description_zh = (
        (ability.description_zh if overridden('description_zh') else '')
        or (spell.description_zh if spell else '')
        or (spell.aura_description_zh if spell else '')
        or ability.description_zh
    )
    if spell:
        metadata['spell_snapshot'] = {
            'id': spell.id,
            'source_branch': spell.source_branch,
            'source_locale': spell.source_locale,
            'snapshot_build': spell.snapshot_build,
            'icon_file_data_id': spell.icon_file_data_id,
            **spell_snapshot_provenance(spell.metadata),
        }
    return {
        'id': ability.id,
        'spell_id': ability.spell_id,
        'spell_record_id': ability.spell_record_id,
        'name': name,
        'name_zh': name_zh,
        'display_name': name_zh or name,
        'description': description,
        'description_zh': description_zh,
        'icon_url': (
            ability.icon_url
            if overridden('icon_url')
            else ((spell.icon_url if spell else '') or ability.icon_url)
        ),
        'interruptible': ability.interruptible,
        'dispel_type': ability.dispel_type,
        'danger_level': ability.danger_level,
        'metadata': metadata,
    }


def _route_json(payload):
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def encode_share_code(payload, *, route_context=None):
    return encode_route_payload(payload, route_context=route_context)


def decode_share_code(code, *, preferred_dungeon_key=''):
    return decode_route_payload(code, preferred_dungeon_key=preferred_dungeon_key)


def validate_route_payload(payload, dungeon, *, check_spawns=True, route_context=None):
    if route_context is not None:
        route_context.check_dungeon(dungeon)
    if not isinstance(payload, dict):
        raise ValueError('路线内容必须是 JSON 对象。')
    raw_size = len(_route_json(payload).encode('utf-8'))
    if raw_size > MAX_ROUTE_BYTES:
        raise ValueError('路线数据超过 2 MB。')
    version = payload.get('version', 1)
    if version != 1:
        raise ValueError('仅支持版本 1 的路线数据。')
    dungeon_key = str(payload.get('dungeon_key') or '')
    if dungeon_key and dungeon_key != dungeon.key:
        raise ValueError('路线所属地下城与当前地下城不一致。')
    pulls = payload.get('pulls', [])
    annotations = payload.get('annotations', [])
    if not isinstance(pulls, list) or len(pulls) > MAX_PULLS:
        raise ValueError('拉怪组必须是列表且不能超过 100 组。')
    if not isinstance(annotations, list) or len(annotations) > MAX_ANNOTATIONS:
        raise ValueError('地图标注必须是列表且不能超过 500 个。')

    spawn_uids = set()
    for index, pull in enumerate(pulls, start=1):
        if not isinstance(pull, dict):
            raise ValueError(f'第 {index} 个拉怪组格式不正确。')
        pull_spawns = pull.get('spawn_uids', [])
        if not isinstance(pull_spawns, list) or len(pull_spawns) > 1000:
            raise ValueError(f'第 {index} 个拉怪组的怪物列表不正确。')
        for uid in pull_spawns:
            uid = str(uid)
            if uid in spawn_uids:
                raise ValueError(f'怪物刷新点 {uid} 被重复加入多个拉怪组。')
            spawn_uids.add(uid)

    if check_spawns and spawn_uids:
        valid_uids = route_context.valid_uids if route_context is not None else {
            f'{enemy_key}:{spawn_key}'
            for enemy_key, spawn_key in MythicDungeonSpawn.objects.filter(
                enemy__dungeon=dungeon,
                enemy__is_active=True,
                floor__is_active=True,
                is_active=True,
            ).values_list('enemy__key', 'key')
        }
        unknown = sorted(spawn_uids - valid_uids)
        if unknown:
            preview = '、'.join(unknown[:5])
            raise ValueError(f'路线包含不存在的怪物刷新点：{preview}')

    normalized = dict(payload)
    normalized['version'] = 1
    normalized['dungeon_key'] = dungeon.key
    normalized.setdefault('data_version_key', dungeon.data_version.key)
    normalized.setdefault('pulls', pulls)
    normalized.setdefault('annotations', annotations)
    return RouteValidationResult(payload=normalized, spawn_uids=spawn_uids)


def serialize_route(route):
    return {
        'id': route.id,
        'share_id': str(route.share_id),
        'name': route.name,
        'dungeon_key': route.dungeon.key,
        'dungeon_name': display_name(route.dungeon),
        'dungeon_level': route.dungeon_level,
        'route_data': route.route_data or {},
        'share_code': encode_share_code(route.route_data or {}),
        'revision': route.revision,
        'is_public': route.is_public,
        'created_at': route.created_at.isoformat() if route.created_at else None,
        'updated_at': route.updated_at.isoformat() if route.updated_at else None,
    }


def owned_route_queryset(user):
    if not getattr(user, 'is_authenticated', False):
        return MythicDungeonRoute.objects.none()
    return MythicDungeonRoute.objects.filter(
        owner_user_id=user.id,
        is_active=True,
    ).select_related('dungeon', 'dungeon__data_version')

"""Release-scoped references to immutable central PTR difficulty variants.

Only the offline projection worker queries SQL. The index contains a digest of
central records per selector, never a second source of display properties.
"""
from functools import lru_cache
import hashlib
import json
from pathlib import Path

from django.db.models import F, Q

from botend.models import WowItemVariantSnapshot
from botend.services.gear_builder_branch import PTR_BATCH_PREFIX, PTR_MAJOR_VERSION, PTR_SEASON, major_version
from botend.services.journal_ptr_season import KEYSTONE_IDS, TARGETS, preview_id
from botend.services.wow_item_display import STAT_LABELS

BUILD = '12.2.0.71269'
RELEASE = 12
OVERLAY = '5d3185fc5dd967716df9403965165743c8800007a6c56fd16fa8bd9750d3b5cc'
BATCH = PTR_BATCH_PREFIX + BUILD + ':' + OVERLAY[:12]
INDEX = Path(__file__).resolve().parents[1] / 'data' / 'ptr_drop_index_71269.json'
FIELDS = ('variant_key', 'variant_type', 'data_branch', 'game_build', 'item_level', 'upgrade_track',
          'track_rank', 'track_max_rank', 'bonus_ids', 'stats_json', 'effects_json', 'metadata',
          'socket_types', 'socket_count')
NATIVE_INSTANCES = {preview_id(native): native for native in TARGETS}
# 手册与难度掉落独立发布。仅对已核对旧掉落全部归属的团本允许沿用原分片。
RAID_CATALOGS = {
    '12.2.0.71601': 'bcd385c30cef212d0bdf0e9a63ef6849daeaf2d037c67155e0abf92e2fd61200',
}


def reviewed_raid(overlay, instance):
    build = overlay.get('source_build')
    return (instance in (1327, 1328) and overlay.get('source_journal_id') == instance
            and build in RAID_CATALOGS and overlay.get('artifact_sha256') == RAID_CATALOGS[build]
            and type(overlay.get('base_release_id')) is int and overlay['base_release_id'] == RELEASE
            and bool(overlay.get('localization_sha256')))


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def variant_fields(v):
    return {key: v.effects_data if key == 'effects_json' else getattr(v, key) for key in FIELDS}


def prefix(instance, difficulty):
    return f'ptr2-drop:{RELEASE}:{instance}:{difficulty}:'


@lru_cache(maxsize=1)
def shard_index():
    return json.loads(INDEX.read_bytes())


def _reviewed_source(release_id, difficulty, source):
    base = source.get('base_release_id')
    return ((release_id == RELEASE or (type(base) is int and base == RELEASE))
            and source.get('key') == source.get('data_branch') == 'ptr'
            and (source.get('build') == BUILD or (
                source.get('build') in RAID_CATALOGS and source.get('drop_catalog') == OVERLAY))
            and difficulty != 8)


def _reviewed_overlay(release, overlay, native):
    if reviewed_raid(overlay, native):
        return True
    source_id = overlay.get('source_journal_id')
    if type(source_id) is not int or (overlay.get('source_build'), overlay.get('artifact_sha256'), source_id) != (BUILD, OVERLAY, native):
        return False
    base = overlay.get('base_release_id')
    return (getattr(release, 'pk', None) == RELEASE
            or (type(base) is int and base == RELEASE and bool(overlay.get('localization_sha256'))))


def selector(release_id, instance, difficulty, source):
    if _reviewed_source(release_id, difficulty, source):
        return shard_index().get(f'{instance}:{difficulty}', '')
    return ''


# Reviewed selectors only. Attribute values and their provenance stay in SQL.
RESIDUAL_LABELS = {
    'legacy_normal': '随等级缩放；手册预览装等未确认',
    'uldaman_picker': '普通难度预览装等未确认',
    'timewalking': '时空漫游装等未确认',
    'late_lfr': '随机团队装等未确认',
    'late_mythic': '史诗难度初始掉落装等未确认',
}


@lru_cache(maxsize=1)
def _residual_index():
    raw = json.loads(INDEX.with_name('ptr_residual_index_71269.json').read_bytes())
    return {pair: (digest(shard), shard['native_instance_id'],
                   {tuple(key): category for category, keys in shard['selectors'].items() for key in keys})
            for pair, shard in raw.items()}


def residual_seal(release_id, instance, difficulty, source):
    if _reviewed_source(release_id, difficulty, source):
        shard = _residual_index().get(f'{instance}:{difficulty}')
        if shard:
            return shard[0]
    return ''


# 71601 的奖励组 630 和 627。逐件核对了两个分片各 26 件物品的 6 个可用档位。
# 首领奖励的初始档位另由服务端决定，不能把轨道首档写成初始掉落。
_WORLDCORE_TRACKS = {
    16: ('5971b324a126ce541da49aa0dd21b8a6f3624bb15c44aa2000a75e7d7b393b78',
         'late_mythic', '神话', (363, 367, 370, 373, 376, 380)),
    17: ('2c259020d0f6fdacad9b1c454f55f58e05db202094b83f78a2492cc2e6bc5ab0',
         'late_lfr', '老兵', (324, 328, 331, 334, 337, 341)),
}


def upgrade_reference(instance, source, row):
    """只在手册展示层补充已查证的升级档位，保持掉落快照和初始装等不变。"""
    details = row['details']
    difficulty = details.get('difficulty_id')
    if (instance != 1327 or difficulty not in _WORLDCORE_TRACKS
            or source.get('build') != '12.2.0.71601' or details.get('status') != 'unconfirmed'
            or details.get('item_level') is not None):
        return None
    seal, category, track, levels = _WORLDCORE_TRACKS[difficulty]
    if residual_seal(None, instance, difficulty, source) != seal:
        return None
    selectors = _residual_index()[f'{instance}:{difficulty}'][2]
    owners = {boss for (boss, _, item), kind in selectors.items() if kind == category and item == row['item_id']}
    if owners and owners == {s['id'] for s in row['sources']}:
        return {'track': track, 'levels': list(levels)}
    return None


def residual_selectors(release, instance, difficulty, source, *, bosses=None):
    if not residual_seal(getattr(release, 'pk', None), instance, difficulty, source):
        return {}
    _, native, selectors = _residual_index()[f'{instance}:{difficulty}']
    overlay = release.manifest.get('ptr_overlays', {}).get(str(instance), {})
    if not _reviewed_overlay(release, overlay, native):
        raise ValueError(f'PTR residual selector mismatch: overlay {instance}/{difficulty}')
    if bosses is not None:
        actual = {(boss.journal_id, drop['id'], drop['item_id']) for boss in bosses
                  for drop in boss.payload['loot'] if difficulty in drop['difficulty_ids']}
        # A reviewed uncertain item must retain its complete set of owners. An
        # exclusion, by contrast, removes only that tuple, not other owners.
        uncertain = {item for (_, _, item), category in selectors.items() if category != 'event_ineligible'}
        if selectors.keys() - actual or any(item in uncertain for _, _, item in actual - selectors.keys()):
            raise ValueError(f'PTR residual selector mismatch: loot {instance}/{difficulty}')
    return selectors


def residual_category(selectors, item_id, owners):
    # An item-level presentation can describe only a uniform owner/drop set.
    categories = {selectors.get((boss, drop, item_id)) for boss, drop in owners}
    return categories.pop() if len(categories) == 1 else None


def render(fields):
    meta = fields['metadata']; drop = meta['difficulty_drop']
    stats = [f'+{v:,} {STAT_LABELS[k]}' for k, v in fields['stats_json'].items()]
    primary = meta['primary_stat_values']
    if primary:
        stats.append(' 或 '.join(f'+{primary[k]:,} {STAT_LABELS[k]}' for k in ('strength', 'agility', 'intellect') if k in primary))
    stats.extend('棱彩插槽' for socket in fields['socket_types'] if socket == 'prismatic')
    effects = fields['effects_json']
    texts = [e.get('description_zh') or e['description'] for e in effects]
    origins = [e.get('ptr_text_sources', {}).get('description_zh', 'enUS') for e in effects]
    level = fields['item_level']; bonuses = fields['bonus_ids']; ident = drop['item_id']
    scope = drop['reward_scope']; cap = scope == 'initial:max-level-90'
    return dict(status='complete', complete=True, variant_scope='difficulty-drop', reward_scope=scope,
                difficulty_id=drop['difficulty_id'], item_context=drop['item_context'], quality=drop['quality'],
                item_level=level, bonus_ids=bonuses, upgrade_track=fields['upgrade_track'],
                track_rank=fields['track_rank'], track_max_rank=fields['track_max_rank'],
                stats=stats, effects=texts, effect_text_sources=origins,
                url=f'https://www.wowhead.com/ptr-2/item={ident}?bonus=' + ':'.join(map(str, bonuses)),
                lines=[f'装等 {level}' + ('（90级）' if cap else ''), *stats, *texts],
                note=('90级角色的初始掉落；非升级途中装等。' if cap else '此难度的初始掉落。') +
                     (' 特效含非官方译文。' if 'machine' in origins else '') +
                     (' 未核实中文的特效保留原文。' if 'enUS' in origins else ''))


def keystone_source(instance, difficulty, source):
    return (NATIVE_INSTANCES.get(instance) in KEYSTONE_IDS and difficulty in (8, 23)
            and source.get('key') == source.get('data_branch') == 'ptr'
            and major_version(source.get('build')) == PTR_MAJOR_VERSION)


def season_variants(ids):
    # 早期难度掉落未填 game_build，由所属赛季的当前批次提供版本身份。
    return WowItemVariantSnapshot.objects.filter(
        Q(game_build__startswith=PTR_MAJOR_VERSION + '.') | Q(game_build='', metadata__has_key='difficulty_drop'),
        season__season_key=PTR_SEASON, season__game_build__startswith=PTR_MAJOR_VERSION + '.',
        season__gear_sync_status='ready', batch_key=F('season__gear_batch_key'),
        data_branch='ptr', item__item_id__in=ids, item_level__gt=0, variant_type='drop_equipment',
    ).exclude(batch_key='').select_related('item').order_by('-updated_at', '-pk')


def mythic_rows(instance, owners):
    result = {}
    for variant in season_variants(owners).filter(metadata__difficulty_drop__difficulty_id=23):
        ident = variant.item.item_id
        drop = variant.metadata['difficulty_drop']
        if (ident in result or drop.get('item_id') != ident
                or drop.get('native_instance_id') != NATIVE_INSTANCES[instance]
                or (drop.get('encounter_id'), drop.get('drop_id')) not in owners[ident]):
            continue
        details = render(variant_fields(variant))
        if details['stats'] or any(details['effects']):
            details.update(status='reference', variant_scope='ptr-mythic-base',
                           note='史诗地下城基础掉落，非钥石结算奖励。' + details['note'].partition('。')[2])
            result[ident] = details
    return result


def exact_rows(release, instance, difficulty, context, owners, source):
    seal = selector(getattr(release, 'pk', None), instance, difficulty, source)
    overlay = release.manifest.get('ptr_overlays', {}).get(str(instance), {})
    if not seal:
        return {}
    if instance not in NATIVE_INSTANCES or not _reviewed_overlay(release, overlay, NATIVE_INSTANCES[instance]):
        raise ValueError('PTR difficulty overlay selector mismatch')
    variants = WowItemVariantSnapshot.objects.filter(
        season__season_key=PTR_SEASON, season__is_active=False, season__game_build=source['build'],
        season__gear_batch_key=BATCH, season__gear_sync_report__preview_digest=OVERLAY, season__gear_sync_status='ready',
        batch_key=BATCH, data_branch='ptr', game_build='', variant_type='drop_equipment',
        variant_key__startswith=prefix(instance, difficulty)).select_related('item').order_by('item__item_id')
    facts = [[v.item.item_id, variant_fields(v)] for v in variants]
    from botend.services.ptr_item_effect_refresh import original_drop
    if digest([[ident, original_drop(ident, fields)] for ident, fields in facts]) != seal:
        raise ValueError('PTR difficulty variant set missing or changed')
    result = {}
    for ident, fields in facts:
        drop = fields['metadata']['difficulty_drop']
        if (type(context) is not int or drop['item_context'] != context
                or drop['native_instance_id'] != overlay.get('source_journal_id')
                or owners.get(ident) != {(drop['encounter_id'], drop['drop_id'])}):
            raise ValueError(f'PTR difficulty drop selector mismatch: {instance}/{difficulty}/{ident}')
        result[ident] = render(fields)
    return result

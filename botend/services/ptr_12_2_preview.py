"""以 Wago 构建和 PTR-2 实测提示发布独立的 12.2 预览。"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re

import requests
from django.db import transaction
from django.utils import timezone

from botend.journal_models import JournalEncounter, JournalInstance, JournalRelease, JournalState
from botend.models import SeasonMeta, WowItemSnapshot, WowItemVariantSnapshot
from botend.services.gear_builder_branch import PTR_BATCH_PREFIX, PTR_SEASON, active_ptr_build
from botend.services.download_checkpoint import atomic_bytes, encoded
from botend.services.gear_builder_catalog_source import INVENTORY_SLOTS, _tooltip_details
from botend.services.journal_service import SPELL_RELATION_TABLES, compile_journal, load_referenced_spells
from botend.services.journal_source import WagoJournalSource, http_session
from botend.services.journal_text import index, integer
from botend.services.journal_ptr_season import PTR_TIER, TARGETS, KEYSTONE_IDS, preview_id, published_row
from botend.services.ptr_journal_gear_overlay import (
    _active_release_rows, _catalog_references, _merge_catalog_preserving_base, _release_totals, _sync_in_progress,
)
from botend.services.site_image_assets import published_image_url, source_url

STRUCTURE_TABLES = (
    'JournalTier', 'Difficulty', 'SpellDuration', 'SpellRadius', 'SpellRange',
)


def _source_build(build):
    if not build or build != active_ptr_build():
        raise ValueError('指定构建必须是已发布并激活的 12.2 PTR')
    with http_session() as session:
        response = session.get('https://wago.tools/api/builds/wowxptr/latest', timeout=(10, 30))
        response.raise_for_status()
        fact = response.json()
    if fact.get('product') != 'wowxptr' or fact.get('version') != build:
        raise ValueError('Wago 当前 wowxptr 与已激活构建不一致')


def collect_journal(source, wanted):
    tables = source.load(STRUCTURE_TABLES)
    tables['JournalInstance'] = source.select('JournalInstance', wanted)
    for row in tables['JournalInstance']:
        if integer(row['MapID']) != TARGETS[integer(row['ID'])][0]:
            raise ValueError('PTR 副本地图身份变化，需复核')
    if {integer(row['ID']) for row in tables['JournalInstance']} != set(wanted):
        raise ValueError('Wago 缺少已核对的 PTR 副本')
    maps = {TARGETS[iid][0] for iid in wanted}
    tables['Map'] = source.select('Map', maps)
    tables['MapDifficulty'] = source.select('MapDifficulty', maps, field='MapID')
    tables['JournalTierXInstance'] = source.select('JournalTierXInstance', wanted, field='JournalInstanceID')
    tables['JournalEncounter'] = source.select('JournalEncounter', wanted, field='JournalInstanceID')
    bosses = {integer(row['ID']) for row in tables['JournalEncounter']}
    dungeon_bosses = {integer(row.get('DungeonEncounterID')) for row in tables['JournalEncounter']} - {0}
    tables['DungeonEncounter'] = source.select('DungeonEncounter', dungeon_bosses)
    for name in ('JournalEncounterSection', 'JournalEncounterItem', 'JournalEncounterCreature', 'JournalEncounterXDifficulty'):
        tables[name] = source.select(name, bosses, field='JournalEncounterID')
    for name, rows, field in (
        ('JournalSectionXDifficulty', tables['JournalEncounterSection'], 'JournalEncounterSectionID'),
        ('JournalItemXDifficulty', tables['JournalEncounterItem'], 'JournalEncounterItemID'),
    ):
        tables[name] = source.select(name, {integer(row['ID']) for row in rows}, field=field)
    item_ids = {integer(row['ItemID']) for row in tables['JournalEncounterItem'] if not integer(row['Flags']) & 1}
    tables['Item'] = source.select_tail('Item', item_ids, locale='enUS', required_fields=('ClassID', 'SubclassID'))
    fields = ('Display_lang', 'ItemLevel', 'InventoryType')
    tables['ItemSparse'] = source.select_tail('ItemSparse', item_ids, locale='zhCN', required_fields=fields)
    english = index(source.select_tail('ItemSparse', item_ids, locale='enUS', required_fields=fields))
    if {integer(row['ID']) for row in tables['Item']} != item_ids or set(english) != item_ids:
        raise ValueError('PTR 物品身份未完整匹配手册掉落')
    tables['Spell'], spell_ids = load_referenced_spells(source, tables['JournalEncounterSection'],
        select_spell=lambda ids: source.select_tail('Spell', ids, locale='zhCN', required_fields=('Name_lang',)))
    tables['SpellName'] = [{'ID': row['ID'], 'Name_lang': row['Name_lang']} for row in tables['Spell']]
    for table in SPELL_RELATION_TABLES:
        tables[table] = source.select_tail(table, spell_ids, field='SpellID', locale='enUS')
    rows, catalog, report = compile_journal(tables, keystone_ids=KEYSTONE_IDS, item_fallback={
        ident: {'name': row.get('Display_lang'), 'source': 'wago-enUS'}
        for ident, row in english.items()
    })
    if {row['id'] for row in rows} != set(wanted) or report['missing_item_ids']:
        raise ValueError('PTR 手册缺少副本归属或掉落名称，拒绝发布')
    for row in rows:
        if row['kind'] != TARGETS[row['id']][1] or not row['encounters']:
            raise ValueError('PTR 副本类型或可用首领缺失')
        row['tier_ids'].append(PTR_TIER['id'])
        for boss in row['encounters']:
            for drop in boss['loot']:
                drop['url'] = f"https://www.wowhead.com/ptr-2/item={drop['item_id']}"
    catalog['tiers'].append(PTR_TIER)
    return rows, catalog, report, tables, english


def _item_sources(rows):
    sources = {}
    for instance in rows:
        for boss in instance['encounters']:
            for drop in boss['loot']:
                sources.setdefault(drop['item_id'], []).append({
                    'type': instance['kind'], 'instance_id': instance['id'], 'instance': instance['name'],
                    'type_zh': '地下城' if instance['kind'] == 'dungeon' else '团队副本',
                    'encounter_id': boss['id'], 'encounter': boss['name'], 'encounter_order': boss['order'],
                })
    return sources


def _tooltip(item_id, english, cache_dir=None):
    url = f'https://nether.wowhead.com/ptr-2/tooltip/item/{item_id}?locale=enus'
    path = Path(cache_dir) / f'{item_id}.json' if cache_dir else None
    cached = path is not None and path.is_file()
    if cached:
        raw = path.read_bytes()
    else:
        with http_session() as session:
            session.trust_env = True
            response = session.get(url, timeout=(10, 25), allow_redirects=False)
        if response.status_code in (404, 410):
            raise ValueError(f'PTR-2 提示未收录（HTTP {response.status_code}）')
        if response.status_code != 200:
            raise requests.HTTPError(f'PTR-2 提示 HTTP {response.status_code}', response=response)
        raw = response.content
    payload = json.loads(raw)
    detail = _tooltip_details(payload)
    if detail['name'].casefold().replace('’', "'") != english.casefold().replace('’', "'"):
        raise ValueError('PTR-2 名称与构建内 Wago 英文名不符')
    tooltip = payload['tooltip']
    from botend.services.ptr_item_effect_refresh import ANCHOR, BLOCK
    blocks = BLOCK.findall(tooltip)
    if blocks:
        if len(blocks) != len(detail['effects']):
            raise ValueError('提示特效锚点数量不一致')
        for block, effect in zip(blocks, detail['effects']):
            ids = ANCHOR.findall(block)
            if ids:
                effect['spell_id'] = int(ids[0])
    cosmetic = re.search(r'class="whtt-transmogrified-to">\s*Cosmetic\s*<', tooltip, re.I)
    if not cosmetic and (not detail['item_level'] or not (detail['stats'] or detail['primary_options'] or detail['effects'])):
        raise ValueError('PTR-2 缺少可验证装等和属性或效果')
    track = re.search(r'Upgrade Level:\s*(\w+)\s*<!--uindex-->(\d+)/(\d+)', tooltip)
    if track:
        detail.update(upgrade_track=track[1].lower(), track_rank=int(track[2]), track_max_rank=int(track[3]))
    if 'Unique-Equipped<!--ue--><!--ue-->' in tooltip:
        detail['max_equipped'] = 1
    if not cosmetic:
        from botend.services.wow_item_difficulty_import import _lossless_attributes
        detail['stats'], detail['primary_options'] = _lossless_attributes(payload, detail)
    if path is not None and not cached:
        atomic_bytes(path, raw)
    if cosmetic:
        return None, None
    return detail, {'url': url, 'sha256': hashlib.sha256(raw).hexdigest()}


def collect_gear(rows, tables, english, build, progress, *, cache_dir=None):
    sources = _item_sources(rows)
    items = index(tables['Item'])
    localized = index(tables['ItemSparse'])

    def one(ident):
        item, en, cn = items[ident], english.get(ident, {}), localized.get(ident, {})
        name = en.get('Display_lang') or ''
        slot_type = integer(cn.get('InventoryType') or en.get('InventoryType') or item.get('InventoryType'))
        slots = INVENTORY_SLOTS[slot_type]
        if not name:
            return ident, 'Wago 英文身份缺失'
        try:
            detail, evidence = _tooltip(ident, name, cache_dir)
        except requests.RequestException as exc:
            return ident, f'暂时不可用：{exc}'
        except ValueError as exc:
            return ident, str(exc)
        if detail is None:
            return ident, None
        level = detail['item_level']
        facts = {
            'name': name, 'name_zh': cn.get('Display_lang') or '', 'icon': detail['icon'],
            'inventory_type': slot_type, 'item_class_id': integer(item['ClassID']),
            'item_subclass_id': integer(item['SubclassID']), 'slot_key': slots[0], 'quality': detail['quality'],
            'description': detail['description'], 'description_zh': cn.get('Description_lang') or '',
            'catalog_type': 'equipment', 'source': 'wowhead_ptr_2',
            'allowable_class_mask': integer(cn.get('AllowableClass'), -1),
            'eligible_specs': [], 'armor_type': '', 'weapon_type': '', 'unique_group': '',
            'simc_token': '', 'enchantment_id': 0, 'effect_refs': [],
        }
        return ident, {
            'variant_key': f'ptr2-tooltip:{level}', 'variant_type': 'drop_equipment', 'item_level': level,
            'compatible_slots': list(slots), 'stats_json': detail['stats'], 'effects_json': detail['effects'],
            **{key: detail[key] for key in ('upgrade_track', 'track_rank', 'track_max_rank', 'max_equipped') if key in detail},
            'source_json': sources[ident],
            'metadata': {'ptr_item': facts, 'primary_stat_values': detail['primary_options'],
                         'data_branch': 'ptr', 'wago_build': build, 'db2_base_level': integer(en.get('ItemLevel')),
                         'tooltip_evidence': evidence, 'variant_scope': 'ptr-2-default'},
        }

    equipped = [ident for ident in sorted(sources) if ident in items and
                integer((localized.get(ident) or {}).get('InventoryType') or
                        (english.get(ident) or {}).get('InventoryType') or items[ident].get('InventoryType')) in INVENTORY_SLOTS and
                integer(items[ident].get('ClassID')) in (2, 4)]
    cosmetic = {ident for ident in equipped
                if (integer(items[ident]['ClassID']), integer(items[ident]['SubclassID'])) == (4, 5)}
    checked = [ident for ident in equipped if ident not in cosmetic]
    variants, missing = {}, {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for position, (ident, result) in enumerate(pool.map(one, checked), 1):
            if isinstance(result, dict):
                variants[ident] = result
            elif result is None:
                cosmetic.add(ident)
            else:
                missing[ident] = result
            progress(f'PTR 装备 {position}/{len(checked)}')
    if checked and not variants:
        raise ValueError('PTR-2 无可校验装备，保留上次发布')
    return variants, missing, cosmetic


def _eligible_instances(release):
    overlays = release.manifest.get('ptr_overlays') or {}
    owned = set(release.instances.values_list('journal_id', flat=True))
    # A full season is one publication unit. Never drop a returning dungeon
    # just because retail owns its canonical ID, or overwrite an unrelated row.
    for iid in TARGETS:
        key = preview_id(iid)
        if key in owned:
            meta = overlays.get(str(key), {})
            if (not str(meta.get('source_build', '')).startswith('12.2.')
                    or meta.get('source_journal_id', key) != iid):
                raise ValueError(f'PTR 副本坐标 {key} 已由其他来源占用')
    return set(TARGETS)


def _validate_members(rows, wanted):
    if (len(rows) != len(wanted) or {row['id'] for row in rows} != wanted
            or any((row.get('map_id'), row.get('kind')) != TARGETS[row['id']]
                   or not any(boss.get('difficulty_ids') and boss.get('loot') for boss in row['encounters'])
                   for row in rows)):
        raise ValueError('PTR 赛季副本身份或掉落不完整')


def _image_plan(rows, variants):
    icons = set()
    for variant in variants.values():
        icon = variant['metadata']['ptr_item'].get('icon')
        if icon:
            url = source_url(f'https://wow.zamimg.com/images/wow/icons/medium/{icon}.jpg')
            if url:
                icons.add(url)
    art = {row['id']: {key: row.get(key) or 0 for key in ('image', 'background')} for row in rows}
    art_ids = {ident for pair in art.values() for ident in pair.values()} - {0}
    return {'gear_icons': sorted(icons), 'journal_art': art,
            'unpublished_journal_art': sorted(ident for ident in art_ids if not published_image_url(
                f'/portal/adventure-journal/art/{ident}/?v=2'))}


def sync_ptr_12_2_preview(build, directory, *, apply=False, candidate=None, confirm_sha256='', progress=print,
                         translator=None, refresh_localization_sources=False):
    state = JournalState.objects.select_related('active_release').get(pk='wow-zhCN')
    previous = state.active_release
    if not previous or _sync_in_progress(state):
        raise ValueError('需有正式服手册基线且当前无完整同步')
    if apply:
        if not candidate or not confirm_sha256:
            raise ValueError('发布必须指定预检输出的 --candidate 与 --confirm-sha256')
        raw = Path(candidate).read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != confirm_sha256:
            raise ValueError('预检文件哈希不一致')
        package = json.loads(raw)
        if package['build'] != build or build != active_ptr_build():
            raise ValueError('预检构建与当前已激活 PTR 不一致')
        rows, variants, missing = package['rows'], package['variants'], package['missing']
        wanted = _eligible_instances(previous)
        _validate_members(rows, wanted)
        if any(message.startswith('暂时不可用：') for message in missing.values()):
            raise ValueError('预检包含暂时不可用的来源，请重新收集后发布')
        localization = package.get('localization')
        if localization:
            _validate_members(localization['rows'], wanted)
        if localization and (localization['unresolved'] or localization['counts'].get('missing')):
            raise ValueError('预检有待补中文，请重跑预检，缓存会复用已完成译文')
        release_digest = hashlib.sha256(encoded({
            key: package[key] for key in ('build', 'rows', 'catalog', 'variants', 'missing', 'source')
        })).hexdigest()
        return {**package['report'], 'apply': True, **_publish(
            state, previous, rows, package['catalog'], package['source'], build, variants, missing,
            release_digest, package['base_release'], localization=localization,
        )}

    _source_build(build)
    wanted = _eligible_instances(previous)
    source = WagoJournalSource(build, directory, branch='ptr', progress=progress, max_workers=3, segmented=False)
    rows, catalog, report, tables, english = collect_journal(source, wanted)
    _validate_members(rows, wanted)
    variants, missing, cosmetics = collect_gear(rows, tables, english, build, progress,
                                                cache_dir=Path(directory) / build / 'wowhead-ptr-2')
    from botend.services.ptr_item_effect_refresh import guard_default_effects
    guard_default_effects(source, variants)
    for instance in rows:
        for boss in instance['encounters']:
            for drop in boss['loot']:
                if drop['item_id'] in cosmetics:
                    drop['ptr_cosmetic'] = True
                variant = variants.get(drop['item_id'])
                if variant:
                    drop['ptr_default'] = {'item_level': variant['item_level'],
                                           'icon': variant['metadata']['ptr_item'].get('icon', '')}
    result = {
        'build': build, 'retail_build': previous.manifest.get('retail_build') or previous.build.split('+ptr-', 1)[0],
        'instances': {row['id']: {'name': row['name'], **_release_totals([row])} for row in rows},
        'journal_missing': {key: report[key] for key in ('encounters_without_sections', 'encounters_without_loot')},
        'variants': len(variants), 'missing_variants': missing, 'excluded_cosmetic_ids': sorted(cosmetics), 'apply': apply,
        'image_plan': _image_plan(rows, variants),
    }
    content = {'build': build, 'base_release': previous.pk, 'rows': rows, 'catalog': catalog,
               'variants': variants, 'missing': missing, 'source': source.manifest, 'report': result}
    unresolved = False
    if translator is not None:
        from botend.services.ptr_preview_localization import candidate_localization

        localization = candidate_localization(content, directory, translator, progress,
                                              refresh=refresh_localization_sources)
        content['localization'] = localization
        unresolved = bool(localization['unresolved'])
        result['localization'] = {'counts': localization['counts'], 'unresolved': len(localization['unresolved'])}
    raw = encoded(content)
    digest = hashlib.sha256(raw).hexdigest()
    path = Path(directory) / build / f'candidate-{digest}.json'
    atomic_bytes(path, raw)
    return {**result, 'candidate': str(path), 'sha256': digest,
            'publishable': not unresolved and not any(message.startswith('暂时不可用：') for message in missing.values())}


@transaction.atomic
def _publish(state, previous, rows, catalog, source_manifest, build, variants, missing, digest, base_release, *,
             localization=None):
    locked = JournalState.objects.select_for_update().get(pk=state.pk)
    if locked.active_release_id != previous.pk or _sync_in_progress(locked) or active_ptr_build() != build:
        raise ValueError('预检后手册或 PTR 构建变化，请重试')
    season, _ = SeasonMeta.objects.get_or_create(season_key=PTR_SEASON, defaults={
        'is_active': False, 'season_name': '12.2 PTR', 'mplus_zone_id': 0, 'raid_zone_id': 0,
    })
    season = SeasonMeta.objects.select_for_update().get(pk=season.pk)
    if season.is_active:
        raise ValueError('PTR 预览赛季不得设置为正式服活动赛季')
    batch = PTR_BATCH_PREFIX + build + ':' + digest[:12]
    targets = {row['id'] for row in rows}
    text_digest = ''
    if localization:
        from botend.services.ptr_preview_localization import localization_digest

        if {row['id'] for row in localization['rows']} != targets or localization['items'].keys() != variants.keys():
            raise ValueError('中文计划与 PTR 副本或装备身份不一致')
        text_digest = localization_digest(localization)
        rows = localization['rows']
    rows = [published_row(row) for row in rows]
    targets = {row['id'] for row in rows}
    manifest = deepcopy(previous.manifest)
    # Replace only our synthetic tier label; keep retail metadata authoritative.
    for tier in manifest['catalog']['tiers']:
        if tier['id'] == PTR_TIER['id']:
            tier.update(PTR_TIER)
    overlays = manifest.setdefault('ptr_overlays', {})
    if (season.gear_batch_key == batch and season.gear_sync_report.get('preview_digest') == digest
            and all(overlays.get(str(iid), {}).get('artifact_sha256') == digest and (
                not text_digest or overlays[str(iid)].get('localization_sha256') == text_digest) for iid in targets)):
        return {'release': previous.pk, 'batch': batch, 'unchanged': True}
    if previous.pk != base_release:
        raise ValueError('正式服手册发布指针已变化，请重新预检')
    if WowItemVariantSnapshot.objects.filter(season=season, batch_key=batch, data_branch='ptr',
            item__item_id__in=variants, metadata__variant_scope='ptr-2-default', metadata__has_key='ptr_effect_refresh').exists():
        raise ValueError('该批次已单独刷新特效，拒绝使用原默认档覆盖')
    if missing and WowItemVariantSnapshot.objects.filter(
        season=season, batch_key=season.gear_batch_key, item__item_id__in=missing,
    ).exists():
        raise ValueError('候选目录缺少现有已校验变体，保留原发布')

    release = _new_release(previous, rows, catalog, source_manifest, build, digest, text_digest, manifest)
    for ident, variant in variants.items():
        item, _ = WowItemSnapshot.objects.get_or_create(item_id=ident)
        defaults = {key: value for key, value in variant.items() if key != 'variant_key'}
        if localization:
            defaults['metadata'] = {**defaults['metadata'], 'ptr_localization': localization['items'][ident]}
        WowItemVariantSnapshot.objects.update_or_create(
            season=season, batch_key=batch, item=item, variant_key=variant['variant_key'],
            defaults={**defaults, 'data_branch': 'ptr', 'game_build': build},
        )
    season.gear_batch_key, season.game_build = batch, build
    season.gear_sync_status, season.gear_synced_at = 'ready', timezone.now()
    season.gear_sync_report = {'preview_digest': digest, 'items': len(variants),
                               'missing_variants': missing, 'catalog_rules': {'socket_additions': []}}
    season.save()
    locked.active_release = release
    locked.save(update_fields=['active_release'])
    return {'release': release.pk, 'batch': batch, 'unchanged': False}


def _new_release(previous, rows, catalog, source_manifest, build, digest, text_digest, manifest):
    targets = {row['id'] for row in rows}
    overlays = manifest.setdefault('ptr_overlays', {})
    current_rows = [row for row in _active_release_rows(previous) if row['id'] not in targets]
    for row in rows:
        tiers, difficulties, art = _catalog_references(row)
        overlay_catalog = {
            'tiers': [tier for tier in catalog['tiers'] if tier['id'] in tiers],
            'difficulties': [difficulty for difficulty in catalog['difficulties'] if difficulty['id'] in difficulties],
            'art_ids': sorted(art),
        }
        overlays[str(row['id'])] = {'source_build': build, 'artifact_sha256': digest, 'catalog': overlay_catalog,
                                    'manifest': source_manifest, 'source_journal_id': row['source_journal_id']}
        if text_digest:
            overlays[str(row['id'])]['localization_sha256'] = text_digest
        manifest['catalog'] = _merge_catalog_preserving_base(manifest['catalog'], overlay_catalog)
    combined = [*current_rows, *rows]
    retail_build = previous.manifest.get('retail_build') or previous.build.split('+ptr-', 1)[0]
    manifest['retail_build'] = retail_build
    release = JournalRelease.objects.create(
        build=retail_build + '+ptr-' + build, status='completed', manifest=manifest,
        report={**previous.report, **_release_totals(combined), 'ptr_overlays': sorted(map(int, overlays))},
        completed_at=timezone.now(),
    )
    for row in combined:
        instance = JournalInstance.objects.create(
            release=release, journal_id=row['id'], name=row['name'], kind=row['kind'], expansion=row['expansion'],
            payload={key: value for key, value in row.items() if key != 'encounters'},
        )
        JournalEncounter.objects.bulk_create([JournalEncounter(
            instance=instance, journal_id=boss['id'], name=boss['name'], order=boss['order'], payload=boss,
        ) for boss in row['encounters']])
    return release

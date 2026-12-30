"""副本报告展示层。只读已核验的本地表和已发布图片，不改冻结正文。"""
import csv
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

from django.conf import settings
from django.urls import reverse

from botend.models import (
    PtrAtlasAsset, PtrAtlasBuild, PtrAtlasDungeon, WowInstanceIcon, WowSpellSnapshot, WowTalentVersion,
)
from botend.services.gear_builder_branch import major_version
from botend.services.journal_skill_art import section_icon_urls
from botend.services.wow_instance_changes import BRANCHES, BUILD, InstanceSource, number
from botend.templatetags.wow_tags import wow_icon_oss_url


def identities(units):
    keys = set()
    for unit in units:
        # 报告中 boss.id 为 JournalEncounterID，trash.id 来自 MDT npc_id。
        if unit['kind'] in ('boss', 'trash') and unit['id']:
            keys.add((unit['kind'], unit['id']))
        for spell in unit['spells']:
            if spell['id']:
                keys.add(('spell', spell['id']))
            keys.update(('spell', row['spell_id']) for row in spell['records'] if row['spell_id'])
    return keys


def source(branch, build):
    root = Path(settings.BASE_DIR) / '.cache' / 'wago-instance-changes' / branch
    return InstanceSource(branch, build, root)


@lru_cache(maxsize=4)
def _index(path, digest):
    # 只保留两个整数列，避免每个分片重新解码整张 SpellMisc。
    spells, mythic, bosses, npcs = {}, {}, {}, {}
    with path.open(encoding='utf-8-sig', newline='') as stream:
        if hashlib.file_digest(stream.buffer, 'sha256').hexdigest() != digest:
            raise ValueError('DB2 摘要不符')
        stream.seek(0)
        rows = csv.reader(stream)
        header = next(rows)
        if 'SpellIconFileDataID' in header:
            sid, fid, difficulty = map(header.index, ('SpellID', 'SpellIconFileDataID', 'DifficultyID'))
            for row in rows:
                if row[difficulty] in ('0', '8') and number(row[fid]) > 0:
                    values = spells if row[difficulty] == '0' else mythic
                    values[int(row[sid])] = int(row[fid])
        else:
            for values in rows:
                row = dict(zip(header, values))
                fid = number(row.get('FileDataID'))
                if fid <= 0:
                    continue
                if row.get('OrderIndex') == '0' and number(row.get('CreatureDisplayInfoID')) > 0:
                    encounter = number(row['JournalEncounterID'])
                    bosses[encounter] = fid if bosses.get(encounter, fid) == fid else 0
                if npc := number(row.get('CreatureID')):
                    npcs[npc] = fid if npcs.get(npc, fid) == fid else 0
    return spells, mythic, bosses, npcs


def table(branch, build, name, locale):
    src = source(branch, build)
    filename = name + ('.enUS' if locale == 'enUS' else '') + '.csv'
    paths = [src.source.directory / filename]
    if branch == 'wowxptr':
        paths.append(Path(settings.BASE_DIR) / '.cache/ptr-mplus-atlas/source' / build / 'db2' / filename)
    for path in paths:
        try:
            manifest = json.loads(path.with_suffix('.csv.manifest.json').read_bytes())
            if manifest['identity'] == src.source.identity(name, locale):
                return _index(path, manifest['sha256'])
        except (OSError, ValueError, KeyError, TypeError, IndexError, StopIteration, csv.Error):
            continue
    return None


def file_ids(branch, build, keys):
    spells, bosses, npcs = {}, {}, {}
    if any(kind == 'spell' for kind, _ in keys):
        spells = (table(branch, build, 'SpellMisc', 'enUS') or ({},))[0]
    if any(kind != 'spell' for kind, _ in keys):
        journal = table(branch, build, 'JournalEncounterCreature', 'zhCN')
        if journal:
            bosses, npcs = journal[2:]
    maps = {'spell': spells, 'boss': bosses, 'trash': npcs}
    return {key: fid for key in keys if (fid := maps[key[0]].get(key[1]))}


@lru_cache(maxsize=3)
def _atlas_data(versions):
    # 每个大版本共用一次投影；入库更新后的时间戳使缓存自然失效。
    versions = dict(versions)
    data = {}
    for build, spells in PtrAtlasDungeon.objects.filter(build_id__in=versions).values_list(
            'build_id', 'client_data__spells'):
        data.setdefault(build, {}).update(spells or {})
    return data


def atlas_versions(build):
    return tuple(PtrAtlasBuild.objects.filter(
        version__startswith=major_version(build) + '.').order_by('released_at').values_list('version', 'updated_at'))


@lru_cache(maxsize=3)
def _atlas(versions):
    data = _atlas_data(versions)
    result, identities_by_build = {}, {}
    versions = dict(versions)
    for build in versions:
        spells = data.get(build, {})
        legacy = None
        for sid, spell in spells.items():
            digest = spell.get('icon')
            if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
                continue
            fid = number(spell.get('icon_file_id'))
            if not fid:
                if legacy is None:
                    legacy = table('wowxptr', build, 'SpellMisc', 'enUS') or ({}, {})
                fid = legacy[1].get(int(sid)) or legacy[0].get(int(sid))
            if fid:
                result[fid] = digest
                identities_by_build.setdefault(build, {})[int(sid)] = fid
    return result, identities_by_build


def atlas_files(branch, build):
    if branch != 'wowxptr':
        return {}, {}
    assets, identities_by_build = _atlas(atlas_versions(build))
    spells = {}
    for mapping in identities_by_build.values():
        spells.update(mapping)
    spells.update(identities_by_build.get(build, {}))
    return assets, spells


@lru_cache(maxsize=4)
def _icon_names(path, stamp):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return {number(row['FileDataID']): row['IconName'] for row in csv.DictReader(stream)
                if re.fullmatch(r'[a-zA-Z0-9_-]{1,160}', row.get('IconName') or '')}


def clear_caches():
    """Release module-level DB2/atlas icon caches for long-lived worker memory hygiene."""
    _index.cache_clear()
    _atlas_data.cache_clear()
    _atlas.cache_clear()
    _icon_names.cache_clear()


def available(branch, build, files, candidates):
    digests = {fid: candidates[fid] for fid in set(files.values()) if fid in candidates}
    present = set(PtrAtlasAsset.objects.filter(pk__in=digests.values(), media_type='image/webp')
                  .values_list('pk', flat=True))
    assets = {fid: digest for fid, digest in digests.items() if digest in present}
    urls = section_icon_urls([{'icon': fid} for fid in set(files.values()) - assets.keys()])
    missing = set(files.values()) - urls.keys() - assets.keys()
    product = {'wowxptr': 'ptr', 'wow': 'retail'}.get(branch)
    if missing and product:
        versions = WowTalentVersion.objects.filter(
            branch=product, is_active=True, current_build__startswith=major_version(build) + '.',
        ).exclude(source_dir='').values_list('source_dir', flat=True)
        urls = dict(urls)
        for directory in versions:
            path = Path(directory) / 'file_data_icon_cache.csv'
            try:
                names = _icon_names(path, path.stat().st_mtime_ns)
            except (OSError, ValueError, KeyError, csv.Error):
                continue
            for fid in missing - urls.keys():
                if fid in names and (url := wow_icon_oss_url(names[fid])):
                    urls[fid] = url
    return assets, urls


def resolve(branch, build, keys):
    if not keys or branch not in BRANCHES or not isinstance(build, str) or not BUILD.fullmatch(build):
        return {}
    prefix = major_version(build) + '.'
    rows = WowInstanceIcon.objects.filter(branch=branch, build__startswith=prefix,
        entity_id__in={key[1] for key in keys}).values_list('kind', 'entity_id', 'build', 'file_id', 'asset_id')
    files, prior, assets = {}, {}, {}
    for kind, ident, version, fid, digest in sorted(rows, key=lambda r: tuple(map(int, r[2].split('.')))):
        if digest:
            assets[fid] = digest
        if (kind, ident) in keys:
            (files if version == build else prior)[kind, ident] = fid
    missing = keys - files.keys()
    if missing:
        files.update(file_ids(branch, build, missing))
    if any(fid not in assets for fid in files.values()) or any(k == 'spell' for k, _ in keys - files.keys()):
        atlas, spells = atlas_files(branch, build)
        assets = {**atlas, **assets}
        for key in keys - files.keys():
            if key[0] == 'spell' and key[1] in spells:
                files[key] = spells[key[1]]
    files.update({key: prior[key] for key in keys - files.keys() if key in prior})
    assets, urls = available(branch, build, files, assets)
    result = {key: reverse('portal_ptr_mplus_atlas_asset', args=[assets[fid]]) if fid in assets
              else urls.get(fid, '') for key, fid in files.items()}
    # 已确定文件号但尚未发布时宁缺勿错，不能回退到同法术的旧图。
    ids = {ident for kind, ident in keys - files.keys() if kind == 'spell'}
    if ids:
        branches = ('wowxptr', 'wow_ptr') if branch == 'wowxptr' else (branch,)
        snapshots = WowSpellSnapshot.objects.filter(branch__in=branches, snapshot_build__startswith=prefix,
            spell_id__in=ids).order_by('-updated_at', '-pk').values_list(
                'spell_id', 'snapshot_build', 'icon', 'display_data__default__icon')
        for sid, _, icon, fallback in sorted(snapshots, key=lambda row: row[1] != build):
            for name in (icon, fallback):
                if not name or 'questionmark' in str(name).lower():
                    continue
                if re.fullmatch(r'[0-9]+\.webp', str(name)):
                    name = f'https://assets-ng.maxroll.gg/wow/icons/{name}'
                if url := wow_icon_oss_url(name):
                    result.setdefault(('spell', sid), url)
                    break
    return result


def decorate(branch, units, target_build=None):
    build = target_build or next((r['build'] for u in units for s in u['spells'] for r in s['records'] if r['build']), '')
    urls = resolve(branch, build, identities(units))
    for unit in units:
        unit['portrait'] = urls.get((unit['kind'], unit['id']), '')
        for spell in unit['spells']:
            spell['icon'] = urls.get(('spell', spell['id']), '')
            for record in spell['records']:
                if record['spell_id'] != spell['id']:
                    record['icon'] = urls.get(('spell', record['spell_id']), '')

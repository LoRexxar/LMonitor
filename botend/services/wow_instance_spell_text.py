"""副本阅读页的技能文本投影。只批量读取本地索引、已发布资料和同源译文。"""
from collections import defaultdict
from contextlib import closing
import json
import re
import sqlite3

from django.utils.html import strip_tags

from botend.models import WowInstanceSpellText, WowSpellSnapshot
from botend.services.gear_builder_branch import major_version
from botend.services.simc_ptr_spell_tooltips import _PROOF_VERSION, tooltip_is_chinese
from botend.services.wow_instance_change_icons import _atlas_data, atlas_versions
from botend.services.wow_instance_spell_names import SECTION_PLACEHOLDER
from botend.services.wow_instance_changes import BRANCHES, BUILD, CHINESE
from botend.services.wow_spell_display import _ptr_spell_name_index, _spell_name_index_proof


LINK = re.compile(r'\$@spelldesc(\d+)', re.I)
FIELDS = ('name', 'description')


ABBREVIATIONS = {'dot', 'hot', 'dps', 'gcd', 'pvp', 'pve', 'aoe', 'ptr', 'npc', 'id', 'hp', 'cd', 'ap', 'sp'}


def is_section_title(value):
    return bool(SECTION_PLACEHOLDER.fullmatch((value or '').strip()))


def needs_translation(value):
    value = value or ''
    words = re.findall(r'[A-Za-z]{2,}', value)
    if not words or is_section_title(value):
        return False
    chinese = len(CHINESE.findall(value))
    if not chinese:
        return True
    # 中文技能名和编译器占位符不能让整段英文被当作官方中文。
    foreign = [word for word in words if word.lower() not in ABBREVIATIONS]
    return len(foreign) >= 2 or bool(foreign and len(foreign[0]) > chinese)


def is_translated_chinese(value):
    return bool(value and not is_section_title(value) and tooltip_is_chinese(value) and not needs_translation(value))


def clean(value):
    text = re.sub(r'\|c[0-9a-fA-F]{8}|\|r|\|T[^|]*\|t', '', str(value or ''))
    text = ' '.join(strip_tags(text.replace('|n', ' ')).split())
    if not text or len(text) > 4096:
        return ''
    text = re.sub(r'\$(?:\d+)?[smo]\d+点(?=[\u3400-\u9fff])', '', text, flags=re.I)
    text = re.sub(r'(?i)(?<=\s)\$(?:\d+)?[smo]\d+\s+(?=[A-Za-z])', '', text)
    if '$' in text or re.search(r'\?[!()asc\d].*\[', text):
        return ''
    return text if CHINESE.search(text) or re.search('[a-zA-Z]{2,}', text) else ''


def expand(sid, descriptions, seen=()):
    if sid in seen or len(seen) > 4:
        return ''
    text = descriptions.get(sid) or ''
    if len(text) > 4096 or len(LINK.findall(text)) > 8:
        return ''
    return clean(LINK.sub(lambda m: expand(int(m[1]), descriptions, seen + (sid,)) or '$', text))


def _index_versions(build):
    root = _ptr_spell_name_index(build).parent
    versions = {p.name.split('.tooltips.')[0] for p in root.glob(major_version(build) + '.*.tooltips.sqlite3')}
    versions.update(p.stem for p in root.glob(major_version(build) + '.*.sqlite3') if BUILD.fullmatch(p.stem))
    versions = sorted((v for v in versions if BUILD.fullmatch(v)), key=_version, reverse=True)
    # 限制一次分片打开的文件数量。目标构建优先，另取最近的同大版本。
    return dict.fromkeys([build, *versions[:2]])


def _indexes(build, ids, offer, *, exact_build=False):
    for version in ([build] if exact_build else _index_versions(build)):
        path = _ptr_spell_name_index(version)
        proof = None
        try:
            if path.is_file():
                with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
                    proof = _spell_name_index_proof(db, version)
                    for sid, name, desc in db.execute(
                            'SELECT id, zh, description FROM name WHERE id IN (SELECT value FROM json_each(?))',
                            [json.dumps(list(ids))]):
                        offer(sid, 'name', name, 0)
                        offer(sid, 'description', desc, 2)
        except (sqlite3.Error, ValueError, OSError, TypeError):
            pass
        path = path.with_suffix('.tooltips.sqlite3')
        if not path.is_file():
            continue
        try:
            with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
                source = db.execute('SELECT version, branch, build, locale, hashes FROM source').fetchone()
                if not source or source[:4] != (_PROOF_VERSION, 'ptr', version, 'zhCN'):
                    continue
                digest = json.loads(source[4])['Spell']
                if not re.fullmatch('[0-9a-f]{64}', digest) or (proof and digest != proof['source_sha256']):
                    continue
                texts, statuses = {}, {}
                pending = ids
                for _ in range(5):
                    if not pending:
                        break
                    for sid, desc, status in db.execute(
                            'SELECT id, description, description_status FROM tooltip '
                            'WHERE id IN (SELECT value FROM json_each(?))', [json.dumps(list(pending))]):
                        if status in ('rendered', 'partial'):
                            texts[sid], statuses[sid] = desc, status
                    pending = {int(ref) for sid in pending for ref in LINK.findall(texts.get(sid) or '')} - texts.keys()
                for sid in ids & texts.keys():
                    offer(sid, 'description', expand(sid, texts), int(statuses[sid] == 'partial'))
        except (sqlite3.Error, ValueError, KeyError, TypeError, OSError):
            continue


def _version(value):
    return tuple(map(int, value.split('.')))


def resolve(branch, build, names, *, official=None, exact_build=False):
    """返回每个字段的展示文本、可悬停的英文原文，以及当前构建的缓存记录。"""
    if branch not in BRANCHES or not BUILD.fullmatch(build or '') or not names:
        return {}, {}
    ids = set(names)
    prefix = major_version(build) + '.'
    best, translations, current = {}, {}, {}

    def offer(sid, field, raw, rank):
        value = clean(raw)
        if not value or (field == 'name' and is_section_title(value)):
            return
        english = needs_translation(value)
        if not english and not tooltip_is_chinese(value):
            return
        key = sid, field
        priority = (english, rank)
        if key not in best or priority < best[key][0]:
            best[key] = priority, value

    if branch == 'wowxptr':
        _indexes(build, ids, offer, exact_build=exact_build)
        # 图鉴自身回填不能循环引用可能已混入旧版中文的物化数据。
        data = {} if exact_build else _atlas_data(atlas_versions(build))
        for version in sorted(data, key=lambda v: (v == build, _version(v)), reverse=True):
            for sid in ids:
                spell = data[version].get(str(sid), {})
                for field in FIELDS:
                    if spell.get(field + '_source') == 'client':
                        offer(sid, field, spell.get(field), 3)
    if official:
        for sid, fields in official.items():
            for field in FIELDS:
                offer(sid, field, fields.get(field), 4)
    cached = WowInstanceSpellText.objects.filter(branch=branch, build__startswith=prefix, spell_id__in=ids)
    if exact_build:
        cached = cached.filter(build=build)
    for row in sorted(cached, key=lambda r: (r.build == build, _version(r.build)), reverse=True):
        if row.build == build:
            current[row.spell_id] = row
        for field in FIELDS:
            if official is None or row.build != build:
                offer(row.spell_id, field, row.official.get(field), 4)
            pair = row.translations.get(field)
            if pair and is_translated_chinese(pair['zh']):
                translations.setdefault((row.spell_id, field, pair['source']), pair['zh'])
    branches = ('wowxptr', 'wow_ptr') if branch == 'wowxptr' else (branch,)
    snapshots = WowSpellSnapshot.objects.filter(branch__in=branches, snapshot_build__startswith=prefix,
        spell_id__in=ids, locale__in=['zhCN', 'enUS']).values_list(
            'spell_id', 'snapshot_build', 'name_zh', 'name', 'description', 'display_data__default')
    if exact_build:
        snapshots = snapshots.filter(snapshot_build=build, branch=branch)
    for sid, version, zh, name, desc, display in sorted(snapshots, key=lambda r: r[1] != build):
        display = display or {}
        for value in (zh, display.get('name_zh'), name):
            offer(sid, 'name', value, 5)
        for value in (display.get('description_zh'), desc, display.get('description')):
            offer(sid, 'description', value, 5)
    for sid, name in names.items():
        if not name.startswith('法术 #'):
            offer(sid, 'name', name, 1)
    # 仅在没有任何有效名称时恢复本构建缓存的源名，绝不覆盖已经变化的真名。
    for sid, row in current.items():
        if not exact_build and (sid, 'name') not in best:
            offer(sid, 'name', row.translations.get('name', {}).get('source'), 6)
    result = defaultdict(dict)
    for (sid, field), ((english, _), text) in best.items():
        translated = translations.get((sid, field, text)) if english else None
        result[sid][field] = translated or text
        if translated:
            result[sid][field + '_original'] = text
    return result, current


def decorate_spells(branch, build, units):
    spells = [spell for unit in units for spell in unit['spells'] if spell['id']]
    result, _ = resolve(branch, build, {spell['id']: spell['name'] for spell in spells})
    for spell in spells:
        if is_section_title(spell['name']):
            spell['name'] = f"法术 #{spell['id']}"
        spell.update(result.get(spell['id'], {}))

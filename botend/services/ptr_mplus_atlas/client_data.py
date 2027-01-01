"""从指定版本 DB2 与 CASC 本地导出生成底图和可读的客户端资料。"""

import csv
import hashlib
import json
import re
from collections import defaultdict
from datetime import timezone
from io import BytesIO

from django.utils.dateparse import parse_datetime
from PIL import Image

from botend.services.wow_instance_spell_text import clean, is_section_title, is_translated_chinese
from botend.services.journal_service import allowed_difficulties, section_tree
from botend.services.journal_text import JournalText, grouped

from .decisions import DIFFICULTY, classify_spell
from .labels import ALIASES, TEXT, TITLES
from .observations import MAPS, ZONE
from .mechanics import TRIGGER_EFFECTS, effects_for, spell_mechanics

ALERT_KEYS = ('tank', 'dps', 'healer', 'heroic', 'deadly', 'important', 'interrupt',
              'magic', 'curse', 'poison', 'disease', 'enrage', 'mythic', 'bleed')

VERIFIED_TABLES = (
    'JournalEncounter', 'JournalEncounterCreature', 'JournalInstance', 'JournalEncounterSection', 'JournalSectionXDifficulty.enUS',
    'Spell', 'SpellName', 'SpellEffect.enUS', 'SpellMisc.enUS', 'SpellTargetRestrictions.enUS', 'Difficulty',
)
SUPPLEMENTAL_TABLES = (
    'MapChallengeMode', 'UiMapAssignment', 'UiMapGroupMember', 'UiMapXMapArt', 'UiMapArt',
    'UiMapArtStyleLayer', 'UiMapArtTile', 'SpellDuration', 'SpellRadius', 'SpellRange', 'SpellCastTimes',
    'SpellDispelType', 'SpellMechanic', 'SpellAuraOptions', 'SpellCategories', 'JournalEncounterXDifficulty',
)
OPTIONAL_TABLES = ('ScenarioStep', 'CriteriaTree', 'Criteria', 'CreatureDisplayInfo', 'Spell.enUS')
REFERENCE_BUILD = '12.2.0.71371'
SCHOOLS = ('物理', '神圣', '火焰', '自然', '冰霜', '暗影', '奥术')


# 该 PTR 轮换内经场次核对的 NPC 与冒险手册生物项，二元组为手册编号和生物顺序。
JOURNAL_NPC_NAMES = {
    267110: (2913, 0), 267111: (2914, 0), 267112: (2915, 0),
    43438: (110, 0), 43214: (111, 0), 42188: (112, 0), 42333: (113, 0),
    81305: (1235, 0), 81297: (1235, 1), 80816: (1236, 0), 80805: (1236, 1), 80808: (1236, 2),
    79852: (1237, 0), 83612: (1238, 0), 83616: (1238, 1), 83613: (1238, 2),
    131318: (2157, 0), 131817: (2131, 0), 131383: (2130, 0), 133007: (2158, 0),
    162100: (2388, 0), 162099: (2407, 0), 162133: (2407, 0), 166085: (2407, 0),
    162103: (2415, 0), 165556: (2415, 1), 162102: (2421, 0),
    184018: (2487, 0), 184124: (2484, 0), 184422: (2476, 0), 184125: (2479, 0), 191220: (2479, 0),
    231861: (2659, 0), 231864: (2660, 0), 239636: (2660, 0), 231863: (2661, 0), 231865: (2662, 0),
    247570: (2810, 0), 247572: (2810, 1), 248595: (2811, 0), 248605: (2812, 0),
}


# 同一遭遇不同 OrderIndex 属于独立成员。
CANONICAL_BOSS_NPC = {}
_primary = {}
for _npc, _member in sorted(JOURNAL_NPC_NAMES.items()):
    CANONICAL_BOSS_NPC[_npc] = _primary.setdefault(_member, _npc)


def canonical(npc):
    return CANONICAL_BOSS_NPC.get(npc, npc)


def rows(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        yield from csv.DictReader(stream)


def index(records, key='ID'):
    return {int(row[key]): row for row in records}


def checksum(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verified_sources(build, db2):
    hashes = {}
    for key in VERIFIED_TABLES:
        path = db2 / f'{key}.csv'
        meta = json.loads(path.with_suffix('.csv.manifest.json').read_bytes())
        identity = meta['identity']
        digest = checksum(path)
        locale = 'enUS' if key.endswith('.enUS') else 'zhCN'
        if (identity['build'] != build or identity['branch'] != 'ptr' or identity['table'] != key.split('.')[0]
                or identity['locale'] != locale or digest != meta['sha256']):
            raise ValueError(f'核心 DB2 来源不符 {path.name}')
        hashes[path.name] = digest
    return hashes


def build_sources(build, db2, assets):
    casc = next((row for row in json.loads((assets / 'builds.json').read_bytes())['wowxptr']
                 if row['version'] == build and row.get('product', 'wowxptr') == 'wowxptr'), None)
    if not casc:
        raise ValueError('CASC 构建清单未找到请求的 wowxptr 版本')
    release = parse_datetime(casc['created_at'])
    if release is None:
        raise ValueError('CASC 构建清单缺少有效日期')
    hashes = verified_sources(build, db2)
    supplemental = {}
    for key in SUPPLEMENTAL_TABLES:
        path = assets / f'{key}.csv'
        if key == 'JournalEncounterXDifficulty' and not path.exists() and build == REFERENCE_BUILD:
            continue
        supplemental[path.name] = checksum(path)
    for key in ('Creature', 'units', 'SpellInterrupts', 'SpellName.enUS', *OPTIONAL_TABLES):
        path = assets / f'{key}.csv'
        if path.exists():
            supplemental[path.name] = checksum(path)
    scope = assets / 'atlas-source.json'
    if scope.exists():
        meta = json.loads(scope.read_bytes())
        expected = meta['supplemental_db2'].copy()
        for table in (*OPTIONAL_TABLES, 'SpellName.enUS'):
            if f'{table}.csv' not in supplemental:
                expected.pop(f'{table}.csv', None)
        if (meta['branch'], meta['product'], meta['build'], meta['build_config'], expected) != (
                'ptr', 'wowxptr', build, casc['build_config'], supplemental):
            raise ValueError('补充 DB2 与 CASC 来源清单和实际构建不一致')
        if meta.get('verified_db2', hashes) != hashes:
            raise ValueError('底图与技能使用的核心表已变化，请重新准备素材')
        for name, digest in meta.get('images', {}).items():
            if not re.fullmatch(r'(?:(?:tiles|icons)/)?[1-9]\d*\.blp', name) or checksum(assets / name) != digest:
                raise ValueError(f'客户端图像与清单不符 {name}')
    elif build != REFERENCE_BUILD:
        raise ValueError('此构建需要补充 DB2 与 CASC 来源清单 atlas-source.json')
    return dict(branch='ptr', product='wowxptr', build=build, zone=ZONE,
                released_at=(release if release.tzinfo else release.replace(tzinfo=timezone.utc)).isoformat(),
                casc={key: casc[key] for key in ('build_config', 'product_config', 'cdn_config')},
                verified_db2=hashes, supplemental_db2=supplemental)


def picture(assets, image, quality=89):
    out = BytesIO()
    image.save(out, 'WEBP', quality=quality)
    data = out.getvalue()
    key = hashlib.sha256(data).hexdigest()
    assets[key] = data
    return key


def file_picture(images, path, max_size=None):
    with Image.open(path) as file:
        image = file.convert('RGBA')
        if max_size:
            image.thumbnail((max_size, max_size))
    return picture(images, image)


def journal_skills(entries, first, section_diff, difficulty, creatures):
    """只取钥石难度可达的机制。成员由同遭遇的生物顺序确认，不按技能名猜施法者。"""
    tree = section_tree(entries, first)[0] if first else [(row, 0, 0) for row in entries]
    sections = []
    visible = {0}
    for row, parent, _ in tree:
        if parent not in visible or not allowed_difficulties(row, section_diff, [DIFFICULTY], difficulty):
            continue
        visible.add(int(row['ID']))
        sections.append(dict(id=int(row['ID']), parent=parent, type=int(row.get('Type') or 0),
                             spell_id=int(row.get('SpellID') or 0), title=row.get('Title_lang'),
                             text=row.get('BodyText_lang')))
    members = [(c['Name_lang'], int(c['OrderIndex'])) for c in creatures]
    return skill_sections(sections, members)


SPELL_LINK = re.compile(r'\|Hspell:(\d+)(?:(?::[^|]*)?\|h([^|]*)\|h)?', re.I)


def skill_sections(sections, members=()):
    groups = {}
    skills = []
    for row in sections:
        title = (row.get('title') or '').strip()
        body = (row.get('text') or '').strip()
        sid = row['spell_id']
        group, member = groups.get(row['parent'], ('', None))
        if row['type'] == 1 or (not sid and title and not body and row['type'] != 3):
            orders = [order for name, order in members if name == title]
            group, member = title, orders[0] if len(orders) == 1 else None
        # 概览和职责提示自身不当作技能，但不能截断子树。
        groups[row['id']] = group, member
        raw = row.get('source_text') or body
        direct = sid or (body and row['type'] != 3 and title not in ('伤害输出者', '治疗者', '坦克'))
        if direct or SPELL_LINK.search(raw):
            skills.append(dict(section=row['id'], spell=sid, title=title, body=body,
                               group=group, member=member, links=raw, context_only=not direct))
    return skills


def include_links(boss, build, texts=None):
    """只采手册技能正文中的显式链接，不递归遍历法术库或收集数值变量。"""
    links = []
    direct = []
    for section in boss['sections']:
        if not section.pop('context_only'):
            direct.append(section)
        source = section.pop('links', '')
        if texts:
            source += '\n' + (texts.get(section['spell'], {}).get('Description_lang') or '')
        for value, label in SPELL_LINK.findall(source):
            sid = int(value)
            if sid and sid != section['spell']:
                ref = dict(section, linked=True, via=section['title'], spell=sid, parent_spell=section['spell'],
                           title=label.strip('[] '), member=None)
                # “集火”的链接误指食物增益。仅保留章节证据，不取该编号的法术数据。
                if (boss['id'] == 1238 and
                        section['section'] in (10719, 10720) and sid == 168349):
                    ref.update(spell=0, title='集火', invalid_link=sid)
                if ref not in links:
                    links.append(ref)
    boss['sections'] = direct + links
    boss['spells'] = sorted({s['spell'] for s in boss['sections'] if s['spell']})


def map_data(db2, source, images, *, prepare=None, rotation=None):
    selected = {row['encounter']: row for row in rotation['maps']} if rotation else {}
    challenges = index(rows(source / 'MapChallengeMode.csv'), 'ID' if selected else 'MapID')
    instances = index(rows(db2 / 'JournalInstance.csv'), 'MapID')
    floors = index(rows(source / 'UiMapGroupMember.csv'), 'UiMapID')
    arts = index((r for r in rows(source / 'UiMapXMapArt.csv') if r['PhaseID'] == '0'), 'UiMapID')
    styles = index(rows(source / 'UiMapArt.csv'))
    layers = index((r for r in rows(source / 'UiMapArtStyleLayer.csv') if r['LayerIndex'] == '0'), 'UiMapArtStyleID')
    tiles = defaultdict(dict)
    for row in rows(source / 'UiMapArtTile.csv'):
        if row['LayerIndex'] == '0':
            tiles[int(row['UiMapArtID'])][int(row['ColIndex']), int(row['RowIndex'])] = row['FileDataID']
    output = {}
    maps = {key: row['map'] for key, row in selected.items()} or MAPS
    for encounter, map_id in maps.items():
        instance = instances[map_id]
        challenge = challenges[selected[encounter]['challenge'] if selected else map_id]
        if int(challenge['MapID']) != map_id or not 0 < int(challenge['CriteriaCount_0']) <= 2147483:
            raise ValueError('挑战模式地图或限时不符')
        fid = int(instance['ButtonSmallFileDataID'])
        icon = source / f'{fid}.blp'
        if prepare and fid:
            prepare(icon, fid)
        output[map_id] = dict(
            id=map_id, encounter=encounter, challenge=int(challenge['ID']), name=instance['Name_lang'],
            icon=file_picture(images, icon, 96) if icon.is_file() else None,
            timer=int(challenge['CriteriaCount_0']), floors=[], bosses=[], bounds={}, journal=[],
        )
    for row in rows(source / 'UiMapAssignment.csv'):
        map_id, ui = int(row['MapID']), int(row['UiMapID'])
        if map_id not in output:
            continue
        dungeon = output[map_id]
        region = [float(row[f'Region_{n}']) for n in (0, 1, 3, 4)]
        ui_key = str(ui)
        if ui_key in dungeon['bounds']:
            if dungeon['bounds'][ui_key] != region:
                raise ValueError(f'楼层 {ui} 存在多套边界')
            continue
        if region[0] >= region[2] or region[1] >= region[3]:
            raise ValueError(f'楼层 {ui} 边界无效')
        dungeon['bounds'][ui_key] = region
        if ui in arts:
            art = int(arts[ui]['UiMapArtID'])
            layer = layers[int(styles[art]['UiMapArtStyleID'])]
            width, height, tw, th = [int(layer[k]) for k in ('LayerWidth', 'LayerHeight', 'TileWidth', 'TileHeight')]
            if not (0 < width <= 8192 and 0 < height <= 8192 and tw > 0 and th > 0):
                raise ValueError(f'楼层 {ui} 尺寸异常')
            canvas = Image.new('RGBA', (width, height))
            missing = []
            for x in range(0, width, tw):
                for y in range(0, height, th):
                    file_id = tiles[art].get((x // tw, y // th))
                    path = source / 'tiles' / f'{file_id}.blp'
                    if prepare:
                        if not file_id:
                            raise ValueError(f'楼层 {ui} 缺少切片 {x}/{y}')
                        prepare(path, int(file_id), (tw, th))
                    if not path.is_file():
                        missing.append(file_id)
                        continue
                    with Image.open(path) as tile:
                        if tile.size != (tw, th):
                            raise ValueError(f'切片 {file_id} 尺寸异常')
                        canvas.paste(tile.convert('RGBA'), (x, y))
            image = None if missing else picture(images, canvas)
        else:
            width, height, image = 0, 0, None
        floor = floors.get(ui, {})
        dungeon['floors'].append(dict(id=ui, name=floor.get('Name_lang') or dungeon['name'],
                                      order=int(floor.get('FloorIndex', 0)), image=image, width=width, height=height))
    instance_maps = {instances[map_id]['ID']: map_id for map_id in output}
    difficulty = index(rows(db2 / 'Difficulty.csv'))
    if 8 not in difficulty:
        raise ValueError('缺少史诗钥石难度')
    links = source / 'JournalEncounterXDifficulty.csv'
    if not links.is_file() and any(int(r.get('Flags') or 0) & 2 for r in rows(db2 / 'JournalEncounter.csv')
                                   if r['JournalInstanceID'] in instance_maps):
        raise ValueError('缺少首领难度关系表，请重新准备素材')
    encounter_diff = grouped(rows(links), 'JournalEncounterID') if links.is_file() else {}
    section_diff = grouped(rows(db2 / 'JournalSectionXDifficulty.enUS.csv'), 'JournalEncounterSectionID')
    creatures = grouped(rows(db2 / 'JournalEncounterCreature.csv'), 'JournalEncounterID')
    sections = grouped(rows(db2 / 'JournalEncounterSection.csv'), 'JournalEncounterID')
    for row in rows(db2 / 'JournalEncounter.csv'):
        map_id = instance_maps.get(row['JournalInstanceID'])
        if map_id is None:
            continue
        dungeon = output[map_id]
        ui, jid = int(row['UiMapID']), int(row['ID'])
        if int(row.get('Flags') or 0) & 33 or not allowed_difficulties(row, encounter_diff, [8], difficulty):
            continue
        skills = journal_skills(sections.get(jid, []), int(row.get('FirstSectionID') or 0),
                                section_diff, difficulty, creatures.get(jid, []))
        flags = dungeon.setdefault('journal_flags', {})
        included = {s['section'] for s in skills}
        for entry in sections.get(jid, []):
            sid = int(entry.get('SpellID') or 0)
            if not sid or int(entry['ID']) not in included:
                continue
            for key, column in (('name', 'Title_lang'), ('description', 'BodyText_lang')):
                value = entry.get(column) or ''
                if is_translated_chinese(value) and not re.fullmatch(r'第\s*\d+\s*区', value.strip()):
                    dungeon.setdefault('section_text', {}).setdefault(str(sid), {}).setdefault(key, value)
            flags[str(sid)] = flags.get(str(sid), 0) | int(entry.get('IconFlags') or 0)
        boss = dict(id=jid, name=row['Name_lang'], order=int(row['OrderIndex']), description=row['Description_lang'])
        dungeon['journal'].append(dict(boss, sections=skills,
                                       spells=sorted({s['spell'] for s in skills if s['spell']})))
        x, y = float(row['Map_0']), float(row['Map_1'])
        if str(ui) in dungeon['bounds'] and 0 < x < 1 and 0 < y < 1:
            dungeon['bosses'].append(dict(boss, floor=ui, x=x, y=y))
    for dungeon in output.values():
        dungeon['floors'].sort(key=lambda floor: (floor['order'], floor['id']))
        dungeon['bosses'].sort(key=lambda boss: boss['order'])
        dungeon['journal'].sort(key=lambda boss: boss['order'])
    return output


def creature_data(db2, source, ids, build):
    official = source / 'Creature.csv'
    if not official.exists():
        official = source / 'units.csv'
    names = {int(row['ID']): dict(name=row['Name_lang'], source='client')
             for row in rows(official) if int(row['ID']) in ids and row.get('Name_lang')} if official.exists() else {}
    available = {JOURNAL_NPC_NAMES[npc] for npc in ids & JOURNAL_NPC_NAMES.keys()}
    if available:
        journal = {}
        for row in rows(db2 / 'JournalEncounterCreature.csv'):
            key = (int(row['JournalEncounterID']), int(row['OrderIndex']))
            if key in available and row['Name_lang']:
                journal[key] = row['Name_lang']
        for npc in ids & JOURNAL_NPC_NAMES.keys():
            name = journal.get(JOURNAL_NPC_NAMES.get(npc))
            if name and (npc not in names or not re.search(r'[\u3400-\u9fff]', names[npc]['name'])):
                names[npc] = dict(name=name, source='client')
    if build == REFERENCE_BUILD:
        for npc in ids - names.keys():
            if npc in ALIASES:
                names[npc] = dict(name=ALIASES[npc], source='translation')
    return names


def enemy_forces(source, observed):
    """仅接受场景步骤下的部队计分树；用各本实际单位交叉确认归属。"""
    if not all((source / f'{name}.csv').is_file() for name in ('ScenarioStep', 'CriteriaTree', 'Criteria')):
        return {}
    steps = {int(r.get('CriteriatreeID') or r.get('CriteriaTreeID') or 0)
             for r in rows(source / 'ScenarioStep.csv')} - {0}
    trees = index(rows(source / 'CriteriaTree.csv'))
    roots = {}
    for key, row in trees.items():
        if row.get('Description_lang') != 'Enemy Forces' or row.get('Operator') != '9':
            continue
        node, seen = key, set()
        while node in trees and node not in steps and node not in seen:
            seen.add(node)
            node = int(trees[node].get('Parent') or trees[node].get('ParentID') or 0)
        total = int(row.get('Amount') or 0)
        if node in steps and total > 0:
            roots[key] = total
    children = defaultdict(list)
    for row in trees.values():
        parent = int(row.get('Parent') or row.get('ParentID') or 0)
        if parent in roots:
            children[int(row.get('CriteriaID') or 0)].append((parent, int(row.get('Amount') or 0)))
    scores = defaultdict(lambda: defaultdict(set))
    for row in rows(source / 'Criteria.csv'):
        npc = int(row.get('Asset') or 0)
        if row.get('Type') == '0' and npc > 0:
            for parent, count in children.get(int(row['ID']), ()):
                if 0 < count <= roots[parent]:
                    scores[parent][canonical(npc)].add(count)
    matches = defaultdict(list)
    for parent, values in scores.items():
        counts = {str(n): next(iter(v)) for n, v in values.items() if len(v) == 1}
        hits = {mid: len(set(counts).intersection(str(canonical(n)) for n in npcs))
                for mid, npcs in observed.items()}
        best = max(hits.values(), default=0)
        if best and list(hits.values()).count(best) == 1:
            matches[max(hits, key=hits.get)].append((roots[parent], counts))
    return {mid: dict(forces_total=group[0][0], forces=group[0][1])
            for mid, group in matches.items() if all(pair == group[0] for pair in group)}


def spell_key(name):
    name = ' '.join((name or '').casefold().split())
    return '' if '[dnt]' in name or is_section_title(name) else name


def related_description(target, candidates):
    texts = {}
    for sid, data in sorted(candidates):
        text = clean(data.get('description'))
        if text and not data.get('description_from_spell_id'):
            texts.setdefault(text, sid)
    if len(texts) == 1:
        text, sid = next(iter(texts.items()))
        target.update(description=text, description_source='related', description_from_spell_id=sid)
    elif texts:
        target['description_ambiguous'] = True
    return bool(texts)


def spell_tables(db2, source, ids, relations=None, encounters=(), build=None):
    texts = index(rows(db2 / 'Spell.csv'))
    for boss in encounters:
        if 'sections' in boss:
            include_links(boss, build, texts)
            ids.update(boss['spells'])
    english = source / 'Spell.enUS.csv'
    # 12.x 的英文名随 Spell 下发；已有独立名称缓存时优先使用。
    legacy = source / 'SpellName.enUS.csv'
    english_names = {}
    if legacy.is_file():
        english_names = {int(r['ID']): r['Name_lang'] for r in rows(legacy) if r.get('Name_lang')}
    if english.is_file():
        for row in rows(english):
            sid = int(row['ID'])
            if row.get('Name_lang'):
                english_names.setdefault(sid, row['Name_lang'])
            if not any((texts.get(sid, {}).get(k) or '').strip() for k in ('Description_lang', 'AuraDescription_lang')):
                texts[sid] = row
    needed = set(ids)
    empty = {sid for sid in ids if not any((texts.get(sid, {}).get(k) or '').strip()
             for k in ('Description_lang', 'AuraDescription_lang'))}
    effects_path = db2 / 'SpellEffect.enUS.csv'
    if empty and relations is not None:
        links = defaultdict(lambda: [set(), set()])
        for effect in rows(effects_path):
            parent, child = int(effect['SpellID']), int(effect.get('EffectTriggerSpell') or 0)
            if child and parent != child:
                if child in empty:
                    links[child][0].add(parent)
                if parent in empty:
                    links[parent][1].add(child)
        linked = set(links)
        for pairs in links.values():
            linked.update(*pairs)
        names = defaultdict(set)
        blocked = set()
        for row in rows(db2 / 'SpellName.csv'):
            sid = int(row['ID'])
            if sid in linked:
                names[sid].add(spell_key(row.get('Name_lang')))
                if '[dnt]' in (row.get('Name_lang') or '').casefold():
                    blocked.add(sid)
        for sid in linked:
            name = english_names.get(sid, '')
            if '[dnt]' in name.casefold():
                blocked.add(sid)
            names[sid].add(spell_key(name))
            names[sid].discard('')
        for sid, pairs in links.items():
            if sid not in blocked:
                relations[sid] = [{i for i in group - blocked if names[i] & names[sid]} for group in pairs]
                needed.update(*relations[sid])
    pending = list(needed)
    while pending:
        row = texts.get(pending.pop(), {})
        text = (row.get('Description_lang') or '') + (row.get('AuraDescription_lang') or '')
        for value in re.findall(r'\$(?:@spell\w+?)?(\d+)', text, flags=re.I):
            sid = int(value)
            if sid not in needed:
                needed.add(sid)
                pending.append(sid)
    effects = [row for row in rows(effects_path) if int(row['SpellID']) in needed]
    children = {int(row['EffectTriggerSpell']) for row in effects if int(row['EffectTriggerSpell']) > 0
                and (int(row['Effect']) in TRIGGER_EFFECTS or int(row['EffectAura']) in {23, 227})}
    children -= needed
    if children:
        effects.extend(row for row in rows(effects_path) if int(row['SpellID']) in children)
        needed.update(children)
    tables = dict(Spell=[texts[sid] for sid in needed if sid in texts],
                  SpellName=[r for r in rows(db2 / 'SpellName.csv') if int(r['ID']) in needed],
                  SpellEffect=effects, Difficulty=list(rows(db2 / 'Difficulty.csv')))
    named = {int(r['ID']) for r in tables['SpellName'] if r.get('Name_lang')}
    tables['SpellName'].extend({'ID': str(sid), 'Name_lang': english_names[sid]}
                               for sid in sorted(needed - named) if sid in english_names)
    del texts
    for key in ('SpellDuration', 'SpellRadius', 'SpellRange'):
        tables[key] = list(rows(source / f'{key}.csv'))
    for key in ('SpellMisc', 'SpellTargetRestrictions'):
        tables[key] = [r for r in rows(db2 / f'{key}.enUS.csv') if int(r['SpellID']) in needed]
    for key in ('SpellAuraOptions', 'SpellCategories'):
        tables[key] = [r for r in rows(source / f'{key}.csv') if int(r['SpellID']) in needed]
    path = source / 'SpellInterrupts.csv'
    tables['SpellInterrupts'] = [r for r in rows(path) if int(r['SpellID']) in needed] if path.is_file() else []
    return tables


def spell_data(db2, source, ids, build, images, *, prepare=None, encounters=()):
    relations = {}
    tables = spell_tables(db2, source, ids, relations, encounters, build)
    journal = JournalText(tables)
    for boss in encounters:
        for entry in boss.get('sections', []):
            for key in ('title', 'body', 'group'):
                if entry[key]:
                    entry[key] = journal.resolve(entry[key], entry.get('parent_spell', entry['spell']), DIFFICULTY)[0]
    cast_times = index(rows(source / 'SpellCastTimes.csv'))
    mechanics = index(rows(source / 'SpellMechanic.csv'))
    categories = defaultdict(list)
    interrupts = defaultdict(list)
    for rows_by_spell, table in ((categories, 'SpellCategories'), (interrupts, 'SpellInterrupts')):
        for row in tables[table]:
            rows_by_spell[int(row['SpellID'])].append(row)
    spell_images = {}
    spells = {}
    for sid in sorted(ids | set(journal.names)):
        row = journal.spells.get(sid, {})
        name = journal.names.get(sid, {}).get('Name_lang') or row.get('Name_lang')
        if not name and not (sid in ids and (row or journal.effects.get(sid))):
            continue
        name = name or ''
        misc = next(iter(journal.select(journal.misc.get(sid, []), DIFFICULTY)), {})
        category = next(iter(journal.select(categories[sid], DIFFICULTY)), {})
        text = row.get('Description_lang') or row.get('AuraDescription_lang') or ''
        if build == REFERENCE_BUILD:
            # 该版本的剑刃风暴漏写 'a'，同一记录的光环正文保留了正确的半径变量。
            text = text.replace('$13313221码', '$1331322a1码')
        text = text.replace('$?|diff', '$?DIFF').replace('$q%', '（动态比例）')
        desc, dynamic = journal.resolve(text, sid, 8)
        desc = re.sub(r'(?:（动态数值）|\d+(?:\.\d+)?)点(?=[\u4e00-\u9fff]{0,6}伤害)', '', desc)
        desc = re.sub(r'(?<![\d.])0(?=%|秒|码)', '（动态数值）', desc)
        mask = int(misc.get('SchoolMask', 0))
        school = [label for bit, label in enumerate(SCHOOLS) if mask & (1 << bit)]
        cast = cast_times.get(int(misc.get('CastingTimeIndex', 0)))
        dispel = int(category.get('DispelType', 0))
        mechanic = mechanics.get(int(category.get('Mechanic', 0)), {}).get('StateName_lang', '')
        file_id = int(misc.get('SpellIconFileDataID', 0))
        if file_id and file_id not in spell_images:
            raw = source / 'icons' / f'{file_id}.blp'
            if prepare:
                prepare(raw, file_id)
            jpg = source / 'icons' / f'{file_id}.jpg'
            path = raw if raw.is_file() else jpg
            spell_images[file_id] = file_picture(images, path, 64) if path.is_file() else None
        effects = journal.effects.get(sid, [])
        selected = effects_for(journal, effects, DIFFICULTY)
        limits = next(iter(journal.select(journal.targets.get(sid, []), DIFFICULTY)), {})
        interruption = next(iter(journal.select(interrupts[sid], DIFFICULTY)), {})
        cast_ms = int(cast['Base']) if cast else None
        assessment = classify_spell(build, misc, category, interruption, limits, selected, cast_ms)
        duration = journal.duration.get(int(misc.get('DurationIndex', 0)), {})
        mechanics_data = spell_mechanics(selected, misc, int(duration.get('Duration') or 0))
        radius_ids = {int(r.get(f'EffectRadiusIndex_{slot}') or 0) for r in selected for slot in (0, 1)}
        radius = sorted({float(journal.radius[r]['Radius']) for r in radius_ids
                         if r in journal.radius and float(journal.radius[r]['Radius']) > 0})
        ranges = journal.ranges.get(int(misc.get('RangeIndex', 0)), {})
        distance = sorted({float(ranges[k]) for k in ('RangeMax_0', 'RangeMax_1')
                           if ranges.get(k) and float(ranges[k]) > 0})
        data = dict(name=name, name_source='client', description=desc, description_source='client' if desc else '',
                    school=school, cast=cast_ms, dynamic=bool(dynamic), assessment=assessment,
                    dispel={1: '魔法', 2: '诅咒', 3: '疾病', 4: '中毒', 9: '激怒', 11: '流血'}.get(dispel, ''),
                    bleed=dispel == 11 or '流血' in mechanic,
                    icon=spell_images.get(file_id), icon_file_id=file_id if spell_images.get(file_id) else 0,
                    radius=radius, range=distance, mechanic=mechanic, **mechanics_data)
        if build == REFERENCE_BUILD and name in TITLES:
            data.update(original=name, name=TITLES[name], name_source='translation')
        if build == REFERENCE_BUILD and re.search('[a-zA-Z]{3,}', desc):
            translated = TEXT.get(sid, desc)
            for key, value in (TITLES | {'Time Sink': '时间沉降', 'Triggered Explosion': '引爆'}).items():
                translated = translated.replace(key, value)
            if translated != desc:
                data.update(source_text=desc, description=translated, description_source='translation')
        if not data.get('description') and (text or '[dnt]' in name.casefold()):
            data['description_unresolved'] = True
        spells[sid] = data
    # 原型经核对的 WCL 名称与已下载的图标。增加新构建时，保留日志名，重新导入该构建客户端图标。
    extras = source / 'extra.json'
    if build == REFERENCE_BUILD and extras.exists() and 1335550 in ids and 1335550 not in spells:
        entry = next((r for r in json.loads(extras.read_bytes()) if r['gameID'] == 1335550), None)
        icon = source / 'icons' / 'extra.jpg'
        if entry:
            spells[1335550] = dict(name=entry['name'], name_source='wcl', description='',
                                   assessment=classify_spell(build, {}, {}, {}, {}, [], None),
                                   icon=file_picture(images, icon, 64) if icon.is_file() else None)
    for sid, pairs in relations.items():
        if sid in spells and not spells[sid].get('description'):
            for group in pairs:
                if related_description(spells[sid], [(i, spells[i]) for i in group if i in spells]):
                    break
    return spells

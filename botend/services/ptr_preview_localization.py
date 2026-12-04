"""为已发布的 12.2 PTR 目录准备并应用独立的中文文本层。"""
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re

from django.db import transaction
from django.utils import timezone

from botend.journal_models import JournalEncounter, JournalInstance, JournalRelease, JournalState
from botend.models import SeasonMeta, WowItemVariantSnapshot
from botend.services.download_checkpoint import atomic_bytes, encoded
from botend.services.gear_builder_branch import PTR_BATCH_PREFIX, PTR_SEASON
from botend.services.gear_builder_catalog_source import _plain_text
from botend.services.item_effect_localization import match_item_effect_templates
from botend.services.journal_service import compile_journal, load_referenced_spells
from botend.services.journal_source import WagoJournalSource
from botend.services.journal_text import index
from botend.services.ptr_12_2_preview import TARGETS, collect_journal
from botend.services.journal_ptr_season import preview_id, published_row
from botend.services.ptr_item_reference import matched_effect
from botend.services.ptr_journal_gear_overlay import _sync_in_progress
from botend.services.ptr_preview_translation import PreviewTranslator, build_glossary, faithful, needs_translation, official_text


JOURNAL_TEXT_TABLES = {
    'JournalInstance': 'ID', 'JournalEncounter': 'ID', 'JournalEncounterSection': 'ID',
    'JournalEncounterCreature': 'JournalEncounterID',
}
EFFECT_TEXT = re.compile(r'<!--useText:[^>]*-->(.*?)<!--useText:[^>]*-->', re.I | re.S)
SPELL_LINK = re.compile(r'href="(?:https://www\.wowhead\.com)?/ptr-2/spell=(\d+)\b')
JOURNAL_SPELL_LINK = re.compile(r'\|Hspell:(\d+)(?::[^|]*)?\|h\[([^\]\r\n]+)\]\|h', re.I)
SECTION_PLACEHOLDER = re.compile(r'\s*(?:第\s*[\d一二三四五六七八九十]+\s*(?:部分|节|章)|(?:section|part)\s+\d+)\s*', re.I)
LAYOUT = re.compile(r'^\s*(?:Item Level\s+\d+|Upgrade Level:.*|Cosmetic)\s*$', re.I | re.M)


def _digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def _artifact(package):
    return _digest({key: package[key] for key in ('build', 'rows', 'catalog', 'variants', 'missing', 'source')})


def _scope(state, season, build, digest, targets):
    active = state.active_release
    batch = PTR_BATCH_PREFIX + build + ':' + digest[:12]
    if (not re.fullmatch(r'12\.2\.\d+\.\d+', build) or not targets or not targets <= TARGETS.keys()
            or not active or _sync_in_progress(state) or season.is_active or season.game_build != build
            or season.gear_batch_key != batch or season.gear_sync_report.get('preview_digest') != digest):
        raise ValueError('候选必须对应当前已发布的 12.2 PTR 手册和装备批次')
    overlays = active.manifest.get('ptr_overlays', {})
    if any(overlays.get(str(preview_id(iid)), {}).get('artifact_sha256') != digest for iid in targets):
        raise ValueError('候选与当前手册覆盖项不一致')
    return active, batch


def _effect_spell_links(package, cache):
    links = {}
    for ident, variant in package['variants'].items():
        path = cache / f'{ident}.json'
        if not path.is_file():
            continue
        raw = path.read_bytes()
        evidence = variant['metadata'].get('tooltip_evidence') or {}
        if (hashlib.sha256(raw).hexdigest() != evidence.get('sha256')
                or evidence.get('url') != f'https://nether.wowhead.com/ptr-2/tooltip/item/{ident}?locale=enus'):
            continue
        for body in EFFECT_TEXT.findall(json.loads(raw)['tooltip']):
            spell_ids = tuple(dict.fromkeys(map(int, SPELL_LINK.findall(body))))
            if spell_ids:
                links[str(ident), _plain_text(body)] = spell_ids
    return links


def _language_inputs(package, directory, progress, *, refresh=False):
    build = package['build']
    source = WagoJournalSource(build, directory, branch='ptr', progress=progress, segmented=False, refresh=refresh)
    targets = {row['id'] for row in package['rows']}
    zh_rows, _, _, zh_tables, english = collect_journal(source, targets)
    en_tables = {**zh_tables, 'ItemSparse': list(english.values())}
    for table, field in JOURNAL_TEXT_TABLES.items():
        native = zh_tables[table]
        candidates = index(source.select(table, {int(row[field]) for row in native}, field=field, locale='enUS'))
        # 中英文按 DB2 行 ID 对齐，生物顺序与已编译的简中手册一致。
        en_tables[table] = [candidates.get(int(row['ID']), row) for row in native]

    links = _effect_spell_links(package, Path(directory) / build / 'wowhead-ptr-2')
    effect_ids = {sid for ids in links.values() for sid in ids}
    en_spells, _ = load_referenced_spells(source, en_tables['JournalEncounterSection'], select_spell=lambda ids:
        source.select_tail('Spell', ids, locale='enUS', required_fields=('Name_lang',)))
    en_tables['Spell'] = en_tables['SpellName'] = en_spells
    en_rows, _, _ = compile_journal(en_tables)
    for tables, locale in ((en_tables, 'enUS'), (zh_tables, 'zhCN')):
        if effect_ids:
            missing = effect_ids - index(tables['Spell']).keys()
            tables['Spell'] = [*tables['Spell'], *source.select_tail('Spell', missing, locale=locale,
                                                                    required_fields=('Description_lang',))]
    cn_spells, us_spells = index(zh_tables['Spell']), index(en_tables['Spell'])
    terms = _official_terms(zh_tables, en_tables, cn_spells, us_spells)
    terms.extend(_official_section_titles(zh_rows, en_rows, zh_tables, en_tables, cn_spells))
    return zh_rows, en_rows, index(zh_tables['ItemSparse']), english, links, cn_spells, us_spells, terms


def _official_terms(zh, en, cn_spells, us_spells):
    terms = []
    pairs = [(index(zh[table]), index(en[table]), field) for table, field in (
        ('JournalInstance', 'Name_lang'), ('JournalEncounter', 'Name_lang'),
        ('JournalEncounterCreature', 'Name_lang'), ('JournalEncounterSection', 'Title_lang'),
        ('ItemSparse', 'Display_lang'),
    )]
    for cn, us, field in [*pairs, (cn_spells, us_spells, 'Name_lang')]:
        terms.extend((row[field], cn[ident][field]) for ident, row in us.items()
                     if ident in cn and needs_translation(row.get(field)) and _official_title(cn[ident].get(field)))
    return terms


def _official_title(value):
    return official_text(value) and not SECTION_PLACEHOLDER.fullmatch(value)


def _official_section_titles(zh_rows, en_rows, zh_tables, en_tables, spells):
    native = index(zh_tables['JournalEncounterSection'])
    english = index(en_tables['JournalEncounterSection'])
    links = defaultdict(set)
    for record in [*native.values(), *spells.values()]:
        for field in ('Title_lang', 'BodyText_lang', 'Description_lang', 'AuraDescription_lang'):
            for spell_id, label in JOURNAL_SPELL_LINK.findall(record.get(field) or ''):
                if _official_title(label):
                    links[int(spell_id)].add(label)
    en_titles = {section['id']: section['title'] for instance in en_rows for boss in instance['encounters']
                 for section in boss['sections']}
    terms = []
    for instance in zh_rows:
        for boss in instance['encounters']:
            for section in boss['sections']:
                ident, sid = section['id'], section['spell_id']
                title, en_title = section['title'], en_titles.get(ident) or ''
                if sid and not _official_title(title):
                    names = links[sid]
                    raw = native[ident].get('Title_lang') or ''
                    en_raw = english[ident].get('Title_lang') or ''
                    if len(names) == 1:
                        title = next(iter(names))
                    elif (_official_title(raw) and en_title and en_raw.strip().casefold() == en_title.strip().casefold()
                          and not SECTION_PLACEHOLDER.fullmatch(en_raw)):
                        title = raw
                    elif SECTION_PLACEHOLDER.fullmatch(title):
                        title = ''
                if _official_title(title) and needs_translation(en_title):
                    terms.append((en_title, title))
                section['title'] = title
    return terms


def _boss_name(zh, en):
    if official_text(zh['name']):
        return zh['name']
    names = {cn['name'] for cn, us in zip(zh['creatures'], en['creatures'], strict=True)
             if us['name'].casefold() == (en['name'] or zh['name']).casefold() and official_text(cn['name'])}
    return names.pop() if len(names) == 1 else zh['name']


def _effect_text(ident, effect, links, cn_spells, us_spells):
    english = effect.get('description') or ''
    for sid in links.get((ident, english), ()):
        chinese = cn_spells.get(sid, {}).get('Description_lang') or ''
        template = us_spells.get(sid, {}).get('Description_lang') or ''
        if chinese and template:
            result = match_item_effect_templates(english, sid, template, chinese)
            if result and faithful(english, result):
                effect['ptr_spell_template'] = {'id': sid, 'en': template, 'zh': chinese}
                return result, english
    return '', english


@dataclass
class TextField:
    target: dict
    key: str
    chinese: str
    english: str
    sources: dict
    source_key: str

    @property
    def pending(self):
        if official_text(self.chinese):
            return ''
        return next((text for text in (self.chinese, self.english, self.target.get(self.key))
                     if needs_translation(text)), '')

    def write(self, translator):
        text, origin = (self.chinese, 'official') if official_text(self.chinese) else translator.results.get(
            self.pending, ('', 'missing' if self.pending else ''))
        if text:
            self.target[self.key] = text
            self.sources[self.source_key] = origin
        return origin


def _fields(fields, target, zh, en, *keys):
    sources = target.setdefault('ptr_text_sources', {})
    for key in keys:
        fields.append(TextField(target, key, zh.get(key) or '', en.get(key) or '', sources, key))
    if en.get('name'):
        target['ptr_original_name'] = en['name']
    original = {key: en[key] for key in keys if en.get(key)}
    if original:
        target['ptr_original_text'] = original


def _localization_plan(package, inputs, service, progress):
    zh_rows, en_rows, cn_items, us_items, links, cn_spells, us_spells, terms = inputs
    rows = deepcopy(package['rows'])
    variants = {str(ident): row for ident, row in package['variants'].items()}
    fields, items = [], {}
    effect_counts, unreviewed_effects = Counter(), set()
    for ident, en in us_items.items():
        cn = cn_items.get(ident, {})
        variant = variants.get(str(ident), {})
        raw = variant.get('metadata', {}).get('ptr_item', {})
        item = items[str(ident)] = {'effects': deepcopy(variant.get('effects_json', []))}
        _fields(fields, item, {'name_zh': cn.get('Display_lang'), 'description_zh': cn.get('Description_lang')},
                {'name_zh': en.get('Display_lang') or raw.get('name'),
                 'description_zh': en.get('Description_lang') or LAYOUT.sub('', raw.get('description') or '').strip()},
                'name_zh', 'description_zh')
        for effect in item['effects']:
            chinese, english = _effect_text(str(ident), effect, links, cn_spells, us_spells)
            # Do not queue an unmatched combat effect for unrestricted machine
            # translation. A cache hit passing token counts is not semantic proof.
            reviewed = matched_effect(package['build'], ident, english)
            effect.pop('description_zh', None)
            effect['ptr_original_text'] = {'description_zh': english}
            if chinese or reviewed:
                origin = 'official' if chinese else reviewed['source']
                effect['description_zh'] = chinese or reviewed['zh']
                effect['ptr_text_sources'] = {'description_zh': origin}
                effect_counts[origin] += 1
            else:
                effect['ptr_text_sources'] = {}
                unreviewed_effects.add(english or f'ItemID {ident}: 缺少可核验特效原文')
                effect_counts['missing'] += 1

    zh_instances = {row['id']: row for row in zh_rows}
    en_instances = {row['id']: row for row in en_rows}
    for instance in rows:
        zh, en = zh_instances[instance['id']], en_instances[instance['id']]
        _fields(fields, instance, zh, en, 'name', 'description')
        zh_bosses = {b['id']: b for b in zh['encounters']}
        en_bosses = {b['id']: b for b in en['encounters']}
        for boss in instance['encounters']:
            zh_boss, en_boss = zh_bosses[boss['id']], en_bosses[boss['id']]
            _fields(fields, boss, {**zh_boss, 'name': _boss_name(zh_boss, en_boss)}, en_boss, 'name', 'description')
            for creature, cn, us in zip(boss['creatures'], zh_boss['creatures'], en_boss['creatures'], strict=True):
                _fields(fields, creature, cn, us, 'name')
            zh_sections = {s['id']: s for s in zh_boss['sections']}
            en_sections = {s['id']: s for s in en_boss['sections']}
            for section in boss['sections']:
                cn, us = zh_sections[section['id']], en_sections[section['id']]
                _fields(fields, section, cn, us, 'title')
                if us['descriptions']:
                    section.setdefault('ptr_original_text', {})['descriptions'] = us['descriptions']
                for difficulty in map(str, section['difficulty_ids']):
                    fields.append(TextField(section['descriptions'], difficulty, cn['descriptions'].get(difficulty, ''),
                                            us['descriptions'].get(difficulty, ''), section['ptr_text_sources'],
                                            f'descriptions.{difficulty}'))

    name_keys = {'name', 'title', 'name_zh'}
    name_translator = PreviewTranslator(build_glossary(terms))
    for field in fields:
        if field.key in name_keys and field.pending:
            name_translator.queue(field.pending)
    if service:
        name_translator.generate(service, progress)
    learned = [(en, zh) for en, (zh, status) in name_translator.results.items() if status == 'machine']
    translator = PreviewTranslator(build_glossary(terms, learned), (zh for _, zh in learned))
    translator.results.update(name_translator.results)
    for field in fields:
        if field.key not in name_keys and field.pending:
            translator.queue(field.pending)
    progress(f'PTR 查缺：{len(fields)} 个字段，{len(translator.pending)} 条未缓存说明')
    if service and not (name_translator.pending.keys() - name_translator.results.keys()):
        translator.generate(service, progress)
    pending = name_translator.pending.keys() | translator.pending.keys()
    counts = Counter(field.write(translator) for field in fields)
    counts.update(effect_counts)
    counts.pop('', None)
    names = {}
    for instance in rows:
        nodes = [instance]
        for boss in instance['encounters']:
            nodes.extend([boss, *boss['sections'], *boss['creatures'], *boss['loot']])
            names[instance['id'], boss['id']] = {
                'instance_zh': instance['name'], 'encounter_zh': boss['name'],
                'ptr_text_sources': {'instance': instance['ptr_text_sources'].get('name'),
                                     'encounter': boss['ptr_text_sources'].get('name')},
            }
            for drop in boss['loot']:
                item = items[str(drop['item_id'])]
                drop['ptr_original_name'] = us_items[drop['item_id']].get('Display_lang') or drop['name']
                drop['ptr_original_text'] = item.get('ptr_original_text', {})
                for source_key, dest in (('name_zh', 'name'), ('description_zh', 'description')):
                    if item.get(source_key):
                        drop[dest] = item[source_key]
                drop['ptr_text_sources'] = item['ptr_text_sources']
        instance['ptr_has_machine_translation'] = any('machine' in node['ptr_text_sources'].values() for node in nodes)
    for ident, variant in variants.items():
        items[ident]['sources'] = [({**source, **label}
                                    if (label := names.get((source.get('instance_id'), source.get('encounter_id'))))
                                    else source) for source in variant['source_json']]
    return rows, {ident: items[ident] for ident in variants}, counts, sorted((pending - translator.results.keys()) | unreviewed_effects)


def candidate_localization(package, directory, service, progress, *, refresh=False):
    rows, items, counts, missing = _localization_plan(package, _language_inputs(package, directory, progress, refresh=refresh),
                                                      service, progress)
    return {'rows': rows, 'items': items, 'counts': counts, 'unresolved': missing}


def localization_digest(plan):
    return _digest({key: plan[key] for key in ('rows', 'items', 'counts', 'unresolved')})


def prepare_localization(candidate, directory, service=None, progress=print, *, refresh=False):
    package = json.loads(Path(candidate).read_bytes())
    build, digest = package['build'], _artifact(package)
    state = JournalState.objects.select_related('active_release').get(pk='wow-zhCN')
    season = SeasonMeta.objects.get(season_key=PTR_SEASON)
    _, batch = _scope(state, season, build, digest, {row['id'] for row in package['rows']})
    text = candidate_localization(package, directory, service, progress, refresh=refresh)
    plan = {'schema': 1, 'build': build, 'artifact_sha256': digest, 'batch': batch, **text}
    raw = encoded(plan)
    checksum = hashlib.sha256(raw).hexdigest()
    path = Path(directory) / build / f'localization-{checksum}.json'
    atomic_bytes(path, raw)
    return {'plan': str(path), 'sha256': checksum, 'build': build, 'batch': batch, 'counts': text['counts'],
            'unresolved': len(text['unresolved']), 'publishable': not text['unresolved']}


@transaction.atomic
def apply_localization(path, checksum):
    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != checksum:
        raise ValueError('中文预检文件 SHA-256 不一致')
    plan = json.loads(raw)
    if plan['schema'] != 1 or plan['unresolved'] or plan['counts'].get('missing'):
        raise ValueError('中文计划格式无效或仍有未完成译文，请补齐预检')
    rows = {row['id']: row for row in plan['rows']}
    text_digest = localization_digest(plan)
    state = JournalState.objects.select_for_update().get(pk='wow-zhCN')
    season = SeasonMeta.objects.select_for_update().get(season_key=PTR_SEASON)
    previous, batch = _scope(state, season, plan['build'], plan['artifact_sha256'], rows.keys())
    rows = {preview_id(iid): published_row(row) for iid, row in rows.items()}
    if batch != plan['batch']:
        raise ValueError('装备批次与中文计划不一致')
    variants = list(WowItemVariantSnapshot.objects.select_for_update().filter(
        season=season, batch_key=batch, game_build=plan['build'], data_branch='ptr'
    ).exclude(variant_key__startswith='ptr-mplus:').select_related('item'))
    if {str(v.item.item_id) for v in variants} != plan['items'].keys():
        raise ValueError('中文计划与已发布装备身份不一致')
    if all(previous.manifest['ptr_overlays'][str(iid)].get('localization_sha256') == text_digest for iid in rows):
        return {'release': previous.pk, 'batch': batch, 'unchanged': True}

    manifest = deepcopy(previous.manifest)
    for iid in rows:
        manifest['ptr_overlays'][str(iid)]['localization_sha256'] = text_digest
    release = JournalRelease.objects.create(build=previous.build, status='completed', manifest=manifest,
                                            report=previous.report, completed_at=timezone.now())
    for instance in previous.instances.prefetch_related('encounters').all():
        replacement = rows.get(instance.journal_id)
        payload = ({key: value for key, value in replacement.items() if key != 'encounters'}
                   if replacement else instance.payload)
        copied = JournalInstance.objects.create(release=release, journal_id=instance.journal_id,
                                                name=replacement['name'] if replacement else instance.name,
                                                kind=instance.kind, expansion=instance.expansion, payload=payload)
        if replacement:
            bosses = [JournalEncounter(instance=copied, journal_id=boss['id'], name=boss['name'],
                                       order=boss['order'], payload=boss) for boss in replacement['encounters']]
        else:
            bosses = [JournalEncounter(instance=copied, journal_id=boss.journal_id, name=boss.name,
                                       order=boss.order, payload=boss.payload) for boss in instance.encounters.all()]
        JournalEncounter.objects.bulk_create(bosses)
    for variant in variants:
        variant.metadata = {**variant.metadata, 'ptr_localization': plan['items'][str(variant.item.item_id)]}
    WowItemVariantSnapshot.objects.bulk_update(variants, ['metadata'])
    state.active_release = release
    state.save(update_fields=['active_release'])
    return {'release': release.pk, 'batch': batch, 'unchanged': False, 'counts': plan['counts']}

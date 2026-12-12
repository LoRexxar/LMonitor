"""用同一 PTR 法术身份复用已核证的站内中文名。"""

from functools import lru_cache
import json
from pathlib import Path
import re


SECTION_PLACEHOLDER = re.compile(r'(?:section\s*#?\s*\d+|第\s*\d+\s*部分)', re.IGNORECASE)


@lru_cache(maxsize=1)
def catalogue():
    path = Path(__file__).resolve().parents[1] / 'data/combat_mechanics/ptr_raid_localization.json'
    document = json.loads(path.read_text(encoding='utf-8'))
    source = document['spell_name_source']
    names = {int(ident): (original, document['spells'][ident]) for ident, original in source['names'].items()}
    return source['branch'], document['build'].rsplit('.', 1)[0], names


def accepted_source_name(name):
    name = str(name or '').strip()
    return '' if SECTION_PLACEHOLDER.fullmatch(name) else name


def spell_display_name(branch, build, spell_id, original):
    original = accepted_source_name(original)
    candidate_branch, version, names = catalogue()
    if branch == candidate_branch and build.rsplit('.', 1)[0] == version:
        known_original, translated = names.get(spell_id, ('', ''))
        if original and original == known_original:
            return translated
    return original


def frozen_name_build(record):
    has_after = (record['has_after_relations'] if 'has_after_relations' in record
                 else record['evidence']['after_relations'])
    return record['build'] if has_after else record['previous_build']


def frozen_root_names(branch, spell):
    first = spell['records'][0]
    original = spell.get('name_original', spell['name'])
    if ('name_original' not in spell
            and any(row.get('section_name') == original for row in spell['records'])
            and not any(row['spell_id'] == spell['id'] and row['spell_name'] == original
                        for row in spell['records'])):
        original = ''
    source = accepted_source_name(original)
    name = spell_display_name(branch, spell.get('name_build') or frozen_name_build(first), spell['id'], source)
    return name or (f'法术 #{spell["id"]}' if spell['id'] else spell['name']), source


def frozen_record_names(branch, row):
    source = accepted_source_name(row.get('spell_name_original', row['spell_name']))
    return spell_display_name(branch, frozen_name_build(row), row['spell_id'], source), source

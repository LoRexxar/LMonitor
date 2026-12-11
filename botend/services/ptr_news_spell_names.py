"""PTR 新闻缺少同构建中央名称时，读取经 Wago 全表核验的专精技能名。"""
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

from django.conf import settings

from botend.constants.wow import SPEC_IDENTITY_MAP
from botend.services.download_checkpoint import atomic_json, encoded
from botend.services.journal_source import WagoJournalSource


_BUILD = re.compile(r'\d+\.\d+\.\d+\.\d+')
_SOURCES = {'SpecializationSpells.enUS', 'Spell.enUS', 'Spell'}


def _path(build):
    if not _BUILD.fullmatch(build or ''):
        raise ValueError('新闻技能名称索引需要完整 PTR 构建号')
    return Path(settings.BASE_DIR) / '.cache' / 'ptr-news-spell-names' / f'{build}.json'


def prepare_ptr_news_spell_names(build, cache_root, *, apply=False):
    path = _path(build)
    src = WagoJournalSource(build, cache_root, branch='ptr', segmented=False)
    relations = defaultdict(set)
    for row in src.table('SpecializationSpells', 'enUS', required_fields=('SpecID', 'SpellID')):
        spec_id, spell_id = int(row['SpecID']), int(row['SpellID'])
        if spec_id in SPEC_IDENTITY_MAP and spell_id > 0:
            relations[spell_id].add(spec_id)
    fields = {'required_fields': ('Name_lang',), 'row_filter': lambda row: int(row['ID']) in relations}
    english = {int(row['ID']): row['Name_lang'].strip() for row in src.table('Spell', 'enUS', **fields)}
    entries = [[spec_id, spell_id, english[spell_id], name]
               for row in src.table('Spell', 'zhCN', **fields)
               if english.get(spell_id := int(row['ID'])) and re.search(r'[\u3400-\u9fff]', name := row['Name_lang'].strip())
               for spec_id in sorted(relations[spell_id])]
    if not entries:
        raise ValueError('PTR 同构建全表缺少已配对的专精技能名称')
    sources = {key: src.manifest[key]['sha256'] for key in sorted(_SOURCES)}
    body = {'branch': 'wowxptr', 'build': build, 'sources': sources, 'entries': entries}
    digest = hashlib.sha256(encoded(body)).hexdigest()
    if apply:
        atomic_json(path, {'body': body, 'sha256': digest})
    return {'branch': 'wowxptr', 'game_build': build, 'terms': len(entries), 'sources': sources,
            'sha256': digest, 'index': str(path)}


def current_ptr_news_build(upstream='wowxptr'):
    from botend.models import WowWagoMonitorState

    return WowWagoMonitorState.objects.filter(branch=upstream, locale='enUS').values_list('build', flat=True).first()


def current_ptr_news_names(build):
    if not build:
        return ()
    try:
        raw = json.loads(_path(build).read_bytes())
        body = raw['body']
        if (body['branch'] != 'wowxptr' or body['build'] != build or set(body['sources']) != _SOURCES
                or not all(re.fullmatch(r'[0-9a-f]{64}', value) for value in body['sources'].values())
                or hashlib.sha256(encoded(body)).hexdigest() != raw['sha256']):
            return ()
        return body['entries']
    except (OSError, ValueError, TypeError, KeyError):
        return ()

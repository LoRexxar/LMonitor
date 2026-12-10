"""按验证过的同构建 DB2 离线物化说明，在线只按 ID 读索引。"""
from contextlib import closing, contextmanager
import json
import logging
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from functools import lru_cache

from botend.services.journal_source import WagoJournalSource
from botend.services.talent_source_retention import protect_sources
from botend.wow.spell_text import SpellTextResolver


_CJK = re.compile(r'[\u3400-\u9fff]')
_REFERENCE = re.compile(r'\$(spell(?:name|desc|tooltip|aura|icon)\d+)(?!\d)', re.I)
_RESIDUE = re.compile(r'\$|\b(?:2pelldesc|spell(?:desc|tooltip|aura|name|icon))\d+\b'
                      r'|\?[!()acs\d][^[]*\[|[ascr]\d+\[', re.I)
_CONDITION = re.compile(r'\$\?|\?(?=[!()acs\d][^[]*\[)')
_DURATION_TOKEN = re.compile(
    r'\$\{[^{}]+\}(?:\.\d+)?|(?P<token>\$(?:\d+)?d\d*)(?![A-Za-z\d])'
    r'(?:\s*(?:秒|分钟|小时|sec\b|seconds?\b|minutes?\b|hours?\b))?', re.I,
)
_SCALING = ('BonusCoefficientFromAP', 'EffectBonusCoefficient', 'Coefficient', 'ScalingClass',
            'EffectRealPointsPerLevel', 'Variance', 'ResourceCoefficient')
_PROOF_VERSION = 2
PTR_71269_SPELL_SOURCE = {
    'game_build': '12.2.0.71269',
    'source_sha256': 'd3d4595e811e0efb55f8c32677f1a3dc4e42370dd3d6d71c023eae304b84d9d3',
}
_INFECTED_WOUND_SOURCE = (
    "Rake damage increased by $s2%, and Rake causes an Infected Wound in the target, "
    "reducing the target's movement speed by $58180s1% and their healing taken by $58180s2% for $58180d."
)
_INFECTED_WOUND_ZH = (
    '斜掠的伤害提高$s2%，并使目标感染伤口，移动速度降低$58180s1%，'
    '受到的治疗降低$58180s2%，持续$58180d。'
)
logger = logging.getLogger(__name__)


def _path(build):
    from botend.services.wow_spell_display import _ptr_spell_name_index

    return _ptr_spell_name_index(build).with_suffix('.tooltips.sqlite3')


def _add_duration_units(raw):
    unit = '秒' if _CJK.search(raw) else ' seconds'
    return _DURATION_TOKEN.sub(lambda m: m['token'] + unit if m['token'] else m[0], raw)


class _VerifiedTooltipResolver(SpellTextResolver):
    def __init__(self, spells, effects, durations, stacks):
        super().__init__(locale='zhCN', branch='ptr', allow_legacy_dump=False)
        self.spells = spells
        self.effects = effects
        self.durations = durations
        self.stacks = stacks
        self.incomplete = False
        self.conditional = False

    def _description(self, spell_id, index):
        entry = self.spells.get(spell_id)
        text = entry[index] if entry else ''
        self.incomplete |= not bool(text)
        self.conditional |= bool(_CONDITION.search(text))
        return text

    def _spell_name(self, spell_id):
        return self._description(spell_id, 0)

    def _spell_desc(self, spell_id):
        return self._description(spell_id, 1)

    def _spell_aura(self, spell_id):
        return self._description(spell_id, 2)

    @staticmethod
    def _condition_value(*args):
        # 通用说明无玩家配点，使用客户端的基础分支并标注条件变体。
        return False

    def _effect_value(self, spell_id, idx, kind, *, preserve_sign=False):
        entry = self.effects.get((spell_id, idx - 1))
        if entry and kind == 't' and entry[1] > 0:
            return f'{entry[1] / 1000:g}'
        if entry and kind in ('s', 'm') and entry[0] is not None:
            return f'{(entry[0] if preserve_sign else abs(entry[0])):g}'
        self.incomplete = True
        return ''

    def _duration_value(self, spell_id, idx):
        ms = self.durations.get(spell_id)
        if ms:
            return f'{ms / 1000:g}'
        self.incomplete = True
        return ''

    def _radius_value(self, spell_id, idx):
        # SpellMisc.RangeIndex 并非 SpellRadius 的效果半径编号。
        self.incomplete = True
        return ''

    def _max_stacks_value(self, spell_id):
        stacks = self.stacks.get(spell_id)
        if stacks:
            return str(stacks)
        self.incomplete = True
        return ''

    def _resolve_named(self, name, current_spell_id):
        return '$<' + name + '>'

    def _cleanup_unresolved(self, text):
        self.incomplete |= bool(_RESIDUE.search(text))
        text = re.sub(r'\$(?:\d+)?o\d*点(?=生命值|伤害)', '', text)
        text = re.sub(r'\$<[^>]+>秒后', '一段时间后', text)
        text = re.sub(r'\$\{[^{}]+\}(?:\.\d+)?%', '一定比例', text)
        text = self._cleanup_mechanic_text(text)
        text = re.sub(r'(?<!\d)%(?!\d)', '一定比例', text)
        text = re.sub(r'(恢复|吸取)点(?=生命值)|(?<=护甲值提高)点', r'\1', text)
        return text.replace('一段时间秒', '一段时间').replace('a duration seconds', 'a duration')

    def render(self, raw, spell_id):
        self.incomplete = False
        self.conditional = bool(_CONDITION.search(raw))
        if not raw or _RESIDUE.fullmatch(raw.strip().removeprefix('$')):
            return '', 'missing'
        self.locale = 'zhCN' if _CJK.search(raw) or raw.strip().startswith('$@spell') else 'enUS'
        raw = re.sub(r'\$@versadmg(?![A-Za-z0-9_])', '$<versatility>', raw, flags=re.I)
        text = self.resolve(raw, spell_id)
        if not text or not any(char.isalpha() for char in text) or _RESIDUE.search(text):
            return '', 'missing'
        if _CJK.search(text):
            if self.conditional:
                text += '（基础说明，部分效果取决于专精、天赋或状态。）'
            if self.incomplete:
                text += '（部分动态数值未展开。）'
        return text, 'partial' if self.incomplete or self.conditional else 'rendered'


def _store_effect(row, needed, effects):
    sid = int(row['SpellID'])
    if sid not in needed or row['DifficultyID'] != '0':
        return False
    key = sid, int(row['EffectIndex'])
    base = float(row['EffectBasePointsF'])
    group_coefficient = float(row['GroupSizeBasePointsCoefficient'] or 0)
    if any(float(row[field] or 0) for field in _SCALING) or group_coefficient not in (0, 1) or not math.isfinite(base) or not base:
        base = None
    value = base, int(row['EffectAuraPeriod'])
    effects[key] = value if key not in effects or effects[key] == value else (None, 0)
    return False


def prepare_ptr_spell_tooltips(build, cache_root, *, apply=False):
    target = _path(build)
    source = WagoJournalSource(build, cache_root, branch='ptr', segmented=False)
    spells, needed = {}, set()

    def collect_spell(row):
        sid = int(row['ID'])
        def normalize(raw):
            raw = re.sub(r'(\$(?:\d+)?[sSmMwW]\d+)~', r'\1', raw)
            return _add_duration_units(_REFERENCE.sub(r'$@\1', raw))

        text, aura = (normalize(row[key]) for key in ('Description_lang', 'AuraDescription_lang'))
        spells[sid] = row['Name_lang'].strip(), text, aura
        if '$' in text or '$' in aura:
            needed.add(sid)
            needed.update(int(id_) for id_ in re.findall(r'\$(\d+)[A-Za-z]', text + '\n' + aura))
        return False

    source.table('Spell', 'zhCN', row_filter=collect_spell,
                 required_fields=('Name_lang', 'Description_lang', 'AuraDescription_lang'))
    spell_source = {'game_build': build, 'source_sha256': source.manifest['Spell']['sha256']}
    effects = {}
    source.table('SpellEffect', 'enUS', row_filter=lambda row: _store_effect(row, needed, effects),
                 required_fields=('SpellID', 'DifficultyID', 'EffectIndex', 'EffectBasePointsF', 'EffectAuraPeriod',
                                  'GroupSizeBasePointsCoefficient', *_SCALING))
    times = {int(row['ID']): int(row['Duration']) for row in source.table('SpellDuration', 'enUS',
             required_fields=('Duration', 'DurationPerLevel', 'DurationPerResource'))
             if int(row['Duration']) > 0 and not int(row['DurationPerLevel']) and not int(row['DurationPerResource'])}
    durations = {}

    def collect_duration(row):
        sid = int(row['SpellID'])
        if sid in needed and row['DifficultyID'] == '0':
            duration = times.get(int(row['DurationIndex']), 0)
            durations[sid] = duration if sid not in durations or durations[sid] == duration else 0
        return False

    source.table('SpellMisc', 'enUS', row_filter=collect_duration,
                 required_fields=('SpellID', 'DifficultyID', 'DurationIndex'))
    stacks = {}
    for row in source.table('SpellAuraOptions', 'enUS', required_fields=('SpellID', 'DifficultyID', 'CumulativeAura')):
        sid, count = int(row['SpellID']), int(row['CumulativeAura'])
        if sid in needed and row['DifficultyID'] == '0':
            stacks[sid] = count if count > 0 and (sid not in stacks or stacks[sid] == count) else 0
    resolver = _VerifiedTooltipResolver(spells, effects, durations, stacks)
    definitions = {int(row['ID']): int(row['SpellID']) for row in source.table(
        'TraitDefinition', 'zhCN', required_fields=('SpellID',)) if int(row['SpellID']) in spells}
    entries = [(int(row['ID']), definitions[int(row['TraitDefinitionID'])]) for row in source.table(
        'TraitNodeEntry', 'enUS', required_fields=('TraitDefinitionID',)) if int(row['TraitDefinitionID']) in definitions]
    evidence = {table: row['sha256'] for table, row in source.manifest.items()}
    if apply:
        target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent if apply else None) as tmp:
        candidate = Path(tmp) / target.name
        with closing(sqlite3.connect(candidate if apply else ':memory:')) as db, db:
            db.execute('CREATE TABLE source (version INTEGER, branch TEXT, build TEXT, locale TEXT, hashes TEXT)')
            db.execute('INSERT INTO source VALUES (?, ?, ?, ?, ?)',
                       (_PROOF_VERSION, 'ptr', build, 'zhCN', json.dumps(evidence, sort_keys=True)))
            db.execute('CREATE TABLE tooltip (id INTEGER PRIMARY KEY, description TEXT, aura TEXT, '
                       'description_status TEXT, aura_status TEXT)')
            db.execute('CREATE TABLE trait (id INTEGER PRIMARY KEY, spell_id INTEGER NOT NULL)')
            db.executemany('INSERT INTO trait VALUES (?, ?)', entries)

            def rows():
                for sid, (_, raw, aura) in spells.items():
                    if raw or aura:
                        description, status = resolver.render(raw, sid)
                        if (sid == 48484 and spell_source == PTR_71269_SPELL_SOURCE
                                and raw.strip() == _add_duration_units(_INFECTED_WOUND_SOURCE)):
                            translated, _ = resolver.render(_add_duration_units(_INFECTED_WOUND_ZH), sid)
                            if translated:
                                description, status = translated + '（项目译文）', 'project_translation'
                        aura_text, aura_status = resolver.render(aura, sid)
                        yield sid, description, aura_text, status, aura_status

            protect_sources(db.executemany)('INSERT INTO tooltip VALUES (?, ?, ?, ?, ?)', rows())
            report = {field: dict(db.execute(f'SELECT {field}_status, count(*) FROM tooltip GROUP BY {field}_status'))
                      for field in ('description', 'aura')}
        if apply:
            os.replace(candidate, target)
    return {'branch': 'ptr', 'game_build': build, 'source_hashes': evidence, 'rows': report,
            'trait_entries': len(entries), 'index': str(target)}


@contextmanager
def open_ptr_spell_tooltips(proof):
    proof = proof or {}
    build, source_sha256 = proof.get('game_build'), proof.get('source_sha256')
    db = None
    reader = None
    try:
        if build and re.fullmatch(r'[0-9a-f]{64}', str(source_sha256 or '')):
            path = _path(build)
            if path.is_file():
                db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)
                source = db.execute('SELECT version, branch, build, locale, hashes FROM source').fetchone()
                if source and source[:4] == (_PROOF_VERSION, 'ptr', build, 'zhCN'):
                    hashes = json.loads(source[4])
                    if isinstance(hashes, dict) and hashes.get('Spell') == source_sha256:
                        reader = _TooltipReader(db)
    except (OSError, ValueError, sqlite3.Error):
        logger.warning('PTR %s 技能说明索引无法读取，使用冻结说明', build, exc_info=True)
    try:
        yield reader
    finally:
        if db is not None:
            db.close()


class _TooltipReader:
    def __init__(self, db):
        self.db = db
        self.spell = lru_cache(maxsize=2048)(self._spell)
        self.trait = lru_cache(maxsize=1024)(self._trait)

    def _query(self, sql, key):
        if self.db is not None:
            try:
                return self.db.execute(sql, (key,)).fetchone()
            except sqlite3.Error:
                self.db = None
                logger.warning('PTR 技能说明查询失败，使用冻结说明', exc_info=True)
        return None

    def _spell(self, sid):
        return self._query('SELECT description, aura, description_status, aura_status FROM tooltip WHERE id = ?',
                           sid) or ('', '', 'missing', 'missing')

    def _trait(self, entry):
        fact = self._query('SELECT spell_id FROM trait WHERE id = ?', entry)
        return self.spell(fact[0])[0] if fact else ''


def tooltip_is_chinese(text):
    return bool(_CJK.search(text) and not _RESIDUE.search(text))

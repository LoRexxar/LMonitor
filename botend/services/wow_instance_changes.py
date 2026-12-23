"""使用同分支、同构建的客户端关系投影副本变动。"""

from collections import defaultdict, deque
from contextlib import nullcontext
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import re

from botend.constants.wow import DUNGEON_CN, RAID_BOSS_CN, RAID_ZONE_CN
from botend.services.download_checkpoint import read_json
from botend.services.download_retention import download_lock
from botend.services.journal_classification import instance_kind
from botend.services.journal_service import allowed_difficulties
from botend.services.journal_source import WagoJournalSource
from botend.services.journal_text import difficulty_text
from botend.services.wago_hotfix_facts import client_baseline_changes
from botend.services.wow_instance_spell_names import accepted_source_name, spell_display_name


BRANCHES = {'wow': '正式服', 'wowxptr': 'PTR', 'wowt': 'PTR（wowt）'}
KINDS = {'dungeon': '地下城', 'raid': '团队副本'}
BUILD = re.compile(r'\d+\.\d+\.\d+\.\d+')
JOURNAL_TABLES = {
    'JournalInstance': ('zhCN', ('MapID', 'Name_lang')),
    'JournalEncounter': ('zhCN', ('JournalInstanceID', 'Name_lang')),
    'JournalEncounterSection': ('zhCN', ('JournalEncounterID', 'SpellID', 'Title_lang')),
    'JournalEncounterCreature': ('zhCN', ('JournalEncounterID', 'Name_lang')),
    'JournalEncounterXDifficulty': ('enUS', ('JournalEncounterID', 'DifficultyID')),
    'JournalSectionXDifficulty': ('enUS', ('JournalEncounterSectionID', 'DifficultyID')),
    'Map': ('zhCN', ('InstanceType', 'MapName_lang')),
    'MapDifficulty': ('enUS', ('MapID', 'DifficultyID')),
    'Difficulty': ('zhCN', ('Name_lang', 'OldEnumValue', 'Flags')),
}
JOURNAL_FIELDS = {
    'JournalInstance': ('Name_lang', 'Description_lang', 'MapID', 'Flags'),
    'JournalEncounter': ('Name_lang', 'Description_lang', 'JournalInstanceID', 'DungeonEncounterID',
                         'FirstSectionID', 'Flags', 'DifficultyMask'),
    'JournalEncounterSection': ('Title_lang', 'BodyText_lang', 'JournalEncounterID', 'SpellID',
                                'Type', 'Flags', 'DifficultyMask', 'ParentSectionID'),
    'JournalEncounterCreature': ('Name_lang', 'Description_lang', 'JournalEncounterID'),
    'JournalEncounterXDifficulty': ('JournalEncounterID', 'DifficultyID'),
    'JournalSectionXDifficulty': ('JournalEncounterSectionID', 'DifficultyID'),
    'MapDifficulty': ('MapID', 'DifficultyID', 'MaxPlayers', 'ContentTuningID', 'Flags'),
}
SPELL_TABLES = ('Spell', 'SpellName', 'SpellEffect', 'SpellMisc', 'SpellTargetRestrictions',
                'SpellAuraOptions', 'SpellAuraRestrictions', 'SpellCooldowns', 'SpellPower',
                'SpellInterrupts', 'SpellCategories', 'SpellScaling', 'SpellCastingRequirements')
TABLE_NAMES = {table.lower(): table for table in (*JOURNAL_FIELDS, *SPELL_TABLES)}
FIELD_NAMES = {
    'EffectBasePointsF': '效果基础值', 'EffectTriggerSpell': '触发法术', 'EffectAuraPeriod': '光环周期（毫秒）',
    'EffectMechanic': '效果机制', 'EffectAura': '光环类型', 'Effect': '效果类型', 'PvpMultiplier': 'PvP 倍率',
    'EffectBonusCoefficient': '法术强度系数', 'BonusCoefficientFromAP': '攻击强度系数',
    'MaxTargets': '最大目标数', 'RecoveryTime': '冷却（毫秒）', 'ProcChance': '触发几率',
    'DifficultyID': '难度 ID', 'DifficultyMask': '难度掩码', 'BodyText_lang': '机制说明',
    'SpellID': '法术 ID', 'Title_lang': '机制标题', 'Description_lang': '说明',
    'Name_lang': '名称', 'SchoolMask': '法术学派掩码',
}
READER_FIELDS = {
    'EffectBasePointsF', 'EffectTriggerSpell', 'EffectAuraPeriod', 'EffectBonusCoefficient', 'BonusCoefficientFromAP',
    'MaxTargets', 'RecoveryTime', 'ProcChance', 'PvpMultiplier', 'Title_lang', 'BodyText_lang',
    'Description_lang', 'Name_lang',
}
CHINESE = re.compile(r'[\u3400-\u9fff]')
SPELL_VALUE_REFERENCE = re.compile(r'\$(?:@(spelldesc|spellaura)(\d+)|(\d+)(?:[smoauhxdtr]\d*)\b)', re.I | re.ASCII)
TEXT_FIELDS = ('Description_lang', 'AuraDescription_lang')


class InstanceSourceUnavailable(ValueError):
    """输入缺失或身份不符，保留原有制品并等待重试。"""


def number(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def label(value, fallback):
    value = str(value or '').strip()
    return value or fallback


def by_id(rows):
    return {number(row['ID']): row for row in rows}


def grouped(rows, key):
    result = defaultdict(list)
    for row in rows:
        result[number(row.get(key))].append(row)
    return result


class InstanceSource:
    def __init__(self, branch, build, root, *, offline=False):
        if branch not in BRANCHES or not BUILD.fullmatch(build):
            raise InstanceSourceUnavailable('副本来源必须指定支持的分支和完整构建')
        self.build = build
        self.branch = branch
        self.offline = offline
        # 已有冒险手册清单使用 ptr/retail。wowt 保持独立来源身份。
        identity_branch = {'wow': 'retail', 'wowxptr': 'ptr', 'wowt': 'wowt'}[branch]
        self.source = WagoJournalSource(build, Path(root), branch=identity_branch, offline=offline, segmented=False)

    def rows(self, table, locale, fields=(), row_filter=None):
        key = table if locale == 'zhCN' else f'{table}.{locale}'
        try:
            if self.offline:
                manifest = read_json(self.source.directory / f'{key}.csv.manifest.json') or {}
                if manifest.get('identity') != self.source.identity(table, locale):
                    raise InstanceSourceUnavailable('离线清单的分支、构建或语种不符')
                if table == 'SpellName' and manifest.get('derived_from') == 'Spell':
                    original_key = 'Spell' if locale == 'zhCN' else f'Spell.{locale}'
                    original = read_json(self.source.directory / f'{original_key}.csv.manifest.json') or {}
                    with (self.source.directory / f'{original_key}.csv').open('rb') as stream:
                        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
                    if (original.get('identity') != self.source.identity('Spell', locale)
                            or digest != original.get('sha256') or digest != manifest.get('source_sha256')):
                        raise InstanceSourceUnavailable('SpellName 派生来源的构建或摘要不符')
            with (nullcontext() if self.offline else download_lock(self.source.directory)):
                rows = self.source.table(table, locale, required_fields=fields, row_filter=row_filter)
            if self.offline and any(manifest.get(k) != self.source.manifest[key].get(k)
                                    for k in ('sha256', 'rows', 'headers')):
                raise InstanceSourceUnavailable('离线资料摘要、条数或表头与清单不符')
            return rows
        except (ValueError, OSError) as exc:
            raise InstanceSourceUnavailable(f'{self.branch} {self.build} {key}：{exc}') from exc

    def journal(self):
        return {table: by_id(self.rows(table, locale, fields))
                for table, (locale, fields) in JOURNAL_TABLES.items()}

    def effects(self, record_ids=()):
        return self.rows('SpellEffect', 'enUS', ('SpellID', 'EffectTriggerSpell', 'DifficultyID'),
                         lambda row: number(row['EffectTriggerSpell']) > 0 or number(row['ID']) in record_ids)

    def names(self, ids):
        if not ids:
            return {}
        from botend.models import WowSpellSnapshot

        names = {number(r['ID']): r['Name_lang'] for r in self.rows(
            'SpellName', 'zhCN', ('Name_lang',), lambda row: number(row['ID']) in ids)}
        unresolved = sorted(ident for ident in ids if not CHINESE.search(names.get(ident, '')))
        for start in range(0, len(unresolved), 400):
            rows = WowSpellSnapshot.objects.filter(
                branch=self.branch, snapshot_build=self.build, locale='zhCN', spell_id__in=unresolved[start:start + 400],
            ).values_list('spell_id', 'name_zh', 'name')
            for ident, translated, original in rows:
                chinese = next((name for name in (translated, original) if name and CHINESE.search(name)), '')
                if chinese:
                    names[ident] = chinese
        return names

    def spell_references(self):
        from botend.controller.plugins.wow.WagoSkillDiffMonitor import WagoSkillDiffMonitor

        source_fields = {}

        def relevant(row):
            if not source_fields:
                aliases = WagoSkillDiffMonitor._canonical_spell_field_map(row)
                source_fields.update({aliases.get(key, key): key for key in row
                                      if aliases.get(key, key) in TEXT_FIELDS})
                if set(source_fields) != set(TEXT_FIELDS):
                    raise InstanceSourceUnavailable('Spell 缺少可核对的说明和光环说明字段')
            return any(SPELL_VALUE_REFERENCE.search(str(row[field] or '')) for field in source_fields.values())

        return {number(row['ID']): {field: row[key] for field, key in source_fields.items()}
                for row in self.rows('Spell', 'enUS', (), relevant)}


@dataclass(frozen=True, order=True)
class Owner:
    kind: str
    instance_id: int
    unit_kind: str
    unit_id: int


@dataclass(frozen=True, order=True)
class Relation:
    owner: Owner
    table: str
    record_id: int
    root_spell: int
    difficulties: tuple
    trigger_records: tuple = ()
    text_references: tuple = ()
    source_digest: str = ''
    section_path: tuple = ()
    difficulty_records: tuple = ()


class InstanceGraph:
    def __init__(self, tables, effects, mdt=(), texts=None):
        self.tables = tables
        self.instances = {}
        self.units = {}
        self.by_map = defaultdict(list)
        self.spells = defaultdict(set)
        self.encounters = {}
        self.section_scopes = {}
        self.section_paths = {}
        maps = tables['Map']
        sections = tables['JournalEncounterSection']
        encounters = tables['JournalEncounter']
        map_difficulties = grouped(tables['MapDifficulty'].values(), 'MapID')
        self.difficulty_names = {ident: label(r.get('Name_lang'), f'难度 #{ident}')
                                 for ident, r in tables['Difficulty'].items()}
        encounter_difficulties = grouped(tables['JournalEncounterXDifficulty'].values(), 'JournalEncounterID')
        section_difficulties = grouped(tables['JournalSectionXDifficulty'].values(), 'JournalEncounterSectionID')
        # 测试构建可能先发布手册的钥石限定，MapDifficulty 仍只有普通、英雄与五人史诗。
        keystone_encounters = {number(r['JournalEncounterID']) for r in tables['JournalEncounterXDifficulty'].values()
                               if number(r['DifficultyID']) == 8}
        keystone_encounters.update(
            number(sections.get(number(r['JournalEncounterSectionID']), {}).get('JournalEncounterID'))
            for r in tables['JournalSectionXDifficulty'].values() if number(r['DifficultyID']) == 8)
        keystone_instances = {number(encounters.get(ident, {}).get('JournalInstanceID'))
                              for ident in keystone_encounters}
        for ident, row in tables['JournalInstance'].items():
            map_id = number(row['MapID'])
            kind = instance_kind(ident, {1: 'dungeon', 2: 'raid'}.get(number(maps.get(map_id, {}).get('InstanceType'))))
            if kind not in KINDS or number(row.get('Flags')) & 2:
                continue
            difficulties = {number(r['DifficultyID']) for r in map_difficulties[map_id]
                            if number(r['DifficultyID']) in self.difficulty_names
                            and number(tables['Difficulty'][number(r['DifficultyID'])].get('Flags', 4))
                            & (4 | 16 | 512)}
            if kind == 'dungeon' and ident in keystone_instances and 8 in self.difficulty_names:
                difficulties.add(8)
            self.by_map[map_id].append(Owner(kind, ident, 'instance', ident))
            name = label(row.get('Name_lang'), f'{KINDS[kind]} #{ident}')
            self.instances[ident] = {
                'id': ident, 'map_id': map_id, 'kind': kind, 'mplus': kind == 'dungeon' and 8 in difficulties,
                'name': RAID_ZONE_CN.get(name) or DUNGEON_CN.get(name, name), 'difficulties': sorted(difficulties),
            }
        for ident, row in encounters.items():
            instance_id = number(row['JournalInstanceID'])
            instance = self.instances.get(instance_id)
            if not instance or number(row.get('Flags')) & 33:
                continue
            owner = Owner(instance['kind'], instance_id, 'boss', ident)
            difficulties = allowed_difficulties(row, encounter_difficulties,
                                                instance['difficulties'], tables['Difficulty'])
            self.encounters[ident] = (owner, difficulties)
            name = label(row.get('Name_lang'), f'首领 #{ident}')
            self.units[owner] = RAID_BOSS_CN.get(name, name)
        active = set()

        def resolve_section(ident):
            if ident in self.section_paths:
                return self.section_paths[ident]
            row = sections.get(ident)
            if row is None or ident in active or len(active) >= 50:
                return ()
            encounter_id = number(row['JournalEncounterID'])
            encounter = self.encounters.get(encounter_id)
            if not encounter:
                return ()
            parent = number(row.get('ParentSectionID'))
            lineage = ()
            if parent:
                if number(sections.get(parent, {}).get('JournalEncounterID')) != encounter_id:
                    return ()
                active.add(ident)
                lineage = resolve_section(parent)
                active.remove(ident)
                if not lineage:
                    return ()
            _, available = encounter
            scope = set(allowed_difficulties(row, section_difficulties, available, tables['Difficulty'])) & set(available)
            if lineage:
                scope.intersection_update(self.section_scopes[parent])
            self.section_scopes[ident] = tuple(sorted(scope))
            self.section_paths[ident] = (*lineage, ident)
            return self.section_paths[ident]

        for ident, row in sections.items():
            encounter = self.encounters.get(number(row['JournalEncounterID']))
            spell = number(row['SpellID'])
            lineage = resolve_section(ident)
            if encounter and lineage:
                owner, available = encounter
                difficulties = self.section_scopes[ident]
                if spell and (difficulties or not available):
                    proof = tuple(sorted(number(r['ID']) for section_id in lineage
                                         for r in section_difficulties[section_id]))
                    self.spells[spell].add(Relation(owner, 'JournalEncounterSection', ident, spell, difficulties,
                                                    section_path=lineage, difficulty_records=proof))
        for row in mdt:
            for instance_owner in self.by_map[row['map_id']]:
                if instance_owner.kind != 'dungeon' or not self.instances[instance_owner.instance_id]['mplus']:
                    continue
                owner = Owner('dungeon', instance_owner.instance_id, 'trash', row['npc_id'])
                self.units[owner] = label(row['name'], f'小怪 #{row["npc_id"]}')
                self.spells[row['spell_id']].add(Relation(
                    owner, 'MDT', row['ability_id'], row['spell_id'], (8,), source_digest=row['source_digest']))
        self.triggers = grouped(effects, 'SpellID')
        self.texts = texts or {}
        self._follow_triggers()

    def _follow_triggers(self):
        pending = deque((spell, relation) for spell, anchors in self.spells.items() for relation in anchors)
        visited = set()
        while pending:
            spell, relation = pending.popleft()
            key = (spell, relation.owner, relation.table, relation.record_id, relation.difficulties)
            if key in visited:
                continue
            visited.add(key)
            self.spells[spell].add(relation)
            for row in self.triggers.get(spell, ()):
                child = number(row['EffectTriggerSpell'])
                difficulty = number(row.get('DifficultyID'))
                if not child or (difficulty and relation.difficulties and difficulty not in relation.difficulties):
                    continue
                pending.append((child, Relation(
                    relation.owner, relation.table, relation.record_id, relation.root_spell,
                    (difficulty,) if difficulty else relation.difficulties,
                    (*relation.trigger_records, number(row['ID'])),
                    relation.text_references, relation.source_digest, relation.section_path, relation.difficulty_records,
                )))
            for field in TEXT_FIELDS:
                text = str(self.texts.get(spell, {}).get(field) or '')
                if not text:
                    continue
                scoped = defaultdict(list)
                for difficulty in relation.difficulties or (0,):
                    for match in SPELL_VALUE_REFERENCE.finditer(difficulty_text(text, difficulty)):
                        child = number(match[2] or match[3])
                        if child and child != spell:
                            scoped[child, match[0]].append(difficulty)
                for (child, reference), difficulties in scoped.items():
                    pending.append((child, Relation(
                        relation.owner, relation.table, relation.record_id, relation.root_spell,
                        tuple(sorted(set(difficulties))) if relation.difficulties else (),
                        relation.trigger_records, (*relation.text_references, (spell, field, reference)),
                        relation.source_digest, relation.section_path, relation.difficulty_records,
                    )))

    def relations(self, table, row):
        if not row:
            return set()
        ident = number(row.get('ID'))
        difficulty = number(row.get('DifficultyID'))
        if table in SPELL_TABLES:
            spell = number(row.get('SpellID'))
            if table in ('Spell', 'SpellName'):
                spell = ident
            return {r for r in self.spells.get(spell, ())
                    if not difficulty or not r.difficulties or difficulty in r.difficulties}
        scope = ()
        if table == 'JournalInstance':
            instance = self.instances.get(ident)
            owners = [Owner(instance['kind'], ident, 'instance', ident)] if instance else []
        elif table == 'MapDifficulty':
            owners = self.by_map.get(number(row.get('MapID')), ())
        else:
            section = row
            if table == 'JournalSectionXDifficulty':
                section = self.tables['JournalEncounterSection'].get(number(row.get('JournalEncounterSectionID')), {})
            encounter = self.encounters.get(ident if table == 'JournalEncounter'
                                            else number(section.get('JournalEncounterID')))
            owners = [encounter[0]] if encounter else []
            if encounter:
                scope = self.section_scopes.get(number(section.get('ID')), encounter[1])
        return {Relation(owner, table, ident, self.spell_id(table, row),
                         (difficulty,) if difficulty else tuple(scope)) for owner in owners}

    def spell_id(self, table, row):
        if table in ('Spell', 'SpellName'):
            return number(row.get('ID'))
        if table == 'JournalSectionXDifficulty':
            section = self.tables['JournalEncounterSection'].get(number(row.get('JournalEncounterSectionID')), {})
            return number(section.get('SpellID'))
        return number(row.get('SpellID'))


def normalize_base(row, table):
    if row is None or table not in JOURNAL_FIELDS:
        return row
    return {k: row[k] for k in ('ID', *JOURNAL_FIELDS[table]) if k in row}


def visible_fields(table, before, after, *, localized=True):
    old = normalize_base(before, table)
    new = normalize_base(after, table)
    if old is None or new is None:
        return [{'field': key, 'before': (old or {}).get(key), 'after': (new or {}).get(key)}
                for key in (old or new or {}) if key != 'ID']
    # 两端都有完整字段时保留字段的新增与移除。
    fields = [*client_baseline_changes(old, new),
              *({'field': key, 'before': value, 'after': None}
                for key, value in old.items() if key != 'ID' and key not in new)]
    return [field for field in fields if localized or not field['field'].endswith('_lang')]


class ReportProjection:
    def __init__(self, channel):
        self.channel = channel
        self.entries = {}
        self.diagnostics = defaultdict(int)

    def add(self, table, before, after, old_graph, new_graph, old_build, new_build, *, fact=None, baseline=None):
        proof = 'build'
        if fact is not None:
            proof = 'previous' if before is not None else 'baseline' if baseline is not None else 'current'
        deleted = fact is not None and after is None
        fields = visible_fields(table, before if before is not None else baseline, after,
                                localized=proof != 'baseline' or table not in JOURNAL_FIELDS)
        if not fields:
            return
        left_row = before if before is not None else baseline
        old_relations = old_graph.relations(table, left_row) if old_graph else set()
        new_relations = new_graph.relations(table, after)
        left_spell = old_graph.spell_id(table, left_row) if old_relations else 0
        right_spell = new_graph.spell_id(table, after) if new_relations else 0
        sides = ((left_spell, old_relations), (right_spell, new_relations))
        direct = {(relation.owner, spell) for spell, relations in sides for relation in relations
                  if relation.root_spell == spell}
        identities = defaultdict(lambda: [set(), set()])
        for index, (spell, relations) in enumerate(sides):
            if not relations:
                continue
            for relation in relations:
                root = spell if (relation.owner, spell) in direct else relation.root_spell or spell
                identities[relation.owner, root, spell][index].add(relation)
        if not identities:
            return
        ident = number((after or left_row)['ID'])
        for (owner, root_spell, spell), (left, right) in identities.items():
            graph = new_graph if right else old_graph
            source_build = new_build if right else old_build
            push = number((fact or {}).get('source', {}).get('push_id'))
            key = (owner, root_spell, table, ident, new_build, push,
                   number((fact or {}).get('source', {}).get('id')), spell)
            row = {
                'table': table, 'id': ident, 'build': new_build, 'previous_build': old_build, 'spell_id': spell,
                'push': push, 'previous_push': number(((fact or {}).get('before_source') or {}).get('push_id'))
                if proof == 'previous' else 0,
                'proof': proof, 'action': ('改动' if before is not None and after is not None else
                                            '新增' if self.channel == 'build' and after is not None else
                                            '移除' if self.channel == 'build' else
                                            '移除记录' if deleted else '本次记录'),
                'fields': [{**item, 'label': FIELD_NAMES.get(item['field'], item['field'])} for item in fields],
                'evidence': {'before_relations': [asdict(r) for r in sorted(left)],
                             'after_relations': [asdict(r) for r in sorted(right)],
                             'before': before, 'after': after, 'client_baseline': baseline, 'hotfix': fact},
            }
            difficulty_ids = self._difficulty_ids(right or left, after or left_row)
            row['difficulty_ids'] = difficulty_ids
            row['difficulties'] = [graph.difficulty_names.get(d, f'难度 #{d}') for d in difficulty_ids]
            row['player_fields'] = [field for field in row['fields'] if field['field'] in READER_FIELDS
                                    and not (field['field'].endswith('_lang') and
                                             any('$' in str(field[side]) for side in ('before', 'after')))]
            if spell and table == 'JournalEncounterSection':
                section = graph.tables['JournalEncounterSection'].get(ident) or (after if right else left_row)
                row['section_name'] = label(section.get('Title_lang'), '')
            self.entries[key] = (graph, source_build, row)

    @staticmethod
    def _difficulty_ids(relations, row):
        explicit = number(row.get('DifficultyID'))
        ids = {explicit} if explicit else {d for relation in relations for d in relation.difficulties}
        return sorted(ids)

    def document(self, branch, coordinate, sources, *, source_url=''):
        needed = defaultdict(set)
        for (owner, spell, *_), (_, build, row) in self.entries.items():
            if spell:
                needed[build].add(spell)
            if row['spell_id']:
                needed[build].add(row['spell_id'])
        names = {build: sources[build].names(ids) for build, ids in needed.items()}
        instances = {}
        for (owner, spell, *identity), (graph, build, row) in sorted(self.entries.items()):
            instance = instances.setdefault((owner.kind, owner.instance_id),
                                            {**graph.instances[owner.instance_id], 'units': {}})
            unit = instance['units'].setdefault((owner.unit_kind, owner.unit_id), {
                'id': owner.unit_id, 'kind': owner.unit_kind,
                'name': graph.units.get(owner, '副本机制与难度'), 'spells': {},
            })
            original = accepted_source_name(names.get(build, {}).get(spell))
            display = spell_display_name(branch, build, spell, original)
            entry = unit['spells'].setdefault(spell, {
                'id': spell, 'name': display or (f'法术 #{spell}' if spell else '机制与关系'),
                'name_original': original, 'name_build': build, 'records': [],
            })
            record_name = accepted_source_name(names.get(build, {}).get(row['spell_id']))
            entry['records'].append({
                **row, 'spell_name_original': record_name,
                'spell_name': spell_display_name(branch, build, row['spell_id'], record_name),
            })
        output = list(instances.values())
        for instance in output:
            instance['units'] = list(instance['units'].values())
            for unit in instance['units']:
                unit['spells'] = list(unit['spells'].values())
        return {
            'channel': self.channel, 'branch': branch, 'coordinate': coordinate, 'source_url': source_url,
            'instances': output, **instance_summary(output), 'diagnostics': dict(self.diagnostics),
            'sources': {build: source.source.manifest for build, source in sources.items()},
        }


def instance_summary(instances):
    """按报告内的归属重新去重。一个来源可关联多个首领，热修不同推送不能合并。"""
    search, bosses, skills, records = set(), set(), set(), set()
    for instance in instances:
        search.update((instance['name'], str(instance['id'])))
        for unit in instance['units']:
            search.update((unit['name'], str(unit['id'])))
            if unit['kind'] == 'boss':
                bosses.add((instance['id'], unit['id']))
            for spell in unit['spells']:
                search.update((spell['name'], spell.get('name_original')))
                if spell['id']:
                    skills.add(spell['id'])
                    search.add(str(spell['id']))
                for row in spell['records']:
                    search.update((str(row['id']), row.get('spell_name'), row.get('spell_name_original')))
                    if row.get('spell_id'):
                        search.add(str(row['spell_id']))
                    hotfix = row['evidence'].get('hotfix') or {}
                    source = hotfix.get('source') or {}
                    records.add((row['table'], row['id'], row['build'], row['push'], number(source.get('id'))))
    return {
        'instance_count': len(instances), 'boss_count': len(bosses),
        'record_count': len(records), 'skill_count': len(skills),
        'search_text': ' ' + ' '.join(sorted(filter(None, search))) + ' ',
    }


def rows_by_change(old, new):
    for ident in sorted(old.keys() | new.keys()):
        before, after = old.get(ident), new.get(ident)
        if before != after:
            yield before, after


def get_hotfix_facts(report):
    if not report.collection_complete:
        raise InstanceSourceUnavailable('原热修报告尚未完成')
    try:
        facts = json.loads(report.source_facts_json)
    except (TypeError, ValueError) as exc:
        raise InstanceSourceUnavailable('原热修事实无法读取') from exc
    if not isinstance(facts, list) or not facts or len(facts) != report.entry_count:
        raise InstanceSourceUnavailable('原热修事实条数与已发布报告不符')
    seen = set()
    coordinates = set()
    for fact in facts:
        source = fact.get('source') if isinstance(fact, dict) else None
        if not isinstance(source, dict):
            raise InstanceSourceUnavailable('原热修事实缺少来源身份')
        ident = number(source.get('id'))
        coordinate = (number(source.get('push_id')), str(source.get('build') or ''),
                      str(source.get('table_name') or '').lower(), number(source.get('record_id')))
        if not ident or ident in seen or coordinate in coordinates or not all(coordinate):
            raise InstanceSourceUnavailable('原热修事实缺少唯一来源 ID')
        after = fact.get('after')
        if fact.get('after_verified') and (not isinstance(after, dict) or number(after.get('ID')) != coordinate[3]):
            raise InstanceSourceUnavailable('原热修解码字段的物理记录 ID 不符')
        seen.add(ident)
        coordinates.add(coordinate)
    return facts


def hotfix_build(fact, report):
    source = fact['source']
    short = str(source.get('build') or '')
    version = str(fact.get('source_build') or '')
    if not version and short == report.build_str.rsplit('.', 1)[-1]:
        version = report.build_str
    if (not BUILD.fullmatch(version) or short not in (version, version.rsplit('.', 1)[-1])
            or number(source.get('region_id')) != report.region_id
            or str(source.get('locale') or '') != report.locale
            or not (report.from_push < number(source.get('push_id')) <= report.to_push)):
        raise InstanceSourceUnavailable('原热修记录的地区、语种、构建或 push 身份无法核对')
    return version


def hotfix_previous(fact, build):
    previous = fact.get('before')
    origin = fact.get('before_source') or {}
    current = fact['source']
    if (not fact.get('before_verified') or not isinstance(previous, dict)
            or fact.get('before_source_build') != build
            or str(origin.get('build')) not in (build, build.rsplit('.', 1)[-1])
            or number(previous.get('ID')) != number(current['record_id'])
            or any(origin.get(key) != current.get(key) for key in ('table_name', 'record_id', 'region_id', 'locale'))
            or not 0 < number(origin.get('push_id')) < number(current['push_id'])):
        return None
    return previous


def build_projection(event, source_factory, changed_tables, diff_rows):
    old_build, new_build = event.from_build, event.to_build
    changed = {str(table).lower() for table in changed_tables}
    result = ReportProjection('build')
    coordinate = {'from_build': old_build, 'to_build': new_build, 'event_id': event.pk}
    if old_build == new_build or not changed.intersection(TABLE_NAMES):
        return result.document(event.branch, coordinate, {}, source_url=event.wago_diff_url)
    sources = {build: source_factory(event.branch, build) for build in (old_build, new_build)}
    graphs = {build: InstanceGraph(source.journal(), source.effects(), mdt_relations(event.branch, build),
                                   source.spell_references())
              for build, source in sources.items()}
    old, new = graphs[old_build], graphs[new_build]
    for table in JOURNAL_FIELDS:
        for before, after in rows_by_change(old.tables[table], new.tables[table]):
            result.add(table, before, after, old, new, old_build, new_build)
    for table in SPELL_TABLES:
        if table.lower() not in changed:
            continue
        for row in diff_rows(table, sources[old_build], sources[new_build], old, new):
            action = row['Action']
            before = row.get('oldData') if action == 'changed' else None
            after = {key: value for key, value in row.items() if key not in ('oldData', 'Action')}
            if action == 'removed':
                before, after = after, None
            if action not in ('added', 'removed', 'changed') or (action == 'changed' and not isinstance(before, dict)):
                raise InstanceSourceUnavailable(f'{table} 差分缺少记录状态或旧值')
            if before is not None and not number(before.get('ID')):
                before = {**before, 'ID': after['ID']}
            result.add(table, before, after, old, new, old_build, new_build)
    return result.document(event.branch, coordinate, sources, source_url=event.wago_diff_url)


def _overlay(tables, effects, updates):
    tables = tables.copy()
    for table, rows in updates.items():
        if table in tables:
            original = tables[table]
            tables[table] = {ident: row for ident, row in original.items() if ident not in rows}
            for ident, row in rows.items():
                if row is None:
                    continue
                base = original.get(ident, {})
                known_labels = {key: value for key, value in base.items() if key in ('Name_lang', 'Title_lang')
                                and (not row.get(key) or CHINESE.search(str(value))
                                     and not CHINESE.search(str(row[key])))}
                tables[table][ident] = {**base, **row, **known_labels}
    if 'SpellEffect' in updates:
        effects = [row for row in effects if number(row['ID']) not in updates['SpellEffect']]
        effects.extend(row for row in updates['SpellEffect'].values()
                       if row and number(row.get('EffectTriggerSpell')))
    return tables, effects


def hotfix_projection(report, source_factory):
    result = ReportProjection('hotfix')
    by_build = defaultdict(list)
    for fact in get_hotfix_facts(report):
        table = TABLE_NAMES.get(str(fact['source'].get('table_name') or '').lower())
        if table:
            by_build[hotfix_build(fact, report)].append((table, fact))
        else:
            result.diagnostics['unsupported_table'] += 1
    sources = {}
    for build, facts in sorted(by_build.items()):
        source = sources[build] = source_factory(report.branch, build)
        effect_ids = {number(fact['source']['record_id']) for table, fact in facts if table == 'SpellEffect'}
        tables, effects = source.journal(), source.effects(effect_ids)
        texts = source.spell_references()
        client_tables = {**tables, 'SpellEffect': by_id(effects)}
        mdt = mdt_relations(report.branch, build)
        graph = InstanceGraph(tables, effects, mdt, texts)
        pushes = defaultdict(list)
        decoded = defaultdict(set)
        for table, fact in facts:
            pushes[number(fact['source']['push_id'])].append((table, fact))
            if table in ('SpellMisc', 'SpellTargetRestrictions'):
                decoded[table].add(number(fact['source']['record_id']))
        for table, ids in decoded.items():
            client_tables[table] = by_id(source.rows(
                table, 'enUS', ('SpellID',), lambda row: number(row['ID']) in ids))
        for rows in (pushes[push] for push in sorted(pushes)):
            updates = defaultdict(dict)
            for table, fact in rows:
                ident = number(fact['source']['record_id'])
                after = fact.get('after')
                if not fact.get('after_verified') or not isinstance(after, dict):
                    status = number(fact['source'].get('status'))
                    if status == 2:
                        updates[table][ident] = None
                    elif status in (3, 4):
                        result.diagnostics['status_only'] += 1
                    else:
                        result.diagnostics['undecoded'] += 1
                        raise InstanceSourceUnavailable(f'{build} {table} #{ident} 热修字段尚未解析')
                    continue
                if table in tables or table in ('SpellEffect', 'Spell'):
                    updates[table][ident] = after
            if updates:
                tables, effects = _overlay(tables, effects, updates)
                if 'Spell' in updates:
                    texts = {**{ident: text for ident, text in texts.items() if ident not in updates['Spell']},
                             **{ident: text for ident, text in updates['Spell'].items() if text}}
                new_graph = InstanceGraph(tables, effects, mdt, texts)
            else:
                new_graph = graph
            for table, fact in rows:
                after = fact.get('after')
                ident = number(fact['source']['record_id'])
                deleted = number(fact['source'].get('status')) == 2
                if deleted:
                    after = None
                elif not fact.get('after_verified') or not isinstance(after, dict):
                    continue
                before = hotfix_previous(fact, build)
                baseline = fact.get('client_baseline')
                if not isinstance(baseline, dict) or number(baseline.get('ID')) != ident:
                    baseline = client_tables.get(table, {}).get(ident)
                if not graph.relations(table, before if before is not None else baseline) and not new_graph.relations(table, after):
                    result.diagnostics['unattributed'] += 1
                    continue
                result.add(table, before, after, graph, new_graph,
                           build, build, fact=fact, baseline=baseline)
            graph = new_graph
    coordinate = {'report_id': report.pk, 'region_id': report.region_id, 'locale': report.locale,
                  'from_push': report.from_push, 'to_push': report.to_push, 'to_build': report.build_str}
    return result.document(report.branch, coordinate, sources, source_url=report.wago_url)


def mdt_relations(branch, build):
    """只取经客户端版本核验、带来源摘要的同构建 MDT 关系。"""
    from botend.models import MythicDungeonAbility
    from botend.mythic_planner.spell_tooltips import parse_full_build

    # 现有 MDT 客户端资料导入只收正式服的受审核数据集。没有分支证明的 PTR 包不接入。
    if branch != 'wow':
        return []
    version, build_number = parse_full_build(build)
    metadata = 'enemy__dungeon__data_version__metadata'
    versions = 'enemy__dungeon__data_version__metadata__spell_snapshot__client_tooltips'
    queryset = MythicDungeonAbility.objects.filter(
        is_active=True, enemy__is_active=True, enemy__is_boss=False, enemy__npc_id__gt=0, spell_id__gt=0,
        metadata__source='MythicDungeonTools',
        enemy__dungeon__data_version__game_version=build,
        enemy__dungeon__data_version__source_name='MythicDungeonTools',
        **{f'{versions}__client_version': version, f'{versions}__client_build': build_number},
    ).values('id', 'spell_id', 'enemy__npc_id', 'enemy__name_zh', 'enemy__dungeon__map_id',
             f'{versions}__manifest_hash', f'{versions}__client_locale', f'{metadata}__source_digest')
    result = []
    for row in queryset:
        source_digest = str(row[f'{metadata}__source_digest'] or '')
        if (row[f'{versions}__client_locale'] != 'zhCN'
                or not re.fullmatch(r'[0-9a-f]{64}', source_digest)
                or not re.fullmatch(r'[0-9a-f]{64}', str(row[f'{versions}__manifest_hash'] or ''))):
            continue
        result.append({'map_id': row['enemy__dungeon__map_id'], 'npc_id': row['enemy__npc_id'],
                       'ability_id': row['id'], 'spell_id': row['spell_id'], 'name': row['enemy__name_zh'],
                       'source_digest': source_digest})
    return result

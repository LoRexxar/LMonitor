"""用同一 PTR 构建的天赋、基础技能和法术效果收窄已审职业应对规则。"""
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

from django.conf import settings
from django.db import transaction

from botend.constants.wow import specialization_catalog
from botend.models import WowTalentVersion
from botend.services.wow_instance_changes import InstanceSource
from botend.wow.talents.grants import PTR_VISIBILITY_REVISION
from botend.wow.talents.metadata import AUTHORITATIVE_TALENT_SOURCES
from .client_data import checksum, rows
from .remedies import ACTIONS
from .player_dispels import REVIEWED

CLASS_IDS = ('', 'Warrior', 'Paladin', 'Hunter', 'Rogue', 'Priest', 'DeathKnight',
             'Shaman', 'Mage', 'Warlock', 'Monk', 'Druid', 'DemonHunter', 'Evoker')
IDS = {a['id'] for a in ACTIONS} | {t['id'] for a in ACTIONS for t in a['talents']}
DISPELS = {1: '魔法', 2: '诅咒', 3: '疾病', 4: '中毒', 9: '激怒', 11: '流血'}


def read_table(build, table, offline, *, field=None, ids=None, locale='zhCN'):
    cache = Path(settings.BASE_DIR) / '.cache'
    key = table if locale == 'zhCN' else table + '.' + locale
    select = (lambda row: int(row[field]) in ids) if field else None
    if locale == 'zhCN':
        for slot in (cache / 'wow_data_updates' / 'ptr').glob('*/source'):
            path = slot / build / locale / (key + '.csv')
            manifest = path.with_suffix('.csv.manifest.json')
            if not path.is_file() or not manifest.is_file():
                continue
            meta = json.loads(manifest.read_bytes())
            if (meta.get('identity') == dict(branch='ptr', build=build, table=table, locale=locale)
                    and meta.get('sha256') == checksum(path)):
                return [r for r in rows(path) if not select or select(r)]
    source = InstanceSource('wowxptr', build, cache / 'wago-instance-changes' / 'wowxptr', offline=offline)
    return source.rows(table, locale, row_filter=select)


def player_tables(build, offline):
    data = {}
    for name in ('Spell', 'SpellName', 'SpellEffect', 'SpellMisc', 'TraitDefinition',
                 'SpecializationSpells', 'SkillLineAbility'):
        field = {'SkillLineAbility': 'Spell', 'Spell': 'ID', 'SpellName': 'ID'}.get(name, 'SpellID')
        data[name] = read_table(build, name, offline, field=field, ids=IDS,
                                locale='enUS' if name in ('SkillLineAbility', 'SpecializationSpells') else 'zhCN')
    defs = {int(r['ID']) for r in data['TraitDefinition']}
    data['TraitNodeEntry'] = read_table(build, 'TraitNodeEntry', offline, field='TraitDefinitionID', ids=defs)
    data['TraitNodeXTraitNodeEntry'] = read_table(build, 'TraitNodeXTraitNodeEntry', offline,
                                                   field='TraitNodeEntryID', ids={int(r['ID']) for r in data['TraitNodeEntry']})
    for name in ('ChrSpecialization', 'SkillLine'):
        data[name] = read_table(build, name, offline, locale='enUS')
    return data


def talent_access(tables, nodes, grants):
    definitions = {int(r['ID']): int(r['SpellID']) for r in tables['TraitDefinition']}
    entries = {int(r['ID']): definitions[int(r['TraitDefinitionID'])] for r in tables['TraitNodeEntry']
               if int(r['TraitDefinitionID']) in definitions}
    specs = {(s['class_name'], s['spec_name']): str(s['spec_id']) for s in specialization_catalog()}
    physical = {(int(r['TraitNodeID']), int(r['TraitNodeEntryID'])) for r in tables['TraitNodeXTraitNodeEntry']}
    access = defaultdict(set)
    for row in nodes:
        spec = specs.get((row['class_name'], row['spec_name']))
        entry = row['node_id']
        if not spec or entry not in entries or (row['talent_id'], entry) not in physical:
            continue
        if row['talent_id'] in grants['hidden_spec_nodes'][spec]:
            continue
        access[int(spec)].add(entries[entry])
    return access


def base_access(tables, specs):
    access = defaultdict(set)
    owners = {int(r['ID']): int(r['ClassID']) for r in tables['ChrSpecialization']}
    cunning = {int(r['ID']) for r in tables['ChrSpecialization'] if int(r['ClassID']) == 0
               and int(r['PetTalentType']) == 2 and r['Name_lang'] == 'Cunning'}
    for row in tables['SpecializationSpells']:
        spec = int(row['SpecID'])
        if spec in specs and owners.get(spec) == CLASS_IDS.index(specs[spec]['class_name']):
            access[spec].add(int(row['SpellID']))
        elif spec in cunning and int(row['SpellID']) == 53271:
            for key, info in specs.items():
                if info['class_name'] == 'Hunter':
                    access[key].add(53271)
    lines = {int(r['ID']): r['DisplayName_lang'].replace(' ', '') for r in tables['SkillLine']
             if int(r['CategoryID']) == 7}
    for row in tables['SkillLineAbility']:
        mask = int(row['ClassMask'])
        if mask < 0 or int(row['AcquireMethod']) not in (2, 4):
            continue
        for spec, info in specs.items():
            owner = CLASS_IDS.index(info['class_name'])
            line = lines.get(int(row['SkillLine']))
            pet = (info['class_name'] == 'Warlock' and
                   (int(row['Spell']), line) in ((89808, 'Pet-Imp'), (19505, 'Pet-Felhunter')))
            if (owners.get(spec) == owner and mask in (0, 1 << (owner - 1))
                    and (line == info['class_name'] or pet)):
                access[spec].add(int(row['Spell']))
    return access


def signatures_for(names, spells, effects, misc):
    # 不比较记录号、系数和说明标点。保留能力类型、目标、触发、天赋掩码和正文机制词。
    fields = ('Effect', 'EffectAura', 'EffectMechanic', 'EffectMiscValue_0', 'EffectMiscValue_1',
              'ImplicitTarget_0', 'ImplicitTarget_1', 'EffectTriggerSpell', 'EffectAttributes',
              'EffectSpellClassMask_0', 'EffectSpellClassMask_1', 'EffectSpellClassMask_2', 'EffectSpellClassMask_3')
    result = {}
    for sid in IDS:
        if sid in misc and sid in spells and names.get(sid) and effects[sid]:
            # 直接驱散的零值槽可能依赖强化天赋。只比较是否启用，保留槽位，忽略无关数值。
            mechanics = sorted(tuple(int(row[k]) for k in fields) + (
                int(row['EffectIndex']), int(row['Effect']) == 38 and float(row['EffectBasePointsF']) > 0,
            ) for row in effects[sid])
            description = re.sub(r'[\W\d_]+', '', spells[sid]['Description_lang'])
            payload = [names[sid], description, misc[sid], mechanics]
            result[str(sid)] = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return result


def derive_catalog(build, tables, nodes, grants):
    specs = {s['spec_id']: s for s in specialization_catalog()}
    talents = talent_access(tables, nodes, grants)
    bases = base_access(tables, specs)
    names = {int(r['ID']): r['Name_lang'] for r in tables['SpellName']}
    spells = {int(r['ID']): r for r in tables['Spell']}
    effects, icons, misc = defaultdict(list), {}, {}
    for row in tables['SpellMisc']:
        if int(row['DifficultyID']) == 0 and int(row['SpellIconFileDataID']) > 0:
            misc[int(row['SpellID'])] = {k: v for k, v in row.items() if k.startswith('Attributes_') or k == 'SchoolMask'}
            icons[int(row['SpellID'])] = int(row['SpellIconFileDataID'])
    for row in tables['SpellEffect']:
        if int(row['DifficultyID']) == 0 and int(row['Effect']):
            effects[int(row['SpellID'])].append(row)
    signatures = signatures_for(names, spells, effects, misc)
    # 复合联动仅在已核对的技能和天赋语义均未改变时沿用。效果变化只承认入口自身的直接驱散。
    actions = []
    for row in ACTIONS:
        sid = row['id']
        required = {t['id'] for t in row['talents']}
        keys = {str(i) for i in required | {sid}}
        if sid not in icons or not keys.issubset(signatures):
            continue
        learned = (sid == 48020 and 268358 in required and
                   '$@spellname48020' in spells[268358]['Description_lang'])
        available = [s['spec_label'] for spec, s in specs.items() if s['class_label'] == row['player']
                     and (not row['specs'] or s['spec_label'] in row['specs'])
                     and required <= talents[spec] and (learned or sid in talents[spec] or sid in bases[spec])]
        if not available:
            continue
        kinds = row['kinds']
        if any(REVIEWED.get(k) != signatures[k] for k in keys):
            proven = {DISPELS.get(int(r['EffectMiscValue_0'])) for r in effects[sid]
                      if int(r['Effect']) == 38 and float(r['EffectBasePointsF']) > 0 and int(r['ImplicitTarget_0']) in (
                          (6,) if row['target'] == '敌方' else (21, 25) if row['target'] == '队友' else (1,))}
            kinds = [k for k in kinds if k in proven]
            if not kinds or required - {sid} or names[sid] != row['name']:
                continue
            row = dict(row, note='')
        actions.append(dict(row, specs=available, kinds=kinds))
    return dict(version=build, actions=actions, icons={str(a['id']): icons[a['id']] for a in actions},
                checked=len(signatures))


def refresh_players(*, offline=False):
    from .storage import current_build
    build = current_build()
    if not build:
        return
    version = WowTalentVersion.objects.filter(branch='ptr', current_build=build.pk,
                                               status='active', is_active=True).first()
    if not version:
        return {'待同版天赋': True}
    grants = version.granted_entries_json
    if (grants.get('build') != build.pk or grants.get('visibility_revision') != PTR_VISIBILITY_REVISION
            or not all(str(s['spec_id']) in grants.get('specs', {}) and
                       str(s['spec_id']) in grants.get('hidden_spec_nodes', {}) for s in specialization_catalog())):
        return {'待同版天赋': True}
    marker = [version.pk, version.updated_at.isoformat()]
    if build.sources.get('remedies', {}).get('talent') == marker:
        return {'unchanged': True}
    tables = player_tables(build.pk, offline)
    nodes = version.nodes.filter(source__in=AUTHORITATIVE_TALENT_SOURCES).exclude(
        tree_type='hero_anchor').values('class_name', 'spec_name', 'node_id', 'talent_id')
    catalog = derive_catalog(build.pk, tables, nodes, grants)
    if not catalog['actions']:
        raise ValueError('没有可核实的职业规则')
    with transaction.atomic():
        active = current_build()
        if not active or active.pk != build.pk or not WowTalentVersion.objects.filter(
                pk=version.pk, updated_at=version.updated_at, is_active=True).exists():
            raise ValueError('职业资料已变化')
        active = type(build).objects.select_for_update().get(pk=active.pk)
        active.sources['remedies'] = dict(catalog, talent=marker)
        active.save(update_fields=['sources'])
    return {'已核规则': len(catalog['actions'])}

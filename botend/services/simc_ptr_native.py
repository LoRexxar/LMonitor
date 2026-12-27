"""从目标 PTR SimC 读取实际选择和装备，小测与初始化分开。"""

import csv
import json
from collections import Counter, defaultdict
from hashlib import file_digest
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from botend.constants.wow import SPEC_IDENTITY_MAP
from botend.services.simc_apl.ast import ActionAssignment, ActionEntry, BinaryExpression, CallExpression, IdentifierExpression, Option, UnaryExpression
from botend.services.simc_apl.parser import parse
from botend.services.simc_apl.semantic import analyze
from botend.services.simc_hero_talents import _simc_spec_identity
from botend.services.simc_player_config import EQUIPMENT_SLOT_ALIASES, EQUIPMENT_SLOTS, SUPPORTED_ACTORS, _parse_line
from botend.wow.talents.build_code import TalentBuildCodeDecoder, TalentBuildCodeEncoder, _build_node_key
from botend.wow.talents.grants import DB2_GRANT_TABLES, derive_granted_entries, derive_hidden_spec_nodes


TREE_OPTIONS = {1: 'class_talents', 2: 'spec_talents', 3: 'hero_talents'}
RANK_LINE = re.compile(r'adding .*? talent .*?\(node=(\d+) entry=(\d+) rank=(\d+)/(\d+)\)')
EFFECT_RANK_LINE = re.compile(r'\btrait_node_entry_id=(\d+)\) rank (\d+)\b')
GRANT_LINE = re.compile(r'granted free .*? talent .*?\(node=\d+ entry=(\d+)\)')
ACTIVATION_LINE = re.compile(r'activating sub tree .*?\(id=(\d+)\)')
BUILD_LINE = re.compile(r'World of Warcraft\s+(12\.2\.\d+\.\d+)\s+PTR\b', re.I)
SET_LINE = re.compile(r'^# set_bonus=(?:name=([a-z0-9_]+),pc=4,|([a-z0-9_]+)_4pc=1$)', re.M)
TALENT_EXPRESSION = re.compile(r'talent\.([a-z0-9_]+)(?:\.(enabled|disabled|rank))?\Z', re.I)
MISSING_TALENT = re.compile(r"\bTalent '([a-z0-9_]+)' not found\.")
MISSING_BUFF = re.compile(r"\bBuff '([a-z0-9_]+)' not found\.")
CHOICE_NODE_ERROR = re.compile(r'\bNode (\d+) is not a choice node but has index selection\.')


def missing_talent_token(output):
    match = MISSING_TALENT.search(output)
    return match[1] if match else None


def missing_buff_token(output):
    match = MISSING_BUFF.search(output)
    return match[1] if match else None


def incompatible_choice_node(output):
    match = CHOICE_NODE_ERROR.search(output)
    return int(match[1]) if match else None


def _spec_id(spec):
    return next((ident for ident, pair in SPEC_IDENTITY_MAP.items() if pair == _simc_spec_identity(spec)), None)


def _actual_ranks(ids, output, catalog, node_entries, tiered_nodes=()):
    known = {int(entry): (int(node), int(rank)) for node, entry, rank, _ in RANK_LINE.findall(output)}
    effect_ranks = {int(entry): int(rank) for entry, rank in EFFECT_RANK_LINE.findall(output)}
    grants = {int(entry) for entry in GRANT_LINE.findall(output)}
    selected_per_node = Counter(node_entries.get(entry) for entry in ids)
    ranks = {}
    for entry in ids:
        cap = catalog[entry]['max_ranks']
        node, rank = known.get(entry, (None, 1 if entry in grants else None))
        if node is not None and entry in node_entries and node != node_entries[entry]:
            raise ValueError(f'原生选点与执行构建 TraitNode 不符：Entry {entry}')
        # 顶峰节点分配后才打印剩余点数。导出已选条目及确切上限为 1 时可确定其实际阶数。
        tiered_node = node or node_entries.get(entry)
        if tiered_node in tiered_nodes:
            rank = effect_ranks.get(entry, 1 if cap == 1 and selected_per_node[tiered_node] > 1 else None)
        else:
            rank = effect_ranks.get(entry, rank)
        if rank == 0:
            continue
        if rank is None or not 0 < rank <= cap:
            raise ValueError(f'原生输出缺少可核选点阶数：Entry {entry}')
        ranks[entry] = rank
    return ranks, grants


def _activated_hero(spec, data, output):
    actors = [row for row in data.get('actors', ()) if row.get('spec_id') == _spec_id(spec)]
    if len(actors) != 1:
        raise ValueError('原生 SimC 载入的专精与目标不符')
    actor = actors[0]
    active = set(map(int, ACTIVATION_LINE.findall(output)))
    if len(active) != 1 or not active.issubset(set(actor.get('valid_hero_subtree_ids') or ())):
        raise ValueError('原生日志未证实唯一激活的本专精英雄树')
    return actor, active.pop()


def read_native_talent_selection(spec, data, output, catalog, node_entries, tiered_nodes=(), known_grants=()):
    actor, hero = _activated_hero(spec, data, output)
    ids = set(actor.get('selected_trait_ids') or ())
    if not ids or ids - catalog.keys():
        raise ValueError('原生 SimC 未回读完整天赋选择')
    points = {entry for entry in ids if catalog[entry]['tree_index'] in TREE_OPTIONS}
    ranks, grants = _actual_ranks(points, output, catalog, node_entries, tiered_nodes)
    grants.update(entry for entry in ranks if actor['spec_id'] in catalog[entry].get('starter_spec_ids', ()))
    grants.update(ranks.keys() & set(known_grants))
    outside = {entry for entry in ranks if catalog[entry]['tree_index'] == 3 and catalog[entry]['subtree_id'] != hero}
    if outside - grants or not any(catalog[entry]['tree_index'] == 3 for entry in ranks.keys() - outside):
        raise ValueError('原生选点与激活英雄树不一致')
    return {'hero_id': hero, 'ranks': {entry: rank for entry, rank in ranks.items() if entry not in outside},
            'grants': grants - outside, 'inactive_hero_grants': sorted(outside),
            'valid_hero_ids': actor['valid_hero_subtree_ids']}


def _gear_lines(source):
    gear = {}
    last = None
    for line in source.splitlines():
        if line.startswith('# '):
            level = re.search(r'(?:^|[, ])ilevel=(\d+)(?:,|$)', line[2:])
            if last and level and gear[last]['ilevel'] is None:
                gear[last]['ilevel'] = int(level[1])
            last = None
            continue
        key, _, opts = _parse_line(line)
        slot = EQUIPMENT_SLOT_ALIASES.get(key, key)
        last = None
        if slot in EQUIPMENT_SLOTS and slot not in {'shirt', 'tabard'} and opts.get('id', '').isdigit():
            last = slot
            level = opts.get('ilevel', '')
            gear[slot] = {'id': int(opts['id']), 'ilevel': int(level) if level.isdigit() else None}
    return gear


def _equipment_actor(equipment):
    fields = {key: value for line in equipment.splitlines() for key, value, _ in [_parse_line(line)]}
    class_name = next((name for name in fields if name in SUPPORTED_ACTORS), '')
    if not class_name or not fields.get('spec'):
        raise ValueError('配置缺少唯一玩家及专精身份')
    return class_name, fields[class_name].strip('"'), fields['spec']


def _select_json_gear_actor(equipment, actors):
    class_name, actor_name, spec = _equipment_actor(equipment)

    def compact(value):
        return re.sub(r'[^a-z0-9]', '', value.lower())

    labels = {compact(spec + class_name), compact(class_name + spec), compact(spec)}
    matches = [row for row in actors if row.get('name') == actor_name
               and compact(row.get('specialization') or '') in labels]
    if len(matches) != 1:
        raise ValueError('原生装备回读没有匹配名称及专精的唯一玩家')
    return matches[0]


def observed_selection(spec, code, nodes):
    if not TalentBuildCodeDecoder.matches_spec(code, *_simc_spec_identity(spec)):
        raise ValueError('天赋串头部与目标专精不符')
    states = TalentBuildCodeDecoder.decode_node_states(code, nodes)
    subtrees = {n['db2_subtree_id'] for n in nodes if n.get('tree_type') == 'hero' and n.get('db2_subtree_id')}
    active = TalentBuildCodeEncoder.selected_hero_subtree(nodes, states, subtrees)
    hero_ids = {n['db2_subtree_id'] for n in nodes if n.get('tree_type') == 'hero'
                and n.get('db2_subtree_id') and states.get(_build_node_key(n), {}).get('purchased')}
    if active:
        hero_ids.add(active)
    if len(hero_ids) != 1:
        raise ValueError('观测构建未解析出唯一英雄天赋树')
    entries = {}
    for node in nodes:
        state = states.get(_build_node_key(node))
        if not state:
            continue
        # 未启用的另一树也可能携带赠送位，该位不计入实际选点。
        if (node.get('tree_type') == 'hero' and node.get('db2_subtree_id')
                and node['db2_subtree_id'] not in hero_ids and state.get('purchased') is False):
            continue
        options = node.get('choice_options') or ()
        apex = node.get('apex_entries') or ()
        if node.get('tree_type') == 'hero_anchor' and not apex:
            continue
        remaining = state['points']
        if state['is_choice_node']:
            index = state['choice_selection']
            if apex or index >= len(options):
                raise ValueError('观测构建的选择节点无法解析')
            selected = (options[index],)
        else:
            selected = apex or (node,)
            if options and not apex:
                # 跨节点共享同一条目的别名，只有当前节点的唯一记录可用。
                selected = [o for o in options if o.get('node_id') == node.get('node_id')]
                ids = {o.get('talent_id') for o in options}
                if len(selected) != 1 or len(ids) != 1 or not selected[0].get('talent_id'):
                    raise ValueError('观测构建缺少选择节点选项')
        for option in selected:
            if not remaining:
                break
            entry = option.get('node_id')
            if not entry or entry in entries:
                raise ValueError('观测构建存在缺失或重复的天赋条目')
            rank = min(remaining, option.get('max_points') or 1)
            entries[entry] = rank
            remaining -= rank
        if remaining:
            raise ValueError('观测构建的选点超过条目上限')
    if not entries:
        raise ValueError('观测构建未解析出唯一英雄天赋树')
    return next(iter(hero_ids)), entries


def check_native_parents(ranks, grants, catalog, node_entries, edges):
    """每个非赠送节点至少连到一个已点满的父节点，选择项按物理节点合并。"""
    full = {node_entries[e] for e, rank in ranks.items()
            if e in node_entries and rank >= catalog[e]['max_ranks']}
    for entry in ranks.keys() - grants:
        node = node_entries.get(entry)
        required = edges.get(node)
        if required and required.isdisjoint(full):
            raise ValueError(f'天赋节点 {node} 缺少前置节点 {sorted(required)}')


def check_observed_parents(entries, nodes):
    """仅核可解析的观测连线，执行构建另按 TraitEdge 校验。"""
    owners, catalog, edges, grants = {}, {}, {}, set()
    for node in nodes:
        ident = node.get('talent_id')
        if not ident or node.get('tree_type') == 'hero_anchor':
            continue
        for option in node.get('choice_options') or (node,):
            entry = option.get('node_id')
            if entry:
                owners[entry] = ident
                catalog[entry] = {'max_ranks': option.get('max_points') or 1}
                if option.get('granted'):
                    grants.add(entry)
        for alias in node.get('node_aliases') or ():
            owners[alias] = ident
            catalog[alias] = {'max_ranks': node.get('max_points') or 1}
    for node in nodes:
        parents = node.get('parents')
        if parents and node.get('talent_id') and all(e in owners for e in parents):
            edges[node['talent_id']] = {owners[e] for e in parents}
    check_native_parents(entries, grants, catalog, owners, edges)


def selection_matches(actual, hero, expected):
    ranks = actual['ranks']
    return (actual['hero_id'] == hero and all(ranks.get(entry) == rank for entry, rank in expected.items())
            and ranks.keys() - expected.keys() <= actual['grants'])


def _replace_identifiers(content, replacements):
    edits = defaultdict(list)
    substitutions = {}
    for identifier, position, value in replacements:
        line, column = position.start.line - 1, position.start.column - 1
        edits[line].append((column, column + len(identifier), str(value)))
        substitutions[identifier] = value
    if not edits:
        return content, {}
    lines = content.splitlines(keepends=True)
    for line, ranges in edits.items():
        for start, end, value in sorted(set(ranges), reverse=True):
            lines[line] = lines[line][:start] + value + lines[line][end:]
    return ''.join(lines), substitutions


def resolve_absent_talent_conditions(spec, content, catalog, rejected_token):
    """只绑定原生解析已拒绝且执行目录确实缺失的天赋条件。"""
    if not rejected_token:
        return content, {}
    ident = _spec_id(spec)
    classes = {row['class_id'] for row in catalog.values() if ident in row['spec_ids']}
    if len(classes) != 1:
        return content, {}
    class_id = classes.pop()
    # 引擎 name 查找覆盖该职业全部英雄树；普通树检查专精归属。
    names = {re.sub(r'[^a-z0-9_+.%]', '', row['name'].lower().replace(' ', '_'))
             for row in catalog.values() if row['class_id'] == class_id and row['tree_index'] in TREE_OPTIONS
             and (row['tree_index'] == 3 or not row['spec_ids'] or ident in row['spec_ids'])}
    replacements = []
    for identifier, position, _ in analyze(parse(content)).symbols.expression_identifiers:
        match = TALENT_EXPRESSION.fullmatch(identifier)
        if (not match or match[1].lower() != rejected_token
                or re.sub(r'_\d+\Z', '', rejected_token) in names):
            continue
        # 裸条件和 enabled 为假，disabled 为真，rank 为零。保留原比较、分组及动作顺序。
        replacements.append((identifier, position, int((match[2] or '').lower() == 'disabled')))
    return _replace_identifiers(content, replacements)


def resolve_absent_buff_conditions(spec, content, errors, *, revision, build):
    """只处理已核实在该构建不创建、且原生一致报缺的旧增益。"""
    if (spec != 'monk_windwalker' or build != '12.2.0.71371'
            or revision != 'ad4ae62e518c48fa2f7306c58f968a4d9bbb2eec'):
        return content, {}
    # sc_monk.cpp 的两个旧增益只在 wowv() < 12.2 创建。保留 12.2 实际触发的主增益。
    tokens = {missing_buff_token(error) for error in errors}
    if len(tokens) != 1:
        return content, {}
    token = tokens.pop()
    if token not in ('heart_of_the_jade_serpent_yulons_avatar', 'heart_of_the_jade_serpent_unity_within'):
        return content, {}
    prefix = f'buff.{token}.'
    replacements = []
    for identifier, position, _ in analyze(parse(content)).symbols.expression_identifiers:
        if identifier.startswith(prefix):
            field = identifier[len(prefix):]
            if field not in ('remains', 'up', 'down', 'stack', 'react'):
                return content, {}
            replacements.append((identifier, position, int(field == 'down')))
    return _replace_identifiers(content, replacements)


def _positive_guards(expression):
    if isinstance(expression, IdentifierExpression):
        return {expression.name}
    if isinstance(expression, BinaryExpression) and expression.operator == '&':
        return _positive_guards(expression.left) | _positive_guards(expression.right)
    return set()


def _expression_guards(expression, guards=frozenset()):
    if isinstance(expression, IdentifierExpression):
        yield expression, guards
    elif isinstance(expression, BinaryExpression):
        left = guards | _positive_guards(expression.right) if expression.operator == '&' else guards
        right = guards | _positive_guards(expression.left) if expression.operator == '&' else guards
        yield from _expression_guards(expression.left, left)
        yield from _expression_guards(expression.right, right)
    elif isinstance(expression, UnaryExpression):
        yield from _expression_guards(expression.operand, guards)
    elif isinstance(expression, CallExpression):
        yield from _expression_guards(expression.argument, guards)


def _list_inherited_guards(document):
    """计算每个动作列表经由全部调用方必然满足的公共正条件集合。"""
    edges = defaultdict(list)
    for line in document.lines:
        if not isinstance(line, ActionAssignment):
            continue
        for action in line.actions:
            if not isinstance(action, ActionEntry) or action.name not in {'call_action_list', 'run_action_list'}:
                continue
            callee = None
            guards = set()
            for option in action.options:
                if isinstance(option, Option) and option.name == 'name':
                    callee = option.value.strip()
                elif isinstance(option, Option) and option.name == 'if' and option.expression is not None:
                    guards = _positive_guards(option.expression)
            if callee:
                edges[callee].append((line.list_name, frozenset(guards)))

    inherited = {None: frozenset()}
    changed = True
    while changed:
        changed = False
        for callee, callers in edges.items():
            incoming = [inherited[caller] | edge_guards for caller, edge_guards in callers if caller in inherited]
            if not incoming:
                continue
            common = frozenset.intersection(*incoming)
            if inherited.get(callee) != common:
                inherited[callee] = common
                changed = True
    return inherited


def resolve_inactive_hero_buff(spec, content, catalog, rejected_token, active_heroes):
    """保持共享循环的动作，仅处理确证不会触发的英雄树内增益读数。"""
    owner = catalog.get(125043) or {}
    if (spec != 'monk_brewmaster' or rejected_token != 'balanced_stratagem_physical'
            or set(active_heroes) != {65} or owner.get('tree_index') != 3
            or owner.get('subtree_id') != 66 or owner.get('spell_id') != 450889):
        return content, {}
    # 构造器和 proc 回调均受祥和宗师 Balanced Stratagem（450889）控制。
    document = parse(content)
    inherited = _list_inherited_guards(document)
    prefix = f'buff.{rejected_token}.'
    wanted = {(ident, loc) for ident, loc, _ in analyze(document).symbols.expression_identifiers if ident.startswith(prefix)}
    guarded = set()
    for line in document.lines:
        if not isinstance(line, ActionAssignment):
            continue
        list_guards = inherited.get(line.list_name, frozenset())
        for action in line.actions:
            if not isinstance(action, ActionEntry):
                continue
            for option in action.options:
                if not isinstance(option, Option) or option.name != 'if':
                    continue
                for ident, guards in _expression_guards(option.expression, list_guards):
                    if (ident.name in (prefix + 'up', prefix + 'stack') and 'hero_tree.master_of_harmony' in guards
                            and guards & {'talent.balanced_stratagem', 'talent.balanced_stratagem.enabled'}):
                        guarded.add((ident.name, ident.range))
    if guarded != wanted:
        return content, {}
    return _replace_identifiers(content, ((ident, loc, 0) for ident, loc in guarded))


def derive_hero_entries(spec, source, target, nodes, catalog, node_entries, constraints, preferred=None):
    if target not in source['valid_hero_ids'] or target == source['hero_id'] or not node_entries:
        raise ValueError('缺少目标英雄树或执行构建的节点选项关系')
    ranks = {entry: rank for entry, rank in source['ranks'].items() if catalog[entry]['tree_index'] != 3}
    grants = constraints['grants']
    budget = sum(rank for entry, rank in source['ranks'].items() if catalog[entry]['tree_index'] == 3 and entry not in grants)
    if not budget:
        raise ValueError('已验模板缺少可核的英雄树实花点数')
    preferred = preferred or {}
    options = defaultdict(list)
    parents = constraints['parents']
    board = {}
    for node in nodes:
        node_id = node.get('talent_id')
        if (node.get('tree_type') != 'hero' or node.get('db2_subtree_id') != target
                or node_id in constraints['hidden']):
            continue
        board[node_id] = (node.get('row') or 0, node.get('column') or 0, node_id)
        for option in node.get('choice_options') or (node,):
            entry = option.get('node_id')
            row = catalog.get(entry)
            if (row and row['tree_index'] == 3 and row['subtree_id'] == target
                    and (not row['spec_ids'] or _spec_id(spec) in row['spec_ids'])
                    and node_entries.get(entry) == node_id and row['max_ranks'] > 0):
                options[node_id].append((entry, row['max_ranks']))
    selected = {}
    for node_id, choices in options.items():
        free = [entry for entry, _ in choices if entry in grants]
        if len(free) > 1:
            raise ValueError('目标英雄树赠点对应多个互斥选项')
        if free:
            selected[node_id] = (free[0], 1)
    preferred_nodes = {node for entry in preferred if (node := node_entries.get(entry)) in options}
    ancestors, pending = set(), list(preferred_nodes)
    while pending:
        node = pending.pop()
        for parent in (parents.get(node, set()) & options.keys()) - ancestors:
            ancestors.add(parent)
            pending.append(parent)
    ordering = sorted(options, key=lambda node: (node not in preferred_nodes, node not in ancestors, board[node]))
    spent = 0
    while spent < budget:
        available = next((node for node in ordering if node not in selected and (
            not parents.get(node) or parents[node] & selected.keys()
        )), None)
        if available is None:
            raise ValueError('按目标英雄树前置关系无法分配同等实花点数')
        entry, cap = max(options[available], key=lambda option: preferred.get(option[0], 0))
        purchased = min(cap, budget - spent)
        selected[available] = (entry, purchased)
        spent += purchased
    hero_ranks = dict(selected.values())
    ranks.update(hero_ranks)
    return ranks, {'hero_points_spent': spent, 'hero_granted_entries': sorted(hero_ranks.keys() & grants),
                   'hero_peer_matches': sum(entry in preferred for entry in hero_ranks),
                   'hero_prerequisite_build': constraints['edge_build']}


class NativePtrInspector:
    def __init__(self, binary, snapshot, *, dbc_dir=None):
        self.binary = binary
        self.build = snapshot.game_build
        self.revision = snapshot.simc_revision
        self.node_entries = {}
        self.node_entries_sha256 = None
        self.tiered_nodes = set()
        self.grant_tables = {}
        self.grant_cache = {}
        self.edges = None
        if dbc_dir:
            if Path(dbc_dir).name != self.build:
                raise ValueError('执行构建 TraitNode 缓存目录名不符')
            relationships = Path(dbc_dir) / 'TraitNodeXTraitNodeEntry.csv'
            with relationships.open('rb') as stream:
                self.node_entries_sha256 = file_digest(stream, 'sha256').hexdigest()
            nodes_by_entry = defaultdict(set)
            with relationships.open(encoding='utf-8-sig', newline='') as stream:
                for row in csv.DictReader(stream):
                    nodes_by_entry[int(row['TraitNodeEntryID'])].add(int(row['TraitNodeID']))
            self.node_entries = {entry: next(iter(nodes)) for entry, nodes in nodes_by_entry.items() if len(nodes) == 1}
            if (Path(dbc_dir) / 'TraitNode.csv').is_file():
                self.tiered_nodes = {int(row['ID']) for row in self._csv(dbc_dir, 'TraitNode') if int(row['Type']) == 1}
            if all((Path(dbc_dir) / f'{name}.csv').is_file() for name in DB2_GRANT_TABLES):
                self.grant_tables = {name: self._csv(dbc_dir, name) for name in DB2_GRANT_TABLES}
            if (Path(dbc_dir) / 'TraitEdge.csv').is_file():
                self.edges = defaultdict(set)
                for row in self._csv(dbc_dir, 'TraitEdge'):
                    if row.get('Type', '2') == '2':
                        self.edges[int(row['RightTraitNodeID'])].add(int(row['LeftTraitNodeID']))
        with TemporaryDirectory(prefix='ptr-native-catalog-') as temp:
            path = Path(temp) / 'catalog.json'
            self._run(temp, ['ptr=1', f'skill_damage_raw_scope_export={path}'], require_banner=False)
            payload = self._read_json(path)
        revision = str(payload.get('binary_revision') or '').lower()
        if (payload.get('ptr') is not True or payload.get('game_build') != self.build
                or not re.fullmatch(r'[0-9a-f]{7,40}', revision) or not self.revision.startswith(revision)):
            raise ValueError('原生天赋目录与执行构建或 SimC 修订不符')
        self.catalog = {row['trait_entry_id']: row for row in payload['talent_catalog']}

    @staticmethod
    def _csv(directory, name):
        with (Path(directory) / f'{name}.csv').open(encoding='utf-8-sig', newline='') as stream:
            return list(csv.DictReader(stream))

    def hero_constraints(self, spec, nodes, observed_build):
        if not self.grant_tables:
            raise ValueError('缺少执行构建的 TraitCond 赠点与可见性资料')
        cls, name = _simc_spec_identity(spec)
        metadata, observed_parents = [], defaultdict(set)
        for node in nodes:
            if node.get('tree_type') != 'hero':
                continue
            ident = node['talent_id']
            for option in node.get('choice_options') or (node,):
                entry = option['node_id']
                if self.node_entries.get(entry) == ident:
                    metadata.append({'class_name': cls, 'spec_name': name, 'talent_id': ident, 'node_id': entry})
            for entry in node.get('parents') or ():
                if entry not in self.node_entries and self.edges is None:
                    raise ValueError('观测连线的前置条目在执行构建缺少明确的节点关系')
                if entry in self.node_entries:
                    observed_parents[ident].add(self.node_entries[entry])
        if not metadata or (self.edges is None and (not observed_build or not observed_parents)):
            raise ValueError('缺少可核的目标专精英雄树连线')
        hidden = derive_hidden_spec_nodes(self.grant_tables, metadata)
        grants = derive_granted_entries(self.grant_tables, metadata, hidden_by_spec=hidden)
        spec_id = str(_spec_id(spec))
        return {'grants': set(grants.get(spec_id, ())), 'hidden': set(hidden.get(spec_id, ())),
                'parents': self.edges if self.edges is not None else observed_parents,
                'edge_build': self.build if self.edges is not None else observed_build}

    def native_grants(self, spec):
        if not self.grant_tables:
            return set()
        if spec not in self.grant_cache:
            cls, name = _simc_spec_identity(spec)
            ident = _spec_id(spec)
            class_ids = {row['class_id'] for row in self.catalog.values() if ident in row['spec_ids']}
            metadata = [{'class_name': cls, 'spec_name': name, 'talent_id': self.node_entries[entry], 'node_id': entry}
                        for entry, row in self.catalog.items() if row['class_id'] in class_ids and entry in self.node_entries
                        and row['tree_index'] in TREE_OPTIONS]
            hidden = derive_hidden_spec_nodes(self.grant_tables, metadata)
            snapshot = derive_granted_entries(self.grant_tables, metadata, hidden_by_spec=hidden)
            self.grant_cache[spec] = set(snapshot.get(str(ident), ()))
        return self.grant_cache[spec]

    @staticmethod
    def _read_json(path):
        try:
            with path.open(encoding='utf-8') as stream:
                return json.load(stream)
        except (OSError, ValueError) as error:
            raise ValueError(f'原生 SimC 未给出有效 {path.name} 证据') from error

    def _run(self, directory, args, *, require_banner=True):
        try:
            result = subprocess.run([self.binary, *args], cwd=directory, capture_output=True,
                                    encoding='utf-8', errors='replace', timeout=60)
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError('目标 SimC 原生回读失败') from error
        output = result.stdout + '\n' + result.stderr
        build = BUILD_LINE.search(output)
        if result.returncode or (build and build[1] != self.build) or (require_banner and not build):
            if result.returncode and (node := incompatible_choice_node(output)):
                detail = f'Node {node} is not a choice node but has index selection.'
            elif 'No active players in sim!' in output:
                detail = 'No active players in sim!'
            elif result.returncode and (token := missing_talent_token(output)):
                detail = f"Talent '{token}' not found."
            elif result.returncode and (token := missing_buff_token(output)):
                detail = f"Buff '{token}' not found."
            else:
                detail = (result.stderr or result.stdout).strip()[-400:]
            raise ValueError(f'目标 SimC 回读失败（退出 {result.returncode}）：{detail}')
        return output

    def _input(self, directory, equipment, talent_input, extra):
        path = Path(directory) / 'input.simc'
        class_name, _, spec = _equipment_actor(equipment)
        actor_option = 'evoker.make_simplified_if_alone=0\n' if (class_name, spec) == ('evoker', 'augmentation') else ''
        path.write_text('ptr=1\nstrict_parsing=1\nitem_db_source=local\nthreads=1\niterations=1\n'
                        'max_time=1\nfixed_time=1\nvary_combat_length=0\n' + equipment.rstrip() + '\n' +
                        actor_option + talent_input + '\n' + extra + '\n', encoding='utf-8')
        return [f'input={path}']

    def _talent_evidence(self, spec, equipment, code):
        if not TalentBuildCodeDecoder.matches_spec(code, *_simc_spec_identity(spec)):
            raise ValueError('原生导入串头部和目标专精不符')
        with TemporaryDirectory(prefix='ptr-native-talent-') as temp:
            destination = Path(temp) / 'actor.json'
            extra = f'debug=1\nactions=wait\nskill_damage_evidence_export={destination}\n'
            extra += f'skill_damage_game_build={self.build}\nskill_damage_revision={self.revision}'
            args = self._input(temp, equipment, f'talents={code}', extra)
            output = self._run(temp, args, require_banner=False)
            data = self._read_json(destination)
        return data, output

    def inspect_activated_hero(self, spec, equipment, code):
        return _activated_hero(spec, *self._talent_evidence(spec, equipment, code))[1]

    def inspect_talent(self, spec, equipment, code):
        data, output = self._talent_evidence(spec, equipment, code)
        actual = read_native_talent_selection(spec, data, output, self.catalog, self.node_entries, self.tiered_nodes,
                                              self.native_grants(spec))
        if self.edges is not None:
            check_native_parents(actual['ranks'], actual['grants'], self.catalog, self.node_entries, self.edges)
        return actual

    def encode(self, equipment, entries):
        trees = {tree: [] for tree in TREE_OPTIONS.values()}
        for entry, rank in sorted(entries.items()):
            trait = self.catalog.get(entry)
            if not trait or trait['tree_index'] not in TREE_OPTIONS or not 0 < rank <= trait['max_ranks']:
                raise ValueError(f'执行构建缺少可重编码的天赋条目或阶数：Entry {entry}')
            trees[TREE_OPTIONS[trait['tree_index']]].append(f'{entry}:{rank}')
        directives = '\n'.join(f'{tree}={"/".join(values)}' for tree, values in trees.items() if values)
        with TemporaryDirectory(prefix='ptr-native-encode-') as temp:
            path = Path(temp) / 'generated.simc'
            args = self._input(temp, equipment, directives, f'actions=wait\nsave={path}')
            self._run(temp, args)
            try:
                generated = path.read_text(encoding='utf-8')
            except OSError as error:
                raise ValueError('原生 SimC 未导出推导后的天赋字符串') from error
        code = re.findall(r'^talents=([A-Za-z0-9+/]+)$', generated, re.M)
        if len(code) != 1:
            raise ValueError('原生 SimC 未导出唯一的推导天赋字符串')
        return code[0]

    def replay_initialization(self, equipment, code, apl):
        with TemporaryDirectory(prefix='ptr-native-replay-') as temp:
            path = Path(temp) / 'replay.simc'
            args = self._input(temp, equipment, f'talents={code}', f'{apl}\nsave_gear_comments=1\nsave={path}')
            self._run(temp, args)
            try:
                text = path.read_text(encoding='utf-8')
            except OSError as error:
                raise ValueError('原生 SimC 未输出回放配置') from error
        return {'slots': _gear_lines(text), 'talent_text_equal': f'talents={code}' in text.splitlines()}

    def validate_apl(self, equipment, code, *, apl, targets):
        with TemporaryDirectory(prefix='ptr-native-apl-') as temp:
            args = self._input(temp, equipment, f'talents={code}', f'desired_targets={targets}\n{apl}')
            self._run(temp, args)

    def inspect_gear(self, equipment, code='', *, role='', force_s3=False):
        talents = f'talents={code}' if code else ''
        with TemporaryDirectory(prefix='ptr-native-gear-') as temp:
            path = Path(temp) / 'gear.simc'
            args = self._input(temp, equipment, talents, f'actions=wait\nsave_gear_comments=1\nsave={path}')
            self._run(temp, args)
            try:
                saved = path.read_text(encoding='utf-8')
            except OSError as error:
                raise ValueError('目标 SimC 未生成原生装备回读') from error
        set_tokens = sorted({left or right for left, right in SET_LINE.findall(saved)})
        if role == 'healer':
            return {'slots': _gear_lines(saved), 'healing_support': 'init_only', 'active_4pc_tokens': None,
                    'counted_4pc_tokens': set_tokens}

        probes = set_tokens
        if force_s3:
            from botend.services.simc_composer import PTR_REFERENCE_4PC, render_simc_extra_option_lines
            talents += '\n' + render_simc_extra_option_lines(PTR_REFERENCE_4PC, {'use_ptr': True})[0]
            probes = ['midnight_season_3']
        actions = 'actions=wait'
        if probes:
            lines = [line for index, token in enumerate(probes) for line in (
                f'variable,name=ptr_set_{index},value=set_bonus.{token}_4pc',
                f'variable,name=ptr_set_{index},op=print',
            )]
            actions = 'actions=' + '\nactions+=/'.join([*lines, 'wait'])
        with TemporaryDirectory(prefix='ptr-native-gear-') as temp:
            path = Path(temp) / 'gear.json'
            args = self._input(temp, equipment, talents, f'{actions}\nlog=1\njson2={path}')
            output = self._run(temp, args)
            actors = self._read_json(path).get('sim', {}).get('players') or []
        actor = _select_json_gear_actor(equipment, actors)
        gear = {}
        for slot, row in (actor.get('gear') or {}).items():
            slot = EQUIPMENT_SLOT_ALIASES.get(slot, slot)
            _, _, options = _parse_line(f'{slot}={row.get("encoded_item", "")}')
            if options.get('id', '').isdigit():
                gear[slot] = {'id': int(options['id']), 'ilevel': row.get('ilevel')}
        values = {int(index): int(value) for index, value in re.findall(r'variable=ptr_set_(\d+) value=([01])(?:\s|$)', output)}
        active = [token for index, token in enumerate(probes) if values.get(index) == 1]
        result = {'slots': gear, 'active_4pc_tokens': active if len(values) == len(probes) else None,
                  'counted_4pc_tokens': set_tokens}
        if force_s3:
            result['forced_4pc_tokens'] = probes
        return result

"""从目标 PTR SimC 读取实际选择和装备，小测与初始化分开。"""

import csv
import json
from collections import defaultdict
from hashlib import file_digest
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from botend.constants.wow import SPEC_IDENTITY_MAP
from botend.services.simc_apl.parser import parse
from botend.services.simc_apl.semantic import analyze
from botend.services.simc_hero_talents import _simc_spec_identity
from botend.services.simc_player_config import EQUIPMENT_SLOT_ALIASES, EQUIPMENT_SLOTS, _parse_line
from botend.wow.talents.build_code import TalentBuildCodeDecoder, _build_node_key


TREE_OPTIONS = {1: 'class_talents', 2: 'spec_talents', 3: 'hero_talents'}
RANK_LINE = re.compile(r'adding .*? talent .*?\(node=(\d+) entry=(\d+) rank=(\d+)/(\d+)\)')
EFFECT_RANK_LINE = re.compile(r'\btrait_node_entry_id=(\d+)\) rank (\d+)\b')
GRANT_LINE = re.compile(r'granted free .*? talent .*?\(node=\d+ entry=(\d+)\)')
BUILD_LINE = re.compile(r'World of Warcraft\s+(12\.2\.\d+\.\d+)\s+PTR\b', re.I)
SET_LINE = re.compile(r'^# set_bonus=(?:name=([a-z0-9_]+),pc=4,|([a-z0-9_]+)_4pc=1$)', re.M)
TALENT_EXPRESSION = re.compile(r'talent\.([a-z0-9_]+)(?:\.(enabled|disabled|rank))?\Z', re.I)


def _spec_id(spec):
    return next((ident for ident, pair in SPEC_IDENTITY_MAP.items() if pair == _simc_spec_identity(spec)), None)


def _actual_ranks(ids, output, catalog, node_entries):
    known = {int(entry): (int(node), int(rank)) for node, entry, rank, _ in RANK_LINE.findall(output) if int(rank) > 0}
    effect_ranks = {int(entry): int(rank) for entry, rank in EFFECT_RANK_LINE.findall(output)}
    grants = {int(entry) for entry in GRANT_LINE.findall(output)}
    ranks = {}
    for entry in ids:
        cap = catalog[entry]['max_ranks']
        node, rank = known.get(entry, (None, 1 if entry in grants or cap == 1 else 0))
        if node is not None and entry in node_entries and node != node_entries[entry]:
            raise ValueError(f'原生选点与执行构建 TraitNode 不符：Entry {entry}')
        # Apex 导入日志打印分配后的剩余点数，效果初始化日志才给出该条目的实阶。
        rank = effect_ranks.get(entry, rank)
        if not 0 < rank <= cap:
            raise ValueError(f'原生输出缺少可核选点阶数：Entry {entry}')
        ranks[entry] = rank
    return ranks, grants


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


def observed_selection(spec, code, nodes):
    if not TalentBuildCodeDecoder.matches_spec(code, *_simc_spec_identity(spec)):
        raise ValueError('天赋串头部与目标专精不符')
    states = TalentBuildCodeDecoder.decode_node_states(code, nodes)
    entries, hero_ids = {}, set()
    for node in nodes:
        state = states.get(_build_node_key(node))
        if not state:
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
            if options and not apex:
                raise ValueError('观测构建缺少选择节点选项')
            selected = apex or (node,)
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
        if node.get('tree_type') == 'hero' and node.get('db2_subtree_id'):
            hero_ids.add(node['db2_subtree_id'])
    if not entries or len(hero_ids) != 1:
        raise ValueError('观测构建未解析出唯一英雄天赋树')
    return next(iter(hero_ids)), entries


def selection_matches(actual, hero, expected):
    ranks = actual['ranks']
    return (actual['hero_id'] == hero and all(ranks.get(entry) == rank for entry, rank in expected.items())
            and ranks.keys() - expected.keys() <= actual['grants'])


def resolve_absent_talent_conditions(spec, content, catalog):
    """为已知执行构建的生成 APL 绑定实际不存在的天赋条件。"""
    ident = _spec_id(spec)
    classes = {row['class_id'] for row in catalog.values() if ident in row['spec_ids']}
    if len(classes) != 1:
        return content, {}
    class_id = classes.pop()
    # 引擎 name 查找覆盖该职业全部英雄树；普通树检查专精归属。
    names = {re.sub(r'[^a-z0-9_+.%]', '', row['name'].lower().replace(' ', '_'))
             for row in catalog.values() if row['class_id'] == class_id and row['tree_index'] in TREE_OPTIONS
             and (row['tree_index'] == 3 or not row['spec_ids'] or ident in row['spec_ids'])}
    edits = defaultdict(list)
    substitutions = {}
    for identifier, position, _ in analyze(parse(content)).symbols.expression_identifiers:
        match = TALENT_EXPRESSION.fullmatch(identifier)
        if not match or re.sub(r'_\d+\Z', '', match[1].lower()) in names:
            continue
        # 裸条件和 enabled 为假，disabled 为真，rank 为零。保留原比较、分组及动作顺序。
        value = '1' if (match[2] or '').lower() == 'disabled' else '0'
        line, column = position.start.line - 1, position.start.column - 1
        edits[line].append((column, column + len(identifier), value))
        substitutions[identifier] = int(value)
    if not edits:
        return content, {}
    lines = content.splitlines(keepends=True)
    for line, ranges in edits.items():
        for start, end, value in sorted(set(ranges), reverse=True):
            lines[line] = lines[line][:start] + value + lines[line][end:]
    return ''.join(lines), substitutions


def derive_hero_entries(spec, source, target, nodes, catalog, node_entries):
    if target not in source['valid_hero_ids'] or target == source['hero_id'] or not node_entries:
        raise ValueError('缺少目标英雄树或执行构建的节点选项关系')
    ranks = {entry: rank for entry, rank in source['ranks'].items() if catalog[entry]['tree_index'] != 3}
    budget = sum(rank for entry, rank in source['ranks'].items() if catalog[entry]['tree_index'] == 3)
    options = defaultdict(list)
    for node in nodes:
        if node.get('tree_type') != 'hero' or node.get('db2_subtree_id') != target:
            continue
        for option in node.get('choice_options') or (node,):
            entry = option.get('node_id')
            row = catalog.get(entry)
            if (row and row['tree_index'] == 3 and row['subtree_id'] == target
                    and (not row['spec_ids'] or _spec_id(spec) in row['spec_ids'])
                    and node_entries.get(entry) == node.get('talent_id') and row['max_ranks'] > 0):
                options[node['talent_id']].append((entry, row['max_ranks']))
    # 两棵英雄树使用完整同等点数；需要在普通节点之间取舍时不推测。
    selected = [choices[0] for choices in options.values()]
    if not selected or sum(rank for _, rank in selected) != budget:
        raise ValueError('目标英雄树无法由当前构建节点、选项和原生点数唯一补齐')
    ranks.update(selected)
    return ranks


class NativePtrInspector:
    def __init__(self, binary, snapshot, *, dbc_dir=None):
        self.binary = binary
        self.build = snapshot.game_build
        self.revision = snapshot.simc_revision
        self.node_entries = {}
        self.node_entries_sha256 = None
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
            if 'No active players in sim!' in output:
                detail = 'No active players in sim!'
            else:
                detail = (result.stderr or result.stdout).strip()[-400:]
            raise ValueError(f'目标 SimC 回读失败（退出 {result.returncode}）：{detail}')
        return output

    def _input(self, directory, equipment, talent_input, extra):
        path = Path(directory) / 'input.simc'
        path.write_text('ptr=1\nstrict_parsing=1\nitem_db_source=local\nthreads=1\niterations=1\n'
                        'max_time=1\nfixed_time=1\nvary_combat_length=0\n' + equipment.rstrip() + '\n' +
                        talent_input + '\n' + extra + '\n', encoding='utf-8')
        return [f'input={path}']

    def inspect_talent(self, spec, equipment, code):
        if not TalentBuildCodeDecoder.matches_spec(code, *_simc_spec_identity(spec)):
            raise ValueError('原生导入串头部和目标专精不符')
        with TemporaryDirectory(prefix='ptr-native-talent-') as temp:
            destination = Path(temp) / 'actor.json'
            args = self._input(temp, equipment, f'talents={code}',
                               f'debug=1\nactions=wait\nskill_damage_evidence_export={destination}')
            output = self._run(temp, args, require_banner=False)
            data = self._read_json(destination)
        actors = data.get('actors', ())
        if len(actors) != 1 or actors[0].get('spec_id') != _spec_id(spec):
            raise ValueError('原生 SimC 载入的专精与目标不符')
        actor = actors[0]
        ids = set(actor.get('selected_trait_ids') or ())
        if not ids or ids - self.catalog.keys():
            raise ValueError('原生 SimC 未回读完整天赋选择')
        points = {entry for entry in ids if self.catalog[entry]['tree_index'] in TREE_OPTIONS}
        trees = {self.catalog[entry]['subtree_id'] for entry in points if self.catalog[entry]['tree_index'] == 3}
        if len(trees) != 1 or not trees.issubset(set(actor.get('valid_hero_subtree_ids') or ())):
            raise ValueError('原生 SimC 未载入唯一的本专精英雄树')
        ranks, free = _actual_ranks(points, output, self.catalog, self.node_entries)
        grants = {entry for entry in points if actor['spec_id'] in self.catalog[entry].get('starter_spec_ids', ())}
        return {'hero_id': next(iter(trees)), 'ranks': ranks, 'grants': free | grants,
                'valid_hero_ids': actor['valid_hero_subtree_ids']}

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

    def inspect_gear(self, equipment, code='', *, role=''):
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

        actions = 'actions=wait'
        if set_tokens:
            lines = [line for index, token in enumerate(set_tokens) for line in (
                f'variable,name=ptr_set_{index},value=set_bonus.{token}_4pc',
                f'variable,name=ptr_set_{index},op=print',
            )]
            actions = 'actions=' + '\nactions+=/'.join([*lines, 'wait'])
        with TemporaryDirectory(prefix='ptr-native-gear-') as temp:
            path = Path(temp) / 'gear.json'
            args = self._input(temp, equipment, talents, f'{actions}\nlog=1\njson2={path}')
            output = self._run(temp, args)
            actors = self._read_json(path).get('sim', {}).get('players') or []
        if len(actors) != 1:
            raise ValueError('原生装备回读没有唯一玩家')
        gear = {}
        for slot, row in (actors[0].get('gear') or {}).items():
            slot = EQUIPMENT_SLOT_ALIASES.get(slot, slot)
            _, _, options = _parse_line(f'{slot}={row.get("encoded_item", "")}')
            if options.get('id', '').isdigit():
                gear[slot] = {'id': int(options['id']), 'ilevel': row.get('ilevel')}
        values = {int(index): int(value) for index, value in re.findall(r'variable=ptr_set_(\d+) value=([01])(?:\s|$)', output)}
        active = [token for index, token in enumerate(set_tokens) if values.get(index) == 1]
        return {'slots': gear, 'active_4pc_tokens': active if len(values) == len(set_tokens) else None,
                'counted_4pc_tokens': set_tokens}

"""根据已发布技能快照的各目标伤害推导个人 APL。"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import groupby
from math import isfinite
import re

from botend.constants.hero_talents import hero_subtree_name_by_id
from .ast import (
    ActionAssignment, ActionEntry, BinaryExpression, IdentifierExpression, NumberExpression, Option, UnaryExpression,
)
from .hero_filter import hero_slug
from .parser import parse
from .validation import validate_document


TARGETS = (1, 2, 5, 10, 20)
STATE = re.compile(r'(buff|debuff)\.[a-z0-9_]+')
COMMON = {
    'precombat', 'trinkets', 'trinket', 'items', 'item', 'item_actions',
    'variables', 'aoe_variables', 'cd_variable',
    'cooldowns', 'cooldown', 'cds', 'misc_cds', 'ogcd',
    'racials', 'race', 'race_actions',
}
# 包含资源/冷却/剩余时间/缺态/层数/变量门控的独立条件行承载循环维护与资源节奏，
# 不与条件不同的相邻行跨条件混排；仅同条件块、无条件块及纯简单条件块参与伤害重排。
_STRUCTURAL_BARRIER = re.compile(
    r'(?:!|\b(?:remains|down|ticking|refreshable|full_recharge_time|charges|cooldown\.|dot\.|debuff\.|'
    r'deficit|pooling|variable\.|time_to_die|fight_remains|time<|time>|prev_gcd\.|set_bonus\.|'
    r'stack|react|active_enemies|spell_targets|'
    r'rage|energy|focus|fury|mana|rune|runic_power|soul_shard|combo_points|holy_power|'
    r'chi|astral_power|maelstrom|essence|insanity|soul_fragments|arcane_charge)\b)'
)
# 上游默认 APL 常用英雄树关键天赋分流子列表；仅当对应英雄树属于当前专精时生效。
HERO_KEYSTONE_SLUGS = {
    'mass_disintegrate': 'scalecommander',
    'black_arrow': 'dark_ranger',
    'howl_of_the_pack_leader': 'pack_leader',
    'splintering_sorcery': 'spellslinger',
    'frostfire_bolt': 'frostfire',
    'celestial_conduit': 'conduit_of_the_celestials',
    'surging_totem': 'totemic',
    'diabolic_ritual': 'diabolist',
    'demonic_soul': 'soul_harvester',
    'wither': 'hellcaller',
    'demolish': 'colossus',
    'slayers_dominance': 'slayer',
    'lightning_strikes': 'mountain_thane',
}


class SkillAplGenerationError(ValueError):
    """当前专精的快照或模板无法生成有效的优先级。"""


def _strip_outer_parens(expr):
    while expr.startswith('(') and expr.endswith(')'):
        depth = 0
        matched = True
        for idx, ch in enumerate(expr):
            if ch == '(':
                depth += 1
            elif ch == ')':
                depth -= 1
                if depth == 0 and idx < len(expr) - 1:
                    matched = False
                    break
        if matched and depth == 0:
            expr = expr[1:-1]
        else:
            break
    return expr


def _split_top_level(expr, sep):
    parts, start, depth = [], 0, 0
    for idx, ch in enumerate(expr):
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
        elif ch == sep and depth == 0:
            parts.append(expr[start:idx])
            start = idx + 1
    parts.append(expr[start:])
    return parts


def _top_conjuncts(expr):
    cleaned = _strip_outer_parens(expr)
    if len(_split_top_level(cleaned, '|')) > 1:
        return (cleaned,)
    return tuple(dict.fromkeys(_strip_outer_parens(p) for p in _split_top_level(cleaned, '&') if p))


def _alternatives(guards):
    guards = list(dict.fromkeys(guards))
    if not guards or '' in guards:
        return ''
    if len(guards) == 1:
        return guards[0]
    conjunct_lists = [_top_conjuncts(g) for g in guards]
    conjunct_sets = [set(c) for c in conjunct_lists]
    # 吸收被更宽合取项覆盖的分支，例如 (A&B)|A -> A。
    minimal = []
    for idx, (g, parts, pset) in enumerate(zip(guards, conjunct_lists, conjunct_sets)):
        if any(other_idx != idx and other_set < pset for other_idx, other_set in enumerate(conjunct_sets)):
            continue
        minimal.append((g, parts, pset))
    if len(minimal) == 1:
        return minimal[0][0]
    # 提取所有分支共享的顶层合取项，例如 (G&A)|(G&B) -> G&(A|B)。
    common = [p for p in minimal[0][1] if all(p in pset for _, _, pset in minimal[1:])]
    if common:
        common_set = set(common)
        head = '&'.join('(' + p + ')' if len(_split_top_level(p, '|')) > 1 else p for p in common)
        rest = []
        for _, parts, _ in minimal:
            rem = [p for p in parts if p not in common_set]
            if not rem:
                return head
            rest.append('&'.join('(' + p + ')' if len(_split_top_level(p, '|')) > 1 else p for p in rem))
        tail = _alternatives(rest)
        return head + '&' + tail if tail else head
    return '(' + '|'.join(g for g, _, _ in minimal) + ')'


def _and(*guards):
    return '&'.join(g for g in guards if g)


def _command(token, guard):
    return token + (',if=' + guard if guard else '')


def _stack_guard(state, levels):
    if levels is None:
        return state + '.up' if STATE.fullmatch(state) else state
    levels = sorted(levels)
    if len(levels) >= 3 and levels[-1] - levels[0] + 1 == len(levels):
        return f'{state}.stack>={levels[0]}&{state}.stack<={levels[-1]}'
    return _alternatives(f'{state}.stack={level}' for level in levels)


def _combine_states(terms):
    """每项是一组同时成立的状态，多项取或。空项代表无条件施放。"""
    if any(not term for term in terms):
        return ""
    # 宽条件包含窄条件，例如 up 包含 stack=2。
    minimal = []
    for term in terms:
        if term in minimal:
            continue
        if any(other != term and all(
            state in term and (levels is None or term[state] is not None and term[state] <= levels)
            for state, levels in other.items()
        ) for other in terms):
            continue
        minimal.append(term)

    # 先提取所有合取项共同拥有的前置条件（尤其是默认长 guard），避免展开时重复拼接。
    common_keys = [state for state in sorted(minimal[0], key=lambda k: (-len(k), k))
                   if all(state in term and term[state] == minimal[0][state] for term in minimal[1:])]
    if common_keys:
        head = '&'.join(_stack_guard(state, minimal[0][state]) for state in common_keys)
        rest_terms = [{k: v for k, v in term.items() if k not in common_keys} for term in minimal]
        tail = _combine_states(rest_terms)
        return head + '&' + tail if tail else head

    counts = Counter(state for term in minimal for state in term)
    state = min(counts, key=lambda key: (-counts[key], -len(key), key))
    alternatives = []
    independent = [term for term in minimal if state not in term]
    if independent:
        alternatives.append(_combine_states(independent))
    by_levels = {}
    for term in minimal:
        if state in term:
            rest = {key: value for key, value in term.items() if key != state}
            by_levels.setdefault(term[state], []).append(rest)
    # 其余前提一致时把同一状态的层数合并，保留不连续的层数和上界。
    by_rest = {}
    for levels, rest in by_levels.items():
        by_rest.setdefault(_combine_states(rest), []).append(levels)
    for guard, choices in by_rest.items():
        levels = None if None in choices else frozenset().union(*choices)
        head = _stack_guard(state, levels)
        alternatives.append(head + "&" + guard if guard else head)
    return alternatives[0] if len(alternatives) == 1 else "(" + "|".join(alternatives) + ")"


def _talent_guard(name):
    if not name or any(c in name for c in '+.%'):
        return ''
    token = re.sub(r"[^a-z0-9_]", "", name.lstrip('_').lower().replace(' ', '_'))
    return 'talent.' + token if token else ''


def native_talent_guards(catalog, class_id, spec_id):
    """按 SimC 的树查找顺序及原生条目顺序区分同名天赋。"""
    trees = {2: defaultdict(list), 3: defaultdict(list), 1: defaultdict(list)}
    guards = {}
    for row in catalog:
        if row['class_id'] != class_id:
            continue
        tree = row['tree_index']
        allowed = not row['spec_ids'] or spec_id in row['spec_ids']
        if tree == 4 and allowed:
            name = hero_subtree_name_by_id(row['subtree_id'])
            if name:
                guards[row['trait_entry_id']] = 'hero_tree.' + hero_slug(name)
        # SimC 查找英雄天赋时会遍历职业的全部英雄树，同名编号也包含其他专精。
        if tree not in trees or tree != 3 and not allowed:
            continue
        guard = _talent_guard(row.get('name'))
        if guard and not re.search(r'_\d+$', guard):
            trees[tree][guard].append((row['trait_entry_id'], allowed))
    claimed = set()
    for by_name in trees.values():
        for guard, entries in by_name.items():
            if guard in claimed:
                continue
            claimed.add(guard)
            for index, (entry, allowed) in enumerate(entries, start=1):
                if allowed:
                    guards[entry] = guard if len(entries) == 1 else f'{guard}_{index}'
    return guards


def _conditions(variant, catalog, template_talents, check_trait_names):
    states = {}
    traits_needed = []
    if variant.get('talent_id') or variant.get('trait_entry_id'):
        traits_needed.append((variant.get('trait_entry_id'), variant.get('talent_name')))
    for field in ('activation_context', 'reference_context'):
        context = variant.get(field) or {}
        traits = context.get('traits') or []
        # 旧快照可能只保存前置节点 ID，仍可按条目查找施放条件。
        unnamed = set(context.get('trait_entry_ids') or []) - {t.get('trait_entry_id') for t in traits}
        traits_needed.extend((entry, None) for entry in sorted(unnamed))
        traits_needed.extend((t.get('trait_entry_id'), t.get('name')) for t in traits)
    for entry, name in traits_needed:
        guard = catalog.get(entry)
        named_guard = _talent_guard(name)
        # 当前目录可能复用了旧快照的条目 ID；只接受同名天赋及其原生重名编号。
        if (check_trait_names and guard and guard.startswith('talent.') and named_guard and name.isascii()
                and not re.fullmatch(re.escape(named_guard) + r'(?:_\d+)?', guard)):
            guard = None
        if not guard:
            if named_guard not in template_talents:
                return None
            guard = named_guard
        states[guard] = None

    # 本地化器追加的状态说明来自下方的结构化条件。血量来自高低血量配对。
    condition = (variant.get('runtime_condition') or '').split('，且')[0]
    for part in filter(None, condition.split('，')):
        if part == '血量低于35%':
            states['target.health.pct<35'] = None
        elif part.startswith(('自身存在', '目标存在')) and variant.get('runtime_conditions'):
            continue
        elif not (part.startswith('点出') and traits_needed):
            return None

    conditions = [*(variant.get('runtime_conditions') or []), *(variant.get('activation_conditions') or [])]
    if set(variant.get('scenario_tokens') or []) - {c.get('token') for c in conditions}:
        return None
    for condition in conditions:
        state = condition.get('token') or ''
        if not STATE.fullmatch(state):
            return None
        stacks = condition.get('stacks', 1)
        levels = condition.get('stack_values') or ([stacks] if stacks != 1 else [])
        if any(type(v) is not int or v < 1 for v in levels):
            return None
        if levels:
            allowed = frozenset(levels)
            if states.get(state) is not None:
                allowed &= states[state]
            if not allowed:
                return None
            states[state] = allowed
        else:
            states.setdefault(state, None)
    return states


def _samples(rows, tokens, catalog, template_talents, check_trait_names):
    samples = defaultdict(list)
    talent_owners = defaultdict(set)
    for row in rows:
        token = row.get('token')
        owners = set(row.get('hero_subtree_ids') or [])
        variant = row.get('variant') or {}
        tree = variant.get('hero_subtree_id')
        if tree:
            if owners and tree not in owners:
                continue
            owners = {tree}
        if owners and token:
            talent_owners[token].update(owners)
        if token not in tokens:
            continue
        # 猫形态横扫等动作由默认 APL 直接施放，但原生以派生行报告。
        # 对此类行要求名称与法术 ID 同时匹配自身报告根，排除其他技能的附伤。
        if row.get('player_skill') is False and (
                row.get('reporting_root_token') != token or not row.get('spell_id')
                or row.get('reporting_root_spell_id') != row['spell_id']):
            continue
        states = _conditions(variant, catalog, template_talents, check_trait_names)
        if states is None:
            continue
        if owners:
            for key in states:
                if key.startswith('talent.'):
                    talent_owners[key.split('.', 1)[1]].update(owners)
        amounts = (row.get('product') or {}).get('final_normalized_damage_by_target') or {}
        affected = row.get('affected_target_counts', TARGETS)
        damage = {n: amounts[str(n)] for n in TARGETS if n in affected and
                  type(amounts.get(str(n))) in (int, float) and isfinite(amounts[str(n)]) and amounts[str(n)] > 0}
        if damage:
            samples[token].append((owners, damage, states))
    return samples, {name: next(iter(ids)) for name, ids in talent_owners.items() if len(ids) == 1}


def _terms_disjoint(first, second):
    """两个条件集合在任意游戏状态下都不可能同时成立。"""
    for state, levels in first.items():
        other = second.get(state)
        if levels is not None and other is not None and levels.isdisjoint(other):
            return True
    return False


def _compact_ranked(ordered):
    """按互斥条件合并同技能的不同层数/状态分支，保持严格语义等价。"""
    groups = []
    for token, term in ordered:
        merged = False
        for idx in range(len(groups) - 1, -1, -1):
            prev_token, prev_terms = groups[idx]
            if prev_token == token:
                prev_terms.append(term)
                merged = True
                break
            if not all(_terms_disjoint(term, other) for other in prev_terms):
                break
        if not merged:
            groups.append((token, [term]))
    return [(token, _combine_states(terms)) for token, terms in groups]


def _merged(entries):
    seen_uncond = set()
    seen_pairs = set()
    result = []
    for token, run in groupby(entries, key=lambda r: r[0]):
        if token in seen_uncond:
            continue
        guards = [g for _, g in run if (token, g) not in seen_pairs]
        if not guards:
            continue
        guard = _alternatives(guards)
        if (token, guard) in seen_pairs:
            continue
        result.append((token, guard))
        seen_pairs.add((token, guard))
        for g in guards:
            seen_pairs.add((token, g))
        if not guard:
            seen_uncond.add(token)
    return result


def _term_subsumes(broader, narrower):
    """broader 成立时必覆盖 narrower 的所有情形（如 up 覆盖特定层数、无条件覆盖一切）。"""
    for state, b_levels in broader.items():
        if state not in narrower:
            return False
        n_levels = narrower[state]
        if b_levels is not None and (n_levels is None or not n_levels <= b_levels):
            return False
    return True


def _rank_block(samples, entries, hero, count):
    """按给定英雄树和目标数重排块内动作，保留默认条件并防止无条件填充遮蔽前置规则。"""
    unique_entries = list(dict.fromkeys(entries))
    last_cond_before = {}
    last_cond = -1
    for orig_idx, (token, guard) in enumerate(unique_entries):
        last_cond_before[orig_idx] = last_cond
        if guard:
            last_cond = orig_idx

    candidates = []
    measured_tokens = set()
    for orig_idx, (token, guard) in enumerate(unique_entries):
        for owners, damage, state in samples.get(token.partition(',')[0], ()):
            if count not in damage or owners and hero not in owners:
                continue
            measured_tokens.add(token.partition(',')[0])
            term = {**state, guard: None} if guard else dict(state)
            keys = frozenset(term.items())
            is_uncond = not state and not guard
            defer = is_uncond and last_cond_before[orig_idx] >= 0
            sort_key = (-damage[count], len(keys), orig_idx,
                        tuple(sorted(_stack_guard(k, v) for k, v in keys)))
            candidates.append((sort_key, token, term, defer))

    candidates.sort(key=lambda item: item[0])
    seen = defaultdict(list)
    early = []
    deferred_uncond = []
    for _, token, term, defer in candidates:
        if any(_term_subsumes(previous, term) for previous in seen[token]):
            continue
        seen[token].append(term)
        if defer:
            deferred_uncond.append((token, ''))
        else:
            early.append((token, term))

    compacted_early = _compact_ranked(early)
    cond_fallbacks = [(token, guard) for token, guard in unique_entries if guard]
    uncond_fallbacks = [(token, guard) for token, guard in unique_entries if not guard]
    sequence = _merged([*compacted_early, *cond_fallbacks, *deferred_uncond, *uncond_fallbacks])
    return sequence, len(measured_tokens) >= 2


def _ranked(samples, entries, hero, count):
    """供狂暴战等直接对独立动作列表排序的辅助函数。"""
    eligible = defaultdict(list)
    for token, guard in entries:
        eligible[token].append(guard)
    candidates = []
    for token, guards in eligible.items():
        guard = _alternatives(guards)
        for owners, damage, state in samples.get(token.partition(',')[0], ()):
            if count not in damage or owners and hero not in owners:
                continue
            term = {**state, guard: None} if guard else dict(state)
            keys = frozenset(term.items())
            candidates.append((-damage[count], len(keys), token,
                               tuple(sorted(_stack_guard(k, v) for k, v in keys)), term))
    candidates.sort(key=lambda item: item[:4])
    seen = defaultdict(list)
    ordered = []
    for _, _, token, _, term in candidates:
        if any(_term_subsumes(previous, term) for previous in seen[token]):
            continue
        seen[token].append(term)
        ordered.append((token, term))
    return _compact_ranked(ordered)


def _tier_guard(first, last, universe=TARGETS):
    first_idx = universe.index(first)
    last_idx = universe.index(last)
    lower = f'active_enemies>={first}' if first_idx > 0 else ''
    upper = f'active_enemies<{universe[last_idx + 1]}' if last_idx + 1 < len(universe) else ''
    return _and(lower, upper)


def _target_guard(counts, universe=TARGETS):
    windows = []
    for selected, run in groupby(universe, key=lambda n: n in counts):
        tiers = list(run)
        if selected:
            windows.append(_tier_guard(tiers[0], tiers[-1], universe))
    return _alternatives(windows)


def _conjuncts(node):
    if isinstance(node, BinaryExpression) and node.operator == '&':
        return _conjuncts(node.left) + _conjuncts(node.right)
    return [node]


def _int_value(node):
    if isinstance(node, NumberExpression) and re.fullmatch(r'\d+', node.value):
        return int(node.value)
    return None


def _match_target_conjunct(node):
    if not isinstance(node, BinaryExpression) or node.operator not in {'=', '!=', '<', '<=', '>', '>='}:
        return None
    left, right, op = node.left, node.right, node.operator
    flip = {'=': '=', '!=': '!=', '<': '>', '<=': '>=', '>': '<', '>=': '<='}
    if isinstance(right, IdentifierExpression) and isinstance(left, NumberExpression):
        left, right, op = right, left, flip[op]
    if not isinstance(left, IdentifierExpression):
        return None
    name = left.name
    if not (name == 'active_enemies' or name == 'spell_targets' or name.startswith('spell_targets.')):
        return None
    value = _int_value(right)
    if value is None:
        return None
    # 按离散档位 (1, 2, 5, 10, 20) 映射精确目标区间；对 3/4 等中间阈值避免空档。
    if op == '=':
        return {value} if value in TARGETS else ({5} if 3 <= value <= 4 else None)
    if op == '<':
        return {t for t in TARGETS if t < value} or None
    if op == '<=':
        return {t for t in TARGETS if t <= value} or None
    if op == '>':
        return {t for t in TARGETS if t > value} or {TARGETS[-1]}
    if op == '>=':
        return {t for t in TARGETS if t >= value} or {TARGETS[-1]}
    if op == '!=':
        return {t for t in TARGETS if t != value} or None
    return None


def _match_hero_conjunct(node, heroes, hero_by_talent):
    negated = False
    target = node
    if isinstance(node, UnaryExpression) and node.operator == '!':
        negated = True
        target = node.operand
    if not isinstance(target, IdentifierExpression):
        return None
    parts = target.name.split('.')
    all_ids = {hero_id for hero_id, _ in heroes}
    matched = None
    if len(parts) == 2 and parts[0] == 'hero_tree':
        wanted = parts[1].replace('_', '')
        matched = next((hero_id for hero_id, slug in heroes if slug.replace('_', '') == wanted), None)
    elif parts[0] == 'talent' and len(parts) in (2, 3):
        if len(parts) == 3 and parts[2] == 'disabled':
            negated = not negated
        elif len(parts) == 3 and parts[2] != 'enabled':
            return None
        matched = hero_by_talent.get(parts[1])
    if matched is None:
        return None
    return (all_ids - {matched}) if negated else {matched}


def _edge_scope(expression, heroes, hero_by_talent):
    """提取调用条件中的英雄树与目标数约束；同时返回该条件是否完全由二者决定。"""
    all_heroes = {hero_id for hero_id, _ in heroes}
    allowed_heroes = set(all_heroes)
    allowed_targets = set(TARGETS)
    pure = True
    if expression is None:
        return {(h, t) for h in allowed_heroes for t in allowed_targets}, True
    for part in _conjuncts(expression):
        h_set = _match_hero_conjunct(part, heroes, hero_by_talent)
        if h_set is not None:
            allowed_heroes &= h_set
            continue
        t_set = _match_target_conjunct(part)
        if t_set is not None:
            allowed_targets &= t_set
            continue
        pure = False
    return {(h, t) for h in allowed_heroes for t in allowed_targets}, pure


def _list_scopes(document, heroes, talent_owners):
    """沿默认 APL 的调用图传播每个子列表可达的 (hero_id, target_count) 范围。"""
    slug_to_id = {slug: hero_id for hero_id, slug in heroes}
    hero_by_talent = {name: hero_id for name, hero_id in talent_owners.items()
                      if hero_id in {h for h, _ in heroes}}
    for keystone, slug in HERO_KEYSTONE_SLUGS.items():
        if slug in slug_to_id and keystone not in hero_by_talent:
            hero_by_talent[keystone] = slug_to_id[slug]

    all_pairs = {(hero_id, count) for hero_id, _ in heroes for count in TARGETS}
    calls_by_list = defaultdict(list)
    defined_lists = set()
    for line in document.lines:
        if not isinstance(line, ActionAssignment):
            continue
        defined_lists.add(line.list_name)
        if len(line.actions) != 1:
            continue
        action = line.actions[0]
        if not isinstance(action, ActionEntry) or action.name not in {'call_action_list', 'run_action_list'}:
            continue
        callee = None
        condition = None
        for opt in action.options:
            if isinstance(opt, Option) and opt.name == 'name':
                callee = opt.value.strip()
            elif isinstance(opt, Option) and opt.name == 'if':
                condition = opt.expression
        if callee:
            calls_by_list[line.list_name].append((action.name == 'run_action_list', callee, condition))

    scopes = {None: set(all_pairs)}
    changed = True
    while changed:
        changed = False
        for caller, edges in calls_by_list.items():
            incoming = scopes.get(caller)
            if not incoming:
                continue
            remaining = set(incoming)
            for is_run, callee, expr in edges:
                edge_pairs, pure = _edge_scope(expr, heroes, hero_by_talent)
                passed = remaining & edge_pairs
                if passed:
                    dest = scopes.setdefault(callee, set())
                    before = len(dest)
                    dest.update(passed)
                    if len(dest) > before:
                        changed = True
                if is_run and pure:
                    remaining -= edge_pairs
    # 未被调用图到达的孤立列表保守保留全范围。
    for group in defined_lists:
        if not scopes.get(group):
            scopes[group] = set(all_pairs)
    return scopes


def _safe_list_part(name):
    cleaned = re.sub(r'[^a-z0-9_]+', '_', (name or 'main').lower()).strip('_')
    return cleaned or 'main'


def _branch_block(entries, samples, heroes, scope_pairs, group, index):
    """先按英雄树分组、再按目标数区间分组生成子列表，合并相同序列，复用默认公共结构。"""
    baseline = _merged(entries)
    scoped_heroes = [(hero_id, slug) for hero_id, slug in heroes
                     if any(ph == hero_id for ph, _ in scope_pairs)]
    if not scoped_heroes:
        return baseline, False, []

    compared = False
    hero_maps = {}
    unique_sequences = set()
    for hero_id, slug in scoped_heroes:
        hero_targets = tuple(t for t in TARGETS if (hero_id, t) in scope_pairs)
        per_target = {}
        for count in hero_targets:
            sequence, valid = _rank_block(samples, entries, hero_id, count)
            compared |= valid
            seq_key = tuple(sequence)
            per_target[count] = seq_key
            unique_sequences.add(seq_key)
        hero_maps[hero_id] = (slug, hero_targets, per_target)

    # 全部可达的 (英雄树, 目标数) 共享完全相同的序列时直接内联输出，不加多余条件和子列表。
    if len(unique_sequences) == 1:
        only = list(next(iter(unique_sequences)))
        return only, compared, []

    # 提取全分支公共前缀与公共后缀，只对真正差异的中间片段做分支路由，避免在子列表中重复复制兜底动作。
    all_seqs = list(unique_sequences)
    prefix_len = 0
    min_len = min(len(seq) for seq in all_seqs)
    while prefix_len < min_len and all(seq[prefix_len] == all_seqs[0][prefix_len] for seq in all_seqs[1:]):
        prefix_len += 1
    suffix_len = 0
    while (suffix_len < min_len - prefix_len
           and all(seq[len(seq) - 1 - suffix_len] == all_seqs[0][len(all_seqs[0]) - 1 - suffix_len]
                   for seq in all_seqs[1:])):
        suffix_len += 1
    common_prefix = list(all_seqs[0][:prefix_len])
    common_suffix = list(all_seqs[0][len(all_seqs[0]) - suffix_len:]) if suffix_len else []

    def middle_slice(seq):
        end = len(seq) - suffix_len if suffix_len else len(seq)
        return seq[prefix_len:end]

    prefix = _safe_list_part(group)
    appended_lists = []
    emitted_branches = {}

    def ensure_branch(mid_key, tag):
        if mid_key in emitted_branches:
            return emitted_branches[mid_key]
        branch = f'wd_{prefix}_{tag}_{index}'
        emitted_branches[mid_key] = branch
        appended_lists.append('')
        for j, (token, guard) in enumerate(mid_key):
            operator = '=' if j == 0 else '+='
            appended_lists.append(f'actions.{branch}{operator}/' + _command(token, guard))
        return branch

    # 检查是否所有可达英雄树的目标分档完全一致；一致时按目标档位直接路由，省去重复 hero_tree 判断。
    first_targets, first_map = hero_maps[scoped_heroes[0][0]][1:]
    heroes_identical = all(
        hero_maps[hero_id][1] == first_targets and hero_maps[hero_id][2] == first_map
        for hero_id, _ in scoped_heroes[1:]
    )

    routed = []
    if heroes_identical:
        by_middle = defaultdict(list)
        for count in first_targets:
            by_middle[middle_slice(first_map[count])].append(count)
        for mid_key, tiers in by_middle.items():
            if not mid_key:
                continue
            selector = _target_guard(tiers, first_targets)
            if len(mid_key) == 1 and len(_and(selector, mid_key[0][1])) <= 220:
                routed.append((mid_key[0][0], _and(selector, mid_key[0][1])))
            else:
                branch = ensure_branch(mid_key, f't{tiers[0]}')
                routed.append((f'call_action_list,name={branch}', selector))
    else:
        for hero_id, slug in scoped_heroes:
            _, hero_targets, per_target = hero_maps[hero_id]
            hero_guard = '' if len(scoped_heroes) == 1 else f'hero_tree.{slug}'
            by_middle = defaultdict(list)
            for count in hero_targets:
                by_middle[middle_slice(per_target[count])].append(count)
            for mid_key, tiers in by_middle.items():
                if not mid_key:
                    continue
                selector = _and(hero_guard, _target_guard(tiers, hero_targets))
                if len(mid_key) == 1 and len(_and(selector, mid_key[0][1])) <= 220:
                    routed.append((mid_key[0][0], _and(selector, mid_key[0][1])))
                else:
                    tag = f'{slug}_t{tiers[0]}' if len(scoped_heroes) > 1 else f't{tiers[0]}'
                    branch = ensure_branch(mid_key, tag)
                    routed.append((f'call_action_list,name={branch}', selector))

    return [*common_prefix, *routed, *common_suffix], compared, appended_lists


def _fury_branch(entries, samples, hero, slug, count):
    tokens = list(dict.fromkeys(token for token, _ in entries))
    guards_by_token = defaultdict(list)
    for token, guard in entries:
        guards_by_token[token].append(guard)
    prefix = [(t, '') for t in ('recklessness', 'avatar') if t in tokens]
    active = [t for t in tokens if t not in ('recklessness', 'avatar', 'storm_bolt')]
    tail = []
    if count > 1:
        maintain = 'talent.improved_whirlwind&buff.whirlwind.down'
        if slug == 'mountain_thane' and 'thunder_clap' in active:
            prefix.append(('thunder_clap', _and('talent.crashing_thunder', maintain)))
            active.remove('thunder_clap')
            tail.append(('thunder_clap', ''))
            maintain = _and('!talent.crashing_thunder', maintain)
        if 'whirlwind' in active:
            prefix.append(('whirlwind', maintain))
            active.remove('whirlwind')
            tail.append(('whirlwind', ''))
    if 'thunder_blast' in active:
        guard = 'buff.thunder_blast.stack=2|buff.thunder_blast.remains<gcd|buff.avatar.up'
        if count > 1:
            guard += '|talent.crashing_thunder&talent.improved_whirlwind&buff.whirlwind.down'
        prefix.append(('thunder_blast', guard))
    if 'rampage' in active:
        rampage_guard = 'buff.enrage.remains<gcd|rage>=100'
        if any(tok == 'rampage' and 'cooldown.bladestorm.ready' in g for tok, g in entries):
            rampage_guard += '|buff.recklessness.up&cooldown.bladestorm.ready'
        prefix.append(('rampage', rampage_guard))
    # 仅在特定爆发窗口施放的技能（如屠戮者剑刃风暴）保留其默认条件，避免脱离鲁莽盲放。
    rank_inputs = [(t, '' if '' in guards_by_token[t] else _alternatives(guards_by_token[t])) for t in active]
    ranked = _ranked(samples, rank_inputs, hero, count)
    fallback = [(t, g) for t, g in entries if t in active]
    if 'storm_bolt' in tokens:
        tail.append(('storm_bolt', 'buff.bladestorm.up'))
    measured = {token for token, _ in ranked}
    if measured == set(active):
        return _merged(prefix + ranked + fallback + tail), len(measured) >= 2

    # 单项天赋快照可能缺少某个施法技能。保留它在默认循环的位置及前后条件，
    # 避免把它放在始终可用的填充技能后，导致该技能整场都无法施放。
    rotation = []
    compared = False
    for has_damage, run in groupby(fallback, key=lambda item: item[0] in measured):
        segment = list(run)
        if has_damage:
            rotation.extend(_ranked(samples, segment, hero, count))
            compared |= len({token for token, _ in segment}) >= 2
        rotation.extend(segment)
    return _merged(prefix + rotation + tail), compared


# 在默认循环已经处理完攒能、团队增益和爆发之后，仅比较剩余填充选择。
# 狂徒只消耗已触发的手枪，增辉只在精华已满时额外比较爆发。
FILLER_CHOICES = {
    'rogue_outlaw': ('build', 'sinister_strike', 'pistol_shot', 'buff.opportunity.up'),
    'evoker_augmentation': ('filler', 'azure_strike', 'eruption', 'essence.deficit=0'),
}


@dataclass(frozen=True)
class _Entry:
    group: str | None
    operator: str
    token: str
    command: str
    guard: str


def _entry(line):
    if not isinstance(line, ActionAssignment) or len(line.actions) != 1:
        return None
    action = line.actions[0]
    if not isinstance(action, ActionEntry) or not all(isinstance(o, Option) for o in action.options):
        return None
    options = []
    guard = ''
    for option in action.options:
        if option.name == 'if':
            guard = '(' + option.value + ')' if '|' in option.value else option.value
        elif (option.name in {'target_if', 'empower_to'} or
              (action.name == 'disintegrate' and option.name in {'chain', 'early_chain_if', 'interrupt_if'})):
            options.append(f'{option.name}={option.value}')
        else:
            return None
    return _Entry(line.list_name, line.operator, action.name, ','.join([action.name, *options]), guard)


def build_apl(template, rows, trees, spec, *, talent_guards=None, check_trait_names=False):
    """消费一次技能行迭代器，按英雄树与目标数分组生成保留公共逻辑的动态 APL。"""
    lines = template.splitlines()
    document = parse(template)
    matches = [_entry(line) for line in document.lines]
    # for_next 以原列表的下一项作为资源目标，必须保留该动作的位置和判断条件。
    pool_next = set()
    for index, line in enumerate(document.lines):
        if not isinstance(line, ActionAssignment):
            continue
        if line.list_name in pool_next:
            matches[index] = None
            pool_next.remove(line.list_name)
        if any(isinstance(action, ActionEntry) and action.name == 'pool_resource'
               and any(isinstance(opt, Option) and opt.name == 'for_next' and opt.value != '0'
                       for opt in action.options) for action in line.actions):
            pool_next.add(line.list_name)
    template_talents = set(re.findall(r'\btalent\.[a-z0-9_]+', '\n'.join(
        line for line in lines if line.lstrip().startswith('actions'))))
    samples, talent_owners = _samples(
        rows, {m.token for m in matches if m and m.group not in COMMON},
        talent_guards or {}, template_talents, check_trait_names,
    )
    heroes = [(tree['id'], hero_slug(hero_subtree_name_by_id(tree['id']))) for tree in trees]
    if not heroes or any(not slug for _, slug in heroes):
        raise SkillAplGenerationError('快照缺少可识别的英雄天赋树')
    scopes = _list_scopes(document, heroes, talent_owners)
    filler = FILLER_CHOICES.get(spec)
    output = []
    compared = False
    appended_lists = []
    index = 0
    while index < len(lines):
        match = matches[index]
        group = match.group if match else None
        fury = spec == 'warrior_fury' and group in {'slayer', 'thane', 'slayer_aoe', 'thane_aoe'}
        if not match or group in COMMON or not fury and match.token not in samples:
            output.append(lines[index])
            index += 1
            continue
        end = index + 1
        match_barrier = bool(match.guard and _STRUCTURAL_BARRIER.search(match.guard))
        while end < len(lines):
            other = matches[end]
            if not other or other.group != group or other.operator != '+=' or not fury and other.token not in samples:
                break
            if not fury:
                other_barrier = bool(other.guard and _STRUCTURAL_BARRIER.search(other.guard))
                if (match_barrier or other_barrier) and other.guard != match.guard:
                    break
            end += 1
        entries = [(m.command, m.guard) for m in matches[index:end]]
        if (filler and group == filler[0] and entries[-1] == (filler[1], '')
                and filler[2] in samples and all(token != filler[2] for token, _ in entries)):
            entries.append((filler[2], filler[3]))
        lhs = 'actions' + ('.' + group if group else '')
        extra_lists = []
        if fury:
            slug = 'slayer' if group.startswith('slayer') else 'mountain_thane'
            hero = next((i for i, name in heroes if name == slug), None)
            if hero is None:
                raise SkillAplGenerationError('狂暴专精默认 APL 与快照英雄树不匹配')
            counts = TARGETS[1:] if group.endswith('_aoe') else TARGETS[:1]
            by_sequence = defaultdict(list)
            for n in counts:
                sequence, valid = _fury_branch(entries, samples, hero, slug, n)
                compared |= valid
                by_sequence[tuple(sequence)].append(n)
            result = []
            if len(by_sequence) == 1:
                result = list(next(iter(by_sequence)))
            else:
                for sequence, tiers in by_sequence.items():
                    branch = f'wd_{group}_{tiers[0]}_{index}'
                    selector = _target_guard(tiers, counts)
                    result.append((f'call_action_list,name={branch}', selector))
                    extra_lists.append('')
                    for j, (token, guard) in enumerate(sequence):
                        operator = '=' if j == 0 else '+='
                        extra_lists.append(f'actions.{branch}{operator}/' + _command(token, guard))
        elif len({t for t, _ in entries}) > 1:
            scope_pairs = scopes.get(group) or {(h, t) for h, _ in heroes for t in TARGETS}
            result, valid, extra_lists = _branch_block(entries, samples, heroes, scope_pairs, group, index)
            compared |= valid
        else:
            result = _merged(entries)
        if not extra_lists and result == [(m.command, m.guard) for m in matches[index:end]]:
            output.extend(lines[index:end])
        else:
            for j, (token, guard) in enumerate(result):
                operator = match.operator if j == 0 else '+='
                output.append(lhs + operator + '/' + _command(token, guard))
            appended_lists.extend(extra_lists)
        index = end
    if not compared and len(samples) < 2:
        raise SkillAplGenerationError('该专精的快照与默认 APL 缺少可比较的伤害技能')
    content = '\n'.join(output + appended_lists) + '\n'
    _, _, errors = validate_document(content)
    if errors:
        raise SkillAplGenerationError(f'生成的 APL 未通过结构校验，第 {errors[0].range.start.line} 行：{errors[0].message}')
    return content

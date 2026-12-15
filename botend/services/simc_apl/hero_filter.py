"""只依据确定的英雄天赋事实裁剪 APL，运行时条件保持未知。"""

from dataclasses import replace
from decimal import Decimal
import re

from botend.constants.hero_talents import HERO_SUBTREE_ID_TO_NAME, hero_subtree_name_zh
from .ast import BinaryExpression, IdentifierExpression, NumberExpression, UnaryExpression
from .narrative import list_title
from .condition_rendering import expression_source
from .hierarchy import label_groups


def hero_slug(name):
    return re.sub(r'[^a-z0-9]+', '_', name.lower().replace("'", '').replace('-', '')).strip('_')


# 正式服与 PTR trait_data 中位于英雄树首行的分流节点。仅凭树归属不能认定已学习。
_ROOT_SPELLS = {
    43: {471876}, 44: {466930, 466932}, 40: {443739}, 41: {431044},
    54: {455630, 444995}, 36: {436335}, 58: {445465, 445468}, 59: {428514},
    60: {444767}, 61: {434969}, 62: {436358},
}


def _known_identifier(name, hero_id, symbols):
    parts = name.split('.')
    if len(parts) == 2 and parts[0] == 'hero_tree':
        found = next((sid for sid, label in HERO_SUBTREE_ID_TO_NAME.items()
                      if hero_slug(label).replace('_', '') == parts[1].replace('_', '')), None)
        return None if found is None else int(found == hero_id)
    if parts[0] == 'talent' and len(parts) in (2, 3):
        if len(parts) == 3 and parts[2] not in ('enabled', 'rank'):
            return None
        talent = symbols.get(('talent', parts[1])) or {}
        owners = talent.get('hero_tree_ids') or []
        if owners == [hero_id] and talent.get('spell_id') in _ROOT_SPELLS.get(hero_id, ()):
            return 1
        # 选了某棵树不代表学习了其中所有可选节点；只排除另一棵树。
        if owners and hero_id not in owners:
            return 0
    return None


def _number(node):
    return Decimal(node.value) if isinstance(node, NumberExpression) else None


def _literal(value, node):
    return NumberExpression(str(int(value)), node.range)


def simplify_hero_condition(node, hero_id, symbols, boolean_context=True):
    if isinstance(node, IdentifierExpression):
        known = _known_identifier(node.name, hero_id, symbols)
        return node if known is None else _literal(known, node)
    if isinstance(node, UnaryExpression):
        operand = simplify_hero_condition(node.operand, hero_id, symbols, node.operator == '!')
        value = _number(operand)
        if node.operator == '!' and value is not None:
            return _literal(not value, node)
        return replace(node, operand=operand)
    if not isinstance(node, BinaryExpression):
        return node
    logical = node.operator in ('&', '|')
    left = simplify_hero_condition(node.left, hero_id, symbols, logical)
    right = simplify_hero_condition(node.right, hero_id, symbols, logical)
    a, b = _number(left), _number(right)
    if logical and a is not None and b is not None:
        return _literal(bool(a) and bool(b) if node.operator == '&' else bool(a) or bool(b), node)
    if node.operator == '&':
        if a == 0 or b == 0:
            return _literal(0, node)
        if boolean_context and a is not None:
            return right
        if boolean_context and b is not None:
            return left
    if node.operator == '|':
        if a is not None and a != 0 or b is not None and b != 0:
            return _literal(1, node)
        if boolean_context and a == 0:
            return right
        if boolean_context and b == 0:
            return left
    if a is not None and b is not None:
        comparisons = {'=': a == b, '!=': a != b, '>': a > b, '<': a < b,
                       '>=': a >= b, '<=': a <= b}
        if node.operator in comparisons:
            return _literal(comparisons[node.operator], node)
    return replace(node, left=left, right=right)


def filter_options(options, hero_id, symbols):
    check = options.get('if')
    if not hero_id or not check or not check.expression:
        return options
    expression = simplify_hero_condition(check.expression, hero_id, symbols)
    known = _number(expression)
    if known == 0:
        return None
    result = dict(options)
    if known is not None:
        result.pop('if')
    else:
        result['if'] = replace(check, expression=expression)
    return result


# 仅在调用图已证明唯一归属后解释缩写，短名称不参与裁剪。
_ALIASES = {
    'mountain_thane': 'thane', 'sunfury': 'sf', 'frostfire': 'ff', 'spellslinger': 'ss',
    'dark_ranger': 'dr', 'sentinel': 'sent', 'pack_leader': 'pl', 'elunes_chosen': 'ec',
    'keeper_of_the_grove': 'kotg', 'annihilator': 'anni', 'aldrachi_reaver': 'ar',
    'sanlayn': 'san', 'hellcaller': 'hc', 'soul_harvester': 'sh', 'diabolist': 'dia',
    'stormbringer': 'sb', 'scalecommander': 'sc', 'flameshaper': 'fs',
}


# 已核实的英雄子列表词汇，仅用于归属明确的入口。
_HERO_PHASES = {
    'combustion': '燃烧阶段', 'filler': '填充技能', 'fillers': '填充技能', 'execute': '斩杀阶段',
    'glaive_cycle': '战刃循环', 'quick_consume': '快速消耗', 'generate_fury': '产生恶魔之怒',
    'pre_meta_spb': '变形前准备幽魂炸弹', 'voidfall_spending': '虚落消耗阶段',
    'meta_entry': '进入变形', 'hunt_entry': '恶魔追击起手', 'filler_no_spend': '填充技能（保留资源）',
    'big_coc': '天神御身阶段', 'build': '积攒连击点数', 'fb': '火焰吐息',
    'gift': '萨莱因之赐', 'opener': '起手', 'single': '单体', 'tarswap': '切换目标',
}


def label_hero_paths(groups, symbols, allowed, selected):
    """沿原始入口按树求可达集合，多入口合并，未知条件保留。"""
    targets = {target for group in groups.values() for target, _, _ in group['calls']}
    roots = {key for key in groups if key in (None, 'precombat') or key not in targets}
    owners = {key: set() for key in groups}
    for hero in allowed or HERO_SUBTREE_ID_TO_NAME:
        pending = list(roots)
        while pending:
            key = pending.pop()
            if key not in groups or hero in owners[key]:
                continue
            owners[key].add(hero)
            blocked = set()
            for target, options, action in groups[key]['calls']:
                current = filter_options(options, hero, symbols)
                if current is None:
                    continue
                check = current.get('if')
                condition = expression_source(check.expression) if check else ''
                if '' in blocked or condition and condition in blocked:
                    continue
                pending.append(target)
                # 仅在英雄条件化简后证明前置 run 已接管时，排除相同门槛的后续入口。
                if (action == 'run_action_list' and target in groups and current != options
                        and not set(current) - {'name', 'if'} and (not check or condition)):
                    blocked.add(condition)
    if selected and (not allowed or selected in allowed):
        excluded = {key for key, heroes in owners.items() if heroes and selected not in heroes}
        for group in groups.values():
            group['rows'] = [row for row in group['rows'] if row.get('target') not in excluded]
    # 单树内已由增益条件确认的阶段拥有更具体的含义，保留阶段及其分流标题。
    if selected:
        slug = hero_slug(HERO_SUBTREE_ID_TO_NAME.get(selected, ''))
        if slug in groups and owners[slug] == {selected}:
            groups[slug]['label'] = '常规优先级'
    label_groups(groups, symbols)
    for key, group in groups.items():
        if key in roots or len(owners[key]) != 1 or (allowed and len(allowed) == 1):
            continue
        if selected and (group['label'] in ('阶段分流', '优先级调度') or group['label'].endswith(('期间', '之外'))):
            continue
        hero = HERO_SUBTREE_ID_TO_NAME[next(iter(owners[key]))]
        slug = hero_slug(hero)
        alias = _ALIASES.get(slug)
        # 生成列表保留分流编号，避免同一入口下多个不同范围的列表重名。
        generated = re.fullmatch(r'wd_(.+)_t(\d+)_\d+', key.lower())
        name = generated[1] if generated else key.lower()
        parts = name.split('_')
        if name in ('thane', 'slayer') and name in (slug, alias):
            # 狂暴战成对入口还须核实单目标判定。
            suffix = 'st' if key + '_aoe' in groups and all(
                'if' in opts and 'active_enemies=1' in opts['if'].value.split('&')
                for parent in groups.values() for target, opts, _ in parent['calls']
                if target == key) else ''
        elif name in (slug, alias) or (slug == 'soul_harvester' and name == 'soulharvest'):
            suffix = ''
        elif name.endswith('_' + slug):
            suffix = name[:-len(slug) - 1]
        elif name.startswith(slug + '_'):
            suffix = name[len(slug) + 1:]
        elif alias and alias in parts:
            suffix = '_'.join(part for part in parts if part != alias)
        elif alias and name in {alias + mode for mode in ('st', 'aoe', 'cleave')}:
            suffix = name[len(alias):]
        else:
            suffix = name
        title = hero_subtree_name_zh(hero)
        if suffix:
            detail = _HERO_PHASES.get(suffix) or list_title(suffix)
            if detail == suffix and group['label'] != key and not generated:
                detail = group['label']
            if detail != title:
                title += ' · ' + detail
        if generated:
            title += f' · 分组 {generated[2]}'
        group['label'] = title
    return targets


def reachable_groups(groups, original_targets):
    """从原始入口出发，删除筛选后不可达的组；不按列表名称猜测归属。"""
    roots = {key for key in groups if key in (None, 'precombat') or key not in original_targets}
    if not roots or any(r.get('unsupported') for g in groups.values() for r in g['rows']):
        return groups
    reachable, pending = set(), list(roots)
    while pending:
        key = pending.pop()
        if key in reachable or key not in groups:
            continue
        reachable.add(key)
        pending.extend(row['target'] for row in groups[key]['rows'] if row.get('target') is not None)
    return {key: group for key, group in groups.items() if key in reachable}

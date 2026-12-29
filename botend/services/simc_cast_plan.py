"""普通私有模拟的单次动作序列。仅从同服、同专精的系统循环选取主动动作。"""
import re

from botend.models import SimcApl, SimcAplSymbolScope
from .simc_apl.translation import CONTROL_ACTIONS
from .simc_player_config import canonical_simc_profile_identity, canonical_simc_spec_identity

TOKEN = re.compile(r'[a-z][a-z0-9_]{0,79}')
ACTION = re.compile(r'(?mi)^\s*actions(?:\.\w+)?\s*\+?=\s*/?([a-z]\w*)\s*(?=,|#|$)')
CONTROL = CONTROL_ACTIONS | {'lm_finish_v1', 'sequence', 'restart_sequence', 'swap_action_list', 'wait_until_ready',
                             'wait_for_cooldown', 'use_action_list', 'cancel_form', 'auto_shot',
                             'flask', 'food', 'augmentation', 'apply_weapon', 'external_buff',
                             'ancestral_call', 'berserking', 'blood_fury', 'fireblood', 'arcane_torrent',
                             'lights_judgment', 'bag_of_tricks', 'arcane_pulse', 'rocket_barrage',
                             'berserking_troll', 'shadowmeld', 'stoneform', 'quaking_palm', 'haymaker'}
ROOT = re.compile(r'(?im)^([ \t]*actions[ \t]*)(\+?=)[ \t]*/?')


def foreign_plan(task, user):
    return task.user_id != user.pk and isinstance(task.simulation_params, dict) and 'cast_plan' in task.simulation_params


def pool(spec, ptr, *, display=False):
    actor, short = canonical_simc_spec_identity(spec)
    if not actor or not short:
        return [] if display else set()
    stems = SimcApl.objects.filter(is_active=True, is_system=True, owner_user_id__isnull=True,
                                   is_selectable=True, spec__in=[f'{actor}_{short}', short])
    stems = stems.filter(source__in=SimcApl.PTR_SOURCES) if ptr else stems.exclude(source__in=SimcApl.PTR_SOURCES)
    tokens = set()
    for apl in stems:
        if canonical_simc_profile_identity(apl.spec, apl.class_name) != (actor, short):
            continue
        sources = [apl.content]
        if apl.source == SimcApl.SOURCE_PTR_PREPARED:
            scope = apl._ptr_hero_coverage()
            variants = scope.get('talent_content_variants') or {}
            sources.extend(variants[key] for key in scope.get('verified_talent_hashes', ()) if key in variants)
        for source in sources:
            tokens.update(t for t in ACTION.findall(source) if TOKEN.fullmatch(t) and t not in CONTROL)
    if not display:
        return tokens
    metadata = skill_labels(actor, short, tokens)
    from .combat_replay_activity import spell_icons
    icons = spell_icons({sid for _, sid in metadata.values() if sid}) if metadata else {}
    return [dict(skill=t, name=metadata.get(t, ('',))[0] or t,
                 icon=icons.get(metadata.get(t, ('', None))[1], ''))
            for t in sorted(tokens, key=lambda t: (not metadata.get(t, ('',))[0], t))]


def skill_labels(actor, short, tokens):
    metadata = {}
    scopes = SimcAplSymbolScope.objects.filter(
        is_active=True, symbol__is_active=True, symbol__symbol_kind='action',
        symbol__token__in=tokens, class_key=actor, spec_key__in=['', short, f'{actor}_{short}']).order_by('spec_key', 'id')
    for token, name, sid in scopes.values_list('symbol__token', 'name_zh', 'spell_id'):
        prev = metadata.get(token, ('', None))
        metadata[token] = (name or prev[0], sid or prev[1])
    return metadata


# 只提取主表的自动攻击和明确的战前准备。保留整行动作条件，不提升子表内的动作。
AUTO = re.compile(r'(?im)^[ \t]*actions[ \t]*\+?=[ \t]*/?((?:auto_attack|auto_shot)(?=[,/\s#]|$).*)$')
SETUP = re.compile(r'(?im)^[ \t]*actions\.precombat[ \t]*\+?=[ \t]*/?'
                   r'((?:cat_form|bear_form|moonkin_form|battle_stance|berserker_stance|defensive_stance|'
                   r'summon_pet|raise_dead|summon_water_elemental)(?=[,/\s#]|$).*)$')


def _startup(apl, only):
    result = []
    for key, rows in [('actions.precombat', SETUP.findall(apl) if only else []), ('actions', AUTO.findall(apl))]:
        for i, row in enumerate(rows):
            if '/' in row.split('#')[0] or (only and 'variable.' in row.split('#')[0]):
                raise ValueError('自动攻击或战前准备包含复合动作或变量依赖，请更换 APL')
            result.append(key + ('+=/' if i else '=') + row)
    return result


def compile_plan(plan, apl, allowed=None):
    if plan == {'mode': 'default', 'steps': []}:
        if not ROOT.search(apl) or re.search(r'(?im)^\s*default_actions\s*=|\blm_(?:cursor|cast_|pause_)', apl):
            raise ValueError('基准需要显式的原循环主表')
        return apl
    if (not isinstance(plan, dict) or set(plan) != {'mode', 'steps'}
            or plan['mode'] not in ('opener', 'only', 'timed', 'sequence') or not isinstance(plan['steps'], list)
            or not plan['steps']):
        raise ValueError('请添加步骤并选择结束方式')
    actions = []
    skills = 0
    for i, step in enumerate(plan['steps'], 1):
        if isinstance(step, dict) and set(step) == {'skill'}:
            token = step['skill']
            if (not isinstance(token, str) or not TOKEN.fullmatch(token) or token in CONTROL
                    or (allowed is not None and token not in allowed)):
                raise ValueError(f'第 {i} 步不属于当前专精的技能池，请移除或更换')
            skills += 1
            actions.append(token)
        elif (isinstance(step, dict) and set(step) == {'wait'} and type(step['wait']) is int
              and 100 <= step['wait'] <= 10000 and step['wait'] % 100 == 0):
            actions.append(f"wait,sec={step['wait'] / 1000:.1f}")
        else:
            raise ValueError(f'第 {i} 步无效，等待需为 0.1 至 10 秒，精确到 0.1 秒')
    if not skills:
        raise ValueError('至少添加一个施法技能')
    # 旧任务重建必须保留逐表原文。新增模式用主表共享游标，步骤不占子表位。
    legacy = plan['mode'] in ('opener', 'only') and len(actions) <= 40
    only = plan['mode'] in ('only', 'sequence')
    # 原生 sequence 在检查子动作的冷却和资源时可能一直阻塞。进入子表先递增游标，
    # 若不可施放，call_action_list 直接继续。用 add 避免常量折叠跨轮跳过整个起手。
    if not only:
        roots = list(ROOT.finditer(apl))
        if (not roots or any(m[2] == '=' for m in roots[1:])
                or re.search(r'(?im)^\s*default_actions\s*=|\blm_(?:cursor|cast_|pause_)', apl)):
            raise ValueError('所选 APL 缺少唯一的主循环入口或与序列冲突，请更换或使用仅序列')
        if legacy and len(set(re.findall(r'(?im)^\s*actions\.(\w+)', apl))) + len(actions) > 60:
            raise ValueError('原循环分支较多，请减少步骤或使用仅序列')
    lines = _startup(apl, only)
    has_auto = any(line.startswith('actions=') for line in lines)
    if not legacy:
        # 选中后下次求值先前进一步；不可用时当场推进。每行独立命名，原生记录保留序号。
        prefix = 'actions+=/' if has_auto else 'actions='
        lines.append(f'{prefix}variable,name=lm_cursor,op=add,value=1,if=variable.lm_cursor<={len(actions)}')
    for i, token in enumerate(actions, 1):
        name = f'lm_cast_{i:02}'
        if not legacy:
            lines.extend([f'actions+=/sequence,name={name},if=variable.lm_cursor={i}:{token}',
                          f'actions+=/variable,name=lm_cursor,op=add,value=1,if=variable.lm_cursor={i}'])
            continue
        # 普通 wait 不进入代表序列，单独包装使报告保留这次等待的时间和编号。
        if token.startswith('wait,'):
            token = f'sequence,name=lm_pause_{i:02}:' + token
        prefix = 'actions=' if i == 1 and not has_auto else 'actions+=/'
        lines.extend([f'{prefix}call_action_list,name={name},if=variable.lm_cursor<{i}',
                      f'actions.{name}=variable,name=lm_cursor,op=add,value=1',
                      f'actions.{name}+=/{token}'])
    block = '\n'.join(lines)
    if plan['mode'] == 'sequence':
        return block + '\nactions+=/lm_finish_v1'
    if plan['mode'] == 'only':
        return block + '\nactions+=/wait,sec=1'
    # 主表可能只有自动攻击。把序列放在原主表入口，保留其余行的相对顺序。
    before, body = apl[:roots[0].start()], apl[roots[0].start():]
    tail = ROOT.sub('actions+=/', AUTO.sub('', body), count=1)
    return before + block + '\n' + tail


def prepare(params, profile, apl, private):
    if not private or params.get('additional_simc_input'):
        raise ValueError('施法序列仅支持普通模拟，请清空额外 SimC 输入')
    actor, spec = canonical_simc_profile_identity(profile.spec, profile.class_name)
    from django.conf import settings
    compiled = compile_plan(params['cast_plan'], apl['content'], pool(f'{actor}_{spec}', profile.use_ptr))
    budget = settings.DATA_UPLOAD_MAX_MEMORY_SIZE
    if budget and len(compiled.encode('utf-8')) > budget:
        raise ValueError(f'展开后的动作输入超过 {budget} 字节，请缩短编排')
    if params['cast_plan']['mode'] == 'sequence':
        # 独立保护截止，不拿玩家在时间模式选择的时长截断序列。
        steps = params['cast_plan']['steps']
        params['sequence_requested_time'] = params.get('max_time', 30)
        params['max_time'] = min(86400, max(600, 60 + sum(15 if 'skill' in s else 10 for s in steps)))
    params['vary_combat_length'] = 0

"""风暴使者可选拟合参数。授权和执行验真沿用方案流程。"""
from hashlib import sha256
import re

from simc_patches.variants.enhancement125 import variant as v
from .simc_trinket34 import require

KEY = 'enhancement125'  # 仅保留已发布的独立节点旧凭据
SPEC = 'shaman_enhancement'
CODES = {
    (1, 300): 'ab07e995180382a2cd763143ecaffed2a55fec9e1fe92d410419cf9899f4bae6',
    (8, 120): '2a621d31bfb8c7c5d8828fa208878f561704ec3201172500aae1c2e38c76e992',
}


def eligible(slot):
    config = slot.scheme.config
    return bool(config.use_ptr and config.spec_key == SPEC and slot.current_id
                and matches_scope(slot.current.snapshot, slot.current.talent))


def matches_scope(inputs, talent):
    params = inputs['simulation_params']
    code = CODES.get((params.get('desired_targets'), params.get('max_time')))
    return (talent is not None and inputs['spec'] == SPEC and inputs['use_ptr'] is True and params.get('iterations') == 10000
            and code == sha256(talent.talent.strip().encode()).hexdigest())


def bind_option(code, fit):
    # 已通过原生校验的 APL 保持不动。开关只能插入当前玩家的动作段之前。
    require(type(fit) is bool and v.OPTION not in code.lower(), '重复或非法的毁灭之风选项')
    if not fit:
        return code
    start = re.search(r'(?m)^actions[.+=]', code)
    require(start, '缺少循环动作段')
    return code[:start.start()] + f'{v.OPTION}={int(fit)}\n' + code[start.start():]

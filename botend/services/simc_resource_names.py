"""自动生成的模拟资源短名。来源细节保存在采样和选优记录中。"""

from botend.constants.wow import CLASS_CN, SPEC_CN
from botend.services.simc_hero_talents import _simc_spec_identity


def spec_title(spec, ptr=False):
    pair = _simc_spec_identity(spec)
    label = SPEC_CN[pair[1]] + CLASS_CN[pair[0]] if pair else spec
    return ('PTR ' if ptr else '') + label


def scene_title(hero, ptr, targets):
    purpose = '单体' if targets == 1 else '大秘境'
    return f"{hero} · {'PTR ' if ptr else ''}{purpose}"


def unique_title(title, used):
    if title not in used:
        return title
    number = 2
    while f'{title} {number}' in used:
        number += 1
    return f'{title} {number}'

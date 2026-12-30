"""模拟场景在前后台使用相同的展示规则。"""

from django import template

from botend.services.simc_scenario_display import result_apl_name, scenario_label

register = template.Library()
register.simple_tag(scenario_label, name='simc_scenario_label')

register.simple_tag(result_apl_name, name='simc_apl_name')


@register.simple_tag
def scheme_heading(scheme, slots):
    """仅折叠切换时按固定格式拼入旧专用名的标题。"""
    from botend.models import SimcApl
    from botend.services.simc_schemes import hero

    for slot in slots:
        row = slot.current
        if row and row.apl.source in SimcApl.RESULT_SOURCES and row.scheme_trial.imported:
            original = f'{hero(row.talent) or "英雄树未记录"} · {row.talent.name} · {row.apl.name}'[:100]
            if scheme.title == original:
                return row.talent.name
    return scheme.title

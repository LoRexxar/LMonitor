"""仅给已经授权、已展示的成绩附加提示。"""
import re
from collections import defaultdict

from django import template

from botend.constants.hero_talents import HERO_SUBTREE_ID_TO_NAME, hero_subtree_name_zh
from botend.models import SimcKnownIssue

register = template.Library()


@register.simple_tag
def issue_catalog(use_ptr, spec=None):
    qs = SimcKnownIssue.public().filter(use_ptr=bool(use_ptr))
    if spec is not None:
        qs = qs.filter(spec=spec)
    return decorate(qs)


def decorate(qs):
    from botend.services.simc_reference import reference_spec_catalog
    items = list(qs.defer('history').order_by('spec', 'pk'))
    if items:
        specs = reference_spec_catalog()[1]
        for item in items:
            item.label = specs.get(item.spec, {}).get('label', item.spec)
            item.metric_label = ('仅改时长' if item.magnitude.startswith('仅改时长，') else
                                 '单项对照' if item.direction == 'partial' else '模拟对照')
            item.metrics = impact_rows(item.magnitude)
            item.peak = max((abs(float(value[:-1].replace('−', '-')))
                             for _, one, eight in item.metrics for value in (one, eight)
                             if value.endswith('%')), default=0)
            item.local_label = {'本站已规避并重算': '已重算', '本站已规避': '已规避',
                                '本站保留模拟': '保留', '本站未修': '未修'}.get(
                                    item.mitigation_summary, '见说明' if item.mitigation else '待核')
            item.hero_name = hero_subtree_name_zh(HERO_SUBTREE_ID_TO_NAME.get(item.hero, ''))
    return items


@register.simple_tag
def issue_map(rows, catalog=None):
    scopes = [row['issue_scope'] for row in rows if row.get('issue_scope')]
    matches = {}
    if not scopes:
        return matches
    issues = defaultdict(list)
    if not isinstance(catalog, list):
        catalog = decorate(SimcKnownIssue.public().filter(
            spec__in={s[1] for s in scopes}, use_ptr__in={s[2] for s in scopes}))
    for item in catalog:
        if not item.summary_only:
            issues[item.spec, item.use_ptr].append(item)
    # 版本和文件摘要仅记录核验依据，范围由分服、专精、英雄树和目标数决定。
    for pk, spec, ptr, hero, targets, *_ in scopes:
        matches[pk] = [item for item in issues.get((spec, ptr), ())
                       if (not item.hero or item.hero_name == hero) and (not item.targets or item.targets == targets)]
    return matches


@register.filter
def issue_kinds(items):
    return sorted({item.public_kind for item in items})


@register.filter
def issues_for(mapping, key):
    return mapping.get(key, ())


# 仅解析明确写出目标和数值的录入格式。其他自由文本保留原文，不推断归属。
_PERCENT = r'[+−-]\d+(?:\.\d+)?%'
_HERO = '|'.join(re.escape(hero_subtree_name_zh(name)) for name in HERO_SUBTREE_ID_TO_NAME.values())


def impact_rows(text):
    body = text.removeprefix('旧版单项开关对照，').removeprefix('仅改时长，').removesuffix('频率待核。').rstrip('。')
    if not body:
        return []
    pairs = body.startswith('单体 / 八目标分别为')
    body = body.removeprefix('单体 / 八目标分别为')
    spread = body.startswith('八目标') and not re.match(r'八目标\s*[+−-]', body)
    if spread:
        body = body[3:]
    values = {}
    for part in body.split('，'):
        if pairs:
            match = re.fullmatch(rf'({_HERO})\s*({_PERCENT})\s*/\s*({_PERCENT})', part)
            if not match:
                return []
            hero, one, eight = match.groups()
            values[hero] = [one, eight]
        elif part == '两树八目标均在误差内' and len(values) == 2:
            for pair in values.values():
                pair[1] = '误差内'
        else:
            target = '' if spread else '(单体|八目标)'
            match = re.fullmatch(rf'({_HERO})?{target}\s*({_PERCENT})', part)
            if not match or (spread and not match[1]):
                return []
            pair = values.setdefault(match[1] or '', ['', ''])
            pair[int(spread or match[2] == '八目标')] = match.groups()[-1]
    return [(hero, *pair) for hero, pair in values.items()]


@register.simple_tag
def metric_width(bug, value):
    if not bug.peak or not value.endswith('%'):
        return 0
    return round(abs(float(value[:-1].replace('−', '-'))) * 100 / bug.peak)


@register.simple_tag
def issue_amount(bug, scope):
    if not bug.metrics:
        if bug.magnitude:
            return '见说明'
        return {'high': '偏高', 'low': '偏低', 'mixed': '随条件'}.get(bug.direction, '待量化')
    if scope:
        hero, targets = scope[3:5]
        for name, one, eight in bug.metrics:
            if not name or name == hero:
                return {1: one, 8: eight}.get(targets) or '待量化'
        return '待量化'
    figures = [v for _, one, eight in bug.metrics for v in (one, eight) if v.endswith('%')]
    if len(figures) == 1:
        return ('单体 ' if bug.metrics[0][1] else '8目标 ') + figures[0]
    figures.sort(key=lambda x: float(x[:-1].replace('−', '-')))
    return figures[0] + ' 至 ' + figures[-1]


@register.filter
def count_kind(items, kind):
    return sum(item.public_kind == kind for item in items)


@register.filter
def prose(text):
    return re.sub(r'https?://\S+', '', text).rstrip().removesuffix('作者实测').strip()


@register.filter
def references(bug):
    text = ' '.join((bug.source, bug.impact, bug.mitigation, bug.measurement_basis, bug.magnitude))
    return re.findall(r'https?://[^\s<>"，。]+', text)

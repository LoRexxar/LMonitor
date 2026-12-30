"""仅给已经授权、已展示的成绩附加提示。"""
from collections import defaultdict

from django import template

from botend.constants.hero_talents import HERO_SUBTREE_ID_TO_NAME, hero_subtree_name_zh
from botend.models import SimcKnownIssue, SimulationRun

register = template.Library()


def affected(issue, hero, targets, build, revision, digest):
    if issue.hero and hero_subtree_name_zh(HERO_SUBTREE_ID_TO_NAME.get(issue.hero, '')) != hero:
        return False
    if issue.targets and issue.targets != targets:
        return False
    if not build or issue.build not in (build, build.split('.')[-1]):
        return False
    if issue.digest and not (digest or '').lower().startswith(issue.digest.lower()):
        return False
    if issue.revision:
        return (revision or '').lower().startswith(issue.revision.lower())
    return issue.public_kind == 'wow'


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
    # 老成绩若没有推荐版本，只认实际成功执行的版本，不使用当前后端配置。
    missing = [pk for pk, spec, ptr, _, _, build, rev, digest in scopes
               if (spec, ptr) in issues and (not build or not rev or
                   (not digest and any(item.digest for item in issues[spec, ptr])))]
    proofs = defaultdict(list)
    if missing:
        for pk, identity in SimulationRun.objects.filter(
                task__reference_simulation__pk__in=missing, status='completed').values_list(
                'task__reference_simulation__pk', 'result_summary__simc_identity'):
            proofs[pk].append(identity)
    for pk, spec, ptr, hero, targets, build, rev, digest in scopes:
        if len(proofs[pk]) == 1 and isinstance(proofs[pk][0], dict):
            identity = proofs[pk][0]
            if (identity.get('ptr') is ptr and (not rev or identity.get('revision') == rev)
                    and (not build or identity.get('build') == build)
                    and (not digest or identity.get('sha256') == digest)):
                digest = digest or identity.get('sha256')
                build = build or identity.get('build')
                rev = rev or identity.get('revision')
        matches[pk] = [item for item in issues.get((spec, ptr), ()) if affected(item, hero, targets, build, rev, digest)]
    return matches


@register.filter
def issue_kinds(items):
    return sorted({item.public_kind for item in items})


@register.filter
def issues_for(mapping, key):
    return mapping.get(key, ())

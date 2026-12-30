"""单方案循环只通过原公开授权及该场景的验收回执读取，不进入组合矩阵。"""
from django.db.models import Exists, Q

from botend.models import SimcApl, SimcSceneBatch, SimulationRun
from .simc_task_service import _compute_content_hash as digest

KEY = 'ptr-single-apl'


def chains():
    """从当前回执向前核对。只认被后继明确替换的已发布项，不收录待发或已回退项。"""
    rows = SimcSceneBatch.objects.filter(key__startswith=KEY + '-')
    states = dict(rows.values_list('key', 'coordinate'))
    for key, state in states.items():
        if not state.get('active'):
            continue
        chain = []
        while state:
            item = state.get('receipt')
            if not item or digest(item) != state.get('seal') or item['new'] != state.get('new'):
                break
            link = item.get('prior')
            if key != f"{KEY}-{link['new'] if link else item['old']}":
                break
            if chain:
                child = chain[-1]
                if (state.get('active') or state.get('superseded_by') != child['new']
                        or child['prior'] != predecessor(key, item)
                        or any(item[k] != child[k] for k in ('old', 'slot', 'original_seal', 'identity'))):
                    break
            chain.append(item)
            if not link:
                yield chain
                break
            if link['new'] >= item['new']:
                break
            key = link['key']
            state = states.get(key)


def predecessor(key, item):
    return dict(key=key, new=item['new'], seal=digest(item))


def active():
    for chain in chains():
        yield chain[0]


def original(item):
    from .simc_reference_rankings import _read_queryset
    return _read_queryset(archived_id=item['old']).filter(
        **item['slot'], **{'result__' + k: v for k, v in item['slot'].items()},
        config__use_ptr=True, apl_id=item['original_apl'], result__apl_id=item['original_apl'],
        result__signature=item['original_signature'], result__selection__winner=True)


def scoped_filter(archived_id=None):
    allowed = Q(pk__in=[])
    from botend.models import SchemeScene
    history = list(chains())
    previous = [r['new'] for chain in history for r in chain[1:]]
    current = set(SchemeScene.objects.filter(current_id__in=previous).values_list('current_id', flat=True)) if not archived_id else set()
    for chain in history:
        item = next((r for r in chain if r['new'] == archived_id), None) if archived_id else chain[0]
        if not archived_id and len(chain) > 1:
            item = next((r for r in chain[1:] if r['new'] in current), item)
        if not item:
            continue
        engine = item['identity']
        task, run, input_hash, artifact, html = item['measured']
        evidence = SimulationRun.objects.filter(
            pk=run, task_id=task, input_hash=input_hash, status='completed', lease_agent_id=engine['agent'],
            artifacts__pk=artifact, artifacts__content_hash=html, artifacts__task_id=task,
            artifacts__artifact_type='html_report').order_by().values('task_id')
        allowed |= Q(Exists(original(item)), **item['slot'], config__use_ptr=True,
                     **{'result__' + k: v for k, v in item['slot'].items()},
                     result__task__apl_id=item['apl'], result__task__apl_version_id=item['version'],
                     result__requested_by_id=item['owner'], result__task__user_id=item['owner'],
                     result__selection__source__original=item['old'],
                     result__selection__identity__sha256=engine['sha256'],
                     result_id=item['new'], result__signature=item['signature'],
                     result__task_id=item['task'], result__task_id__in=evidence, result__selection__winner=True,
                     result__selection__batch=KEY, result__apl_id=item['apl'], apl_id=item['apl'],
                     apl__source=SimcApl.SOURCE_PTR_RESULT, apl__is_selectable=False,
                     apl__validation_status=SimcApl.VALIDATION_VALID, apl__validated_content_hash=item['content'],
                     recommended_agent_id=engine['agent'], recommended_revision=engine['revision'],
                     recommended_sha256=engine['sha256'], recommended_build=engine['build'])
    return allowed


def previous_entry(result_id):
    from .simc_5ed import seal
    from .simc_reference_rankings import _read_queryset
    for chain in chains():
        item = chain[0]
        prior = next((r for r in chain[1:] if r['new'] == result_id), None)
        if not (prior or item['old'] == result_id):
            continue
        from .simc_scheme_publication import archive
        if _read_queryset().filter(result_id=item['new']).exists() or archive(item['new'], True):
            entry = original(item).first()
            if entry and seal(entry.result) == item['original_seal']:
                if not prior:
                    return entry
                previous = _read_queryset(archived_id=result_id, use_ptr=True, archived_single=True).first()
                if previous and seal(previous.result) == prior['new_seal']:
                    return previous


def slot(item, row):
    return all(getattr(row, k) == v for k, v in item['slot'].items())


def replacement_snapshot(item, row, config, scene, published):
    from . import simc_5ed, simc_reference_simulations as sim
    old = sim.SimcReferenceSimulation.objects.select_related('task', 'apl').get(pk=item['old'])
    if (not slot(item, row) or simc_5ed.seal(old) != item['original_seal']
            or simc_5ed.seal(row) != item['new_seal'] or row.apl_id != item['apl']):
        raise ValueError('单方案发布凭据发生变化')
    frozen = sim.snapshot(config, row.profile, row.talent, old.apl, scene, published_resources=published)
    simc_5ed.project_apl(frozen, old.apl, row.talent)
    if frozen != old.snapshot:
        raise ValueError('单方案原始输入已变化')
    frozen['resources']['apl'] = [row.apl_id, digest(sim.tasks._build_apl_payload(row.apl, row.talent))]
    return frozen

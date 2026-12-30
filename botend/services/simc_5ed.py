"""限定 71601 既有绑定的原生兼容凭据。原资料修订、名称、天赋码都不写回。"""
from pathlib import Path

from botend.models import SimcSceneBatch
from . import simc_release_71601 as old
from .simc_ptr_plans import invalid_workbench_talent

REV = '5ed15ac26a4bc46af5a8047d27c13142d4461f63'
CHAIN = 'ad24ebb6f3ba2c89814e1f40366f37b2e37822557c603bcf6badbdff0ebb697d'
PATCH = '1bcc527b7296b5d8497e66caa929645283bd44f7cf2f09910d29505dbcd5c49d'
KEY = 'compat-71601-' + REV
tasks = old.sim.tasks


def fingerprint(profile, talent, apl):
    return tasks._compute_content_hash([
        profile.pk, profile.source, profile.sync_version, tasks._build_profile_payload(profile),
        talent.pk, talent.system_key, talent.owner_user_id, talent.default_apl_id, tasks._build_talent_payload(talent),
        apl.pk, apl.source, apl.sync_version, apl.validation_revision, tasks._build_apl_payload(apl, talent)])


def approved_ids(revision):
    if revision != REV:
        return set()
    proof = SimcSceneBatch.objects.filter(key=KEY, coordinate__active=True).values_list('plan', flat=True).first()
    return {b[2] for b in proof['bindings'].values()} if proof and proof['chain'] == CHAIN else set()


def compatible(backend, profile, talent, apl):
    if backend.pk != old.BACKEND or backend.current_version != REV or not profile.use_ptr:
        return False
    if not old.SimcReferencePublication.objects.filter(
            spec_key=profile.spec, use_ptr=True, is_published=True, profiles=profile, talents=talent, apls=apl).exists():
        return False
    proof = SimcSceneBatch.objects.filter(key=KEY, coordinate__active=True).values_list('plan', flat=True).first()
    return bool(proof and proof['chain'] == CHAIN and fingerprint(profile, talent, apl) in proof['bindings'])


def revised(payload):
    """仅用于新版专用批次，保留非动作字段及其他专精的已验按码循环。"""
    spec = payload['spec']
    if spec not in ('deathknight_unholy', 'druid_guardian'):
        return payload
    text = payload['content']
    source = Path(__file__).parents[1] / 'data' / f'{spec}_5ed15ac.simc'
    lines = [line for line in text.splitlines() if not line.lstrip().startswith('actions')]
    return dict(payload, content='\n'.join([*lines, source.read_text(encoding='utf-8')]).strip() + '\n')


def public_bindings(native=None):
    configs = old.Config.objects.filter(settings_id=old.SETTINGS, use_ptr=True).select_related(
        'settings__backend', 'settings__template')
    by_spec = {c.spec_key: c for c in configs}
    pubs = old.SimcReferencePublication.objects.filter(use_ptr=True, is_published=True).prefetch_related(
        'profiles', 'talents', 'apls')
    proof = {}
    seen = set()
    nodes = {}
    if native:
        version = old.scenes.talent_version(True)
        if version.current_build != old.BUILD:
            raise ValueError('天赋库构建变化')
        provider = old.scenes.TalentMetadataProvider(talent_version=version)
    for pub in pubs:
        spec = pub.spec_key
        config = by_spec[spec]
        profile, = [p for p in pub.profiles.all() if p.is_active]
        apl, = [a for a in pub.apls.all() if a.is_active and a.is_selectable]
        if (config.backend_id != old.BACKEND or config.template_id != old.TEMPLATE
                or profile.sync_version != old.REV or apl.sync_version != old.REV
                or profile.source != tasks.SimcProfile.SOURCE_PTR_PREPARED
                or apl.source != old.SimcApl.SOURCE_PTR_PREPARED):
            raise ValueError(f'{spec} 原受管来源变化')
        seen.add(spec)
        for t in pub.talents.all():
            if invalid_workbench_talent(t):
                continue
            old.sim._public_resources(config, profile, t, apl)
            token = fingerprint(profile, t, apl)
            payload = tasks._build_apl_payload(apl, t)
            proof[token] = [spec, profile.pk, t.pk, apl.pk, old.digest(revised(payload)['content'])]
            if not native:
                continue
            if spec not in nodes:
                nodes[spec] = provider.get_decoder_node_list(old.scenes._simc_spec_identity(spec)[0])
            gear = tasks._build_profile_payload(profile)['player_equipment']
            hero = native.inspect_activated_hero(spec, gear, t.talent)
            if (t.pk, spec) == (1424, 'druid_guardian'):
                expected = 24
            else:
                expected, entries = old.scenes.verify_code(spec, t.talent, nodes[spec])
                old.scenes.check_observed_parents(entries, nodes[spec])
            if hero != expected:
                raise ValueError(f'{spec} 天赋 {t.pk} 激活树变化')
            for text in dict.fromkeys([payload['content'], revised(payload)['content']]):
                for targets in (1, 8):
                    native.validate_apl(gear, t.talent, apl=text, targets=targets)
    if len(seen) != 33 or len(proof) != 256:
        raise ValueError(f'原公开组合范围变化 {len(seen)} 专精、{len(proof)} 项')
    return proof

REFERENCE = 'reference-71601-5ed15ac'
REFERENCE8 = 'reference-71601-5ed15ac-bloodlust8'
TRINKETS = 'trinket34-71601-5ed15ac'


PUBLIC = 'published-reference-5ed15ac'


def publication():
    return SimcSceneBatch.objects.filter(key=PUBLIC, coordinate__active=True).values_list(
        'coordinate', flat=True).first() or {}


def is_reference(selection):
    from .simc_warlock9 import KEY as WARLOCK
    from .simc_single_apl import KEY
    return (selection or {}).get('batch') in (REFERENCE, REFERENCE8, WARLOCK, KEY)


def project_apl(frozen, apl, talent):
    payload = revised(tasks._build_apl_payload(apl, talent))
    frozen['resources']['apl'] = [apl.pk, tasks._compute_content_hash(payload)]


def seal(row):
    return tasks._compute_content_hash([
        row.pk, row.config_id, row.config.spec_key, row.scenario_id, row.profile_id, row.talent_id,
        row.apl_id, row.talent.owner_user_id, row.requested_by_id, row.task_id, row.task.user_id,
        row.signature, row.snapshot, row.selection, row.dps])


def archived(result_id):
    # 旧行与新行共用唯一索引槽。只有发布前确实可读且今天仍授权的同一组合可以回看。
    state = publication()
    successor = state.get('ids', {}).get(str(result_id))
    from .simc_single_apl import previous_entry
    prior = previous_entry(successor or result_id)
    if prior and not successor:
        return prior
    from .simc_warlock9 import SLOTS, published
    if not successor and result_id not in SLOTS:
        return None
    if result_id in SLOTS or successor in SLOTS:
        item = published().get('rows', {}).get(str(successor or result_id))
        if item:
            if not successor:
                state = {'archive': {str(result_id): item['old']}}
            elif not old.originals().filter(pk=successor, task__is_active=True, task__current_status=2,
                                            status='completed', selection__winner=True).exists():
                return None
            elif seal(old.originals().select_related('task').get(pk=successor)) != item['old']:
                return None
            successor = item['id']
    if not successor:
        return None
    row = old.originals().select_related('task').filter(
        pk=result_id, config__use_ptr=True, status='completed', task__is_active=True,
        task__current_status=2).first()
    if not row or seal(row) != state['archive'].get(str(result_id)):
        return None
    from .simc_scheme_publication import archive
    entry = prior or archive(successor, True) or old._read_queryset().filter(
        config_id=row.config_id, spec_key=row.config.spec_key, config__use_ptr=True, result_id=successor,
        result__selection__winner=True, scenario_id=row.scenario_id, profile_id=row.profile_id,
        talent_id=row.talent_id, apl_id=row.apl_id, result__config_id=row.config_id,
        result__scenario_id=row.scenario_id, result__profile_id=row.profile_id,
        result__talent_id=row.talent_id, result__apl_id=row.apl_id).first()
    if entry:
        entry.result = row
    return entry


def check_reference8_input(code, spec, *, single=False):
    from .simc_composer import SIMC_CLASS_RAID_BUFFS, SIMC_RAID_BUFF_VALUES
    enabled = {'bloodlust', *SIMC_CLASS_RAID_BUFFS.get(spec.split('_')[0], ())}
    expected = {f'override.{name}': str(int(name in enabled)) for name in SIMC_RAID_BUFF_VALUES}
    expected.update(optimal_raid='0', desired_targets='8', max_time='120', iterations='10000')
    if single:
        expected.update({f'override.{name}': '1' for name in SIMC_RAID_BUFF_VALUES})
        expected.update(desired_targets='1', max_time='300')
    fields = {}
    for line in code.splitlines():
        key, sep, value = line.partition('=')
        key = key.strip().lower()
        if sep and (key in expected or key.startswith('override.')):
            fields.setdefault(key, []).append(value.strip())
    if fields != {k: [v] for k, v in expected.items()}:
        if single:
            raise ValueError(f'{spec} 单体实际指令与全团辅不符')
        raise ValueError(f'{spec} 八目标实际指令与嗜血和职业团辅不符')


def in_flight(backend):
    """只看本批当前成员的未终结任务，历史失败、等待复核或验收不阻挡维护。"""
    if backend.current_version != REV:
        return False
    records = SimcSceneBatch.objects.filter(key__in=[REFERENCE, REFERENCE8, TRINKETS])
    for batch in records:
        identity = batch.plan['identity']
        if identity.get('revision') != REV or identity.get('patch') != PATCH or identity.get('agent') != 13:
            continue
        pending = tasks.SimcTask.objects.filter(backend=backend, current_status__in=[0, 1], is_active=True,
            execution_owner=tasks.SimcTask.EXECUTION_OWNER_AGENT, is_benchmark_task=True)
        ids = batch.coordinate['ids']
        if batch.key in (REFERENCE, REFERENCE8):
            pending = pending.filter(reference_simulation__pk__in=list(ids.values()),
                reference_simulation__status='submitted', reference_simulation__selection__batch=batch.key)
        else:
            pending = pending.filter(benchmark_case__execution_id__in=ids,
                benchmark_case__execution__completed_at__isnull=True, mode_params__trinket34__revision=REV)
        if pending.exists():
            return True
    return False

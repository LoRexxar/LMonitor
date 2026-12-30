"""只承认八个原公开号及经本地命令逐份实跑、发布的后继。"""
import hashlib
from pathlib import Path

from django.conf import settings
from django.db.models import Q

from botend.models import SimcSceneBatch, SimulationRun
from .simc_task_service import _compute_content_hash as seal

KEY = 'ptr-warlock9-5ed15ac'
BINARY = '0e552b62284d97baaa2e03608b6b042a9a8c36d361889c9748ec887c03f487c2'
BUILD_LOG = '66ec8e3e580a6f753ef99484518fd6b693458e1e1c81dea0f5f9a62bcdb26624'
LEDGER = '2ce037cb8548bfd82644dfff31128057ab6f5d769fd9922065385e2a85287710'
# 天赋、场景、原配装和循环
SLOTS = {
    8670: (1501, 3, 1659, 305), 8669: (1502, 3, 1659, 305),
    8765: (1500, 4, 1659, 305), 8791: (1503, 4, 1659, 305),
    8667: (1504, 3, 1660, 300), 8665: (1506, 3, 1660, 300),
    8790: (1505, 4, 1660, 300), 8789: (1507, 4, 1660, 300),
}


def report_path(task_id, run_id):
    name = f'simc_task_{task_id}_run_{run_id}.html'
    return Path(settings.BASE_DIR) / 'var' / 'simc_warlock9' / name


def report_bytes(artifact):
    path = report_path(artifact.task_id, artifact.run_id)
    if artifact.file_path != 'simc_warlock9/' + path.name or not path.is_file() or path.is_symlink():
        return None
    data = path.read_bytes()
    if len(data) == artifact.file_size and hashlib.sha256(data).hexdigest() == artifact.content_hash:
        return data


def published():
    state = SimcSceneBatch.objects.filter(key=KEY, coordinate__active=True).values_list('coordinate', flat=True).first()
    if not state or set(state['rows']) != set(map(str, SLOTS)) or len(state['others']) != 144:
        return {}
    from .simc_5ed import REV, CHAIN
    from simc_patches.variants.warlock9.variant import PATCH
    identity = state['identity']
    if (identity.get('patch') != PATCH['backend'][1] or identity.get('revision') != REV
            or identity.get('build') != '12.2.0.71601' or identity['sha256'] != BINARY
            or identity.get('executor') != 'local' or identity.get('chain') != CHAIN
            or identity.get('ledger') != LEDGER or identity.get('build_log') != BUILD_LOG
            or len(set(state['others'])) != 144 or len({r['id'] for r in state['rows'].values()}) != len(SLOTS)
            or state['current'] != [REV, BINARY, identity['build']]
            or state['receipt'] != seal({k: v for k, v in state.items() if k not in ('receipt', 'active')})):
        return {}
    return state


def local_filter():
    # 只给本批八个指定槽位的已验收本地执行单独授权。原节点租约校验不变。
    state = published()
    allowed = Q(pk__in=[])
    if not state:
        return allowed
    engine = state['identity']
    for old, item in state['rows'].items():
        talent, scenario, profile, apl = SLOTS[int(old)]
        allowed |= Q(result_id=item['id'], result__task_id=item['task'], result__signature=item['signature'],
                     result__dps=item['dps'], result__selection__winner=True, result__selection__batch=KEY,
                     result__selection__source__original=int(old), config__use_ptr=True,
                     result__task__execution_owner='local', recommended_agent__isnull=True,
                     recommended_revision=engine['revision'], recommended_sha256=engine['sha256'],
                     recommended_build=engine['build'], talent_id=talent, profile_id=profile,
                     scenario_id=scenario, apl_id=apl,
                     result__task__pk__in=SimulationRun.objects.filter(
                         pk=item['run'], lease_agent__isnull=True, status='completed', input_hash=item['input'],
                         result_summary__receipt=item['proof'], result_summary__valid=True,
                         resource_manifest__warlock9__sha256=engine['sha256'],
                         artifacts__content_hash=item['html'], artifacts__task_id=item['task'],
                         artifacts__artifact_type='html_report').order_by().values('task_id'))
    return allowed


def group_keys(rows):
    # 不覆盖真实二进制身份。仅按切换事务封存的同一批 144+8 个报告分组。
    from . import simc_enhancement125 as special
    if len({r.revision for r in rows if r.recommended}) < 2 and not any(
            r.recommended and r.revision[1] == special.v.BINARY for r in rows):
        return {}
    state = published()
    if not state:
        return {}
    new = {r['id'] for r in state['rows'].values()}
    prior = set(state['others'])
    from .simc_single_apl import active
    for item in active():
        if item['old'] in prior:
            prior.remove(item['old'])
            prior.add(item['new'])
    from botend.models import SchemeTrial
    for old, current in SchemeTrial.objects.filter(imported=True, result_id__in=prior | new).values_list(
            'result_id', 'version__slot__current_id'):
        if current:
            (prior if old in prior else new).add(current)
    identities = {tuple(state['prior']): prior, tuple(state['current']): new}
    keys = {r.pk: KEY for r in rows if r.recommended and r.pk in identities.get(r.revision, ())}
    keys.update(dict.fromkeys(special.approved(rows, state), KEY))
    return keys

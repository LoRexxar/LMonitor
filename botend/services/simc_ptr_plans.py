"""PTR 天赋的可选视图。只合并当前已授权的候选，不改变原始资源和任务身份。"""
import re
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path

from botend.constants.hero_talents import normalize_hero_subtree_names_zh

SCENE = 'wcl_ptr:scene:'
PLAN = SCENE + 'plan:'
LEGACY = SCENE + 'ptr-71601-6555dfda-5a98e961:'
# 本轮复验中直接采用的公开日志码，其他改点或保留码只标站内择优。
LOG_REPORTS = {5911, 5983, 5997, 6000, 6039, 6103, 6133, 6154, 8350, 8381, 8404, 8447}


# 单体和八目标双种子下动作、技能统计均一致。逐完整码限定，不忽略任意节点。
VERIFIED = {
    'deathknight_blood': {  # 致盲冰雨 / 违抗死亡
        '49907bfcdd00c3f89071e41ccdccb33a9fe2a286d92d105175af08f42ae60eff',
        '9675b3ce4db638621c68f9b84dfa0e9dfb6b70f4d41716c9fe56c45dd5eefcef',
    },
    'demonhunter_havoc': {  # 幽焰祛除、飞刃勇士 / 战刃大师、灵魂净化
        '593ac4a9dd7b3a8567329c061aabc3ec5eff3a1f8156bc9dae7c745d33641a4c',
        '2f5049d45e70b27ec8145a0e9550ea106532a719ecdd36dbf599c982ef1154b7',
    },
    'paladin_retribution': {  # 福佑召唤 / 神圣仪式
        '5b1966c891bbb7c82ef5ef8dd57047174f5950493dee1c8b70689106cfcfa825',
        'bb5e546dabd69f29bef262bbe949b064d3eb4b99fea0ec2e0f4417e36e195327',
    },
    'shaman_enhancement': {  # 喷流 / 图腾集中
        'ab07e995180382a2cd763143ecaffed2a55fec9e1fe92d410419cf9899f4bae6',
        '2a621d31bfb8c7c5d8828fa208878f561704ec3201172500aae1c2e38c76e992',
    },
}


def digest(code):
    return sha256(code.encode()).hexdigest()


def invalid_workbench_talent(row):
    # 仅拦截已核实缺少前置的原始系统码，不改变历史绑定或同编号的其他数据。
    return (row.pk == 816 and row.spec == 'demonhunter_devourer' and row.is_system
            and row.owner_user_id is None and row.is_ptr
            and digest(row.talent) == '23194fee678d9faa00a4e97b0ec164c16adf138c9687ca54929911f3ce0cf5e0')


def plan_key(spec, tree, code):
    return f'{PLAN}{spec}:{tree}:{digest(code)}'


@lru_cache(maxsize=1)
def _manifest():
    return json.loads((Path(__file__).parents[1] / 'data/simc_ptr_71601.json').read_bytes())


@lru_cache(maxsize=1)
def evidence():
    result = {}
    for row in _manifest():
        key = row['spec'], digest(row['code'])
        entry = result.setdefault(key, {'targets': set(), 'log': False, 'tree': row['tree']})
        entry['targets'].add(row['targets'])
        entry['log'] |= row['report'] in LOG_REPORTS
    return result


@lru_cache(maxsize=1)
def original_uses():
    targets = {}
    for row in _manifest():
        targets.setdefault((row['spec'], row['original']), set()).add(row['targets'])
    return targets


def purpose(targets):
    return {frozenset([1]): '单体', frozenset([8]): '八目标',
            frozenset([1, 8]): '单体 / 八目标'}[frozenset(targets)]


# 旧方案按原报告冻结的专精与完整码核实来源。场景用途与日志采样条件分别展示。
SCENE_SOURCES = {
    ('druid_feral', '5fe144c22cf5a234688f6320369fdb1371e9d85b497f952f08749c9be309b626'): 'WCL 区域 66（5 目标）',
    ('hunter_marksmanship', '47bbfd483b45b75eceb98e9369b9261ae436521daaf57f2687a2e62c89f32093'): 'WCL 大秘境',
}


def legacy_scene(key):
    return bool(re.fullmatch(r'wcl_ptr:scene:[0-9]+:[0-9a-f]{64}', key or ''))


def title(spec, code, heroes, key, original=''):
    key = key or ''
    if not key.startswith(('ptr_prepared:', 'wcl_ptr:', 'simc_upstream:ptr:')):
        return ''
    hero = ' / '.join(normalize_hero_subtree_names_zh(heroes or []))
    if key.startswith(SCENE):
        if not code:
            return ''
        identity = spec, digest(code)
        row = evidence().get(identity)
        raid = identity == ('deathknight_frost', 'aefd32225f560925744f86d284ef1424736210fc22c8f31b78a30244856fecf9')
        if legacy_scene(key):
            # 只接受生成器的用途词，日志场次、构建状态和自由文本均不参与命名。
            match = re.search(r'·\s*(?:PTR )?(单体|大秘境|多目标|八目标|[1-9]\d*目标)(?: \d+)?$', original or '')
            usage = match[1] if match else '场景模拟'
            source = SCENE_SOURCES.get(identity, 'WCL')
            sample = re.search(r' · PTR Zone 66 ([58])T$', original or '')
            if sample:
                source = f'WCL 区域 66（{sample[1]} 目标）'
                usage = '多目标参考'
            if ' · 站内模拟 · ' in (original or ''):
                source = '站内模拟'
            elif identity == ('deathknight_blood', '9675b3ce4db638621c68f9b84dfa0e9dfb6b70f4d41716c9fe56c45dd5eefcef'):
                return ' · '.join(filter(None, (hero, 'WCL 大秘境', '限时 +17')))
            elif identity in original_uses():
                usage = purpose(original_uses()[identity])
                if raid:
                    source = 'WCL 团本'
            return ' · '.join(filter(None, (hero, source, usage)))
        if not row or key not in (LEGACY + digest(code), plan_key(spec, row['tree'], code)):
            return ''
        source = 'WCL 大秘境 · 站内择优' if row['log'] else '站内模拟择优'
        if raid:
            source = 'WCL 团本 · 站内择优'
        label = source + ' · ' + purpose(row['targets'])
    elif key.startswith('wcl_ptr:'):
        label = 'WCL 大秘境' if key.startswith('wcl_ptr:mid2_aoe:') else 'WCL 实战 · 通用'
    elif key.startswith('simc_upstream:ptr:'):
        label = 'SimC 官方 · 通用'
    else:
        targets = original_uses().get((spec, digest(code))) if code else None
        label = 'SimC 基准 · ' + (purpose(targets) if targets else '通用')
        for provenance in ('WCL 团本 · 单体', 'WCL 大秘境', 'SimC 官方 · 通用', '站内换树 · 通用'):
            if (original or '').endswith(' · ' + provenance):
                label = provenance + ' · 基准'
                break
        if ':reference:' in key:
            label = 'SimC 资料'
    return ' · '.join(filter(None, (hero, label)))


def _read(row, field, default=None):
    return row.get(field, default) if isinstance(row, dict) else getattr(row, field, default)


def _set(row, field, value):
    if isinstance(row, dict):
        row[field] = value
    else:
        setattr(row, field, value)


def _points(spec, code, nodes):
    from .simc_scene_selection import verify_code, check_observed_parents
    hero, entries = verify_code(spec, code, nodes)
    check_observed_parents(entries, nodes)
    return hero, tuple(sorted(entries.items()))


def eligible_default(key, revision):
    key = key or ''
    return ':archive:' not in key and (not key.startswith('ptr_prepared:') or
                                       not revision or key.startswith(f'ptr_prepared:{revision}:'))


def current_version():
    from .simc_scene_selection import talent_version
    try:
        return talent_version(True)
    except ValueError:
        return None


def distinct_labels(rows):
    # 只为同一列表里同名但不能合并的受管方案加序号。序号不参与身份、排序或提交。
    labels = {}
    for row in rows:
        key = _read(row, 'system_key') or ''
        if key.startswith(('wcl_ptr:', 'ptr_prepared:', 'simc_upstream:ptr:')):
            label = _read(row, 'display_name')
            if label:
                labels.setdefault((_read(row, 'spec'), label), []).append(row)
    for (_, label), peers in labels.items():
        if len(peers) > 1:
            for index, row in enumerate(sorted(peers, key=lambda r: _read(r, 'id')), 1):
                _set(row, 'display_name', f'{label} · 方案 {index}')


def workbench_choices(rows, *, ptr, revision='', version=None, approved=()):
    """工作台先折叠已授权系统整码，再对当前 PTR 代表按同一循环核对异码。"""
    groups = {}
    for row in rows:
        managed = row.is_system and row.owner_user_id is None and row.spec and row.talent
        groups.setdefault((row.spec, row.talent) if managed else row.pk, []).append(row)

    def usable(row):
        key = row.system_key or ''
        return not row.is_ptr_reference and (not key.startswith('ptr_prepared:') or
                                             bool(revision and eligible_default(key, revision)) or
                                             (row.pk in approved and ":archive:" not in key))

    representatives, aliases, comparable = [], {}, []
    for group in groups.values():
        winner = min(group, key=lambda r: (not usable(r), r.is_ptr != ptr,
                                           not r.default_apl_id, r.pk))
        winner.alias_ids = []
        representatives.append(winner)
        aliases[winner.pk] = [r.pk for r in group if r is not winner]
        if ptr and winner.is_ptr and usable(winner) and winner.is_system and winner.owner_user_id is None:
            comparable.append(winner)

    hidden = set()
    if comparable and version:
        for winner in choices(comparable, version=version, same_apl=True):
            for pk in getattr(winner, 'alias_ids', ()):
                hidden.add(pk)
                aliases[winner.pk].extend([pk, *aliases[pk]])
    for row in representatives:
        if aliases[row.pk]:
            row.alias_ids = sorted(aliases[row.pk])
    return [row for row in representatives if row.pk not in hidden]


def choices(rows, selected=None, version=None, *, public=False, same_apl=False):
    """已选实体优先，别名仅在本次授权范围内有效。解码不确定时只合并完全相同的串。"""
    from .simc_hero_talents import _simc_spec_identity
    from botend.wow.talents.metadata import TalentMetadataProvider
    provider = TalentMetadataProvider(talent_version=version) if version else None
    nodes, groups, signatures = {}, {}, {}
    for row in rows:
        pk = _read(row, 'id')
        key = _read(row, 'system_key') or ''
        spec, code = _read(row, 'spec'), _read(row, 'talent')
        heroes = tuple(normalize_hero_subtree_names_zh(_read(row, 'hero_talent_names') or []))
        managed = _read(row, 'is_system') and _read(row, 'owner_user_id') is None
        if (not code or not (public or managed)
                or not (_read(row, 'use_ptr') or key.startswith(('ptr_prepared:', 'simc_upstream:ptr:', 'wcl_ptr:')))):
            groups[pk] = [row]
            continue
        if (spec, code) not in signatures:
            signature = code
            if provider:
                try:
                    cls = _simc_spec_identity(spec)[0]
                    if cls not in nodes:
                        nodes[cls] = provider.get_decoder_node_list(cls)
                    signature = _points(spec, code, nodes[cls])
                except (ValueError, KeyError, IndexError, TypeError):
                    pass
            signatures[spec, code] = signature
        group = (spec, heroes, signatures[spec, code])
        if (managed and getattr(version, 'current_build', None) == '12.2.0.71601'
                and digest(code) in VERIFIED.get(spec, ())):
            group = (spec, heroes, 'verified', _read(row, 'default_apl_id'))
        if same_apl:
            group = (group, _read(row, 'default_apl_id'))
        groups.setdefault(group, []).append(row)
    result = []
    selected_ids = set(selected) if isinstance(selected, (tuple, list, set)) else {selected}
    for group in groups.values():
        def priority(row):
            key = _read(row, 'system_key') or ''
            return (_read(row, 'id') not in selected_ids, not key.startswith((PLAN, LEGACY)),
                    not _read(row, 'default_apl_id'), _read(row, 'id'))
        winner = min(group, key=priority)
        if len(group) > 1:
            _set(winner, 'alias_ids', sorted(_read(r, 'id') for r in group if r is not winner))
            targets = set()
            for r in group:
                k = _read(r, 'system_key') or ''
                if k.startswith((PLAN, LEGACY)):
                    targets.update(evidence().get((_read(r, 'spec'), digest(_read(r, 'talent'))), {}).get('targets', ()))
            if (len(targets) == 2 and (_read(winner, 'system_key') or '').startswith((PLAN, LEGACY))
                    and _read(winner, 'spec') == 'shaman_enhancement'):
                _set(winner, 'display_name', ' · '.join([*_read(winner, 'hero_talent_names'), '站内模拟择优', purpose(targets)]))
        result.append(winner)
    distinct_labels(result)
    return result

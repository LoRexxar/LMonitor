import json
from pathlib import Path
from threading import Lock
from urllib.parse import urlencode
from ..core import require

TITLE = '天赋树与编解码'
API = '/portal/api/talents/simulator/'
ANCHORS = json.loads((Path(__file__).parents[1] / 'oracles/talent_anchors.json').read_text(encoding='utf8'))


def tree(client, branch, cls, spec, **params):
    data = client.get_json(API + '?' + urlencode({'class': cls, 'spec': spec, 'version': branch, **params}))
    require(data.get('success') is True and (data['class_name'], data['spec_name']) == (cls, spec),
            '天赋接口失败或专精回显错误')
    require(data['talent_version']['branch'] == branch, '天赋分支不符')
    return data


def nodes(data, kind):
    return [n for group in data['render_model']['trees'] if group['tree_type'] == kind for n in group['nodes']]


def verify_tree(data, cls, spec, seen, lock):
    skills = nodes(data, 'spec')
    require(len(skills) >= 25 and len(nodes(data, 'class')) >= 20, '专精或职业节点不足')
    require(len(data['hero_subtrees']) == 2, '英雄天赋树数量不为 2')
    physical = frozenset(n.get('talent_id') for n in skills)
    require(all(physical), '物理节点编号缺失')
    with lock:
        other = seen.setdefault(physical, spec)
    require(other == spec, f'与 {other} 的物理节点集合完全相同')
    for group in data['render_model']['trees']:
        for node in group['nodes']:
            name = (node.get('display_name') or '').strip()
            require(name and '未命名天赋' not in name, '存在空名称或未命名天赋')
    anchor = ANCHORS[cls][spec]
    names = {n['display_name'] for n in skills}
    missing = set(anchor['required_spells']) - names
    foreign = {spell for sibling, item in ANCHORS[cls].items() if sibling != spec
               for spell in item['required_spells'] if spell in names}
    require(not missing and not foreign, f'核心技能缺失 {sorted(missing)}，错入 {sorted(foreign)}')
    apex = {n['display_name'] for n in skills if n.get('is_apex_talent')}
    require(apex == {anchor['apex_name']}, '顶峰天赋不符，预期 ' + anchor['apex_name'])


def round_trip(client, branch, cls, spec):
    data = tree(client, branch, cls, spec)
    node = next((n for n in nodes(data, 'spec') if not n.get('parents') and not n.get('is_choice_node')
                 and not n.get('selected') and not n.get('is_apex_talent')), None)
    require(node, '未找到可选的专精起点')
    selected = {key: node[key] for key in ('tree_type', 'node_id', 'talent_id', 'spell_id')}
    selected['points'] = 1
    result = client.post_json(API + 'encode/', dict(class_name=cls, spec_name=spec, version=branch,
                                                     selected_nodes=[selected]))
    require(result.get('success') and result.get('build_code'), '天赋编码失败')
    decoded = tree(client, branch, cls, spec, code=result['build_code'])
    require(decoded['parse_status'] == 'success' and any(
        n.get('selected') and n['node_id'] == node['node_id'] and n['points'] == 1 for n in nodes(decoded, 'spec')
    ), '解码未还原所选节点')


def register(s):
    s.pages('/portal/talents/', '/portal/talents/?class=Warrior&spec=Arms&version=ptr')
    def inspect(branch, cls, spec, seen, lock):
        verify_tree(tree(s.client, branch, cls, spec), cls, spec, seen, lock)

    for branch in ('retail', 'ptr'):
        for cls, specs in ANCHORS.items():
            seen, lock = {}, Lock()
            for spec in specs:
                s.add('L2', f'{branch}/{cls}/{spec}', inspect, branch, cls, spec, seen, lock)
    for args in [('retail', 'Warrior', 'Arms'), ('ptr', 'Mage', 'Fire')]:
        s.add('L2', '编解码/' + '/'.join(args), round_trip, s.client, *args)

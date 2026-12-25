import re
from ..core import WarningResult, require
from .s02_talents import tree

TITLE = '配装与天赋版本'
BASE = '/portal/api/gear-builder/'


def check(client, branch, name, semantic):
    data = client.get_json(BASE + name + '/?branch=' + branch)
    require(data.get('success') is True, '配装接口失败')
    if not semantic:
        return
    catalog = data['catalog']
    require(catalog.get('available') is True and catalog['sync_status'] == 'ready', '装备目录尚未就绪')
    require(catalog.get('data_branch') == branch, '装备目录分支不符')
    require(not any(item.get('blocking_errors') for item in
                    (data, catalog, catalog.get('sync_report') or {})), '存在配装阻断错误')
    if name == 'bootstrap':
        require(len(data['classes']) == 13 and len(data['slots']) >= 15, '职业或装备槽不全')
        gear = catalog['game_build']
        talents = tree(client, branch, 'Warrior', 'Arms')['talent_version']['current_build']
        require(all(re.fullmatch(r'\d+\.\d+(?:\.\d+)+', v or '') for v in (gear, talents)), '缺少版本号')
        message = f'配装 {gear} 与天赋 {talents} 版本不同'
        require(gear.split('.')[:2] == talents.split('.')[:2], message)
        if gear != talents:
            raise WarningResult(message)
    elif name == 'catalog':
        require(data.get('items'), '物品为空')
    else:
        enchants = data['groups']['enchants']
        if branch == 'ptr' and not enchants:
            raise WarningResult('PTR 附魔列表为空')
        require(enchants, '附魔为空')


def simc_import(client):
    data = client.post_json(BASE + 'import-simc/', {'profile': 'warrior="Verify"\nlevel=90\nspec=arms\nrole=attack\n'})
    identity = data.get('identity') or {}
    require(data.get('success') is True and ((identity.get('class_name'), identity.get('spec_name'))
            == ('Warrior', 'Arms') or data.get('equipment')), 'SimC 角色导入未解析出身份或装备')


def register(s):
    s.pages('/portal/gear-builder/', '/portal/gear-builder/ptr/')
    for branch in ('retail', 'ptr'):
        for name in ('bootstrap', 'catalog', 'enhancements'):
            s.add('L1' if s.layer == 'l1' else 'L2', branch + '/' + name, check, s.client, branch, name,
                  s.layer != 'l1')
    s.add('L2', 'SimC 导入', simc_import, s.client)

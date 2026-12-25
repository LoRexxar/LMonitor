import re
from ..core import require

TITLE = '大秘境路线规划'


def register(s):
    s.pages('/portal/mythic-planner/')
    base = '/portal/api/mythic-planner/'

    def detail(key):
        data = s.client.get_json(base + 'dungeons/' + key + '/')
        require(data['success'] is True and data['data']['key'] == key, '路线副本身份不符')
        require(data['data']['floors'] and data['data']['enemies'], '地图或敌人列表为空')

    def catalog():
        data = s.client.get_json(base + 'catalog/')
        require(data['success'] is True and data['data']['dungeons'], '路线目录为空')
        key = data['data']['dungeons'][0]['key']
        require(re.fullmatch('[A-Za-z0-9_-]+', key), '无效副本标识')
        s.add('L2', '副本地图与敌人', detail, key)

    s.add('L2' if s.layer == 'l2' else 'L1', '路线目录', catalog)

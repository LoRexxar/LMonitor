import re
from urllib.parse import urlencode
from ..core import require

TITLE = '专精、大秘境与 RIO'


def board(client, ptr):
    data = client.get_json('/portal/api/' + ('ptr/' if ptr else '') + 'mplus/dps-rankings/')
    if ptr:
        require(data['status'] == 'ok', 'PTR 榜状态异常')
        data = data['data']
    require(any(data['rankings'].values()), '大秘境榜为空')
    require({'dps', 'tank', 'healer'} <= data['role_rankings'].keys(), '职责榜缺失')


def rio(client):
    path = '/portal/api/rio-statistics/'
    body = client.get_json(path)
    require(body['success'] is True, 'RIO 目录错误')
    ready = [r['coordinate'] for r in body['data']['available'] if r['state'] == 'ready']
    require(ready, '没有就绪的 RIO 模块')
    module = ready[0]['module']
    require(re.fullmatch('[a-z0-9_-]+', module), '模块标识错误')
    query = urlencode({k: v for k, v in ready[0].items() if k in ('season', 'region')})
    detail = client.get_json(path + module + '/?' + query)
    require(detail.get('success') is True and detail['data'], 'RIO 模块无数据')


def register(s):
    s.pages(*['/portal/' + path + '/' for path in ('specs', 'mplus/dps-rankings', 'ptr/specs',
            'ptr/mplus/dps-rankings', 'ptr/mplus/monsters', 'rio-statistics')])
    for ptr in (True, False):
        prefix = 'ptr/' if ptr else ''
        s.add('L1' if s.layer == 'l1' else 'L2', prefix + '职责榜', board, s.client, ptr)
        s.add('L2', prefix + '专精详情', s.client.get_text, '/portal/' + prefix + 'spec/Warrior/Arms/')
    s.add('L1' if s.layer == 'l1' else 'L2', 'RIO 模块', rio, s.client)

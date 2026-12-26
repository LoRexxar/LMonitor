import json
from ..core import SiteHttpClient, require, Skip, WarningResult

TITLE = '权限边界与登录态'
AGENTS = '/api/simc-workbench/agents/'
ASSISTANT = '/portal/api/gear-assistant/bootstrap/'


def register(s):
    def session(cookie=''):
        return SiteHttpClient(s.client.base_url, s.client.timeout, cookie, local=s.client.local)

    def anonymous(path):
        status, _ = session().get_raw(path)
        require(status in (302, 401, 403), f'匿名访问异常，HTTP {status}')

    def authorized(client, path):
        headers = {'Referer': client.base_url + '/', 'Sec-Fetch-Site': 'same-origin', 'Sec-Fetch-Mode': 'cors'} if '/api/' in path else None
        status, body = client.get_raw(path, headers=headers)
        require(status == 200 and body.strip(), f'登录态访问异常，HTTP {status}')
        if '/api/' in path:
            data = json.loads(body)
            require(data.get('success') is not False and data.get('status') != 'error', '登录态接口拒绝访问')
            if path == AGENTS:
                require(data.get('success') is True, 'Agent 状态接口异常')
                if not any(row.get('online') for row in data['data']):
                    raise WarningResult('没有在线 Agent')

    def login():
        cookie, username, password = s.credentials
        if not (cookie or username):
            raise Skip('未提供凭据，跳过登录态巡检')
        client = session(cookie)
        if not cookie:
            client.login(username, password)
        for path in ('/dashboard/', '/portal/class-guides/', ASSISTANT, AGENTS, '/api/dashboard/site-analytics/'):
            s.add('L2' if s.layer != 'l1' else 'L1', path, authorized, client, path)

    for path in (ASSISTANT, '/dashboard/', '/api/dashboard/users/', AGENTS):
        s.add('L1', '匿名 ' + path, anonymous, path)
    s.add('L2' if s.layer == 'l2' else 'L1', '登录态巡检', login)

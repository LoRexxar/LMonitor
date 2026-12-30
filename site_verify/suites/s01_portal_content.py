import re
from ..core import require

TITLE = '首页与资讯'
API = '/portal/api/'


def listing(client, name, query=''):
    suffix = ('?' + query) if query else ''
    body = client.get_json(API + name + '/' + suffix)
    require(body.get('status') == 'success', '列表接口未成功')
    return body.get('data')


def drill(client, name, page):
    rows = listing(client, name)
    if name == 'blueposts' and not rows:
        # 暴雪假期周 7 天内可能无新蓝贴，详情下钻顺延至 30/90 天窗口验证真实文章链路。
        for days in (30, 90):
            rows = listing(client, name, f'days={days}')
            if rows:
                break
    require(isinstance(rows, list) and rows, '列表无内容')
    row = rows[0]
    key = str(row.get('id', ''))
    require(key.isdigit() and (row.get('title') or row.get('title_cn')), '列表缺少编号或标题')
    html = client.get_text(f'/portal/{page}/{key}/')
    require(re.search(r'<h1\b[^>]*>\s*[^<\s]', html, re.I) or (row.get('title') or row['title_cn']) in html,
            '详情页缺少标题')
    if page == 'article':
        path = f'{API}article/{key}/'
        require(path in html, f'文章 {key} 页面未绑定对应详情接口')
        body = client.get_json(path)
        data = body['data']
        titles = {(row.get(k) or '').strip() for k in ('title', 'title_cn')} - {''}
        require(body['status'] == 'success' and str(data['id']) == key and
                any((data.get(k) or '').strip() in titles for k in ('title', 'title_cn')),
                f'文章 {key} 编号或标题不符')
        content = any((data.get(k) or '').strip() for k in ('content', 'content_cn'))
        content = content or data.get('content_blocks') or data.get('content_blocks_cn')
        if name == 'news':
            require(content or (data.get('url') or '').strip(), f'文章 {key} 正文与外链均为空')
        else:
            require(content, f'文章 {key} 正文为空')


def register(s):
    s.pages('/', '/portal/news/', '/portal/nga/', '/portal/wow-updates/', '/portal/daily-report/')
    for name in ('navigation', 'today-in-wow/latest', 'news', 'blueposts', 'nga-hot',
                 'daily-report/latest', 'hotfix-reports', 'wow-skill-diffs'):
        s.add('L1', name, listing, s.client, name)
    for name, page in [('news', 'article'), ('wowhead/latest', 'article'), ('blueposts', 'article'),
                       ('hotfix-reports', 'wow-hotfix-report'),
                       ('wow-skill-diffs', 'wow-skill-diff')]:
        s.add('L2', name + ' 详情', drill, s.client, name, page)

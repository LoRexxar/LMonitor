import math
import re
from statistics import median
from ..core import Failure, require, WarningResult

TITLE = 'SimC 面板与参考排行'
PANELS = '/portal/api/simc-benchmarks/panels/'
RANK = '/portal/simc-reference/rankings/'


def positive(value, *, gain=False):
    require(type(value) in (float, int, str), 'DPS 缺失或类型错误')
    try:
        number = float(value)
    except (ValueError, OverflowError):
        raise Failure('DPS 格式错误') from None
    require(math.isfinite(number) and (gain or number > 0), 'DPS 非有限或非正')
    return number


def verify_dps(obj):
    count = 0
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key.lower() == 'gain_dps':
                # 相对基线的差额允许负数、零或尚无基线。
                if value is not None:
                    positive(value, gain=True)
            elif key.lower() == 'dps' or key.lower().endswith('_dps'):
                positive(value)
                count += 1
            else:
                count += verify_dps(value)
    elif isinstance(obj, list):
        count = sum(verify_dps(item) for item in obj)
    return count


def ranking(client, path):
    html = client.get_text(path)
    require(not re.search(r'>\s*[+-]?(?:inf(?:inity)?|nan)\s*<', html, re.I), '排行显示非有限值')
    def cells(field):
        return re.findall(r'<td class="simc-rank-' + field + r'">(?:(?!</td>).)*?<strong>([^<]+)</strong>', html, re.S)
    scores = [positive(x.replace(',', '')) for x in cells('dps')]
    require(len(scores) >= 2 and len(set(cells('spec'))) >= 2, '多专精排行缺失')
    if max(scores) > 3 * median(scores):
        raise WarningResult('最高 DPS 超过中位数三倍')


def panel(client, key, semantic):
    path = PANELS + key + '/' + ('' if client.full_panels else '?selected=1')
    data = client.get_json(path)
    require(data.get('status') == 'ready' and data.get('results', {}).get('coordinates'), '面板未就绪或缺少结果')
    if semantic:
        require(verify_dps(data['results']), '面板无 DPS 样本')


def register(s):
    ranks = (RANK, RANK + '?branch=ptr')
    s.pages('/portal/simc-benchmarks/', '/portal/simc-reference/', *ranks)
    for path in ranks:
        s.add('L2', path, ranking, s.client, path)

    def discover():
        data = s.client.get_json(PANELS)
        rows = data.get('panels')
        require(data.get('status') == 'ready' and rows, '公开面板未就绪或为空')
        for row in rows:
            key = str(row['id'])
            require(key.isdigit(), '非法面板编号')
            s.pages('/portal/simc-benchmarks/' + key + '/')
            s.add('L1' if s.layer == 'l1' else 'L2', '面板/' + key, panel, s.client, key, s.layer != 'l1')
        if s.layer != 'l1':
            require(any(r.get('is_ptr') or 'PTR' in r['name'].upper() for r in rows), '缺少 PTR 面板')
    s.add('L2' if s.layer == 'l2' else 'L1', '公开面板', discover)

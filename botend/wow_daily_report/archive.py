"""只接受已有发布记录指向的本地 v2 刊物。"""
import json
from datetime import date
from pathlib import Path

from bs4 import BeautifulSoup

from botend.models import WowDailyReport
from .edition import published_edition
from .generator import _static_report_path
from .presentation import _source_href
from .rio_refresh import without_rio


def published_file(row):
    relative, filename = _static_report_path(row.report_date)
    path = Path(filename)
    if row.md_path != relative or path.is_symlink():
        raise ValueError('归档路径不匹配')
    ext = json.loads(row.ext_json)
    edition = published_edition(row.report_date, ext)
    if not edition or ext.get('html_renderer') != 'daily_editorial_v2':
        raise ValueError('不支持此版次')
    raw = path.read_bytes()
    document = raw.decode('utf-8')
    dom = BeautifulSoup(document, 'html.parser')
    weekly = edition['kind'] == 'wednesday_weekly'
    title = ('魔兽世界周报 - ' + edition['publication_date'] if weekly
             else '魔兽世界日报 - ' + edition['period_end'])
    if (not dom.title or dom.title.text != title or len(dom.select('main.daily-report')) != 1
            or len(dom.select('#edition-content')) != 1 or not dom.select_one('.edition-meta')
            or not document.rstrip().endswith('</html>')):
        raise ValueError('刊物身份或结构不符')
    if not isinstance(ext.get('sections'), dict):
        raise ValueError('缺少栏目记录')
    for key, section in ext['sections'].items():
        if not key.isidentifier():
            raise ValueError('无效的栏目名')
        nodes = dom.select(f'.overview-list li[data-section="{key}"] .overview-count')
        if [node.text for node in nodes] != ([str(section['count'])] if section['count'] else []):
            raise ValueError('原刊目录与记录不符')
    if len(dom.select('.news-card')) != ext['sections']['news']['count']:
        raise ValueError('新闻条数不符')
    base = without_rio(document)
    if dom.select_one('.daily-rio') and ('data-section="rio"' in base or 'daily-rio-style' in base):
        raise ValueError('数据观察标记不完整')
    if any(not dom.select_one(selector) for selector in (
            '.edition-kicker', '.edition-date-label', '.edition-date', '.skip-link')):
        raise ValueError('刊头不完整')
    if dom.select('script,base,iframe,object,embed,link,meta[http-equiv],svg,form,style:not(head > style)'):
        raise ValueError('存在非预期的活动内容')
    for node in dom.find_all(True):
        for key, value in node.attrs.items():
            if key.startswith('on') or key in ('srcdoc', 'srcset') or (
                    key in ('href', 'src') and value and not _source_href(value)):
                raise ValueError('不安全的归档属性')
    return path, raw, dom, edition


def weekly_archives(edition):
    if edition['kind'] != 'wednesday_weekly':
        return {}
    rows = WowDailyReport.objects.filter(report_date__gte=date.fromisoformat(edition['period_start']),
                                         report_date__lt=date.fromisoformat(edition['period_end']))
    archives = {}
    for row in rows:
        try:
            archives[row.report_date] = published_file(row)[2]
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return archives

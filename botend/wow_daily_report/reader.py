"""从已净化的刊物节点排版，新刊与归档重排共用，不采集、不改写事实。"""
import re
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from .presentation import _source_href


def _node(dom, name, text='', **attrs):
    node = dom.new_tag(name, attrs=attrs)
    if text:
        node.string = text
    return node


def _fold(dom, label, *nodes):
    box = _node(dom, 'details')
    box.append(_node(dom, 'summary', label))
    nodes[0].insert_before(box)
    for node in nodes:
        box.append(node.extract())
    return box


def weekly_figures(dom):
    """逐日差值独立显示，不连接缺口。期末缺失时仅突出最近一次实测。"""
    for card in dom.select('.rio-weekly-card'):
        if card.select_one('.week-strip'):
            continue
        population = card.select_one('.rio-weekly-population')
        metrics = card.select_one('.rio-weekly-metrics')
        rows = card.select('.rio-weekly-table tbody tr')
        strip = _node(dom, 'div', **{'class': 'week-strip'})
        latest = None
        for row in rows:
            count, change = row.select('td')
            if count.text != '—':
                latest = (row.time['datetime'], count.text)
            cell = _node(dom, 'span', row.time['datetime'][5:].replace('-', '/'))
            cell.append(_node(dom, 'strong', change.text, **{'class': _direction(change.text)}))
            strip.append(cell)
        coverage = card.select_one('.rio-weekly-coverage')
        metrics.insert_after(coverage.extract())
        coverage.append(' · 每日较前日')
        coverage.insert_after(strip)
        if population.strong.text == '—':
            if latest:
                stamp, count = latest
                recent = _node(dom, 'p', **{'class': 'recent'})
                recent.append(_node(dom, 'strong', count))
                recent.append(f'  {stamp} 参与角色')
                population.insert_before(recent)
            population.insert_before(_node(dom, 'div', '周二数据缺失，无法计算本周净变化'))
            nodes = [population, metrics]
        else:
            nodes = []
        nodes.extend(card.select('.rio-weekly-table,.rio-weekly-missing,.rio-weekly-source'))
        if population in nodes:
            nodes.append(card.select_one('.rio-weekly-summary'))
        box = _fold(dom, '逐日数据与比较基线', *nodes)
        strip.insert_after(box.extract())


def _direction(value):
    return 'gain' if value.startswith('+') else 'loss' if value.startswith('-') and len(value) > 1 else ''


def _source(card):
    link = card.select_one('.news-title a')
    href = _source_href(link.get('href')) if link else ''
    host = urlsplit(href).hostname
    region = {'us.forums.blizzard.com': '美服', 'eu.forums.blizzard.com': '欧服'}.get(host)
    source = card.select_one('.meta span')
    name = source.text.split(' · ')[-1].removeprefix('来源：') if source else ''
    if region and name == 'blizzard_tracker':
        return region + '蓝贴'
    return name


def _group_news(dom, day):
    """仅关联同一论坛主题的跨区镜像，每区至多一条，其余回复独立展示。"""
    pending = {}
    for i, card in enumerate(dom.select('.news-card')):
        card['id'] = f'story-{i}'
        source = _source(card)
        meta = card.select_one('.meta span')
        if meta:
            meta.string = f'{day} · 来源：' + source.replace('blizzard_tracker', '暴雪蓝贴')
        if source not in ('美服蓝贴', '欧服蓝贴'):
            continue
        path = urlsplit(card.select_one('.news-title a')['href']).path
        match = re.fullmatch(r'/en/wow/t/([a-z0-9-]+)/[0-9]+/[0-9]+/?', path)
        if not match:
            continue
        slug = match[1]
        # 美欧论坛的月、日顺序相反，保留全部日期和版本词。
        months = 'january|february|march|april|may|june|july|august|september|october|november|december'
        key = re.sub(rf'-(\d+)-(\d+)-({months})$', r'-\3-\1-\2', slug)
        badge = card.select_one('.bluepost-channel-badge')
        channel = badge.get('data-game-version') if badge else ''
        if key in pending:
            other, region, version = pending.pop(key)
            if region != source and (not channel or not version or version == channel):
                other.insert_after(_fold(dom, '相关来源 · ' + source, card).extract())
        else:
            pending[key] = card, source, channel


def _stories(dom, day):
    for card in dom.select('.news-card'):
        if card.find_parent('details'):
            continue
        title = card.select_one('.news-title a')
        summary = card.select_one('.item-summary')
        if not title or not summary or not title.text.strip():
            continue
        url = _source_href(title.get('href'))
        if not url:
            continue
        text = summary.get_text(strip=True).split('：', 1)[-1]
        sentence = re.split(r'(?<=[。！？])', text)[0]
        if len(sentence) > 90:
            sentence = sentence[:45] + re.split('[，；]', sentence[45:90])[0] + '…'
        yield day, title.text, sentence, _source(card), url, card.get('id')


def _picks(stories, weekly):
    themes = ('延期|推迟|开放时间', '测试.*月.*日|测试时间', '职业调整|职业平衡',
              '装备更新|物品更新|装备增强', '热修', '套装', '奖励|限时')
    ranked = []
    for story in stories:
        topic = next((i for i, pattern in enumerate(themes) if re.search(pattern, story[1])), len(themes))
        ranked.append((topic, story))
    days, topics = set(), set()
    for topic, story in sorted(ranked, key=lambda pair: (pair[0], -pair[1][0].toordinal())):
        if topic in topics or (weekly and story[0] in days):
            continue
        topics.add(topic)
        days.add(story[0])
        yield story
        if len(topics) == (4 if weekly else 3):
            break


def _brief(dom, edition, archives):
    day = date.fromisoformat(edition['period_end'])
    weekly = edition['kind'] == 'wednesday_weekly'
    front = _node(dom, 'div', **{'class': 'front', 'id': 'front'})
    lead = _node(dom, 'div')
    news = dom.select_one('.daily-news')
    if not weekly and len(dom.select('.news-card')) == 1:
        lead.append(news.extract())
    else:
        stories = list(_stories(dom, day))
        covered = int(bool(stories))
        if weekly:
            start = date.fromisoformat(edition['period_start'])
            for stamp, archive in archives.items():
                if start <= stamp < day:
                    previous = list(_stories(archive, stamp))
                    covered += int(bool(previous))
                    stories.extend(previous)
        if stories:
            label = f'本周回顾　新闻覆盖 {covered}/7 天' if weekly else '今日要闻'
            lead.append(_node(dom, 'h2', label))
            for stamp, title, excerpt, source, url, anchor in _picks(stories, weekly):
                line = _node(dom, 'div', **{'class': 'headline'})
                line.append(_node(dom, 'small', f'{stamp:%m/%d} · {source}'))
                line.append(_node(dom, 'a', title, href='#' + anchor if stamp == day else url))
                if excerpt and excerpt != title:
                    line.append(_node(dom, 'p', excerpt))
                lead.append(line)
    side = _node(dom, 'aside')
    events = set()
    for event in dom.select('.context-event'):
        facts = event.select_one('.context-facts')
        if facts and event.h3:
            times = re.findall(r'\d{4}-\d\d-\d\d \d\d:\d\d', facts.text)
            if len(times) == 2 and '至' in facts.text and times[1][:10] >= edition['publication_date']:
                events.add((times[1], event.h3.text))
    if events:
        side.append(_node(dom, 'h2', '近期截止 · 北京时间'))
        for end, name in sorted(events)[:2]:
            side.append(_node(dom, 'a', f'{end[5:]}　{name}', href='#section-events'))
    scores = dom.select('.daily-cutoffs tbody tr')
    if scores:
        side.append(_node(dom, 'h2', '冲分线 · 较昨日快照'))
        labels = _node(dom, 'div', **{'class': 'score labels'})
        for text in ('地区', '0.1%', '变化', '1%', '变化'):
            labels.append(_node(dom, 'span', text))
        side.append(labels)
        for row in scores:
            cells = row.select('td')
            if len(cells) != 8:
                continue
            link = _node(dom, 'a', cells[0].text, href='#section-cutoffs')
            for idx in (1, 4):
                delta = cells[idx + 2].text
                link.append(_node(dom, 'strong', cells[idx].text))
                link.append(_node(dom, 'span', delta, **{'class': _direction(delta)}))
            link['class'] = 'score'
            side.append(link)
        side.append(_node(dom, 'small', '点击地区查看快照与采样时间'))
    if lead.contents:
        front.append(lead)
    if side.contents:
        front.append(side)
    if front.contents:
        dom.select_one('.edition-overview, #edition-content').insert_before(front)
        dom.select_one('.skip-link')['href'] = '#front'


def compose(document, edition, archives):
    dom = BeautifulSoup(document, 'html.parser')
    if dom.select_one('#reader-style'):
        return document
    style = Path(__file__).with_name('reader.css').read_text(encoding='utf-8')
    dom.head.append(_node(dom, 'style', style, id='reader-style'))
    dom.select_one('.edition-kicker').string = 'WowDaily　/　' + (
        '周三特刊' if edition['kind'] == 'wednesday_weekly' else '每日读本')
    day = edition['period_end']
    if edition['kind'] == 'daily':
        dom.select_one('.edition-date-label').string = '内容日'
        dom.select_one('.edition-dateline').append(_node(dom, 'small', '发布 ' + edition['publication_date']))
    else:
        dom.select_one('.edition-period p').contents[-1].replace_with('（周三至周二）')
        dom.select_one('.edition-period p:last-child').string = f'新闻与活动内容日 {day} · 北京时间'
    for summary in dom.select('.daily-news > .section-summary,.daily-nga > .section-summary'):
        section = summary.parent
        if section.select_one('.nga-card') or len(section.select('.news-card')) > 1:
            label = '玩家观点摘录' if section.select_one('.nga-card') else '本栏综述'
            section.append(_fold(dom, label, summary).extract())
        else:
            summary.decompose()
    for body in dom.select('.news-card > .body-html,.news-card > .body-text,.nga-card > .body-html,.nga-card > .body-text'):
        label = body.parent.select_one('.original-label')
        if label:
            label.decompose()
        _fold(dom, '展开新闻原文' if label is not None else '展开玩家讨论', body)
    for cell in dom.select('.delta'):
        cell['class'].append(_direction(cell.text))
    for table in dom.select('.daily-cutoffs table'):
        table['tabindex'] = '0'
    weekly_figures(dom)
    _group_news(dom, day)
    overview = dom.select_one('.edition-overview')
    _brief(dom, edition, archives)
    if overview:
        overview['id'] = 'contents'
        for heading in dom.select('#edition-content .section-heading'):
            heading.append(_node(dom, 'a', '目录 ↑', href='#contents'))
        heading = dom.select_one('#front .section-heading, #front h2')
        if heading:
            heading.append(_node(dom, 'a', '目录 ↓', href='#contents', **{'class': 'jump'}))
    return str(dom)

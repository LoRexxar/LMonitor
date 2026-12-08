"""Read-only editorial overlay on the already filtered home PTR snapshot."""
import logging
import posixpath
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

from django.utils import timezone

from botend.models import PtrSpotlightItem, PtrSpotlightSettings
from botend.services.home_ptr_news import PTR_LIMIT, is_ptr_dev_notes_bluepost, is_ptr_dev_notes_mirror
from botend.services.news_snapshot import read_home_ptr_news

logger = logging.getLogger(__name__)
_NGA_DOMAINS = ('nga.cn', 'ngabbs.com', 'nga.178.com')
SPOTLIGHT_TIMEZONE = ZoneInfo('Asia/Shanghai')


def spotlight_settings():
    return PtrSpotlightSettings.objects.filter(pk=1, enabled=True).first()


def page_context():
    settings = spotlight_settings()
    if settings is None:
        return {'settings': None, 'tools': [], 'countdown': None}

    countdown = None
    if settings.countdown_target is not None:
        target = timezone.localtime(settings.countdown_target, SPOTLIGHT_TIMEZONE)
        countdown = {
            'label': settings.countdown_label.strip() or '测试服倒计时',
            'target_iso': target.isoformat(),
            'target_display': target.strftime('%Y-%m-%d %H:%M'),
            'done_text': settings.countdown_done_text.strip() or '已开启',
        }
    tools = list(PtrSpotlightItem.objects.filter(kind='tool', enabled=True))
    return {'settings': settings, 'tools': tools, 'countdown': countdown}


def _is_nga_url(url):
    try:
        parts = urlsplit(url or '')
        host = unquote(parts.hostname or '').lower().rstrip('.')
    except ValueError:
        return False
    if host not in ('', 'wowdaily.cn', 'www.wowdaily.cn'):
        return any(host == d or host.endswith('.' + d) for d in _NGA_DOMAINS)
    # Compare the local destination, not its spelling. Keep the saved URL intact.
    path = posixpath.normpath('/' + unquote(parts.path).lstrip('/'))
    return path == '/portal/nga' or path.startswith('/portal/nga/')


def _eligible(row):
    return ((row.get('source') or '').casefold() != 'nga'
            and not any('feedback' in (row.get(k) or '').casefold() for k in ('title', 'title_cn'))
            and not any(_is_nga_url(row.get(k)) for k in ('url', 'href')))


def _automatic_payload():
    try:
        payload = read_home_ptr_news()
        return {**payload, 'data': [dict(row) for row in payload['data'] if _eligible(row)]}
    except (OSError, KeyError, ValueError, TypeError):
        logger.warning('测试服新闻快照不可用', exc_info=True)
        message = '新闻数据暂不可用，请稍后重试。'
        return {'status': 'error', 'message': message, 'data': [],
                'snapshot': {'state': 'error', 'message': message}}


def automatic_rows():
    """Dashboard preview before hides/overrides, even when automatic display is off."""
    return [{**row, 'source_article_id': row['id'], 'display_title': row.get('title_cn') or row['title']}
            for row in _automatic_payload()['data']]


def _edited_card(item, original):
    return {**original, 'id': item.source_article_id, 'title': item.title, 'title_cn': '',
            'href': item.url, 'url': item.url, 'description': item.description,
            'publish_time': original.get('publish_time', ''), 'source': original.get('source', '编辑推荐')}


def news_payload(*, settings=...):
    if settings is ...:
        settings = spotlight_settings()
    empty = {'status': 'success', 'data': [], 'snapshot': {'state': 'ready'}}
    if not settings:
        return empty

    news = list(PtrSpotlightItem.objects.filter(kind='news'))
    # An explicit source pin still needs its approved original when autofill is off.
    need_source = settings.auto_news or any(item.enabled and item.source_article_id is not None for item in news)
    payload = _automatic_payload() if need_source else empty
    originals = {row['id']: row for row in payload['data']}
    rows, suppressed, ids, hrefs = [], set(), set(), set()

    def add(row):
        pk, href = row['id'], row['href']
        if (pk is not None and pk in ids) or (href and href in hrefs):
            return
        rows.append(row)
        ids.add(pk)
        hrefs.add(href)

    for item in news:
        if item.source_article_id is not None:
            if item.source_article_id not in originals:
                continue
            suppressed.add(item.source_article_id)
        if item.enabled:
            card = _edited_card(item, originals.get(item.source_article_id, {}))
            if _eligible(card):
                add(card)
                if len(rows) == PTR_LIMIT:
                    break
    if settings.auto_news:
        for row in payload['data']:
            if len(rows) == PTR_LIMIT:
                break
            if (row['id'] not in suppressed and not is_ptr_dev_notes_bluepost(row)
                    and not is_ptr_dev_notes_mirror(row)):
                add(row)


    if rows and payload['snapshot']['state'] == 'error':
        # A temporary source failure must not turn independent headlines into a 503.
        return {**empty, 'data': rows, 'snapshot': {'state': 'pending', 'auto_state': 'error'}}
    return {**payload, 'data': rows}

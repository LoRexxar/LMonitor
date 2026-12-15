"""Story selection for the 12.2 spotlight only. Inputs are in archive order."""
from collections import defaultdict
import re
import unicodedata
from urllib.parse import urlsplit

from botend.services.blizzard_official_article import official_news_id
from botend.services.home_news_version import home_news_version


PTR_LIMIT = 6
PTR_SECTION = 'ptr_12_2_v2'
OFFICIAL = {'blizzard_cn', 'blizzard_tracker'}
_CJK_SPACE = re.compile(r'(?<=[\u3400-\u9fff]) +| +(?=[\u3400-\u9fff])')
_FORUM = re.compile(r'(/[^/]+/wow)/t/(?:(?![0-9]+/)[^/]+/)?([1-9][0-9]*)(?:/([1-9][0-9]*))?/?')
_BLUE_MIRROR = re.compile(r'https://(?:www\.)?exwind\.net/(?:zhCN/)?post/blue/[\w-]+/?')
_DEV_NOTES = re.compile(r'\bdevelopment\s+notes\b|开发笔记|开发说明', re.I)
_OTHER_TEST = re.compile(r'\b(?:forever|classic)\b|无限服|怀旧服|[\[【](?:无限|怀旧)[\]】]|'
                         r'魔兽世界[》]?[：:]?\s*[“「]?(?:无限|永恒)', re.I)


def has_feedback_title(row):
    titles = '\n'.join(row.get(key) or '' for key in ('title', 'title_cn'))
    return 'feedback' in titles.casefold() or '反馈' in titles


def is_ptr_official_bluepost(row):
    titles = '\n'.join(row.get(key) or '' for key in ('title', 'title_cn'))
    board = (row.get('forum_category') or {}).get('name') or row.get('blizzard_topic__category__name') or ''
    return ((row.get('source') == 'blizzard_tracker' or row.get('category') == 'bluepost')
            and not _is_blue_mirror(row)
            and home_news_version(row) == 'test' and not _OTHER_TEST.search(titles + '\n' + board))


def is_ptr_dev_notes_bluepost(row):
    titles = '\n'.join(row.get(key) or '' for key in ('title', 'title_cn'))
    return (is_ptr_official_bluepost(row) and not has_feedback_title(row)
            and bool(_DEV_NOTES.search(titles)))


def is_ptr_dev_notes_mirror(row):
    return (row.get('source') == 'exwind' and _is_blue_mirror(row)
            and any(_DEV_NOTES.search(row.get(key) or '') for key in ('title', 'title_cn')))


def _is_blue_mirror(row):
    url = re.split(r'[?#]', row.get('url') or '', maxsplit=1)[0]
    return bool(_BLUE_MIRROR.fullmatch(url))


def forum_post_identity(row):
    origin = _origin({**row, 'url': re.split(r'[?#]', row.get('url') or '', maxsplit=1)[0]}, {})
    return origin if origin and origin[0] == 'forum' else ('row', row['id'])


def _titles(row):
    # Layout differences aren't changes to dates, build numbers or word boundaries.
    return {_CJK_SPACE.sub('', ' '.join(unicodedata.normalize('NFKC', text).casefold().split()))
            for text in (row['title'], row['title_cn']) if text and text.strip()}


def _origin(row, originals):
    if news_id := originals.get(row['id']) or official_news_id(row['url']):
        return ('news', news_id)
    try:
        parts = urlsplit(row['url'])
    except ValueError:
        return None
    host = parts.netloc.lower()
    if parts.scheme not in ('https', 'http') or parts.query or parts.fragment:
        return None
    if host == 'wow.blizzard.cn':
        if match := re.fullmatch(r'/news/([1-9][0-9]*)(?:/index\.html|/)?', parts.path):
            return ('news', match[1])
        if re.fullmatch(r'/news/\d{8}/[\d_]+\.html', parts.path):
            return ('cn', parts.path)
    if host in ('us.forums.blizzard.com', 'eu.forums.blizzard.com') and (post := _FORUM.fullmatch(parts.path)):
        return ('forum', host, post[1], post[2], post[3] or '1')
    return None


def _official_story(row, origin):
    # Rolling raid schedules can have several replies about today's test session.
    # One card for that schedule/day, not one for every reply (or its mirror).
    # Other forum threads, including development notes, retain their post number.
    if origin and origin[0] == 'forum' and 'raid testing schedule' in row['title'].casefold():
        return (*origin[:-1], row['publish_time'][:10], row['title'].casefold())
    return origin or ('row', row['id'])


def select_ptr_rows(candidates, originals):
    """Resolve representatives first; the surviving official keeps its own time/order."""
    officials, timed_titles, origins = set(), set(), set()
    dated_titles = defaultdict(set)
    duplicates = set()
    for row in candidates:
        if row['source'] not in OFFICIAL:
            continue
        origin = _origin(row, originals)
        story = _official_story(row, origin)
        if story in officials:
            duplicates.add(row['id'])
        officials.add(story)
        if origin:
            origins.add(origin)
        for title in _titles(row):
            timed_titles.add((row['publish_time'], title))
            dated_titles[(row['publish_time'][:10], title)].add(story)

    selected = []
    mirror_origins = set()
    for row in candidates:
        if row['id'] in duplicates:
            continue
        if row['source'] == 'exwind':
            origin = _origin(row, originals)
            if origin:
                if origin in origins or origin in mirror_origins:
                    continue
                mirror_origins.add(origin)
            else:  # Never override conflicting provenance with title evidence.
                titles = _titles(row)
                if any((row['publish_time'], title) in timed_titles for title in titles):
                    continue
                # Exwind's blue feed republishes officials. Tolerate a posting
                # delay only for an unambiguous same-day edition, not across days.
                if _BLUE_MIRROR.fullmatch(row['url']):
                    stories = set().union(*(dated_titles.get((row['publish_time'][:10], title), ())
                                            for title in titles))
                    if len(stories) == 1:
                        continue
        selected.append(row)
    return selected

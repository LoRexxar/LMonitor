"""Realm filter for published homepage news, not a translation branch or a bluepost badge."""
import re
from urllib.parse import urlsplit


_SOURCES = {'blizzard_tracker', 'blizzard_cn', 'exwind', 'nga', 'wowhead', 'icy_veins'}
_TAGS = {
    'ptr': 'test', 'beta': 'test', 'alpha': 'test', '测试服': 'test',
    'live': 'retail', 'retail': 'retail', '正式服': 'retail',
    'forever': 'forever', '无限': 'forever', '无限服': 'forever',
    'classic': 'other', '怀旧服': 'other', 'remix': 'other',
}
_PREFIX = re.compile(r'^\s*[\[【]([^\]】]+)[\]】]')
# Use ASCII word boundaries for English markers adjacent to Chinese text.
_TEST = re.compile(r'(?<![a-z])ptr(?![a-z])|\bpublic test realms?\b|\b(?:alpha|beta) test(?:ing)?\b|'
                   r'\b(?:raid|dungeon) testing schedule\b|\bmidnight (?:alpha|beta)\b|测试服|测试(?:时间表|日程)|'
                   r'反馈[：:].*地下城测试|\b(?:alpha|beta)[ \t\u3000]*测试', re.I | re.ASCII)
_RETAIL = re.compile(r'正式服|\bretail\b', re.I | re.ASCII)
_FOREVER = re.compile(r'无限服|魔兽世界[》」”]?\s*[：:]?\s*[“「]?无限(?:[”」》]|$)|'
                      r'\b(?:wow|world of warcraft)[\s:：]+forever\b', re.I | re.ASCII)
_CLASSIC = re.compile(r'怀旧服|\b(?:classic|remix)\b', re.I | re.ASCII)
_MIDNIGHT = re.compile(r'至暗之夜|\b(?:wow[: ]+|world of warcraft[: ]+)midnight\b|'
                       r'\bmidnight (?:season|patch|hotfixes)\b', re.I | re.ASCII)



def _prefix_versions(title):
    versions = set()
    while match := _PREFIX.match(title):
        labels = [label.strip().casefold() for label in match[1].split('/')]
        # Icy Veins records multi-category news as a single slash-separated tag.
        if any(label in _TAGS for label in labels):
            versions.update(_TAGS.get(label, 'other') for label in labels)
        title = title[match.end():]
    return versions


def _wowhead_version(url):
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.netloc.lower() not in ('www.wowhead.com', 'wowhead.com'):
        return None
    parts = parsed.path.strip('/').split('/')
    if len(parts) == 3 and parts[1] == 'news':
        return {'forever': 'forever', 'ptr': 'test', 'ptr-2': 'test', 'beta': 'test',
                'classic': 'other', 'mop-classic': 'other', 'tbc': 'other', 'cata': 'other'}.get(parts[0])
    return None  # /news/ alone is not a retail category.


def home_news_version(row):
    """Return exactly one filter key from lightweight snapshot facts, without I/O."""
    source = row.get('source')
    if source not in _SOURCES:
        return 'other'
    if source == 'blizzard_tracker' and row.get('game_version'):
        channel = row['game_version']
        return channel if channel in ('test', 'retail', 'forever') else 'other'

    titles = (row.get('title') or '', row.get('title_cn') or '')
    text = '\n'.join(titles)
    versions = set().union(*(_prefix_versions(title) for title in titles))
    if source == 'wowhead' and (branch := _wowhead_version(row.get('url') or '')):
        versions.add(branch)
    if versions:
        # Icy's broad WoW category isn't proof of live applicability when the
        # article explicitly concerns a PTR or names a different product.
        if source == 'icy_veins' and versions == {'retail'}:
            if _FOREVER.search(text) or _CLASSIC.search(text):
                return 'other'
            if _TEST.search(text):
                return 'test'
        return versions.pop() if len(versions) == 1 else 'other'

    if _CLASSIC.search(text):
        return 'other'
    if _TEST.search(text):
        versions.add('test')
    if _FOREVER.search(text) or (source == 'exwind' and '魔兽世界：永恒' in text):
        versions.add('forever')
    # Midnight is a product name: a Midnight PTR headline concerns the test realm.
    if _RETAIL.search(text) or (_MIDNIGHT.search(text) and 'test' not in versions):
        versions.add('retail')
    return versions.pop() if len(versions) == 1 else 'other'

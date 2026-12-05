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

# Match the complete patch, not a prefix of 12.20 or the 12.2.5 PTR.
_PATCH_NUMBER = re.compile(r'(?<![\d.])\d+(?:\.\d+)+(?!\d|\.\d)', re.ASCII)
_PATCH_PREFIX = re.compile(r'(?:^|[\]】]|\b(?:patch|version|ptr|versus|vs\.?|compared to|comparison with|changes?\s+(?:in|for))|补丁|版本|测试服)\s*$', re.I | re.ASCII)
_PATCH_SUFFIX = re.compile(r'\s*(?:ptr\b|patch\b|测试服|补丁|版本)', re.I | re.ASCII)
_QUANTITY_UNIT = re.compile(r'\s*(?:[%％日秒码米倍点]|(?:seconds?|minutes?|hours?|yards?|ms|sec|s)\b)', re.I | re.ASCII)


def _headline_patches(title):
    for match in _PATCH_NUMBER.finditer(title):
        tail = title[match.end():]
        if not _QUANTITY_UNIT.match(tail) and (_PATCH_PREFIX.search(title[:match.start()]) or _PATCH_SUFFIX.match(tail)):
            yield match[0]

_ECLIPSE = re.compile(r'\bmidnight\s*:\s*eclipse\b|临界蚀刻', re.I | re.ASCII)
_OTHER_PRODUCT = re.compile(r'\bforever\b|怀旧|魔兽世界：永恒|[\[【]无限[\]】]', re.I | re.ASCII)


def is_home_ptr_12_2(row):
    """A test realm is necessary but not sufficient evidence of this patch."""
    if home_news_version(row) != 'test':
        return False
    if row.get('source') == 'wowhead' and _wowhead_news_branch(row.get('url') or '') == 'beta':
        return False
    text = '\n'.join((row.get('title') or '', row.get('title_cn') or ''))
    category = row.get('forum_category') or {}
    evidence = text + '\n' + (category.get('name') or '')
    if _CLASSIC.search(evidence) or _FOREVER.search(evidence) or _OTHER_PRODUCT.search(evidence):
        return False
    if re.search(r'\b(?:alpha|beta)\b', evidence, re.I | re.ASCII):
        return False
    patches = [p for title in evidence.splitlines() for p in _headline_patches(title)]
    if any(p not in ('12.2', '12.2.0') and not p.startswith('12.2.0.') for p in patches):
        return False
    # Discourse category 353 = In Development / Midnight: Eclipse PTR;
    # the generic In Development parent does not establish a patch.
    eclipse_board = (row.get('source') == 'blizzard_tracker' and row.get('game_version') == 'test'
                     and category.get('id') == 353)
    return eclipse_board or bool(patches or _ECLIPSE.search(text))


def _prefix_versions(title):
    versions = set()
    while match := _PREFIX.match(title):
        labels = [label.strip().casefold() for label in match[1].split('/')]
        # Icy Veins records multi-category news as a single slash-separated tag.
        if any(label in _TAGS for label in labels):
            versions.update(_TAGS.get(label, 'other') for label in labels)
        title = title[match.end():]
    return versions


def _wowhead_news_branch(url):
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.netloc.lower() not in ('www.wowhead.com', 'wowhead.com'):
        return None
    parts = parsed.path.strip('/').split('/')
    if len(parts) == 3 and parts[1] == 'news':
        return parts[0]
    return None  # /news/ alone is not a retail category.


def _wowhead_version(url):
    return {'forever': 'forever', 'ptr': 'test', 'ptr-2': 'test', 'beta': 'test',
            'classic': 'other', 'mop-classic': 'other', 'tbc': 'other', 'cata': 'other'}.get(_wowhead_news_branch(url) or '')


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

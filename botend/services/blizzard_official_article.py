"""Parse WoW news offline. Returned HTML is ingestion input, not OSS-ready HTML.

Fetchers must check every redirect *before* following it. Mirror accepted CMS
images and omit failed mirrors before publishing; this module performs no I/O.
"""
import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, NavigableString


_HOSTS = {'worldofwarcraft.com', 'worldofwarcraft.blizzard.com'}
_ROUTE = re.compile(r'/(?:[a-z]{2}-[a-z]{2}/)?news/([1-9][0-9]*)(?:/[a-zA-Z0-9_-]+)?/?')
_UNSAFE_URL_CHAR = re.compile(r'[\s<>"\\\x00-\x1f\x7f]')
_CMS_IMAGE = re.compile(r'https://bnetcmsus-a\.akamaihd\.net/cms/(?:[\w-]+/)*[\w-]+\.(?:png|jpe?g|webp|gif)',
                        re.I | re.ASCII)
_CTA = re.compile(r'view (?:the )?full article', re.I)
_BODY_TAGS = set('p h1 h2 h3 h4 h5 h6 ul ol li dl dt dd blockquote figure figcaption aside table caption '
                 'thead tbody tfoot tr th td strong b em i u s del ins small sub sup br hr pre code div span a img'.split())
_DROP = ('script, style, noscript, template, form, iframe, object, embed, svg, math, nav, footer, '
         'button, video, audio, textarea, xmp, plaintext, title, [hidden], [aria-hidden="true"]')


def _news_id(url, *, canonical=False):
    if not isinstance(url, str) or not url or _UNSAFE_URL_CHAR.search(url):
        return ''
    try:
        parts = urlparse(url)
    except ValueError:
        return ''
    # Blizzard emits an HTTP canonical. Never return it as a fetch candidate.
    if parts.scheme != 'https' and not (canonical and parts.scheme == 'http'):
        return ''
    port = ':443' if parts.scheme == 'https' else ':80'
    if parts.netloc.lower().removesuffix(port) not in _HOSTS or any(c in url for c in '?#;'):
        return ''
    match = _ROUTE.fullmatch(parts.path)
    return match.group(1) if match else ''


def official_news_id(url) -> str:
    """Fetch identity of an absolute HTTPS WoW news URL, or ''."""
    return _news_id(url)


def _label(tag):
    return ' '.join(tag.get_text(' ', strip=True).split())


def official_news_link(forum_blocks) -> str | None:
    """Return a verified CTA URL, '' for no CTA, or None for a rejected CTA."""
    found = ''
    for block in forum_blocks or ():
        if not isinstance(block, dict) or block.get('type') != 'html' or not isinstance(block.get('html'), str):
            continue
        soup = BeautifulSoup(block['html'], 'html.parser')
        for node in soup.select(_DROP + ', blockquote, aside.quote'):
            node.decompose()
        for link in soup.select('a'):
            if _CTA.fullmatch(_label(link)):
                url = link.get('href')
                key = official_news_id(url)
                if not key or (found and official_news_id(found) != key):
                    return None
                found = found or url
    return found


def _article_href(raw, base):
    if not raw or _UNSAFE_URL_CHAR.search(raw):
        return ''
    try:
        url = urljoin(base, raw)
        parts = urlparse(url)
        if parts.scheme not in ('https', 'http') or not parts.hostname or parts.username is not None:
            return ''
        # The downstream uploader also fetches image-looking anchor hrefs.
        if re.search(r'\.(?:png|jpe?g|gif|webp)$', parts.path, re.I) and not _CMS_IMAGE.fullmatch(url):
            return ''
        return url
    except ValueError:
        return ''


def _clean_body(root, base):
    for node in root.find_all(string=True):
        if type(node) is not NavigableString:  # comments, directives, CDATA, etc.
            node.extract()
    for tag in root.find_all(True):
        if tag.name not in _BODY_TAGS:
            tag.unwrap()
        elif tag.name == 'img':
            src = tag.get('src', '')
            if _CMS_IMAGE.fullmatch(src):
                tag.attrs = {'src': src, 'alt': tag.get('alt', '')}
            else:
                tag.decompose()
        elif tag.name == 'a':
            href = _article_href(tag.get('href', ''), base)
            tag.attrs = {'href': href} if href else {}
        else:
            attrs = ('rowspan', 'colspan') if tag.name in ('th', 'td') else ('start',) if tag.name == 'ol' else ()
            tag.attrs = {a: tag[a] for a in attrs if a in tag.attrs and re.fullmatch(r'[0-9]{1,4}', tag[a])}


def official_news_blocks(html, *, requested_url, final_url) -> list:
    """Return one ordered, sanitized HTML block, or [] on missing/conflicting evidence."""
    key = official_news_id(requested_url)
    if not key or official_news_id(final_url) != key or not isinstance(html, (str, bytes)) or not html:
        return []
    soup = BeautifulSoup(html, 'html.parser')
    canon = soup.select('head link[rel~=canonical i]')
    if len(canon) != 1 or _news_id(canon[0].get('href'), canonical=True) != key:
        return []
    if any(_news_id(tag.get('content'), canonical=True) != key for tag in soup.select('head meta[property="og:url"]')):
        return []
    for tag in soup.select(_DROP):
        tag.decompose()
    roots = soup.select('#blog .Blog > .detail')
    if len(roots) != 1:
        return []
    root = roots[0]
    _clean_body(root, final_url)
    text = _label(root)
    summaries = soup.select('head meta[name="description"], head meta[property="og:description"]')
    if not text or any(text == ' '.join(tag.get('content', '').split()) for tag in summaries):
        return []
    # A headline plus one teaser paragraph is not evidence of a full body.
    # Prefer leaving a short/ambiguous post unchanged to promoting its summary.
    if not root.select_one('table tr, li, figure img') and sum(bool(_label(p)) for p in root.select('p')) < 2:
        return []
    if any(_CTA.fullmatch(_label(a)) for a in root.select('a')):
        return []
    return [{'type': 'html', 'html': root.decode_contents().strip()}]

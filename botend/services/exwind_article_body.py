"""Extract only Exwind's detail body; never feed listing HTML or arbitrary image URLs to the reader."""
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Comment

from botend.services import article_image_service
from utils.log import logger


_TAGS = set('p div span strong b em i u del s sub sup br hr h1 h2 h3 h4 h5 h6 ul ol li dl dt dd '
            'blockquote table thead tbody tfoot tr th td caption pre code a aside figure figcaption img'.split())
# Only public, unsigned static assets seen in the source. Not an open URL fetcher.
_CDN_IMAGE = re.compile(r'https://bnetcmsus-a\.akamaihd\.net/cms/(?:[\w-]+/)*[\w-]+\.(?:png|jpe?g|gif|webp)', re.I | re.ASCII)


def exwind_image_allowed(url):
    return bool(_CDN_IMAGE.fullmatch(url))


def exwind_post_key(url):
    """Both the legacy and zhCN routes name a post by (section, slug)."""
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if (parts.scheme != 'https' or parts.netloc.lower() not in ('exwind.net', 'www.exwind.net')
            or parts.query or parts.fragment):
        return None
    match = re.fullmatch(r'/(?:zhCN/)?post/([\w-]+)/([\w-]+)/?', parts.path)
    return match.groups() if match else None


def exwind_post_urls(url):
    key = exwind_post_key(url)
    if not key:
        return ()
    section, slug = key
    return tuple(f'https://{host}/{locale}post/{section}/{slug}{slash}'
                 for host in ('exwind.net', 'www.exwind.net') for locale in ('zhCN/', '')
                 for slash in ('/', ''))


def _web_url(raw, base):
    value = (raw or '').strip()
    if not value or re.search(r'[\s<>"\\\x00-\x1f\x7f]', value):
        return ''
    try:
        url = urljoin(base, value)
        parts = urlsplit(url)
        if parts.scheme in ('http', 'https') and parts.hostname and not parts.username and not parts.password:
            return url
    except ValueError:
        pass
    return ''


def _managed_image(url):
    if not url.startswith('https://') or _web_url(url, '') != url:
        return False
    parts = urlsplit(url)
    return (not parts.query and not parts.fragment and ':' not in parts.netloc
            and re.fullmatch(r'/(?:[\w-]+/)*[\w.-]+\.(?:png|jpe?g|gif|webp)', parts.path, re.I | re.ASCII)
            and article_image_service._is_managed_article_image_url(url))


def exwind_article_blocks(html_text, article_url, *, mirror_images=False, req=None):
    soup = BeautifulSoup(html_text or '', 'html.parser')
    root = soup.select_one('#article-body .EXWIND_content') or soup.select_one('.EXWIND_content') or soup.select_one('#article-body')
    if root is None:
        return []
    for tag in root.select('script, style, noscript, template, iframe, object, embed, svg, math, form, button, nav, footer'):
        tag.decompose()
    for comment in root.find_all(string=lambda node: isinstance(node, Comment)):
        comment.extract()

    cache = {}
    for picture in root.find_all('picture'):
        if not picture.img:
            picture.append(soup.new_tag('img'))
    for img in root.find_all('img'):
        candidates = [img.get('src'), img.get('data-src'), img.get('data-source-src')]
        picture = img.find_parent('picture')
        for node in [img, *(picture.find_all('source') if picture else [])]:
            for entry in (node.get('srcset') or '').split(','):
                candidates.extend(entry.strip().split()[:1])
        managed = ''
        for candidate in candidates:
            url = _web_url(candidate, article_url)
            if _managed_image(url):
                managed = url
                break
            if mirror_images and exwind_image_allowed(url):
                if url not in cache:
                    cache[url] = article_image_service.download_and_upload_article_image(
                        url, req=req, article_url=article_url, source='exwind') or ''
                    if not _managed_image(cache[url]):
                        logger.warning('[Exwind] image not mirrored: %s (%s)', url, article_url)
                if _managed_image(cache[url]):
                    managed = cache[url]
                    break
        # A lightbox must not link to the upstream image when mirroring failed.
        link = img.find_parent('a')
        if link is not None and not link.get_text(strip=True):
            if managed:
                link['href'] = managed
            else:
                link.unwrap()
        if managed:
            img.attrs = {'src': managed, 'alt': str(img.get('alt') or '')}
        else:
            img.decompose()

    for tag in root.find_all(True):
        if tag.name not in _TAGS:
            tag.unwrap()
            continue
        if tag.name == 'img':  # Already reduced to managed src and plain alt.
            continue
        attrs = {key: tag[key] for key in ('colspan', 'rowspan', 'start')
                 if key in tag.attrs and re.fullmatch(r'[0-9]{1,4}', str(tag[key]))}
        # Scope source anchors to this fragment, not the reader's DOM.
        if tag.get('id') and re.fullmatch(r'[\w-]+', tag['id']):
            attrs['id'] = 'exwind-' + tag['id']
        if tag.name == 'a':
            href = tag.get('href', '')
            target = '#exwind-' + href[1:] if re.fullmatch(r'#[\w-]+', href) else _web_url(href, article_url)
            if target:
                attrs['href'] = target
        tag.attrs = attrs
    if not (root.get_text(strip=True) or root.img):
        return []
    return [{'type': 'html', 'html': root.decode_contents().strip()}]

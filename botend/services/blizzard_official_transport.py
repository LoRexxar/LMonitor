"""Bounded public WoW news fetch. No LReq retries, browser fallback or implicit redirects."""
import re
from hashlib import sha256
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from requests import Request

from botend.interface.ossupload import ossUploadBytes
from botend.services.article_image_service import _is_managed_article_image_url
from botend.services.blizzard_official_article import official_news_blocks, official_news_id
from botend.services.exwind_article_body import exwind_image_allowed  # same public Blizzard CMS


MAX_HOPS = 3  # total HTML requests per article, including the initial URL
MAX_IMAGES = 16
HTML_LIMIT = 2 * 1024 * 1024
IMAGE_LIMIT = 8 * 1024 * 1024


class OfficialFetchError(ValueError):
    pass


def _get(req, url):
    # Use the task-configured LReq transport/proxies but neither its cookies nor
    # .netrc auth. The adapter issues exactly one request; it does not resolve
    # redirects (even Session.send(allow_redirects=False) consumes redirect bodies).
    session = req.s
    options = session.merge_environment_settings(url, {}, True, True, None)
    options['cert'] = None  # no task/client identity on these public hosts
    prepared = Request('GET', url, headers={'User-Agent': 'Mozilla/5.0', 'Accept-Encoding': 'identity'}).prepare()
    return session.get_adapter(url).send(prepared, timeout=(5, 12), **options)


def _read(response, limit):
    if int(response.headers.get('Content-Length', 0)) > limit:
        raise OfficialFetchError('size_limit')
    result = bytearray()
    for chunk in response.iter_content(65536):
        if len(chunk) + len(result) > limit:
            raise OfficialFetchError('size_limit')
        result.extend(chunk)
    return bytes(result)


def _news_html(req, requested, check):
    key = official_news_id(requested)
    seen = set()
    url = requested
    for _ in range(MAX_HOPS):
        if not key or official_news_id(url) != key or url in seen:
            raise OfficialFetchError('redirect_identity')
        seen.add(url)
        check()
        with _get(req, url) as response:
            check()
            if official_news_id(response.url) != key:
                raise OfficialFetchError('response_identity')
            if response.status_code in (301, 302, 303, 307, 308):
                target = response.headers.get('Location', '')
                if not target or re.search(r'[\s\\\x00-\x1f\x7f]', target):
                    raise OfficialFetchError('redirect_location')
                url = urljoin(url, target)
                continue
            if response.status_code != 200 or response.headers.get('Content-Type', '').split(';')[0].lower() != 'text/html':
                raise OfficialFetchError('not_html')
            return _read(response, HTML_LIMIT), response.url
    raise OfficialFetchError('redirect_limit')


def _mirror(req, url, key, check):
    if not exwind_image_allowed(url):
        raise OfficialFetchError('image_origin')
    check()
    with _get(req, url) as response:
        mime = response.headers.get('Content-Type', '').lower().split(';')[0]
        suffix = {'image/jpeg': 'jpg', 'image/png': 'png', 'image/webp': 'webp', 'image/gif': 'gif'}.get(mime)
        if response.status_code != 200 or response.url != url or not suffix:
            raise OfficialFetchError('image_response')
        data = _read(response, IMAGE_LIMIT)
    signatures = {'png': data.startswith(b'\x89PNG\r\n\x1a\n'), 'jpg': data.startswith(b'\xff\xd8\xff'),
                  'gif': data.startswith((b'GIF87a', b'GIF89a')), 'webp': data[:4] == b'RIFF' and data[8:12] == b'WEBP'}
    if not signatures[suffix]:
        raise OfficialFetchError('image_format')
    check()
    object_key = f'portal/articles/blizzard_tracker/{key}/{sha256(data).hexdigest()}.{suffix}'
    receipt = ossUploadBytes(data, object_key=object_key) or ''
    parts = urlsplit(receipt)
    if (not _is_managed_article_image_url(receipt) or parts.scheme != 'https' or parts.netloc != parts.hostname
            or parts.query or parts.fragment or not parts.path.endswith('/' + object_key)):
        raise OfficialFetchError('image_not_mirrored')
    return receipt


def fetch_official_blocks(req, requested_url, *, check):
    html, final = _news_html(req, requested_url, check)
    check()
    blocks = official_news_blocks(html, requested_url=requested_url, final_url=final)
    if not blocks:
        raise OfficialFetchError('no_verified_body')
    # The parser returns sanitized HTML with only CMS img[src] / image links.
    # Mirror every display path (including click-throughs) or publish nothing.
    cache = {}
    for block in blocks:
        doc = BeautifulSoup(block['html'], 'html.parser')
        for node in doc.select('img[src], a[href]'):
            attr = 'src' if node.name == 'img' else 'href'
            url = node[attr]
            if attr == 'href' and not exwind_image_allowed(url):
                continue
            if url not in cache:
                if len(cache) >= MAX_IMAGES:
                    raise OfficialFetchError('image_limit')
                cache[url] = _mirror(req, url, official_news_id(requested_url), check)
            node[attr] = cache[url]
        block['html'] = str(doc)
    blocks[0].update(official_article_url=requested_url, official_article_final_url=final)
    return blocks

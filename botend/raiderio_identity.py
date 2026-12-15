"""Exact activity identity shared by persistence and lookups.

Realm slugs must already come from the canonical realm resolver. Hashing the
UTF-8 tuple avoids MySQL's accent-insensitive character-name comparisons.
"""
import hashlib
import json
import unicodedata
from urllib.parse import urlsplit


RAIDERIO_WEB_HOSTS = frozenset({'raider.io', 'www.raider.io', 'raiderio.com', 'www.raiderio.com'})
RAIDERIO_CDN_HOST = 'cdn.raiderio.net'
RAIDERIO_GUARDED_HOSTS = RAIDERIO_WEB_HOSTS | {RAIDERIO_CDN_HOST}


def raiderio_web_path(value, *, allow_query=False):
    """仅返回可信 HTTPS 站点路径，拒绝凭据、端口及异常字符。"""
    if not isinstance(value, str) or '\\' in value or any(c.isspace() or ord(c) < 32 for c in value):
        return ''
    try:
        url = urlsplit(value)
    except ValueError:
        return ''
    if url.scheme != 'https' or url.netloc not in RAIDERIO_WEB_HOSTS:
        return ''
    if not allow_query and ('?' in value or '#' in value):
        return ''
    return url.path


def normalized_name(value):
    return unicodedata.normalize('NFC', value.strip()).casefold()


def activity_identity_digest(region, realm_slug, character_name):
    identity = [region.strip().lower(), realm_slug.strip().lower(), normalized_name(character_name)]
    encoded = json.dumps(identity, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()

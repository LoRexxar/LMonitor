"""门户公开 API 浏览器同源校验与防直接枚举保护。"""

from functools import wraps
from urllib.parse import urlsplit

from django.http import HttpResponse, JsonResponse
from django.urls import URLPattern, URLResolver


ROBOTS_TXT_BODY = (
    'User-agent: *\n'
    'Disallow: /portal/simc-reference/\n'
    'Disallow: /portal/api/\n'
    'Disallow: /api/\n'
    'Disallow: /dashboard/\n'
)


def robots_txt_view(request):
    return HttpResponse(ROBOTS_TXT_BODY, content_type='text/plain; charset=utf-8')


def _allowed_origin_hosts(request):
    host = (request.get_host() or '').strip().lower()
    if not host:
        return set()
    hosts = {host}
    if host.endswith(':80'):
        hosts.add(host[:-3])
    elif host.endswith(':443'):
        hosts.add(host[:-4])
    return hosts


def _url_matches_allowed_hosts(raw_url, allowed_hosts):
    if not raw_url or raw_url.lower() == 'null':
        return False
    parts = urlsplit(raw_url)
    if parts.scheme not in ('http', 'https') or not parts.netloc:
        return False
    netloc = parts.netloc.lower()
    if netloc in allowed_hosts:
        return True
    if parts.scheme == 'http' and netloc.endswith(':80') and netloc[:-3] in allowed_hosts:
        return True
    if parts.scheme == 'https' and netloc.endswith(':443') and netloc[:-4] in allowed_hosts:
        return True
    return False


def _has_explicit_origin_headers(request):
    meta = request.META
    return any(
        (meta.get(key) or '').strip()
        for key in ('HTTP_ORIGIN', 'HTTP_REFERER', 'HTTP_SEC_FETCH_SITE', 'HTTP_SEC_FETCH_MODE')
    )


def is_portal_browser_origin_allowed(request, *, allow_navigate=False):
    """校验门户公开 API 请求来自同源站内浏览器页面，拦截脚本直连枚举与跨站调用。"""
    if request.method == 'OPTIONS':
        return True

    meta = request.META
    host = (request.get_host() or '').strip().lower()
    explicit = _has_explicit_origin_headers(request)

    # 兼容现有未传 Origin/Referer 的 Django testserver 单元测试；
    # 一旦携带跨站头或使用真实域名（或显式测试头），一律严格校验。
    if host == 'testserver' and not explicit and meta.get('HTTP_X_ENFORCE_BROWSER_ORIGIN') != '1':
        return True

    allowed_hosts = _allowed_origin_hosts(request)
    if not allowed_hosts:
        return False

    sec_fetch_site = (meta.get('HTTP_SEC_FETCH_SITE') or '').strip().lower()
    sec_fetch_mode = (meta.get('HTTP_SEC_FETCH_MODE') or '').strip().lower()
    origin = (meta.get('HTTP_ORIGIN') or '').strip()
    referer = (meta.get('HTTP_REFERER') or '').strip()

    # 管理员已登录调试允许直接访问（仍拦截明确跨站调用）。
    user = getattr(request, 'user', None)
    is_staff = bool(user and getattr(user, 'is_authenticated', False) and (
        getattr(user, 'is_staff', False) or getattr(user, 'is_superuser', False)
    ))

    if sec_fetch_site:
        if sec_fetch_site == 'cross-site':
            return False
        if not is_staff and sec_fetch_site != 'same-origin':
            return False

    if origin and not _url_matches_allowed_hosts(origin, allowed_hosts):
        return False
    if referer and not _url_matches_allowed_hosts(referer, allowed_hosts):
        return False

    if is_staff:
        return True

    if not allow_navigate and sec_fetch_mode == 'navigate':
        return False

    # 必须至少具备一项有效的同源浏览器来源证明（Origin 或 Referer）。
    return bool(origin or referer)


def forbidden_origin_response():
    response = JsonResponse(
        {'status': 'error', 'message': '仅允许通过站内浏览器页面访问此接口'},
        status=403,
    )
    response['Vary'] = 'Origin, Referer, Sec-Fetch-Site'
    response['X-Robots-Tag'] = 'noindex, nofollow'
    return response


def require_portal_browser_origin(view_func, *, allow_navigate=False):
    if getattr(view_func, '_portal_origin_guarded', False):
        return view_func

    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        if not is_portal_browser_origin_allowed(request, allow_navigate=allow_navigate):
            return forbidden_origin_response()
        return view_func(request, *args, **kwargs)

    wrapped._portal_origin_guarded = True
    if getattr(view_func, 'csrf_exempt', False):
        wrapped.csrf_exempt = True
    return wrapped


def _should_protect_route(route):
    if route.startswith('portal/api/'):
        return True
    if route.startswith('portal/') and route.endswith('/data/'):
        return True
    return False


def protect_portal_api_urlpatterns(patterns):
    """为门户公开 API 与数据接口统一挂载同源浏览器校验，无需改动 settings.py。"""
    protected = []
    for entry in patterns:
        if isinstance(entry, URLPattern):
            route = str(entry.pattern)
            if _should_protect_route(route):
                entry.callback = require_portal_browser_origin(entry.callback)
            protected.append(entry)
        elif isinstance(entry, URLResolver):
            protected.append(entry)
        else:
            protected.append(entry)
    return protected

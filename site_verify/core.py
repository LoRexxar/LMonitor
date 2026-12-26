"""标准库 HTTP、凭据隔离与检查调度。"""
import gzip
import http.client
import json
import re
import ssl
import threading
import time
from dataclasses import dataclass
from enum import Enum
from http.cookiejar import CookieJar
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit, urlencode, parse_qsl
from urllib.request import Request, build_opener, HTTPCookieProcessor, HTTPRedirectHandler, HTTPSHandler


class Status(str, Enum):
    PASS = 'PASS'
    WARN = 'WARN'
    FAIL = 'FAIL'
    SKIP = 'SKIP'


@dataclass
class CheckResult:
    suite: str
    check_id: str
    layer: str
    status: Status
    message: str
    duration_ms: int
    url: str = ''
    details: dict | None = None


@dataclass
class SuiteResult:
    name: str
    title: str
    results: list
    duration_ms: int


class Failure(ValueError):
    pass


class WarningResult(Failure):
    pass


class Skip(Failure):
    pass


def require(condition, message):
    if not condition:
        raise Failure(message)


def elapsed(start):
    return round((time.monotonic() - start) * 1000)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def safe_url(url):
    parts = urlsplit(url)
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query)
                       if k in ('class', 'spec', 'branch', 'version', 'region', 'season', 'selected')])
    return parts._replace(query=query, fragment='', netloc=parts.netloc.split('@')[-1]).geturl()


_tls = ssl.create_default_context()


class PersistentHTTPS(HTTPSHandler):
    """每个线程只复用同一站点、同一代理的 HTTPS 连接。"""

    def __init__(self):
        super().__init__(context=_tls)
        self.local = threading.local()

    def https_open(self, req):
        tunnel = getattr(req, '_tunnel_host', None)
        key = req.host, tunnel
        headers = dict(req.header_items())
        proxy = headers.pop('Proxy-authorization', None)
        conn = getattr(self.local, 'conn', None)
        if conn is None or self.local.key != key:
            if conn:
                conn.close()
            conn = http.client.HTTPSConnection(req.host, timeout=req.timeout, context=_tls)
            if tunnel:
                conn.set_tunnel(tunnel, headers={'Proxy-Authorization': proxy} if proxy else {})
            self.local.conn, self.local.key = conn, key
        try:
            conn.request(req.get_method(), req.selector, req.data, headers)
            response = conn.getresponse()
        except (OSError, http.client.HTTPException):
            conn.close()
            raise
        response.url = req.full_url
        response.msg = response.reason
        if response.status != 200 and conn.sock:
            # 与 urllib 一样保留响应文件供重定向和 HTTPError 处理。
            conn.sock.close()
            conn.sock = None
        return response


_error_page = re.compile(r'Traceback \(most recent call last\)|Server Error \(500\)|TemplateSyntaxError|DoesNotExist at /', re.I)


class SiteHttpClient:
    def __init__(self, base_url, timeout=25, cookie='', *, local=None, full_panels=False):
        self.full_panels = full_panels
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout
        self.cookie = cookie
        self.local = local or threading.local()
        self.jar = CookieJar()
        self.opener = build_opener(NoRedirect(), PersistentHTTPS(), HTTPCookieProcessor(self.jar))
        self.media = build_opener(NoRedirect(), HTTPSHandler(context=_tls))

    def _request(self, path, method='GET', body=None, follow=True, headers=None, probe=False):
        url = urljoin(self.base_url + '/', path)
        for hop in range(5):
            parts = urlsplit(url)
            same = (parts.scheme, parts.netloc) == (urlsplit(self.base_url).scheme, urlsplit(self.base_url).netloc)
            require(parts.scheme in ('http', 'https') and not parts.username and not parts.password, '无效 HTTP 地址')
            require(same or (probe and parts.scheme == 'https'), '拒绝跨站请求')
            for attempt in range(2):
                request = Request(url, data=body, method=method, headers={
                    'User-Agent': 'LMonitor-SiteVerify/1.0', 'Accept-Encoding': 'gzip', **(headers or {})})
                if same and self.cookie:
                    request.add_unredirected_header('Cookie', self.cookie)
                started = time.monotonic()
                status = 0
                try:
                    try:
                        response = (self.opener if same else self.media).open(request, timeout=self.timeout)
                    except HTTPError as exc:
                        response = exc
                    with response:
                        status = response.code
                        location = response.headers.get('Location')
                        if follow and status in (301, 302, 303, 307, 308):
                            require(location and method in ('GET', 'HEAD'), '拒绝异常重定向')
                            url = urljoin(url, location)
                            break
                        if probe or status in (301, 302, 303, 307, 308):
                            return status, ''
                        data = response.read()
                        if response.headers.get('Content-Encoding') == 'gzip':
                            data = gzip.decompress(data)
                        text = data.decode('utf-8-sig')
                        if response.headers.get_content_type() != 'application/json':
                            require(not _error_page.search(text), '响应包含 Django 错误页特征')
                        return status, text
                except (URLError, TimeoutError, ConnectionResetError, http.client.RemoteDisconnected) as exc:
                    cause = getattr(exc, 'reason', exc)
                    if attempt or method == 'POST' or not isinstance(
                            cause, (TimeoutError, ConnectionResetError, http.client.RemoteDisconnected)):
                        raise Failure('网络请求失败 ' + type(cause).__name__) from exc
                finally:
                    if hasattr(self.local, 'requests'):
                        self.local.requests.append(dict(url=safe_url(request.full_url), method=method,
                                                        status=status, duration_ms=elapsed(started)))
                time.sleep(0.4)
        raise Failure('重定向次数过多')

    def get_raw(self, path, follow_redirects=False, headers=None):
        return self._request(path, follow=follow_redirects, headers=headers)

    def _same_origin_api_headers(self, path, extra=None):
        headers = {
            'Referer': self.base_url + '/',
            'Sec-Fetch-Site': 'same-origin',
            'Sec-Fetch-Mode': 'cors',
        }
        if extra:
            headers.update(extra)
        return headers

    def get_text(self, path, expected_status=200, *, headers=None):
        status, text = self.get_raw(path, True, headers=headers)
        require(status == expected_status, f'HTTP {status}，预期 {expected_status}')
        require(text.strip() or status != 200, '空响应')
        return text

    def get_json(self, path, expected_status=200):
        return json.loads(self.get_text(path, expected_status, headers=self._same_origin_api_headers(path)))

    def post_json(self, path, payload, expected_status=200, *, csrf=None):
        headers = self._same_origin_api_headers(path, {
            'Content-Type': 'application/json',
            'Origin': self.base_url,
            'Referer': self.base_url + path,
        })
        if csrf:
            headers['X-CSRFToken'] = csrf
        status, text = self._request(path, 'POST', json.dumps(payload).encode(), headers=headers)
        require(status == expected_status, f'POST HTTP {status}，预期 {expected_status}')
        return json.loads(text)

    def head_or_get_ok(self, url):
        status, _ = self._request(url, 'HEAD', probe=True)
        if status != 200:
            status, _ = self._request(url, probe=True)
        require(status == 200, f'资源 HTTP {status}')
        return True

    def login(self, username, password):
        path = '/auth/login/'
        page = self.get_text(path)
        token = re.search(r'name=["\x27]csrfmiddlewaretoken["\x27][^>]*value=["\x27]([^"\x27]+)', page)
        require(token, '登录页缺少 CSRF 令牌')
        result = self.post_json(path, dict(username=username, password=password), csrf=token[1])
        require(result.get('status') == 'success', '登录失败，请核对凭据和账号状态')


class Suite:
    def __init__(self, module, client, pool, layer, credentials):
        self.name = module.__name__.split('.')[-1]
        self.title = module.TITLE
        self.client = client
        self.pool = pool
        self.layer = layer
        self.credentials = credentials
        self.jobs = []
        self._lock = threading.Lock()
        self.started = None
        self.finished = 0

    def add(self, layer, key, check, *args):
        if self.layer in ('all', layer.lower()):
            with self._lock:
                self.jobs.append(self.pool.submit(self._run, layer, key, check, args))

    def pages(self, *paths):
        for path in paths:
            self.add('L1', path, self.client.get_text, path)

    def _run(self, layer, key, check, args):
        start = time.monotonic()
        with self._lock:
            if self.started is None:
                self.started = start
        self.client.local.requests = requests = []
        try:
            check(*args)
            status, message = Status.PASS, '通过'
        except Skip as exc:
            status, message = Status.SKIP, str(exc)
        except WarningResult as exc:
            status, message = Status.WARN, str(exc)
        except Failure as exc:
            status, message = Status.FAIL, str(exc)
        except Exception as exc:
            # 不透传服务器响应、请求参数或异常原文。
            status, message = Status.FAIL, '检查异常 ' + type(exc).__name__
        with self._lock:
            self.finished = time.monotonic()
        if status != Status.PASS and requests and requests[-1]['status'] >= 400:
            code = requests[-1]['status']
            if str(code) not in message:
                message += f'（HTTP {code}）'
        return CheckResult(self.name, key, layer, status, message, elapsed(start),
                           requests[-1]['url'] if requests else '', {'requests': requests})

    def collect(self):
        # 列表请求可以追加详情检查，工作线程本身不等待其他任务。
        results = []
        index = 0
        while True:
            with self._lock:
                if index == len(self.jobs):
                    break
                job = self.jobs[index]
                index += 1
            results.append(job.result())
        return SuiteResult(self.name, self.title, sorted(results, key=lambda x: (x.layer, x.check_id)),
                           round((self.finished - self.started) * 1000) if self.started else 0)

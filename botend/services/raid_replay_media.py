"""回放的原画下载和备用取流。音视频每段至多 1 MiB，日志课压缩轨迹至多 4 MiB。"""

import hashlib
import re
from datetime import timedelta
from urllib.parse import quote

import urllib3
from django.conf import settings
from django.http import HttpResponse

LIMIT = 1024 * 1024
_POOL = urllib3.PoolManager(maxsize=8, block=True)


def video_download_url(key, filename):
    """只为目录中的原画签发直链，下载不占用站点的取流连接。"""
    import alibabacloud_oss_v2 as oss

    config = settings.OSS_CONFIG
    cfg = oss.config.load_default()
    cfg.region = config["region"]
    cfg.endpoint = f"https://oss-{cfg.region}.aliyuncs.com"
    cfg.credentials_provider = oss.credentials.StaticCredentialsProvider(
        config["access_key_id"], config["access_key_secret"],
    )
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", filename)
    request = oss.GetObjectRequest(
        bucket=config["bucket_name"], key=key,
        response_content_disposition=(
            'attachment; filename="WowDaily.mp4"; ' + "filename*=UTF-8''" + quote(name, safe="")
        ),
    )
    return oss.Client(cfg).presign(request, expires=timedelta(minutes=30)).url


def _origin(method, url, interval=None):
    headers = {"Accept-Encoding": "identity"}
    if interval:
        headers.update({"Range": interval, "x-oss-range-behavior": "standard"})
    return _POOL.request(
        method, url, headers=headers, preload_content=False, decode_content=False,
        retries=False, redirect=False, pool_timeout=0.25,
        timeout=urllib3.Timeout(connect=2, read=4),
    )


def track_data(url, digest):
    """仅中转目录内的压缩轨迹，限制响应体积，不解压或代理任意链接。"""
    try:
        upstream = _origin("GET", url)
        try:
            size = int(upstream.headers.get("Content-Length", "0"))
            if upstream.status != 200 or not 0 < size <= 4 * LIMIT:
                return HttpResponse(status=502)
            data = upstream.read(size)
            if len(data) != size or not data.startswith(b"\x1f\x8b") or hashlib.sha256(data).hexdigest() != digest:
                return HttpResponse(status=502)
        finally:
            upstream.close()
            upstream.release_conn()
    except (urllib3.exceptions.HTTPError, OSError, ValueError):
        return HttpResponse(status=502)
    return HttpResponse(data, content_type="application/gzip", headers={
        "X-Content-Type-Options": "nosniff", "X-Robots-Tag": "noindex, noarchive",
    })


def _invalid(total=None):
    response = HttpResponse(status=416)
    response["Accept-Ranges"] = "bytes"
    if total is not None:
        response["Content-Range"] = f"bytes */{total}"
    return response


def _segment(method, url, requested):
    match = re.fullmatch(r"bytes=([0-9]{0,18})-([0-9]{0,18})",
                         requested if requested is not None else "bytes=0-", re.I)
    if not match or not any(match.groups()):
        return _invalid()
    left, right = match.groups()
    start = int(left or 0)
    end = int(right) if right else start + LIMIT - 1
    if end < start or (not left and not end):
        return _invalid()

    mime = "audio/mp4" if url.endswith(".m4a") else "video/mp4"
    total = None
    # 后缀范围需先知道文件长度。普通播放和拖动只发一次有界 GET。
    if method == "HEAD" or not left:
        head = _origin("HEAD", url)
        try:
            if head.status != 200:
                return HttpResponse(status=502)
            total = int(head.headers.get("Content-Length", ""))
            if total <= 0:
                return HttpResponse(status=502)
            head.read()
        finally:
            head.close()
            head.release_conn()
        if requested is None:
            return HttpResponse(content_type=mime, headers={"Content-Length": total})
        if not left:
            start, end = max(0, total - end), total - 1
        if start >= total:
            return _invalid(total)
        end = min(end, total - 1)

    end = min(end, start + LIMIT - 1)
    data = b""
    if method == "GET":
        upstream = _origin("GET", url, f"bytes={start}-{end}")
        try:
            span = upstream.headers.get("Content-Range", "")
            if upstream.status == 416:
                missing = re.fullmatch(r"bytes \*/([0-9]{1,18})", span)
                if missing and start >= int(missing[1]):
                    return _invalid(int(missing[1]))
            bounds = re.fullmatch(r"bytes ([0-9]{1,18})-([0-9]{1,18})/([0-9]{1,18})", span)
            if upstream.status != 206 or not bounds or upstream.headers.get("Content-Encoding", "identity") != "identity":
                return HttpResponse(status=502)
            first, last, size = map(int, bounds.groups())
            if (first != start or size <= start or last != min(end, size - 1)
                    or (total is not None and total != size)
                    or upstream.headers.get("Content-Length") != str(last - first + 1)):
                return HttpResponse(status=502)
            end, total = last, size
            data = upstream.read(end - start + 1)
            if len(data) != end - start + 1:
                return HttpResponse(status=502)
        finally:
            upstream.close()
            upstream.release_conn()
    return HttpResponse(data, status=206, content_type=mime, headers={
        "Content-Range": f"bytes {start}-{end}/{total}",
        "Content-Length": end - start + 1,
    })


def media_segment(request, url):
    try:
        response = _segment(request.method, url, request.headers.get("Range"))
    except (urllib3.exceptions.HTTPError, OSError, ValueError):
        return HttpResponse(status=502)
    response["Accept-Ranges"] = "bytes"
    response["X-Content-Type-Options"] = "nosniff"
    response["X-Robots-Tag"] = "noindex, noarchive"
    return response

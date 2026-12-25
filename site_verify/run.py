"""全站 HTTP 联动验证入口。"""
import argparse
import math
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from site_verify.core import SiteHttpClient, Suite, elapsed
from site_verify.reporting import exit_code, output, report
from site_verify.suites import SUITES


def main(argv=None):
    parser = argparse.ArgumentParser(description='全站只读联动验收')
    parser.add_argument('--base-url', default='https://wowdaily.cn')
    parser.add_argument('--suite', action='append')
    parser.add_argument('--list-suites', action='store_true')
    parser.add_argument('--layer', choices=('all', 'l1', 'l2', 'l3'), default='all')
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--timeout', type=float, default=25)
    parser.add_argument('--json-out')
    parser.add_argument('--md-out')
    parser.add_argument('--strict', action='store_true')
    parser.add_argument('--full-panels', action='store_true', help='读取所有坐标，流量较大')
    for key in ('cookie', 'username', 'password'):
        parser.add_argument('--' + key, default=os.getenv('SITE_VERIFY_' + key.upper(), ''))
    args = parser.parse_args(argv)
    modules = {m.__name__.split('.')[-1]: m for m in SUITES}
    if args.list_suites:
        for key, module in modules.items():
            print(key, module.TITLE)
        return 0
    if args.layer == 'l3':
        parser.error('二期 Playwright 浏览器层待接入')
    if not 1 <= args.workers <= 8 or not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error('并发数须为 1 至 8，超时须为正数')
    try:
        url = urlsplit(args.base_url)
        port = url.port
    except ValueError:
        parser.error('无效站点地址')
    if (url.scheme not in ('http', 'https') or not url.hostname or url.path not in ('', '/')
            or url.query or url.fragment or '@' in url.netloc or port == 0):
        parser.error('请输入不含路径、凭据或查询参数的 HTTP(S) 站点地址')
    if not args.cookie and bool(args.username) != bool(args.password):
        parser.error('用户名和密码必须成对提供')
    if (args.cookie or args.username) and url.scheme != 'https' and url.hostname not in ('localhost', '127.0.0.1', '::1'):
        parser.error('非本机登录必须使用 HTTPS')
    selected = []
    for value in args.suite or modules:
        for name in value.split(','):
            name = name.strip()
            match = next((m for key, m in modules.items() if name in (key, key[:3])), None)
            if not match:
                parser.error('未知套件，请使用 --list-suites')
            if match not in selected:
                selected.append(match)

    start = time.monotonic()
    started = datetime.now(timezone.utc).isoformat()
    client = SiteHttpClient(args.base_url, args.timeout, full_panels=args.full_panels)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        suites = []
        for module in selected:
            suite = Suite(module, client, pool, args.layer, (args.cookie, args.username, args.password))
            module.register(suite)
            suites.append(suite)
        results = [s.collect() for s in suites]
    data = report(client.base_url, started, datetime.now(timezone.utc).isoformat(), elapsed(start), results)
    output(data, args.json_out, args.md_out)
    return exit_code(data, args.strict)


if __name__ == '__main__':
    sys.exit(main())

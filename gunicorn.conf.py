"""LMonitor 生产环境 Gunicorn WSGI 配置。"""

import os

bind = os.environ.get('GUNICORN_BIND', '0.0.0.0:18000')
# 4 核 8G 宿主机同时运行 lmback / lmsimc / nginx，默认 2 worker × 6 线程 = 最大 12 并发，
# 既消除单进程 GIL 卡死并将 Web 层 MySQL 连接硬限在 <= 12（远低于 max_connections=151），
# 又为夜间 WowDataUpdate 预留充足物理内存，避免把 8G 宿主机压入 Swap。
workers = int(os.environ.get('GUNICORN_WORKERS', '2'))
worker_class = os.environ.get('GUNICORN_WORKER_CLASS', 'gthread')
threads = int(os.environ.get('GUNICORN_THREADS', '6'))
backlog = int(os.environ.get('GUNICORN_BACKLOG', '256'))

# 定期平滑回收 worker，避免长跑内存碎片累积拖入 Swap。
max_requests = int(os.environ.get('GUNICORN_MAX_REQUESTS', '800'))
max_requests_jitter = int(os.environ.get('GUNICORN_MAX_REQUESTS_JITTER', '150'))

timeout = int(os.environ.get('GUNICORN_TIMEOUT', '90'))
graceful_timeout = int(os.environ.get('GUNICORN_GRACEFUL_TIMEOUT', '30'))
keepalive = int(os.environ.get('GUNICORN_KEEPALIVE', '5'))

# 禁止 preload_app，确保各 worker fork 后独立建立数据库连接且支持按 max_requests 干净重启。
preload_app = False
capture_output = True
loglevel = os.environ.get('GUNICORN_LOGLEVEL', 'info')
accesslog = os.environ.get('GUNICORN_ACCESSLOG', '-')
errorlog = os.environ.get('GUNICORN_ERRORLOG', '-')

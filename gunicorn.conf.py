"""LMonitor 生产环境 Gunicorn WSGI 配置。"""

import os

bind = os.environ.get('GUNICORN_BIND', '0.0.0.0:18000')
# 4 核 8G 宿主机同时运行 lmback / lmsimc / nginx，默认 3 worker × 4 线程 = 最大 12 并发，
# 消除单进程 GIL 卡死，并将 Web 层 MySQL 峰值连接硬限在 <= 12（远低于 max_connections=151）。
workers = int(os.environ.get('GUNICORN_WORKERS', '3'))
worker_class = os.environ.get('GUNICORN_WORKER_CLASS', 'gthread')
threads = int(os.environ.get('GUNICORN_THREADS', '4'))
backlog = int(os.environ.get('GUNICORN_BACKLOG', '256'))

# 定期平滑回收 worker，避免长跑内存碎片累积拖入 Swap。
max_requests = int(os.environ.get('GUNICORN_MAX_REQUESTS', '1500'))
max_requests_jitter = int(os.environ.get('GUNICORN_MAX_REQUESTS_JITTER', '250'))

timeout = int(os.environ.get('GUNICORN_TIMEOUT', '90'))
graceful_timeout = int(os.environ.get('GUNICORN_GRACEFUL_TIMEOUT', '30'))
keepalive = int(os.environ.get('GUNICORN_KEEPALIVE', '5'))

# 禁止 preload_app，确保各 worker fork 后独立建立数据库连接且支持按 max_requests 干净重启。
preload_app = False
capture_output = True
loglevel = os.environ.get('GUNICORN_LOGLEVEL', 'info')
accesslog = os.environ.get('GUNICORN_ACCESSLOG', '-')
errorlog = os.environ.get('GUNICORN_ERRORLOG', '-')

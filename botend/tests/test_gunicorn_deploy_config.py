"""Gunicorn 生产配置边界与参数覆盖回归测试。"""

import os
import runpy
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch


class GunicornConfigTests(TestCase):
    CONFIG_PATH = Path(__file__).resolve().parents[2] / 'gunicorn.conf.py'

    def test_default_limits_protect_mysql_connections_and_recycle_memory(self):
        with patch.dict(os.environ, {}, clear=False):
            for key in ('GUNICORN_BIND', 'GUNICORN_WORKERS', 'GUNICORN_WORKER_CLASS',
                        'GUNICORN_THREADS', 'GUNICORN_MAX_REQUESTS', 'GUNICORN_TIMEOUT'):
                os.environ.pop(key, None)
            cfg = runpy.run_path(str(self.CONFIG_PATH))

        self.assertEqual(cfg['bind'], '0.0.0.0:18000')
        self.assertEqual(cfg['worker_class'], 'gthread')
        self.assertGreaterEqual(cfg['workers'], 2)
        self.assertGreaterEqual(cfg['threads'], 2)
        # 严格控制并发上限，避免打满 MySQL max_connections=151
        self.assertLessEqual(cfg['workers'] * cfg['threads'], 32)
        self.assertGreater(cfg['max_requests'], 0)
        self.assertGreater(cfg['max_requests_jitter'], 0)
        self.assertFalse(cfg['preload_app'])
        self.assertGreaterEqual(cfg['timeout'], 30)

    def test_environment_overrides_apply_cleanly(self):
        overrides = {
            'GUNICORN_BIND': '127.0.0.1:18099',
            'GUNICORN_WORKERS': '2',
            'GUNICORN_THREADS': '3',
            'GUNICORN_MAX_REQUESTS': '800',
            'GUNICORN_TIMEOUT': '60',
        }
        with patch.dict(os.environ, overrides, clear=False):
            cfg = runpy.run_path(str(self.CONFIG_PATH))

        self.assertEqual(cfg['bind'], '127.0.0.1:18099')
        self.assertEqual(cfg['workers'], 2)
        self.assertEqual(cfg['threads'], 3)
        self.assertEqual(cfg['max_requests'], 800)
        self.assertEqual(cfg['timeout'], 60)

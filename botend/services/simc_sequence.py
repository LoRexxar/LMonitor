"""编排专用执行凭据。页面只读就绪回执，执行路径只由本机命令提供。"""
import hashlib
import json
import time
from pathlib import Path

from django.conf import settings

REVISION = '5ed15ac26a4bc46af5a8047d27c13142d4461f63'
OFFLINE = '按序列结束的专用引擎尚未就绪或已离线。编排已保留，请稍后重试或手动改为按时间结束。'


def receipt():
    return Path(settings.BASE_DIR) / 'var' / 'simc-sequence-v1.json'


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def ready():
    try:
        data = json.loads(receipt().read_text(encoding='utf-8'))
        if (data['revision'] == REVISION and 0 <= time.time() - data['at'] < 10
                and isinstance(data['sha256'], str) and len(data['sha256']) == 64):
            return data
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return {}


def require_engine(backend, expected=None):
    data = ready()
    sha = data.get('sha256')
    if (not sha or data.get('backend') != backend.pk or not backend.is_active
            or backend.current_version != REVISION or backend.identifier != 'production'
            or (expected is not None and sha != expected)):
        raise ValueError(OFFLINE)
    return sha

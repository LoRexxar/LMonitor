"""在目标节点离线预检可信管理机导出的输入。脚本只依赖 Python 标准库。"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess


def request(body, version):
    data = dict(input=body, version=version)
    key = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return key, data


def export(directory, body, version):
    key, data = request(body, version)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f'{key}.request.json').write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    return key


def digest(binary):
    with binary.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def execute(directory, binary, body, version):
    key, _ = request(body, version)
    binary = binary.resolve()
    before = binary.stat().st_mtime_ns
    measured = digest(binary)
    if measured != version['sha256']:
        raise RuntimeError('原生验证文件摘要不匹配')
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f'{key}.simc'
    path.write_bytes(body.encode())
    try:
        run = subprocess.run([str(binary), f'input={path.resolve()}'], capture_output=True, timeout=60,
                             stdin=subprocess.DEVNULL, cwd=directory)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('原生验证超时，未冻结当前坐标') from exc
    if before != binary.stat().st_mtime_ns or digest(binary) != measured or path.read_bytes() != body.encode():
        raise RuntimeError('原生验证期间文件发生变化')
    return dict(request=key, sha256=measured, returncode=run.returncode,
                stdout=run.stdout.decode('utf-8', errors='replace'))


def read_receipt(directory, body, version):
    key, _ = request(body, version)
    try:
        data = json.loads((directory / f'{key}.result.json').read_text(encoding='utf-8'))
    except ValueError as exc:
        raise RuntimeError('预检回执格式无效') from exc
    if (not isinstance(data, dict) or data.get('request') != key or data.get('sha256') != version['sha256']
            or type(data.get('returncode')) is not int or not isinstance(data.get('stdout'), str)):
        raise RuntimeError('预检回执不匹配，请重新导出')
    return data


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, help='仅限可信来源且已审核的输入目录')
    parser.add_argument('binary', type=Path, help='执行节点的模拟器')
    opts = parser.parse_args()
    paths = sorted(opts.directory.glob('*.request.json'))
    if not paths:
        parser.error('没有待验证的输入')
    for path in paths:
        item = json.loads(path.read_text(encoding='utf-8'))
        body, version = item['input'], item['version']
        key, _ = request(body, version)
        if path.name != f'{key}.request.json':
            parser.error('输入摘要不匹配')
        result = execute(opts.directory, opts.binary, body, version)
        (opts.directory / f'{key}.result.json').write_text(json.dumps(result), encoding='utf-8')
        print(key, result['returncode'])

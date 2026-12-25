"""验收报告只记录检查结果，不保存 HTTP 正文与请求头。"""
import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from .core import Status, safe_url


def report(base_url, start, end, duration, suites):
    counts = Counter(r.status.value for s in suites for r in s.results)
    return dict(base_url=safe_url(base_url), started_at=start, finished_at=end,
                duration_ms=duration, summary={s.value: counts[s.value] for s in Status},
                suites=[asdict(s) for s in suites])


def exit_code(data, strict=False):
    counts = data['summary']
    return int(bool(counts['FAIL'] or (strict and counts['WARN'])))


def markdown(data):
    lines = ['# 全站联动验收', '', data['base_url'] + ' · ' + data['started_at'],
             ' · '.join(f'{k} {v}' for k, v in data['summary'].items()) + f" · {data['duration_ms']} ms",
             '', '|套件|检查|耗时 ms|', '|---|---:|---:|']
    issues = []
    for s in data['suites']:
        lines.append(f"|{s['title']}|{len(s['results'])}|{s['duration_ms']}|")
        for r in s['results']:
            if r['status'] != Status.PASS:
                issues.append(f"- {Status(r['status']).value} · {s['title']} · {r['layer']} {r['check_id']} · {r['message']}")
    return '\n'.join(lines + ['', '## 异常与跳过', '', *(issues or ['无'])]) + '\n'


def output(data, json_out=None, md_out=None):
    text = markdown(data)
    print(text)
    for path, content in [(json_out, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)),
                          (md_out, text)]:
        if path:
            Path(path).write_text(content, encoding='utf-8')

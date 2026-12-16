"""用同分支旧构建的热修终态核对两个客户端基表。"""
from collections import defaultdict
import json
import logging
from math import isclose

from botend.models import WowHotfixReport
from botend.services.wago_skill_diff_presenter import number


logger = logging.getLogger(__name__)


def same(a, b):
    x, y = number(a), number(b)
    if x is not None and y is not None:
        return isclose(x, y, rel_tol=1e-6, abs_tol=1e-9)
    return str(a).replace('\r\n', '\n') == str(b).replace('\r\n', '\n')


def terminal_rows(branch, build, tables):
    timeline = defaultdict(dict)
    reports = WowHotfixReport.objects.filter(
        branch=branch, locale='enUS', collection_complete=True,
    ).exclude(source_facts_json='').filter(build_str=build)
    for region, payload in reports.values_list('region_id', 'source_facts_json').iterator(chunk_size=4):
        for fact in json.loads(payload):
            src = fact['source']
            table = src['table_name'].lower()
            if (table not in tables or str(src.get('build')) != build.split('.')[-1]
                    or fact.get('source_build', build) != build or src.get('locale', 'enUS') != 'enUS'
                    or int(src.get('region_id', region)) != region):
                continue
            key = table, int(src['record_id'])
            order = int(src['push_id']), int(src.get('id') or 0)
            timeline[key][order] = fact
    latest = {}
    for key, events in timeline.items():
        # 后续推送常重复整行；只有字段实际变化时才更新它的来源。
        previous, pushes = {}, {}
        for (push, _), fact in sorted(events.items()):
            after = fact.get('after')
            if not fact.get('after_verified') or not after or int(fact['source']['status']) != 1:
                previous, pushes = {}, {}
                continue
            pushes = {k: pushes[k] if k in previous and same(previous[k], v) else push
                      for k, v in after.items()}
            previous = after
        if previous:
            latest[key] = dict(fact, field_pushes=pushes)
    return latest


def annotate(changes, history, *, lookup, allowed, builds, locale):
    pending = defaultdict(dict)
    raw = {}
    for sid, entry in changes.items():
        for table, rows in entry['diffs'].items():
            for row in rows:
                raw[table, int(row['id'])] = sid, row
    for (table, rid), fact in history.items():
        src, after = fact['source'], fact['after']
        sid = int(after.get('SpellID') or (rid if table in ('spell', 'spellname') else 0))
        if not sid or int(after.get('ID', rid)) != rid or not allowed(sid):
            continue
        owner, row = raw.get((table, rid), (sid, {}))
        if owner != sid or row.get('action') == 'removed':
            continue
        fields = {f['field']: f for f in row.get('fields', ())}
        pushes = fact['field_pushes']
        for key, value in after.items():
            if value is None or key in ('ID', 'SpellID', 'DifficultyID', 'EffectIndex') or (
                    key.endswith('_lang') and locale != 'enUS'):
                continue
            if key in fields and fields[key]['after'] != '' and same(fields[key]['after'], value):
                fields[key]['merged_push'] = pushes[key]
        if row.get('action') != 'added':
            pending[src['table_name']][rid] = sid, after, fields, pushes

    for name, records in pending.items():
        old, new = (lookup(name, build, list(records)) for build in builds)
        missing = records.keys() - (old.keys() & new.keys())
        if missing:
            logger.warning('缺少双构建基表，跳过热修撤回核对 %s %s %s', name, builds, sorted(missing))
        for rid, (sid, after, fields, pushes) in records.items():
            a, b = old.get(rid), new.get(rid)
            if not a or not b or any(
                key in after and not (same(a.get(key), after[key]) and same(b.get(key), after[key]))
                for key in ('ID', 'SpellID', 'EffectIndex', 'DifficultyID')
            ):
                continue
            reverted = []
            for key, value in after.items():
                if (key in fields or key not in a or key not in b or value in (None, '')
                        or a[key] in (None, '') or b[key] in (None, '')
                        or key.endswith('_lang') and locale != 'enUS'):
                    continue
                if same(a[key], b[key]) and not same(value, b[key]):
                    reverted.append(dict(field=key, before=value, after=b[key], reverted_push=pushes[key]))
            if reverted:
                entry = changes.setdefault(sid, {'tables': set(), 'diffs': {}})
                table = name.lower()
                entry['tables'].add(table)
                entry['diffs'].setdefault(table, []).append(dict(
                    id=rid, action='reverted', fields=reverted,
                    meta={k: b[k] for k in ('Effect', 'EffectIndex', 'EffectAura') if k in b}))

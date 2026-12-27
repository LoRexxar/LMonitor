"""按完整天赋串汇总公开日志，区分逐场补证与缺少构建信息的统计。"""
from collections import defaultdict
from pathlib import Path
import re

from django.conf import settings

from botend.models import SpecDungeonRanking, SpecRaidRanking
from botend.services.simc_hero_talents import _simc_spec_identity
from botend.services.simc_ptr_reference_refresh import ranked_logs, ranking_batch


def _details(payload, targets, difficulty):
    if targets == 5:
        return payload.get('dungeons', [])
    return [boss for item in payload.get('difficulties', []) if item['difficulty'] == difficulty
            for zone in item['zone_groups'] for boss in zone['bosses']]


def published_details(spec, targets, difficulty):
    """按前台的轻索引逐项读取已发布纯日志详情，不查询当前角色。"""
    from botend.services.spec_stats_service import SpecStatsService
    from botend.services.spec_stats_snapshot import read_log_projection
    season = SpecStatsService.get_active_season()
    if not season:
        return
    cls, name = _simc_spec_identity(spec)
    directory = Path(settings.MEDIA_ROOT or 'media') / 'aggregated' / str(season.pk) / cls / name
    path = directory / ('raid.json' if targets == 1 else 'dungeon.json')
    index = read_log_projection(path) or {}
    field = 'boss_id' if targets == 1 else 'dungeon_id'
    for entry in _details(index, targets, difficulty):
        ident = entry[field]
        key = f'raid-{difficulty}-{ident}' if targets == 1 else f'dungeon-{ident}'
        payload = read_log_projection(path, key) or {}
        if payload.get('generated_at') != index.get('generated_at'):
            raise ValueError('公开日志统计批次已变化，请重试')
        for detail in _details(payload, targets, difficulty):
            if detail[field] == ident:
                yield key, payload.get('generated_at'), detail


def statistics(spec, targets, evidence):
    difficulty = evidence.get('difficulty', 5)
    pure = evidence.get('pure_bosses', {})
    records = defaultdict(list)
    for key, generated, detail in published_details(spec, targets, difficulty):
        name = detail.get('boss_name' if targets == 1 else 'dungeon_name') or key
        basis = pure.get(str(detail.get('boss_id'))) if targets == 1 else None
        for group in (detail.get('talent_build_popularity') or {}).get('hero_groups', []):
            families = [group.get('template_family') or {}, *group.get('other_families', [])]
            builds = group.get('builds') or [b for family in families for b in family.get('builds', [])]
            def performance(build):
                return max(((p.get('score') or 0 if targets == 5 else 0, p.get('dps') or 0)
                            for p in build.get('top_players', [])), default=(0, 0))
            for rank, build in enumerate(sorted(builds, key=performance, reverse=True), 1):
                code = build.get('code')
                if not code or not build.get('count'):
                    continue
                records[code].append(dict(key=key, generated=generated, name=name, basis=basis,
                                          count=build['count'], rank=rank if any(performance(build)) else None))
    def priority(code):
        rows = records[code]
        return (not any(r['basis'] for r in rows), -len(rows), -sum(r['count'] for r in rows),
                min(r['rank'] or 10000 for r in rows))
    for code in sorted(records, key=priority):
        rows = records[code]
        best = min(rows, key=lambda r: (not r['basis'], r['rank'] or 10000, -r['count']))
        scope = f"难度 {difficulty} · " if targets == 1 else ''
        unknown = '击杀与单体未逐场核实' if targets == 1 else '限时未逐场核实'
        yield code, dict(label=f"站内统计 · {best['name']} · {scope}{len(rows)} 个场地合计 {sum(r['count'] for r in rows)} 份样本"
                         f" · 构建未知，{unknown}", statistical=True, details=rows)


def observations(config, targets, evidence, version, warnings):
    spec = config.spec_key
    branch = 'ptr' if config.use_ptr else 'live'
    cls, name = _simc_spec_identity(spec)
    if config.use_ptr and targets in (5, 8):
        try:
            batch = ranking_batch([spec])
            if batch[2].resolved_version.current_build != version['build']:
                raise ValueError('PTR 观测构建不匹配')
            for row in ranked_logs(spec, batch):
                if not row.get('reason'):
                    yield (row['code'], row['report'], row['fight'], row['level'],
                           f"PTR 限时 +{row['level']} · 全榜第 {row['rank']}")
        except ValueError as exc:
            warnings.append(str(exc))
    if not evidence:
        return
    if not config.use_ptr and not evidence.get('fights'):
        if evidence.get('branch', 'live') != 'live' or evidence.get('spec', spec) != spec:
            raise ValueError('首领选择参数与分支或专精不匹配')
        return
    if (evidence.get('branch'), evidence.get('build'), evidence.get('spec')) != (branch, version['build'], spec):
        raise ValueError('补证分支、构建或专精不匹配')
    # 旧统计没有逐场构建或可见性字段，只取经逐场核对的公开报告。
    difficulty = evidence.get('difficulty', 5)
    approved = defaultdict(list)
    for item in evidence.get('fights', []):
        if (item.get('public') is not True or not item.get('report') or not item.get('fight')
                or item.get('targets') != targets):
            continue
        if targets == 1:
            if (item.get('kill') is not True or item.get('difficulty') != difficulty
                    or not (0.95 <= item.get('primary_share', 0) <= 1 or
                            str(item.get('boss')) in evidence.get('pure_bosses', {}) and
                            evidence['pure_bosses'][str(item['boss'])])):
                continue
        elif item.get('timed') is not True:
            continue
        key = item['report'], item['fight']
        approved[key].append(item)
        if config.use_ptr and targets == 1 and item.get('code') and item.get('boss'):
            yield item['code'], *key, 0, f"PTR 首领 {item['boss']} · 难度 {difficulty}"
    if config.use_ptr or not approved:
        return
    model = SpecRaidRanking if targets == 1 else SpecDungeonRanking
    rows = model.objects.filter(class_name=cls, spec_name=name, season_id=evidence['season'],
                                report_code__in={key[0] for key in approved}, metric='dps')
    if targets == 1:
        rows = rows.filter(difficulty=difficulty, kill_time__gt=0)
    else:
        rows = rows.filter(keystone_level__gt=0)
    from botend.services.log_talent_analysis import prepare_log_talents
    from botend.services.wcl_combatant_snapshot import enrich_dungeon_records
    rows = list(rows.order_by('-dps', 'pk'))
    missing = [row for row in rows if not row.talent_build_code]
    if missing:
        raw = [dict(report_code=row.report_code, fight_id=row.fight_id, character_name=row.character_name,
                    realm=row.realm, region=row.region, talents_json=row.talents_json) for row in missing]
        facts = enrich_dungeon_records(raw, cls, name)
        for record, fact in zip(raw, facts, strict=True):
            if not fact.get('talents_json'):
                fact['talents_json'] = record['talents_json']
        for row, parsed in zip(missing, prepare_log_talents(facts, cls, name), strict=True):
            if parsed.get('_log_talent_status') == 'ok':
                row.talent_build_code = parsed.get('talent_build_code')
    for row in rows:
        entries = approved.get((row.report_code, row.fight_id))
        if not entries or not row.talent_build_code:
            continue
        if targets == 1:
            pure = evidence.get('pure_bosses', {}).get(str(row.boss_id))
            if not any(item.get('boss') == row.boss_id and (pure or (
                    item.get('character'), item.get('realm'), item.get('region')) == (
                    row.character_name, row.realm, row.region)) for item in entries):
                continue
            label, level = f'{row.boss_name} · 难度 {difficulty}', 0
        else:
            level = row.keystone_level
            label = f'{row.dungeon_name} · 限时 +{level}'
        yield row.talent_build_code, row.report_code, row.fight_id, level, label


def sources(config, targets, evidence, version, warnings):
    by_code = defaultdict(dict)
    for rank, (code, report, fight, level, label) in enumerate(
            observations(config, targets, evidence, version, warnings), 1):
        if re.fullmatch(r'[A-Za-z0-9+/]{26,2000}', code):
            by_code[code].setdefault((report, fight), (level, label, rank))
    if not by_code:
        warnings.append('无同版公开单体击杀' if targets == 1 else '无同版限时记录')
    def priority(code):
        records = by_code[code]
        return -max(r[0] for r in records.values()), -len(records), min(r[2] for r in records.values())
    for code in sorted(by_code, key=priority):
        records = by_code[code]
        key = max(records, key=lambda k: (records[k][0], -records[k][2]))
        yield code, dict(label=f'{records[key][1]} · {len(records)} 场', report=key[0], fight=key[1])
    if not config.use_ptr:
        for code, source in statistics(config.spec_key, targets, evidence or {}):
            if code not in by_code:
                yield code, source

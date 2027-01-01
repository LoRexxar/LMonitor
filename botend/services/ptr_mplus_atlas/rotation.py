"""PTR 赛季和限时。WCL 场次、挑战模式、地图三种编号不能互相推算。"""
import re
from collections import defaultdict

from django.db import transaction

from botend.models import PtrMplusConfig
from botend.services.ptr_mplus_selection import DEFAULT_PTR_DUNGEON_TIMERS, dungeon_par_time_ms
from .observations import ZONE


@transaction.atomic
def sync_timers(build, maps, previous):
    config, _ = PtrMplusConfig.objects.select_for_update().get_or_create(pk=1)
    switched = config.zone_id != build.zone_id
    if switched and (not previous or config.zone_id != previous.zone_id or not build.sources.get('rotation')):
        raise ValueError('采集赛季已变化，取消切换')
    old = config.dungeon_timers_json or (DEFAULT_PTR_DUNGEON_TIMERS if config.zone_id == ZONE else {})
    names = {r['encounter']: r['name_en'] for r in build.sources.get('rotation', {}).get('maps', [])}
    timers = {} if switched else dict(old)
    for data in maps:
        key = str(data['encounter'])
        current = old.get(key)
        default = DEFAULT_PTR_DUNGEON_TIMERS.get(key, {}) if config.zone_id == ZONE else {}
        row = dict(current) if isinstance(current, dict) else {}
        if switched and row.get('map_id') != data['id']:
            row, current = {}, None
        baseline = row.get('source_ms', default.get('par_time_ms'))
        value = dungeon_par_time_ms(key, old) if current else None
        manual = bool(value and (row.get('manual') or value != baseline))
        ms = data['timer'] * 1000
        timers[key] = dict(row, encounter_id=data['encounter'], map_id=data['id'],
                           challenge_mode_id=data['challenge'], name_zh=data['name'],
                           name_en=names.get(data['encounter'], row.get('name_en', '')),
                           source_ms=ms, manual=manual, par_time_ms=value if manual else ms)
    if not timers:
        raise ValueError('缺少当前赛季限时')
    if not switched and timers == config.dungeon_timers_json:
        return False
    fields = ['dungeon_timers_json', 'updated_at']
    if switched:
        config.zone_id = build.zone_id
        config.season_name = build.sources['rotation']['name'][:120]
        config.last_report_watermark_ms = None
        config.last_synced_at = None
        config.last_sync_summary = {}
        fields.extend(['zone_id', 'season_name', 'last_report_watermark_ms', 'last_synced_at', 'last_sync_summary'])
    config.dungeon_timers_json = timers
    config.save(update_fields=fields)
    return True


PTR_NAME = re.compile(r'Mythic\+ Season (\d+) \(PTR\)', re.I)


def match_season(zone, tracked, challenge, display):
    """只承认有 PTR 标识、赛季序号和完整副本名交叉证据的唯一组合。"""
    match = PTR_NAME.fullmatch(zone.get('name', ''))
    if not match or not zone.get('id'):
        return
    by_name = defaultdict(set)
    for row in zone.get('encounters') or []:
        if row.get('id') and row.get('name'):
            by_name[row['name']].add(int(row['id']))
    groups = defaultdict(list)
    for row in tracked:
        groups[int(row['DisplaySeasonID'])].append(int(row['MapChallengeModeID']))
    challenges = {int(r['ID']): r for r in challenge}
    results = []
    for season in display:
        key = int(season['ID'])
        if int(season['Field_9_2_0_41827_001']) != int(match[1]) or not groups[key]:
            continue
        maps = []
        for cid in groups[key]:
            row = challenges.get(cid)
            if not row or len(by_name[row['Name_lang']]) != 1 or int(row['CriteriaCount_0']) <= 0:
                break
            maps.append(dict(encounter=next(iter(by_name[row['Name_lang']])), challenge=cid,
                             map=int(row['MapID']), name_en=row['Name_lang']))
        if len(maps) == len(groups[key]) == len({m['map'] for m in maps}) == len({m['encounter'] for m in maps}):
            results.append(dict(zone=int(zone['id']), name=zone['name'], display=key,
                                expansion=int(season['ExpansionID']), season=int(match[1]), maps=maps))
    if len(results) == 1:
        return results[0]


def discover_rotation(client, version, current):
    from botend.services.ptr_mplus_selection import get_ptr_mplus_config
    from .player_sources import read_table

    configured = get_ptr_mplus_config(persist=False).zone_id
    response = client._wcl_graphql(
        'query AtlasZone($id:Int!) { worldData { zone(id:$id) { id name encounters { id name } } zones { id name } } }',
        {'id': configured}) or {}
    world = response.get('worldData') or {}
    active = world.get('zone') or {}
    if active.get('id') != configured or not PTR_NAME.fullmatch(active.get('name', '')):
        raise ValueError('未确认当前 WCL PTR 区')
    previous = current.sources.get('rotation') if current else None
    candidates = {r['id'] for r in (world.get('zones') or [])
                  if r['id'] != configured and PTR_NAME.fullmatch(r.get('name', ''))}
    if previous and current.pk == version and not candidates:
        pairs = {(e['id'], e['name']) for e in active.get('encounters') or []}
        if (active['name'] == previous['name'] and
                all((m['encounter'], m['name_en']) in pairs for m in previous['maps'])):
            return previous
    tracked = read_table(version, 'MythicPlusSeasonTrackedMap', False, locale='enUS')
    challenge = read_table(version, 'MapChallengeMode', False, locale='enUS')
    display = read_table(version, 'DisplaySeason', False, locale='enUS')
    actual = match_season(active, tracked, challenge, display)
    anchor = previous or actual
    if not anchor:
        raise ValueError('无法确定原 PTR 赛季')
    newer = []
    for zid in sorted(candidates):
        data = client._wcl_graphql('query AtlasNext($id:Int!) { worldData { zone(id:$id) { id name encounters { id name } } } }',
                                   {'id': zid}) or {}
        zone = (data.get('worldData') or {}).get('zone') or {}
        if zone.get('id') != zid:
            raise ValueError('待复查候选 PTR 区')
        result = match_season(zone, tracked, challenge, display)
        if result and (result['expansion'], result['season']) > (anchor['expansion'], anchor['season']):
            newer.append(result)
    if len(newer) > 1:
        raise ValueError('多个新 PTR 赛季均匹配，保留现役')
    if newer:
        return newer[0]
    if not actual:
        raise ValueError('当前 PTR 轮换与同版资料不匹配')
    if previous:
        def identity(plan):
            return plan['display'], {(m['map'], m['challenge'], m['encounter']) for m in plan['maps']}
        if identity(previous) != identity(actual):
            raise ValueError('同区场次映射已变化，需核对历史归属')
    return actual


@transaction.atomic
def adopt_current(current, rotation):
    from .storage import current_build
    locked = type(current).objects.select_for_update().get(pk=current.pk)
    if current_build().pk != locked.pk or locked.zone_id != rotation['zone']:
        raise ValueError('当前 PTR 区已变化')
    maps = list(locked.dungeons.values_list('client_data', flat=True))
    if {(m['encounter'], m['id'], m['challenge']) for m in maps} != {
            (r['encounter'], r['map'], r['challenge']) for r in rotation['maps']}:
        raise ValueError('现役场次和挑战模式不符')
    locked.sources.update(rotation=rotation, timer_sync=True)
    sync_timers(locked, maps, current)
    locked.save(update_fields=['sources'])

"""将 WCL 场次变为可增量合并的敌方技能与交战点证据。"""

import re
from collections import Counter, defaultdict
from datetime import datetime, timezone

from .waves import WaveReview
from .inference import Patterns
from .targeting import TargetLog

ZONE = 64
MAPS = {
    60725: 725, 161195: 1195, 161841: 1841, 112284: 2284,
    162451: 2451, 162811: 2811, 162874: 2874, 63062: 3062,
}
IRON_DOCKS_BOSSES = {1749, 1748, 1750, 1754}
# 对照该副本的冒险手册和公开场次。WCL 的 Boss 子类型也会标在部分机制单位上。
BOSS_NPCS = {
    3062: {267110, 267111, 267112},
    725: {43438, 43214, 42188, 42333},
    1195: {81305, 81297, 80808, 80816, 80805, 79852, 83612, 83613, 83616},
    1841: {131318, 131817, 131383, 133007},
    2284: {162103, 162100, 162102, 162099, 162133, 166085},
    2451: {184018, 184124, 184422, 184125, 191220},
    2811: {231861, 231863, 231864, 239636, 231865},
    2874: {247570, 247572, 248595, 248605},
}
ACTIVITIES = {'cast', 'begincast', 'damage', 'applydebuff', 'refreshdebuff', 'applybuff', 'heal', 'summon'}
AURA_ADD = {'applybuff', 'applydebuff', 'refreshbuff', 'refreshdebuff'}
AURA_REMOVE = {'removebuff', 'removedebuff'}
REPORT_CODE = re.compile(r'[A-Za-z0-9]{16}')
WCL_FILTER = (
    "(source.disposition = 'enemy' AND "
    "type IN ('cast','begincast','damage','applydebuff','applybuff','heal','summon',"
    "'refreshbuff','refreshdebuff','removebuff','removedebuff')) OR type IN ('interrupt','dispel') OR (type = 'death' AND target.disposition = 'enemy') OR ability.id = 23920"
)


def roster(pairs):
    members = sorted({name.strip().casefold() + '@' + realm.strip().casefold()
                      for name, realm in pairs if name and realm and name.strip() and realm.strip()
                      and name.strip().casefold() != 'anonymous'})
    return members if len(members) == 5 else []


def fight_evidence(report, zone=ZONE, maps=MAPS):
    fight = report['fight']
    map_id = maps.get(fight['encounterID'])
    start, end = fight['startTime'], fight['endTime']
    if (report.get('zone', ZONE) != zone or map_id is None
            or not REPORT_CODE.fullmatch(report['code']) or fight['id'] <= 0
            or fight['keystoneLevel'] <= 0 or not 0 <= start < end):
        raise ValueError('报告、区域或场次标识无效')
    kills = sorted((pull['encounterID'], round(pull['endTime'] - start))
                   for pull in (fight.get('dungeonPulls') or []) if pull['kill'] is True and pull['encounterID'] > 0)
    if map_id == 1195:
        # 完成口径包含超时战斗。榜单的严格限时判定由原管线独立维护。
        if not IRON_DOCKS_BOSSES.issubset(encounter for encounter, _ in kills):
            return None
        completion = 'iron_docks_four'
    elif fight['kill'] is True:
        completion = 'wcl_complete'
    else:
        return None
    absolute = round(report['time'] + start)
    friendly = set(fight.get('friendlyPlayers') or ())
    actors = report.get('players') or report.get('actors') or []
    players = roster((p.get('name'), p.get('server')) for p in actors if p['id'] in friendly)
    return dict(map_id=map_id, players=players, code=report['code'], fight=fight['id'], level=fight['keystoneLevel'],
                started_at=datetime.fromtimestamp(absolute / 1000, timezone.utc).isoformat(),
                start_ms=absolute, duration_ms=round(end - start), kills=kills, completion=completion,
                # 公开报告没有可信的客户端构建号。即便日期落在构建发布后也保留未知。
                log_build=None)


def duplicate_run(left, right):
    if (left['level'] != right['level'] or abs(left['start_ms'] - right['start_ms']) >= 20_000
            or abs(left['duration_ms'] - right['duration_ms']) > 2_000):
        return False
    kills = left['kills']
    return len(kills) >= 3 and len(kills) == len(right['kills']) and all(
        a[0] == b[0] and abs(a[1] - b[1]) <= 2_000 for a, b in zip(kills, right['kills'])
    )


def point(event, bounds):
    ui = event.get('mapID')
    if event.get('resourceActor') != 1 or str(ui) not in bounds or 'x' not in event or 'y' not in event:
        return None
    # 与战斗回放的 WCL 事件来源坐标同轴，将数值转换为本楼层的归一化坐标。
    x0, y0, x1, y1 = bounds[str(ui)]
    u, v = (y1 + event['x'] / 100) / (y1 - y0), (x1 - event['y'] / 100) / (x1 - x0)
    if 0 < u < 1 and 0 < v < 1:
        return [ui, round(u, 5), round(v, 5)]


def collect_observations(report, client_data, player_roles=None):
    targeting = TargetLog(report, player_roles)
    fight = report['fight']
    map_id = client_data['id'] if 'id' in client_data else MAPS[fight['encounterID']]
    actors = {a['id']: a for a in report['actors']
              if a['type'] == 'NPC' and a['gameID'] > 0 and not a.get('petOwner')}
    boss_names = {p.get('name', '').casefold() for p in (fight.get('dungeonPulls') or [])
                  if p['encounterID'] > 0 and p['kill'] is True}
    abilities = {a['gameID']: a['name'] for a in report.get('abilities', []) if a.get('name')}
    units = {}
    located = set()
    summoned = set()
    friendly_summons = set()
    complete_aura_lifecycle = report.get('aura_lifecycle', False)
    active_auras = defaultdict(set)
    events = [e for e in report['events'] if fight['startTime'] <= e['timestamp'] <= fight['endTime']]
    blocked = Counter()
    review = WaveReview(fight)
    friendly_players = set(fight.get("friendlyPlayers") or ())

    patterns = Patterns(report, review, targeting.roles) if report.get("full_events") else None
    aura_sources = defaultdict(set)

    def unit_for(aid):
        actor = actors[aid]
        npc = actor['gameID']
        record = units.setdefault(npc, dict(id=npc, original=actor['name'], roles=set(), points=[], spells={}))
        role = actor['subType']
        if npc in BOSS_NPCS.get(map_id, ()) or (role == 'Boss' and actor['name'].casefold() in boss_names):
            record['roles'].add('boss')
        else:
            record['roles'].add('enemy' if role == 'NPC' else 'unknown')
        return record

    def count(record, sid, kind, second):
        if not sid or sid <= 1:
            return
        spell = record['spells'].setdefault(str(sid), dict(types=Counter(), first={}, original=abilities.get(sid, '')))
        spell['types'][kind] += 1
        spell['first'].setdefault(kind, second)

    # 先确认召唤关系，后过滤出于玩家控制而被敌方分类捕获的单位。
    for event in events:
        if event['type'] != 'summon' or event.get('targetID') not in actors:
            continue
        source, target = event.get('sourceID'), event['targetID']
        instance = (target, event.get('targetInstance', 1))
        if source in actors:
            summoned.add(instance)
        elif event.get('sourceIsFriendly') is True:
            friendly_summons.add(instance)

    def is_enemy(event, instance, side):
        return (instance[0] in actors and instance not in friendly_summons
                and event.get(side + 'IsFriendly') is not True)

    def target_kind(target):
        if target is None or target < 0:
            return '无指定对象'
        if target in actors:
            return 'NPC'
        return '玩家' if target in friendly_players else '友方或归属未知'

    for event in events:
        kind = event['type']
        source = (event.get('sourceID'), event.get('sourceInstance', 1))
        target = (event.get('targetID'), event.get('targetInstance', 1))
        if kind == 'interrupt' and is_enemy(event, target, 'target') and not is_enemy(event, source, 'source'):
            review.anchor(event, target, kind)
        elif is_enemy(event, source, 'source'):
            review.anchor(event, source, kind)
            if kind == 'summon' and target in summoned:
                review.anchor(event, target, kind)

    removed = []
    previous_timestamp = None
    for e in events:
        if previous_timestamp != e['timestamp']:
            for expired in removed:
                active_auras.pop(expired, None)
                aura_sources.pop(expired, None)
            removed.clear()
            previous_timestamp = e['timestamp']
        kind = e['type']
        source, target = e.get('sourceID'), e.get('targetID')
        src = (source, e.get('sourceInstance', 1))
        dest = (target, e.get('targetInstance', 1))
        sid, extra = e.get('abilityGameID'), e.get('extraAbilityGameID')
        second = int((e['timestamp'] - fight['startTime']) / 1000)
        enemy = is_enemy(e, src, 'source')
        enemy_target = is_enemy(e, dest, 'target')
        if patterns:
            patterns.observe(e, src, dest, actors[source]['gameID'] if enemy else None,
                             actors[target]['gameID'] if enemy_target else None)
        aura_key = dest, sid
        if kind in AURA_ADD:
            if kind in {'applydebuff', 'refreshdebuff'} and sid == 317898 and source == target:
                blocked['blinding_sleet_self'] += 1
                continue
            if complete_aura_lifecycle and source is not None:
                active_auras[aura_key].add(src)
            if patterns:
                # 旧回放的实例缺省值不能作为配对凭据，另存原始来源直到移除。
                raw_instance = e.get('sourceInstance') or None
                if not raw_instance and kind.startswith('refresh') and not aura_sources[aura_key]:
                    # 单独刷新不足以确认原施加者。
                    aura_sources[aura_key].add((None, None, None))
                aura_sources[aura_key].add((patterns.window(e['timestamp']), source if enemy else None, raw_instance))
        elif kind in AURA_REMOVE:
            # 驱散和移除可以出现在同一毫秒。
            removed.append(aura_key)
            continue
        if kind == 'interrupt':
            if enemy_target and not enemy:
                record = unit_for(target)
                count(record, extra, kind, second)
                review.record(e, dest, record['id'], extra, kind, None, '被打断者')
            continue
        if kind == 'dispel':
            if enemy:
                record = unit_for(source)
                count(record, sid, 'dispel_cast', second)
                review.record(e, src, record['id'], sid, 'dispel_cast', None, target_kind(target))
            prior = active_auras.pop((dest, extra), set())
            sources = aura_sources.pop((dest, extra), set())
            if complete_aura_lifecycle and not enemy and len(prior) == 1:
                caster, instance = next(iter(prior))
                if caster in actors and (caster, instance) not in friendly_summons:
                    record = unit_for(caster)
                    if patterns and extra and len(sources) == 1:
                        patterns.dispel(e, record['id'], next(iter(sources)), enemy_target)
                    count(record, extra, 'dispel', second)
                    review.record(e, (caster, instance), record['id'], extra, 'dispel', None, target_kind(target))
            continue
        if not enemy or kind not in ACTIVITIES:
            continue
        unit = unit_for(source)
        if src in summoned:
            unit['roles'].add('summon')
        coords = point(e, client_data['bounds'])
        if src not in located and coords:
            located.add(src)
            unit['points'].append([*coords, second])
        count(unit, sid, kind, second)
        wave = review.record(e, src, unit['id'], sid, kind, coords, target_kind(target))
        targeting.record(unit['id'], wave, e)
        if kind == 'damage' and e.get('isAoE'):
            count(unit, sid, 'aoe', second)
            review.record(e, src, unit['id'], sid, 'aoe', None, target_kind(target))
    for unit in units.values():
        unit['roles'] = sorted(unit['roles'])
    replay = review.output()
    replay['start_ms'] = fight['startTime']
    # 23920 仅保留伤害事件，不按相邻施法时间分配给某个技能。
    replay['reflect_hits'] = [
        dict(npc=actors[e['targetID']]['gameID'], time=e['timestamp'])
        for e in events if e['type'] == 'damage' and e.get('abilityGameID') == 23920
        and e.get('sourceID') in friendly_players and e.get('targetID') in actors
    ]
    result = dict(units=list(units.values()), excluded=dict(blocked), review=replay)
    if patterns:
        result['patterns'] = patterns.output()
    if targeting.roles:
        result['targeting'] = targeting.output()
    return result

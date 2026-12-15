"""WCL 玩家对敌控场的聚焦补证，独立于怪物技能计数。"""

from collections import defaultdict

from .observations import ZONE
from .wcl import SampleUnavailable, report_query

# 同构建光环记录已按真实控制类型核对。夹带伤害的法术仍可提供落地光环证据，
# 但不使用其免疫伤害行推断控场免疫。位移技能仅收录对具体目标的施放。
AURAS = {
    132168: 'stun', 179057: 'stun', 221562: 'stun', 5211: 'stun', 117526: 'stun',
    118905: 'stun', 119381: 'stun', 30283: 'stun', 408: 'stun', 1833: 'stun', 853: 'stun', 89766: 'stun',
    5246: 'fear', 8122: 'fear', 3355: 'incapacitate', 115078: 'incapacitate',
    217832: 'incapacitate', 207167: 'disorient', 118: 'polymorph',
}
MIXED = {179057, 202244, 853, 89766}
DISPLACEMENTS = {49576: 'pull', 132469: 'knockback', 51490: 'knockback'}
CONTROL_EXPR = (
    "source.disposition = 'friendly' AND target.disposition = 'enemy' AND "
    f"((ability.id IN ({','.join(map(str, sorted(AURAS)))}) AND (type = 'applydebuff' OR missType = 'immune')) "
    f"OR (ability.id IN ({','.join(map(str, sorted(DISPLACEMENTS)))}) AND type = 'cast'))"
)
CONTROL_QUERY = """
query PtrAtlasNPCControl($code:String!, $id:Int!, $expr:String!, $start:Float, $end:Float) {
 reportData { report(code:$code) {
   startTime zone { id }
   fights(fightIDs:[$id]) { id encounterID startTime endTime friendlyPlayers }
   masterData(translate:true) { actors { id name gameID type petOwner } }
   events(fightIDs:[$id], filterExpression:$expr, startTime:$start, endTime:$end, limit:3000) {
     data nextPageTimestamp
   }
 } }
}
"""


def classify_control(event):
    spell = event.get('abilityGameID')
    kind = event.get('type')
    if kind == 'applydebuff' and spell in AURAS:
        return AURAS[spell], 'applied'
    if spell in AURAS and spell not in MIXED and kind in {'damage', 'miss'} and (
        str(event.get('missType', '')).lower() == 'immune' or event.get('hitType') == 10
    ):
        # 该数值已用同一真实报告的 WCL missType = 'immune' 查询交叉核对。
        return AURAS[spell], 'immune'
    if kind == 'cast' and spell in DISPLACEMENTS:
        return DISPLACEMENTS[spell], 'attempted'
    return None


def fetch_control(client, sample):
    variables = dict(code=sample.report_code, id=sample.fight_id, expr=CONTROL_EXPR, start=None, end=None)
    report = report_query(client, CONTROL_QUERY, variables)
    fights = report.get('fights') or []
    if ((report.get('zone') or {}).get('id') != ZONE or len(fights) != 1 or fights[0]['id'] != sample.fight_id
            or fights[0]['encounterID'] != sample.dungeon.encounter_id):
        raise SampleUnavailable('补证区域、场次或副本与已入库样本不一致')
    fight = fights[0]
    start, end = fight['startTime'], fight['endTime']
    if abs(report['startTime'] + start - sample.started_at.timestamp() * 1000) > 2000:
        raise SampleUnavailable('补证时间与已入库样本不一致')
    actors = {row['id']: row for row in report['masterData']['actors']}
    friendly = set(fight['friendlyPlayers'])
    party = friendly | {row['id'] for row in actors.values() if row.get('petOwner') in friendly}
    cursor = start - 1
    counts = defaultdict(int)
    evidence = set()
    for page_no in range(1, 6):
        page = report['events']
        if not isinstance(page['data'], list):
            raise SampleUnavailable('补证事件页无效')
        for event in page['data']:
            if not (event.get('fight', sample.fight_id) == sample.fight_id and start <= event['timestamp'] <= end):
                continue
            source, target = event.get('sourceID'), event.get('targetID')
            actor = actors.get(target, {})
            result = classify_control(event)
            if (source not in party or target in party or actor.get('type') != 'NPC' or not actor.get('gameID')
                    or event.get('sourceIsFriendly') is False or event.get('targetIsFriendly') is True):
                counts['unattributed'] += 1
            elif result:
                evidence.add((actor['gameID'], actor['name'], target, event.get('targetInstance', 1),
                              event['abilityGameID'], event['timestamp'], *result))
            else:
                counts['unverified'] += 1
        further = page['nextPageTimestamp']
        if further is None:
            return dict(events=sorted(evidence), counts=dict(counts), pages=page_no, start_ms=start)
        if not cursor < further <= end or page_no == 5:
            raise SampleUnavailable('补证分页未能在五页内完整获取')
        cursor = further
        report = report_query(client, CONTROL_QUERY, dict(variables, start=cursor, end=end))
    raise AssertionError('分页控制错误')


def control_groups(observations, *, by_wave=False):
    """按怪物种类、报告实例和活动窗口归并。零号保存无法唯一归波的记录。"""
    review = observations.get('review', {})
    control = observations.get('npc_control')
    if control is None:
        return []
    waves = review.get('waves', [])
    groups = {}
    for npc, name, actor, instance, spell, timestamp, kind, result in control['events']:
        wave = 0
        offset = timestamp - review.get('start_ms', control['start_ms'])
        if by_wave:
            matches = [
                window['id'] for window in waves if window['start'] <= offset < window['end'] and any(
                    minion['id'] == npc and any(
                        member[0] == actor and member[1] == instance for member in minion.get('actors', ())
                    ) for minion in window['units']
                )
            ]
            if len(matches) == 1:
                wave = matches[0]
        entry = groups.setdefault((wave, npc, spell, kind, result), dict(
            npc=npc, name=name, spell=spell, kind=kind, result=result, wave=wave, count=0, first=timestamp,
            instance=[actor, instance],
        ))
        entry['count'] += 1
        if timestamp < entry['first']:
            entry['first'], entry['instance'] = timestamp, [actor, instance]
    return list(groups.values())

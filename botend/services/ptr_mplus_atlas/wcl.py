"""通过现有 WCL 客户端和共享预算读取指定公开报告。"""

from botend.services.ptr_mplus_collector import _request_state
from .observations import WCL_FILTER, ZONE

REPORT_QUERY = """
query PtrAtlasReport($code:String!, $id:Int!, $expr:String!) {
 reportData { report(code:$code) {
   startTime zone { id }
   fights(fightIDs:[$id]) {
     id encounterID keystoneLevel kill startTime endTime
     friendlyPlayers dungeonPulls { id encounterID name startTime endTime kill }
   }
   masterData(translate:true) {
     players: actors(type:"Player") { id name server subType }
     actors(type:"NPC") { id gameID name type subType petOwner }
     abilities { gameID name }
   }
   events(fightIDs:[$id], filterExpression:$expr, includeResources:true, limit:10000) {
     data nextPageTimestamp
   }
 } }
}
"""
PAGE_QUERY = """
query PtrAtlasEvents($code:String!, $id:Int!, $expr:String!, $start:Float!, $end:Float!) {
 reportData { report(code:$code) {
   events(fightIDs:[$id], filterExpression:$expr, includeResources:true, limit:10000,
          startTime:$start, endTime:$end) { data nextPageTimestamp }
 } }
}
"""
FIELDS = set(
    'timestamp type sourceID sourceInstance sourceIsFriendly targetID targetInstance targetIsFriendly '
    'abilityGameID extraAbilityGameID resourceActor mapID x y isAoE tick'.split()
)


class SampleUnavailable(ValueError):
    def __init__(self, reason, deferred=False):
        super().__init__(reason)
        self.deferred = deferred


def report_query(client, query, variables):
    data = client._wcl_graphql(query, variables, retries=2)
    if not data:
        raise SampleUnavailable(*_request_state(client))
    report = (data.get('reportData') or {}).get('report')
    if report is None:
        raise SampleUnavailable('公开报告不可读')
    return report


# 保留召唤归属、打断锚点和死亡窗口，省去无关光环、治疗及驱散事件。
TARGET_FILTER = (
    "(source.disposition = 'enemy' AND type IN ('cast','begincast','damage','applydebuff','refreshdebuff')) "
    "OR type IN ('summon','interrupt') OR (type = 'death' AND target.disposition = 'enemy')"
)


def fetch_report(client, candidate, *, targeting_only=False):
    zone = getattr(candidate, 'zone_id', ZONE)
    code, fight_id = candidate.report_code, candidate.fight_id
    variables = dict(code=code, id=fight_id, expr=TARGET_FILTER if targeting_only else WCL_FILTER)
    report = report_query(client, REPORT_QUERY, variables)
    fights = report.get('fights') or []
    if ((report.get('zone') or {}).get('id') != zone or len(fights) != 1 or fights[0]['id'] != fight_id
            or fights[0]['encounterID'] != candidate.encounter_id):
        raise SampleUnavailable('报告区域、场次或副本与发现记录不一致')
    fight = fights[0]
    master = report['masterData']
    result = dict(code=code, zone=zone, time=report['startTime'], fight=fight, actors=master['actors'],
                  players=master.get('players') or [],
                  abilities=master.get('abilities') or [], aura_lifecycle=True, full_events=not targeting_only, events=[])
    if abs(result['time'] + fight['startTime'] - candidate.fight_started_at.timestamp() * 1000) > 2_000:
        raise SampleUnavailable('报告时间与发现记录不一致')
    cursor = fight['startTime'] - 1
    page = report['events']
    while True:
        rows = page['data']
        if not isinstance(rows, list):
            raise SampleUnavailable('事件页无效')
        for event in rows:
            if event.get('fight', fight_id) == fight_id:
                compact = {k: v for k, v in event.items() if k in FIELDS}
                if event['type'] == 'damage':
                    compact['tick'] = event.get('tick', False)
                result['events'].append(compact)
        following = page['nextPageTimestamp']
        if following is None:
            return result
        if not cursor < following <= fight['endTime']:
            raise SampleUnavailable('分页时间异常')
        cursor = following
        page = report_query(client, PAGE_QUERY, dict(variables, start=cursor, end=fight['endTime']))['events']

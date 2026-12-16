"""仅统计有明确职责的目标，波次证据独立。"""
from collections import Counter, defaultdict
from hashlib import sha256

KINDS = {'begincast': 'selected', 'cast': 'selected', 'damage': 'damage',
         'applydebuff': 'debuff', 'refreshdebuff': 'debuff'}


class TargetLog:
    def __init__(self, report, roles):
        self.roles = roles or {}
        friendly = set(report['fight'].get('friendlyPlayers') or ())
        if set(self.roles) != friendly or Counter(self.roles.values()) != Counter(tank=1, healer=1, dps=3):
            self.roles = {}
        self.identities = {}
        for p in report.get('players') or ():
            name, realm = (p.get('name') or '').strip(), (p.get('server') or '').strip()
            if name and realm and name.casefold() != 'anonymous':
                self.identities[p['id']] = sha256(f'{name}@{realm}'.casefold().encode()).hexdigest()
        self.groups = defaultdict(dict)

    def record(self, npc, wave, event):
        player = event.get('targetID')
        kind = event['type']
        sid = event.get('abilityGameID')
        if player not in self.roles or kind not in KINDS or not sid or sid <= 1:
            return
        key = (npc, sid, wave, event['sourceID'], event.get('sourceInstance', 1), event['timestamp'])
        group = self.groups[key]
        group.setdefault(player, set()).add(KINDS[kind])
        if event.get('isAoE'):
            group[player].add('area')
        if event.get('tick'):
            group[player].add('tick')

    def output(self):
        stats = defaultdict(Counter)
        seen = defaultdict(set)
        for (npc, sid, wave, *_), group in self.groups.items():
            key = f'{npc}:{sid}:{wave}'
            row = stats[key]
            row['aoe_events' if len(group) >= 3 else 'single_events'] += 1
            for actor, kinds in group.items():
                row.update(kinds)
                row['tank' if self.roles[actor] == 'tank' else 'non_tank'] += 1
                if self.roles[actor] != 'tank' and actor in self.identities:
                    seen[key].add(self.identities[actor])
        return {key: dict(row, identities=sorted(seen[key])) for key, row in stats.items()}


def merge(rows):
    total = Counter()
    identities = set()
    for row in rows:
        identities.update(row.get('identities', ()))
        total.update({k: v for k, v in row.items() if k != 'identities'})
    return dict(total, identities=sorted(identities)) if total else {}


def targets(observations, canonical):
    result = defaultdict(list)
    for key, row in observations.get('targeting', {}).items():
        npc, sid, wave = map(int, key.split(':'))
        result[canonical(npc), sid, wave].append(row)
        result[canonical(npc), sid, None].append(row)
    return {key: merge(rows) for key, rows in result.items()}


def verdict(raw, mask, ability):
    counts = {k: raw.get(k, 0) for k in ('tank', 'non_tank', 'aoe_events', 'single_events',
                                       'selected', 'damage', 'debuff')}
    counts['non_tank_actors'] = len(raw.get('identities', ()))
    reason = role = ''
    if mask & 1:
        role, reason = 'tank_buster', '手册坦克预警'
    elif not (counts['aoe_events'] or raw.get('area') or raw.get('tick')
              or (ability.get('assessment') or {}).get('target') == 'area'):
        tank, non_tank = counts['tank'], counts['non_tank']
        total = tank + non_tank
        if total > 0 and counts['single_events'] >= 3 and tank >= 3 and tank * 10 >= total * 9:
            role, reason = 'tank_buster', '实战主要打坦'
        elif total > 0 and non_tank >= 3 and counts['non_tank_actors'] >= 2 and non_tank * 10 >= total * 3:
            role, reason = 'random_target', '实战命中多名非坦，疑似点名'
    return dict(targeting=counts if raw else {}, target_role=role, target_reason=reason)

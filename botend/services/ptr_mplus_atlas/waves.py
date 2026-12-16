"""由 WCL 拉怪窗口和可验证的实例活动生成单场复盘。"""

from bisect import bisect_right
from collections import Counter, defaultdict

PRIMARY = {'cast', 'begincast', 'summon'}
TARGET_LIMIT = 4


class WaveReview:
    def __init__(self, fight):
        self.start = fight['startTime']
        self.windows = []
        self.starts = []
        self.memberships = defaultdict(set)
        self.bins = defaultdict(dict)
        self.located = set()
        self.totals = Counter()
        windows = [pull for pull in fight.get('dungeonPulls', [])
                   if pull.get('startTime') is not None and pull.get('endTime') is not None]
        attempts = Counter()
        for pull in sorted(windows, key=lambda row: (row['startTime'], row.get('id', 0))):
            start = max(self.start, pull['startTime'])
            end = min(fight['endTime'], pull['endTime'])
            if start >= end:
                continue
            encounter = pull.get('encounterID', 0)
            if encounter:
                attempts[encounter] += 1
            self.starts.append(start)
            self.windows.append(dict(
                source_id=pull.get('id'), start=start - self.start, end=end - self.start, source='wcl',
                name=pull.get('name', ''), encounter=encounter, attempt=attempts[encounter], kill=pull.get('kill'),
            ))

    def infer_closed_windows(self, events, enemy_instance):
        """只在缺少 WCL 窗口时采用定向施法与参与实例全部死亡的闭合区间。"""
        if self.windows:
            return
        active = set()
        begin = None
        for event in events:
            kind = event['type']
            if kind == 'death':
                dead = enemy_instance(event, 'target')
                if dead not in active:
                    continue
                active.remove(dead)
                if not active and begin is not None:
                    end = event['timestamp']
                    if end > begin:
                        self.starts.append(begin)
                        self.windows.append(dict(
                            source_id=None, start=begin - self.start, end=end + 1 - self.start,
                            source='events', name='实例死亡闭合区间', encounter=0, attempt=0, kill=None,
                        ))
                    begin = None
            elif (kind == 'cast' and event.get('abilityGameID', 0) > 1
                    and (event.get('targetID') or 0) > 0 and enemy_instance(event, 'target') is None):
                source = enemy_instance(event, 'source')
                # 无实例编号也无明确首领身份时，无法把死亡和施法配成同一单位。
                if source is not None and source[1] is not None:
                    if not active:
                        begin = event['timestamp']
                    active.add(source)

    def candidates(self, timestamp):
        offset = timestamp - self.start
        return [i + 1 for i in range(bisect_right(self.starts, timestamp) - 1, -1, -1)
                if offset < self.windows[i]['end']]

    def anchor(self, event, instance, kind):
        choices = self.candidates(event['timestamp'])
        if len(choices) == 1 and (kind in PRIMARY or kind == 'interrupt' or (
            kind == 'damage' and (event.get('abilityGameID') == 1 or event.get('tick') is False)
        )):
            self.memberships[instance].add(choices[0])

    def record(self, event, instance, npc, sid, kind, coords, target):
        choices = self.candidates(event['timestamp'])
        memberships = self.memberships.get(instance, ())
        assigned = [wave for wave in choices if wave in memberships]
        # 重叠窗口只在实例证据可唯一归入时计数。缓存里只有周期/光环拖尾的实例不打开新波。
        wave = assigned[0] if len(assigned) == 1 else 0
        record = self.bins[wave].setdefault(npc, dict(id=npc, instances={}, points=[], spells={}))
        offset = event['timestamp'] - self.start
        life = record['instances'].setdefault(instance, [offset, offset])
        life[1] = max(life[1], offset)
        second = int(offset / 1000)
        if coords and wave and (wave, instance) not in self.located:
            self.located.add((wave, instance))
            record['points'].append([*coords, second])
        if sid and sid > 1:
            if kind != 'aoe':
                self.totals['assigned' if wave else 'unassigned'] += 1
            spell = record['spells'].setdefault(sid, dict(id=sid, types=Counter(), first={}, targets=set(), examples={}))
            spell['types'][kind] += 1
            spell['first'].setdefault(kind, second)
            spell['examples'].setdefault(kind, [event['timestamp'], second, target, *instance])
            if len(spell['targets']) < TARGET_LIMIT:
                spell['targets'].add(target)
        return wave

    def output(self):
        def units(wave):
            result = []
            for npc in self.bins[wave].values():
                spells = list(npc['spells'].values())
                for spell in spells:
                    spell['targets'] = sorted(spell['targets'])
                actors = [[actor, index, *bounds] for (actor, index), bounds in sorted(npc['instances'].items())]
                result.append(dict(npc, instances=len(actors), actors=actors, spells=spells))
            return sorted(result, key=lambda row: (-row['instances'], row['id']))

        windows = [dict(window, id=i, units=units(i)) for i, window in enumerate(self.windows, 1)]
        return dict(waves=windows, unassigned=units(0), counts=dict(self.totals))

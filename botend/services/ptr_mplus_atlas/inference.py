"""一次采集内的实战配对。实例、玩家、时间线只在内存中使用。"""
from collections import Counter, defaultdict


class Patterns:
    def __init__(self, report, review, roles):
        self.review = review
        self.roles = roles
        self.party = set(report['fight'].get('friendlyPlayers') or ())
        self.warriors = {p['id'] for p in report.get('players') or ()
                         if p.get('subType') == 'Warrior' and p['id'] in self.party}
        self.rows = defaultdict(dict)
        self.labels = {a['gameID']: a['name'] for a in report.get('abilities', ()) if a.get('name')}
        self.casts = defaultdict(list)
        self.auras = defaultdict(list)
        self.hits = defaultdict(list)
        self.times = defaultdict(list)
        self.periodic = defaultdict(list)
        self.picks = defaultdict(set)
        self.completions = defaultdict(list)
        self.summons = defaultdict(list)
        self.instances = defaultdict(set)
        self.actor_instances = defaultdict(set)
        self.removals = defaultdict(set)
        self.dispels = Counter()
        self.pending = {}

    def window(self, ts):
        choices = self.review.candidates(ts)
        return choices[0] if len(choices) == 1 else None

    def observe(self, e, src, dst, npc, victim):
        ts, kind, sid = e['timestamp'], e['type'], e.get('abilityGameID')
        wave = self.window(ts)
        if kind == 'dispel':
            self.dispels[ts, dst, e.get('extraAbilityGameID')] += 1
        elif kind in ('removedebuff', 'removebuff'):
            self.removals[ts, dst, sid].add((src[0], e.get('sourceInstance')))
        if wave and npc and e.get('sourceInstance'):
            self.actor_instances[wave, src[0]].add(e['sourceInstance'])
        if wave and victim and e.get('targetInstance'):
            self.actor_instances[wave, dst[0]].add(e['targetInstance'])
        if sid == 23920 and src[0] in self.warriors:
            if kind in ('applybuff', 'refreshbuff', 'removebuff') and src == dst:
                self.auras[src].append((ts, wave, kind))
            if kind == 'damage':
                # 即使目标不明，也算竞争返伤；实例缺失不补为第一只。
                self.hits[src].append((ts, wave, (dst[0], e.get('targetInstance')) if victim else None))
        if kind == 'cast' and npc and dst[0] in self.warriors and sid != 1:
            self.casts[dst].append((ts, wave, (src[0], e.get('sourceInstance')), npc, sid, e.get('isAoE')))
        if not wave:
            return
        if (kind == 'interrupt' and victim and e.get('extraAbilityGameID') and e.get('targetInstance')
                and wave in self.review.memberships.get(dst, ())):
            self.times[wave, victim, dst, e['extraAbilityGameID']].append((ts, kind))
        if not npc or not sid or sid <= 1:
            return
        unit = wave, npc, src
        key = *unit, sid
        self.instances[wave, npc].add(src)
        if not e.get('sourceInstance'):
            self.instances[wave, npc].add(None)
            return
        # 竞争实例仍参与排除。落入下波时间窗的拖尾，不能替代本实例的波次锚点。
        if wave not in self.review.memberships.get(src, ()):
            return
        if kind in ('begincast', 'cast'):
            self.times[key].append((ts, kind))
        if kind == 'cast':
            self.completions[unit].append((ts, sid))
        if kind == 'summon':
            identity = (dst[0], e.get('targetInstance'))
            self.summons[unit].append((ts, sid, identity if all(identity) else None))
        if kind == 'damage' and e.get('tick') and dst[0] in self.party:
            self.periodic[key, dst].append(ts)
        if kind in ('cast', 'begincast', 'damage', 'applydebuff') and dst[0] in self.roles:
            channel = 'tick' if kind == 'damage' and e.get('tick') else kind
            self.picks[key, channel, ts].add(None if e.get('isAoE') else dst[0])

    def dispel(self, e, npc, source, enemy_target):
        wave, actor, instance = source
        target, ability = e.get('targetID'), e.get('abilityGameID')
        if (not actor or not wave or self.window(e['timestamp']) != wave
                or e.get('sourceID') not in self.party or not ability):
            return
        if instance and wave not in self.review.memberships.get((actor, instance), ()):
            return
        if target in self.party:
            side = 'self' if target == e['sourceID'] else 'party'
        elif instance:
            side = 'enemy' if enemy_target else 'unknown'
        else:
            return
        key = e['timestamp'], (target, e.get('targetInstance', 1)), e['extraAbilityGameID']
        self.pending[key] = wave, npc, actor, instance, str(ability), side

    def resolve_dispels(self):
        # 等待同毫秒的移除、竞争解除和本波其余实例。玩家身上的唯一光环本身可定位波次。
        for key, (wave, npc, actor, instance, ability, side) in self.pending.items():
            if self.dispels[key] != 1 or any(
                    owner != actor or (instance and index and index != instance)
                    for owner, index in self.removals.get(key, ())):
                continue
            if instance is None and len(self.actor_instances[wave, actor]) > 1:
                continue
            row = self.rows[wave, npc, key[2]]
            row.setdefault('cleanses', {}).setdefault(ability, Counter())[side] += 1
            if instance is None:
                row.setdefault('unknown_instance', {}).setdefault(ability, Counter())[side] += 1
            if self.labels.get(int(ability)):
                row.setdefault('skills', {})[ability] = self.labels[int(ability)]

    def reflections(self):
        for player, hits in self.hits.items():
            casts = self.casts[player]
            active = None
            windows = []
            for ts, wave, kind in sorted(self.auras[player], key=lambda a: a[0]):
                if kind == 'removebuff':
                    if active and wave and active[1] == wave and ts > active[0]:
                        windows.append((active[0], ts, wave))
                    active = None
                elif kind == 'applybuff' or active:
                    active = ts, wave
            for start, end, wave in windows:
                returns = [(t, w, dst) for t, w, dst in hits if end - 5 <= t <= end + 1000]
                options = [c for c in casts if start <= c[0] <= end and end - c[0] <= 1000]
                if len(returns) != 1 or len(options) != 1:
                    continue
                hit, hw, dst = returns[0]
                t, cw, src, npc, sid, area = options[0]
                if (not sid or sid <= 1 or area or src != dst or not src[1] or src[1] < 1 or hw != wave or cw != wave
                        or sum(0 <= hit - stop <= 1000 for _, stop, _ in windows) != 1):
                    continue
                before, after = end - t, hit - end
                if after < 0 or max(before, after) > 500 or abs(before - after) > 50:
                    continue
                # 同一实例、同一玩家的周期性施法错移也能对上时，不给出技能归属。
                if any(c[2:5] == (src, npc, sid) and abs(c[0] - t - shift) <= 50
                       for c in casts for shift in (-10000, -5000, 5000, 10000)):
                    continue
                self.rows[wave, npc, sid].setdefault('pairs', []).append([before, after])

    def rotations(self):
        # 每个目标分开。只记相邻跳的间隔，不断言持续时间。
        for ((wave, npc, src, sid), _), stamps in self.periodic.items():
            stamps.sort()
            gaps = [b - a for a, b in zip(stamps, stamps[1:])]
            if len(gaps) >= 3 and min(gaps) > 0 and max(gaps) - min(gaps) <= 100:
                self.rows[wave, npc, sid].setdefault('ticks', []).append([len(gaps), min(gaps), max(gaps)])
        for (wave, npc, src, sid), entries in self.times.items():
            pending = None
            for t, kind in sorted(entries):
                if pending is not None and t > pending and kind == 'begincast':
                    self.rows[wave, npc, sid].setdefault('restarts', []).append(t - pending)
                pending = t if kind == 'interrupt' else None

    def summon_counts(self):
        # 只用同实例的同名技能。先确认存在唯一相邻施法，再核全场该组技能的反例。
        linked = set()
        groups = {}
        uses = Counter(dst for events in self.summons.values() for _, _, dst in events if dst)
        for unit, summons in self.summons.items():
            wave, npc, src = unit
            for child in {s for _, s, _ in summons}:
                events = [(t, dst) for t, s, dst in summons if s == child]
                parents = defaultdict(list)
                for t, dst in events:
                    near = [(x, a) for x, a in self.completions[unit] if a != child and abs(x - t) <= 50]
                    if len(near) == 1:
                        parents[near[0]].append(dst)
                groups[unit, child] = len(events), parents
                choices = {a for _, a in parents}
                if len(choices) == 1:
                    sid = next(iter(choices))
                    if self.labels.get(sid) and self.labels[sid] == self.labels.get(child):
                        linked.add((npc, sid, child))
        for npc, sid, child in sorted(linked):
            if sum(n == npc and c == child for n, _, c in linked) != 1:
                continue
            for unit, casts in self.completions.items():
                wave, owner, src = unit
                if owner != npc or not any(a == sid for _, a in casts):
                    continue
                recorded, parents = groups.get((unit, child), (0, {}))
                matches = [group for (_, a), group in parents.items() if a == sid]
                verified = Counter(str(len(group)) for group in matches
                                   if all(dst and uses[dst] == 1 for dst in group))
                self.rows[wave, npc, sid].setdefault('summons', []).append(dict(
                    child=child, casts=sum(a == sid for _, a in casts), recorded=recorded,
                    matched=sum(map(len, matches)), covered=len(matches), verified=verified))

    def output(self):
        self.resolve_dispels()
        self.reflections()
        self.rotations()
        self.summon_counts()
        for (key, channel, _), group in self.picks.items():
            wave, npc, src, sid = key
            if len(group) != 1 or None in group or len(self.instances[wave, npc]) != 1:
                continue
            pair = self.rows[wave, npc, sid].setdefault('roles', {}).setdefault(channel, [0, 0])
            pair[int(self.roles[next(iter(group))] != 'tank')] += 1
        return [dict(npc=npc, spell=sid, wave=wave, **fields)
                for (wave, npc, sid), fields in self.rows.items()]

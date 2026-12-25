"""团本日志回放。按本场的事件构造可随机定位的机制片段，时间单位为毫秒。"""

import json
import math
import zlib
from collections import Counter, defaultdict
from itertools import groupby
from statistics import median
from typing import NamedTuple

from botend.services.combat_log_localization import npc_id
from botend.services import combat_replay_grotto_kithix as single


# 跟随光环的样式、色系和示意半径（码）。持续时间从日志读取。
MARKS = {
    **single.MARKS,
    41: {
        1287427: ("精华撕裂", "ring", "violet", 5.4),
        1287434: ("精华撕裂", "ring", "violet", 5.4),
        1294933: ("蛇行烈焰", "fire", "fire", 1.5),
        1299988: ("井内", "inner", "blue", 1.6),
        1285681: ("盘魂点燃", "shield", "fire", 5),
        1290003: ("解除盘卷", "shield", "violet", 5),
    },
    50: {
        1284471: ("凋零之血", "ring", "red", 4.45),
        1288297: ("附着幽暗", "ring", "violet", 4.45),
        1288260: ("不稳定的瘴气", "soak", "gold", 7.5),
        1296880: ("变幻的原型毒液", "ring", "lime", 3),
        1284588: ("强酸静滞", "shield", "gold", 4),
        1284257: ("污染", "pool", "lime", 3.4),
    },
    59: {
        1281913: ("瘟疫泡沫", "ring", "lime", 4.5),
        1295173: ("爆炸感染", "fire", "fire", 2),
        1294994: ("冥河感染", "shield", "violet", 2),
        1312366: ("瘴气涂层", "shield", "violet", 2.2),
        1305902: ("燃烧领域", "fire", "fire", 2.45),
    },
    64: {
        1296025: ("闪现新星", "ring", "blue", 6.3),
        1295928: ("燃烧烈焰 · 找冰", "fire", "fire", 1.6),
        1295954: ("穿刺冰霜 · 找火", "shield", "blue", 1.6),
        1297022: ("莫尔扎希的命令", "shield", "violet", 3),
        1292785: ("大副纳玛", "shield", "gold", 3),
    },
    69: {
        1285425: ("狂怒侧风", "wind", "blue", 2),
        1285453: ("狂怒侧风", "wind", "gold", 2),
        1285447: ("湍流阵风", "wind", "blue", 1.5),
        1286033: ("掘地固守", "shield", "gold", 6),
        1305963: ("剧毒涌动", "ring", "lime", 4),
        1305621: ("毒蛇之怒", "soak", "gold", 3),
    },
    71: {
        1289192: ("腐蚀洪流", "beam", "lime", 2.3),
        1303230: ("鲜血洪流", "beam", "red", 2.1),
        1290814: ("盘卷脓液", "shrink", "red", 9),
        1293979: ("腐蚀唾液", "ring", "lime", 2),
        1290956: ("搅动深渊", "waves", "lime", 16),
        1294293: ("邪恶洪流", "sweep", "lime", 4),
        1306872: ("血色风暴", "ring", "red", 6),
    },
    77: {
        1283485: ("处斩", "soak", "gold", 9),
        1299266: ("冷酷处斩", "soak", "gold", 9),
        1310881: ("幽暗炸弹", "ring", "violet", 15),
        1282419: ("烈性毒液", "carry", "lime", 1.9),
        1310498: ("诱变毒液", "carry", "violet", 1.9),
        1286912: ("暮光之帷", "shield", "violet", 5),
        1309105: ("灵魂之盾", "shield", "blue", 3),
        1310744: ("恶毒共鸣", "ring", "violet", 2),
        1297445: ("恐惧行军", "ring", "red", 1.5),
    },
    78: {
        1298367: ("蛇母之怒", "ring", "gold", 3),
        1311611: ("攫取毒牙", "beam", "violet", 2),
        1312967: ("易爆清除", "ring", "violet", 5),
        1316356: ("易爆清除", "ring", "violet", 2.5),
        1299526: ("烈毒之心", "shield", "red", 5),
        1307941: ("复仇", "fire", "red", 3),
        1305163: ("石化钉刺", "ring", "gold", 2),
    },
}

EXTRA = {
    **single.EXTRA,
    41: (1288554, 1289855, 1284103, 1300238, 1300239, 1300235, 1287533, 1300468),
    50: (1284590, 1284813, 1284941, 1284210),
    59: (1284663, 1302489, 1305833, 1282516, 1298583, 1298587),
    64: (1286922, 1296062, 1296133, 1297648, 1297649, 1296094, 1292758),
    69: (1277002, 1277027, 1277101, 1277031, 1287072, 1287205, 1296667),
    71: (1290662, 1306925, 1308385, 1303378, 1289092, 1291478, 1306876),
    77: (1282403, 1310554, 1299684, 1307292, 1286620, 1299838, 1298591, 1300137, 1286399),
    78: (1295905, 1295838, 1310763, 1296301, 1315341, 1299759, 1306858, 1312150, 1301510),
}


class Event(NamedTuple):
    t: int
    src: int
    dst: int
    line: int
    stacks: int | None


def groups(rows, gap):
    batch = []
    for row in rows:
        if batch and row.t - batch[0].t > gap:
            yield batch
            batch = []
        batch.append(row)
    if batch:
        yield batch


class Track:
    def __init__(self, db, bounds, scene, facing, casts):
        self.db, self.bounds, self.scene = db, bounds, scene
        self.facing = facing
        first, last, begin, end = bounds
        self.end = end - begin
        self.cues = []
        self.key = scene["key"]
        self.events = defaultdict(list)
        self.auras = defaultdict(list)
        self.players = set()
        self.npcs = {}
        self.pos_cache = {}
        for actor, guid, family in db.execute("SELECT id,guid,family FROM actor"):
            if family == "Player":
                self.players.add(actor)
            elif family in ("Creature", "Vehicle"):
                self.npcs[actor] = npc_id(guid)
        spells = {*MARKS[self.key], *EXTRA[self.key]}
        self.casts = [(a, b, int(q), who, src) for a, b, q, who, src in casts if str(q).isdigit() and int(q) in spells]
        stacks = "aura_stacks" if any(r[1] == "aura_stacks" for r in db.execute("PRAGMA table_info(fact)")) else "NULL"
        rows = db.execute(f"""
            SELECT ms-?,kind,src,dst,spell,extra_spell,line,{stacks} FROM fact
            WHERE line BETWEEN ? AND ? AND ms BETWEEN ? AND ?
            AND (spell IN (SELECT value FROM json_each(?)) OR kind IN ('UNIT_DIED','SPELL_DISPEL','SPELL_INTERRUPT'))
            ORDER BY ms,line
        """, (begin, *bounds, json.dumps([str(q) for q in spells])))
        active = {}
        for t, kind, src, dst, spell, extra, line, count in rows:
            if kind == "UNIT_DIED":
                for q, who in [k for k in active if k[1] == dst]:
                    self.auras[q].append((active.pop((q, who)), t, False))
                self.events[0, kind].append(Event(t, src, dst, line, count))
                continue
            if kind in ("SPELL_DISPEL", "SPELL_INTERRUPT"):
                spell = extra
            if not spell or not str(spell).isdigit() or int(spell) not in spells:
                continue
            q = int(spell)
            event = Event(t, src, dst, line, count)
            self.events[q, kind].append(event)
            if kind == "SPELL_AURA_APPLIED":
                active.setdefault((q, dst), event)
            elif kind == "SPELL_AURA_REMOVED":
                start = active.pop((q, dst), None)
                if start:
                    self.auras[q].append((start, t, True))
        for (q, _), event in active.items():
            self.auras[q].append((event, self.end, False))
        for windows in self.auras.values():
            windows.sort()

    def events_for(self, q, kind="CAST_SUCCESS"):
        return self.events[q, "SPELL_" + kind]

    def point(self, actor, t, limit=1100):
        """只用同一实例、同一层的邻近坐标。返回与三维场地一致的东、南和朝向。"""
        key = actor, t, limit
        if key not in self.pos_cache:
            first, last, begin, end = self.bounds
            stamp = begin + t
            row = self.db.execute(f"""
                SELECT x,y,{'facing' if self.facing else 'NULL'} FROM sample
                WHERE actor=? AND ms BETWEEN ? AND ? AND line BETWEEN ? AND ? AND map=?
                ORDER BY ABS(ms-?),line LIMIT 1
            """, (actor, max(begin, stamp-limit), min(end, stamp+limit), first, last, self.scene["floor"], stamp)).fetchone()
            self.pos_cache[key] = None if not row else [
                round(self.scene["y"]-row[1], 3), round(self.scene["x"]-row[0], 3),
                None if row[2] is None else round(row[2]+math.pi, 5)]
        return self.pos_cache[key]

    def add(self, a, b, style, label, color, radius, *, at=None, actor=None, **fields):
        if a >= min(b, self.end) or not (at or actor):
            return
        cue = dict(a=max(0, a), b=min(b, self.end), style=style, label=label, color=color, r=radius, **fields)
        if actor:
            cue["id"] = actor
        if at:
            cue["at"] = at[:2]
        self.cues.append(cue)
        return cue

    def marks(self):
        for q, (name, style, color, radius) in MARKS[self.key].items():
            for row, b, closed in self.auras[q]:
                if style in ("waves", "sweep") and row.src != row.dst:
                    continue
                if not closed and style not in ("inner", "shield"):
                    # 缺移除记录，不能补一次落地或爆炸，也不让残缺短点名无限延伸。
                    b = min(b, row.t + 15000)
                anchor = self.point(row.dst, row.t) if row.dst not in self.players else None
                self.add(row.t, b, style, name, color, radius, actor=row.dst, at=anchor, source=row.src)
                if closed and q in (1296025, 1310881, 1312967, 1283485, 1299266, 1294994, 1295173):
                    dispel = next((e for e in self.events_for(q, "DISPEL") if e.dst == row.dst and abs(e.t-b)<120), None)
                    self.add(b, b+950, "burst", name + (" · 驱散" if dispel else " · 结束"), color, radius,
                             at=self.point(row.dst, b))

    def zones(self, q, label, color, radius, duration, kind="AURA_APPLIED", who="dst"):
        recent = []
        for e in self.events_for(q, kind):
            p = self.point(getattr(e, who), e.t)
            if not p:
                continue
            recent = [(t, v) for t, v in recent if t+duration > e.t]
            if any(math.dist(p[:2], v[:2]) < radius*.65 for t, v in recent):
                continue
            recent.append((e.t, p))
            self.add(e.t, e.t+duration, "pool" if duration>1000 else "burst", label, color, radius, at=p[:2])

    def impact(self, q, name, radius, color="gold"):
        for cluster in groups(self.events_for(q, "DAMAGE"), 320):
            players = {r.dst for r in cluster if r.dst in self.players}
            t = cluster[0].t
            ps = [p for i in players if (p := self.point(i, t))]
            if ps:
                center = [sum(v)/len(ps) for v in zip(*(p[:2] for p in ps))]
                self.add(t, t+1400, "soak", f"{name} · {len(players)} 人", color, radius, at=center)

    def interrupt(self, q, name):
        for e in self.events_for(q, "INTERRUPT"):
            self.add(e.t, e.t+1100, "break", name+" · 打断", "blue", 2.4, actor=e.dst, source=e.src,
                     at=self.point(e.dst, e.t))

    def aim(self, src, b, target):
        p = self.point(src, b)
        goal = self.point(target, b) if target in self.players else None
        if not p:
            return None, None
        yaw = p[2]
        if goal and math.dist(p[:2], goal[:2])>.2:
            yaw = math.atan2(goal[0]-p[0], goal[1]-p[1])
        return p, yaw


def soulcoil(s):
    # 井中心由房间标定。日志只记录点名移除和碰触，圆周运动为示意，不产生失误判定。
    for mark, t, closed in s.auras[1287434]:
        p = s.point(mark.dst, t)
        if closed and p and math.hypot(*p[:2]) > 1:
            s.add(t, s.end, "orbit", "潜藏的教徒", "violet", 6, at=p)
    s.zones(1288554, "触碰教徒", "violet", 1.6, 650)
    s.zones(1300239, "盘旋精魂", "blue", 1.5, 800)
    s.zones(1300235, "离井", "blue", 1.6, 980)
    s.impact(1289855, "噬灭烈焰", 10)
    s.interrupt(1300238, "盘魂者诅咒")
    for e in s.events_for(1300468, "AURA_APPLIED"):
        if s.npcs.get(e.dst) == 268204:
            stop = next((d.t for d in s.events[0, "UNIT_DIED"] if d.dst==e.dst and d.t>e.t), s.end)
            s.add(e.t, stop, "echo", "溺亡的回响", "blue", 4, actor=e.dst)
    for a, b, q, target, src in s.casts:
        if q == 1284103:
            s.add(a, b+400, "beam", "附身弹幕", "violet", 2, actor=target, source=src)
        if q == 1289855:
            s.add(a, b, "soak", "噬灭烈焰", "gold", 10, actor=src, at=s.point(src, b))
    for row, b, _ in s.auras[1287533]:
        s.add(row.t, b, "shield", "墓缚推进", "blue", 1.5, actor=row.dst)


def _tick_colors(s, tags):
    # WCL 原事件保留了减伤前数值。只接受本场同时出现并吻合 1:2:3 的档位。
    # 普通文本日志、样本不足、同一人读数矛盾时均保留未知，不能用实扣血量猜。
    if not s.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='wcl_event'").fetchone():
        return {}
    first_change = {}
    for e in s.events_for(1284590, "AURA_APPLIED_DOSE"):
        for key, b in tags.items():
            if key.dst == e.dst and key.t <= e.t <= b:
                first_change.setdefault(key, e.t)
    ticks = defaultdict(list)
    for e in s.events_for(1284813, "DAMAGE") + s.events_for(1284813, "PERIODIC_DAMAGE"):
        key = next((k for k, b in tags.items() if k.dst == e.dst and k.t <= e.t < first_change.get(k, b)), None)
        if not key:
            continue
        data = s.db.execute("SELECT payload FROM wcl_event WHERE line=?", (e.line,)).fetchone()
        if data:
            amount = json.loads(zlib.decompress(data[0])).get("unmitigatedAmount")
            if isinstance(amount, (int, float)) and amount > 0:
                ticks[key].append(amount)
    values = [n for seq in ticks.values() for n in seq]
    if not values:
        return {}
    base = median([n for n in values if n <= min(values)*1.1])
    def rank(n):
        v = round(n/base)
        return v if 1 <= v <= 3 and abs(n/base-v) <= .06*v else None
    if not {1, 2, 3} <= {rank(n) for n in values}:
        return {}
    return {k: rank(v[0]) for k, v in ticks.items() if len({rank(n) for n in v}) == 1}


def sentinels(s):
    purge = s.events_for(1284588)
    for q in (1284471, 1288297, 1288260):
        label, _, color, r = MARKS[50][q]
        for mark, b, closed in s.auras[q]:
            if not closed:
                continue
            end = next((e.t for e in purge if e.t >= b), s.end)
            if q == 1284471 and any(e.dst == mark.dst and abs(e.t-b)<100 for e in s.events_for(q, "DISPEL")):
                s.add(b, b+950, "burst", "凋零之血 · 驱散", "blue", 2, actor=mark.dst)
                continue
            s.add(b, end, "pool", label, color, r, at=s.point(mark.dst, b))
    s.zones(1284210, "鲜血毒液", "red", 1.5, 700)
    tags = {e: b for e, b, _ in s.auras[1284590] if e.dst in s.players}
    changes = defaultdict(list)
    initial = _tick_colors(s, tags)
    failed = s.events_for(1284941, "DAMAGE")
    for wave in groups(s.events_for(1284590, "AURA_APPLIED_DOSE"), 2):
        for _, pair in groupby(sorted(wave, key=lambda e: e.stacks or 0), key=lambda e: e.stacks):
            pair = list(pair)
            for e in pair:
                key = next((k for k, b in tags.items() if k.dst == e.dst and k.t <= e.t <= b), None)
                if key and e.stacks:
                    changes[key].append((e.t, e.stacks))
            if len(pair) == 2 and pair[0].stacks:
                i, j = pair
                s.add(i.t, i.t+1150, "pair", f"未消除 · {i.stacks} 层", "red", 3, actor=i.dst, source=j.dst)
    # 移除同拍且位置接近才配对。多组同拍取最近一对，爆炸、死亡或缺移除不能算成功。
    cleared = []
    for k, b, closed in s.auras[1284590]:
        if not closed or k not in tags:
            continue
        if any(e.dst == k.dst and abs(e.t-b) < 80 for e in failed):
            s.add(b, b+1500, "burst", "螺旋毒素 · 爆炸", "red", 4, at=s.point(k.dst, b))
        elif not any(e.dst == k.dst and abs(e.t-b)<120 for e in s.events[0, "UNIT_DIED"]):
            p = s.point(k.dst, b)
            if p:
                cleared.append((b, k, p[:2]))
    pending = sorted(cleared)
    while pending:
        b, k, p = pending.pop(0)
        mate = min((v for v in pending if v[0]-b <= 2), key=lambda v: math.dist(v[2], p), default=None)
        if not mate or math.dist(mate[2], p)>6:
            continue
        _, j, _ = mate
        pending.remove(mate)
        x, y = (changes[m][-1][1] if changes[m] else initial.get(m) for m in (k, j))
        if x and y and x+y != 4:
            continue
        if x and 0 < x < 4 and not y:
            initial[j] = 4-x
        if y and 0 < y < 4 and not x:
            initial[k] = 4-y
        label = "四红四绿 · 消除" if x or y else "螺旋毒素 · 同时解除"
        s.add(b, b+1200, "pair", label, "blue", 3, actor=k.dst, source=j.dst)
    for k, b in tags.items():
        stages = [(k.t, initial.get(k)), *changes[k]]
        for (a, n), (stop, _) in zip(stages, stages[1:]+[(b, None)]):
            s.add(a, stop, "toxin", "螺旋毒素", "lime", 1.65, actor=k.dst,
                  green=n, merged=a != k.t)


def fountains(s):
    for mark, b, closed in s.auras[1281913]:
        if closed:
            s.add(b, b+2800, "cross", "瘟疫泡沫", "lime", 1.45, at=s.point(mark.dst, b))
    for a, b, q, _, src in s.casts:
        if q == 1284663:
            # 喷泉本体常无坐标，沿本轮带盾毒液出生点示意来源，绝不借用另一场的固定位置。
            for tag, npc, label, color in [(1305902, 260905, "爆燃喷射", "fire"), (1312366, 260895, "幽暗喷射", "violet")]:
                targets = [e for e in s.events_for(tag, "AURA_APPLIED") if a <= e.t <= b+9000 and s.npcs.get(e.dst)==npc]
                if targets:
                    points = [p for e in targets if (p := s.point(e.dst, e.t, 5600))]
                    p = [median(axis) for axis in zip(*(v[:2] for v in points))] if points else None
                    s.add(a, b+950, "beam", label, color, 3.5, at=p, source=src)
            for sid, label, color in [(1298583, "幽暗喷射", "violet"), (1298587, "爆燃喷射", "fire")]:
                if any(abs(e.t-b)<160 for e in s.events_for(sid, "DAMAGE")):
                    s.add(b, b+1200, "burst", label, color, 12 if color=="fire" else 8, actor=src)
        elif q == 1282516:
            s.add(a, b, "ring", "恶性催化剂", "gold", 5, actor=src)
    s.zones(1302489, "冥河爆发", "violet", 2.2, 850, "DAMAGE")
    s.zones(1305833, "凝结之箭", "blue", 1.5, 700)


def explorers(s):
    s.interrupt(1286922, "冰封烈焰")
    for a, b, q, target, src in s.casts:
        if q == 1296062:
            point, yaw = s.aim(src, b, target)
            if yaw is not None:
                s.add(a, b+2680, "shell", "旋壳", "gold", 2.1, at=point, yaw=yaw, cast=b)
    for row in s.events_for(1296133):
        s.add(row.t, row.t+1250, "soak", "巨力重击", "gold", 6, at=s.point(row.dst, row.t))
    for row in s.events_for(1296094, "CAST_START"):
        s.add(row.t, row.t+2500, "ring", "巨力重击 · 起手", "gold", 3, actor=row.src)
    s.zones(1297648, "冰霜区域", "blue", 5, 1500)
    s.zones(1297649, "火焰区域", "fire", 5, 1500)
    s.zones(1292758, "邪眼", "violet", 2.2, 1000, "CAST_SUCCESS", "src")


def storm(s):
    for a, b, q, target, src in s.casts:
        if q in (1277002, 1277027):
            solo = q == 1277002
            # 主读条常指向环境对象，优先用同次结算的实际目标。
            target = next((e.dst for e in s.events_for(1277101 if solo else 1277031)
                           if e.src == src and abs(e.t-b)<130 and e.dst in s.players), target)
            p, yaw = s.aim(src, b, target)
            if yaw is not None:
                s.add(a, b+500, "fan", "劫掠 · 坦克单接" if solo else "毁伤 · 正面分摊",
                      "blue" if solo else "lime", 28, at=p, yaw=yaw, angle=1 if solo else 1.66, cast=b, source=src)
        elif q == 1287072:
            s.add(b, b+12100, "storm", "风暴", "blue", 3.19, at=s.point(src, b))
    cysts = []
    for e, b, closed in s.auras[1305963]:
        if closed:
            cue = s.add(b, s.end, "cyst", "粘稠囊肿", "lime", 4, at=s.point(e.dst, b))
            if cue:
                cysts.append(cue)
    for wave in groups(s.events_for(1287205, "AURA_APPLIED"), 1800):
        t = wave[0].t
        p = s.point(wave[0].dst, t)
        if p and cysts:
            near = min((c for c in cysts if c["a"] < t), key=lambda c: math.dist(c["at"], p[:2]), default=None)
            if near:
                near["b"] = t
                cysts.remove(near)
                s.add(t, t+850, "burst", "囊肿破裂", "lime", 7, at=near["at"])
    s.zones(1296667, "腐蚀残渣", "lime", 2.35, 1350)


def twins(s):
    s.impact(1290662, "贪婪盛宴", 14)
    s.interrupt(1308385, "脏腑爆裂")
    for row, t, closed in s.auras[1290814]:
        if closed:
            s.add(t, t+38000, "pool", "盘卷脓液", "red", 4.2, at=s.point(row.dst, t))
    for a, b, q, target, src in s.casts:
        if q == 1291478:
            p, yaw = s.aim(src, b, target)
            if yaw is not None:
                s.add(a, b+1000, "spit", "腐蚀唾液", "lime", 1, at=p, yaw=yaw, cast=b)
    for row in s.events_for(1308385, "CAST_START"):
        end = next((e.t for e in s.events_for(1308385, "INTERRUPT") if e.dst==row.src and e.t>=row.t), s.end)
        s.add(row.t, min(row.t+4000, end), "ring", "脏腑爆裂", "red", 1.7,
              actor=row.src, at=s.point(row.src, row.t))
    s.zones(1303378, "倒刺壁垒", "red", 1.5, 4200, "CAST_SUCCESS", "src")
    s.zones(1289092, "碎石击", "blue", 3.5, 900, "CAST_SUCCESS")
    s.zones(1306925, "血色风暴", "red", 4, 8000)
    s.zones(1306876, "血块落地", "red", 3.3, 900, "DAMAGE")


def altar(s):
    # 一次生成可同时出现施法和光环，取有坐标的施法者，不把两条记成两颗球。
    plan = []
    for q, aura, color, label in [(1282403, 1282419, "lime", "凝结的毒液"), (1310554, 1310498, "violet", "烈毒变异体")]:
        for e in s.events_for(q):
            p = s.point(e.src, e.t, 250)
            if p:
                plan.append((e.t, 0, color, p[:2], label))
        for e, _, _ in s.auras[aura]:
            p = s.point(e.dst, e.t)
            if p:
                plan.append((e.t, 1, color, p[:2], label))
    for a, b, q, target, src in s.casts:
        if q not in (1299684, 1307292, 1286620):
            continue
        target = next((e.dst for e in s.events_for(q, "DAMAGE") if abs(e.t-b)<120 and e.src==src), target)
        p, yaw = s.aim(src, b, target)
        if yaw is None:
            continue
        name = {1299684:"撕裂", 1307292:"凋零撕裂", 1286620:"灵魂撕裂"}[q]
        fan = s.add(a, b+550, "fan", name, "violet" if q==1286620 else "gold", 31 if q==1286620 else 34,
                    at=p, angle=1.12 if q==1286620 else 1, cast=b, yaw=yaw, source=src)
        if q == 1286620:
            continue
        hit = [e for kind in ("AURA_APPLIED", "AURA_APPLIED_DOSE") for e in s.events_for(1299838, kind)
               if 0 <= e.t-b <= 150]
        if hit:
            plan.append((min(e.t for e in hit), 2, yaw, p[:2], (max(Counter(e.dst for e in hit).values()), fan)))
    active = []
    for t, event, value, p, info in sorted(plan, key=lambda r: r[:2]):
        if event == 0:
            ball = s.add(t, s.end, "ball", info, value, 1.35, at=p)
            if ball:
                active.append(ball)
        elif event == 1:
            match = min((ball for ball in active if ball["color"]==value),
                        key=lambda ball: math.dist(ball["at"], p), default=None)
            if match and math.dist(match["at"], p) <= 5:
                match["b"] = t
                active.remove(match)
        else:
            # 只在扇形内的球数与真实爆裂次数相符时才标记这一刀消球。
            count, fan = info
            def covered(distance, angle):
                selected = []
                for ball in active:
                    dx, dz = ball["at"][0]-p[0], ball["at"][1]-p[1]
                    if math.hypot(dx, dz)<=distance and math.cos(math.atan2(dx, dz)-value)>=math.cos(math.radians(angle)):
                        selected.append(ball)
                return selected
            selected = covered(33.5, 29)
            # 边缘的液团也有体积。只在加入边缘候选后数量唯一吻合时扩大这次的示意范围。
            if len(selected) < count:
                fringe = covered(37, 36)
                if len(fringe) == count:
                    selected = fringe
                    fan.update(r=37, angle=math.radians(72))
            if len(selected) == count:
                for ball in selected:
                    ball["b"] = t
                    active.remove(ball)
                    s.add(t, t+780, "burst", "毒液爆裂", ball["color"], 3, at=ball["at"])
    # 只连向同一只仍有盾、且在炸弹结算时确实失去护盾的盘魂者。
    for e, end, removed in s.auras[1309105]:
        if not removed or s.npcs.get(e.dst) != 261521:
            continue
        p = s.point(e.dst, end)
        if not p:
            continue
        bombs = []
        for mark, b, closed in s.auras[1310881]:
            if closed and abs(end-b)<150:
                location = s.point(mark.dst, b)
                if location and math.dist(location[:2], p[:2])<=15:
                    bombs.append(mark)
        if len(bombs)>=2:
            for mark in bombs:
                s.add(max(e.t, mark.t), end, "beam", "幽暗炸弹 · 破盾", "gold", 2,
                      actor=mark.dst, source=e.dst)
            s.add(end, end+1200, "burst", "灵魂之盾 · 破除", "gold", 5, at=p)
    s.zones(1298591, "亵渎大地", "violet", 2, 1100)
    s.zones(1300137, "剧毒洪流", "lime", 2, 800, "DAMAGE")
    s.interrupt(1286399, "恐惧哀嚎")


def ulatek(s):
    s.zones(1295838, "毒蛇之咬 · 命中", "gold", 3, 900, "DAMAGE")
    for a, b, q, target, src in s.casts:
        if q == 1310763:
            s.add(a, b, "soak", "溃烂爆发 · 靠近", "gold", 10, actor=src, at=s.point(src, b))
        elif q == 1296301:
            s.add(a, b+450, "ring", "恶臭痛击", "red", 35, actor=src, at=s.point(src, b))
        elif q == 1315341:
            s.add(a, b, "shrink", "盘绕猎物", "gold", 28, actor=src, at=s.point(src, b))
        elif q == 1299759:
            s.add(a, b, "ring", "剧毒孵化", "lime", 7, actor=src, at=s.point(src, b))
        elif q == 1295905:
            # 咬击由两人承接，展示实际承伤者的站位。不同翼不能取平均制造假落点。
            for e in s.events_for(1295838, "DAMAGE"):
                if 0 <= e.t-b <= 800 and e.src==src:
                    s.add(a, e.t, "soak", "毒蛇之咬 · 承伤点", "gold", 2.5, at=s.point(e.dst, e.t))
    s.zones(1306858, "守卫的保护", "lime", 1.6, 770)
    s.zones(1312150, "腐臭卵心", "gold", 2, 950)
    s.zones(1301510, "盘绕猎物 · 命中", "gold", 1.6, 800, "DAMAGE")


HANDLERS = {41: soulcoil, 50: sentinels, 59: fountains, 64: explorers, 69: storm, 71: twins, 77: altar, 78: ulatek,
            3379: single.grotto, 3513: single.kithix}


def build(db, bounds, scene, facing, casts):
    s = Track(db, bounds, scene, facing, casts)
    s.marks()
    HANDLERS[s.key](s)
    return sorted((v for v in s.cues if v["b"]>v["a"]), key=lambda v: v["a"])

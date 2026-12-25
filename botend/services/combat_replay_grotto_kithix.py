"""潮缚石窟、基希克斯破封。光环和伤害提供时序，示意图形不参与失误判定。"""

import math

CAST_NAMES = {
    1260837: "深渊之雨", 1284015: "诱人水泡", 1282937: "冰刃乱舞", 1281951: "水流喷射",
    1313393: "刺骨寒霜", 1258673: "激荡漩涡", 1302884: "烈毒咆哮", 1304930: "黑暗毁灭",
    1304424: "熄灭", 1304508: "圣光之拥", 1302951: "窒息黑暗", 1302952: "辉光壁垒",
    1303169: "神圣光辉", 1301479: "八重蚀日", 1318467: "湮消",
}

MARKS = {
    3379: {
        1282947: ("冰刃乱舞", "ring", "blue", 3),
        1258901: ("水流喷射", "beam", "blue", 2),
        1313393: ("刺骨寒霜", "ring", "blue", 4),
        1313448: ("冰霜宝珠 · 已接", "frost", "blue", 1.6),
        1273091: ("水雾护盾", "shield", "blue", 4),
        1258894: ("脉动潮汐", "echo", "red", 4),
    },
    3513: {
        1302117: ("肠胃反应", "shrink", "lime", 4),
        1305008: ("统帅威仪", "shield", "violet", 3),
        1304045: ("不可名状之怖", "ring", "violet", 5),
        1304046: ("极度恐惧", "echo", "violet", 2),
        1303406: ("深渊攫取", "echo", "red", 2),
        1304526: ("圣光之拥", "blessing", "gold", 1.2),
        1303257: ("窒息", "fire", "violet", 1.5),
        1308674: ("蚀日碎片 · 拦截", "ring", "violet", 2.5),
        1308873: ("虚无之门 · 点名", "ring", "violet", 5),
        1318467: ("湮消", "echo", "gold", 2.8),
    },
}
EXTRA = {
    3379: (1257717, 1284015, 1258150, 1258673, 1258677, 1260837, 1257654, 1313456, 1313450, 1260012),
    3513: (1301511, 1302884, 1304930, 1304948, 1303685, 1304424, 1302951, 1302952, 1303169,
           1301110, 1305427, 1301479, 1305876, 1308874, 1308881, 1318472, 1304047),
}


def _pulses(s, spell, label, color, radius):
    last = -1000
    for event in s.events_for(spell, "DAMAGE"):
        if event.t - last >= 350:
            s.add(event.t, event.t+850, "burst", label, color, radius, at=[0, 0])
            last = event.t


def grotto(s):
    # 水泡常常只记录为环境单位。缺坐标时仅在场中做示意，不能用首领或坦克位置替代。
    pops = s.events_for(1258150)
    bubbles = s.events_for(1257717) or s.events_for(1284015)
    for index, cast in enumerate(bubbles):
        limit = bubbles[index+1].t if index+1 < len(bubbles) else s.end
        close = next((p for p in pops if cast.t < p.t < limit), None)
        anchor = s.point(cast.dst, cast.t) if s.npcs.get(cast.dst) == 253026 else None
        s.add(cast.t, close.t if close else limit, "bubble", "诱人水泡", "blue", 6,
              at=anchor or [0, 0], estimated=not anchor)
    for pop in pops:
        s.add(pop.t, pop.t+1500, "burst", "嘭！ · 全团击退", "blue", 42, at=s.point(pop.src, pop.t) or [0, 0])
    for event, end, _ in s.auras[1260837]:
        s.add(event.t, end, "rain", "深渊之雨", "blue", 48, at=[0, 0])
    for a, b, q, target, src in s.casts:
        if q == 1258673:
            stop = next((p.t for p in pops if p.t >= b), b+9000)
            s.add(a, min(stop, b+11000), "whirlpool", "激荡漩涡", "blue", 52, at=[0, 0], cast=b)
    # 每跳寒霜留一个球。仅把附近真实接触或碎裂作为终点，未观测到的球不无限保留。
    contacts = [(e.t, s.point(e.dst, e.t)) for e in s.events_for(1313448, "DAMAGE")]
    shards = [e.t for e in s.events_for(1313456, "DAMAGE")]
    for hit in s.events_for(1313393, "PERIODIC_DAMAGE"):
        p = s.point(hit.dst, hit.t)
        if not p:
            continue
        stop = min(hit.t+12000, next((t for t in shards if t > hit.t), s.end))
        match = next((i for i, (t, v) in enumerate(contacts)
                      if hit.t <= t <= stop and v and math.dist(p[:2], v[:2]) <= 3), None)
        if match is not None:
            stop = contacts.pop(match)[0]
        s.add(hit.t, stop, "frost", "冰霜宝珠 · 落点", "blue", 1.25, at=p)
    # 日志只给出踩冰时间，没有整块冰的边界和冲刷时间。
    s.zones(1257654, "残留冰霜 · 接触", "blue", 2.4, 1350)
    s.zones(1258677, "激荡漩涡 · 命中", "red", 2, 900, "DAMAGE")
    _pulses(s, 1313450, "冰霜爆裂", "blue", 31)
    _pulses(s, 1313456, "碎裂", "red", 43)


def kithix(s):
    howls = s.auras[1301110]
    transition = min((e.t for e, _, _ in howls), default=s.end)
    if howls:
        s.add(transition, max(b for _, b, _ in howls), "shrink", "冥河怒嚎", "violet", 47, at=[0, 0])
    for event, end, _ in s.auras[1301511]:
        s.add(event.t, end, "swarm", "虚空虫群", "violet", 30, at=[0, 0])
    for a, b, q, target, src in s.casts:
        if q == 1302884:
            p = s.point(src, b)
            if p and p[2] is not None:
                s.add(a, b+450, "fan", "烈毒咆哮", "lime", 22, at=p, yaw=p[2], angle=math.pi/2, cast=b)
        elif q == 1304930 and target in s.players:
            s.add(a, b, "shrink", "黑暗毁灭", "red", 7, actor=target)
        elif q == 1304424:
            s.add(a, b, "shrink", "熄灭 · 接圣光", "gold", 38, at=[0, 0])
        elif q == 1302951:
            # 辉光壁垒与窒息黑暗来自两个不同施法者。第二轮可能被转阶段提前截断。
            light = next((e for e in s.events_for(1302952) if a-500 <= e.t <= b+500), None)
            anchor = s.point(light.src, light.t) if light else None
            stop = min(transition, next((e.t for e in s.events_for(1303169) if e.t > b), s.end))
            s.add(b, stop, "darkness", "窒息黑暗", "violet", 47, at=anchor or [0, 0])
        elif q in (1303169, 1301479):
            s.add(a, b+1000, "burst", "神圣光辉" if q == 1303169 else "八重蚀日",
                  "gold" if q == 1303169 else "violet", 46, at=[0, 0])
    for event, _, _ in s.auras[1305427]:
        s.add(event.t, event.t+1600, "burst", "最后的圣光", "gold", 46, at=[0, 0])
    for event in s.events_for(1304930):
        impact = next((e for e in s.events_for(1304948, "AURA_APPLIED")+s.events_for(1304948, "AURA_APPLIED_DOSE")
                       if event.dst == e.dst and 0 <= e.t-event.t <= 1800), None)
        if impact:
            p = s.point(impact.dst, impact.t)
            s.add(impact.t, transition, "scar", "虚空之痕", "violet", 3, at=p)
    # 只有门的伤害结算才生成地面门。死亡、驱散或截断光环不能凭空造门。
    blasts = [(e.t, s.point(e.dst, e.t)) for e in s.events_for(1318472, "DAMAGE")]
    impacts = s.events_for(1308874, "DAMAGE")
    for mark, end, removed in s.auras[1308873]:
        if not removed or not any(e.dst == mark.dst and abs(e.t-end) < 400 for e in impacts):
            continue
        p = s.point(mark.dst, end)
        if p:
            stop = next((t for t, v in blasts if t >= end and v and math.dist(p[:2], v[:2]) < 7), s.end)
            s.add(end, stop, "portal", "虚无之门 · 落点", "violet", 2.7, at=p)
    for t, p in blasts:
        s.add(t, t+850, "burst", "爆炸复稳", "gold", 7, at=p)
    s.zones(1303685, "扭曲的附肢 · 命中", "red", 2.1, 950, "DAMAGE")
    s.zones(1308881, "虚无碎片 · 命中", "violet", 1.6, 700, "DAMAGE")
    _pulses(s, 1305876, "八重蚀日", "violet", 41)
    _pulses(s, 1304047, "极度恐惧 · 尖啸", "red", 30)

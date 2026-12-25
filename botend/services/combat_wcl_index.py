"""将已选 WCL 场次映射为单场工作台读取的事件索引。"""

import json
import math
import threading
import os
import sqlite3
import sys
import tempfile
from botend.services import combat_loading
import time
import uuid
import zlib
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from django.core.cache import cache
from django.core.files import locks
from django.db import connections
from django.http import Http404

from botend.models import WclUserBinding
from botend.services import combat_log_archive as archive
from botend.services import combat_log_facts as facts
from botend.services import combat_log_index, combat_replay_activity, combat_replay_state, combat_wcl_account as wcl


META = """query($code:String!,$ids:[Int]!){reportData{report(code:$code){
    code title startTime zone{id name}
    fights(fightIDs:$ids){FIELDS friendlyPlayers dungeonPulls{id name startTime endTime encounterID kill}}
    masterData{actors{id gameID name type subType petOwner} abilities{gameID name icon}}
}}}""".replace("FIELDS", wcl.FIGHT_FIELDS)
EVENTS = """query($code:String!,$ids:[Int]!,$start:Float!,$end:Float!){reportData{report(code:$code){
    events(fightIDs:$ids,startTime:$start,endTime:$end,includeResources:true,limit:10000){data nextPageTimestamp}
}}}"""
ACCESS = """query($code:String!){reportData{report(code:$code){code}}}"""
TTL = 86400
INDEX_REVISION = 4
LOCK_WAIT_SECONDS = 50.0
LOCK_POLL_SECONDS = 0.35
KINDS = {"cast":"SPELL_CAST_SUCCESS", "begincast":"SPELL_CAST_START", "interrupt":"SPELL_INTERRUPT",
         "dispel":"SPELL_DISPEL", "death":"UNIT_DIED", "summon":"SPELL_SUMMON",
         "damage":"SPELL_DAMAGE", "heal":"SPELL_HEAL"}
for category in ("buff", "debuff"):
    for prefix, suffix in (("apply","APPLIED"),("remove","REMOVED"),("refresh","REFRESH"),
                           ("apply","APPLIED_DOSE"),("remove","REMOVED_DOSE")):
        KINDS[prefix + category + ("stack" if suffix.endswith("DOSE") else "")] = "SPELL_AURA_" + suffix


class IndexBuilding(wcl.WclError):
    status = 202


def folder():
    return archive.directory(SimpleNamespace(pk="wcl-fights"), create=False)


def expire():
    cutoff = time.time() - TTL
    for path in folder().glob("*"):
        if path.suffix in (".sqlite3", ".partial", ".partial-journal", ".lock"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except (PermissionError, FileNotFoundError):
                continue


def read(binding, query, variables):
    report = (wcl.read(binding,query,variables).get("reportData") or {}).get("report")
    if not report:
        raise wcl.ReportUnavailable("当前 WCL 渠道无法读取这份报告。")
    return report


def events(binding, variables, fight):
    start, end = fight["startTime"], fight["endTime"]
    cursor = start
    pages = count = 0
    combat_loading.message("已取得战斗信息，正在向 WCL 请求事件。")
    while True:
        page = read(binding, EVENTS, dict(variables,start=cursor,end=end)).get("events") or {}
        data = page.get("data")
        if not isinstance(data,list) or "nextPageTimestamp" not in page:
            raise wcl.WclError("WCL 事件页不完整，请重新打开这场战斗。")
        pages += 1
        count += len(data)
        combat_loading.message(f"已收到 {pages} 页、{count:,} 条事件，正在建立索引。")
        for event in data:
            if event.get("fight") == fight["id"] and start <= event["timestamp"] <= end:
                yield event
        following = page["nextPageTimestamp"]
        if following is None:
            return
        if not cursor < following <= end:
            raise wcl.WclError("WCL 事件分页没有前进，请稍后重试。")
        cursor = following


def activity(db, ident, kind, game, label, level, parent, first, last, start, end, result, affixes=""):
    db.execute("INSERT INTO fight VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (ident,1,kind,str(game),label,str(level),parent,first,last,start,end,result,None,affixes,None))


def pull_windows(db, fight, base):
    windows = fight.get("dungeonPulls") or []
    if not windows:
        return  # 保留事实写入器依据交战空档识别的波次。
    db.execute("DELETE FROM wave")
    db.execute("UPDATE fact SET wave=0")
    for i, pull in enumerate(sorted(windows,key=lambda p:p["startTime"]),1):
        start = max(fight["startTime"], pull["startTime"]) + base
        end = min(fight["endTime"], pull["endTime"]) + base
        first,last = db.execute("SELECT MIN(line),MAX(line) FROM fact WHERE ms BETWEEN ? AND ?",(start,end)).fetchone()
        if first is None:
            continue
        if pull["encounterID"]:
            boss = fight["id"] + i
            activity(db,boss,"首领",pull["encounterID"],pull["name"],fight["difficulty"],fight["id"],
                     first,last,start,end,"击杀" if pull["kill"] else "未击杀")
            db.execute("UPDATE fact SET boss=?,wave=0 WHERE ms BETWEEN ? AND ?",(boss,start,end))
        else:
            db.execute("INSERT INTO wave VALUES (?,?,?,?,?,?)",(i,fight["id"],first,last,start,end))
            db.execute("UPDATE fact SET wave=? WHERE boss=0 AND ms BETWEEN ? AND ?",(i,start,end))
    db.execute("UPDATE opportunity SET (boss,wave)=(SELECT boss,wave FROM fact WHERE fact.line=opportunity.line)")


def wcl_integer(value):
    return value if type(value) is int and 0 < value < 2**32 else 0


def wcl_coordinates(event):
    map_id = wcl_integer(event.get("mapID"))
    if not map_id:
        return None
    x, y = event.get("x"), event.get("y")
    limit = sys.float_info.max
    if any(type(value) not in (int, float) or not -limit <= value <= limit for value in (x, y)):
        return None
    facing = event.get("facing")
    world_facing = ((-facing / 100.0 - math.pi / 2) % math.tau
                    if type(facing) in (int, float) and -limit <= facing <= limit else None)
    return map_id, y / 100.0, -x / 100.0, world_facing


def combatant_profile(event):
    fields = {field:(field,) for field in ("strength", "agility", "stamina", "armor", "avoidance", "speed", "mastery")}
    fields.update(intellect=("intellect", "intelligence"), leech=("leech", "lifesteal"),
                  crit=("critMelee", "critSpell", "critRanged", "crit"), haste=("hasteMelee", "hasteSpell", "hasteRanged", "haste"),
                  versatility=("versatilityDamageDone", "versatility", "versa"))
    stats = {}
    for field, keys in fields.items():
        for key in keys:
            value = event.get(key)
            if type(value) in (int, float) and -2**32 < value < 2**32 and math.isfinite(value):
                stats[field] = value
                break
    gear = []
    raw_items = event.get("gear")
    for slot, item in enumerate(raw_items if isinstance(raw_items, list) else []):
        if not isinstance(item, dict) or not wcl_integer(item.get("id")):
            continue
        gems = item.get("gems")
        gear.append(dict(id=item["id"], slot=item.get("slot", slot), itemLevel=wcl_integer(item.get("itemLevel")),
            enchants=[item[key] for key in ("permanentEnchant", "temporaryEnchant", "onUseEnchant") if wcl_integer(item.get(key))],
            gems=[gem["id"] for gem in (gems if isinstance(gems, list) else []) if isinstance(gem, dict) and wcl_integer(gem.get("id"))]))
    return {key: value for key, value in (("stats", stats), ("gear", gear),
                                          ("item_level", wcl_integer(event.get("itemLevel") or event.get("itemlevel")))) if value}


def build(db, raw, fight, stream):
    db.executescript(combat_log_index.SCHEMA)
    db.execute("CREATE TABLE wcl_event(line INTEGER PRIMARY KEY,payload BLOB)")
    writer = facts.FactWriter(db)
    master = raw["masterData"]
    actors = {a["id"]:a for a in master["actors"]}
    abilities = {s["gameID"]:s["name"] for s in master["abilities"]}
    def unit(ident, instance=None):
        a = actors.get(ident) or {}
        family = {"Player":"Player","NPC":"Creature","Pet":"Pet"}.get(a.get("type"),"Unknown")
        if a.get("petOwner"):
            family = "Pet"
        if family == "Player":
            guid = f"Player-WCL-{raw['code']}-{ident}"
        else:
            guid = f"{family}-0-0-0-0-{a.get('gameID') or 0}-{ident or 0}.{instance or 1}"
        return guid, a.get("name") or "未知单位"

    db.execute("CREATE TABLE wcl_class(guid TEXT PRIMARY KEY, class_name TEXT)")
    db.executemany("INSERT OR IGNORE INTO wcl_class VALUES (?,?)", (
        (unit(a["id"])[0], a["subType"]) for a in actors.values() if a.get("type") == "Player" and a.get("subType")))
    db.execute("CREATE TABLE wcl_icon(spell INTEGER PRIMARY KEY, icon TEXT)")
    db.executemany("INSERT OR IGNORE INTO wcl_icon VALUES (?,?)", (
        (s["gameID"], s["icon"]) for s in master["abilities"] if s.get("icon")))
    kind = "钥匙" if fight["dungeon"] else "首领"
    active = {kind:(fight["id"],)}
    session = {"advanced":False,"format":"WCL"}
    last = 0
    for e in stream:
        typ = e["type"]
        src, source = unit(e.get("sourceID"),e.get("sourceInstance"))
        dst, target = unit(e.get("targetID"),e.get("targetInstance"))
        if typ == "combatantinfo":
            tree = e.get("talentTree")
            entries = [[t["id"], t["rank"], wcl_integer(t.get("nodeID")), wcl_integer(t.get("spellID"))]
                       for t in (tree if isinstance(tree, list) else [])
                       if isinstance(t, dict) and wcl_integer(t.get("id")) and type(t.get("rank")) is int and 0 < t["rank"] < 256]
            profile = combatant_profile(e)
            if src.startswith("Player-") and (isinstance(tree, list) or profile):
                writer.record_build(1, src, last+1, wcl_integer(e.get("specID")), entries, profile)
            if e.get("specID") in writer.known_specs:
                writer.specs[src] = e["specID"]
            continue
        sid = e.get("abilityGameID",0)
        if typ not in KINDS or e.get("fake") or (typ == "cast" and sid == 1):
            continue
        event_kind = KINDS[typ]
        if typ == "damage" and sid == 1:
            event_kind = "SWING_DAMAGE"
        elif typ in ("damage","heal") and e.get("tick"):
            event_kind = "SPELL_PERIODIC_" + typ.upper()
        row = [event_kind,src,source,"","",dst,target,"","",str(sid),abilities.get(sid,str(sid)),""]
        if typ in ("interrupt","dispel"):
            extra = e.get("extraAbilityGameID") or 0
            row.extend([str(extra),abilities.get(extra,str(extra))])
        elif "buff" in typ:
            row.extend(["DEBUFF" if "debuff" in typ else "BUFF",str(e.get("stack",1))])
        owner = (actors.get(e.get("sourceID")) or {}).get("petOwner")
        if owner:
            owner_guid, owner_name = unit(owner)
            writer.actor(owner_guid,owner_name)
            writer.owners[src] = owner_guid
        last += 1
        ms = raw["startTime"] + e["timestamp"]
        hp, maximum = e.get("hitPoints"),e.get("maxHitPoints")
        valid_hp = maximum and hp is not None and 0 <= hp <= maximum and e.get("resourceActor") in (1,2)
        target_hp = valid_hp and e["resourceActor"] == 2
        measured = (e.get("amount"), e.get("overheal",0) if typ=="heal" else e.get("overkill",0),
                    hp if target_hp else None,maximum if target_hp else None)
        payload = json.dumps(e,ensure_ascii=False,separators=(",",":")).encode()
        writer.write(row,last,ms,0,len(payload),active,session,measured=measured)
        writer.auras.observe(writer,1,row,last,ms)
        if valid_hp:
            actor = writer.actors[src if e["resourceActor"] == 1 else dst]
            coordinates = wcl_coordinates(e)
            if coordinates is None:
                db.execute("INSERT INTO replay_hp VALUES (?,?,?,?,?)", (last, actor, ms, hp, maximum))
            else:
                map_id, x, y, facing = coordinates
                db.execute("INSERT INTO sample VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                           (last, actor, ms, hp, maximum, map_id, x, y, None, None, None, facing))
        db.execute("INSERT INTO wcl_event VALUES (?,?)",(last,zlib.compress(payload,1)))
    if not last:
        raise wcl.WclError("这场战斗没有可读取的事件。")
    writer.finish_wave()
    base = raw["startTime"]
    result = ("已完成" if fight["dungeon"] else "击杀") if fight["kill"] else ("未完成" if fight["dungeon"] else "未击杀")
    activity(db,fight["id"],kind,fight["encounterID"],fight["label"],
             (fight["keystoneLevel"] or "未知") if fight["dungeon"] else fight["difficulty"],0,
             1,last,base+fight["startTime"],base+fight["endTime"],result if fight["kill"] is not None else "结果未知",
             ",".join(map(str,fight.get("keystoneAffixes") or [])))
    if fight["dungeon"]:
        pull_windows(db,fight,base)
    db.executescript(facts.INDEXES + combat_replay_state.INDEXES)
    fights = db.cursor()
    fights.row_factory = sqlite3.Row
    combat_replay_activity.index_damage(db, fights.execute("SELECT * FROM fight"))


def index_key(user, binding, code, fid):
    account = binding.wcl_id if binding else None
    return uuid.uuid5(uuid.NAMESPACE_URL,f"lmonitor/wcl/1/{user.pk}/{account}/{code}/{fid}")


def current(path):
    try:
        if path.stat().st_mtime <= time.time() - TTL:
            return False
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as db:
            return db.execute("PRAGMA user_version").fetchone()[0] == INDEX_REVISION
    except (FileNotFoundError, sqlite3.DatabaseError):
        return False


# 每个进程最多两个后台构建，不排无界队列。跨进程仍用原有单场文件锁。
_build_slots = threading.BoundedSemaphore(2)


def _build_replay_index(guard, key, binding, code, fid, user_id, job):
    scope = f"wcl-index:{key}"
    failure = (503, "建立战斗索引失败，请稍后重新读取。")
    try:
        with combat_loading.share(scope):
            write_index(SimpleNamespace(pk=user_id), binding, code, fid, folder() / f"{key}.sqlite3")
            cache.set(f"wcl-view:{key}", True, 30)
    except wcl.WclError as exc:
        failure = (exc.status, str(exc))
    else:
        failure = None
    finally:
        if failure:
            combat_loading.set_shared(job, failure)
        guard.close()
        _build_slots.release()
        connections.close_all()


def prepare_replay_index(user, binding, code, fid, token):
    """浏览器续读仅尝试一次非阻塞加锁，后台构建持锁直到原子发布或记录错误。"""
    key = index_key(user, binding, code, fid)
    path = folder() / f"{key}.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    scope = f"wcl-index:{key}"
    watcher = f"{scope}:wait:{token}"
    guard = path.with_suffix(".lock").open("ab")
    try:
        acquired = locks.lock(guard, locks.LOCK_EX | locks.LOCK_NB)
        if current(path):
            return key
        previous = combat_loading.get_shared(watcher)
        failure = previous and combat_loading.get_shared(previous)
        if failure:
            status, reason = failure
            error = wcl.WclError(reason)
            error.status = status
            raise error
        if acquired:
            if not _build_slots.acquire(blocking=False):
                raise IndexBuilding("正在等待空闲的战斗索引构建位置。")
            try:
                os.utime(guard.name, None)
                job = f"{scope}:result:{uuid.uuid4().hex}"
                combat_loading.set_shared(scope + ":job", job)
                combat_loading.set_shared(watcher, job)
                threading.Thread(target=_build_replay_index, name="wcl-replay-index", daemon=True,
                                 args=(guard, key, binding, code, fid, user.pk, job)).start()
                guard = None  # 已交由构建线程关闭
            finally:
                if guard is not None:
                    _build_slots.release()
        elif job := combat_loading.get_shared(scope + ":job"):
            combat_loading.set_shared(watcher, job)
        stage = combat_loading.get_shared(scope) or "正在准备本场战斗的事件索引…"
        combat_loading.message(stage)
        raise IndexBuilding(stage)
    finally:
        if guard is not None:
            guard.close()


def materialize(user, binding, code, fid):
    key = index_key(user, binding, code, fid)
    root = folder()
    root.mkdir(parents=True,exist_ok=True)
    path = root / f"{key}.sqlite3"
    if current(path):
        return key
    scope = f"wcl-index:{key}"
    with path.with_suffix(".lock").open("ab") as guard:
        deadline = time.monotonic() + LOCK_WAIT_SECONDS
        while True:
            if current(path):
                cache.set(f"wcl-view:{key}", True, 30)
                combat_loading.message("事件索引已就绪，正在打开分析页面。")
                return key
            if locks.lock(guard, locks.LOCK_EX | locks.LOCK_NB):
                break
            shared = combat_loading.get_shared(scope)
            combat_loading.message(shared or "后台正在建立该场战斗的事件索引，完成后将自动打开。")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise IndexBuilding(shared or "后台正在建立该场战斗的事件索引，请稍候…")
            time.sleep(min(LOCK_POLL_SECONDS, remaining))
        if not current(path):
            with combat_loading.share(scope):
                os.utime(guard.name, None)
                write_index(user, binding, code, fid, path)
        else:
            combat_loading.message("事件索引已就绪，正在打开分析页面。")
        cache.set(f"wcl-view:{key}", True, 30)
    return key


def write_index(user, binding, code, fid, path):
    from botend.services.combat_wcl_catalog import summarize
    variables = dict(code=code,ids=[fid])
    combat_loading.message("正在读取本场战斗的角色和技能资料。")
    raw = read(binding,META,variables)
    if not raw.get("masterData"):
        raise wcl.WclError("当前报告的角色和技能资料暂不可用。")
    if not any(f["id"] == fid for f in raw.get("fights") or []):
        raise wcl.ReportUnavailable("当前报告中找不到所选战斗。")
    summarize([raw])
    fight = next(f for f in raw["fights"] if f["id"] == fid)
    with tempfile.NamedTemporaryFile(dir=path.parent,suffix=".partial",delete=False) as tmp:
        staging = Path(tmp.name)
    try:
        with closing(sqlite3.connect(staging)) as db:
            build(db,raw,fight,events(binding,variables,fight))
            meta = dict(user=user.pk, account=binding.wcl_id if binding else None, code=code, fight=fid, focus=fight["key"],
                        title=raw["title_label"], talent_revision=1, revision=str(uuid.uuid4()),
                        replay_damage_revision=combat_replay_activity.DAMAGE_REVISION)
            db.execute(f"PRAGMA user_version={INDEX_REVISION}")
            db.execute("CREATE TABLE wcl_source(meta TEXT)")
            db.execute("INSERT INTO wcl_source VALUES (?)",(json.dumps(meta),))
            db.commit()
        os.replace(staging,path)
    finally:
        staging.unlink(missing_ok=True)


# 日志库试播场次只共用只读索引。链接按登录用户派生，不复用私人渠道或普通索引的授权。
REPLAY_SAMPLE = ("hy79AR2q8Bx6wNZt", 78)


def replay_sample_path():
    return archive.directory(SimpleNamespace(pk="replay-samples"), create=False) / "ulatek-78.sqlite3"


def replay_sample_key(user):
    return uuid.uuid5(uuid.NAMESPACE_URL, f"lmonitor/replay-3d/{user.pk}/{REPLAY_SAMPLE[0]}/{REPLAY_SAMPLE[1]}")


def needs_access_check(key):
    return (folder() / f"{key}.sqlite3").is_file() and not cache.get(f"wcl-view:{key}")


def resolve(user, key):
    from botend.services import combat_ptr_samples as samples
    key = uuid.UUID(str(key))
    demo = key == replay_sample_key(user)
    catalog = {} if demo else samples.catalog(user)
    item = catalog.get(str(key))
    path = replay_sample_path() if demo else (samples.directory(user) if item else folder()) / f"{key}.sqlite3"
    if not path.is_file() or (not demo and not item and path.stat().st_mtime < time.time()-TTL):
        return None
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
        if (demo or item) and db.execute("PRAGMA user_version").fetchone()[0] != INDEX_REVISION:
            raise Http404
        meta = json.loads(db.execute("SELECT meta FROM wcl_source").fetchone()[0])
    if demo:
        if (meta["user"] != 0 or meta["account"] is not None or
                (meta["code"], meta["fight"]) != REPLAY_SAMPLE or meta.get("batch")):
            raise Http404
        meta["title"] = "乌拉特克 · 英雄击杀"
    elif meta["user"] != user.pk:
        raise Http404
    binding = None
    if meta["account"] is not None:
        binding = WclUserBinding.objects.filter(user=user,wcl_id=meta["account"]).first()
        if not binding:
            raise Http404
    if item:
        if (meta["revision"] != item["revision"] or meta["code"] != item["code"]
                or meta["account"] is not None or meta.get("batch") != samples.BATCH):
            raise Http404
        from botend.services.combat_wcl_catalog import DIFFICULTY
        meta["title"] = f"12.2 PTR · {DIFFICULTY[item['level']]} · 队 {item['fingerprint'][:6]}"
        meta["peer"] = next((dict(row, pk=other) for other, row in catalog.items()
                             if other != str(key) and row["boss"] == item["boss"] and row["level"] == item["level"]), None)
    if item or demo:
        # 只复用当前版本的成功复核，命中时不续期。
        permission = (f"combat-replay-public:{user.pk}:{meta['revision']}" if demo
                      else samples.visibility_key(user, item))
        if cache.get(permission) is not True:
            public = read(None, "query($code:String!){reportData{report(code:$code){code visibility}}}",
                          {"code": meta["code"]})
            if public.get("visibility") != "public" or public.get("code") != meta["code"]:
                raise Http404
            cache.set(permission, True, timeout=30)
    elif not cache.get(f"wcl-view:{key}"):
        read(binding,ACCESS,{"code":meta["code"]})
        cache.set(f"wcl-view:{key}",True,30)
    return SimpleNamespace(pk=key, published=meta["revision"], filename=meta["title"], digest=str(key),
                           wcl_source=meta, wcl_index=path, owner_id=None,
                           summary={"index_version":facts.VERSION,"sessions":[{"build":"WCL","format":"WCL","advanced":False}],
                                    "position_revision":3,"state_revision":1,"talent_revision":meta.get("talent_revision"),
                                    "replay_damage_revision":meta.get("replay_damage_revision")})

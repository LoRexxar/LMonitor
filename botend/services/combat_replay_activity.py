"""回放中的玩家施法和有效伤害，统一使用战斗起点与日志行边界。"""

import csv
import json
import re
import sqlite3
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import lru_cache, partial
from pathlib import Path

from django.core.cache import cache
from django.db.models import Q

from botend.journal_models import JournalEncounter, JournalState
from botend.models import MythicDungeonAbility, MythicDungeonEnemy, MythicDungeonSpell, WowSpellSnapshot, WowTalentNodeMetadata
from botend.services import combat_log_localization as localization
from botend.services.combat_replay_scene import primary_npcs
from botend.services.combat_log_facts import DAMAGE, HEAL, pull_catalog
from botend.services.site_image_assets import published_image_url
from botend.services.wow_skill_report_metadata import _tooltip_icon
from botend.templatetags.wow_tags import named_icon_source, wow_icon_oss_url
from botend.wow.talents.versioning import TalentVersionResolver

CHUNK_MS = 30000
CAST_WINDOW_MS = 15000
DAMAGE_REVISION = 2
_DAMAGE_KINDS = tuple(sorted(DAMAGE))
_DAMAGE_MARKERS = ",".join("?" for _ in _DAMAGE_KINDS)
_CAST_KINDS = "f.kind IN ('SPELL_CAST_SUCCESS','SPELL_CAST_START','SPELL_CAST_FAILED')"
_PULL = "CASE WHEN f.boss>0 THEN -f.boss ELSE f.wave END"


def _scope(fight):
    axis = "keystone" if fight["kind"] == "钥匙" else "boss"
    return f"f.{axis}=? AND f.line BETWEEN ? AND ?", (fight["id"], fight["start_line"], fight["end_line"])


def player_ids(db, report, fight):
    def collect():
        from botend.services.combat_log_visuals import CAST_KINDS, participants

        roster = participants(db, report, fight, active_only=True)
        scope, params = _scope(fight)
        kinds = sorted(DAMAGE | HEAL | set(CAST_KINDS))
        markers = ",".join("?" for _ in kinds)
        return {row[0] for row in db.execute(f"""
            SELECT a.id FROM json_each(?) r JOIN actor a ON a.guid=r.value
            UNION
            SELECT a.id FROM fact f JOIN actor a ON a.id=f.credited
            WHERE {scope} AND f.credited!=f.src AND a.family='Player'
            AND f.kind IN ({markers})""", (json.dumps(list(roster)), *params, *kinds))}

    return localization.cached(report, f"replay-players:{fight['id']}", collect)


def _pull_key(fight):
    return str(-fight["id"]) if fight["kind"] == "首领" else _PULL


def _known_boss_ids(npc_ids):
    return set(MythicDungeonEnemy.objects.filter(
        dungeon__data_version__is_active=True, is_active=True, is_boss=True, npc_id__in=npc_ids
    ).values_list("npc_id", flat=True))


def _fact_indexes(db):
    return {row[1] for row in db.execute("PRAGMA main.index_list('fact')")}


def _index_hint(indexes, name):
    return f"INDEXED BY {name}" if name in indexes else ""


def _actor_fact(indexes, axis, side, condition="", player_column="", *, keystone=False):
    player = (f"JOIN main.actor p ON p.id=f.{player_column} AND p.family='Player'"
              if player_column else "")
    key_scope = "AND f.keystone=:keystone" if keystone else ""
    # 先限定单位与行号。战斗范围只用于复核，避免优化器改扫整场 fact。
    return f"""EXISTS (SELECT 1 FROM fact f {_index_hint(indexes, f'fact_{side}_line')} {player}
        WHERE f.{side}=u.id AND f.line BETWEEN :lo AND :hi
        AND +f.{axis}=:fight {key_scope} {condition})"""


def _affiliation_evidence(db, fight, indexes, *, buffs):
    axis = "keystone" if fight["kind"] == "钥匙" else "boss"
    event = partial(_actor_fact, indexes, axis)
    bounds = dict(fight=fight["id"], lo=fight["start_line"], hi=fight["end_line"])
    damage = "AND f.kind IN (" + ",".join(f"'{kind}'" for kind in _DAMAGE_KINDS) + ")"
    heal = "f.kind IN (" + ",".join(f"'{kind}'" for kind in sorted(HEAL)) + ")"
    helped = f"({heal} OR f.aura_type='BUFF')" if buffs else heal
    received = (f"({heal} OR (f.aura_type='BUFF' AND f.kind IN "
                "('SPELL_AURA_APPLIED','SPELL_AURA_REFRESH','SPELL_AURA_APPLIED_DOSE')))"
                if buffs else heal)
    return db.execute(f"""
        WITH units AS MATERIALIZED (
            SELECT u.id,u.guid,
                   {event('src', 'AND f.src!=f.credited', 'credited')} owned,
                   ({event('src', damage, 'dst')} OR
                    {event('dst', damage, 'src')}) hostile
            FROM main.actor u WHERE u.family IN ('Creature','Vehicle')
            AND ({event('src')} OR {event('dst')} OR EXISTS (
                SELECT 1 FROM sample p WHERE p.actor=u.id AND p.line BETWEEN :lo AND :hi))
        )
        SELECT u.id,u.guid,u.owned,CASE WHEN NOT u.hostile THEN
            ({event('src', 'AND ' + helped, 'dst')} OR
             {event('dst', 'AND ' + received, 'src')})
            ELSE 0 END helpful,u.hostile FROM units u""", bounds)


def _boss_members(db, fight, lines):
    key = fight["kind"] == "钥匙"
    event = partial(_actor_fact, _fact_indexes(db), "boss", keystone=key)
    casts = event("src", "AND " + _CAST_KINDS)
    src = event("src")
    dst = event("dst")
    for pull, (lo, hi) in sorted(lines.items()):
        yield from db.execute(f"""
            SELECT :pull pull,u.id,u.guid,a.name,u.name original,{casts} casts
            FROM main.actor u JOIN actor a ON a.id=u.id
            WHERE u.family IN ('Creature','Vehicle') AND ({src} OR {dst})
            ORDER BY u.id""", dict(pull=pull, fight=-pull, lo=lo, hi=hi, keystone=fight["id"]))


def unit_affiliation(db, report, fight):
    """从事件事实读取友方归属，并保留首领战的召唤关系。"""
    def resolve():
        scope, params = _scope(fight)
        indexes = _fact_indexes(db)
        axis = "key" if fight["kind"] == "钥匙" else "boss"
        hint = _index_hint(indexes, f"fact_{axis}_time")
        edges = list(db.execute(f"""
            SELECT DISTINCT {_pull_key(fight)} pull,f.src,f.dst,s.family
            FROM fact f {hint} JOIN main.actor s ON s.id=f.src JOIN main.actor d ON d.id=f.dst
            WHERE {scope} AND f.kind='SPELL_SUMMON'
            AND d.family IN ('Creature','Vehicle','Pet')""", params))
        evidence = list(_affiliation_evidence(db, fight, indexes, buffs=report.summary.get("state_revision")))
        npcs = {ident: localization.npc_id(guid) for ident, guid, *_ in evidence}

        known_bosses = _known_boss_ids(set(npcs.values()) - {0})
        boss_actors = {ident for ident, npc in npcs.items() if npc in known_bosses}
        hostile_npcs = {npcs[ident] for ident, _, _, _, hostile in evidence if hostile}
        peers = defaultdict(set)
        for ident, npc in npcs.items():
            if npc and npc not in hostile_npcs and npc not in known_bosses:
                peers[npc].add(ident)

        owned = {ident for ident, _, credited, _, _ in evidence if credited}
        inferred = {ident for ident, _, _, helpful, hostile in evidence if helpful and not hostile}
        children = defaultdict(set)
        for _, src, dst, family in edges:
            children[src].add(dst)
            if family in ("Player", "Pet"):
                owned.add(dst)

        def spread(seeds):
            found = seeds - boss_actors
            pending = list(found)
            expanded = set()
            while pending:
                ident = pending.pop()
                new = children[ident] - found - boss_actors
                npc = npcs.get(ident)
                if npc in peers and npc not in expanded:
                    new.update(peers[npc] - found)
                    expanded.add(npc)
                found.update(new)
                pending.extend(new)
            return found

        owned = spread(owned)
        friendly = spread(owned | inferred)
        summons = defaultdict(set)
        for pull, src, dst, family in edges:
            if pull < 0 and family in ("Creature", "Vehicle") and src not in friendly and dst not in friendly:
                summons[pull].add(dst)
        return owned, friendly, dict(summons)

    return localization.cached(report, f"replay-affiliation-v2:{fight['id']}", resolve, persistent=True)


def _boss_health(db, report, ids, lines):
    tables = ["sample"]
    if report.summary.get("state_revision"):
        tables.append("replay_hp")
    queries = [f"""SELECT h.actor,h.hp,h.maximum FROM json_each(?) a
        JOIN {table} h ON h.actor=a.value
        WHERE h.line BETWEEN ? AND ? AND h.maximum>0 AND h.hp BETWEEN 0 AND h.maximum"""
        for table in tables]
    return {actor: (maximum, spread) for actor, maximum, spread in db.execute(f"""
        SELECT actor,MAX(maximum),MAX(100.0*hp/maximum)-MIN(100.0*hp/maximum)
        FROM ({' UNION ALL '.join(queries)}) GROUP BY actor""",
        (json.dumps(ids), *lines) * len(tables))}


def _boss_catalog(db, report, fight):
    if fight["kind"] not in ("钥匙", "首领"):
        return {}, {}

    def resolve():
        names = defaultdict(set)
        primary_by_pull = {}
        ptr_adds = {
            53540: {271787, 271477, 278925, 273091}, 53543: {270849, 270850, 278712},
            53544: {274620, 274665, 275204, 277657}, 53545: {275579, 275580, 276021},
            53546: {275381, 276012, 277002, 279109}, 53549: {265256, 268245},
        }
        adds_by_pull = {}
        by_encounter = defaultdict(list)
        lines = {}
        for fid, eid, name, original, start, end in db.execute("""
            SELECT f.id,f.game_id,f.name,r.name,f.start_line,f.end_line FROM fight f JOIN main.fight r ON r.id=f.id
            WHERE f.kind='首领' AND (f.id=? OR f.parent=?)""", (fight["id"],fight["id"])):
            if localization.number(eid) in localization.PTR_PRIMARY:
                primary_by_pull[-fid] = (localization.PTR_PRIMARY[localization.number(eid)],)
                adds_by_pull[-fid] = ptr_adds.get(localization.number(eid), ())
            else:
                primary_by_pull[-fid] = primary_npcs(eid)
            names[-fid].update(n.casefold() for n in (name,original) if n)
            by_encounter[localization.canonical_encounter_id(eid)].append(-fid)
            lines[-fid] = start, end
        members = list(_boss_members(db, fight, lines))
        if not members:
            return {}, {}
        known = _known_boss_ids({localization.npc_id(r["guid"]) for r in members} - {0})
        journal_names = defaultdict(set)
        if by_encounter:
            release = JournalState.objects.filter(pk="wow-zhCN").values_list("active_release_id",flat=True).first()
            if release:
                for payload in JournalEncounter.objects.filter(
                    instance__release_id=release, payload__dungeon_encounter_id__in=list(by_encounter)
                ).values_list("payload",flat=True):
                    for pull in by_encounter[localization.number(payload["dungeon_encounter_id"])]:
                        journal_names[pull].update(c["name"].casefold() for c in payload.get("creatures",[]) if c.get("name"))

        owned, friendly, summoned = unit_affiliation(db, report, fight)
        candidates = defaultdict(list)
        instances = defaultdict(Counter)
        for row in members:
            pull, ident = row["pull"], row["id"]
            if ident in owned:
                continue
            npc = localization.npc_id(row["guid"])
            labels = {n.casefold() for n in (row["name"],row["original"]) if n}
            named = npc in primary_by_pull[pull] or bool(labels & names[pull])
            listed = npc in known or named or npc in adds_by_pull.get(pull, ()) or bool(labels & journal_names[pull])
            if ident in friendly and not listed:
                continue
            if npc:
                instances[pull][npc] += 1
            if listed or (row["casts"] and ident in summoned.get(pull, ())):
                candidates[pull].append((row, npc, named, listed))

        roster, groups = {}, {}
        for pull, rows in candidates.items():
            health = _boss_health(db, report, [r["id"] for r, *_ in rows], lines[pull])
            largest = max((maximum for maximum, _ in health.values()), default=0)
            singletons = []
            primary = []
            for row, npc, named, _ in rows:
                ident = row["id"]
                if instances[pull][npc] >= 2 or ident in summoned.get(pull, ()):
                    continue
                singletons.append((ident, named))
                maximum, spread = health.get(ident, (0, 0))
                if npc in known or named or (maximum >= largest * 0.25 and spread >= 1):
                    primary.append(ident)
            confirmed = [row["id"] for row, npc, *_ in rows if npc in primary_by_pull[pull]]
            if confirmed:
                primary = confirmed
            if not primary:
                fallback = singletons or [(r["id"], named) for r, _, named, _ in rows]
                primary = [max(fallback, key=lambda item: (health.get(item[0], (0, 0))[0], item[1]))[0]]
            adds = [r["id"] for r, _, _, _ in sorted(rows, key=lambda item: (item[0]["name"], item[0]["id"]))
                    if r["id"] not in primary and r["id"] not in friendly and r["casts"]]
            roster[pull] = {"primary": primary, "summons": adds}
            # 首领对比还需要冒险手册中没有施法的候选单位的血量。
            groups[pull] = [r["id"] for r, _, _, listed in rows
                            if r["id"] in primary or r["id"] in adds or (listed and r["id"] not in friendly)]
        return roster, groups

    return localization.cached(report, f"boss-roster-v8:{fight['id']}", resolve, persistent=True)


def boss_roster(db, report, fight):
    return _boss_catalog(db, report, fight)[0]


def boss_groups(db, report, fight):
    """保留按场次读取首领单位 ID 列表的接口。"""
    return _boss_catalog(db, report, fight)[1]


def _cast_spell_query(fight, bosses, joins=""):
    scope, params = _scope(fight)
    actors = "s.family='Player'"
    if bosses:
        actors += f""" OR ({_pull_key(fight)},f.src) IN (
            SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]') FROM json_each(?)
        )"""
        params = (*params,json.dumps([(pull,actor) for pull,group in bosses.items() for actor in group]))
    return f"FROM fact f JOIN actor s ON s.id=f.src {joins} WHERE {scope} AND ({actors}) AND {_CAST_KINDS}", params


def cast_icons(db, fight, bosses, source_icons=None):
    source, params = _cast_spell_query(fight, bosses)
    ids = {int(s) for s, in db.execute("SELECT DISTINCT f.spell "+source, params)
           if s and len(s) <= 10 and s.isascii() and s.isdecimal() and 0 < int(s) <= 2147483647}
    return spell_icons(ids, source_icons)


@lru_cache(maxsize=2)
def _file_icon_names(path, revision):
    # A current build can refresh its CSV in place.
    with path.open(encoding='utf-8-sig') as source:
        return {row['FileDataID']: row['IconName'] for row in csv.DictReader(source)
                if re.fullmatch(r'[A-Za-z0-9_-]{1,160}', row['IconName'] or '')}


def _spell_files(rows):
    result = {}
    for row in rows:
        if row["DifficultyID"] == "0":
            fid = localization.number(row["SpellIconFileDataID"]) or localization.number(row["ActiveIconFileDataID"])
            if fid:
                result[localization.number(row["SpellID"])] = str(fid)
    return result


@lru_cache(maxsize=2)
def _installed_spell_files(path, revision):
    with path.open(encoding="utf-8-sig") as source:
        return _spell_files(csv.DictReader(source))


def _game_icons(ids, files):
    path = Path(__file__).resolve().parents[1] / "data" / "combat_spell_icons.sqlite3"
    if not ids or not path.is_file():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        return list(db.execute("""
            SELECT CAST(request.key AS INTEGER), icon.file_id, icon.name FROM json_each(?) request
            LEFT JOIN spell ON spell.id=CAST(request.key AS INTEGER)
            JOIN icon ON icon.file_id=COALESCE(request.value, spell.file_id)""",
            (json.dumps({sid: files.get(sid) for sid in ids}),)))


def published_spell_icon(value):
    url = wow_icon_oss_url(value)
    if url or not value:
        return url
    match = re.fullmatch(r"https://(?:wow\.zamimg\.com/images/wow/icons|oss\.wowdaily\.cn/wow_icons_oss)/(?:small|medium|large)/([\w-]+)\.jpg", value)
    name = match[1] if match else value
    if named_icon_source(name):
        for size in ("small", "medium", "large"):
            if url := wow_icon_oss_url(name, size):
                return url
    return ""


# 12.1.5.70961: observed spells absent from the packaged 12.1.0 index.
# Exact SpellMisc FileDataID and released OSS key; no runtime source fallback.
_COMBAT_ICON_SUPPLEMENT = {
    1235110: (7548904, "wow_icons_oss/small/inv_12_profession_alchemy_flask_sindoreipotion_white-.jpg"),
    1235111: (7548903, "wow_icons_oss/small/inv_12_profession_alchemy_flask_sindoreipotion_red--.jpg"),
    1295939: (8026694, "site-images/v1/28b9460fa1667107b9155c336b4e6f4cb1e322b0b6ca3aa4e8cbac87b5b66075.jpg"),
    1309766: (135891, "wow_icons_oss/small/spell_holy_crusaderstrike.jpg"),
    1309782: (135891, "wow_icons_oss/small/spell_holy_crusaderstrike.jpg"),
    1309909: (8268562, "wow_icons_oss/small/8268562.jpg"),
    1310088: (8268560, "wow_icons_oss/small/8268560.jpg"),
    1310414: (8268563, "wow_icons_oss/small/8268563.jpg"),
    1315094: (4549175, "wow_icons_oss/small/inv_10_inscription2_repcontracts_trade_archaeology_apexisscroll_uprez_color1.jpg"),
    1315099: (4549177, "wow_icons_oss/small/inv_10_inscription2_repcontracts_trade_archaeology_apexisscroll_uprez_color3.jpg"),
    1315100: (4549174, "wow_icons_oss/small/inv_10_inscription2_repcontracts_trade_archaeology_apexisscroll_uprez.jpg"),
    1315101: (4549176, "wow_icons_oss/small/inv_10_inscription2_repcontracts_trade_archaeology_apexisscroll_uprez_color2.jpg"),
    1319011: (3565719, "wow_icons_oss/small/ability_revendreth_hunter.jpg"),
    1319015: (3565719, "wow_icons_oss/small/ability_revendreth_hunter.jpg"),
    1319016: (3565719, "wow_icons_oss/small/ability_revendreth_hunter.jpg"),
}


def spell_icons(spell_ids, source_icons=None):
    """批量查找当前页实际出现的技能，沿用回放的图标资源。"""
    ids = {localization.number(s) for s in spell_ids} - {0}
    result, files, mirrored_files = {}, {}, {}

    def add(sid, icon):
        if sid in result or not isinstance(icon, str) or not icon:
            return
        file_icon = re.fullmatch(r'https://assets-ng\.maxroll\.gg/wow/icons/([1-9][0-9]{0,9})\.webp', icon)
        if file_icon:
            files.setdefault(sid, file_icon[1])
            if mapped := published_image_url(icon):
                mirrored_files.setdefault(sid, mapped)
        elif mapped := published_spell_icon(icon):
            result[sid] = mapped

    for sid in ids:
        add(sid, (source_icons or {}).get(sid))
        if sid in mirrored_files:
            result[sid] = mirrored_files[sid]
    if ids == result.keys():
        return result

    for sid, icon in WowSpellSnapshot.objects.filter(branch="wow",spell_id__in=ids).exclude(icon="").order_by(
            "-updated_at","pk").values_list("spell_id","icon"):
        add(sid, icon)
    for sid, icon in WowTalentNodeMetadata.all_objects.filter(
            reference_id__in=ids-result.keys(), localization_only=True, name_kind="spell",
            talent_version__branch="retail"
    ).exclude(icon="").order_by("-last_updated", "pk").values_list("reference_id","icon"):
        add(sid, icon)
    missing = ids-result.keys()
    for sid, display, icon in WowTalentNodeMetadata.objects.filter(
            Q(display_spell_id__in=missing) | Q(spell_id__in=missing), talent_version__branch="retail"
    ).exclude(icon="").order_by("-talent_version__is_active","-talent_version_id","pk").values_list(
            "spell_id","display_spell_id","icon"):
        for key in (display, sid):
            if key in missing:
                add(key, icon)
    for sid, icon, url in MythicDungeonSpell.objects.filter(
            spell_id__in=ids-result.keys(), is_active=True, data_version__is_active=True
    ).values_list("spell_id", "icon_name", "icon_url"):
        add(sid, url)
        add(sid, icon)
    for sid, url in MythicDungeonAbility.objects.filter(
            spell_id__in=ids-result.keys(), enemy__dungeon__data_version__is_active=True, is_active=True
    ).exclude(icon_url="").values_list("spell_id", "icon_url"):
        add(sid, url)
    unresolved = ids - result.keys()
    if unresolved:
        version = TalentVersionResolver.get_default()
        if version and version.source_dir:
            folder = Path(version.source_dir)
            try:
                path = folder / 'file_data_icon_cache.csv'
                st = path.stat()
                names = _file_icon_names(path, (st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size))
            except (OSError, KeyError, UnicodeError, csv.Error):
                names = {}
            try:
                path = folder / "SpellMisc.csv"
                st = path.stat()
                spell_files = _installed_spell_files(path, (st.st_ino, st.st_mtime_ns, st.st_size))
            except (OSError, KeyError, UnicodeError, csv.Error):
                spell_files = {}
            for sid in unresolved:
                add(sid, names.get(files.get(sid) or spell_files.get(sid)))
        for sid, file_id, name in _game_icons(unresolved - result.keys(), files):
            add(sid, name)
            if sid not in result:
                for source in (f"https://assets-ng.maxroll.gg/wow/icons/{file_id}.webp",
                               f"https://assets-ng.maxroll.gg/wow/icons/sprites/{file_id}.webp",
                               f"https://static.icy-veins.com/wp/static/icydb/wow/icons/{file_id}.webp",
                               f"/portal/adventure-journal/art/{file_id}/?v=2",
                               f"https://oss.wowdaily.cn/wow_icons_oss/small/{file_id}.jpg"):
                    if url := published_image_url(source):
                        result[sid] = url
                        break
    for sid in ids - result.keys() - mirrored_files.keys():
        supplement = _COMBAT_ICON_SUPPLEMENT.get(sid)
        if supplement and (sid not in files or str(supplement[0]) == str(files[sid])):
            add(sid, "https://oss.wowdaily.cn/" + supplement[1])
    keys = {f"combat-spell-image:v1:{sid}": sid for sid in ids - result.keys() - mirrored_files.keys()}
    if keys:
        for key, url in cache.get_many(keys).items():
            add(keys[key], url)
    return mirrored_files | result


_tooltip_workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix="combat-icons")


def lookup_report_icons(db, ids):
    """仅为已授权日志实际记录的技能补查名称，图片仍取自本站发布清单。"""
    marks = ",".join("?" for _ in ids)
    recorded = [int(row[0]) for row in db.execute(
        f"SELECT id FROM main.ability WHERE id IN ({marks})", list(map(str, ids)))]
    keys = {f"combat-spell-image:v1:{sid}": sid for sid in recorded}
    found = {keys[k]: url for k, url in cache.get_many(keys).items()}
    missing = [sid for sid in recorded if sid not in found]
    fresh = dict(zip(missing, _tooltip_workers.map(lookup_tooltip_icon, missing)))
    cache.set_many({f"combat-spell-image:v1:{sid}": url for sid, url in fresh.items() if url}, 7 * 86400)
    return found | fresh


def lookup_tooltip_icon(sid):
    return published_spell_icon(_tooltip_icon("wow", sid))


def missing_cast_icon(db, fight, sid, bosses):
    source, params = _cast_spell_query(fight, bosses)
    if not db.execute("SELECT 1 "+source+" AND f.spell=? LIMIT 1", (*params,str(sid))).fetchone():
        return ""
    return lookup_tooltip_icon(sid)


def _damage_rows(db, fight, start, end, interval):
    scope, params = _scope(fight)
    # 钥匙里正数为小怪波次，负数为首领交战，0 只计入整场。
    join = ""
    pull = "0"
    if fight["kind"] == "钥匙":
        join = """LEFT JOIN wave w ON w.id=f.wave AND w.keystone=f.keystone
                  AND f.line BETWEEN w.first_line AND w.last_line AND f.ms BETWEEN w.start_ms AND w.end_ms
                  LEFT JOIN fight b ON b.id=f.boss AND b.parent=f.keystone
                  AND f.line BETWEEN b.start_line AND b.end_line AND f.ms>=b.start_ms
                  AND (b.end_ms IS NULL OR f.ms<=b.end_ms)"""
        pull = "COALESCE(-b.id,w.id,0)"
    return db.execute(
        f"""SELECT (f.ms-?)/? tick,f.credited,COALESCE(SUM(f.amount),0),COUNT(*)-COUNT(f.amount),{pull} pull_id
        FROM fact f JOIN actor owner ON owner.id=f.credited {join}
        WHERE {scope} AND f.ms BETWEEN ? AND ? AND owner.family='Player'
        AND f.kind IN ({_DAMAGE_MARKERS})
        GROUP BY tick,f.credited,pull_id ORDER BY tick,f.credited,pull_id""",
        (fight["start_ms"], interval, *params, start, end, *_DAMAGE_KINDS),
    )


def index_damage(db, fights):
    db.execute("""CREATE TABLE replay_damage(
        fight INTEGER,bucket INTEGER,actor INTEGER,amount INTEGER,unknown INTEGER,pull INTEGER,
        PRIMARY KEY(fight,bucket,actor,pull)) WITHOUT ROWID""")
    for fight in fights:
        if fight["start_ms"] is None:
            continue
        end = fight["end_ms"] if fight["end_ms"] is not None else 2**63-1
        rows = _damage_rows(db, fight, fight["start_ms"], end, CHUNK_MS)
        db.executemany("INSERT INTO replay_damage VALUES(?,?,?,?,?,?)", ((fight["id"], *r) for r in rows))


def checkpoints(db, fight, end, revision):
    if revision == DAMAGE_REVISION:
        rows = db.execute("SELECT bucket,actor,amount,unknown,pull FROM replay_damage WHERE fight=? ORDER BY bucket,actor,pull",
                          (fight["id"],))
    else:
        rows = _damage_rows(db, fight, fight["start_ms"], end, CHUNK_MS)
    return [tuple(row) for row in rows]


def pulls(db, fight, end, players):
    scope, params = _scope(fight)
    result = []
    for pull in pull_catalog(db, dict(fight, end_ms=end)):
        actors = [row[0] for row in db.execute(
            f"""SELECT DISTINCT a.id FROM fact f
            JOIN actor a ON a.id IN (f.src,f.dst,f.credited) AND a.family='Player'
            WHERE {scope} AND f.ms BETWEEN ? AND ? AND f.line BETWEEN ? AND ?
            ORDER BY a.id""",
            (*params, pull["start_ms"], pull["end_ms"], pull["first_line"], pull["last_line"]),
        ) if row[0] in players]
        summary = {key: pull[key] for key in ("id", "t", "end", "label", "caption")}
        summary["actors"] = actors
        result.append(summary)
    return sorted(result, key=lambda p:p["t"])


def read_casts(db, fight, start, end, bosses):
    origin = fight["start_ms"]
    joins = "JOIN ability a ON a.id=f.spell LEFT JOIN actor d ON d.id=f.dst"
    source, params = _cast_spell_query(fight, bosses, joins)
    rows = db.execute(
        f"""SELECT f.ms-? t,f.line,f.src actor,f.kind,f.spell spell_id,a.name spell,d.name target
        {source}
        AND f.ms BETWEEN ? AND ?
        ORDER BY f.ms,f.line""",
        (origin, *params, start, end),
    )
    return [dict(r) for r in rows]


def read_chunk(db, fight, start, end, bosses):
    return {
        "casts": read_casts(db, fight, max(fight["start_ms"], start-CAST_WINDOW_MS), end, bosses),
        "damage": [tuple(r) for r in _damage_rows(db, fight, start, end, 1)],
    }

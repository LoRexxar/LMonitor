"""战斗分析共用的参战身份、技能图标与天赋快照读视图。"""

import csv
import json
import logging
import re
import sqlite3
import zlib
from contextlib import ExitStack, closing, contextmanager
from itertools import chain
from math import isfinite
from zipfile import BadZipFile

from django.db import DatabaseError, transaction
from django.db.models import Case, IntegerField, Q, Value, When

from botend.constants.wow import CLASS_CN, specialization_catalog
from botend.models import WowTalentNodeMetadata, WowTalentVersion
from botend.services import combat_log_archive as archive
from botend.services import combat_log_localization as localization
from botend.services.combat_log_facts import DAMAGE, GEAR_SLOTS, HEAL, combatant_profile
from botend.services.combat_log_index import iter_lines
from botend.services.content_image_display import display_image_url
from botend.services.combat_replay_activity import published_spell_icon, spell_icons
from botend.services.wow_item_display import load_enchantment_catalog, load_item_display_metadata
from botend.templatetags.wow_tags import wow_icon_oss_url
from botend.wow.talents.metadata import TalentMetadataProvider, apply_choice_display, project_selected_slots
from botend.wow.talents.render import build_talent_render_model
from botend.wow.talents.versioning import TalentVersionResolver

SPECS = {s["spec_id"]: s for s in specialization_catalog()}
logger = logging.getLogger(__name__)
CAST_KINDS = ("SPELL_CAST_SUCCESS", "SPELL_CAST_START", "SPELL_CAST_FAILED", "SPELL_INTERRUPT", "SPELL_DISPEL")
PROFILE_SCAN_LINES = 20_000
PROFILE_SCAN_BLOCKS = 16
STAT_NAMES = {"strength":"力量", "agility":"敏捷", "intellect":"智力", "stamina":"耐力", "armor":"护甲",
              "crit":"暴击", "haste":"急速", "mastery":"精通", "versatility":"全能", "leech":"吸血",
              "avoidance":"闪避", "speed":"加速"}
SLOT_NAMES = dict(zip(GEAR_SLOTS, ("头部", "颈部", "肩部", "衬衣", "胸部", "腰部", "腿部", "脚部", "腕部",
                                  "手部", "戒指一", "戒指二", "饰品一", "饰品二", "背部", "主手", "副手", "战袍")))


def identity(spec_ids, class_name=""):
    specs = [SPECS[i] for i in sorted(spec_ids) if i in SPECS]
    if len(specs) == 1:
        return dict(icon=display_image_url(specs[0]["icon"]), icon_label=specs[0]["label"])
    if specs and len({s["class_name"] for s in specs}) == 1:
        return dict(icon=wow_icon_oss_url("classicon_" + specs[0]["class_name"].lower()),
                    icon_label=specs[0]["class_label"] + " · " + " / ".join(s["spec_label"] for s in specs))
    if class_name in CLASS_CN:
        return dict(icon=wow_icon_oss_url("classicon_" + class_name.lower()), icon_label=CLASS_CN[class_name])
    return {}


def _report_icon(icon):
    if not isinstance(icon, str):
        return ''
    if icon.startswith(('https://', '/static/')):
        mapped = published_spell_icon(icon)
        return mapped if mapped.startswith(('https://oss.wowdaily.cn/', '/static/')) else ''
    match = re.fullmatch(r'([A-Za-z0-9_-]{1,160})(?:\.jpg)?', icon, re.I)
    if match and not match[1].isdecimal() and match[1].lower() != 'inv_misc_questionmark':
        return published_spell_icon(match[1])
    return ''


def report_icons(db, report):
    if hasattr(report, "wcl_source") and report.summary.get("talent_revision"):
        return localization.cached(report, "wcl-icon-slugs", lambda: {
            sid: url for sid, icon in db.execute("SELECT spell,icon FROM wcl_icon") if (url := _report_icon(icon))
        })
    return {}


def has_index_table(db, name):
    return db.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


@contextmanager
def player_database(report):
    path = archive.index_path(report)
    with ExitStack() as stack:
        try:
            with transaction.atomic():
                db = stack.enter_context(localization.database(report, path))
        except DatabaseError as exc:
            logger.warning("日志 %s 的角色资料本地化查询失败，使用归档名称：%s", report.pk, exc)
            db = stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)))
            db.row_factory = sqlite3.Row
        yield db


def participants(db, report, sample, *, active_only=False):
    def collect():
        fight = dict(sample)
        axis = "keystone" if sample["kind"] == "钥匙" else "boss"
        first, last = fight.get("start_line"), fight.get("end_line")
        if first is not None and last is not None:
            bounds, limits = "AND line BETWEEN ? AND ?", (first, last)
        elif first is not None:
            bounds, limits = "AND line>=?", (first,)
        elif last is not None:
            bounds, limits = "AND line<=?", (last,)
        else:
            bounds, limits = "", ()
        active_kinds = sorted(DAMAGE | HEAL | set(CAST_KINDS))
        markers = ",".join("?" for _ in active_kinds)
        scope = (sample["id"], *limits)
        members = []
        if limits and fight.get("session") is not None and has_index_table(db, "combatant_build"):
            members = list(db.execute(f"""
                SELECT b.guid,COALESCE(NULLIF(a.name,''),b.guid),b.spec,1 FROM combatant_build b
                LEFT JOIN actor a ON a.guid=b.guid
                WHERE b.session=? AND b.guid LIKE 'Player-%' {bounds}
            """, (sample["session"], *limits)))
        rows = db.execute(f"""
            SELECT a.guid,a.name,p.spec,p.active FROM (
                SELECT src AS actor,src_spec AS spec,kind IN ({markers}) AS active FROM fact WHERE {axis}=? {bounds}
                UNION SELECT dst,dst_spec,0 FROM fact WHERE {axis}=? {bounds}
            ) p JOIN actor a ON a.id=p.actor WHERE a.family='Player'
        """, (*active_kinds, *scope, *scope))
        actors = {}
        for guid, name, spec, active in chain(members, rows):
            actor = actors.setdefault(guid, dict(guid=guid, name=name, specs=set(), active=False))
            actor["active"] |= bool(active)
            if spec in SPECS:
                actor["specs"].add(spec)
        if members:
            actors = {guid: actor for guid, actor in actors.items() if actor["active"]}
        if hasattr(report, "wcl_source") and report.summary.get("talent_revision"):
            for guid, cls in db.execute("SELECT guid,class_name FROM wcl_class"):
                if guid in actors and cls in CLASS_CN:
                    actors[guid]["class_name"] = cls
        return dict(sorted(actors.items(), key=lambda item: (item[1]["name"], item[0])))
    roster = localization.cached(report, f"roster-v2:{sample['id']}", collect)
    return {guid: actor for guid, actor in roster.items() if actor["active"]} if active_only else roster


def decorate_spells(rows, field, source_icons=None):
    icons = spell_icons([r[field] for r in rows], source_icons)
    for row in rows:
        row["icon_id"] = localization.number(row[field])
        row["icon"] = icons.get(row["icon_id"])


def decorate(ctx):
    groups = [(ctx["group"], ctx["rows"]), (ctx["cross"], ctx["headers"]),
              (ctx["group"], ctx.get("curves", []))]
    ids = [r["ident"] for axis, rows in groups if axis == "ability" for r in rows]
    events = ctx["events"]
    coverage = ctx.get("coverage", [])
    icons = spell_icons(ids + [e["spell_id"] for e in events] + [r["spell"] for r in coverage], ctx["report_icons"])
    melee_icon = published_spell_icon("ability_meleedamage") if "SWING_DAMAGE" in ids or any(
        e["spell_id"] == "SWING_DAMAGE" for e in events) else ""
    for row in coverage:
        row["icon"] = icons.get(localization.number(row["spell"]))
    for axis, rows in groups:
        for r in rows:
            key = r["ident"]
            if axis == "ability":
                r["icon_id"] = localization.number(key)
                r["icon"] = melee_icon if key == "SWING_DAMAGE" else icons.get(r["icon_id"], "")
            elif axis == "spec":
                r.update(identity([localization.number(key)]))
            elif axis in ("source", "target"):
                r.update(identity(ctx["actor_specs"].get(key, ()), ctx["actor_classes"].get(key)))
    for event in events:
        event["icon"] = melee_icon if event["spell_id"] == "SWING_DAMAGE" else icons.get(localization.number(event["spell_id"]), "")
        for side in ("source", "target"):
            event[side + "_identity"] = identity([event[side + "_spec"]], ctx["actor_classes"].get(event[side + "_guid"]))


def archived_profile(db, report, line, guid):
    if type(report.part_size) is not int or report.part_size <= 0:
        logger.warning("无法补读日志角色资料 %s 第 %s 行，归档分块大小无效", report.pk, line)
        return {}
    anchor = db.execute("SELECT line,offset FROM fact WHERE line<? ORDER BY line DESC LIMIT 1", (line,)).fetchone()
    first, offset = anchor if anchor else (1, 0)
    if type(offset) is not int or offset < 0 or not 0 <= line - first < PROFILE_SCAN_LINES:
        logger.warning("无法补读日志角色资料 %s 第 %s 行，归档偏移无效或超出行数上限", report.pk, line)
        return {}
    number, skip = divmod(offset, report.part_size)

    def chunks():
        parts = report.parts.filter(number__gte=number, number__lt=number + PROFILE_SCAN_BLOCKS)
        for expected, (index, digest) in enumerate(parts.order_by("number").values_list("number", "digest").iterator(), number):
            if index != expected:
                raise ValueError("归档缺少连续分块")
            data = archive.read_block(report, digest)
            yield data[skip:] if index == number else data

    try:
        for index, (_, _, raw) in enumerate(iter_lines(chunks()), first):
            if index != line:
                continue
            row = next(csv.reader([raw.partition(b"  ")[2].decode("utf-8").rstrip("\r\n")]), [])
            if row[:2] == ["COMBATANT_INFO", guid]:
                boundary = next((i for i, value in enumerate(row[3:], 3) if value.startswith("[")), 0)
                if boundary:
                    return combatant_profile(row, boundary)
            break
        else:
            logger.warning("无法补读日志角色资料 %s 第 %s 行，分块扫描未找到目标行", report.pk, line)
    except (OSError, ValueError, csv.Error, zlib.error, EOFError, BadZipFile) as exc:
        logger.warning("无法补读日志角色资料 %s 第 %s 行：%s", report.pk, line, type(exc).__name__)
    return {}


def describe_profile(profile, items, enchants):
    gear = []
    for item in profile.get("gear", ()):
        meta = items.get(item["id"], {})
        slot = item["slot"]
        if isinstance(slot, int) and 0 <= slot < len(GEAR_SLOTS):
            slot = GEAR_SLOTS[slot]
        icon = meta.get("icon_url") or meta.get("icon")
        gear.append(dict(item, name=meta.get("display_name") or f"物品 #{item['id']}",
                         slot_name=SLOT_NAMES.get(slot, "装备"), icon=(display_image_url(icon) or wow_icon_oss_url(icon)) if icon else "",
                         enchant_names=[enchants.get(i, {}).get("name_zh") or enchants.get(i, {}).get("name") or f"#{i}"
                                        for i in item["enchants"]],
                         gem_names=[items.get(i, {}).get("display_name") or f"#{i}" for i in item["gems"]]))
    levels = [item["itemLevel"] for item in gear if item.get("itemLevel") and item["slot_name"] not in ("衬衣", "战袍")]
    return dict(stats=[(label, profile["stats"][key]) for key, label in STAT_NAMES.items() if key in profile.get("stats", {})],
                gear=gear, item_level=profile.get("item_level") or (round(sum(levels)/len(levels), 1) if levels else None),
                estimated_item_level=not profile.get("item_level") and bool(levels))


def _has_layout_box(box):
    return isinstance(box, dict) and all(
        type(box.get(key)) in (int, float) and isfinite(box[key]) for key in ("x", "y", "width", "height")
    ) and box["width"] > 0 and box["height"] > 0


def _renderable_talent_tree(tree):
    if not isinstance(tree, dict) or not isinstance(tree.get("title"), str) or not _has_layout_box(tree.get("panel")):
        return False
    nodes, paths = tree.get("nodes"), tree.get("paths")
    return (isinstance(nodes, list) and bool(nodes) and all(
        _has_layout_box(node) and {"node_key", "tree_type", "name", "points", "max_points", "description", "description_zh"} <= node.keys()
        and isinstance(node.get("choice_options"), list)
        and all(isinstance(option, dict) and "description" in option for option in node["choice_options"])
        for node in nodes
    ) and isinstance(paths, list) and all(isinstance(path, dict) and all(
        isinstance(path.get(key), str) and path[key] for key in ("svg_path", "parent_key", "child_key")
    ) for path in paths))


def talent_tree(entries, spec, provider):
    if not entries or not isinstance(spec, dict) or not provider:
        return None
    class_name, spec_name = spec.get("class_name"), spec.get("spec_name")
    if not class_name or not spec_name:
        return None
    try:
        with transaction.atomic():
            return _build_talent_tree(entries, class_name, spec_name, provider) if provider.resolved_version else None
    except (AttributeError, DatabaseError, KeyError, TypeError, ValueError) as exc:
        logger.warning("无法绘制日志天赋树 %s/%s，使用紧凑列表：%s", class_name, spec_name, type(exc).__name__)
        return None


def _build_talent_tree(entries, class_name, spec_name, provider):
    ranks = {entry: (rank, trait) for entry, rank, trait, _ in entries}
    nodes = []
    matched = set()
    full = provider.get_full_tree_nodes(class_name, spec_name)
    decoder = provider.get_decoder_node_list(class_name)
    for node in project_selected_slots(full, decoder, ranks.keys()):
        options = node.get("choice_options") or []
        candidates = {item.get("node_id"): item for item in [node, *options] if item.get("node_id")}
        selected = [ident for ident in {*candidates, *(node.get("node_aliases") or [])} & ranks.keys()
                    if not ranks[ident][1] or ranks[ident][1] == candidates.get(ident, node).get("talent_id")]
        if len(selected) > 1 and not node.get("is_apex_talent"):
            return None
        points = 0
        if selected:
            ident = min(selected)
            points = sum(ranks[key][0] for key in selected)
            choice = next((i for i, item in enumerate(options) if item.get("node_id") == ident), None)
            node = dict(node, choice_selection=choice)
            if choice is not None and not node.get("is_apex_talent"):
                apply_choice_display(node, choice)
            matched.update(selected)
        nodes.append(dict(node, points=points, selected=bool(points)))
    unmatched = ranks.keys() - matched
    if unmatched:
        anchors = set(WowTalentNodeMetadata.objects.filter(talent_version=provider.resolved_version,
            class_name=class_name, spec_name=spec_name, tree_type="hero_anchor",
            node_id__in=unmatched).values_list("node_id", flat=True))
        if unmatched - anchors:
            return None
    tree_types = {"class", "hero", "spec"}
    if {node.get("tree_type") for node in nodes} != tree_types:
        return None
    model = build_talent_render_model(nodes, class_name=class_name, spec_name=spec_name,
                                      source_type="combat_log", metadata_provider=provider)
    layout = getattr(model, "layout", None)
    trees = getattr(model, "trees", None)
    layout_mode = getattr(model, "layout_mode", None)
    sizes = (getattr(layout, "width", None), getattr(layout, "height", None))
    if (isinstance(layout_mode, str) and layout_mode and all(type(size) in (int, float) and isfinite(size) and size > 0 for size in sizes)
            and isinstance(trees, list) and len(trees) == len(tree_types) and all(_renderable_talent_tree(tree) for tree in trees)
            and {tree.get("tree_type") for tree in trees} == tree_types):
        return dict(layout_mode=layout_mode, layout=layout, trees=trees)
    return None


def report_session(report, number):
    sessions = report.summary.get("sessions")
    if isinstance(sessions, (list, tuple)) and type(number) is int and 1 <= number <= len(sessions):
        session = sessions[number - 1]
        if isinstance(session, dict):
            return session
    return {}


def player_metadata(report, load, ids, *args):
    if not ids:
        return {}
    try:
        with transaction.atomic():
            return load(ids, *args)
    except DatabaseError as exc:
        logger.warning("日志 %s 的辅助资料查询 %s 失败，显示已记录的数据：%s", report.pk, load.__name__, exc)
        return {}


def talents(db, report, fight, actor):
    if not report.summary.get("talent_revision") or not has_index_table(db, "combatant_build"):
        return None
    # 取本次参战前最近的配置，也保留长钥匙中途记录的换天赋。
    first = db.execute("""SELECT MIN(line) FROM (
        SELECT MIN(line) line FROM fact WHERE src=? AND line BETWEEN ? AND ?
        UNION ALL SELECT MIN(line) FROM fact WHERE dst=? AND line BETWEEN ? AND ?)""",
        (actor["id"], fight["start_line"], fight["end_line"])*2).fetchone()[0] or fight["start_line"]
    args = (fight["session"], actor["guid"])
    opening = db.execute("""SELECT line,spec,entries FROM combatant_build
        WHERE session=? AND guid=? AND line<=? ORDER BY line DESC LIMIT 1""", (*args, first)).fetchone()
    snapshots = ([opening] if opening else []) + list(db.execute("""SELECT line,spec,entries FROM combatant_build
        WHERE session=? AND guid=? AND line>? AND line<=? ORDER BY line""", (*args, first, fight["end_line"])))
    builds = []
    previous = None
    has_profile = has_index_table(db, "combatant_profile")
    profiles = {}
    if has_profile:
        for line, payload in db.execute("SELECT line,payload FROM combatant_profile WHERE session=? AND guid=? AND line<=?",
                                        (*args, fight["end_line"])):
            profiles[line] = json.loads(payload)
    for line, spec, payload in snapshots:
        entries = json.loads(payload)
        profile = profiles.get(line, {}) if has_profile or hasattr(report, "wcl_source") else archived_profile(db, report, line, actor["guid"])
        if (spec, entries, profile) != previous:
            builds.append(dict(line=line, spec=spec, entries=entries, profile=profile, **identity([spec])))
        previous = spec, entries, profile
    ids = {item[0] for b in builds for item in b["entries"]}
    metadata = {}
    classes = {SPECS[b["spec"]]["class_name"] for b in builds if b["spec"] in SPECS}
    patch = report_session(report, fight["session"]).get("build")
    patch = patch.strip() if isinstance(patch, str) else ""
    version = None
    if patch and patch != "WCL":
        version = WowTalentVersion.objects.filter(Q(current_build=patch) | Q(current_build__startswith=patch+"."),
            branch="retail").order_by(Case(When(current_build=patch, then=Value(0)), default=Value(1)), "-is_active", "-pk").first()
    provider = TalentMetadataProvider(talent_version=version, usage=TalentVersionResolver.USAGE_STATS) if version or patch == "WCL" else None
    nodes = WowTalentNodeMetadata.objects.filter(node_id__in=ids, class_name__in=classes,
                                                  name_kind="talent", talent_version__branch="retail")
    # 同一条目优先使用与日志构建相同的资料，其次使用生效正式服资料。
    priority = Case(When(talent_version__current_build=patch, then=Value(0)),
                    When(talent_version__current_build__startswith=patch+".", then=Value(1)),
                    default=Value(2), output_field=IntegerField()) if patch else Value(2, output_field=IntegerField())
    for row in nodes.order_by(priority, "-talent_version__is_active", "-talent_version_id", "pk").values(
            "node_id", "talent_id", "class_name", "spec_name", "name_zh", "name", "icon", "display_spell_id", "spell_id"):
        metadata.setdefault((row["node_id"], row["class_name"], row["spec_name"]), row)
    fallback_ids = [row["display_spell_id"] or row["spell_id"] for row in metadata.values() if not row["icon"]]
    source_spells = {item[3] for b in builds for item in b["entries"] if item[3]}
    missing = player_metadata(report, spell_icons, fallback_ids + list(source_spells), report_icons(db, report))
    names = player_metadata(report, localization.spell_names, {sid: "" for sid in source_spells})
    gear = [item for build in builds for item in build["profile"].get("gear", ())]
    item_names = player_metadata(report, load_item_display_metadata, {i for item in gear for i in (item["id"], *item["gems"])})
    enchants = player_metadata(report, load_enchantment_catalog, {i for item in gear for i in item["enchants"]})
    for build in builds:
        spec = SPECS.get(build["spec"], {})
        items = []
        entries = build.pop("entries")
        for entry, rank, node, spell in entries:
            row = metadata.get((entry, spec.get("class_name"), spec.get("spec_name")), {})
            if node and row.get("talent_id") and node != row.get("talent_id"):
                row = {}
            icon = row.get("icon") or ""
            if icon and not icon.startswith(("https://", "/static/")):
                icon = wow_icon_oss_url(icon)
            items.append(dict(entry=entry, rank=rank, icon_id=spell or row.get("display_spell_id") or row.get("spell_id"),
                              name=row.get("name_zh") or names.get(spell) or row.get("name") or f"天赋 #{entry}",
                              icon=display_image_url(icon) or missing.get(spell or row.get("display_spell_id") or row.get("spell_id"))))
        build["items"] = items
        build["render_model"] = talent_tree(entries, spec, provider) if provider else None
        build.update(describe_profile(build.pop("profile"), item_names, enchants))
    return builds

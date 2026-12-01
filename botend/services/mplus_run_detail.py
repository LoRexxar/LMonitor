"""大秘境详情看板：聚合站内数据与单场按需 Raider.IO 详情，并支持按需匹配公开 WCL 战斗日志。"""

import json
import logging
import re
from datetime import datetime
from urllib.parse import quote, urlencode, urlsplit

import requests
from django.conf import settings
from django.core.cache import cache
from django.urls import reverse
from django.utils.dateparse import parse_datetime

from botend.constants.wow import CLASS_CN, CLASS_COLOR, SPEC_CN, SPEC_ICON, canonical_class_spec
from botend.models import PortalMplusRun, RaiderIORunRoster
from botend.services import combat_wcl_account as wcl
from botend.services import combat_wcl_catalog
from botend.services.character_navigation import character_link
from botend.services.content_image_display import display_image_url
from botend.services.wow_item_display import load_item_display_metadata
from botend.templatetags.wow_tags import wow_icon_oss_url
from botend.wow_i18n import cn_class_from_slug, cn_dungeon_from_slug, cn_spec_from_slug

logger = logging.getLogger(__name__)

SEASON_RE = re.compile(r"^season-[a-z0-9-]+$")
RUN_URL_RE = re.compile(r"^/(?:[a-z]{2}/)?mythic-plus-runs/(season-[a-z0-9-]+)/([1-9][0-9]*)(?:-[a-zA-Z0-9-]+)?/?$")
LEGACY_RUN_URL_RE = re.compile(r"^/(?:[a-z]{2}/)?mythic-plus-runs/([1-9][0-9]*)(?:-[a-zA-Z0-9-]+)?/?$")
WCL_CODE_RE = re.compile(r"\b([a-zA-Z0-9]{16})\b")

DETAIL_CACHE_TTL = 6 * 3600
ERROR_CACHE_TTL = 120
WCL_HIT_TTL = 6 * 3600
WCL_MISS_TTL = 600

ROLE_ORDER = {"tank": 0, "healer": 1, "dps": 2}
ROLE_LABEL = {"tank": "坦克", "healer": "治疗", "dps": "输出"}
AFFIX_CN = {
    "tyrannical": "残暴",
    "fortified": "强韧",
    "xalataths-guile": "萨拉塔斯的狡诈",
    "xalataths-bargain-ascendant": "萨拉塔斯的交易：升腾",
    "xalataths-bargain-voidbound": "萨拉塔斯的交易：虚缚",
    "xalataths-bargain-oblivion": "萨拉塔斯的交易：湮灭",
    "xalataths-bargain-devour": "萨拉塔斯的交易：吞噬",
    "xalataths-bargain-pulsar": "萨拉塔斯的交易：脉冲",
    "challengers-peril": "挑战者的危境",
    "bolstering": "激励",
    "bursting": "崩裂",
    "raging": "暴怒",
    "sanguine": "血池",
    "spiteful": "怨毒",
    "stormy": "风雷",
    "volcanic": "火山",
    "entangling": "纠缠",
    "incorporeal": "虚体",
    "afflicted": "受难",
}
HIGHLIGHT_SLOTS = (
    ("trinket1", "饰品 1"),
    ("trinket2", "饰品 2"),
    ("mainhand", "主手"),
    ("offhand", "副手"),
)


def parse_run_reference(run_url, fallback_season=""):
    """从 Raider.IO 单场链接中提取 (season, run_id)。"""
    if not isinstance(run_url, str) or not run_url.strip():
        return None
    try:
        parsed = urlsplit(run_url.strip())
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or parsed.netloc not in ("raider.io", "www.raider.io", "raiderio.com", "www.raiderio.com"):
        return None
    match = RUN_URL_RE.fullmatch(parsed.path)
    if match:
        return match[1], int(match[2])
    legacy = LEGACY_RUN_URL_RE.fullmatch(parsed.path)
    if legacy and SEASON_RE.fullmatch(fallback_season or ""):
        return fallback_season, int(legacy[1])
    return None


def raiderio_run_url(season, run_id):
    return f"https://raider.io/mythic-plus-runs/{season}/{run_id}"


def repair_raiderio_run_url(run_url, season):
    if not parse_run_reference(run_url) and (ref := parse_run_reference(run_url, season)):
        return raiderio_run_url(*ref)
    return run_url


def run_detail_url(run_url, fallback_season=""):
    ref = parse_run_reference(run_url, fallback_season)
    if not ref:
        return ""
    return reverse("portal_mplus_run_detail", args=[ref[0], ref[1]])


def _fmt_duration(ms):
    if ms is None or ms < 0:
        return "—"
    total_sec = int(ms // 1000)
    minutes, seconds = divmod(total_sec, 60)
    if minutes >= 60:
        hours, minutes = divmod(minutes, 60)
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def _proxies():
    cfg = getattr(settings, "REQUEST_CONFIG", {})
    return cfg.get("proxies") if cfg.get("enable_proxy") else None


def fetch_raiderio_run_details(season, run_id, *, force_refresh=False, cache_only=False):
    """单场按需拉取 Raider.IO run-details，带 6 小时缓存。"""
    cache_key = f"mplus-run-detail:v1:{season}:{run_id}"
    cached = cache.get(cache_key)
    if cached is not None and not force_refresh:
        return cached.get("data"), cached.get("error", "")
    if cache_only:
        return None, ""
    try:
        resp = requests.get(
            "https://raider.io/api/v1/mythic-plus/run-details",
            params={"season": season, "id": run_id},
            headers={"Accept": "application/json", "User-Agent": "WowDaily/1.0"},
            proxies=_proxies(),
            timeout=10,
        )
        if resp.status_code == 404:
            cache.set(cache_key, {"data": None, "error": "not_found"}, ERROR_CACHE_TTL)
            return None, "not_found"
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict) or not payload:
            raise ValueError("Raider.IO did not return run details")
        if payload.get("deleted_at"):
            cache.set(cache_key, {"data": None, "error": "not_found"}, ERROR_CACHE_TTL)
            return None, "not_found"
        cache.set(cache_key, {"data": payload, "error": ""}, DETAIL_CACHE_TTL)
        return payload, ""
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Raider.IO run-details 请求失败 %s/%s: %s", season, run_id, exc)
        cache.add(cache_key, {"data": None, "error": "upstream_error"}, ERROR_CACHE_TTL)
        return None, "upstream_error"


def _local_sources(season, run_id):
    roster_row = RaiderIORunRoster.objects.filter(rio_season=season, run_id=run_id, roster_visible=True).first()
    candidates = (
        PortalMplusRun.objects.filter(season=season, run_url__contains=f"/{run_id}")
        .order_by("-is_active", "rank", "id")
    )
    mplus_row = next((row for row in candidates if parse_run_reference(row.run_url, season) == (season, run_id)), None)
    return mplus_row, roster_row


def _icon_for(slug_or_url):
    if not slug_or_url:
        return ""
    if str(slug_or_url).startswith(("http://", "https://", "/static/")):
        return display_image_url(slug_or_url) or wow_icon_oss_url(slug_or_url)
    return wow_icon_oss_url(slug_or_url)


def _build_member(member_raw, item_meta):
    char = member_raw.get("character") or {}
    role = (member_raw.get("role") or (char.get("spec") or {}).get("role") or "").lower()
    cls = char.get("class") or {}
    spec = char.get("spec") or {}
    realm = char.get("realm") or {}
    region = char.get("region") or {}
    guild = member_raw.get("guild") or {}
    ranks = member_raw.get("ranks") or {}

    identity = canonical_class_spec(cls.get("slug") or cls.get("name"), spec.get("slug") or spec.get("name"))
    class_cn = CLASS_CN.get(identity[0]) if identity else cn_class_from_slug(cls.get("slug") or "", cls.get("name") or "")
    spec_cn = SPEC_CN.get(identity[1]) if identity else cn_spec_from_slug(spec.get("slug") or "", spec.get("name") or "")
    class_color = CLASS_COLOR.get(identity[0], "#64748b") if identity else "#64748b"
    spec_icon = display_image_url(SPEC_ICON.get(identity, "")) if identity else ""

    name = char.get("name") or "未公开角色"
    realm_slug = realm.get("slug") or ""
    realm_name = realm.get("name") or realm_slug
    region_slug = (region.get("slug") or "").lower()
    rio_path = char.get("path") or ""
    rio_url = f"https://raider.io{rio_path}" if rio_path.startswith("/") else ""
    player_url = character_link(url=rio_url, region=region_slug, realm=realm_slug, name=name) if name and region_slug and realm_slug else ""

    items_block = member_raw.get("items") or {}
    ilvl = items_block.get("item_level_equipped") or items_block.get("item_level_total")
    slots_map = items_block.get("items") if isinstance(items_block.get("items"), dict) else {}
    gear_highlights = []
    for slot_key, slot_label in HIGHLIGHT_SLOTS:
        entry = slots_map.get(slot_key)
        if not isinstance(entry, dict) or not entry.get("item_id"):
            continue
        iid = int(entry["item_id"])
        meta = item_meta.get(iid, {})
        icon = meta.get("icon_url") or meta.get("icon") or entry.get("icon") or ""
        gear_highlights.append({
            "slot": slot_label,
            "id": iid,
            "name": meta.get("display_name") or entry.get("name") or f"物品 #{iid}",
            "item_level": entry.get("item_level"),
            "icon": _icon_for(icon),
        })

    loadout = (char.get("talentLoadout") or {}).get("loadoutText") or ""
    talent_url = f"{reverse('portal_talent_simulator')}?{urlencode({'code': loadout})}" if loadout else ""

    return {
        "role": role,
        "role_label": ROLE_LABEL.get(role, "成员"),
        "role_order": ROLE_ORDER.get(role, 9),
        "name": name,
        "realm_name": realm_name,
        "realm_slug": realm_slug,
        "region": region_slug,
        "guild_name": guild.get("name") or "",
        "class_label": class_cn or cls.get("name") or "",
        "spec_label": spec_cn or spec.get("name") or "",
        "class_color": class_color,
        "spec_icon": spec_icon,
        "item_level": round(float(ilvl), 1) if ilvl else None,
        "score": round(float(ranks["score"]), 1) if ranks.get("score") is not None else None,
        "rank_world": ranks.get("world"),
        "player_url": player_url,
        "rio_url": rio_url,
        "gear_highlights": gear_highlights,
        "talent_code": loadout,
        "talent_url": talent_url,
    }


def _members_from_local_mplus(mplus_row):
    try:
        party = json.loads(mplus_row.party_json or "[]")
    except (TypeError, ValueError):
        party = []
    members = []
    for raw in party:
        if not isinstance(raw, dict):
            continue
        role = (raw.get("role") or "").lower()
        identity = canonical_class_spec(raw.get("class_slug") or raw.get("class"), raw.get("spec_slug") or raw.get("spec"))
        class_cn = CLASS_CN.get(identity[0]) if identity else (raw.get("class_name_cn") or raw.get("class") or "")
        spec_cn = SPEC_CN.get(identity[1]) if identity else (raw.get("spec_name_cn") or raw.get("spec") or "")
        class_color = CLASS_COLOR.get(identity[0], "#64748b") if identity else "#64748b"
        spec_icon = display_image_url(SPEC_ICON.get(identity, "")) if identity else ""
        profile_url = raw.get("profile_url") or ""
        player_url = character_link(url=profile_url) if profile_url else ""
        members.append({
            "role": role,
            "role_label": ROLE_LABEL.get(role, "成员"),
            "role_order": ROLE_ORDER.get(role, 9),
            "name": raw.get("name") or "未公开角色",
            "realm_name": raw.get("realm") or "",
            "realm_slug": raw.get("realm_slug") or "",
            "region": (raw.get("region") or mplus_row.region or "").lower(),
            "guild_name": "",
            "class_label": class_cn,
            "spec_label": spec_cn,
            "class_color": class_color,
            "spec_icon": spec_icon,
            "item_level": None,
            "score": None,
            "rank_world": None,
            "player_url": player_url,
            "rio_url": profile_url,
            "gear_highlights": [],
            "talent_code": "",
            "talent_url": "",
        })
    return sorted(members, key=lambda m: (m["role_order"], m["name"]))


def build_run_detail(season, run_id, *, force_refresh=False, cache_only=False):
    if not SEASON_RE.fullmatch(season or "") or not isinstance(run_id, int) or run_id <= 0:
        raise LookupError("invalid_run_reference")

    rio_data, rio_error = fetch_raiderio_run_details(
        season, run_id, force_refresh=force_refresh, cache_only=cache_only,
    )
    detail = {
        "season": season,
        "run_id": run_id,
        "rio_url": raiderio_run_url(season, run_id),
        "combat_log_lookup_url": reverse("portal_mplus_run_combat_log", args=[season, run_id]),
        "needs_load": not rio_data,
        "rio_error": rio_error,
    }

    mplus_row, roster_row = _local_sources(season, run_id)
    source_payload = rio_data
    if not source_payload and roster_row and isinstance(roster_row.payload_json, dict) and roster_row.payload_json.get("roster"):
        source_payload = roster_row.payload_json
    if not source_payload and not mplus_row:
        return detail

    if source_payload:
        dungeon = source_payload.get("dungeon") or {}
        dungeon_slug = dungeon.get("slug") or (mplus_row.dungeon_slug if mplus_row else "") or ""
        dungeon_name_en = dungeon.get("name") or (mplus_row.dungeon if mplus_row else "") or "未知地下城"
        dungeon_name = cn_dungeon_from_slug(dungeon_slug, dungeon_name_en)
        level = source_payload.get("mythic_level") or (mplus_row.level if mplus_row else 0)
        clear_ms = source_payload.get("clear_time_ms")
        timer_ms = source_payload.get("keystone_time_ms") or dungeon.get("keystone_timer_ms")
        remaining_ms = source_payload.get("time_remaining_ms")
        if remaining_ms is None and clear_ms is not None and timer_ms:
            remaining_ms = timer_ms - clear_ms
        upgrades = source_payload.get("num_chests")
        timed = upgrades > 0 if upgrades is not None else (remaining_ms >= 0 if remaining_ms is not None else None)
        score = source_payload.get("score") if source_payload.get("score") is not None else (mplus_row.score if mplus_row else None)
        completed_at = parse_datetime(source_payload.get("completed_at") or "")
        num_bosses = dungeon.get("num_bosses")
        challenge_mode_id = dungeon.get("map_challenge_mode_id")

        raw_roster = source_payload.get("roster") or []
        item_ids = set()
        for member_raw in raw_roster:
            slots_map = ((member_raw.get("items") or {}).get("items")) or {}
            if isinstance(slots_map, dict):
                for slot_key, _ in HIGHLIGHT_SLOTS:
                    entry = slots_map.get(slot_key)
                    if isinstance(entry, dict) and entry.get("item_id"):
                        item_ids.add(int(entry["item_id"]))
        item_meta = load_item_display_metadata(item_ids) if item_ids else {}
        members = sorted((_build_member(m, item_meta) for m in raw_roster), key=lambda m: (m["role_order"], m["name"]))

        affixes = []
        for mod in source_payload.get("weekly_modifiers") or []:
            if not isinstance(mod, dict):
                continue
            slug = (mod.get("slug") or "").lower()
            affixes.append({
                "id": mod.get("id"),
                "name": AFFIX_CN.get(slug, mod.get("name") or slug),
                "description": mod.get("description") or "",
                "icon": _icon_for(mod.get("icon") or ""),
            })
        region = next((m["region"] for m in members if m["region"]), (mplus_row.region if mplus_row else "") or "")
    else:
        dungeon_slug = mplus_row.dungeon_slug or ""
        dungeon_name = cn_dungeon_from_slug(dungeon_slug, mplus_row.dungeon)
        level = mplus_row.level
        clear_ms = (mplus_row.time_seconds or 0) * 1000 if mplus_row.time_seconds else None
        timer_ms = None
        remaining_ms = None
        upgrades = None
        timed = None
        score = mplus_row.score
        completed_at = None
        num_bosses = None
        challenge_mode_id = None
        members = _members_from_local_mplus(mplus_row)
        affixes = []
        region = (mplus_row.region or "").lower()

    ilvls = [m["item_level"] for m in members if m["item_level"]]
    avg_ilvl = round(sum(ilvls) / len(ilvls), 1) if ilvls else None

    timer_percent = None
    if clear_ms is not None and timer_ms and timer_ms > 0:
        timer_percent = min(100.0, round(100.0 * clear_ms / timer_ms, 1))

    if dungeon_slug and level:
        detail["rio_url"] = f"https://raider.io/cn/mythic-plus-runs/{season}/{run_id}-{level}-{quote(dungeon_slug, safe='-')}"

    return {
        **detail,
        "dungeon_name": dungeon_name,
        "dungeon_slug": dungeon_slug,
        "challenge_mode_id": challenge_mode_id,
        "level": level,
        "timed": timed,
        "upgrades": upgrades,
        "score": round(float(score), 1) if score is not None else None,
        "clear_time": _fmt_duration(clear_ms),
        "clear_time_ms": clear_ms,
        "timer_limit": _fmt_duration(timer_ms),
        "timer_limit_ms": timer_ms,
        "remaining_time": _fmt_duration(abs(remaining_ms)) if remaining_ms is not None else "",
        "overtime": remaining_ms < 0 if remaining_ms is not None else False,
        "timer_percent": timer_percent,
        "completed_at": completed_at,
        "num_bosses": num_bosses,
        "avg_item_level": avg_ilvl,
        "region": region.upper() if region else "",
        "affixes": affixes,
        "members": members,
        "raw_logged_details": (source_payload or {}).get("logged_details"),
        "raw_logged_sources": (source_payload or {}).get("loggedSources") or [],
    }


def _extract_logged_wcl_code(detail):
    candidates = [detail.get("raw_logged_details"), *(detail.get("raw_logged_sources") or [])]
    for item in candidates:
        if isinstance(item, str):
            match = WCL_CODE_RE.search(item)
            if match:
                return match[1]
        elif isinstance(item, dict):
            for key in ("reportCode", "report_code", "code", "wcl_code", "url"):
                val = item.get(key)
                if isinstance(val, str):
                    match = WCL_CODE_RE.search(val)
                    if match:
                        return match[1]
    return ""


def _match_fight_in_reports(reports, detail):
    target_level = detail["level"]
    target_cm_id = detail.get("challenge_mode_id")
    target_clear_ms = detail.get("clear_time_ms")
    completed_at = detail.get("completed_at")
    target_end_ms = int(completed_at.timestamp() * 1000) if isinstance(completed_at, datetime) else None

    best = None
    for report in reports:
        base_start = report.get("startTime") or 0
        for fight in report.get("fights") or []:
            if not fight.get("keystoneLevel") or int(fight["keystoneLevel"]) != int(target_level):
                continue
            fight_end = base_start + (fight.get("endTime") or 0)
            fight_dur = (fight.get("endTime") or 0) - (fight.get("startTime") or 0)
            # 若有 challenge_mode_id 或时间差，计算匹配误差
            cm_match = not target_cm_id or fight.get("gameZone", {}).get("id") == target_cm_id or fight.get("encounterID")
            if not cm_match:
                continue
            time_diff = abs(fight_end - target_end_ms) if target_end_ms else 0
            if target_end_ms and time_diff > 15 * 60 * 1000:
                continue
            dur_diff = abs(fight_dur - target_clear_ms) if target_clear_ms else 0
            if target_clear_ms and dur_diff > 120 * 1000:
                continue
            score = (time_diff, dur_diff)
            if best is None or score < best[0]:
                best = (score, report["code"], int(fight["id"]))
    return (best[1], best[2]) if best else None


def resolve_combat_log(season, run_id, *, force_refresh=False):
    """用户主动点击「日志详细分析」时按需匹配公开 WCL 战斗日志。"""
    cache_key = f"mplus-run-wcl:v1:{season}:{run_id}"
    if not force_refresh:
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

    try:
        detail = build_run_detail(season, run_id)
    except LookupError:
        detail = {}
    if "level" not in detail:
        return {"ok": False, "message": "日志抓取失败：未找到该场大秘境记录。"}

    completed_at = detail.get("completed_at")
    target_ms = int(completed_at.timestamp() * 1000) if isinstance(completed_at, datetime) else None
    candidate_codes = []

    explicit_code = _extract_logged_wcl_code(detail)
    if explicit_code:
        candidate_codes.append(explicit_code)

    try:
        if not candidate_codes:
            queried = 0
            for member in detail["members"]:
                if not (member["name"] and member["realm_slug"] and member["region"]):
                    continue
                if queried >= 3:
                    break
                queried += 1
                data = wcl.read(
                    None,
                    wcl.CHARACTER_REPORTS,
                    {
                        "name": member["name"],
                        "realm": member["realm_slug"],
                        "region": member["region"].upper(),
                        "page": 1,
                    },
                )
                char = (data.get("characterData") or {}).get("character") or {}
                reports = ((char.get("recentReports") or {}).get("data")) or []
                for rep in reports:
                    code = rep.get("code")
                    if not code or code in candidate_codes:
                        continue
                    start_ms, end_ms = rep.get("startTime") or 0, rep.get("endTime") or 0
                    if target_ms and not (start_ms - 600_000 <= target_ms <= end_ms + 600_000):
                        continue
                    candidate_codes.append(code)
                    if len(candidate_codes) >= 3:
                        break
                if candidate_codes:
                    break

        if candidate_codes:
            fetched = combat_wcl_catalog.fetch_reports(candidate_codes[:3], None)
            matched = _match_fight_in_reports(fetched, detail)
            if matched:
                code, fight_id = matched
                result = {
                    "ok": True,
                    "code": code,
                    "fight": fight_id,
                    "url": reverse("combat_wcl_single", args=[code, fight_id]),
                }
                cache.set(cache_key, result, WCL_HIT_TTL)
                return result
    except (wcl.WclError, requests.RequestException) as exc:
        logger.warning("大秘境 WCL 日志匹配失败 %s/%s: %s", season, run_id, exc)
        return {"ok": False, "message": f"日志抓取失败：{exc}"}

    miss = {"ok": False, "message": "日志抓取失败：未在 WCL 找到该场大秘境的公开战斗日志。"}
    cache.set(cache_key, miss, WCL_MISS_TTL)
    return miss

"""仅登录审阅，默认直连本站 OSS，备用入口仅提供目录内的媒体分段。"""

import json
import re

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_safe

from botend.services.raid_replay_media import media_segment, track_data, video_download_url
from botend.services.raid_replay_catalog import (
    ASSETS_3D_CATALOG, CATALOG, FILMS_3D_CATALOG, apply_courses, assets_3d,
    attach_films_3d, attach_light, attach_live, playback, public_base,
)

LIVE_CATALOG = CATALOG.with_name('raid_replay_live.json')
LIGHT_CATALOG = CATALOG.with_name('raid_replay_light.json')
COURSES = CATALOG.with_name('raid_replay_cycles.json')
VOICES = CATALOG.with_name('raid_replay_voices.json')


def raid3d_assets():
    config = getattr(settings, "OSS_CONFIG", {}) or {}
    try:
        manifest = json.loads(ASSETS_3D_CATALOG.read_bytes())
    except (OSError, ValueError, RecursionError):
        manifest = {}
    return assets_3d(config, manifest)


def catalog(*, clips_only=False):
    config = getattr(settings, "OSS_CONFIG", {}) or {}
    try:
        groups = json.loads(CATALOG.read_bytes())
    except (FileNotFoundError, ValueError, KeyError, TypeError, AttributeError):
        raise Http404 from None
    try:
        manifest = json.loads(LIVE_CATALOG.read_bytes())
    except (OSError, ValueError, RecursionError):
        manifest = {}
    try:
        light = json.loads(LIGHT_CATALOG.read_bytes())
    except (OSError, ValueError, RecursionError):
        light = {}
    try:
        courses = json.loads(COURSES.read_bytes())
    except (OSError, ValueError):
        courses = {}
    try:
        apply_courses(groups, manifest, light, courses, clips_only=clips_only)
        playback(groups, config)
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        raise Http404 from None
    try:
        voices = {} if clips_only else json.loads(VOICES.read_bytes())
    except (OSError, ValueError, RecursionError):
        voices = {}
    attach_live(groups, config, manifest, voices)
    attach_light(groups, light)
    try:
        films_3d = {} if clips_only else json.loads(FILMS_3D_CATALOG.read_bytes())
    except (OSError, ValueError, RecursionError):
        films_3d = {}
    attach_films_3d(groups, config, films_3d)
    for group in groups:
        for boss in group["bosses"]:
            if not boss.get("logScene"):
                continue
            match = re.fullmatch(r"https://www\.warcraftlogs\.com/reports/([A-Za-z0-9]{16})#fight=([1-9]\d*)",
                                 boss.get("log", ""))
            if match:
                boss["replayUrl"] = reverse("combat_wcl_single", args=match.groups()) + "?view=3d"
    return groups


@never_cache
@login_required
@require_safe
def index(request):
    response = render(request, "portal/raid_replays.html", {
        "replay_groups": catalog(clips_only=request.GET.get("clips") == "1"),
        "raid3d_assets": raid3d_assets(),
    })
    response["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    return response


@never_cache
@login_required
@require_GET
def download(request, raid, difficulty, boss_id, variant):
    labels = {"lesson": "机制教学", "quiet": "机制教学（无旁白）", "full": "完整录像"}
    if variant not in labels:
        raise Http404
    edition = request.GET.get("edition", "pixel")
    if edition not in ("pixel", "real3d"):
        raise Http404
    for group in catalog(clips_only=request.GET.get("clips") == "1"):
        if (group["raid"], group["difficulty"]) != (raid, difficulty):
            continue
        for boss in group["bosses"]:
            if boss["k"] != boss_id:
                continue
            pool = boss.get("films3d", {}) if edition == "real3d" else boss["films"]
            if variant not in pool:
                continue
            key = pool[variant].removeprefix(public_base(settings.OSS_CONFIG) + "/")
            suffix = "实景3D" if edition == "real3d" else ""
            parts = (group["name"], group["level"], boss["label"], labels[variant]) + ((suffix,) if suffix else ())
            filename = "-".join(parts) + ".mp4"
            response = HttpResponseRedirect(video_download_url(key, filename))
            response["Referrer-Policy"] = "no-referrer"
            response["X-Robots-Tag"] = "noindex, noarchive"
            return response
    raise Http404


@never_cache
@login_required
@require_GET
def track(request, digest):
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise Http404
    for group in catalog():
        for boss in group["bosses"]:
            url = boss.get("live", {}).get("data", "")
            if url.endswith(f"/data-{digest}.json.gz"):
                return track_data(url, digest)
    raise Http404


@never_cache
@login_required
@require_safe
def media(request, digest):
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        return HttpResponse(status=404)
    try:
        groups = catalog() + catalog(clips_only=True)
    except Http404:
        return HttpResponse(status=404)
    for group in groups:
        for boss in group["bosses"]:
            live = boss.get("live", {})
            sources = (*boss["films"].values(), *boss.get("films3d", {}).values(), *boss.get("light", {}).values(),
                       *boss.get("voices", {}).values(),
                       live.get("full", ""), live.get("lesson", ""), live.get("quiet", ""))
            for url in sources:
                if url.endswith((f"-{digest}.mp4", f"-{digest}.m4a")):
                    return media_segment(request, url)
    return HttpResponse(status=404)

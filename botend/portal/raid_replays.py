"""仅登录审阅，默认直连本站 OSS，备用入口仅提供目录内的媒体分段。"""

import json
import re

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_safe

from botend.services.raid_replay_media import media_segment, video_download_url
from botend.services.raid_replay_catalog import (
    ASSETS_3D_CATALOG, CATALOG, assets_3d, attach_light, attach_live, playback, public_base,
)

LIVE_CATALOG = CATALOG.with_name('raid_replay_live.json')
LIGHT_CATALOG = CATALOG.with_name('raid_replay_light.json')


def raid3d_assets():
    config = getattr(settings, "OSS_CONFIG", {}) or {}
    try:
        manifest = json.loads(ASSETS_3D_CATALOG.read_bytes())
    except (OSError, ValueError, RecursionError):
        manifest = {}
    return assets_3d(config, manifest)


def catalog():
    config = getattr(settings, "OSS_CONFIG", {}) or {}
    try:
        groups = playback(json.loads(CATALOG.read_bytes()), config)
    except (FileNotFoundError, ValueError, KeyError, TypeError, AttributeError):
        raise Http404 from None
    try:
        manifest = json.loads(LIVE_CATALOG.read_bytes())
    except (OSError, ValueError, RecursionError):
        manifest = {}
    attach_live(groups, config, manifest)
    try:
        light = json.loads(LIGHT_CATALOG.read_bytes())
    except (OSError, ValueError, RecursionError):
        light = {}
    attach_light(groups, light)
    return groups


@never_cache
@login_required
@require_safe
def index(request):
    response = render(request, "portal/raid_replays.html", {
        "replay_groups": catalog(),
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
    for group in catalog():
        if (group["raid"], group["difficulty"]) != (raid, difficulty):
            continue
        for boss in group["bosses"]:
            if boss["k"] != boss_id or variant not in boss["films"]:
                continue
            key = boss["films"][variant].removeprefix(public_base(settings.OSS_CONFIG) + "/")
            filename = "-".join((group["name"], group["level"], boss["label"], labels[variant])) + ".mp4"
            response = HttpResponseRedirect(video_download_url(key, filename))
            response["Referrer-Policy"] = "no-referrer"
            response["X-Robots-Tag"] = "noindex, noarchive"
            return response
    raise Http404


@never_cache
@login_required
@require_safe
def media(request, digest):
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        return HttpResponse(status=404)
    try:
        groups = catalog()
    except Http404:
        return HttpResponse(status=404)
    for group in groups:
        for boss in group["bosses"]:
            live = boss.get("live", {})
            sources = (*boss["films"].values(), *boss.get("light", {}).values(),
                       live.get("full", ""), live.get("lesson", ""), live.get("quiet", ""))
            for url in sources:
                if url.endswith((f"-{digest}.mp4", f"-{digest}.m4a")):
                    return media_segment(request, url)
    return HttpResponse(status=404)

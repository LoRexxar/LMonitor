"""仅登录审阅，播放器直接访问本站 OSS。"""

import json

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from botend.services.raid_replay_catalog import CATALOG, attach_light, attach_live, playback

LIVE_CATALOG = CATALOG.with_name('raid_replay_live.json')
LIGHT_CATALOG = CATALOG.with_name('raid_replay_light.json')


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
    response = render(request, "portal/raid_replays.html", {"replay_groups": catalog()})
    response["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    return response

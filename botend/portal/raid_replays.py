"""仅登录审阅，播放器直接访问本站 OSS。"""

import json

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from botend.services.raid_replay_catalog import CATALOG, playback


def catalog():
    try:
        return playback(json.loads(CATALOG.read_bytes()), getattr(settings, "OSS_CONFIG", {}) or {})
    except (FileNotFoundError, ValueError, KeyError, TypeError, AttributeError):
        raise Http404 from None


@never_cache
@login_required
@require_safe
def index(request):
    response = render(request, "portal/raid_replays.html", {"replay_groups": catalog()})
    response["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    return response

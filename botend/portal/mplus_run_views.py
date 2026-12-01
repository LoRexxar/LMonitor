"""大秘境详情看板视图与按需 WCL 日志匹配接口。"""

from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_http_methods

from botend.services import mplus_run_detail as service


@require_GET
def mplus_run_detail_view(request, season, run_id):
    try:
        detail = service.build_run_detail(
            season,
            run_id,
            force_refresh=request.GET.get("refresh") == "1",
        )
    except LookupError:
        raise Http404("未找到该场大秘境记录。")
    return render(request, "portal/mplus_run_detail.html", {"run": detail})


@require_http_methods(["GET", "POST"])
def mplus_run_combat_log_view(request, season, run_id):
    force_refresh = request.GET.get("refresh") == "1" or request.POST.get("refresh") == "1"
    result = service.resolve_combat_log(season, run_id, force_refresh=force_refresh)
    return JsonResponse(result)

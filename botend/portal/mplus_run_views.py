"""大秘境详情看板视图与按需 WCL 日志匹配接口。"""

from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.template import Template
from django.template.loader import render_to_string
from django.views.decorators.http import require_GET, require_http_methods

from botend.common.api import ApiError, BaseJsonAPIView
from botend.services import mplus_run_detail as service


DETAIL_TEMPLATE = "portal/mplus_run_detail.html"


@require_GET
def mplus_run_detail_view(request, season, run_id):
    try:
        detail = service.build_run_detail(season, run_id, cache_only=True)
    except LookupError as exc:
        raise Http404("未找到该场大秘境记录。") from exc
    return render(request, DETAIL_TEMPLATE, {"run": detail})


class MplusRunDataView(BaseJsonAPIView):
    def get(self, request, season, run_id):
        try:
            detail = service.build_run_detail(season, run_id, force_refresh=request.GET.get("refresh") == "1")
        except LookupError as exc:
            raise ApiError("场次链接无效。", status=404) from exc
        if detail["rio_error"] == "not_found":
            raise ApiError("Raider.IO 未找到该场记录。", status=404)
        if detail["rio_error"]:
            raise ApiError("暂时无法从 Raider.IO 获取场次详情。", status=502)

        detail.pop("raw_logged_details")
        detail.pop("raw_logged_sources")
        # The same dashboard block renders the initial page and the asynchronous update.
        fragment_base = Template("{% block run_dashboard %}{% endblock %}")
        html = render_to_string(DETAIL_TEMPLATE, {"run": detail, "base_template": fragment_base}, request=request)
        return self.ok(detail, html=html)


@require_http_methods(["GET", "POST"])
def mplus_run_combat_log_view(request, season, run_id):
    force_refresh = request.GET.get("refresh") == "1" or request.POST.get("refresh") == "1"
    result = service.resolve_combat_log(season, run_id, force_refresh=force_refresh)
    return JsonResponse(result)

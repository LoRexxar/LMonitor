"""选择日志和选择战斗的公共入口。来源只决定目录数据的读取方式。"""

import re
from hashlib import sha256
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from django.utils import timezone as django_timezone
from django.core.paginator import Paginator
from django.db.models import Q
from django.utils.text import Truncator
from django.http import Http404, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from botend.dashboard import combat_wcl, combat_workbench
from botend.dashboard.combat_logs import endpoint
from botend.models import CombatPublicReportEntry, CombatPublicReportPage, CombatPublicSource, WclUserBinding
from botend.services import combat_log_analysis as analysis
from botend.services import combat_log_archive as archive
from botend.services.combat_log_index import dungeon_detail, needs_boundary_rebuild
from botend.services import combat_loading
from botend.services import combat_public_list_cache as list_cache
from botend.services import combat_wcl_account as wcl, combat_wcl_catalog as catalog


SOURCE_KEYS = ("log", "also", "private_report")
LIST_KEYS = ("source","q","kind","realm","region","name","channel","page","wpage","saved_page")


def fields(params):
    return [(k,v) for k in SOURCE_KEYS for v in dict.fromkeys(params.getlist(k))]


def directory_url(items):
    return reverse("combat_battles") + "?" + urlencode(items)


def back_directory(raw):
    if not raw:
        return ""
    params = QueryDict(raw)
    return directory_url([(k,params[k]) for k in (*LIST_KEYS,"focus") if k in params] + fields(params))


@endpoint("POST")
def refresh_public_page(request, pk, page):
    source = get_object_or_404(CombatPublicSource, user=request.user, pk=pk)
    if not 1 <= page <= 100000:
        raise Http404
    states = CombatPublicReportPage.objects.filter(source=source, page=page)
    started = None if request.POST.get("poll") else list_cache.claim(source, page, request.POST.get("force") == "1")
    if started:
        try:
            identity = {k:getattr(source,k) for k in ("name","kind","realm","region")}
            listing = combat_wcl.public_listing(request, {}, page, identity)
            list_cache.save(source, page, listing, started=started, leased=True)
        finally:
            states.filter(refresh_started=started).update(refresh_started=None)
    state = get_object_or_404(states)
    if state.refresh_started and state.refresh_started > django_timezone.now() - list_cache.LEASE:
        return JsonResponse({"pending":state.refresh_started.isoformat()}, status=202)
    if not state.updated_at or request.POST.get("poll", "") > state.updated_at.isoformat():
        return JsonResponse({"message":"目录尚未更新，请重新尝试。"}, status=503)
    return JsonResponse({"revision":state.revision, "updated":state.updated_at.isoformat(),
                         "label":django_timezone.localtime(state.updated_at).strftime("%m-%d %H:%M")})


def library_page(request, lookup=None, *, private_binding=None):
    q = request.GET
    from botend.services import combat_ptr_samples
    ptr = combat_ptr_samples.catalog(request.user)
    is_ptr = q.get("source") == "ptr"
    if is_ptr and not ptr:
        raise Http404
    selected = [] if is_ptr else fields(q)
    sources = CombatPublicSource.objects.filter(user=request.user).order_by("-pk")
    source_id = q.get("source", "")
    private = source_id == "private" or not source_id and q.get("channel") == "private"
    source = None
    if source_id:
        lookup = None
    if lookup is None and source_id != "uploads" and not private and not is_ptr:
        if source_id and not source_id.isdecimal():
            raise ValueError("日志来源无效。")
        source = get_object_or_404(sources,pk=source_id) if source_id else sources.first()
        if source:
            lookup = {k:getattr(source,k) for k in ("name","kind","realm","region")}
    carry = [(k,q[k]) for k in LIST_KEYS if q.get(k)]
    if source and not source_id:
        carry.append(("source",str(source.pk)))
    state = carry + selected
    if q.get("analyze") and selected:
        return redirect(directory_url(state))
    binding = (private_binding or combat_wcl.binding_for(request.user)) if private else None
    private_available = bool(binding) if private else WclUserBinding.objects.filter(
        user=request.user, wcl_id__isnull=False).exists()
    ctx = dict(ptr_count=len(ptr),sources=sources,source=source,source_id=source_id,private=private,
               query=q.get("q","").strip(),need_selection=bool(q.get("analyze")),
               books=combat_workbench.collections(request.user).select_related("owner").only(
                   "title", "owner__username", "created_at").order_by("-created_at"),
               private_available=private_available)
    if is_ptr:
        ctx["ptr"] = combat_ptr_samples.listing(ptr)
        return render(request, "dashboard/combat_library.html", ctx)
    reports = combat_workbench.visible(request.user).select_related("owner").only(
        "filename", "source_filename", "created_at", "published", "summary", "state", "message", "updated_at", "owner__username").order_by("-created_at","pk")
    if ctx["query"]:
        reports = reports.filter(Q(filename__icontains=ctx["query"]) | Q(source_filename__icontains=ctx["query"])
                                 | Q(summary__activity_index__icontains=ctx["query"]))
    page = Paginator(reports,30).get_page(1 if q.get("filter") else q.get("page"))
    rows = []
    for r in page:
        ready = r.state == "ready" and bool(r.published and r.summary.get("index_version", 0) >= analysis.VERSION)
        key = ("log", str(r.pk))
        owner = r.owner_id == request.user.pk
        status_kind = status_label = status_message = retry_url = resume_url = ""
        detail = ""
        fights = r.summary.get("activity_index")
        if ready:
            primary = [f for f in (fights or ()) if not dungeon_detail(f)]
            names = list(dict.fromkeys(f["name"] for f in (primary or fights or ()) if f.get("name")))
            count = f"{len(primary)} 场" if primary or not fights else f"{len(fights)} 个地下城片段"
            detail = " · ".join(filter(None, (count, "、".join(names[:3]))))
        elif r.state in ("queued", "running"):
            status_kind, status_label = "parsing", "解析中"
            if owner and r.updated_at < django_timezone.now() - archive.LEASE:
                retry_url = reverse("combat_finish", args=[r.pk])
        elif r.state == "failed":
            status_kind, status_label = "failed", "失败"
            status_message = r.message
            detail = Truncator(status_message).chars(120) if status_message else ""
            if owner:
                retry_url = reverse("combat_finish", args=[r.pk])
        elif owner and r.state in ("uploading", "paused"):
            resume_url = reverse("combat_upload") + "?" + urlencode({"resume": r.pk})
        if r.source_filename and r.source_filename != r.filename:
            detail = " · ".join(filter(None, (detail, f"来源 {r.source_filename}")))
        removable = owner and r.state not in ("queued", "running")
        rows.append(dict(field=key[0], value=key[1], title=r.filename, date=r.created_at,
                         source="上传日志", owner=r.owner.username, detail=detail, removable=removable,
                         remove_url=reverse("combat_remove", args=[r.pk]) if removable else "",
                         selectable=ready, url=directory_url(carry+[key]) if ready else resume_url,
                         status_kind=status_kind, status_label=status_label, status_message=status_message,
                         retry_url=retry_url, resume_url=resume_url))
    public_rows = []
    remote_page = 1
    try:
        remote_page = 1 if q.get("filter") else int(q.get("wpage", q.get("page","1") if request.resolver_match.url_name=="combat_wcl" else "1"))
        if not 1 <= remote_page <= 100000:
            raise ValueError("报告页码无效。")
        listing = None
        if private and binding:
            listing = wcl.read(binding,wcl.REPORTS,dict(user=binding.wcl_id,page=remote_page))["reportData"]["reports"]
        elif private:
            ctx["error"] = "请先绑定有权限的 WCL 账号。"
        elif lookup:
            saved = list_cache.read(source, remote_page) if source else None
            refresh = q.get("refresh")
            refresh_in_page = saved and refresh == "1" and request.headers.get("Sec-Fetch-Dest") == "document"
            ctx["force_sync"] = bool(refresh_in_page)
            if not saved or (refresh and not refresh_in_page):
                with combat_loading.navigation(request, public_list=True, source=source) as waiting:
                    if waiting is not None:
                        return waiting
                    combat_loading.message("正在向 WCL 获取公开日志列表。")
                    started = django_timezone.now()
                    try:
                        listing = combat_wcl.public_listing(request,ctx,remote_page,lookup)
                    except wcl.WclError as exc:
                        if not saved or exc.status != 503:
                            raise
                        ctx["list_warning"] = "WCL 暂时无法更新，当前显示上次成功读取的列表。"
                    else:
                        if source and listing is not None:
                            list_cache.save(source, remote_page, listing, started=started)
                            saved = list_cache.read(source, remote_page)
        entries = []
        if source and saved:
            records = CombatPublicReportEntry.objects.filter(Q(page=remote_page) | Q(code__in=saved.codes),
                                                             source=source).order_by("-started_at","code")
            reset_page = q.get("filter") or len(q.getlist("wpage")) > 1
            saved_page = Paginator(records, list_cache.PAGE_SIZE).get_page(1 if reset_page else q.get("saved_page",1))
            entries = [(e.code,e.started_at,e.labels) for e in saved_page]
            ctx.update(list_updated=saved.updated_at, list_revision=saved.revision, saved_page=saved_page,
                       sync_url=reverse("combat_refresh_public_page",args=[source.pk,remote_page]), listed=True,
                       remote_more=saved.has_more or CombatPublicReportPage.objects.filter(
                           source=source, page__gt=remote_page, updated_at__isnull=False).exists())
        elif listing is not None:
            entries = list_cache.summaries(listing)
            ctx.update(remote_more=listing["has_more_pages"],listed=True)
        for code, date, labels in entries:
            key = ("private_report" if private else "also",code)
            url = directory_url(carry+[key])
            public_rows.append(dict(code=code,url=url))
            if ctx["query"].casefold() not in (labels["title"]+labels["detail"]+labels["original"]).casefold():
                continue
            rows.append(dict(field=key[0],value=code,title=labels["title"],date=date,owner=labels["owner"],
                             source="WCL 私有渠道" if private else "WCL 公开",detail=labels["detail"],url=url,selectable=True))
    except (ValueError,wcl.WclError) as exc:
        ctx["error"] = str(exc)
    visible_keys = set()
    for row in rows:
        key = (row["field"],row["value"])
        row["checked"] = key in selected
        if row["selectable"]:
            visible_keys.add(key)
    ctx.update(rows=sorted(rows,key=lambda r:r["date"],reverse=True),page=page,
               has_parsing_uploads=any(row.get("status_kind") == "parsing" for row in rows),
               reports=public_rows,off_page=[s for s in selected if s not in visible_keys],
               selected_count=len(selected), remote_page=remote_page,
               clear_url=reverse("combat_logs")+("?" + urlencode(carry) if carry else ""),
               lookup_fields=[(k,v) for k,v in carry if k in ("kind","name","realm","region") and lookup and not source])
    return render(request,"dashboard/combat_library.html",ctx)


def local_pull(sample, *, url=None):
    start = sample["start_ms"]
    official_end = sample["end_ms"]
    end = official_end if official_end is not None else sample.get("observed_end_ms")
    date = datetime(1, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=start - 86400000) if start and start >= 86400000 else None
    seconds = (end-start)//1000 if start is not None and end is not None else None
    return dict(date=date, result=sample["result"], file=sample["source_log"], name=sample["name"],
                end_only=start is None and official_end is not None, level_label=sample["level_label"],
                level_markers=sample.get("level_markers"),
                opening_only=sample["kind"] == "钥匙" and start is not None and end is None,
                elapsed=f"{seconds//60}:{seconds%60:02d}" if seconds is not None else "—",
                observed_only=official_end is None and seconds is not None,
                url=url or sample["url"], kill=sample["result"] in ("已完成", "击杀"), local=True)


def finish_group(group):
    pulls = group["pulls"]
    pulls.sort(key=lambda p:(p["date"] is None, p["date"]))
    group["kills"] = sum(p["kill"] for p in pulls)
    group["wipes"] = sum(p["result"] in analysis.FAILED_RESULTS for p in pulls)
    group["unsettled"] = sum(p["result"] == "未结算" for p in pulls)
    for number, pull in enumerate(pulls, 1):
        pull["number"] = number


def local_groups(reports):
    samples, _, skipped = analysis.catalog(reports)
    groups, children, fragments, failed_bosses = {}, {}, [], []
    selection = [("log", str(report.pk)) for report in reports]
    for s in samples:
        if s["kind"] == "首领" and s["result"] in analysis.FAILED_RESULTS:
            failed_bosses.append(s)
        if s["parent"]:
            children.setdefault((s["report"].pk, s["parent"]), []).append(s)
    for s in samples:
        if s["parent"]:
            continue
        if s["dungeon_detail"]:
            fragments.append(s)
            continue
        dungeon = s["kind"] == "钥匙"
        map_id = s["game_id"] if s["game_id"] not in ("", "0") else s["name"]
        identity = f"钥匙/{map_id}" if dungeon else s["cohort"]
        group = groups.setdefault(identity,dict(key="local-"+sha256(identity.encode()).hexdigest()[:24],name=s["name"],dungeon=dungeon,
                                  raid=s["raid"],
                                  difficulty=("大秘境" if dungeon else
                                              f"{'团本首领' if s['raid'] else '首领记录'} · 难度 {s['level']}"),
                                  pulls=[],cohorts=set(),source_label="上传日志"))
        group["cohorts"].add(s["cohort"])
        url = s["url"]
        if len(reports)>1:
            url = reverse("combat_workspace")+"?"+urlencode([*selection,
                                                             ("sample",str(s["report"].pk)),("fight",s["id"])])
        group["pulls"].append(dict(local_pull(s, url=url), bosses=children.get((s["report"].pk, s["id"]), ())))
    for g in groups.values():
        cohorts = g.pop("cohorts")
        if len(cohorts) == 1:
            cohort, = cohorts
            items = [*selection, ("cohort", cohort)]
            base = reverse("combat_workspace") + "?"
            g["combined_url"] = base + urlencode(items)
            g["players_url"] = base + urlencode(items + [("mode", "players"), ("target_group", cohort)])
            if g["raid"]:
                g["review_url"] = base + urlencode(items + [("panel", "boss")])
        finish_group(g)
    return list(groups.values()), skipped, fragments, failed_bosses


@endpoint("GET")
def battles(request):
    q = request.GET
    items = fields(q)
    if not items:
        return redirect(reverse("combat_logs")+"?analyze=battle")
    local = combat_workbench.selected_reports(request.user,q)
    groups, skipped, fragments, failed_bosses = local_groups(local)
    for key, title, normal in (("non-key", "非钥匙地下城交战", True), ("fragments", "未归入场次的地下城记录", False)):
        pulls = [local_pull(s) for s in fragments if (s["kind"] == "地下城交战") == normal]
        if pulls:
            group = dict(key=key, name=title, difficulty="地下城记录", supplemental=True, pulls=pulls)
            finish_group(group)
            groups.append(group)
    report_count = len(local)
    picked_ref = ""
    picked_group = ""
    state = [(k,q[k]) for k in LIST_KEYS if q.get(k)]
    library_url = reverse("combat_logs")+"?"+urlencode(state+items)
    try:
        for private,field in ((False,"also"),(True,"private_report")):
            codes = list(dict.fromkeys(q.getlist(field)))
            if not codes:
                continue
            if len(codes)>20 or any(not re.fullmatch(r"[A-Za-z0-9]{16}",c) for c in codes):
                raise ValueError("每个 WCL 渠道最多可选择 20 份有效报告。")
            binding = combat_wcl.binding_for(request.user) if private else None
            if private and not binding:
                raise wcl.AccessDenied("私有报告需要先授权 WCL 账号。")
            combat_loading.message(f"正在读取 {len(codes)} 份 WCL 报告的战斗目录。")
            remote = catalog.fetch_reports(codes,binding)
            report_count += len(remote)
            titles = {r["code"]:r["title_label"] for r in remote}
            members = {r["code"]: {a["id"]: a["name"] for a in (r.get("masterData") or {}).get("actors", ())
                                   if a.get("name")} for r in remote}
            pick = q.get("pick") if len(items) == 1 else None
            if pick == "last" and remote and remote[0]["fights"]:
                pick = remote[0]["fights"][-1]["id"]
            for g in catalog.attempts(remote):
                matching = [r["code"] for r in remote if g["key"] in r["keys"]]
                if not g["dungeon"]:
                    g["review_url"] = combat_wcl.workspace_url(matching,private,group=g["key"],selection=1)
                g.update(key=field+"-"+g["key"],source_label="WCL 私有渠道" if private else "WCL 公开")
                for p in g["pulls"]:
                    for view in p["views"]:
                        view["single_url"] = combat_wcl.single_url(view["code"], view["id"], private, "")
                        view["source_title"] = titles[view["code"]]
                    if pick and any(v["ref"] == f"{codes[0]}.{pick}" for v in p["views"]):
                        picked_ref, picked_group = p["ref"], g["key"]
                    minutes,seconds=divmod(int(p["duration"]),60)
                    p.update(elapsed=f"{minutes}:{seconds:02d}",file=titles[p["code"]],
                             url=combat_wcl.single_url(p["code"],p["id"],private,""))
                    if g["dungeon"]:
                        names = members[p["code"]]
                        p["members"] = list(dict.fromkeys(names[ident] for ident in p["friendlyPlayers"] or () if ident in names))
                groups.append(g)
    except (ValueError,wcl.WclError) as exc:
        status = exc.status if isinstance(exc, wcl.WclError) else 400
        return render(request,"dashboard/combat_battles.html",dict(error=str(exc),listing_url=library_url),status=status)
    panels = list(groups)
    for g in groups:
        location = state+items+[("focus",g["key"])]
        g["focus_url"] = directory_url(location)
        back = urlencode({"back_catalog":urlencode(location)})
        for key in ("review_url","players_url","combined_url"):
            if g.get(key):
                g[key] += "&"+back
        comparisons = {}
        for pull in g["pulls"]:
            pull["url"] += ("&" if "?" in pull["url"] else "?")+back
            for boss in pull.get("bosses", ()):
                boss["wave_url"] = pull["url"] + "&" + urlencode({"wave": -boss["id"]})
                comparisons.setdefault(boss["cohort"], []).append(boss)
            for view in pull.get("views", ()):
                view["single_url"] += ("&" if "?" in view["single_url"] else "?")+back
        g["sidebar_comparisons"] = []
        for cohort, attempts in comparisons.items():
            key = "boss-" + sha256(cohort.encode()).hexdigest()[:24]
            location = state + items + [("focus", key)]
            comparable, _ = analysis.unique_attempts([s for s in attempts if s["comparable_key_boss"]])
            panel = dict(key=key, name=attempts[0]["name"], difficulty=g["name"], dungeon_boss=True,
                         focus_url=directory_url(location), pulls=[local_pull(s, url=s["wave_url"]) for s in attempts])
            if len(comparable) >= 2:
                panel["compare_url"] = reverse("combat_workspace") + "?" + urlencode([
                    *(("log", str(r.pk)) for r in local), ("cohort", cohort), ("panel", "dungeon_boss"),
                    ("bracket", "all"), ("back_catalog", urlencode(location))])
            finish_group(panel)
            g["sidebar_comparisons"].append(panel)
            panels.append(panel)
    active = next((g for g in panels if g["key"]==(q.get("focus") or picked_group)),groups[0] if groups else None)
    back = urlencode({"back_catalog": urlencode(state + items)})
    for boss in failed_bosses:
        if boss["start_ms"] is not None:
            url = boss.get("wave_url") or (analysis.work_url(boss["report"], boss["id"]) + "&" + back)
            boss["attempt_url"] = url
            boss["deaths_url"] = url + "&metric=deaths&panel=events&group=target"
            if boss.get("first_death") is not None:
                boss["first_death_seconds"] = (boss["first_death"] - boss["start_ms"]) / 1000
    failed_bosses.sort(key=lambda s: s["start_ms"] if s["start_ms"] is not None else s["end_ms"])
    rebuild_reports = [r for r in local if r.owner_id == request.user.pk and needs_boundary_rebuild(r.summary)]
    return render(request,"dashboard/combat_battles.html",dict(groups=groups,picker_panels=panels,active=active,report_count=report_count,
                  rebuild_reports=rebuild_reports,failed_bosses=failed_bosses,
                  shared_directory=True,listing_url=library_url,picked=picked_ref,skipped=skipped,pull_count=sum(len(g["pulls"]) for g in groups)))

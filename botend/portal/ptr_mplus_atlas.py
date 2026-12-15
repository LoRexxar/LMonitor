"""公开的 PTR 大秘境怪物数据库与本地图片。"""

import re
from urllib.parse import urlencode

from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.dateparse import parse_datetime
from django.views import View
from django.views.decorators.http import require_safe

from botend.models import PtrAtlasAsset, PtrAtlasBuild, PtrAtlasSample
from botend.services.ptr_mplus_atlas.client_data import REFERENCE_BUILD
from botend.services.ptr_mplus_atlas.mechanics import REVIEWED_REFLECTION
from botend.services.ptr_mplus_atlas.npc_control import control_groups
from botend.services.ptr_mplus_atlas.observations import ZONE


class PtrMplusAtlasView(View):
    def get(self, request):
        builds = list(PtrAtlasBuild.objects.filter(zone_id=ZONE)
                      .order_by('-released_at', '-version').values_list('version', flat=True))
        version = request.GET.get('build') or (builds[0] if builds else '')
        if not version:
            return render(request, 'portal/ptr_mplus_atlas.html')
        build = get_object_or_404(PtrAtlasBuild, version=version, zone_id=ZONE)
        dungeons = list(build.dungeons.order_by('map_id').values('map_id', 'name'))
        selected = request.GET.get('map') or (str(dungeons[0]['map_id']) if dungeons else '')
        dungeon = next((row for row in dungeons if str(row['map_id']) == selected), None)
        if dungeon is None:
            return render(request, 'portal/ptr_mplus_atlas.html', status=404)
        projection = build.dungeons.values_list('projection', flat=True).get(map_id=dungeon['map_id'])
        runs = projection.get('runs', [])
        if 'review' in request.GET:
            return self.review(request.GET['review'], build, dungeon['map_id'], runs)
        for run in runs:
            run['before_release'] = parse_datetime(run['started_at']) < build.released_at
        projection['reflection'] = [
            dict(proof, npc=npc, spell=spell) for (npc, spell), proof in REVIEWED_REFLECTION.items()
            if build.version == REFERENCE_BUILD and any(
                run['code'] == proof['code'] and run['fight'] == proof['fight'] for run in runs
            )
        ]
        url = reverse('portal_ptr_mplus_atlas')
        for row in dungeons:
            row['url'] = f"{url}?{urlencode(dict(build=version, map=row['map_id']))}"
        return render(request, 'portal/ptr_mplus_atlas.html', {
            'build': build, 'builds': builds, 'dungeons': dungeons, 'dungeon': dungeon, 'atlas': projection,
            'asset_url': reverse('portal_ptr_mplus_atlas_asset', args=['0' * 64]),
        })


    def review(self, key, build, map_id, runs):
        match = re.fullmatch(r'([A-Za-z0-9]{16})-(\d{1,8})', key)
        if not match:
            return JsonResponse({'error': '报告或场次格式无效'}, status=404)
        code, fight_id = match[1], int(match[2])
        if not any(run['code'] == code and run['fight'] == fight_id for run in runs):
            return JsonResponse({'error': '当前副本没有这个公开场次'}, status=404)
        sample = get_object_or_404(
            PtrAtlasSample.objects.only('observations'), dungeon__build=build, dungeon__map_id=map_id,
            report_code=code, fight_id=fight_id,
        )
        review = sample.observations.get('review', {})
        return JsonResponse(dict(review, controls=control_groups(sample.observations, by_wave=True),
                                 control_sampled='npc_control' in sample.observations))


@require_safe
def ptr_mplus_atlas_asset(request, digest):
    asset = get_object_or_404(PtrAtlasAsset, pk=digest)
    response = HttpResponse(asset.content, content_type=asset.media_type)
    response['Cache-Control'] = 'public, max-age=31536000, immutable'
    response['ETag'] = f'"{digest}"'
    return response

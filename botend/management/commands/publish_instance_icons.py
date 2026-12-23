"""按已发布报告补齐文件号索引和站内 WebP，默认仅本地预览。"""
from collections import defaultdict
import hashlib
from io import BytesIO
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from PIL import Image
from requests import RequestException

from botend.models import PtrAtlasAsset, WowInstanceChangeReport, WowInstanceIcon
from botend.services.wow_instance_storage import unpack_document
from botend.services import wow_instance_change_icons as icons
from botend.services.journal_source import http_session


MAX_BYTES = 10 * 1024 * 1024


def image_bytes(data):
    if len(data) > MAX_BYTES:
        raise ValueError('图片过大')
    with Image.open(BytesIO(data), formats=['BLP', 'PNG', 'JPEG', 'WEBP']) as image:
        if not (16 <= image.width <= 4096 and 16 <= image.height <= 4096):
            raise ValueError('尺寸异常')
        picture = image.convert('RGBA')
    box = picture.getchannel('A').getbbox()
    if not box:
        raise ValueError('图片全透明')
    picture = picture.crop(box)
    picture.thumbnail((128, 128))
    output = BytesIO()
    picture.save(output, format='WEBP', quality=90)
    return output.getvalue()


def obtain(fid, directory, session, build):
    cache = Path(settings.BASE_DIR) / '.cache/adventure-journal-art'
    paths = [cache / f'{fid}-v2.webp', cache / f'{fid}.webp']
    atlas = Path(settings.BASE_DIR) / '.cache/ptr-mplus-atlas/source' / build / 'icons'
    paths.extend([atlas / f'{fid}.blp', atlas / f'{fid}.jpg'])
    if directory:
        paths = [directory / f'{fid}.{ext}' for ext in ('blp', 'webp', 'png', 'jpg')] + paths
    for path in paths:
        if path.is_file():
            try:
                with path.open('rb') as stream:
                    return image_bytes(stream.read(MAX_BYTES + 1))
            except (ValueError, OSError):
                continue
    if session is None:
        return None
    # 仅允许由已核验 DB2 文件号构造的固定来源，不接收外部 URL 或重定向。
    with session.get(f'https://wago.tools/api/casc/{fid}', params={'version': build}, timeout=(5, 20),
                     allow_redirects=False, stream=True) as response:
        if response.status_code != 200:
            raise ValueError(f'HTTP {response.status_code}')
        data = bytearray()
        for chunk in response.iter_content(65536):
            data.extend(chunk)
            if len(data) > MAX_BYTES:
                raise ValueError('图片过大')
        return image_bytes(data)


def published_reports(ids):
    # 大 JSON 不参与排序。先物化轻量主键序列，再逐篇读取正文并及时释放。
    reports = WowInstanceChangeReport.published()
    keys = reports.order_by('-published_at', '-pk').values_list('pk', flat=True)
    for pk in list(keys.filter(pk__in=ids) if ids else keys[:50]):
        report = reports.filter(pk=pk).only('branch', 'document').order_by().get()
        yield report


class Command(BaseCommand):
    help = '补发布副本改动报告图标。默认仅读取本地证据；--apply 允许补取 Wago 缺件。'

    def add_arguments(self, parser):
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument('--report-id', type=int, action='append')
        target.add_argument('--all-recent', action='store_true', help='最近 50 份已发布报告')
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument('--dry-run', action='store_true')
        mode.add_argument('--apply', action='store_true')
        parser.add_argument('--offline', action='store_true', help='仅使用本地 DB2 与图片缓存')
        parser.add_argument('--asset-dir', type=Path, help='按文件号命名的本地图片目录')

    def handle(self, **options):
        groups = defaultdict(set)
        for report in published_reports(options['report_id']):
            build = report.document['coordinate'].get('to_build')
            if report.branch not in icons.BRANCHES or not icons.BUILD.fullmatch(build or ''):
                self.stderr.write(f'跳过 #{report.pk}，缺少有效来源')
                continue
            keys = groups[report.branch, build]
            for instance in unpack_document(report.document)['instances']:
                keys.update(icons.identities(instance['units']))
        if not groups:
            raise CommandError('没有可处理的已发布报告')
        with http_session() as session:
            for (branch, build), keys in groups.items():
                online = options['apply'] and not options['offline']
                self.publish(branch, build, keys, options, session if online else None)

    def publish(self, branch, build, keys, options, session):
        if session:
            for name, locale in [('SpellMisc', 'enUS'), ('JournalEncounterCreature', 'zhCN')]:
                if not icons.table(branch, build, name, locale):
                    try:
                        icons.source(branch, build).rows(name, locale, row_filter=lambda row: False)
                    except (OSError, ValueError, RequestException) as exc:
                        self.stderr.write(f'{build} {name} 不可用：{exc}')
        files = icons.file_ids(branch, build, keys)
        scope = WowInstanceIcon.objects.filter(branch=branch, build=build)
        existing = {(row.kind, row.entity_id): row for row in scope}
        candidates = dict(WowInstanceIcon.objects.filter(
            branch=branch, build__startswith=icons.major_version(build) + '.', file_id__in=set(files.values()),
            asset__isnull=False).values_list('file_id', 'asset_id'))
        candidates = {**icons.atlas_files(branch, build)[0], **candidates}
        assets, urls = icons.available(branch, build, files, candidates)
        missing = set(files.values()) - assets.keys() - urls.keys()
        new_assets = {}
        for fid in sorted(missing):
            try:
                data = obtain(fid, options['asset_dir'], session, build)
            except Exception as exc:
                self.stderr.write(f'跳过文件 {fid}：{exc}')
                continue
            if data:
                digest = hashlib.sha256(data).hexdigest()
                assets[fid] = digest
                new_assets[digest] = PtrAtlasAsset(digest=digest, media_type='image/webp', content=data)
        updates = []
        for key, fid in files.items():
            previous = existing.get(key)
            digest = assets.get(fid)
            if previous and (previous.file_id, previous.asset_id) == (fid, digest):
                continue
            updates.append(WowInstanceIcon(branch=branch, build=build, kind=key[0], entity_id=key[1],
                                           file_id=fid, asset_id=digest))
        if options['apply']:
            with transaction.atomic():
                PtrAtlasAsset.objects.bulk_create(new_assets.values(), ignore_conflicts=True, batch_size=100)
                WowInstanceIcon.objects.bulk_create(updates, update_conflicts=True,
                    update_fields=['file_id', 'asset'], batch_size=200,
                    **self.conflict_target())
        mode = '发布' if options['apply'] else '预览'
        self.stdout.write(f'{branch} {build} {mode}：身份 {len(keys)}，无文件号 {len(keys)-len(files)}，'
                          f'缺图文件 {len(missing)}，可补 {len(new_assets)}，索引变更 {len(updates)}')
        for kind in ('spell', 'boss', 'trash'):
            total = sum(k == kind for k, _ in keys)
            ready = sum(k == kind and (fid in assets or fid in urls) for (k, _), fid in files.items())
            self.stdout.write(f'{kind} {ready}/{total}')

    @staticmethod
    def conflict_target():
        from django.db import connection
        if connection.features.supports_update_conflicts_with_target:
            return {'unique_fields': ['branch', 'kind', 'entity_id', 'build']}
        return {}

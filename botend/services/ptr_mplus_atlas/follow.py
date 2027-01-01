"""从已完成的 wowxptr 构建事件跟进图鉴。下载、解析均在发布事务之外。"""
from io import StringIO
from pathlib import Path

from django.conf import settings
from django.core.management import call_command

from botend.models import WowWagoBuildEvent
from botend.services.download_retention import download_lock
from botend.services.wow_instance_changes import BUILD
from botend.services.wow_instance_change_icons import source
from botend.services.wow_instance_publication import FINAL_BUILD_STATES
from .client_data import VERIFIED_TABLES, build_sources, verified_sources
from .observations import MAPS
from .storage import current_build, import_client, published_journal, refresh_journal


def order(version):
    return tuple(map(int, version.split('.')))


def latest():
    events = WowWagoBuildEvent.objects.filter(
        branch='wowxptr', locale='enUS', status__in=FINAL_BUILD_STATES).values_list('to_build', flat=True)
    return max((v for v in events if BUILD.fullmatch(v)), key=order, default=None)


def directories(version):
    cache = Path(settings.BASE_DIR) / '.cache'
    staged = cache / 'ptr-mplus-atlas' / 'source' / version
    return cache / 'wago-instance-changes' / 'wowxptr' / version / 'zhCN', staged / 'assets'


def prepare(version, offline, rotation=None, *, remap=False):
    db2, assets = directories(version)
    try:
        build_sources(version, db2, assets)
        if not remap or offline:
            return db2, assets
    except (OSError, ValueError, KeyError, TypeError):
        if offline:
            raise
        # 复用副本改动的断点和清单，缺表时只落盘，不在内存保留全表。
        reader = source('wowxptr', version)
        try:
            verified_sources(version, db2)
        except (OSError, ValueError, KeyError, TypeError):
            for key in VERIFIED_TABLES:
                table, _, locale = key.partition('.')
                reader.rows(table, locale or 'zhCN', row_filter=lambda row: False)
            verified_sources(version, db2)
    call_command('prepare_ptr_atlas_assets', build=version, db2=db2, out=assets,
                 apply=True, rotation=rotation, stdout=StringIO())
    return db2, assets


def follow_ptr(*, offline=False, client=None):
    with download_lock(Path(settings.BASE_DIR) / '.cache' / 'ptr-mplus-atlas' / 'follow'):
        current = current_build()
        version = latest()
        rotation = current.sources.get('rotation') if current else None
        upgrade = version and (not current or order(version) > order(current.pk))
        retry = False
        if client and not offline and (current or version):
            from .rotation import discover_rotation
            try:
                rotation = discover_rotation(client, version if upgrade else current.pk, current)
            except Exception:
                if not current:
                    raise
                # WCL 暂不可用时仍按上次核实的轮换更新 DB2 和手册，不接受任何新区域。
                retry = True
        switched = bool(current and rotation and rotation['zone'] != current.zone_id)
        if upgrade or switched:
            if not upgrade:
                version = current.pk
            db2, assets = prepare(version, offline, rotation, remap=switched)
            result = import_client(version, db2, assets, (), follow=True, rotation=rotation)
            return dict(build=version, upgraded=True, rotation_retry=retry, **result)
        if not current:
            return {'reason': '暂无已完成的 PTR 构建'}
        if client and rotation and not retry and not current.sources.get('timer_sync'):
            from .rotation import adopt_current
            adopt_current(current, rotation)
        release = published_journal(current.pk) if not rotation or {
            row['map'] for row in rotation['maps']} == set(MAPS.values()) else None
        if release and current.sources.get('journal_release') != release.pk:
            result = refresh_journal(current.pk, *directories(current.pk))
            return dict(build=current.pk, journal=release.pk, rotation_retry=retry, changed=sum(v['changed'] for v in result.values()))
        return dict(build=current.pk, unchanged=True, rotation_retry=retry)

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


def prepare(version, offline):
    db2, assets = directories(version)
    try:
        build_sources(version, db2, assets)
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
                     apply=True, stdout=StringIO())
    return db2, assets


def follow_ptr(*, offline=False):
    with download_lock(Path(settings.BASE_DIR) / '.cache' / 'ptr-mplus-atlas' / 'follow'):
        current = current_build()
        version = latest()
        if version and (not current or order(version) > order(current.pk)):
            db2, assets = prepare(version, offline)
            result = import_client(version, db2, assets, (), follow=True)
            return dict(build=version, upgraded=True, **result)
        if not current:
            return {'reason': '暂无已完成的 PTR 构建'}
        release = published_journal(current.pk)
        if release and current.sources.get('journal_release') != release.pk:
            result = refresh_journal(current.pk, *directories(current.pk))
            return dict(build=current.pk, journal=release.pk, changed=sum(v['changed'] for v in result.values()))
        return dict(build=current.pk, unchanged=True)

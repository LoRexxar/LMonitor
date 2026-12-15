"""配装器的正式服与 12.2 PTR 发布身份。"""
import re
from contextlib import contextmanager
from contextvars import ContextVar

from django.db.models import F, Q

from botend.models import SeasonMeta, WowDataUpdateState, WowTalentVersion

PTR_MAJOR_VERSION = '12.2'
PTR_SEASON = 'midnight-ptr-12-2'
PTR_BATCH_PREFIX = 'ptr-12.2:'
_BRANCH = ContextVar('gear_builder_branch', default='retail')


def builder_branch():
    return _BRANCH.get()


@contextmanager
def builder_scope(branch):
    token = _BRANCH.set(branch)
    try:
        yield
    finally:
        _BRANCH.reset(token)


def major_version(build):
    match = re.fullmatch(r'(\d+\.\d+)(?:\.\d+){0,2}', build or '')
    return match.group(1) if match else ''


def active_ptr_build():
    build = WowDataUpdateState.objects.filter(branch='ptr').values_list('published_build', flat=True).first()
    if major_version(build) == PTR_MAJOR_VERSION and WowTalentVersion.objects.filter(
        branch='ptr', is_active=True, current_build__startswith=PTR_MAJOR_VERSION + '.',
    ).exists():
        return build
    return ''


def builder_season():
    if builder_branch() == 'retail':
        from botend.services.gear_builder import active_season
        return active_season()
    return SeasonMeta.objects.filter(
        season_key=PTR_SEASON, is_active=False, game_build__startswith=PTR_MAJOR_VERSION + '.',
        gear_batch_key__startswith=PTR_BATCH_PREFIX + PTR_MAJOR_VERSION + '.',
        gear_sync_report__has_key='preview_digest', gear_sync_status='ready',
    ).first()


def builder_variants(query):
    if builder_branch() == 'ptr':
        from botend.services.ptr_keystone import reference_variants
        return reference_variants(query.filter(
            data_branch='ptr', season__season_key=PTR_SEASON, game_build__startswith=PTR_MAJOR_VERSION + '.',
            metadata__has_key='ptr_item', batch_key=F('season__gear_batch_key'),
        ))
    return query.filter(data_branch='retail').exclude(season__season_key=PTR_SEASON).filter(
        Q(metadata__data_branch__isnull=True) | Q(metadata__data_branch='retail'),
        Q(metadata__ptr_preview__isnull=True) | Q(metadata__ptr_preview=False),
    )

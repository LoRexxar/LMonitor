"""配装器的正式服与 12.2 PTR 发布身份。"""
import re
from contextlib import contextmanager
from contextvars import ContextVar

from django.db.models import F, Q, Value
from django.db.models.functions import Concat

from botend.models import SeasonMeta, WowDataUpdateState, WowTalentVersion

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


def active_ptr_build():
    build = WowDataUpdateState.objects.filter(branch='ptr').values_list('published_build', flat=True).first()
    if re.fullmatch(r'12\.2\.\d+\.\d+', build or '') and WowTalentVersion.objects.filter(
        branch='ptr', is_active=True, current_build=build,
    ).exists():
        return build
    return ''


def builder_season():
    if builder_branch() == 'retail':
        from botend.services.gear_builder import active_season
        return active_season()
    return SeasonMeta.objects.filter(
        season_key=PTR_SEASON, is_active=False, game_build__startswith='12.2.',
        gear_batch_key__startswith=Concat(Value(PTR_BATCH_PREFIX), F('game_build'), Value(':')),
        gear_sync_report__has_key='preview_digest', gear_sync_status='ready',
    ).first()


def builder_variants(query):
    if builder_branch() == 'ptr':
        from botend.services.ptr_keystone import reference_variants
        return reference_variants(query.filter(
            data_branch='ptr', season__season_key=PTR_SEASON, game_build__startswith='12.2.',
            metadata__has_key='ptr_item', batch_key__startswith=Concat(Value(PTR_BATCH_PREFIX), F('game_build'), Value(':')),
        ))
    return query.filter(data_branch='retail').exclude(season__season_key=PTR_SEASON).filter(
        Q(metadata__data_branch__isnull=True) | Q(metadata__data_branch='retail'),
        Q(metadata__ptr_preview__isnull=True) | Q(metadata__ptr_preview=False),
    )

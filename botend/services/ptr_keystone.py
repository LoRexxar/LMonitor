"""Frozen S3 picker publication for the dedicated Hero/Myth rank package."""
from django.db.models import Count, F, Q

from botend.models import WowItemVariantSnapshot as Variant
from botend.services import ptr_fabled
from botend.services.gear_builder_branch import PTR_MAJOR_VERSION, PTR_SEASON, active_ptr_build, major_version
from botend.services.ptr_journal_difficulty import OVERLAY

PREFIX = 'ptr-mplus:'
SCOPE = 'ptr-keystone'
REVIEWED_SHA256 = '46a14da22d0a026693617878a60f6a4ff1d76c921f702ad2a4128f64eb18b397'
REVIEWED_ROWS = 2460


def ranked(variant):
    if variant is None:
        return False
    meta = variant.metadata or {}
    return (meta.get('variant_scope') == SCOPE and 'difficulty_drop' not in meta
            and variant.data_branch == 'ptr' and major_version(variant.game_build) == PTR_MAJOR_VERSION
            and variant.variant_key.startswith(PREFIX) and isinstance(meta.get('keystone'), dict))


def equipment_info(variant):
    # Non-additive: do not put these into Gear Builder's ratings dictionary.
    rank = variant.metadata['keystone']
    info = {k: rank[k] for k in ('damage_school', 'block') if k in rank}
    if 'damage_school' in info:
        info['weapon_speed'] = variant.stats_json['weapon_speed']
    return info


def reserved():
    return Q(variant_key__startswith=PREFIX) | Q(metadata__has_key='keystone')


def approved():
    return Q(variant_key__startswith=PREFIX, metadata__variant_scope=SCOPE,
             metadata__keystone__package=REVIEWED_SHA256, upgrade_track__in=('hero', 'myth'),
             variant_type='drop_equipment', data_branch='ptr', game_build__startswith=PTR_MAJOR_VERSION + '.',
             season__season_key=PTR_SEASON, season__game_build__startswith=PTR_MAJOR_VERSION + '.',
             batch_key=F('season__gear_batch_key'),
             metadata__has_key='ptr_item', source_json__0__type='mythic_plus',
             track_rank__gte=1, track_rank__lte=F('track_max_rank')) & ~Q(metadata__has_key='difficulty_drop')


def picker_state(season):
    """Request-local decision shared by the generation and the actual SELECT."""
    if not (REVIEWED_SHA256 and REVIEWED_ROWS and season and not season.is_active
            and season.season_key == PTR_SEASON and major_version(season.game_build) == PTR_MAJOR_VERSION
            and season.gear_batch_key
            and (season.gear_sync_report or {}).get('preview_digest') == OVERLAY):
        return 'defaults'
    if not hasattr(season, '_keystone_state'):
        counts = Variant.objects.filter(reserved(), season=season, batch_key=season.gear_batch_key).aggregate(
            total=Count('pk'), selectable=Count('pk', filter=approved()))
        complete = counts['total'] == counts['selectable'] == REVIEWED_ROWS and bool(active_ptr_build())
        season._keystone_state = REVIEWED_SHA256 if complete else 'pending'
    return season._keystone_state


def defaults_only():
    return ~reserved() & ~ptr_fabled.reserved()


def reference_variants(query):
    defaults = defaults_only()
    if REVIEWED_SHA256 and REVIEWED_ROWS:
        defaults |= approved()
    if ptr_fabled.REVIEWED_SHA256 and ptr_fabled.REVIEWED_ROWS:
        defaults |= ptr_fabled.approved()
    return query.filter(defaults)


def picker_variants(query, season):
    state = picker_state(season)
    if state == 'defaults':
        return query.filter(defaults_only())
    raid = defaults_only() & Q(metadata__variant_scope='ptr-2-default', source_json__0__type='raid')
    if state == REVIEWED_SHA256:
        raid |= approved()
    if ptr_fabled.picker_state(season) == ptr_fabled.REVIEWED_SHA256:
        raid |= ptr_fabled.approved()
    return query.filter(raid)

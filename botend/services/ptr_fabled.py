"""12.2 PTR 异闻装备的独立发布身份。"""
from pathlib import Path

from django.db.models import Count, Q

from botend.models import WowItemVariantSnapshot as Variant
from botend.services.gear_builder_branch import PTR_SEASON, active_ptr_build
from botend.services.ptr_journal_difficulty import BATCH, BUILD, OVERLAY

PREFIX = 'ptr-fabled:'
SCOPE = 'ptr-fabled'
PACKAGE_PATH = Path(__file__).resolve().parents[1] / 'data' / 'ptr_fabled_71269.json'
REVIEWED_SHA256 = 'f08706731beac7f9898e7c650c3b4d341ada26a7bc08dc7f375abfa353cf2fbe'
REVIEWED_ROWS = 10
MAX_EQUIPPED_FABLED = 4
FABLED_STAT_LABELS = {
    'readiness': '进攻整备',
    'reaping': '趁势收割',
    'chronosurge': '时流涌动',
    'spirit': '精神充盈',
    'vigilance': '防御整备',
    'grit': '坚毅不屈',
    'warding': '聚能结界',
    'critical_overpower': '强效爆击',
}
FABLED_STAT_ORDER = tuple(FABLED_STAT_LABELS)


def is_fabled(variant):
    if variant is None:
        return False
    meta = variant.metadata or {}
    return (variant.data_branch == 'ptr' and variant.game_build == BUILD and variant.batch_key == BATCH
            and variant.variant_key.startswith(PREFIX) and meta.get('variant_scope') == SCOPE
            and isinstance(meta.get('fabled'), dict) and 'difficulty_drop' not in meta)


def fabled_stats(variant):
    return variant.metadata['fabled'].get('stats', []) if is_fabled(variant) else []


def reserved():
    return Q(variant_key__startswith=PREFIX) | Q(metadata__has_key='fabled')


def approved():
    return Q(variant_key__startswith=PREFIX, metadata__variant_scope=SCOPE,
             metadata__fabled__package=REVIEWED_SHA256, upgrade_track='fabled',
             variant_type='drop_equipment', data_branch='ptr', game_build=BUILD, batch_key=BATCH,
             metadata__has_key='ptr_item', source_json__0__type='fabled') & ~Q(metadata__has_key='difficulty_drop')


def picker_state(season):
    if not (REVIEWED_SHA256 and REVIEWED_ROWS and season and not season.is_active
            and season.season_key == PTR_SEASON and season.game_build == BUILD and season.gear_batch_key == BATCH
            and (season.gear_sync_report or {}).get('preview_digest') == OVERLAY):
        return 'defaults'
    if not hasattr(season, '_fabled_state'):
        counts = Variant.objects.filter(reserved(), season=season, batch_key=BATCH).aggregate(
            total=Count('pk'), selectable=Count('pk', filter=approved()))
        complete = counts['total'] == counts['selectable'] == REVIEWED_ROWS and active_ptr_build() == BUILD
        season._fabled_state = REVIEWED_SHA256 if complete else 'pending'
    return season._fabled_state

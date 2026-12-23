"""Journal projections of verified PTR-2 default items, never difficulty facts."""
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

from django.conf import settings

from botend.models import WowItemVariantSnapshot
from botend.services.gear_builder_branch import PTR_BATCH_PREFIX, PTR_SEASON
from botend.services.wow_item_display import STAT_LABELS


@lru_cache(maxsize=1)
def _reviewed_text():
    path = Path(__file__).resolve().parents[1] / 'data' / 'ptr_12_2_item_effects.json'
    return json.loads(path.read_bytes())


def matched_effect(build, item_id, english):
    # A Chinese-looking answer retaining all numbers can still be commentary.
    # Bind reviewed wording to the complete English mechanism, not just numbers.
    return next((row for row in _reviewed_text().get(build, {}).get(str(item_id), ())
                 if english == row['en']), None)


def effect_rows(build, item_id, effects, localized):
    result = []
    for index, effect in enumerate(effects or []):
        english = effect.get('description') or ''
        row = {'description': english}
        if effect.get('ptr_spell_template') and effect.get('item_effect_id'):
            from botend.services.ptr_item_effect_refresh import localized_effect
            proof = effect['ptr_spell_template']
            if proof.get('id') == effect.get('spell_id') and proof.get('en') and proof.get('zh'):
                value = localized_effect(effect)
                if value and value == effect.get('description_zh'):
                    row.update(description_zh=value, ptr_text_sources={'description_zh': 'official'})
            result.append(row)
            continue
        reviewed = matched_effect(build, item_id, english)
        if reviewed:
            row.update(description_zh=reviewed['zh'], ptr_text_sources={'description_zh': reviewed['source']})
        elif index < len(localized):
            # New official spell-template matches carry replayable field evidence.
            existing = localized[index]
            proof = existing.get('ptr_spell_template') or {}
            if (isinstance(proof, dict) and type(proof.get('id')) is int and proof.get('en') and proof.get('zh')
                    and english and existing.get('description') == english):
                from botend.services.item_effect_localization import match_item_effect_templates
                value = match_item_effect_templates(english, proof['id'], proof['en'], proof['zh'])
                if value and value == existing.get('description_zh'):
                    row.update(description_zh=value, ptr_text_sources={'description_zh': 'official'})
        result.append(row)
    return result


def _weapon_stats(variant, ident):
    """Replay already cached, hash-bound native weapons from pre-upgrade batches."""
    from botend.services.wow_item_difficulty_import import _lossless_attributes
    metadata = variant.metadata
    stats = variant.stats_json or {}
    if metadata['ptr_item'].get('item_class_id') != 2 or 'weapon_dps' in stats:
        return stats
    root = Path(getattr(settings, 'PTR_PREVIEW_CACHE_DIR', Path(settings.BASE_DIR) / '.cache' / 'ptr-preview'))
    try:
        raw = (root / variant.game_build / 'wowhead-ptr-2' / f'{ident}.json').read_bytes()
    except FileNotFoundError:
        return stats  # Known stats remain usable; do not synthesize weapon values.
    if hashlib.sha256(raw).hexdigest() != metadata['tooltip_evidence']['sha256']:
        raise ValueError(f'PTR-2 武器提示校验失败：{ident}')
    return _lossless_attributes(json.loads(raw), {'stats': stats, 'primary_options': metadata['primary_stat_values']})[0]


def attach_defaults(drops):
    from botend.models import WowItemSnapshot
    from botend.services.ptr_journal_difficulty import season_variants
    from botend.services.wow_instance_spell_text import is_translated_chinese

    ids = {row['item_id'] for row in drops}
    items = {item.item_id: item for item in WowItemSnapshot.objects.filter(item_id__in=ids)}
    defaults = {}
    for variant in season_variants(ids).filter(metadata__variant_scope='ptr-2-default'):
        defaults.setdefault(variant.item.item_id, variant)
    for row in drops:
        ident = row['item_id']
        item = items.get(ident)
        facts = (item.metadata or {}).get('branch_display', {}).get('ptr', {}) if item else {}
        if (row.get('class_id'), row.get('subclass_id')) == (4, 5):
            row['ptr_cosmetic'] = True
        if not is_translated_chinese(row['name']):
            for name in (facts.get('name_zh'), facts.get('display_name'), item and item.name_zh):
                if is_translated_chinese(name):
                    row.update(ptr_original_name=row['name'], name=name, name_localized=True)
                    break
        variant = defaults.get(ident)
        meta = (variant.metadata.get('ptr_item') or {}) if variant else {}
        icons = list(dict.fromkeys(str(v) for v in (meta.get('icon'), facts.get('icon'),
                     facts.get('tooltip_icon'), row.get('icon'), item and item.icon) if v))
        if icons or variant:
            row['ptr_default'] = dict(icon=icons[0] if icons else '', fallback_icons=icons[1:],
                                      item_level=variant.item_level if variant else None,
                                      cosmetic=bool(row.get('ptr_cosmetic')))


def reference_rows(release, instance_id, source, ids, *, difficulty=None):
    from botend.services.ptr_journal_difficulty import keystone_source, season_variants
    if keystone_source(instance_id, difficulty, source):
        from botend.services.ptr_keystone import approved
        result = _references(season_variants(ids).filter(variant_key__startswith='ptr2-tooltip:'), source['build'])
        missing = set(ids) - result.keys()
        result.update(_references(season_variants(missing).filter(approved()), source['build'], upgraded=True))
        return result

    from botend.services.ptr_journal_difficulty import BUILD, OVERLAY, reviewed_raid
    overlay = release.manifest.get('ptr_overlays', {}).get(str(instance_id)) or {}
    digest = overlay.get('artifact_sha256', '')
    build = source['build']
    if not re.fullmatch(r'[a-f0-9]{64}', digest) or not re.fullmatch(r'12\.2\.\d+\.\d+', build):
        return {}
    catalog_build = build
    if reviewed_raid(overlay, instance_id) and source.get('drop_catalog') == OVERLAY and overlay['source_build'] == build:
        catalog_build, digest = BUILD, OVERLAY
    batch = PTR_BATCH_PREFIX + catalog_build + ':' + digest[:12]
    variants = WowItemVariantSnapshot.objects.filter(
        item__item_id__in=ids, season__season_key=PTR_SEASON, season__is_active=False,
        season__gear_batch_key=batch, season__gear_sync_report__preview_digest=digest,
        season__game_build=build, batch_key=batch, data_branch='ptr', game_build=build,
        variant_type='drop_equipment', variant_key__startswith='ptr2-tooltip:').select_related('item')
    return _references(variants, build)


def _references(variants, build, *, upgraded=False):
    result = {}
    for variant in variants:
        ident, meta = variant.item.item_id, variant.metadata or {}
        if ident in result:
            continue
        evidence, facts = meta.get('tooltip_evidence') or {}, meta.get('ptr_item') or {}
        if not upgraded and (variant.variant_key != f'ptr2-tooltip:{variant.item_level}' or variant.item_level <= 0
                or facts.get('source') != 'wowhead_ptr_2' or meta.get('variant_scope') != 'ptr-2-default'
                or evidence.get('url') != f'https://nether.wowhead.com/ptr-2/tooltip/item/{ident}?locale=enus'
                or not re.fullmatch(r'[a-f0-9]{64}', evidence.get('sha256') or '')):
            continue
        localized = meta.get('ptr_localization') or {}
        effects = effect_rows(build, ident, variant.effects_data, localized.get('effects') or [])
        # 升级档只能使用本档属性，不得借用默认档武器数值。
        values = variant.stats_json if upgraded else _weapon_stats(variant, ident)
        stats = [f'+{value:,} {STAT_LABELS[key]}' for key, value in values.items()
                 if key in STAT_LABELS]
        options = meta.get('primary_stat_values') or {}
        if options:
            # In particular, 282524 has *both* fixed intellect and an adaptive stat.
            stats.append(' 或 '.join(f'+{options[key]:,} {STAT_LABELS[key]}'
                                    for key in ('strength', 'agility', 'intellect') if key in options))
        texts = [e.get('description_zh') or e['description'] for e in effects]
        origins = [e.get('ptr_text_sources', {}).get('description_zh', 'enUS') for e in effects]
        level = variant.item_level
        if not (stats or any(texts)):
            continue
        label = '钥石升级参考' if upgraded else 'PTR-2 默认'
        result[ident] = dict(variant_scope='ptr-keystone' if upgraded else 'ptr-2-default', status='reference', complete=True,
                             item_level=level, stats=stats, effects=texts, effect_text_sources=origins,
                             quality=facts.get('quality'), lines=[f'{label}装等 {level}', *stats, *texts],
                             note=f'{label}变体，非所选难度的掉落装等。' +
                             (' 特效含非官方译文。' if 'machine' in origins else '') +
                             (' 未核实中文的特效保留原文。' if 'enUS' in origins else ''))
    return result

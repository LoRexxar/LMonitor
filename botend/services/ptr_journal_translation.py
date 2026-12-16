"""只在手册发布前批量汉化，原文与译文随同一发布原子切换。"""
from collections import defaultdict

from botend.services.wow_instance_spell_text import (
    clean, is_section_title, is_translated_chinese, needs_translation, resolve,
)


def localize(rows, build, manifest, *, translate_missing):
    from botend.management.commands.sync_instance_change_descriptions import translate

    bosses = [boss for row in rows for boss in row['encounters']]
    sections = [section for boss in bosses for section in boss['sections']]
    names = {s['spell_id']: s['title'] for s in sections if s.get('spell_id')}
    spells, current = resolve('wowxptr', build, names)
    pending = defaultdict(list)

    def offer(row, key, field, spell=None):
        target = row['descriptions'] if field == 'text' else row
        original = target.get(key, '')
        if is_translated_chinese(original):
            return
        if field == 'title' and is_section_title(original):
            original = target[key] = ''
        if spell:
            kind = 'name' if field == 'title' else 'description'
            value = spell.get(kind)
            source = spell.get(kind + '_original')
            # 已译正文必须与当前节原文一致，避免同一法术的其他难度覆盖手册。
            entry = current.get(row.get('spell_id'))
            cached = entry.translations.get(kind, {}) if entry else {}
            if (original and not is_translated_chinese(value) and cached.get('source') == clean(original)
                    and is_translated_chinese(cached.get('zh'))):
                source, value = cached['source'], cached['zh']
            # 节正文可能另有手册补充段落；不能用短法术说明覆盖整段。
            same_text = source and clean(original) == source
            if is_translated_chinese(value) and (not original or same_text or (not source and field == 'title')):
                target[key] = value
                if source:
                    row[field + '_original'] = source
                return
            if not original and value and not is_section_title(value):
                original = target[key] = value
        if needs_translation(original):
            pending[original].append((row, target, key, field))

    for row in rows + bosses:
        offer(row, 'description', 'description')
    for section in sections:
        spell = spells.get(section.get('spell_id'))
        offer(section, 'title', 'title', spell)
        offer(section, '8', 'text', spell)
    for boss in bosses:
        for drop in boss['loot']:
            if drop.get('class_id') not in (2, 4) or drop.get('ptr_cosmetic'):
                offer(drop, 'name', 'name')

    previous = manifest.get('ptr_keystone_translations', {})
    cache = {src: previous[src] for src in pending if is_translated_chinese(previous.get(src))}
    missing = sorted(pending.keys() - cache.keys())
    if translate_missing and missing:
        cache.update(translate(missing))
    manifest['ptr_keystone_translations'] = cache
    for source, value in cache.items():
        for row, target, key, field in pending[source]:
            target[key] = value
            row[field + '_original'] = source
            if field == 'name':
                row.update(name_localized=True, ptr_original_name=source)
    return {'待译': len(missing), '未译': len(pending) - len(cache)}

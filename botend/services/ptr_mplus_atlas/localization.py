"""只在后台投影时读取官方中文和已经校验的翻译。"""
from django.db import transaction

from botend.models import PtrAtlasBuild
from botend.services.wow_instance_spell_text import (
    FIELDS, _indexes, clean, is_section_title, is_translated_chinese, needs_translation, resolve,
)


def fields(projection):
    for unit in projection['units'] + projection['bosses']:
        yield unit, 'name'
        for spell in unit.get('spells', []):
            if isinstance(spell, dict) and spell.get('description_from_spell_id'):
                yield spell, 'description'
        if unit.get('description'):
            yield unit, 'description'
    for spell in projection['spells'].values():
        for field in FIELDS:
            yield spell, field


def localize(projection, translations):
    for item, key in fields(projection):
        value = clean(item.get(key))
        if key == 'name' and is_section_title(value):
            value = clean(item.get('original'))
            if is_section_title(value):
                value = ''
        item[key] = value
        if needs_translation(value) and is_translated_chinese(translations.get(value)):
            item[key + '_original'] = value
            item[key] = translations[value]
            if key != 'description' or not item.get('description_from_spell_id'):
                item[key + '_source'] = 'ai'


def restore_section_names(version, spells, client_spells):
    # 旧资料可能已被节标题覆盖。按法术 ID 批量回读同源的正式名称或已验证译名。
    names = {int(sid): spell.get('name') or '' for sid, spell in spells.items()
             if is_section_title(client_spells.get(sid, {}).get('name'))}
    if not names:
        return
    display, _ = resolve('wowxptr', version, names, exact_build=True)
    for sid, fields_found in display.items():
        if not fields_found.get('name'):
            continue
        spell = spells[str(sid)]
        spell['name'] = fields_found['name']
        if fields_found.get('name_original'):
            spell.update(name_original=fields_found['name_original'], name_source='ai')
        elif is_translated_chinese(spell['name']):
            spell['name_source'] = 'client'


def official_text(version, spells):
    def offer(sid, key, value, rank):
        value = clean(value)
        entry = spells[str(sid)]
        if is_translated_chinese(value) and (not is_translated_chinese(entry.get(key))
                                             or entry.get(key + '_source') in ('translation', 'related')):
            if key == 'description':
                entry.pop('description_from_spell_id', None)
            entry[key] = value
            entry[key + '_source'] = 'client'
            entry.pop('source_text' if key == 'description' else 'original', None)
    if spells:
        _indexes(version, set(map(int, spells)), offer, exact_build=True)


def translation_fields(projection, automatic):
    if not automatic:
        yield from fields(projection)
        return
    # 自动任务只提交客户端目录字段。排除日志兜底、角色、单场、波次及其所有证据。
    for spell in projection.get('spells', {}).values():
        for key in FIELDS:
            if spell.get(key + '_source') != 'wcl':
                yield spell, key
    for unit in projection.get('units', []):
        if unit.get('name_source') == 'client' or (
                unit.get('name_source') == 'wcl' and unit.get('id', 0) > 0
                and unit.get('role') in ('boss', 'enemy', 'summon', 'unknown')
                and unit.get('original') == unit.get('name')):
            yield unit, 'name'
    for boss in projection.get('bosses', []):
        yield boss, 'name'
        yield boss, 'description'


def translate_current(*, automatic=False):
    from botend.management.commands.sync_instance_change_descriptions import translate
    from .storage import current_build

    build = current_build()
    if not build:
        return {'待译': 0, '通过': 0}
    pending = {clean(item.get(key)) for p in build.dungeons.values_list('projection', flat=True)
               for item, key in translation_fields(p, automatic) if needs_translation(item.get(key))}
    pending.discard('')
    missing = sorted(v for v in pending if not is_translated_chinese(build.translations.get(v)))
    # 单轮两批，未通过项轮转到末尾，避免失败项挡住后续原文。
    if automatic and missing:
        cursor = build.sources.get('translation_after', '')
        missing = ([v for v in missing if v > cursor] + [v for v in missing if v <= cursor])[:24]
    updates = translate(missing) if missing else {}
    result = {'待译': len(pending), '通过': len(updates)}
    if not pending:
        return result
    with transaction.atomic():
        locked = PtrAtlasBuild.objects.select_for_update().filter(pk=build.pk).first()
        if not locked or current_build().pk != locked.pk:
            return {'已换版': True}
        for value, text in updates.items():
            if not is_translated_chinese(locked.translations.get(value)):
                locked.translations[value] = text
        if automatic and missing:
            if len(updates) < len(missing):
                locked.sources['translation_after'] = missing[-1]
            else:
                locked.sources.pop('translation_after', None)
        if locked.translations != build.translations or locked.sources != build.sources:
            locked.save(update_fields=['translations', 'sources'])
        for dungeon in locked.dungeons.select_for_update().defer('client_data'):
            changed = False
            for item, key in translation_fields(dungeon.projection, automatic):
                value = clean(item.get(key))
                if value in pending and is_translated_chinese(locked.translations.get(value)):
                    item[key + '_original'] = value
                    item[key] = locked.translations[value]
                    if key != 'description' or not item.get('description_from_spell_id'):
                        item[key + '_source'] = 'ai'
                    changed = True
            if changed:
                dungeon.save(update_fields=['projection'])
    return result

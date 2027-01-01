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


def translate_current():
    from botend.management.commands.sync_instance_change_descriptions import translate
    from .storage import current_build, project_dungeon

    build = current_build()
    if not build:
        raise ValueError('请先导入怪物库')
    pending = {item[key] for p in build.dungeons.values_list('projection', flat=True)
               for item, key in fields(p) if needs_translation(item.get(key))}
    updates = translate(sorted(v for v in pending if not is_translated_chinese(build.translations.get(v))))
    with transaction.atomic():
        build = PtrAtlasBuild.objects.select_for_update().get(pk=build.pk)
        build.translations.update(updates)
        build.save(update_fields=['translations'])
        for dungeon in build.dungeons.all():
            project_dungeon(dungeon)
    return {'待译': len(pending), '通过': len(updates)}

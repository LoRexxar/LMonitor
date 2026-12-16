"""只在后台投影时读取官方中文和已经校验的翻译。"""
from django.db import transaction

from botend.models import PtrAtlasBuild
from botend.services.wow_instance_spell_text import CHINESE, FIELDS, _indexes, clean


def fields(projection):
    for unit in projection['units'] + projection['bosses']:
        yield unit, 'name'
        if unit.get('description'):
            yield unit, 'description'
    for spell in projection['spells'].values():
        for field in FIELDS:
            yield spell, field


def localize(projection, translations):
    for item, key in fields(projection):
        value = clean(item.get(key))
        item[key] = value
        if value and not CHINESE.search(value) and value in translations:
            item[key + '_original'] = value
            item[key] = translations[value]
            item[key + '_source'] = 'ai'


def official_text(version, spells):
    def offer(sid, key, value, rank):
        value = clean(value)
        entry = spells[str(sid)]
        if value and CHINESE.search(value) and (not CHINESE.search(entry.get(key) or '')
                                                or entry.get(key + '_source') == 'translation'):
            entry[key] = value
            entry[key + '_source'] = 'client'
            entry.pop('source_text' if key == 'description' else 'original', None)
    if spells:
        _indexes(version, set(map(int, spells)), offer)


def translate_current():
    from botend.management.commands.sync_instance_change_descriptions import translate
    from .storage import current_build, project_dungeon

    build = current_build()
    if not build:
        raise ValueError('请先导入怪物库')
    pending = {item[key] for p in build.dungeons.values_list('projection', flat=True)
               for item, key in fields(p) if item.get(key) and not CHINESE.search(item[key])}
    updates = translate(sorted(pending - build.translations.keys()))
    with transaction.atomic():
        build = PtrAtlasBuild.objects.select_for_update().get(pk=build.pk)
        build.translations.update(updates)
        build.save(update_fields=['translations'])
        for dungeon in build.dungeons.all():
            project_dungeon(dungeon)
    return {'待译': len(pending), '通过': len(updates)}

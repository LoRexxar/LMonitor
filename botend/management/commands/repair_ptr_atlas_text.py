"""仅校正有跨构建索引证据的图鉴文本，不重新选择样本或计算统计。"""
import hashlib
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from botend.models import PtrAtlasBuild
from botend.services.ptr_mplus_atlas.client_data import build_sources, spell_data
from botend.services.ptr_mplus_atlas.localization import official_text
from botend.services.ptr_mplus_atlas.storage import current_build
from botend.services.wow_instance_spell_text import (
    BUILD, FIELDS, _indexes, clean, is_translated_chinese, major_version, needs_translation,
)


def repair(dungeon, metadata, evidence, translations):
    changes = []
    replacements = {}
    stored = dungeon.client_data['spells']
    projected = dungeon.projection.get('spells', {})
    # 同版直节也可能给英文 DB2 补过中文，不能仅因旧索引同文就认定错版。
    sections = {(str(section['spell']), field, clean(section.get(key)))
                for boss in dungeon.client_data.get('journal', []) for section in boss.get('sections', [])
                if not section.get('linked') for field, key in [('name', 'title'), ('description', 'body')]}
    for sid, item in sorted(stored.items()):
        raw = metadata.get(sid, {})
        for field in FIELDS:
            source = field + '_source'
            old = item.get(field)
            origin = evidence.get((sid, field, old))
            if not origin or item.get(source) != 'client' or raw.get(source) != 'client':
                continue
            if (sid, field, old) in sections:
                continue
            text = clean(raw.get(field))
            translated = translations.get(text) if needs_translation(text) else text
            if not is_translated_chinese(translated) or translated == old:
                continue
            view = projected.get(sid)
            if view is not None and (view.get(field) != old or view.get(source) != 'client'):
                raise CommandError(f'{dungeon.map_id}/{sid} {field} 投影和底稿不一致')
            changes.append(dict(map=dungeon.map_id, spell=sid, field=field, index=origin,
                                before=old, original=text, after=translated))
            item[field] = text
            if field == 'name':
                item['search_alias'] = old
            else:
                replacements[sid, old] = text
            if view is not None:
                view[field] = translated
                if field == 'name':
                    view['search_alias'] = old
                if text != translated:
                    view[field + '_original'] = text
                    view[source] = 'ai'
                else:
                    view.pop(field + '_original', None)
    # 仅同步明确记录了引用 ID 且正文一致的副本，不按同名猜测。
    for scope, rows in [('底稿', stored.values()), ('目录', projected.values()),
                        ('单位', (s for u in dungeon.projection.get('units', []) for s in u['spells']))]:
        for row in rows:
            sid = str(row.get('description_from_spell_id'))
            text = replacements.get((sid, row.get('description')))
            if text and row.get('description_source') == 'related':
                after = translations[text] if scope != '底稿' and needs_translation(text) else text
                changes.append(dict(map=dungeon.map_id, ref=sid, scope=scope, before=row['description'],
                                    after=after))
                row['description'] = text
                if scope != '底稿' and needs_translation(text):
                    row.update(description_original=text, description=translations[text])
    return changes


class Command(BaseCommand):
    help = '按同构建原文及旧索引逐字段核对图鉴，默认只读，--apply 需提供预演摘要。'

    def add_arguments(self, parser):
        parser.add_argument('--build', required=True)
        parser.add_argument('--old-index', action='append', required=True)
        parser.add_argument('--db2', type=Path, required=True)
        parser.add_argument('--assets', type=Path, required=True)
        parser.add_argument('--apply')

    def handle(self, *, build, old_index, db2, assets, apply, **options):
        active = current_build()
        if not active or active.pk != build:
            raise CommandError('请指定当前图鉴构建')
        for old in old_index:
            if (not BUILD.fullmatch(old) or major_version(old) != major_version(build)
                    or tuple(map(int, old.split('.'))) >= tuple(map(int, build.split('.')))):
                raise CommandError('请提供同大版本的旧索引构建')
        try:
            sources = build_sources(build, db2, assets)
        except (ValueError, KeyError, OSError) as exc:
            raise CommandError(str(exc)) from exc
        for key in ('verified_db2', 'supplemental_db2', 'casc'):
            if active.sources.get(key) != sources[key]:
                raise CommandError(f'图鉴来源不符 {key}')
        ids = {int(s) for data in active.dungeons.values_list('client_data', flat=True)
               for s in data['spells'] if s.isdigit() and int(s) > 0}
        evidence = {}

        def offer(sid, field, value, rank):
            value = clean(value)
            if is_translated_chinese(value):
                evidence[str(sid), field, value] = old

        for old in sorted(set(old_index)):
            _indexes(old, ids, offer, exact_build=True)
        if not evidence:
            raise CommandError('旧索引无可核对中文，请核实索引及来源凭据')
        raw = spell_data(db2, assets, ids, build, {})
        metadata = {str(s): raw[s] for s in ids if s in raw}
        official_text(build, metadata)
        with transaction.atomic():
            builds = PtrAtlasBuild.objects
            if apply:
                builds = builds.select_for_update()
            locked = builds.get(pk=build)
            if current_build().pk != build or locked.sources != active.sources:
                raise CommandError('图鉴来源已变更')
            rows = locked.dungeons.order_by()
            changes, updates = [], []
            if apply:
                rows = rows.select_for_update()
            for dungeon in sorted(rows, key=lambda d: d.map_id):
                diff = repair(dungeon, metadata, evidence, locked.translations)
                if diff:
                    changes.extend(diff)
                    updates.append(dungeon)
            for change in changes:
                self.stdout.write(json.dumps(change, ensure_ascii=False))
            if not changes:
                return '无匹配差异，未写入'
            payload = json.dumps([build, locked.sources, changes], sort_keys=True).encode()
            fingerprint = hashlib.sha256(payload).hexdigest()
            if apply:
                if apply != fingerprint:
                    raise CommandError('差分已变化，请重新预演')
                for dungeon in updates:
                    dungeon.save(update_fields=['client_data', 'projection'])
            return f'{"已写入" if apply else "只读预演"} {len(changes)} 项，摘要 {fingerprint}'

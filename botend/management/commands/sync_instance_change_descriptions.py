"""离线投影副本法术文本，仅显式发布时允许翻译缺失项。"""
from collections import defaultdict
import csv
import hashlib
import json
import re

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from botend.management.commands.publish_instance_icons import published_reports
from botend.models import WowInstanceSpellText
from botend.services import wow_instance_spell_text as text
from botend.services.ptr_preview_translation import faithful
from botend.services.wago_skill_diff_presenter import TOKEN, _translate_batch, _valid_translation
from botend.services.wow_instance_change_icons import source
from botend.services.wow_instance_spell_names import frozen_root_names


def csv_text(branch, build, ids):
    """仅在后台读取已校验 CSV，按深度批量补齐引用，不把整张 Spell 常驻 Web 进程。"""
    src = source(branch, build).source
    result = defaultdict(dict)
    found = False
    for locale in ('zhCN', 'enUS'):
        path = src.directory / ('Spell.csv' if locale == 'zhCN' else 'Spell.enUS.csv')
        if not path.is_file():
            continue
        meta = json.loads(path.with_suffix('.csv.manifest.json').read_bytes())
        with path.open(encoding='utf-8-sig', newline='') as stream:
            if (meta['identity'] != src.identity('Spell', locale)
                    or hashlib.file_digest(stream.buffer, 'sha256').hexdigest() != meta['sha256']):
                raise CommandError(f'{path} 身份或摘要不符')
            found = True
            names, descriptions = {}, {}
            pending = set(ids)
            for _ in range(5):
                if not pending:
                    break
                stream.seek(0)
                rows = csv.reader(stream)
                header = next(rows)
                if 'Description_lang' not in header:
                    from botend.controller.plugins.wow.WagoSkillDiffMonitor import WagoSkillDiffMonitor
                    aliases = WagoSkillDiffMonitor._canonical_spell_field_map(header)
                    header = [aliases.get(field, field) for field in header]
                key, desc = header.index('ID'), header.index('Description_lang')
                name = header.index('Name_lang') if 'Name_lang' in header else None
                for row in rows:
                    sid = int(row[key])
                    if sid in pending:
                        descriptions[sid] = row[desc]
                        if name is not None:
                            names[sid] = row[name]
                pending = {int(ref) for sid in pending for ref in text.LINK.findall(descriptions.get(sid, ''))}
                pending -= descriptions.keys()
            for sid in ids:
                for field, value in [('name', text.clean(names.get(sid))), ('description', text.expand(sid, descriptions))]:
                    if value:
                        result[sid].setdefault(field, value)
    return result if found else None


def translate(sources):
    # 沿用技能报告的 GLMClient(scope='translation') 和占位符门禁，数字只在校验后回填。
    result = {}
    for start in range(0, len(sources), 12):
        batch = sources[start:start + 12]
        packed, numbers = [], []
        for value in batch:
            tokens = []
            def protect(match):
                tokens.append(match[0])
                return f'[[DIFF_{len(tokens)-1}]]'
            packed.append(re.sub(r'[-+]?\d+(?:[.,]\d+)*%?', protect, value))
            numbers.append(tokens)
        answers = _translate_batch(packed)
        for original, prompt, tokens, answer in zip(batch, packed, numbers, answers):
            if not _valid_translation(prompt, answer) or TOKEN.findall(prompt) != TOKEN.findall(answer):
                continue
            value = TOKEN.sub(lambda m: tokens[int(m['index'])], answer)
            if faithful(original, value) and text.clean(value) == value:
                result[original] = value
    return result


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument('--report-id', type=int, action='append')
        target.add_argument('--all-recent', action='store_true', help='最近 50 份已发布报告')
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument('--dry-run', action='store_true')
        mode.add_argument('--apply', action='store_true', help='写入本地投影并调用已配置的翻译服务')
        parser.add_argument('--offline', action='store_true', help='只用本地资料，不调用翻译服务')

    def handle(self, **options):
        groups = defaultdict(dict)
        for report in published_reports(options['report_id']):
            build = report.document['coordinate'].get('to_build')
            if report.branch not in text.BRANCHES or not text.BUILD.fullmatch(build or ''):
                continue
            for instance in report.document['instances']:
                for unit in instance['units']:
                    for spell in unit['spells']:
                        if spell['id'] and any(r['player_fields'] or r['action'] in ('新增', '移除', '移除记录')
                                               for r in spell['records']):
                            groups[report.branch, build][spell['id']] = frozen_root_names(report.branch, spell)[0]
        if not groups:
            raise CommandError('没有可处理的已发布技能')
        for (branch, build), names in groups.items():
            official = csv_text(branch, build, names)
            display, current = text.resolve(branch, build, names, official=official)
            pending = defaultdict(list)
            for sid, fields in display.items():
                for field in text.FIELDS:
                    value = fields.get(field)
                    if value and not text.CHINESE.search(value) and '[[' not in value:
                        pending[value].append((sid, field))
            translated = translate(sorted(pending)) if options['apply'] and not options['offline'] else {}
            changes = defaultdict(dict)
            for original, zh in translated.items():
                for sid, field in pending[original]:
                    changes[sid][field] = dict(source=original, zh=zh)
            updates = []
            for sid in names:
                row = current.get(sid) or WowInstanceSpellText(branch=branch, build=build, spell_id=sid)
                local = official.get(sid, {}) if official is not None else row.official
                if row.official != local or sid in changes:
                    row.official = local
                    row.translations.update(changes[sid])
                    updates.append(row)
            if options['apply'] and updates:
                target = {'unique_fields': ['branch', 'spell_id', 'build']} if connection.features.supports_update_conflicts_with_target else {}
                WowInstanceSpellText.objects.bulk_create(updates, update_conflicts=True, batch_size=200,
                    update_fields=['official', 'translations'], **target)
            mode = '发布' if options['apply'] else '预览'
            missing = sum(not display[sid].get('description') for sid in names)
            self.stdout.write(f'{branch} {build} {mode}：根技能 {len(names)}，无说明 {missing}，'
                              f'待译文本 {len(pending)}，通过 {len(translated)}，变更 {len(updates)}')

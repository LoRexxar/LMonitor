"""中央技能展示资料：后台一次合成，页面批量只读，不按构建号匹配。"""
from collections import defaultdict
from contextlib import closing
from copy import copy
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from botend.services.talent_source_retention import protect_sources
import csv
import hashlib
import json
import os
import re
import sqlite3
import tempfile

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from botend.models import WowSpellSnapshot, WowSpellEffectSnapshot, WowTalentNodeMetadata
from botend.wow.branches import data_branch, spell_branch, spell_branch_aliases
from botend.wow.spell_text import SpellTextResolver
from botend.wow.talents.versioning import TalentVersionResolver


def context_key(class_name='', spec_name='', node_id=None):
    key = '/'.join(re.sub(r'[\s_-]+', '', str(v or '').casefold()) for v in (class_name, spec_name))
    return f'{key}/{node_id}' if node_id else key


def node_spell_id(node):
    """节点编号不是技能编号；只接受明确关联或完整的技能描述引用。"""
    sid = getattr(node, 'display_spell_id', None)
    if sid:
        return sid
    sid = getattr(node, 'spell_id', None)
    if sid and not (getattr(node, 'tree_type', '') == 'hero_anchor' and sid == getattr(node, 'node_id', None)):
        return sid
    text = getattr(node, 'description_zh', '') or getattr(node, 'description', '') or ''
    match = re.fullmatch(r'\s*\$@spelldesc(\d+)\s*', text)
    return int(match[1]) if match else None


def plain_text(value):
    """兼容未回填的普通文本；未解析模板不在请求期间计算或泄漏。"""
    text = ' '.join(str(value or '').split())
    return '' if '$' in text or re.search(r'\?[!()asc\d].*\[', text) else text


def _ptr_spell_name_index(build):
    if not re.fullmatch(r'\d+\.\d+\.\d+\.\d+', build):
        raise ValueError('PTR 技能名称索引必须使用完整构建号')
    return Path(settings.BASE_DIR) / '.cache' / 'simc-ptr-spell-names' / f'{build}.sqlite3'


def _spell_name_index_proof(db, build):
    row = db.execute('SELECT branch, build, locale, sha256, rows FROM source').fetchone()
    if (not row or row[:3] != ('ptr', build, 'zhCN') or not re.fullmatch(r'[0-9a-f]{64}', row[3])
            or type(row[4]) is not int or row[4] <= 0):
        raise ValueError('PTR 技能名称索引缺少同构建来源凭据')
    return {'game_build': build, 'source_sha256': row[3]}


def ptr_spell_name_source(build):
    path = _ptr_spell_name_index(build)
    if not path.is_file():
        raise ValueError(f'尚未准备 PTR {build} 中文名称索引，请先运行 sync_central_spell_display')
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        return _spell_name_index_proof(db, build)


def ptr_talent_display_version(build):
    """现役标记不能替代绑定源的构建身份。"""
    try:
        version = TalentVersionResolver.resolve(version_key='ptr')
    except ValueError:
        return None
    if version.current_build != build:
        return None
    if version.source_dir:
        try:
            manifest = json.loads((Path(version.source_dir) / 'manifest.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        identities = [row.get('identity') or {} for row in manifest.values()
                      if isinstance(row, dict)] if isinstance(manifest, dict) else []
        if not identities or any(row.get('build') != build or row.get('branch') != 'ptr' for row in identities):
            return None
    return version


def prepare_ptr_spell_names(build, cache_root, *, apply=False):
    """从经过构建、条数和哈希验证的 Wago 全表准备只读 ID 索引。"""
    from botend.services.journal_source import WagoJournalSource

    target = _ptr_spell_name_index(build)
    if apply:
        target.parent.mkdir(parents=True, exist_ok=True)
    source = WagoJournalSource(build, cache_root, branch='ptr', segmented=False)
    with tempfile.TemporaryDirectory(dir=target.parent if apply else None) as tmp:
        candidate = Path(tmp) / target.name
        with closing(sqlite3.connect(candidate if apply else ':memory:')) as db, db:
            db.execute('CREATE TABLE name (id INTEGER PRIMARY KEY, zh TEXT NOT NULL, description TEXT, aura TEXT)')
            rows = []

            def collect(row):
                spell_id = int(row['ID'])
                if spell_id <= 0:
                    raise ValueError('Wago Spell 含无效 ID')
                zh = row['Name_lang'].strip()
                fields = (zh, plain_text(row.get('Description_lang')), plain_text(row.get('AuraDescription_lang')))
                chinese = tuple(text if re.search(r'[\u3400-\u9fff]', text) else '' for text in fields)
                if any(chinese):
                    rows.append((spell_id, *chinese))
                    if len(rows) == 2000:
                        db.executemany('INSERT INTO name VALUES (?, ?, ?, ?)', rows)
                        rows.clear()
                return False

            source.table('Spell', 'zhCN', row_filter=collect, required_fields=('Name_lang',))
            db.executemany('INSERT INTO name VALUES (?, ?, ?, ?)', rows)
            count = db.execute("SELECT count(*) FROM name WHERE zh <> ''").fetchone()[0]
            if not count:
                raise ValueError('Wago Spell 未提供有效中文名称')
            proof = source.manifest['Spell']
            db.execute('CREATE TABLE source (branch TEXT, build TEXT, locale TEXT, sha256 TEXT, rows INTEGER)')
            db.execute('INSERT INTO source VALUES (?, ?, ?, ?, ?)',
                       ('ptr', build, 'zhCN', proof['sha256'], proof['rows']))
        if apply:
            os.replace(candidate, target)
    return {'branch': 'ptr', 'game_build': build, 'rows': proof['rows'],
            'chinese_names': count, 'sha256': proof['sha256'], 'index': str(target)}


class SpellDisplayReader:
    """一个请求内按缺失 ID 批量取中央资料，没有写库和联网操作。"""
    def __init__(self, branch='retail', *, game_build=''):
        self.branch = data_branch(branch)
        self.game_build = game_build
        self.rows = {}
        self.english = {}
        self.official_display = {}
        self.name_source = None

    def preload(self, spell_ids):
        ids = {int(sid) for sid in spell_ids if sid and str(sid).isdigit() and int(sid) not in self.rows}
        if not ids:
            return
        self.rows.update(dict.fromkeys(ids))
        query = WowSpellSnapshot.objects.filter(
            branch=spell_branch(self.branch), locale__in=('zhCN', 'enUS'), spell_id__in=ids)
        if self.game_build:
            query = query.filter(snapshot_build=self.game_build)
        for row in query:
            if row.locale == 'enUS':
                self.english[row.spell_id] = row
            if row.locale == 'zhCN' or self.rows[row.spell_id] is None:
                self.rows[row.spell_id] = row
        if self.branch == 'ptr' and self.game_build:
            path = _ptr_spell_name_index(self.game_build)
            if path.is_file():
                with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
                    proof = _spell_name_index_proof(db, self.game_build)
                    if self.name_source is not None and self.name_source != proof:
                        raise ValueError('同一次 PTR 技能名称读取期间来源已变化')
                    self.name_source = proof
                    values = sorted(ids)
                    for start in range(0, len(values), 500):
                        batch = values[start:start + 500]
                        placeholders = ','.join('?' for _ in batch)
                        self.official_display.update(
                            (sid, (zh, description, aura)) for sid, zh, description, aura in db.execute(
                                f'SELECT id, zh, description, aura FROM name WHERE id IN ({placeholders})', batch))

    def get(self, spell_id, *, class_name='', spec_name='', node_id=None):
        if not spell_id:
            return {}
        self.preload([spell_id])
        spell_id = int(spell_id)
        result = self._get_row(spell_id, class_name=class_name, spec_name=spec_name, node_id=node_id)
        official = self.official_display.get(spell_id)
        if official:
            zh, description, aura = official
            if zh:
                result.update(name=zh, name_zh=zh)
            if description:
                result['description_zh'] = description
            if aura:
                result['aura_description_zh'] = aura
        if self.game_build:
            for key in ('name_zh', 'description_zh', 'aura_description_zh'):
                text = result.get(key) or ''
                if text and not re.search(r'[\u3400-\u9fff]', text):
                    result[key] = ''
        return result

    def _get_row(self, spell_id, *, class_name, spec_name, node_id):
        row = self.rows.get(spell_id)
        if not row:
            return {}
        data = row.display_data or {}
        contexts = data.get('contexts') or {}
        if data.get('default') and (not self.game_build or data.get('game_build') == self.game_build):
            result = dict(data['default'])
            for key in (context_key(class_name, spec_name), context_key(class_name, spec_name, node_id)):
                result.update(contexts.get(key) or {})
            return result
        en = self.english.get(spell_id)
        zh = row.name_zh
        if self.game_build and not zh and row.locale == 'zhCN' and re.search(r'[\u3400-\u9fff]', row.name):
            zh = row.name
        description, aura = plain_text(row.description), plain_text(row.aura_description)
        description_en = plain_text(en.description) if en else ''
        aura_en = plain_text(en.aura_description) if en else ''
        if self.game_build and row.locale == 'zhCN':
            if not description_en and not re.search(r'[\u3400-\u9fff]', description):
                description_en = description
            if not aura_en and not re.search(r'[\u3400-\u9fff]', aura):
                aura_en = aura
        return {'name': zh or row.name, 'name_zh': zh,
                'name_en': en.name if en else (row.name if not re.search(r'[\u3400-\u9fff]', row.name) else ''),
                'description_zh': description if row.locale == 'zhCN' else '', 'description': description_en,
                'aura_description_zh': aura if row.locale == 'zhCN' else '', 'aura_description': aura_en,
                'icon': row.icon}


class CentralTextResolver(SpellTextResolver):
    """历史分支别名只在后台归并，缺失引用仍不得跨正式服和测试服。"""
    def _node_override(self, entry_id):
        """绑定原源的 Entry → Definition override；不把旧渲染正文当 override。"""
        if not self.dump_dir:
            return ''
        if not hasattr(self, '_node_override_cache'):
            overrides = {}
            try:
                with self._dump_file('TraitNodeEntry.csv').open(encoding='utf-8-sig', newline='') as handle:
                    entries = {int(row['ID']): int(row.get('TraitDefinitionID') or 0)
                               for row in csv.DictReader(handle)}
                with self._dump_file(f'TraitDefinition_{self.locale}.csv').open(
                        encoding='utf-8-sig', newline='') as handle:
                    definitions = {int(row['ID']): row.get('OverrideDescription_lang') or ''
                                   for row in csv.DictReader(handle)}
                overrides = {entry: definitions.get(definition, '') for entry, definition in entries.items()}
            except OSError:
                # 历史绑定目录可缺可选表；内存不足等执行失败不能伪装成无原源。
                pass
            self._node_override_cache = overrides
        return self._node_override_cache.get(entry_id, '')

    def _spell_snapshot(self, spell_id):
        result = super()._spell_snapshot(spell_id)
        checked = self.__dict__.setdefault('_alias_spell_checked', set())
        if any(result.values()) or spell_id in checked:
            return result
        checked.add(spell_id)
        row = WowSpellSnapshot.objects.filter(spell_id=spell_id, locale=self.locale,
            branch__in=spell_branch_aliases(self.branch)).exclude(branch=self.branch).order_by('-updated_at', '-pk').first()
        if row:
            result = {key: getattr(row, key) for key in ('name', 'name_zh', 'description', 'aura_description')}
            self._spell_cache[spell_id] = result
        return result

    def _effects(self, spell_id):
        result = super()._effects(spell_id)
        checked = self.__dict__.setdefault('_alias_effect_checked', set())
        if result or spell_id in checked:
            return result
        checked.add(spell_id)
        rows = list(WowSpellEffectSnapshot.objects.filter(spell_id=spell_id, locale=self.locale,
            branch__in=spell_branch_aliases(self.branch)).exclude(branch=self.branch).order_by('-updated_at', '-pk'))
        if rows:
            selected_branch = rows[0].branch
            result = {row.effect_index: {key: getattr(row, key) for key in
                      ('base_points', 'coefficient', 'pvp_multiplier')} for row in rows if row.branch == selected_branch}
            self._effect_cache[spell_id] = result
        return result


def _unique_projection(projections):
    """共享技能有不同节点语义时只合并一致字段，避免随机取错说明。"""
    fields = set().union(*(row.keys() for row in projections)) if projections else set()
    return {key: next(iter(values)) if len(values) == 1 else '' for key in fields
            if (values := {row.get(key, '') for row in projections if row.get(key, '')})}


@lru_cache(maxsize=1)
def _ptr_text_reviews():
    path = Path(__file__).resolve().parents[1] / 'data' / 'ptr_spell_text_71601.json'
    return json.loads(path.read_bytes())


def _apply_ptr_review(target, build, default):
    """按构建、技能和合成前的完整字段复核。上游提供新译文后自动让位。"""
    if build != '12.2.0.71601' or not target or target.snapshot_build != build:
        return None
    entry = _ptr_text_reviews().get(str(target.spell_id))
    if not entry:
        return None
    expected, source, fields = entry
    raw = json.dumps(default, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    if hashlib.sha256(raw).hexdigest() != expected:
        return None
    changes = dict(fields)
    if 'name_zh' in changes:
        changes['name'] = changes['name_zh']
    original = {key: default[key] for key in changes}
    default.update(changes)
    return {'source': source, 'build': build, 'original': original}


@protect_sources
@transaction.atomic
def sync_spell_display(*, branch='retail', apply=False, batch_size=200, spell_ids=None, notify_aggregation=True):
    """合并当前分支资料；预览不写库，相同结果不更新，重复运行不增加副本。"""
    from botend.wow.talents.metadata import AUTHORITATIVE_TALENT_SOURCES, TalentMetadataProvider

    if batch_size < 1:
        raise ValueError('批次大小必须大于零')
    branch = data_branch(branch)
    try:
        version = TalentVersionResolver.resolve(version_key=branch)
    except ValueError:
        version = None
    if apply and version:
        version = type(version).objects.select_for_update().get(pk=version.pk)
    nodes = WowTalentNodeMetadata.objects.filter(talent_version=version) if version else WowTalentNodeMetadata.objects.none()
    by_spell = defaultdict(list)
    for node in nodes:
        sid = node_spell_id(node)
        if sid:
            by_spell[int(sid)].append(node)
    query = WowSpellSnapshot.objects.filter(branch__in=spell_branch_aliases(branch))
    supplements = defaultdict(list)
    for row in WowTalentNodeMetadata.all_objects.filter(localization_only=True, name_kind='spell',
            talent_version__branch=branch, reference_id__isnull=False).order_by('pk'):
        supplements[row.reference_id].append(row)
    ids = set(query.values_list('spell_id', flat=True)) | by_spell.keys() | supplements.keys()
    if spell_ids is not None:
        ids &= set(map(int, spell_ids))
    ids = sorted(ids)
    provider = TalentMetadataProvider(talent_version=version, compile_display=True)
    resolvers = {locale: CentralTextResolver(locale=locale, branch=spell_branch(branch),
                 dump_dir=getattr(version, 'source_dir', '') or None, allow_legacy_dump=False) for locale in ('zhCN', 'enUS')}
    provider._spell_text_resolvers = resolvers
    report = dict(branch=branch, scanned=len(ids), created=0, updated=0, unchanged=0, incomplete=0)
    for start in range(0, len(ids), batch_size):
        chunk = ids[start:start + batch_size]
        sources = defaultdict(dict)
        targets = {}
        rows = list(query.filter(spell_id__in=chunk).order_by('updated_at', 'pk'))
        # 规范来源优先；历史别名只用于一次性归并补缺，不跨业务分支。
        rows.sort(key=lambda row: row.branch == spell_branch(branch))
        for row in rows:
            combined = copy(row)
            previous = sources[row.spell_id].get(row.locale)
            if previous:
                for key in ('name', 'name_zh', 'description', 'aura_description', 'icon'):
                    if not getattr(combined, key):
                        setattr(combined, key, getattr(previous, key))
            sources[row.spell_id][row.locale] = combined
            if row.branch == spell_branch(branch) and row.locale == 'zhCN':
                targets[row.spell_id] = row
        creates, updates = [], []
        for sid in chunk:
            source = sources[sid]
            default = dict.fromkeys(('name', 'name_en', 'name_zh', 'description', 'description_zh',
                                     'aura_description', 'aura_description_zh', 'icon'), '')
            templates = {}
            for locale, suffix in (('zhCN', '_zh'), ('enUS', '')):
                raw = source.get(locale)
                resolver = resolvers[locale]
                # Bound DB2 is raw source; an empty central row is only a projection target.
                templates[locale] = resolver._csv_spell_desc(sid) if resolver.dump_dir else ''
                default['description' + suffix] = resolver.resolve(
                    templates[locale] or (raw.description if raw else ''), sid)
                if raw:
                    default['name' + suffix] = raw.name_zh or raw.name if suffix else raw.name
                    default['aura_description' + suffix] = resolver.resolve(raw.aura_description, sid)
                    default['icon'] = default.get('icon') or raw.icon
                    if raw.name and not re.search(r'[\u3400-\u9fff]', raw.name):
                        default['name_en'] = raw.name
                bound_name = resolver._csv_spell_name(sid) if resolver.dump_dir else ''
                if bound_name:
                    default['name' + suffix] = bound_name
                    if locale == 'enUS':
                        default['name_en'] = bound_name
            names = supplements[sid]
            current_names = [row for row in names if version and row.talent_version_id == version.pk]
            names = current_names or names
            if names and len({row.name_zh for row in names if row.name_zh}) == 1:
                supplement = next(row for row in names if row.name_zh)
                default['name_zh'] = supplement.name_zh
                default['name_en'] = supplement.name or default['name_en']
                default['icon'] = supplement.icon or default['icon']
            contexts, spec_rows = {}, defaultdict(list)
            for node in by_spell[sid]:
                candidate = copy(node)
                for field, locale in (('description_zh', 'zhCN'), ('description', 'enUS')):
                    raw = source.get(locale)
                    template = resolvers[locale]._node_override(node.node_id) or templates[locale]
                    # Only generated DB2 rows are superseded by bound source. Preserve
                    # explicit/manual prose; compile templates with the node's spec/aura context.
                    if template and (node.source in AUTHORITATIVE_TALENT_SOURCES or not getattr(candidate, field)):
                        setattr(candidate, field, template)
                    elif raw and raw.description and not getattr(candidate, field):
                        setattr(candidate, field, raw.description)
                projected = provider._as_dict(candidate)
                final = {key: projected.get(key, '') for key in
                         ('name', 'name_zh', 'icon', 'description', 'description_zh')}
                final['name_en'] = candidate.name if not re.search(r'[\u3400-\u9fff]', candidate.name) else ''
                for key, value in default.items():
                    if not final.get(key):
                        final[key] = value
                contexts[context_key(node.class_name, node.spec_name, node.node_id)] = final
                spec_rows[context_key(node.class_name, node.spec_name)].append(final)
            for key, values in spec_rows.items():
                contexts[key] = _unique_projection(values)
            shared = _unique_projection(list(contexts.values()))
            for key, value in shared.items():
                if not default.get(key):
                    default[key] = value
            if not re.search(r'[\u3400-\u9fff]', default.get('name_zh') or ''):
                default['name_zh'] = ''
            default['name'] = default.get('name_zh') or default.get('name') or default.get('name_en', '')
            # 相同字段只存一份。专精保存与公共资料的差值，节点仅保存额外差异。
            compact = {}
            for key, value in contexts.items():
                parent = contexts.get(key.rsplit('/', 1)[0], default) if key.count('/') == 2 else default
                delta = {field: text for field, text in value.items() if parent.get(field, '') != text}
                if delta:
                    compact[key] = delta
            target = targets.get(sid)
            review = None
            if branch == 'ptr' and version and not compact:
                review = _apply_ptr_review(target, version.current_build, default)
            projections = [default] if review else [default, *contexts.values()]
            incomplete = any('$' in str(value) for item in projections for value in item.values())
            incomplete = incomplete or not default.get('name_zh') or not any(
                re.search(r'[\u3400-\u9fff]', row.get('description_zh') or '') for row in projections)
            report['incomplete'] += int(incomplete)
            payload = {'default': default, 'contexts': compact,
                       'source': 'wago+talent_supplement', 'branch': branch,
                       'status': 'partial' if incomplete else 'ready'}
            if review:
                payload.update(ptr_text_review=review, game_build=review['build'])
            if target is None:
                target = WowSpellSnapshot(branch=spell_branch(branch), locale='zhCN', spell_id=sid,
                                          display_data=payload)
                creates.append(target)
                report['created'] += 1
            elif target.display_data != payload:
                target.display_data = payload
                updates.append(target)
                report['updated'] += 1
            else:
                report['unchanged'] += 1
        if apply:
            WowSpellSnapshot.objects.bulk_create(creates, batch_size=batch_size)
            # 合成不能改变原始资料时间，否则下次会误把合成当成上游更新。
            WowSpellSnapshot.objects.bulk_update(updates, ['display_data'], batch_size=batch_size)
    if apply and notify_aggregation and branch == 'retail' and (report['created'] or report['updated']):
        from botend.models import MonitorTask
        # 现有后台任务负责原子发布聚合文件，合并命令不直接覆盖页面缓存。
        MonitorTask.objects.filter(name='SpecDetailAggregationMonitor', is_active=True).update(
            last_scan_time=timezone.now() - timedelta(days=365))
    return report

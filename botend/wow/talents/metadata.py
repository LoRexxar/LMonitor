# -*- coding: utf-8 -*-
"""
WoW 天赋元数据提供层

第一版先使用本地数据库缓存：
1. wow_talent_node_metadata
2. wow_spell_snapshot

未来可以在这里继续扩展到外部抓取源。
"""

from __future__ import annotations

from botend.services.talent_source_retention import protect_sources
import csv
from functools import lru_cache
import os
from dataclasses import dataclass, field
import re
from typing import Any

from botend.models import WowSpellSnapshot, WowTalentNodeMetadata
from botend.constants.wow import SPEC_ACTIVE_AURA_IDS, SPEC_CONDITION_INDEX, SPEC_IDENTITY_MAP
from botend.wow.spell_text import SpellTextResolver
from botend.wow.talents.grants import PTR_VISIBILITY_REVISION
from botend.wow.talents.icon_source import ptr_talent_display_icon
from botend.wow.talents.versioning import TalentVersionResolver

STRUCTURAL_FIELDS = {'tree_type', 'row', 'column', 'max_points', 'parents', 'db2_subtree_id'}
# Wowhead 同步只补充 DB2 行的名称、说明和图标，组合来源仍保留完整 DB2 结构权威性。
AUTHORITATIVE_TALENT_SOURCES = {
    'db2_backfill',
    'db2_repair',
    'db2',
    'db2+wowhead_live',
}


def normalize_talent_option_spell_id(node):
    """返回用于判断二选一候选项的真实展示 spell id。"""
    value = node.get('display_spell_id') or node.get('spell_id')
    try:
        parsed = int(value)
    except Exception:
        return None
    return parsed if parsed > 0 else None


def is_authoritative_talent_source(node):
    return (node.get('source') or '') in AUTHORITATIVE_TALENT_SOURCES


def dedupe_talent_option_nodes(nodes):
    """去掉旧采集源和 DB2 回填源混在一起时的等价重复节点。"""
    grouped = {}
    for node in nodes:
        option_spell_id = normalize_talent_option_spell_id(node)
        if option_spell_id is None:
            key = ('node', node.get('node_id') or node.get('talent_id') or node.get('spell_id'))
        else:
            key = ('spell', option_spell_id)
        current = grouped.get(key)
        if current is None:
            grouped[key] = node
            continue
        if _talent_source_priority(node) > _talent_source_priority(current):
            grouped[key] = node
    return list(grouped.values())


def _talent_source_priority(node):
    score = 0
    if is_authoritative_talent_source(node):
        score += 10
    if node.get('icon'):
        score += 2
    if node.get('name'):
        score += 1
    if node.get('description') or node.get('description_zh'):
        score += 1
    return score


def order_talent_choice_nodes(nodes, entry_order=None):
    """Order TraitNodeEntry alternatives by Blizzard's exact-build `_Index`.

    `node_id` on the metadata row is the TraitNodeEntry ID for a choice option.
    Query order (and especially the numeric entry ID) is not the choice bit order
    written in an import string.  Keep original order if a dump does not expose
    an entry index so older/imported metadata remains usable.
    """
    entry_order = entry_order or {}

    def sort_key(indexed_node):
        original_index, node = indexed_node
        try:
            node_id = int((node or {}).get('node_id') or 0)
        except (TypeError, ValueError):
            node_id = 0
        return (entry_order.get(node_id, float('inf')), original_index)

    return [node for _, node in sorted(enumerate(nodes or []), key=sort_key)]


@lru_cache(maxsize=8)
def _read_choice_entry_order_file(path, mtime_ns, size):
    """Parse TraitNodeXTraitNodeEntry.csv once per unchanged file stat."""
    result = {}
    with open(path, encoding='utf-8-sig', newline='') as handle:
        for row in csv.DictReader(handle):
            raw_index = row.get('_Index')
            try:
                entry_id = int(row.get('TraitNodeEntryID') or 0)
                entry_index = int(raw_index)
            except (TypeError, ValueError):
                continue
            # `_Index` is zero-based.  In particular, a valid first
            # choice entry is commonly recorded as 0 rather than 100.
            if entry_id and raw_index not in (None, ''):
                result[entry_id] = entry_index
    return result


@dataclass
class TalentMetadataProvider:
    compile_display: bool = field(default=False, kw_only=True)
    locale: str = 'zhCN'
    talent_version: object = None
    version_key: str = ''
    usage: str = TalentVersionResolver.USAGE_SIMULATOR
    _spec_cache: dict = field(default_factory=dict)
    _snapshot_cache: dict = field(default_factory=dict)
    _text_context_cache: dict = field(default_factory=dict)
    _spell_text_resolvers: dict = field(default_factory=dict)
    _choice_entry_order_cache: dict = field(default_factory=dict)
    _name_supplement_cache: dict = field(default_factory=dict)
    _display_reader: object = None

    def _prime_display(self, rows):
        from botend.services.wow_spell_display import node_spell_id
        rows = list(rows)
        if not self.compile_display:
            self._reader().preload(node_spell_id(row) for row in rows if not self._is_unresolved_ptr_entry(row))
        return rows

    def _is_unresolved_ptr_entry(self, row):
        return (getattr(self.resolved_version, 'branch', None) == 'ptr'
                and getattr(row, 'source', '') in AUTHORITATIVE_TALENT_SOURCES
                and row.tree_type != 'hero_anchor' and not row.display_spell_id
                and row.node_id == row.spell_id)

    def _reader(self):
        if self._display_reader is None:
            from botend.services.wow_spell_display import SpellDisplayReader
            self._display_reader = SpellDisplayReader(getattr(self.resolved_version, 'branch', 'retail'))
        return self._display_reader

    @property
    def resolved_version(self):
        if self.talent_version is not None:
            return self.talent_version
        self.talent_version = TalentVersionResolver.resolve(
            version_key=self.version_key,
            usage=self.usage,
        )
        return self.talent_version

    @property
    def version_cache_key(self):
        version = self.resolved_version
        if not version:
            return 'missing'
        return getattr(version, 'key', None) or getattr(version, 'id', None) or 'missing'

    @protect_sources
    def _choice_entry_order(self):
        """Return `{TraitNodeEntryID: _Index}` from the selected DB2 snapshot."""
        version = self.resolved_version
        source_dir = getattr(version, 'source_dir', '') or ''
        cache_key = (self.version_cache_key, source_dir)
        if cache_key in self._choice_entry_order_cache:
            return self._choice_entry_order_cache[cache_key]

        result = {}
        path = os.path.join(source_dir, 'TraitNodeXTraitNodeEntry.csv')
        try:
            st = os.stat(path)
            result = _read_choice_entry_order_file(path, st.st_mtime_ns, st.st_size)
        except OSError:
            # Backfilled historical versions can legitimately lack a local dump.
            # In that case `order_talent_choice_nodes` preserves the DB order.
            result = {}
        self._choice_entry_order_cache[cache_key] = result
        return result

    def get_choice_entry_order(self):
        """Return exact-build TraitNodeEntry order for build consumers."""
        return dict(self._choice_entry_order())

    def _order_choice_nodes(self, nodes):
        return order_talent_choice_nodes(nodes, self._choice_entry_order())

    def get_node_metadata(self, class_name, spec_name, tree_type, spell_id=None, talent_id=None, node_id=None):
        """读取单个天赋节点元数据。"""
        indexes = self._get_spec_indexes(class_name, spec_name)
        tree_key = tree_type or 'spec'
        tree_indexes = indexes.get(tree_key, {})
        all_tree_indexes = list(indexes.values())

        if node_id:
            row = tree_indexes.get(('node_id', int(node_id)))
            if not row:
                row = self._find_across_trees(all_tree_indexes, 'node_id', node_id)
            if row:
                return row

        if spell_id:
            row = tree_indexes.get(('spell_id', int(spell_id)))
            if not row:
                row = self._find_across_trees(all_tree_indexes, 'spell_id', spell_id)
            if row:
                return row

        if talent_id:
            row = tree_indexes.get(('talent_id', int(talent_id)))
            if not row:
                row = self._find_across_trees(all_tree_indexes, 'talent_id', talent_id)
            if row:
                return row

        fallback = self._lookup_spell_snapshot(spell_id)
        if fallback:
            return fallback
        return {}

    def merge_into_node(self, node, class_name, spec_name):
        """将元数据补入标准化节点。"""
        metadata = self.get_node_metadata(
            class_name=class_name,
            spec_name=spec_name,
            tree_type=node.get('tree_type') or 'spec',
            spell_id=node.get('spell_id'),
            talent_id=node.get('talent_id'),
            node_id=node.get('node_id'),
        )
        if not metadata:
            return node

        merged = dict(node)
        metadata_tree_type = metadata.get('tree_type')
        if metadata_tree_type:
            merged['tree_type'] = metadata_tree_type
        for key in ['name', 'name_zh', 'icon', 'row', 'column', 'max_points', 'parents', 'description', 'description_zh', 'db2_subtree_id', 'flags']:
            value = metadata.get(key)
            if (
                key in {'description', 'description_zh'}
                and value in (None, '')
                and is_authoritative_talent_source(metadata)
                and (self._is_external_description_pollution(merged.get(key)) or '$' in str(merged.get(key) or ''))
            ):
                merged[key] = ''
                continue
            if value in (None, '', []):
                continue
            if key in STRUCTURAL_FIELDS or key in {'name', 'name_zh', 'icon', 'description', 'description_zh'} or self._should_override(merged, key):
                merged[key] = value
        if metadata.get('display_spell_id'):
            merged['display_spell_id'] = metadata.get('display_spell_id')
            merged['spell_id'] = metadata.get('display_spell_id')
        return merged

    @staticmethod
    def _is_external_description_pollution(value):
        return bool(re.search(
            r'wowhead|searchable and filterable|World of Warcraft.*latest patch',
            value or '',
            re.IGNORECASE,
        ))

    def get_full_tree_nodes(self, class_name, spec_name):
        version = self.resolved_version
        if not version:
            return []
        grant_snapshot = getattr(version, 'granted_entries_json', None) or {}
        spec_id = next((key for key, identity in SPEC_IDENTITY_MAP.items()
                        if identity == (class_name, spec_name)), None)
        grant_ids = set()
        hidden_spec_nodes = ()
        hidden_tree_types = ('class',)
        if grant_snapshot.get('build') and grant_snapshot.get('build') == getattr(version, 'current_build', None) and spec_id is not None:
            grant_ids = set(grant_snapshot.get('specs', {}).get(str(spec_id), ()))
            if getattr(version, 'branch', None) == 'ptr' and self.usage == TalentVersionResolver.USAGE_SIMULATOR:
                hidden_spec_nodes = grant_snapshot.get('hidden_spec_nodes', {}).get(str(spec_id), ())
                # 尚未重算的旧快照只用于职业树，避免继续隐藏已知受影响的英雄树。
                if grant_snapshot.get('visibility_revision') == PTR_VISIBILITY_REVISION:
                    hidden_tree_types = ('class', 'hero')
        cache_key = (self.version_cache_key, class_name or '', spec_name or '', 'full_nodes')
        if cache_key in self._spec_cache:
            return [dict(node) for node in self._spec_cache[cache_key]]

        rows = WowTalentNodeMetadata.objects.filter(
            class_name=class_name or '',
            spec_name=spec_name or '',
            source__in=AUTHORITATIVE_TALENT_SOURCES,
            talent_version=version,
        ).exclude(tree_type='hero_anchor').exclude(tree_type__in=hidden_tree_types, talent_id__in=hidden_spec_nodes).order_by(
            'tree_type', 'row', 'column', 'node_id', 'spell_id', 'talent_id')

        grouped_by_node = {}
        spell_groups = {}
        entry_aliases = {}
        parent_ids = {}
        collapsed_candidates = {}
        for row in self._prime_display(rows):
            row_data = self._as_dict(row)
            # TraitNode (not SpellID) groups selectable entries. A spell can
            # appear in another slot or hero subtree without being the same node.
            node_key = (
                row_data.get('tree_type') or 'spec',
                row_data.get('talent_id') or row_data.get('node_id') or row_data.get('spell_id'),
            )
            entry_id = row_data.get('node_id')
            current = grouped_by_node.get(node_key)
            if current:
                if entry_id:
                    entry_aliases.setdefault(node_key, set()).add(int(entry_id))
                parent_ids.setdefault(node_key, set()).update(row_data.get('parents') or [])
                current_options = current.setdefault('choice_options', [])
                current['is_choice_node'] = True
                if row_data not in current_options:
                    current_options.append(row_data)
            else:
                # Separate TraitNodes with the same spell at the same DB2 slot
                # share one visible icon, but their entry IDs remain valid edge
                # targets. Do not deduplicate across subtrees or different slots.
                spell_id = row_data.get('spell_id')
                spell_key = (
                    node_key[0], row_data.get('db2_subtree_id') or 0, spell_id,
                )
                same_slot = next((
                    key for key, other in spell_groups.get(spell_key, ())
                    if row_data.get('row') is not None
                    and row_data.get('column') is not None
                    and other.get('row') is not None
                    and other.get('column') is not None
                    and abs(row_data['row'] - other['row']) <= 10
                    and abs(row_data['column'] - other['column']) <= 10
                ), None) if spell_id else None
                if same_slot is not None:
                    collapsed_candidates.setdefault(same_slot, []).append(row_data)
                    if entry_id:
                        entry_aliases.setdefault(same_slot, set()).add(int(entry_id))
                    parent_ids.setdefault(same_slot, set()).update(row_data.get('parents') or [])
                    continue
                grouped_by_node[node_key] = row_data
                if entry_id:
                    entry_aliases.setdefault(node_key, set()).add(int(entry_id))
                parent_ids.setdefault(node_key, set()).update(row_data.get('parents') or [])
            spell_id = row_data.get('spell_id')
            if spell_id:
                spell_key = (
                    node_key[0], row_data.get('db2_subtree_id') or 0, spell_id,
                )
                spell_groups.setdefault(spell_key, []).append((node_key, row_data))

        nodes = []
        for group_key, node in grouped_by_node.items():
            # Same-slot duplicate spell entries share a visual card, but each
            # specialization has its own canonical granted Entry ID. Keep the
            # current spec's starter as the visible representative.
            if node.get('tree_type') == 'class' and node.get('node_id') not in grant_ids:
                node = next((candidate for candidate in collapsed_candidates.get(group_key, ())
                             if candidate.get('node_id') in grant_ids), node)
            choice_nodes = self._order_choice_nodes(dedupe_talent_option_nodes([node] + [
                option for option in node.get('choice_options', []) if option
            ]))
            node = dict(choice_nodes[0]) if choice_nodes else node
            node['node_aliases'] = sorted(entry_aliases.get(group_key, ()))
            node['parents'] = sorted(parent_ids.get(group_key, ()))
            node['granted'] = (
                node.get('tree_type') == 'class'
                and bool(grant_ids.intersection(node['node_aliases']))
            )
            if len(choice_nodes) > 1:
                options = [
                    self._build_choice_option(option) for option in choice_nodes
                ]
                if self._is_apex_entry_group(node, choice_nodes):
                    node['choice_options'] = options
                    node['apex_entries'] = options
                    node['max_points'] = sum((option.get('max_points') or 1) for option in options) or 1
                    node['is_choice_node'] = False
                    node['is_apex_talent'] = True
                else:
                    node['choice_options'] = options
                    node['is_choice_node'] = True
            else:
                node['choice_options'] = []
                node['is_choice_node'] = False
            nodes.append(node)

        self._spec_cache[cache_key] = [dict(node) for node in nodes]
        return [dict(node) for node in nodes]

    def get_decoder_node_list(self, class_name):
        """返回 build code 解码所需的完整节点列表。

        与 get_full_tree_nodes 不同，此方法：
        - 包含所有 spec 的节点（build code 编码整棵职业树）
        - 包含 hero_anchor 节点
        - 按 talent_id（DB2 TraitNode ID）分组，每个 talent_id 一条
        - 按 talent_id 排序（Blizzard build code 的 canonical ordering）
        - 不做 spell_id 去重（每个 TraitNode 独立占一个 decode 位）
        """
        version = self.resolved_version
        if not version:
            return []
        cache_key = (self.version_cache_key, class_name or '', '', 'decoder_nodes')
        if cache_key in self._spec_cache:
            return [dict(node) for node in self._spec_cache[cache_key]]

        rows = WowTalentNodeMetadata.objects.filter(
            class_name=class_name or '',
            source__in=AUTHORITATIVE_TALENT_SOURCES,
            talent_version=version,
        ).order_by('talent_id', 'node_id', 'spell_id')

        grouped = {}
        for row in self._prime_display(rows):
            row_data = self._as_dict(row)
            if not self._include_in_decoder_node_list(row_data):
                continue
            tid = row_data.get('talent_id')
            if not tid:
                continue
            if tid not in grouped:
                grouped[tid] = row_data
            else:
                current = grouped[tid]
                if row_data.get('tree_type') == 'hero_anchor':
                    current['tree_type'] = 'hero_anchor'
                opts = current.setdefault('choice_options', [])
                current['is_choice_node'] = True
                if row_data not in opts:
                    opts.append(row_data)

        nodes = []
        for tid in sorted(grouped.keys()):
            node = grouped[tid]
            opts = node.get('choice_options', [])
            if opts:
                deduped = self._order_choice_nodes(dedupe_talent_option_nodes([node] + opts))
                node = dict(deduped[0])
                if len(deduped) > 1:
                    options = [
                        self._build_choice_option(o) for o in deduped
                    ]
                    if self._is_apex_entry_group(node, deduped):
                        node['choice_options'] = options
                        node['apex_entries'] = options
                        node['max_points'] = sum((option.get('max_points') or 1) for option in options) or 1
                        node['is_choice_node'] = False
                        node['is_apex_talent'] = True
                    else:
                        node['choice_options'] = options
                        node['is_choice_node'] = True
                else:
                    node['choice_options'] = []
                    node['is_choice_node'] = False
            else:
                node['choice_options'] = []
                node['is_choice_node'] = False
            nodes.append(node)

        nodes = self._augment_decoder_nodes_from_dump(
            nodes,
            getattr(version, 'source_dir', '') or '',
        )
        self._spec_cache[cache_key] = nodes
        return [dict(n) for n in nodes]

    @staticmethod
    @protect_sources
    def _augment_decoder_nodes_from_dump(nodes, dump_dir):
        """Restore exact-build TraitNodes which have no renderable metadata."""
        result = [dict(node) for node in (nodes or [])]
        tree_ids = {
            int(node.get('db2_tree_id'))
            for node in result
            if node.get('db2_tree_id') not in (None, '', 0, '0')
        }
        trait_node_path = os.path.join(dump_dir or '', 'TraitNode.csv')
        if not tree_ids or not os.path.isfile(trait_node_path):
            return sorted(result, key=lambda node: int(node.get('talent_id') or 0))

        existing_ids = {
            int(node.get('talent_id'))
            for node in result
            if node.get('talent_id') not in (None, '', 0, '0')
        }
        with open(trait_node_path, encoding='utf-8-sig', newline='') as handle:
            for row in csv.DictReader(handle):
                try:
                    talent_id = int(row.get('ID') or 0)
                    tree_id = int(row.get('TraitTreeID') or 0)
                except (TypeError, ValueError):
                    continue
                if not talent_id or tree_id not in tree_ids or talent_id in existing_ids:
                    continue
                result.append({
                    'talent_id': talent_id,
                    'node_id': talent_id,
                    'spell_id': 0,
                    'display_spell_id': 0,
                    'tree_type': 'decoder_placeholder',
                    'db2_tree_id': tree_id,
                    'db2_subtree_id': int(row.get('TraitSubTreeID') or 0),
                    'max_points': 1,
                    'choice_options': [],
                    'is_choice_node': False,
                    'decoder_placeholder': True,
                    'selected': False,
                    'points': 0,
                })
                existing_ids.add(talent_id)

        return sorted(result, key=lambda node: int(node.get('talent_id') or 0))

    @staticmethod
    def _include_in_decoder_node_list(node):
        """Return whether a metadata TraitNode belongs to build-code ordering.

        Import strings reserve one position per canonical TraitNode. Entry names
        and subtree metadata are not safe filters: the same TraitNode can carry
        unrelated-looking TraitNodeEntry rows (for example ``Plant Scallions``)
        while still occupying a real bit position in the class tree. Dropping it
        shifts every later node and silently maps points to the wrong talents.
        """
        return bool(node.get('talent_id'))

    def _get_spec_indexes(self, class_name, spec_name):
        version = self.resolved_version
        if not version:
            return {}
        cache_key = (self.version_cache_key, class_name or '', spec_name or '')
        if cache_key in self._spec_cache:
            return self._spec_cache[cache_key]

        indexes = {}
        rows = WowTalentNodeMetadata.objects.filter(
            class_name=cache_key[1],
            spec_name=cache_key[2],
            talent_version=version,
        ).exclude(tree_type='hero_anchor')
        for row in self._prime_display(rows):
            row_data = self._as_dict(row)
            tree_key = row.tree_type or 'spec'
            tree_indexes = indexes.setdefault(tree_key, {})
            for field_name in ('node_id', 'spell_id', 'talent_id'):
                value = getattr(row, field_name)
                if not value:
                    continue
                try:
                    normalized = int(value)
                except Exception:
                    continue
                tree_indexes[(field_name, normalized)] = row_data

        self._spec_cache[cache_key] = indexes
        return indexes

    def _spell_resolver(self, locale=None):
        from botend.wow.branches import spell_branch
        locale = locale or self.locale
        if locale not in self._spell_text_resolvers:
            version = self.resolved_version
            self._spell_text_resolvers[locale] = SpellTextResolver(
                locale=locale,
                branch=spell_branch(getattr(version, 'branch', 'retail')),
                dump_dir=getattr(version, 'source_dir', None) or None, allow_legacy_dump=False,
            )
        return self._spell_text_resolvers[locale]

    def _text_context(self, row):
        key = (getattr(row, 'talent_version_id', None), row.class_name, row.spec_name)
        if key not in self._text_context_cache:
            ids = set()
            qs = WowTalentNodeMetadata.objects.filter(
                talent_version_id=key[0], class_name=key[1], spec_name=key[2],
            ).values_list('spell_id', 'display_spell_id')
            for spell_id, display_spell_id in qs.iterator(chunk_size=500):
                if spell_id:
                    ids.add(int(spell_id))
                if display_spell_id:
                    ids.add(int(display_spell_id))
            self._text_context_cache[key] = {
                'spec_index': SPEC_CONDITION_INDEX.get((key[1], key[2])),
                'known_spell_ids': ids,
                'active_aura_ids': SPEC_ACTIVE_AURA_IDS.get((key[1], key[2]), set()),
            }
        return self._text_context_cache[key]

    def _resolve_text(self, resolver, text, spell_id, context=None):
        text = text or ''
        if '$' not in text and '?' not in text:
            return ' '.join(text.split()).strip()
        return resolver.resolve(text, spell_id, **(context or {}))

    def _localized_node_name(self, row):
        """结构已存在但缺少中文时，复用同表的名称资料，不生成额外节点。"""
        if row.name_zh or not isinstance(row, WowTalentNodeMetadata) or not row.pk:
            return row.name_zh or row.name, row.icon
        key = row.talent_version_id
        if key not in self._name_supplement_cache:
            self._name_supplement_cache[key] = list(WowTalentNodeMetadata.all_objects.filter(
                talent_version__branch=self.resolved_version.branch, localization_only=True, name_kind__in=['talent', 'spell'],
            ).values('reference_id', 'name_kind', 'name', 'name_zh', 'icon', 'talent_version_id'))
        rows = self._name_supplement_cache[key]
        matches = [r for r in rows if r['reference_id'] in ((row.spell_id, row.display_spell_id) if r['name_kind'] == 'spell' else (row.talent_id, row.node_id))
                   and (not row.name or r['name'].casefold() == row.name.casefold())]
        if not matches and row.name:
            matches = [r for r in rows if r['name'].casefold() == row.name.casefold()]
        current = [r for r in matches if r['talent_version_id'] == key]
        matches = current or matches
        if matches and len({r['name_zh'] for r in matches}) == 1:
            return matches[0]['name_zh'], row.icon or matches[0]['icon']
        return row.name, row.icon

    def display_fields(self, row):
        from botend.services.wow_spell_display import plain_text, node_spell_id
        if self._is_unresolved_ptr_entry(row):
            # 空 Definition 的占位键只用于解码，不能按同号 Spell 查中央展示资料。
            return dict.fromkeys(('name', 'name_zh', 'icon', 'description', 'description_zh'), '')
        spell_id = node_spell_id(row)
        desc = getattr(row, 'description', '') or ''
        desc_zh = getattr(row, 'description_zh', '') or ''
        if self.compile_display:
            context = self._text_context(row)
            desc = self._resolve_text(self._spell_resolver('enUS'), desc, spell_id, context)
            desc_zh = self._resolve_text(self._spell_resolver('zhCN'), desc_zh, spell_id, context)
            localized_name, localized_icon = self._localized_node_name(row)
            name_zh = row.name_zh or (localized_name if re.search(r'[\u3400-\u9fff]', localized_name) else '')
        else:
            display = self._reader().get(spell_id, class_name=row.class_name, spec_name=row.spec_name, node_id=row.node_id)
            localized_name = display.get('name_zh') or display.get('name') or row.name_zh or row.name
            name_zh = display.get('name_zh') or row.name_zh
            if getattr(self.resolved_version, 'branch', None) == 'ptr':
                localized_icon = ptr_talent_display_icon(row.icon)
            else:
                localized_icon = display.get('icon') or row.icon
            # 未迁移资料只兼容普通原文；请求期间绝不重新解析模板。
            desc = display.get('description', plain_text(desc))
            desc_zh = display.get('description_zh', plain_text(desc_zh))
        return {
            'name': localized_name, 'name_zh': name_zh, 'icon': localized_icon,
            'description': desc, 'description_zh': desc_zh,
        }

    def _as_dict(self, row):
        display = self.display_fields(row)
        return {
            'talent_version_id': getattr(row, 'talent_version_id', None),
            'talent_version_key': self.version_cache_key,
            'node_id': row.node_id,
            'spell_id': row.spell_id,
            'display_spell_id': row.display_spell_id,
            'talent_id': row.talent_id,
            'name': display['name'],
            'name_zh': display['name_zh'],
            'icon': display['icon'],
            'tree_type': row.tree_type,
            'row': row.row,
            'column': row.column,
            'max_points': row.max_points,
            'parents': row.parents_json or [],
            'description': display['description'],
            'description_zh': display['description_zh'],
            'db2_subtree_id': getattr(row, 'db2_subtree_id', 0) or 0,
            'db2_tree_id': getattr(row, 'db2_tree_id', None),
            'db2_component_id': getattr(row, 'db2_component_id', 0) or 0,
            'flags': getattr(row, 'flags', 0) or 0,
            'source': getattr(row, 'source', '') or '',
            'selected': False,
            'points': 0,
        }

    def _build_choice_option(self, node):
        spell_id = node.get('display_spell_id') or node.get('spell_id')
        option_key = node.get('talent_id') or spell_id
        if not option_key:
            return {}
        # Some same-build TraitDefinitions are all zero. Keep their physical
        # choice slot for code decoding, but never invent a skill/icon for UI.
        is_unresolved = (
            not (node.get('name') or node.get('name_zh') or node.get('icon')
                 or node.get('description') or node.get('description_zh'))
            and spell_id == node.get('node_id')
        )
        return {
            'option_key': option_key,
            'node_id': node.get('node_id'),
            'talent_id': node.get('talent_id'),
            'spell_id': spell_id,
            'display_spell_id': node.get('display_spell_id'),
            'max_points': node.get('max_points') or 1,
            'name': node.get('name') or '',
            'name_zh': node.get('name_zh') or '',
            'icon': node.get('icon') or '',
            'is_unresolved': is_unresolved,
            'description': node.get('description') or '',
            'description_zh': node.get('description_zh') or '',
        }

    @staticmethod
    def _is_apex_entry_group(base_node, option_nodes):
        """识别 PTR 顶峰多 entry 点数池，而不是普通 choice 节点。

        12.1 PTR 顶峰节点在 DB2 中是同一个 TraitNode/talent_id 下多个
        TraitNodeEntry，MaxRanks 常见为 1+2+1=4。它在 build code 中仍是
        一个节点的点数池，不应按二选一写 choice bits。
        """
        # ``tree_type`` is presentation metadata. DB2 apex pools can be aliased to
        # hero_anchor for the UI even though their build-code entry is still a
        # non-choice rank pool. The 1+2+1 same-TraitNode shape is authoritative.
        if len(option_nodes or []) < 3:
            return False
        try:
            total = sum(int((option or {}).get('max_points') or 1) for option in option_nodes)
        except (TypeError, ValueError):
            return False
        if total != 4:
            return False
        talent_ids = {
            str((option or {}).get('talent_id') or '')
            for option in option_nodes
            if (option or {}).get('talent_id')
        }
        return len(talent_ids) == 1

    @staticmethod
    def is_apex_entry_group(base_node, option_nodes):
        """Public authority for identifying exact-build Apex entry pools."""
        return TalentMetadataProvider._is_apex_entry_group(base_node, option_nodes)

    def _lookup_spell_snapshot(self, spell_id):
        if not spell_id:
            return {}
        spell_id = int(spell_id)
        if spell_id in self._snapshot_cache:
            return self._snapshot_cache[spell_id]

        version = self.resolved_version
        if not version:
            self._snapshot_cache[spell_id] = {}
            return {}
        display = self._reader().get(spell_id)
        if not display:
            self._snapshot_cache[spell_id] = {}
            return {}
        self._snapshot_cache[spell_id] = {
            'spell_id': spell_id,
            **display,
            'parents': [],
        }
        return self._snapshot_cache[spell_id]

    @staticmethod
    def _find_across_trees(tree_indexes_list, field_name, value):
        try:
            normalized = int(value)
        except Exception:
            return None
        key = (field_name, normalized)
        for tree_indexes in tree_indexes_list:
            row = tree_indexes.get(key)
            if row:
                return row
        return None

    @staticmethod
    def _should_override(node, key):
        current = node.get(key)
        if current in (None, '', []):
            return True
        if key == 'name' and isinstance(current, str):
            return current == '未命名天赋' or current.startswith('技能ID ')
        return False


def project_selected_slots(full_nodes, decoder_nodes, selected_ids):
    """同一坐标可能含多个专精的节点，仅按实际选中的 Entry 还原对应 DB2 节点。"""
    def slot(node):
        return (node.get('tree_type'), node.get('db2_subtree_id') or 0, node.get('row'), node.get('column'))

    def entries(node):
        return {node.get('node_id'), *(o.get('node_id') for o in node.get('choice_options') or ())}

    # 同法术去重时，底图会折叠坐标略有偏差的单选别名。先按 Entry 反查底图，
    # 保持底图坐标，不再用近似坐标或同名法术猜测身份。
    groups = {}
    slots = {}
    for node in full_nodes:
        key = slot(node)
        if None in key or node.get('is_apex_talent'):
            continue
        groups.setdefault(key, []).append(node)
        for entry in entries(node).union(node.get('node_aliases') or ()) & selected_ids:
            slots[entry] = key

    selected = {}
    for node in decoder_nodes:
        if node.get('is_apex_talent') or node.get('tree_type') == 'hero_anchor':
            continue
        for entry in entries(node) & slots.keys():
            key = slots[entry]
            if key[:2] == slot(node)[:2]:
                selected.setdefault(key, []).append(node)

    replacements = {}
    for key, choices in selected.items():
        # 同位的赠送节点可以同时存在，不能仅凭坐标去掉真实选点。
        if len(choices) != 1:
            continue
        group = groups[key]
        chosen = choices[0]
        if len(group) == 1 and chosen.get('node_id') == group[0].get('node_id'):
            # 不用职业级资料覆盖专精底图已过滤的隐藏选项、赠送标志和说明。
            visible = group[0].get('choice_options') or ()
            if not chosen.get('choice_options') or [o.get('node_id') for o in visible] == [
                    o.get('node_id') for o in chosen['choice_options']]:
                continue
        aliases = set()
        for node in group:
            aliases.update(entries(node))
            aliases.update(node.get('node_aliases') or ())
        aliases.discard(None)
        base = next((n for n in group if n.get('talent_id') == chosen.get('talent_id')), group[0])
        projected = dict(base)
        if entries(chosen) <= aliases:
            projected.update(chosen, row=base['row'], column=base['column'])
        elif chosen.get('node_id') != base.get('node_id'):
            continue
        projected['node_aliases'] = sorted(aliases)
        projected['parents'] = list(dict.fromkeys(parent for n in group for parent in n.get('parents') or ()))
        replacements[key] = projected
    result = []
    for node in full_nodes:
        key = slot(node)
        if key not in replacements or node.get('is_apex_talent'):
            result.append(node)
        elif node is groups[key][0]:
            result.append(replacements[key])
    return result


def apply_choice_display(node, index):
    options = node.get('choice_options') or ()
    if not 0 <= index < len(options):
        return
    option = options[index]
    node['spell_id'] = option.get('spell_id') or option.get('display_spell_id')
    node['display_spell_id'] = option.get('display_spell_id')
    for field in ('name', 'name_zh', 'icon', 'description', 'description_zh'):
        node[field] = option.get(field) or ''

# -*- coding: utf-8 -*-
"""
从 DB2 dump 补全所有缺失的天赋节点元数据。

sync_talent_metadata 只从玩家数据同步，如果某个天赋没有被玩家点过，
就不会创建元数据节点。此命令直接从 DB2 TraitNode 读取所有节点，
为每个职业的所有专精创建缺失的元数据。
"""
import csv
import os
from collections import defaultdict

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from botend.constants.wow import CLASS_SPEC_MAP
from botend.models import WowTalentNodeMetadata, WowTalentVersion
from botend.wow.talents.default_versions import ensure_default_talent_versions
from botend.wow.talents.versioning import TalentVersionResolver
from botend.wow.talents.db2_components import TalentDb2ComponentResolver
from botend.wow.talents.icon_source import ptr_talent_entry_icon


from botend.management.central_talent_command import CentralTalentCommand


class Command(CentralTalentCommand):
    help = '从 DB2 dump 补全所有缺失的天赋节点元数据'

    def add_arguments(self, parser):
        parser.add_argument('--dump-dir', default='',
                            help='DB2 dump 目录；默认使用 WowTalentVersion.source_dir，未配置则使用 latest')
        parser.add_argument('--class-name', default='', help='仅处理指定职业')
        parser.add_argument('--version-key', default='', help='写入指定 WowTalentVersion.key；默认使用模拟器默认版本')
        parser.add_argument('--ensure-default-versions', action='store_true', help='回填前确保内置 retail/PTR 版本存在')
        parser.add_argument('--dry-run', action='store_true', help='只输出统计，不写入')
        parser.add_argument('--allow-inactive', action='store_true', help='允许写入尚未发布的候选版本')

    def handle(self, *args, **options):
        dump_dir = (options.get('dump_dir') or '').strip()
        class_name = options['class_name']
        dry_run = options['dry_run']
        version_key = (options.get('version_key') or '').strip()

        if options.get('ensure_default_versions'):
            ensure_default_talent_versions(WowTalentVersion)
        talent_version = TalentVersionResolver.resolve(version_key=version_key, usage=TalentVersionResolver.USAGE_SIMULATOR,
                                                      allow_inactive=options.get('allow_inactive', False))
        if not talent_version:
            raise CommandError('未找到默认天赋版本，请先执行迁移创建 WowTalentVersion')
        is_ptr = talent_version.branch == 'ptr'
        if not dump_dir:
            dump_dir = talent_version.source_dir or '.cache/wago_db2_dumps/latest'

        if not os.path.isdir(dump_dir):
            self.stderr.write(f'DB2 dump 目录不存在: {dump_dir}')
            return

        self.stdout.write(f'加载 DB2 数据: {dump_dir}')

        # 1. 加载 TraitNode
        db2_nodes = {}
        with open(os.path.join(dump_dir, 'TraitNode.csv')) as f:
            for row in csv.DictReader(f):
                nid = int(row['ID'])
                db2_nodes[nid] = {
                    'tree_id': int(row['TraitTreeID']),
                    'subtree_id': int(row['TraitSubTreeID']) if row['TraitSubTreeID'] else 0,
                    'type': int(row['Type']) if row['Type'] else 0,
                    'pos_x': int(row['PosX']) if row['PosX'] else 0,
                    'pos_y': int(row['PosY']) if row['PosY'] else 0,
                    'flags': int(row['Flags']) if row['Flags'] else 0,
                }
        self.stdout.write(f'  TraitNode: {len(db2_nodes)}')

        # 2. TraitNodeXTraitNodeEntry → entry_id → node_id, node_id → [entry_ids]
        entry_to_node = {}
        node_to_entries = defaultdict(list)
        with open(os.path.join(dump_dir, 'TraitNodeXTraitNodeEntry.csv')) as f:
            for row in csv.DictReader(f):
                eid = int(row['TraitNodeEntryID'])
                nid = int(row['TraitNodeID'])
                entry_to_node[eid] = nid
                node_to_entries[nid].append(eid)
        self.stdout.write(f'  TraitNodeXTraitNodeEntry: {len(entry_to_node)}')

        # 3. TraitNodeEntry
        entries_db2 = {}
        with open(os.path.join(dump_dir, 'TraitNodeEntry.csv')) as f:
            for row in csv.DictReader(f):
                entries_db2[int(row['ID'])] = {
                    'def_id': int(row['TraitDefinitionID']),
                    'max_ranks': int(row.get('MaxRanks', 1) or 1),
                    'subtree_id': int(row.get('TraitSubTreeID') or 0),
                }
        self.stdout.write(f'  TraitNodeEntry: {len(entries_db2)}')

        # 4. TraitDefinition
        defs = {}
        with open(os.path.join(dump_dir, 'TraitDefinition.csv')) as f:
            for row in csv.DictReader(f):
                defs[int(row['ID'])] = {
                    'spell_id': int(row.get('SpellID', 0) or 0),
                    'visible_spell_id': int(row.get('VisibleSpellID', 0) or 0),
                    'override_spell_id': int(row.get('OverridesSpellID', 0) or 0),
                    'name': row.get('OverrideName_lang', '') or '',
                    'icon_fdid': int(row.get('OverrideIcon', 0) or 0),
                }
        self.stdout.write(f'  TraitDefinition: {len(defs)}')

        # 4.1 FileDataID → IconName 映射
        fdid_to_icon = {}
        icon_cache_path = os.path.join(dump_dir, 'file_data_icon_cache.csv')
        if os.path.exists(icon_cache_path):
            with open(icon_cache_path) as f:
                for row in csv.DictReader(f):
                    fdid = int(row['FileDataID'])
                    name = row.get('IconName', '').strip()
                    if name:
                        fdid_to_icon[fdid] = name
        self.stdout.write(f'  FileDataID→Icon: {len(fdid_to_icon)}')

        # 4.2 SpellID → FileDataID 映射（图标兜底）
        spell_to_fdid = {}
        spell_misc_path = os.path.join(dump_dir, 'SpellMisc.csv')
        spell_icon_path = os.path.join(dump_dir, 'spell_icon_map.csv')
        if os.path.exists(spell_misc_path):
            relevant_spells = {
                sid for definition in defs.values()
                for sid in (definition['visible_spell_id'], definition['spell_id'], definition['override_spell_id'])
                if sid
            }
            with open(spell_misc_path) as f:
                for row in csv.DictReader(f):
                    sid = int(row.get('SpellID') or 0)
                    if sid not in relevant_spells:
                        continue
                    icon_id = int(row.get('SpellIconFileDataID') or 0) or int(row.get('ActiveIconFileDataID') or 0)
                    if icon_id:
                        spell_to_fdid[sid] = icon_id
        elif os.path.exists(spell_icon_path):
            with open(spell_icon_path) as f:
                for row in csv.DictReader(f):
                    spell_to_fdid[int(row['SpellID'])] = int(row['FileDataID'])
        self.stdout.write(f'  SpellID→FileDataID: {len(spell_to_fdid)}')

        # 5. SpellName (enUS + zhCN)
        spell_names = {}
        for locale in ['enUS', 'zhCN']:
            path = os.path.join(dump_dir, f'SpellName_{locale}.csv')
            if os.path.exists(path):
                with open(path) as f:
                    for row in csv.DictReader(f):
                        sid = int(row['ID'])
                        name = row.get('Name_lang', '') or ''
                        if sid not in spell_names:
                            spell_names[sid] = {}
                        spell_names[sid][locale] = name
        self.stdout.write(f'  SpellName: {len(spell_names)}')

        # 6. TraitEdge → parent 关系
        edges_by_right = defaultdict(list)
        with open(os.path.join(dump_dir, 'TraitEdge.csv')) as f:
            for row in csv.DictReader(f):
                left = int(row['LeftTraitNodeID'])
                right = int(row['RightTraitNodeID'])
                edges_by_right[right].append(left)
        self.stdout.write(f'  TraitEdge: {sum(len(v) for v in edges_by_right.values())} entries')

        component_resolver = TalentDb2ComponentResolver(dump_dir)
        self.stdout.write(f'  Spec components: {sum(len(v) for v in component_resolver.tree_components.values())} components')

        # 7. TraitSubTree
        subtrees = {}
        subtree_path = os.path.join(dump_dir, 'TraitSubTree.csv')
        if os.path.exists(subtree_path):
            with open(subtree_path) as f:
                for row in csv.DictReader(f):
                    subtrees[int(row['ID'])] = {
                        'name': row.get('Name_lang', '') or '',
                        'tree_id': int(row.get('TraitTreeID', 0) or 0),
                    }
        self.stdout.write(f'  TraitSubTree: {len(subtrees)}')

        # 8. 构建 tree_id → class_name 映射
        # 优先从现有数据库数据推断，否则用硬编码
        tree_to_class = {
            750: 'DeathKnight',
            854: 'DemonHunter',
            793: 'Druid',
            872: 'Evoker',
            774: 'Hunter',
            658: 'Mage',
            1000: 'Monk',
            790: 'Paladin',
            795: 'Priest',
            852: 'Rogue',
            786: 'Shaman',
            720: 'Warlock',
            850: 'Warrior',
        }

        # 预取现有数据库节点。唯一键不含 source；如果旧玩家/排名采样行已存在，
        # DB2 回填必须升级并补齐该行，而不是跳过，否则完整树会缺共享节点。
        existing_by_key = {}
        qs = WowTalentNodeMetadata.objects.filter(talent_version=talent_version)
        if class_name:
            qs = qs.filter(class_name=class_name)
        for row in qs.iterator():
            existing_by_key[(row.class_name, row.spec_name, row.tree_type, row.node_id, row.spell_id)] = row

        self.stdout.write(f'\n目标天赋版本: {talent_version.key} ({talent_version.label or talent_version.branch})')
        self.stdout.write(f'现有数据库节点: {len(existing_by_key)}')

        # 处理每个职业
        targets = list(tree_to_class.items())
        if class_name:
            targets = [(tid, cn) for tid, cn in targets if cn == class_name]

        total_created = 0
        total_skipped = 0

        for tree_id, cls_name in targets:
            specs = CLASS_SPEC_MAP.get(cls_name, [])
            if not specs:
                continue

            # 该 tree 的所有 TraitNode
            tree_trait_nodes = {nid: n for nid, n in db2_nodes.items() if n['tree_id'] == tree_id}
            self.stdout.write(f'\n{cls_name} (TreeID={tree_id}): {len(tree_trait_nodes)} 个 TraitNode, {len(specs)} 个专精')

            created = 0
            skipped = 0

            for spec_name in specs:
                to_create = []
                to_update = []

                for trait_node_id, node_info in tree_trait_nodes.items():
                    # 基础分类必须按 TraitNode 重新计算；不要在 entry 循环里复用/污染。
                    # 同一个 TraitNode 可能有多个 TraitNodeEntry，其中某个 entry 被标记为
                    # hero_anchor 后，如果不重置，后续 entry 会被错误写成 hero_anchor。
                    subtree_id = node_info['subtree_id']
                    pos_x = node_info['pos_x']
                    if subtree_id > 0:
                        base_tree_type = 'hero'
                    elif pos_x < 7000 or node_info['type'] == 3:
                        # Type=3 是顶部入口/锚点，不属于 spec component，不能写入 spec 节点。
                        base_tree_type = 'class'
                    else:
                        base_tree_type = 'spec'

                    db2_tree_id = node_info['tree_id']
                    db2_component_id = component_resolver.component_id_for_trait_node(trait_node_id)
                    target_spec_component_ids = set()
                    if base_tree_type == 'spec':
                        target_spec_component_ids = component_resolver.get_spec_component_ids(
                            cls_name, spec_name, db2_tree_id
                        )
                        if target_spec_component_ids and db2_component_id not in target_spec_component_ids:
                            skipped += 1
                            continue

                    # 获取所有 entry_ids for this trait_node
                    entry_ids = node_to_entries.get(trait_node_id, [])
                    if not entry_ids:
                        continue

                    # 解析 spell_id 和 name (先解析，再去重)
                    for entry_id in sorted(entry_ids):
                        spell_id = None
                        name = ''
                        name_zh = ''
                        icon = ''
                        max_points = 1
                        display_spell_id = None

                        tree_type = base_tree_type
                        if entry_id in entries_db2:
                            def_id = entries_db2[entry_id]['def_id']
                            max_points = entries_db2[entry_id]['max_ranks']
                            # def_id=0 的节点是英雄天赋锚点。
                            # 注意：12.1 PTR 中 Type=1/Flags=264 的底部 multi-entry 节点
                            # 是职业/专精树的顶峰天赋（多个 entry 的 MaxRanks 合计 4），
                            # 不能归类为 hero_anchor，否则模拟器会直接过滤掉这些节点。
                            if def_id == 0:
                                tree_type = 'hero_anchor'
                                # A selector Entry points to TraitSubTree, not to a
                                # same-number Spell. Preserve the legacy storage
                                # key below, but never use it as display identity.
                                from botend.constants.hero_talents import HERO_SUBTREE_ID_TO_NAME
                                anchor_subtree = entries_db2[entry_id]['subtree_id']
                                label = subtrees.get(anchor_subtree, {}).get('name', '')
                                name = HERO_SUBTREE_ID_TO_NAME.get(anchor_subtree, '')
                                if any('\u3400' <= char <= '\u9fff' for char in label):
                                    name_zh = label
                            if def_id in defs:
                                d = defs[def_id]
                                display_spell_id = d['visible_spell_id'] or d['spell_id'] or d['override_spell_id'] or None
                                if display_spell_id and display_spell_id in spell_names:
                                    name_zh = spell_names[display_spell_id].get('zhCN', '')
                                    name = spell_names[display_spell_id].get('enUS', '')
                                if d['name'] and not name:
                                    name = d['name']
                                # 图标解析：OverrideIcon FileDataID → IconName，兜底 spell_icon_map
                                icon_fdid = d['icon_fdid']
                                if is_ptr:
                                    spell_ids = (d['visible_spell_id'], d['spell_id'], d['override_spell_id'])
                                    icon_fdid = icon_fdid or next((spell_to_fdid[sid] for sid in spell_ids if sid in spell_to_fdid), 0)
                                    icon = ptr_talent_entry_icon(icon_fdid, fdid_to_icon.get(icon_fdid, ''))
                                elif icon_fdid and icon_fdid in fdid_to_icon:
                                    icon = fdid_to_icon[icon_fdid]
                                elif not icon_fdid:
                                    # 没有 OverrideIcon，用 spell 的图标兜底
                                    sid = display_spell_id or d['spell_id'] or d['override_spell_id']
                                    if sid and sid in spell_to_fdid:
                                        fallback_fdid = spell_to_fdid[sid]
                                        if fallback_fdid in fdid_to_icon:
                                            icon = fdid_to_icon[fallback_fdid]

                        resolved_spell_id = display_spell_id or entry_id

                        # 检查是否已存在 (用实际 spell_id)
                        check_key = (cls_name, spec_name, tree_type, entry_id, resolved_spell_id)
                        parent_entry_ids = []
                        parent_node_ids = edges_by_right.get(trait_node_id, [])
                        for parent_nid in parent_node_ids:
                            parent_entries = node_to_entries.get(parent_nid, [])
                            if parent_entries:
                                parent_entry_ids.append(sorted(parent_entries)[0])

                        # hero subtree name
                        if subtree_id > 0 and subtree_id in subtrees:
                            subtree_name = subtrees[subtree_id]['name']
                            if subtree_name and not name:
                                name = subtree_name
                                name_zh = subtree_name

                        now = timezone.now()
                        values = {
                            'talent_id': trait_node_id,
                            'name': name[:255] if name else '',
                            'name_zh': name_zh[:255] if name_zh else '',
                            'icon': icon[:255] if icon else '',
                            'row': node_info['pos_y'] if node_info['pos_y'] else None,
                            'column': node_info['pos_x'] if node_info['pos_x'] else None,
                            'max_points': max_points,
                            'parents_json': sorted(parent_entry_ids),
                            'source': 'db2_backfill',
                            'db2_subtree_id': subtree_id,
                            'db2_tree_id': db2_tree_id,
                            'db2_component_id': db2_component_id,
                            'display_spell_id': display_spell_id,
                            'flags': node_info['flags'],
                            'last_updated': now,
                        }
                        existing_row = existing_by_key.get(check_key)
                        if existing_row:
                            for field_name, value in values.items():
                                if value in ('', None) and field_name in ('name', 'name_zh', 'icon', 'display_spell_id'):
                                    continue
                                setattr(existing_row, field_name, value)
                            to_update.append(existing_row)
                            skipped += 1
                            continue

                        obj = WowTalentNodeMetadata(
                            talent_version=talent_version,
                            class_name=cls_name,
                            spec_name=spec_name,
                            tree_type=tree_type,
                            node_id=entry_id,
                            spell_id=resolved_spell_id,
                            **values,
                        )
                        to_create.append(obj)
                        existing_by_key[check_key] = obj

                if to_create and not dry_run:
                    WowTalentNodeMetadata.objects.bulk_create(
                        to_create, batch_size=500, ignore_conflicts=True
                    )
                if to_update and not dry_run:
                    WowTalentNodeMetadata.objects.bulk_update(
                        to_update,
                        [
                            'talent_id', 'name', 'name_zh', 'icon', 'row', 'column',
                            'max_points', 'parents_json', 'source', 'db2_subtree_id',
                            'db2_tree_id', 'db2_component_id', 'display_spell_id', 'flags', 'last_updated',
                        ],
                        batch_size=500,
                    )
                created += len(to_create)

            total_created += created
            total_skipped += skipped

            self.stdout.write(
                f'  {cls_name}: 创建 {created} 个新节点, 跳过 {skipped} 个已存在'
            )

        self.stdout.write(self.style.SUCCESS(
            f'\n完成: 创建 {total_created} 个新节点, 跳过 {total_skipped} 个已存在'
        ))

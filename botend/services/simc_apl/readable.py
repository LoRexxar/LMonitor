"""将 APL 解析为玩家可阅读的优先级，保留条件、列表重置与未知语法。"""

from base64 import b64encode
from collections import OrderedDict, defaultdict
from functools import lru_cache
from pathlib import Path
import logging
import re

from django.db.models import Q

from botend.constants.wow import canonical_class_spec
from botend.models import SimcAplSymbol, SimcAplSymbolScope, SimcSkillDamageSnapshotActor, WowSpellSnapshot, WowTalentNodeMetadata
from botend.services.simc_apl.ast import (
    ActionAssignment, ActionEntry, InvalidLine, Option,
)
from botend.services.simc_apl.catalog import _scope_rank, _symbol_preference, query_visible_symbols
from botend.services.simc_apl.display_identity import (
    module_aura_note, module_context, module_spell_id, projected_description, ptr_talent_entry,
)
from botend.services.simc_apl.translation import CONTROL_ACTIONS
from botend.services.simc_apl.parser import parse
from botend.services.simc_apl.narrative import action_guide, list_title
from botend.services.simc_apl.hero_filter import filter_options, reachable_groups, label_hero_paths
from botend.services.simc_apl.routing import annotate_routes
from botend.services.simc_apl.condition_context import ConditionContext
from botend.services.simc_apl.condition_terms import related_action
from botend.services.simc_apl.condition_rendering import describe_condition, describe_amount, diagnostics
from botend.services.simc_apl.condition_variables import collect_variables, attach_variable_details
from botend.services.simc_apl.hierarchy import build_hierarchy
from botend.services.wow_spell_display import SpellDisplayReader, plain_text
from botend.templatetags.wow_tags import wow_icon_oss_url


CONTROL_LABELS = {
    'call_action_list': '检查子优先级', 'run_action_list': '转入子优先级',
    'variable': '设置变量', 'cycling_variable': '按目标设置变量',
    'pool_resource': '等待资源', 'wait': '等待', 'auto_attack': '开始自动攻击',
    'snapshot_stats': '记录战斗开始属性', 'potion': '使用药水',
    'use_item': '使用装备', 'use_items': '使用可用装备',
    'invoke_external_buff': '请求外部增益', 'cancel_buff': '取消增益',
    'retarget_auto_attack': '切换自动攻击目标',
    'retarget': '重新选择目标', 'cancel_action': '中断当前动作',
    'strict_sequence': '依次执行技能序列', 'pick_up_fragment': '拾取灵魂残片',
    'apply_poison': '涂抹毒药', 'summon_pet': '召唤宠物',
}
LIST_LABELS = {
    None: '战斗优先级', 'precombat': '战斗准备', 'cooldowns': '爆发技能',
    'trinkets': '饰品', 'variables': '条件变量', 'aoe': '多目标',
    'single_target': '单目标', 'st': '单目标', 'cleave': '顺劈',
}
OPTION_LABELS = {
    'if': '使用条件', 'target_if': '目标选择', 'interrupt_if': '中断引导条件',
    'cancel_if': '取消条件', 'early_chain_if': '提前衔接条件',
    'name': '名称', 'slot': '装备槽位', 'value': '数值', 'value_else': '否则取值',
    'condition': '判断条件', 'op': '运算', 'sec': '等待秒数',
    'cycle_targets': '遍历目标', 'max_cycle_targets': '最多遍历目标数',
    'moving': '移动要求', 'for_next': '为下一项保留资源', 'extra_amount': '额外资源',
    'interrupt': '允许中断引导', 'chain': '连续引导', 'toggle': '启用状态',
    'line_cd': '此优先级检查间隔', 'sync': '同步技能', 'target': '目标',
}


def _talent_spell_id(entry):
    # DB2 backfill stores EntryID in spell_id when a definition has no spell.
    # Only an explicit display relation can validate that same numeric value.
    if entry.display_spell_id and entry.display_spell_id > 0:
        return entry.display_spell_id
    if entry.spell_id and entry.spell_id > 0 and entry.spell_id != entry.node_id:
        return entry.spell_id
    return None


def _talent_entry(entries, runtime_spell_id, definition_spells=None):
    if runtime_spell_id:
        entries = [entry for entry in entries if runtime_spell_id == _talent_spell_id(entry)
                   or (definition_spells or {}).get(entry.node_id) == runtime_spell_id or (
            entry.spell_id == runtime_spell_id and entry.spell_id != entry.node_id
        )]
    # Even a shared display spell does not prove which Entry override to use.
    # Never resolve choice/multi-entry nodes by query order or localized name.
    return entries[0] if len(entries) == 1 else None


@lru_cache(maxsize=64)
def _actor_spells(snapshot_id, actor_id):
    # 成功快照不可变。逐条消费当前专精分片，仅缓存无歧义的动作映射。
    from botend.services.simc_skill_actor_page import ActorDocumentParser
    from botend.services.simc_skill_snapshot_storage import SkillSnapshotActorStorage
    actor = SimcSkillDamageSnapshotActor.objects.filter(pk=actor_id, snapshot_id=snapshot_id).values(
        'id', 'actor_payload', 'payload_storage').first()
    ids = defaultdict(set)
    if actor:
        chunks = SkillSnapshotActorStorage.iterate_json_document(actor, 'actor_payload')
        for action in ActorDocumentParser(chunks).actions():
            sid = action.get('spell_id')
            if type(sid) is int and sid > 0:
                token = action.get('token')
                if token:
                    ids[token].add(sid)
    return {name: next(iter(values)) for name, values in ids.items() if len(values) == 1}


def _snapshot_actions(branch, class_name, spec_name, game_build, revision):
    query = SimcSkillDamageSnapshotActor.objects.filter(
        snapshot__data_branch=branch, snapshot__status='succeeded', snapshot__game_build=game_build,
        class_name=class_name, specialization=spec_name)
    if revision:
        query = query.filter(snapshot__simc_revision=revision)
    key = query.order_by('-snapshot__completed_at', '-snapshot_id').values_list('snapshot_id', 'pk').first()
    try:
        return _actor_spells(*key) if key else {}
    except ValueError:
        logging.getLogger(__name__).warning('动作分片不可用 %s', key, exc_info=True)
        return {}


def _tooltip_text(description, *, spec='', key=None):
    if spec == 'warrior_fury' and key == ('buff', 'fury_mid2_4pc_crit') and not description:
        return '模拟器记录的狂怒第二赛季四件套暴击加成层数。鲁莽结束时清空。'
    # 数值为空时只清理孤立的单位。保留实际点数、“连击点”和“点燃”等完整词。
    description = re.sub(r'(提高|降低|提升|减少)点(?=[，。])', r'\1', description)
    description = re.sub(r'(造成|遭受|额外|伤害和|伤害、)(?:共计|总计|总共)?点(?=[一-龥]{0,4}伤害)', r'\1', description)
    description = re.sub(r'(造成|吸收|恢复)(?:最多|最高|至多)点([一-龥]{0,4}伤害|生命值?)',
                         r'\1\2（上限数值未展开）', description)
    description = re.sub(r'(吸取|抽取|存储|消耗了?|恢复|需要|防止|化解)点(?=生命值|活力|能量|恶魔之怒|怒气|醉拳伤害|伤害)',
                         r'\1一定量的', description)
    description = (description.replace('，最多点。', '（上限数值未展开）。')
                   .replace('，最多不超过点。', '（上限数值未展开）。')
                   .replace('。最大点怒气值。', '，有获取上限。')
                   .replace('恶魔之怒达到点时', '恶魔之怒达到阈值时')
                   .replace('额外产生点的恶魔之怒', '额外产生一定量的恶魔之怒')
                   .replace('提高一定比例点。', '提高一定比例。'))
    # 部分动态上限未展开，保留数量不确定性，不补猜数字。
    description = re.sub(r'\d*w\d+点', '', description)
    description = re.sub(r'超过w\d+个目标', '超过一定数量的目标', description)
    return (re.sub(r'最多(?=多[个名])', '', description)
            .replace('少于多个时', '未达上限时').replace('周期性点', '周期性')
            .replace('有所提高%', '有所提高').replace('有点%的几率', '有一定几率'))


# 已与 SpellMisc 和战斗图标索引交叉核对的 FileDataID。只读随项目发布的三个 WebP。
_LOCAL_ICONS = {1272298: '6855087.webp', 454693: '135956.webp', 224125: '1032474.webp'}


@lru_cache(maxsize=3)
def _local_icon(spell_id):
    path = Path(__file__).resolve().parents[2] / 'data' / 'simc_apl_icons' / _LOCAL_ICONS[spell_id]
    return 'data:image/webp;base64,' + b64encode(path.read_bytes()).decode('ascii')


def _ptr_icon(value):
    if not isinstance(value, str) or not value or 'questionmark' in value.lower():
        return ''
    if re.fullmatch(r'[1-9][0-9]{0,9}\.webp', value):
        from botend.services.site_image_assets import published_image_url
        from botend.services.wow_item_icon_asset import ptr2_tooltip_icon_source
        # 同一 FileDataID 可能只有另一来源的已发布映射。两者均须通过清单。
        return (published_image_url(f'https://assets-ng.maxroll.gg/wow/icons/{value}')
                or published_image_url(ptr2_tooltip_icon_source(value[:-5])))
    return wow_icon_oss_url(value)


def _ptr_icons(ids, version):
    icons = {}

    def snapshots(*branches):
        rows = WowSpellSnapshot.objects.filter(branch__in=branches, spell_id__in=ids - icons.keys()).order_by(
            '-updated_at', '-pk').values_list('spell_id', 'icon', 'display_data__default__icon')
        for sid, icon, compiled in rows:
            if sid not in icons and (url := _ptr_icon(icon) or _ptr_icon(compiled)):
                icons[sid] = url

    snapshots('wowxptr', 'wow_ptr')
    missing = ids - icons.keys()
    if version and missing:
        nodes = WowTalentNodeMetadata.objects.filter(
            Q(spell_id__in=missing) | Q(display_spell_id__in=missing), talent_version=version, is_current=True,
        ).exclude(icon='').order_by('-last_updated', '-pk')
        for sid, display_id, entry, icon in nodes.values_list('spell_id', 'display_spell_id', 'node_id', 'icon'):
            icon = _ptr_icon(icon)
            if not icon:
                continue
            if display_id in missing:
                icons.setdefault(display_id, icon)
            if sid in missing and sid != entry:
                icons.setdefault(sid, icon)
    snapshots('wow')
    return icons


def _ptr_talent_fallback(symbols, traits, nodes):
    by_id, by_token = defaultdict(list), defaultdict(list)
    for node in nodes:
        for sid in {_talent_spell_id(node), node.spell_id}:
            if sid and (sid != node.node_id or sid == node.display_spell_id):
                by_id[sid].append(node)
        token = re.sub('[^a-z0-9_]', '', node.name.lower().strip().replace(' ', '_'))
        if token:
            by_token[token].append(node)
    for key, trait in traits.items():
        if trait is None:
            row = symbols[key]
            choices = by_id[row.spell_id] or by_token[row.token]
            if len(choices) == 1:
                traits[key] = choices[0]
    return {token: entries[0] for token, entries in by_token.items() if len(entries) == 1}


def display_symbols(class_name, spec_name, talent_version=None, *, branch='retail', game_build='', simc_revision='', source=None):
    """仅按已验证的 token 类型和 ID 关联提示，不用名字猜测技能或天赋。"""
    ptr = branch == 'ptr'
    if ptr and talent_version and talent_version.branch != 'ptr':
        talent_version = None
    hero_trees = list(SimcAplSymbolScope.objects.filter(
        class_name=class_name, spec=spec_name, is_active=True, symbol__is_active=True,
    ).exclude(hero_tree__isnull=True).exclude(hero_tree='').values_list('hero_tree', flat=True).distinct())
    # 仅预载当前文档中的标识符。隐式当前动作、目标数等表达式也会引用动作。
    code = re.sub(r'#[^\n]*', '', source or '')
    tokens = set(re.findall(r'[a-zA-Z0-9_]+', code)) if source is not None else None
    spec = f'{class_name}_{spec_name}'
    class_lower = str(class_name or '').strip().lower()
    spec_lower = str(spec_name or '').strip().lower()
    hero_lowers = [str(h or '').strip().lower() for h in hero_trees if str(h or '').strip()]
    scope_filter = (
        Q(class_name__isnull=True)
        | Q(class_name=class_lower, spec__isnull=True)
        | Q(class_name=class_lower, spec=spec_lower, hero_tree__isnull=True)
    )
    if hero_lowers:
        scope_filter |= Q(class_name=class_lower, spec=spec_lower, hero_tree__in=hero_lowers)
    scope_qs = SimcAplSymbolScope.objects.select_related('symbol').filter(
        is_active=True, symbol__is_active=True,
    ).filter(scope_filter)
    if tokens is not None:
        scope_qs = scope_qs.filter(symbol__token__in=tokens)
    all_scope_rows = list(scope_qs)
    candidates = {}
    for hero in [None, *hero_lowers]:
        selected = {}
        ranks = {}
        for row in all_scope_rows:
            rank = _scope_rank(row, class_lower, spec_lower, hero)
            if rank < 0:
                continue
            identity = (row.token, row.symbol_kind)
            current = selected.get(identity)
            if (rank > ranks.get(identity, -1) or
                    (rank == ranks.get(identity, -1) and current is not None and
                     _symbol_preference(row) > _symbol_preference(current))):
                selected[identity], ranks[identity] = row, rank
        for row in selected.values():
            # Engine operations have labels and semantics, not a game-spell tooltip.
            if row.symbol_kind == 'action' and row.token in CONTROL_ACTIONS:
                continue
            candidates.setdefault((row.symbol_kind, row.token), {})[row.pk] = row
    symbols = {}
    for key, rows in candidates.items():
        identities = {(r.spell_id, r.trait_id) for r in rows.values()}
        if len(identities) == 1:
            symbols[key] = next(iter(rows.values()))
    trait_ids = {r.trait_id for r in symbols.values() if r.symbol_kind == 'talent' and r.trait_id}
    entries_by_trait = defaultdict(list)
    nodes = []
    for kind, token in set(re.findall(r'\b(buff|debuff)\.([a-z0-9_]+)', code)):
        key = kind, token
        if key not in candidates and (
                module_spell_id(spec, key, branch, game_build, simc_revision)
                or module_context(spec, key, branch, game_build, simc_revision)):
            symbols[key] = SimcAplSymbolScope(symbol=SimcAplSymbol(symbol_kind=kind, token=token))
    # player.cpp 按当前专精的可用树和规范 token 查 talent.*。
    # 无目录绑定天赋只取唯一当前节点。分层天赋还需要职业模块指定法术。
    requested = set(re.findall(r'\btalent\.([a-z0-9_]+)', code))
    absent = {token for token in requested if ('talent', token) not in candidates}
    armaments = (not ptr and spec == 'paladin_protection' and ('action', 'holy_armaments') in symbols
                 and talent_version and talent_version.branch == 'retail')
    if talent_version and (trait_ids or ptr or absent or armaments):
        canonical_class, canonical_spec = canonical_class_spec(class_name, spec_name) or (class_name, spec_name)
        rows = WowTalentNodeMetadata.objects.filter(
            talent_version=talent_version, class_name__iexact=canonical_class,
            spec_name__iexact=canonical_spec,
        )
        if ptr or absent:
            nodes = rows.filter(is_current=True)
        elif armaments:
            nodes = rows.filter(Q(talent_id__in=trait_ids) | Q(is_current=True, display_spell_id=432459))
        else:
            nodes = rows.filter(talent_id__in=trait_ids)
        tier_ids = {token: module_spell_id(spec, ('talent', token), branch, game_build, simc_revision)
                    for token in absent if re.search(r'_\d+$', token)}
        extra = defaultdict(list)
        for row in nodes:
            # Runtime trait_id is TraitNode; metadata node_id is TraitNodeEntry.
            entries_by_trait[row.talent_id].append(row)
            if absent and row.tree_type in ('class', 'spec', 'hero') and row.talent_id and _talent_spell_id(row):
                token = re.sub('[^a-z0-9_]', '', row.name.lower().strip().replace(' ', '_'))
                if token in absent:
                    extra[token].append(row)
                for alias, sid in tier_ids.items():
                    if sid == _talent_spell_id(row) and alias.rsplit('_', 1)[0] == token and row.tree_type == 'spec':
                        extra[alias].append(row)
        for token, choices in extra.items():
            if ptr and len(choices) > 1 and (entry := ptr_talent_entry(spec, token, game_build, simc_revision)):
                choices = [node for node in choices if (node.node_id, node.talent_id, _talent_spell_id(node)) == entry]
            if len(choices) == 1:
                node = choices[0]
                symbols['talent', token] = SimcAplSymbolScope(
                    symbol=SimcAplSymbol(symbol_kind='talent', token=token),
                    trait_id=node.talent_id, spell_id=_talent_spell_id(node))
    traits = {
        key: _talent_entry(entries_by_trait[row.trait_id], row.spell_id)
        for key, row in symbols.items() if row.symbol_kind == 'talent'
    }
    unresolved = {key: row for key, row in symbols.items()
                  if row.symbol_kind == 'talent' and row.spell_id and traits[key] is None}
    if unresolved:
        from .talent_entry_source import definition_spell_ids
        source_spells = definition_spell_ids(talent_version, {
            entry.node_id for row in unresolved.values() for entry in entries_by_trait[row.trait_id]
        })
        for key, row in unresolved.items():
            traits[key] = _talent_entry(entries_by_trait[row.trait_id], row.spell_id, source_spells)
    if ptr:
        for key, row in unresolved.items():
            entry = ptr_talent_entry(spec, row.token, game_build, simc_revision, row.spell_id)
            if entry and not traits[key] and row.trait_id == entry[1]:
                traits[key] = next((node for node in entries_by_trait[row.trait_id]
                                    if (node.node_id, node.talent_id, _talent_spell_id(node)) == entry), None)
    related = _ptr_talent_fallback(symbols, traits, nodes) if ptr else {}
    actions = {}
    if game_build and any(not row.spell_id and key[0] == 'action' for key, row in symbols.items()):
        actions = _snapshot_actions(branch, class_name, spec_name, game_build, simc_revision)
    ids = {}
    for key, row in symbols.items():
        if key[0] == 'talent':
            ids[key] = _talent_spell_id(traits[key]) if traits[key] else None
        else:
            ids[key] = row.spell_id
            if not ids[key] and key[0] == 'action':
                ids[key] = actions.get(row.token)
            if not ids[key]:
                fallback = module_spell_id(
                    spec, key, branch, game_build, simc_revision,
                    runtime_action=row.identity_source == 'runtime_action' and row.spec == spec_name)
                if not row.identity_candidates or fallback in row.identity_candidates:
                    ids[key] = fallback
    # 组合动作与内部状态没有唯一法术。仅预载明确关联的基础技能供提示使用。
    contexts = {}
    for key, sid in ids.items():
        if sid is None and (context := module_context(spec, key, branch, game_build, simc_revision)):
            contexts[key] = context
            ids[key] = context[2]
    # 正式服快照分批更新，已编译中央说明不以底层行的采集版本为准。
    reader = SpellDisplayReader(talent_version.branch if talent_version else branch,
                                game_build=game_build if ptr else '')
    reader.preload(set(ids.values()) - {None})
    details = {}
    for key, sid in ids.items():
        if not sid:
            continue
        data = reader.get(sid, class_name=class_name, spec_name=spec_name,
                          node_id=traits[key].node_id if traits.get(key) else None)
        if not ptr and game_build and not symbols[key].spell_id and key[0] != 'talent':
            snapshot = reader.rows.get(sid)
            if snapshot and not (snapshot.display_data or {}).get('default') and snapshot.snapshot_build != game_build:
                data = {'icon': data.get('icon')}
        details[key] = data
    tips = {}
    direct = {key: _ptr_icon(data.get('icon')) for key, data in details.items()}
    for key, trait in traits.items():
        if trait and not direct.get(key):
            direct[key] = _ptr_icon(trait.icon)
    missing = {sid for key, sid in ids.items() if sid and not direct.get(key)}
    icons = _ptr_icons(missing, talent_version) if ptr and missing else {}
    missing -= icons.keys()
    if missing:
        from botend.services.combat_replay_activity import spell_icons
        icons.update({sid: url for sid, url in spell_icons(missing).items()
                      if url and 'questionmark' not in url.lower()})
    if ptr:
        from botend.constants.wow import resolve_spec_identity
        from botend.services.simc_ptr_spell_tooltips import open_ptr_spell_tooltips, tooltip_is_chinese
        if reader.name_source:
            try:
                spec_id = resolve_spec_identity(class_name=class_name, spec_name=spec_name)[0]
            except ValueError:
                spec_id = None
            with open_ptr_spell_tooltips(reader.name_source) as index:
                if index:
                    tips = index.display_texts(set(ids.values()) - {None}, spec_id)
    result = {}
    for key, row in symbols.items():
        trait = traits.get(key)
        sid = ids[key]
        data = details.get(key, {})
        name = data.get('name_zh') or (trait.name_zh if trait else '') or row.name_zh or data.get('name') or row.name_en or row.token
        description = data.get('description_zh') or data.get('description') or (
            plain_text(trait.description_zh) or plain_text(trait.description) if trait else '')
        if row.symbol_kind in ('buff', 'debuff', 'dot'):
            description = data.get('aura_description_zh') or data.get('aura_description') or description
        if ptr and trait:
            name = trait.name_zh or name
            if sid == 1322819 and trait.node_id == 117300 and name == 'Halo':
                name = '光晕'
            description = plain_text(trait.description_zh) or description
        icon = direct.get(key) or icons.get(sid, '')
        if not icon and sid in _LOCAL_ICONS:
            icon = _local_icon(sid)
        if sid == 451199 and not icon:
            # unique_gear_thewarwithin::spymasters_web，饰品 220202 的叠层增益。
            icon = _ptr_icon('inv_11_0_raid_spymastersweb_purple')
        if ptr:
            desc, aura = tips.get(sid, ('', ''))
            if key[0] in ('buff', 'debuff', 'dot') and tooltip_is_chinese(aura):
                description = plain_text(aura)
            elif tooltip_is_chinese(desc):
                description = plain_text(desc)
            elif key[0] in ('action', 'cooldown') and desc:
                translated = projected_description(desc, spec, key, sid, branch, game_build, simc_revision)
                if translated != desc:
                    description = translated
            node = related.get(row.token)
            # 已确认的触发光环和施法可能与天赋本体不同。缺正文时保留带标注的原关联提示。
            module_match = not row.spell_id and module_spell_id(spec, key, branch, game_build, simc_revision) == sid
            if (node and key[0] in ('action', 'buff', 'debuff', 'cooldown')
                    and (not sid or not description and (sid == _talent_spell_id(node) or module_match))):
                if not sid or name == row.token:
                    name = node.name_zh or name
                icon = icon or _ptr_icon(node.icon)
                description = f'关联天赋「{node.name_zh or node.name}」：{plain_text(node.description_zh) or "暂无中文说明"}'
        if armaments and sid == 432459 and key == ('action', 'holy_armaments') and 'Holy Armament' in description:
            # 两个入口对应同一施法，仅当同专精的中文说明一致时复用。
            texts = {plain_text(n.description_zh.replace('|n', ' ')) for n in nodes
                     if n.is_current and _talent_spell_id(n) == sid and n.description_zh}
            if len(texts) == 1 and '神圣军备' in next(iter(texts)):
                description = texts.pop()
        description = projected_description(description, spec, key, sid, branch, game_build, simc_revision)
        if note := module_aura_note(spec, key, sid, branch, game_build, simc_revision, description):
            name = note[0] if name == row.token else name
            description = '模拟机制：' + note[1]
        if key in contexts:
            label, explanation, base = contexts[key]
            description = f'关联技能「{name}」：{explanation}' if base else explanation
            name = label
        result[key] = {
            'name': name, 'token': row.token, 'spell_id': sid, 'kind': row.symbol_kind,
            'icon': icon,
            'description': _tooltip_text(description, spec=spec, key=key) or '当前资料尚未提供说明。',
            'hero_tree_ids': [trait.db2_subtree_id] if trait and trait.db2_subtree_id else [],
        }
        if key in contexts:
            result[key].update(spell_id=None, related_spell_id=sid)
    # 关联技能可提供操作上下文，但不把动作 ID 写成计时器或持续效果 ID。
    for (kind, token), item in result.items():
        if kind in ('cooldown', 'dot') and not item['spell_id'] and (kind, token) not in contexts:
            action = result.get(('action', token))
            if action and action.get('spell_id'):
                item.update(related_action(action, kind))
    return result


def _text(value):
    return {'text': str(value)}


def readable_apl(source, symbols, *, hero_id=None, hero_ids=None):
    document = parse(source or '')
    groups, unsupported = OrderedDict(), []
    issue_lines = {issue.range.start.line for issue in document.issues}
    for line in document.lines:
        if isinstance(line, InvalidLine):
            unsupported.append({'line': line.range.start.line, 'text': line.text})
        if not isinstance(line, ActionAssignment):
            continue
        key = line.list_name
        group = groups.setdefault(key, {'name': key, 'label': list_title(key), 'rows': [], 'entries': [], 'calls': []})
        if line.operator == '=':
            group['rows'] = []
            group['calls'] = []
        for action in line.actions:
            raw = line.text[action.range.start.column - 1:action.range.end.column - 1]
            if not isinstance(action, ActionEntry) or line.range.start.line in issue_lines:
                group['rows'].append({'unsupported': True, 'raw': raw, 'line': line.range.start.line})
                continue
            options = {opt.name: opt for opt in action.options if isinstance(opt, Option)}
            if action.name in ('call_action_list', 'run_action_list') and 'name' in options:
                group['calls'].append((options['name'].value, options, action.name))
            options = filter_options(options, hero_id, symbols)
            if options is None:
                continue
            target = options.get('name') if action.name in ('call_action_list', 'run_action_list') else None
            group['rows'].append({
                'name': action.name, 'label': CONTROL_LABELS.get(action.name, action.name),
                'reference': None if action.name in CONTROL_ACTIONS else symbols.get(('action', action.name)),
                '_display_options': options,
                **({'_routing_options': options} if target else {}),
                'target': target.value if target else None,
                'behavior': ('子列表没有执行技能时，继续检查下一项。' if action.name == 'call_action_list' else
                             '转入子列表，停止继续检查当前列表。' if action.name == 'run_action_list' else ''),
                'control': action.name in CONTROL_ACTIONS, 'raw': raw, 'line': line.range.start.line,
            })
    original_targets = label_hero_paths(groups, symbols, hero_ids, hero_id)
    for group in groups.values():
        del group['calls']
    if hero_id:
        groups = reachable_groups(groups, original_targets)
    for index, group in enumerate(groups.values()):
        group['anchor'] = f'apl-list-{index}'
    for group in groups.values():
        for index, row in enumerate(group['rows'], start=1):
            row['priority'] = index
            row['anchor'] = f"{group['anchor']}-rule-{index}"
            if row.get('target') is not None:
                target = groups.get(row['target'])
                row['target_anchor'] = target['anchor'] if target else ''
                row['target_label'] = target['label'] if target else row['target']
    variables = collect_variables(groups)
    context = ConditionContext(symbols, variables=variables)
    for group in groups.values():
        for row in group['rows']:
            if row.get('unsupported'):
                continue
            local = context.for_action(row['name'])
            options = row['_display_options']
            fields = []
            for opt in options.values():
                if row['target'] is not None and opt.name == 'name':
                    continue
                if opt.expression:
                    boolean = opt.name in ('if', 'condition', 'interrupt_if', 'cancel_if', 'early_chain_if') or opt.expression_selector == 'first'
                    segments = (describe_condition if boolean else describe_amount)(opt.expression, local)
                else:
                    segments = [_text(opt.value)]
                selector = {'min': '取最小值的目标：', 'max': '取最大值的目标：', 'first': '首个符合条件的目标：'}.get(opt.expression_selector, '')
                if selector:
                    segments.insert(0, _text(selector))
                fields.append({'name': opt.name, 'label': OPTION_LABELS.get(opt.name, opt.name), 'segments': segments})
            row.update(action_guide(row['name'], options, local), fields=fields)
            row['condition_diagnostics'] = diagnostics([p for field in fields for p in field['segments']])
            row['has_unexplained_conditions'] = any(d['reason'] in ('unknown_semantics', 'undefined_variable') for d in row['condition_diagnostics'])
    attach_variable_details(groups, variables)
    annotate_routes(groups, context)
    hierarchy = build_hierarchy(groups)
    return {'groups': list(groups.values()), 'hierarchy': hierarchy, 'unsupported': unsupported,
            'count': sum(len(g['rows']) for g in groups.values())}

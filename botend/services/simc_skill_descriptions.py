"""归一化表的技能、天赋和状态展示资料；不参与伤害计算。"""

import re
from functools import lru_cache

from django.db.models import Q

from botend.constants.wow import SPEC_IDENTITY_MAP
from botend.models import WowTalentNodeMetadata
from botend.services.simc_ptr_spell_tooltips import PTR_71269_SPELL_SOURCE, open_ptr_spell_tooltips, tooltip_is_chinese
from botend.services.wow_spell_display import SpellDisplayReader
from botend.wow.talents.versioning import TalentVersionResolver


def _key(value):
    return re.sub(r'[\s_-]+', '', str(value or '').casefold())


def _positive_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _action_spells(action):
    ids = action.get('spell_id'), action.get('reporting_root_spell_id')
    if action.get('reporting_root_component') and action.get('reporting_root_token') != action.get('token'):
        return ids[::-1]
    return ids


def _effect_uses_aura(effect):
    return effect.get('source_kind') in {'buff', 'debuff'} or effect.get('source_type') == 'runtime_state'


def _restore_feral_talent_name(action):
    variant = action.get('variant') or {}
    # 野性专精树上的 Entry 103164 → Definition 108169 → Spell 48484。
    if action.get('spell_id') not in (1822, 155722) or variant.get('trait_entry_id') != 103164:
        return
    variant['talent_name_zh'] = '感染伤口'
    label = str(variant.get('runtime_condition_display') or variant.get('runtime_condition') or '')
    if label:
        original = str(variant.get('talent_name') or '')
        if original:
            variant['runtime_condition_display'] = label.replace(original, '感染伤口', 1)


_SPEC_IDS = {tuple(map(_key, identity)): spec_id for spec_id, identity in SPEC_IDENTITY_MAP.items()}


# 兼容未附带专精说明的 71269 索引，沿用 e266d591 已核实的顺劈打击译文。
_LEGACY_CLEAVING_STRIKES_TEXT = {
    'blood': '当你在枯萎凋零中时，心脏打击可击中最多3名额外的敌人。 离开枯萎凋零后，其增益效果可持续4秒。',
    'frost': '冷酷严冬期间，冰霜之镰额外造成20%的伤害。',
    'unholy': '天灾打击和脓疮打击的伤害提高10%。',
}
_LEGACY_CLEAVING_STRIKES_CORRUPTION = '最多3天灾打击和脓疮打击的伤害提高10%。名额外的敌人'


def _restore_legacy_cleaving_strikes(variant, specialization):
    if variant.get('trait_entry_id') != 96202:
        return
    preferred = ('talent_description_zh', 'talent_description')
    current = next((variant[field] for field in preferred if variant.get(field)), '')
    corrupt = _LEGACY_CLEAVING_STRIKES_CORRUPTION in ''.join(current.split())
    if corrupt or not tooltip_is_chinese(current):
        if text := _LEGACY_CLEAVING_STRIKES_TEXT.get(specialization):
            variant['talent_description_zh'] = text
        elif corrupt:
            for field in preferred:
                if _LEGACY_CLEAVING_STRIKES_CORRUPTION in ''.join((variant.get(field) or '').split()):
                    variant.pop(field)


_PUBLIC_NAMES_71269 = {
    ('shaman', 'enhancement'): (114051, 'Ascendance', '升腾', 'wago_zhCN'),
    ('rogue', 'assassination'): (1250036, 'Inspiring Strike', '鼓舞打击', 'wago_zhCN'),
    ('monk', 'brewmaster'): (346104, 'Windwalker Monk Two-Hand Adjustment', '踏风武僧双手武器调整', 'project_translation'),
    ('monk', 'windwalker'): (346104, 'Windwalker Monk Two-Hand Adjustment', '踏风武僧双手武器调整', 'project_translation'),
}


# 这些条件来自 SimC 人工审定的作用域说明，它们不是客户端 Spell 模板。
_REVIEWED_MASTERY_COPY = {
    ('受动作精通标记限制；主路径全额需 Tyranny 与 Dragonrage，部分派生动作仅需 Tyranny。'
     '非全额按目标血量，常规路径最低30%，light_of_creation 无此下限；残余伤害按原生路径避免重复乘算'): (
        '仅适用于受精通加成的动作。常规动作在点出残暴且狂龙之怒生效时获得全额精通加成，部分派生动作只需点出残暴。'
        '未满足全额条件时按目标当前生命值计算，常规动作至少计入全额加成的30%，装备技能「造物之光」不受此下限约束；'
        '残余伤害沿用技能本身的计算，避免重复计入精通。'
    ),
    '须精通效果有效、动作启用 ww_mastery 且 combo_strikes 增益有效；首次或更换可连击动作触发，重复可连击动作结束连击': (
        '精通效果和「连击」增益均须生效，且当前动作须受组合拳精通加成。'
        '首次使用可连击动作，或更换为另一个可连击动作时触发；连续重复同一可连击动作会结束连击。'
    ),
    '受动作精通标记限制；Voidform 自动按3层并叠加 Madness Weaving 权重，否则按已生效或当前施放的相关持续伤害及原生权重计算': (
        '仅适用于受精通加成的动作。在虚空形态下自动按3层计算，并叠加「疯狂编织」的权重；'
        '其他情况下，按目标身上已生效或当前正在施放的相关持续伤害及其原有权重计算。'
    ),
    '仅受影响的毁灭动作；常规随机取精通加成的50%至100%，特定动作可由 Chaos Incarnate 提高下限；normalize 分支取对应区间均值': (
        '仅适用于受精通加成的毁灭动作。一般在精通加成的50%至100%之间随机取值；'
        '「混乱具象」可提高特定动作的下限。归一化计算使用相应区间的平均值。'
    ),
}


def _restore_mastery_condition(identity, row):
    if (row.get('scope_evidence') != 'reviewed_dbc_native_effect_scope'
            or _key(row.get('source_class')) != identity[0]
            or identity[1] not in map(_key, row.get('specializations') or ())):
        return
    for detail in row.get('effect_details') or ():
        if (detail.get('value_kind') == 'mastery' and detail.get('evidence') == 'dbc_native'
                and not detail.get('runtime_condition_display')):
            if chinese := _REVIEWED_MASTERY_COPY.get(detail.get('runtime_condition')):
                detail['runtime_condition_display'] = chinese
                detail['runtime_condition_display_source'] = 'simc_reviewed_condition'


def _restore_reviewed_card_name(actor, row):
    reviewed = _PUBLIC_NAMES_71269.get((_key(actor.get('class')), _key(actor.get('specialization') or actor.get('spec'))))
    if reviewed is None:
        return
    sid, original, zh, source = reviewed
    current_name = _key(row.get('display_name')).removeprefix('buff.')
    if current_name != _key(original):
        return
    direct = sid in (row.get('source_spell_ids') or ()) or row.get('owner_spell_id') == sid
    # 奇袭的这张卡由天赋探针归因，状态法术记录在真实的自有状态条件里。
    inspiring_strike = sid == 1250036 and row.get('source_type') == 'talent' and any(
        state.get('spell_id') == sid and state.get('token') == 'buff.inspiring_strike' and state.get('scope') == 'self'
        for state in row.get('runtime_conditions') or ())
    if not direct and not inspiring_strike:
        return
    row['display_name'] = zh
    if _key(row.get('talent_name')) == _key(original) and not tooltip_is_chinese(row.get('talent_name_zh') or ''):
        row['talent_name_zh'] = zh
    row['display_name_evidence'] = {'spell_id': sid, 'source': source, 'original': original,
                                    'game_build': PTR_71269_SPELL_SOURCE['game_build']}


class FrozenPtrTooltipProjection:
    def __init__(self, reader, proof, class_name, spec_name):
        self.reader = reader
        self.reviewed_build = proof == PTR_71269_SPELL_SOURCE
        self.identity = _key(class_name), _key(spec_name)
        self.feral = self.reviewed_build and self.identity == ('druid', 'feral')
        self.spec_id = _SPEC_IDS.get(self.identity)
        self.legacy_cleaving_strikes = (self.reviewed_build and self.identity[0] == 'deathknight'
                                       and (reader is None or not reader.specialization_tooltips))

    @staticmethod
    def _put(row, field, candidates):
        if any(tooltip_is_chinese(row.get(key) or '') for key in (field + '_zh', field)):
            return
        english = ''
        for text in candidates:
            if tooltip_is_chinese(text):
                row[field + '_zh'] = text
                break
            english = english or text
        if english and not row.get(field):
            row[field] = english

    def _spells(self, ids, *, aura=False):
        for sid in ids:
            if _positive_id(sid):
                description, aura_text, status, _ = self.reader.spell(sid)
                # 386652 引用的 386653 正文逐项指回 386652 的效果和叠层。
                # 其他状态优先使用本体光环，正文能求值不证明它描述了本体数值。
                bound_body = self.reviewed_build and sid == 386652 and status == 'rendered'
                yield aura_text if aura and aura_text and not bound_body else description

    def _context(self, row, *, talent=True):
        # talent_id 是站内标识，只有明确存为 TraitEntry 的编号才能关联 DB2。
        entry = row.get('trait_entry_id')
        if talent and _positive_id(entry) and (sid := self.reader.trait_spell(entry)):
            if scoped := self.reader.specialization_text(sid, self.spec_id):
                row['talent_description_zh'] = scoped
            else:
                description = self.reader.spell(sid)[0]
                if not self.spec_id and not description and self.reader.has_specialization_text(sid):
                    row.pop('talent_description_zh', None)
                    row.pop('talent_description', None)
                else:
                    self._put(row, 'talent_description', (description,))
        for state in row.get('runtime_conditions') or ():
            self._put(state, 'description', self._spells((state.get('spell_id'),), aura=True))

    def action(self, row):
        if self.feral:
            _restore_feral_talent_name(row)
        variant = row.get('variant')
        if variant and self.legacy_cleaving_strikes:
            _restore_legacy_cleaving_strikes(variant, self.identity[1])
        if self.reader is not None:
            self._put(row, 'description', self._spells(_action_spells(row)))
            if variant:
                self._context(variant)

    def cards(self, actor):
        for row in actor.get('global_skill_effects') or ():
            if self.reviewed_build:
                _restore_reviewed_card_name(actor, row)
                _restore_mastery_condition(self.identity, row)
            if self.reader is not None:
                aura = _effect_uses_aura(row)
                self._context(row, talent=not aura)
                for detail in row.get('effect_details') or ():
                    self._context(detail, talent=not aura)
                if aura or not tooltip_is_chinese(row.get('talent_description_zh') or ''):
                    self._put(row, 'description', self._spells(row.get('source_spell_ids') or (), aura=aura))


def attach_skill_damage_descriptions(actor, *, game_build='', branch='retail', reader=None, version=None):
    """按单个专精批量补齐说明，兼容旧快照的流式读取。原地修改展示副本。"""
    proof = actor.get('ptr_skill_localization') or {}
    if reader is None and branch == 'ptr' and proof.get('game_build') == game_build:
        with open_ptr_spell_tooltips(proof) as tip_reader:
            projection = FrozenPtrTooltipProjection(tip_reader, proof, actor.get('class'),
                                                    actor.get('specialization') or actor.get('spec'))
            for action in actor.get('actions', []):
                projection.action(action)
            projection.cards(actor)
        return actor
    actions = [row for row in actor.get('actions', []) if isinstance(row, dict)]
    effects = [row for row in actor.get('global_skill_effects', []) if isinstance(row, dict)]
    variants = [row.get('variant') or {} for row in actions]
    conditions = [condition for row in variants + effects
                  for condition in row.get('runtime_conditions', []) if isinstance(condition, dict)]
    spell_ids = {sid for action in actions
                 for sid in (action.get('spell_id'), action.get('reporting_root_spell_id'))
                 if _positive_id(sid)}
    spell_ids.update(sid for effect in effects for sid in effect.get('source_spell_ids', [])
                     if _positive_id(sid))
    spell_ids.update(row['spell_id'] for row in conditions if _positive_id(row.get('spell_id')))
    talent_ids = {row['talent_id'] for row in variants + effects if _positive_id(row.get('talent_id'))}
    entries = {row['trait_entry_id'] for row in variants + effects
               if _positive_id(row.get('trait_entry_id'))}
    class_key = _key(actor.get('class'))
    spec_key = _key(actor.get('specialization') or actor.get('spec'))
    # 只查询当前专精引用的说明；不能把线上全量技能和历代天赋缓存到每个进程。
    if reader is None:
        try:
            version = TalentVersionResolver.resolve(version_key=branch)
        except ValueError:
            version = None
    talents = list(WowTalentNodeMetadata.objects.filter(talent_version=version).filter(
        Q(id__in=talent_ids) | Q(node_id__in=entries)
        | Q(spell_id__in=spell_ids) | Q(display_spell_id__in=spell_ids)
    ).values('id', 'node_id', 'spell_id', 'display_spell_id', 'class_name', 'spec_name')) if version else []
    talents = [row for row in talents if
               (not row['class_name'] or _key(row['class_name']) == class_key) and
               (not row['spec_name'] or _key(row['spec_name']) == spec_key)]
    spell_ids.update(sid for row in talents for sid in (row['spell_id'], row['display_spell_id']) if _positive_id(sid))
    reader = reader or SpellDisplayReader(branch)
    reader.preload(spell_ids)
    def display(sid, node_id=None):
        return reader.get(sid, class_name=class_key, spec_name=spec_key, node_id=node_id)

    def talent_text(sid, locale, *, talent_id=None, entry_id=None):
        rows = [row for row in talents if
                (row['id'] == talent_id if talent_id else
                 row['node_id'] == entry_id if entry_id else
                 sid in (row['spell_id'], row['display_spell_id']))]
        field = 'description_zh' if locale == 'zhCN' else 'description'
        candidates = {display(row['display_spell_id'] or row['spell_id'], row['node_id']).get(field, '') for row in rows}
        candidates.discard('')
        return next(iter(candidates)) if len(candidates) == 1 else ''

    @lru_cache(maxsize=None)
    def spell_text(sid, locale, aura=False):
        row = display(sid)
        field = 'description_zh' if locale == 'zhCN' else 'description'
        return (row.get('aura_' + field) if aura else '') or row.get(field, '') or talent_text(sid, locale)

    def attach(row, ids=(), *, prefix='', aura=False, talent=False):
        for locale, suffix in (('zhCN', '_zh'), ('enUS', '')):
            field = f'{prefix}description{suffix}'
            text = ''
            if talent:
                text = talent_text(None, locale, talent_id=row.get('talent_id')) if row.get('talent_id') else ''
                if not text and row.get('trait_entry_id'):
                    text = talent_text(None, locale, entry_id=row['trait_entry_id'])
            if not text:
                text = next((value for sid in ids if _positive_id(sid)
                             if (value := spell_text(sid, locale, aura))), '')
            if text:
                row[field] = text
            # 已冻结的说明保留；没有资料时不生成无意义的提示文字。

    for action in actions:
        attach(action, _action_spells(action))
        variant = action.get('variant') or {}
        if variant.get('talent_id') or variant.get('trait_entry_id'):
            attach(variant, prefix='talent_', talent=True)
    for condition in conditions:
        # Reviewed global conditions may only carry token/ID, even when the
        # enclosing effect already has a Chinese title. Reuse the same bounded
        # spell lookup for old snapshots; never translate by token or copy the
        # enclosing talent's name to a different buff identity.
        name = str(display(condition.get('spell_id')).get('name_zh') or '').strip()
        if not re.search(r'[\u3400-\u9fff]', str(condition.get('name_zh') or '')):
            if re.search(r'[\u3400-\u9fff]', name):
                condition['name_zh'] = name
        if (condition.get('display_name')
                and not re.search(r'[\u3400-\u9fff]', str(condition['display_name']))
                and re.search(r'[\u3400-\u9fff]', str(condition.get('name_zh') or ''))):
            condition['display_name'] = condition['name_zh']
        attach(condition, [condition.get('spell_id')], aura=True)
    for effect in effects:
        aura = _effect_uses_aura(effect)
        attach(effect, effect.get('source_spell_ids', []), aura=aura, talent=not aura)
        if not effect.get('description_zh') and effect.get('talent_description_zh'):
            effect['description_zh'] = effect['talent_description_zh']
        if not effect.get('description') and effect.get('talent_description'):
            effect['description'] = effect['talent_description']
    return actor

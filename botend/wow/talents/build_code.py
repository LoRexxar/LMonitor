# -*- coding: utf-8 -*-

from botend.constants.hero_talents import hero_subtree_name_by_id, hero_subtree_name_zh, spec_hero_subtree_ids
from botend.constants.wow import SPEC_IDENTITY_MAP

DEFAULT_HEADER_VERSION = 2
BASE64_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'
BASE64_LOOKUP = {char: index for index, char in enumerate(BASE64_ALPHABET)}


class UnverifiedTalentCode(ValueError):
    def __init__(self):
        super().__init__('当前版本无法可靠还原这段天赋代码，已保留原码。')


class TalentBuildCodeDecoder:
    HEADER_VERSION_BITS = 8
    SPEC_ID_BITS = 16
    TREE_HASH_BITS = 128
    RANKS_PURCHASED_BITS = 6

    @classmethod
    def extract_spec_id(cls, build_code):
        build_code = str(build_code or '').strip()
        stream = _ImportBitStream(build_code)
        if stream.total_bits < cls.HEADER_VERSION_BITS + cls.SPEC_ID_BITS:
            return 0
        stream.extract(cls.HEADER_VERSION_BITS)
        return stream.extract(cls.SPEC_ID_BITS)

    @classmethod
    def resolve_spec_identity(cls, build_code):
        """Resolve a complete import header to the site's canonical class/spec identity."""
        build_code = str(build_code or '').strip()
        minimum_bits = cls.HEADER_VERSION_BITS + cls.SPEC_ID_BITS + cls.TREE_HASH_BITS
        if len(build_code) * 6 < minimum_bits:
            return None
        if any(char not in BASE64_LOOKUP for char in build_code):
            return None
        return SPEC_IDENTITY_MAP.get(cls.extract_spec_id(build_code))

    @classmethod
    def matches_spec(cls, build_code, class_name, spec_name):
        """Return True only when the import header proves the expected specialization."""
        return cls.resolve_spec_identity(build_code) == (class_name, spec_name)

    @classmethod
    def decode_node_states(cls, build_code, full_nodes, *, strict=False):
        return cls._decode(build_code, full_nodes, strict=strict) or {}

    @classmethod
    def decode_for_display(cls, build_code, full_nodes, class_name, spec_name):
        if not cls.matches_spec(build_code, class_name, spec_name):
            raise UnverifiedTalentCode()
        states = cls._decode(build_code, full_nodes, strict=True, allow_zero_tail=True)
        if states is None:
            raise UnverifiedTalentCode()
        return states

    @classmethod
    def _decode(cls, build_code, full_nodes, *, strict, allow_zero_tail=False):
        build_code = str(build_code or '').strip()
        if not build_code or not full_nodes:
            return None

        stream = _ImportBitStream(build_code)
        if stream.total_bits < (cls.HEADER_VERSION_BITS + cls.SPEC_ID_BITS + cls.TREE_HASH_BITS):
            return None

        version = stream.extract(cls.HEADER_VERSION_BITS)
        if strict and version != DEFAULT_HEADER_VERSION:
            return None
        stream.extract(cls.SPEC_ID_BITS)
        for _ in range(16):
            stream.extract(8)

        states = {}
        ordered_nodes = cls._ordered_nodes(full_nodes)
        for node in ordered_nodes:
            node_key = _build_node_key(node)
            if not node_key:
                continue

            is_selected = stream.extract(1) == 1
            is_purchased = False
            is_partially_ranked = False
            partial_ranks = 0
            is_choice_node = False
            choice_selection = 0

            if is_selected:
                is_purchased = stream.extract(1) == 1
                if is_purchased:
                    is_partially_ranked = stream.extract(1) == 1
                    if is_partially_ranked:
                        partial_ranks = stream.extract(cls.RANKS_PURCHASED_BITS)
                    is_choice_node = stream.extract(1) == 1
                    if is_choice_node:
                        choice_selection = stream.extract(2)
                        if strict and choice_selection >= len(node.get('choice_options') or ()):
                            return None

            if not is_selected:
                continue

            max_points = cls._effective_max_points(node)
            if not is_purchased:
                # Blizzard import strings mark granted/default nodes as selected
                # but not purchased. Render the granted rank as active while
                # preserving purchased=False so counters can exclude its cost.
                points = 1
            elif is_partially_ranked:
                points = partial_ranks
            else:
                points = max_points

            states[node_key] = {
                'selected': True,
                'purchased': is_purchased,
                'points': max(0, points),
                'is_choice_node': is_choice_node,
                'choice_selection': choice_selection,
            }
        if strict:
            remaining = stream.total_bits - stream.bits_read
            if remaining < 0 or (not allow_zero_tail and remaining >= 6):
                return None
            # 旧预设可携带末尾未选节点。只接受完整读完当前节点后的全零填充。
            if allow_zero_tail and (stream.remaining_value or any(stream.values[stream.index + 1:])):
                return None
        return states

    @staticmethod
    def _effective_max_points(node):
        try:
            max_points = int(node.get('max_points') or 1)
        except (TypeError, ValueError):
            max_points = 1
        # Multi-entry rank pools must be identified explicitly. A hero subtree
        # selector can also be represented as a hero_anchor with choice_options,
        # but its entries are alternatives and must not be summed as ranks.
        if not (node.get('is_apex_talent') or node.get('apex_entries')):
            return max_points
        option_points = 0
        for option in node.get('apex_entries') or node.get('choice_options') or []:
            try:
                option_points += int(option.get('max_points') or 0)
            except (TypeError, ValueError):
                continue
        if option_points > max_points:
            return option_points
        return max_points

    @staticmethod
    def _ordered_nodes(full_nodes):
        """对节点列表去重并按 Blizzard canonical ordering 排序。

        Build code 按 talent_id（DB2 TraitNode ID）顺序编码每个节点。
        对于 choice 节点，整个 TraitNode 只占一个 decode 位（不是每个 entry 一个位）。
        """

        def _sort_key(node):
            return (
                int(node.get('talent_id') or 0),
                int(node.get('node_id') or 0),
            )

        # 按 talent_id 去重 — choice 节点的多个 entry 应合并为一个
        dedup = {}
        for node in full_nodes:
            tid = node.get('talent_id')
            if not tid:
                continue
            key = str(tid)
            if key in dedup:
                continue
            dedup[key] = dict(node)
        return sorted(dedup.values(), key=_sort_key)


class TalentBuildCodeEncoder:
    """使用同版本节点位序生成并校验 Blizzard 导入字符串。"""

    @classmethod
    def encode_node_states(cls, reference_build_code, full_nodes, selected_nodes, *, active_hero_subtree=None):
        reference_build_code = str(reference_build_code or '').strip()
        if not reference_build_code or not full_nodes:
            return ''

        ordered_nodes = TalentBuildCodeDecoder._ordered_nodes(full_nodes)
        if not ordered_nodes:
            return ''

        header_bits = (
            TalentBuildCodeDecoder.HEADER_VERSION_BITS
            + TalentBuildCodeDecoder.SPEC_ID_BITS
            + TalentBuildCodeDecoder.TREE_HASH_BITS
        )
        reference_stream = _ImportBitStream(reference_build_code)
        if reference_stream.total_bits < header_bits:
            return ''

        writer = _ImportBitWriter()
        writer.write(reference_stream.extract(TalentBuildCodeDecoder.HEADER_VERSION_BITS), TalentBuildCodeDecoder.HEADER_VERSION_BITS)
        spec_id = reference_stream.extract(TalentBuildCodeDecoder.SPEC_ID_BITS)
        writer.write(spec_id, TalentBuildCodeDecoder.SPEC_ID_BITS)
        for _ in range(16):
            writer.write(reference_stream.extract(8), 8)

        selected_nodes = list(selected_nodes or [])
        explicit_selected_keys = set()
        selected_lookup = cls._build_selected_lookup(
            selected_nodes,
            ordered_nodes,
            explicit_keys=explicit_selected_keys,
        )
        reference_states = TalentBuildCodeDecoder.decode_node_states(reference_build_code, ordered_nodes)

        # Granted/default nodes may be selected in the import string while being
        # absent from the active simulator subtree. They are not user-spendable,
        # so preserve their reference bits unless the visible payload supplies
        # that same canonical node.
        active = _to_int(active_hero_subtree)
        if not active:
            subtrees = {_to_int(node.get('db2_subtree_id')) for node in ordered_nodes
                        if node.get('tree_type') == 'hero' and _build_node_key(node) in selected_lookup} - {None, 0}
            if len(subtrees) == 1:
                active = subtrees.pop()
        inactive = {_build_node_key(n) for n in ordered_nodes if active and n.get('tree_type') == 'hero'
                    and n.get('db2_subtree_id') and n['db2_subtree_id'] != active}
        # 多树预设只编辑当前可见树，保留未打开树的原始选点。手动切树时则去掉旧树。
        preserve_hidden = active and cls.selected_hero_subtree(ordered_nodes, reference_states, {
            n.get('db2_subtree_id') for n in ordered_nodes if n.get('tree_type') == 'hero'
        }) == active
        for key, state in reference_states.items():
            if (
                (preserve_hidden if key in inactive else state.get('purchased') is False)
                and key not in selected_lookup
                and key not in explicit_selected_keys
            ):
                selected_lookup[key] = dict(state)

        for node in ordered_nodes:
            if not cls._is_hidden_hero_selector(node):
                continue
            key = _build_node_key(node)
            if key in selected_lookup or key in explicit_selected_keys:
                continue
            state = reference_states.get(key)
            index = cls._hero_choice_index(node.get('choice_options') or [], active) if active else None
            if index is not None:
                selected_lookup[key] = (dict(state, choice_selection=index) if state else
                                        {'points': 1, 'purchased': True, 'choice_selection': index})
            elif state:
                selected_lookup[key] = dict(state)
        return cls._encode_states(writer, ordered_nodes, selected_lookup, spec_id)

    @classmethod
    def encode_for_spec(cls, spec_id, full_nodes, selected_nodes, *, granted_entry_ids=(),
                        active_hero_subtree=None, header_version=DEFAULT_HEADER_VERSION,
                        tree_hash_bytes=b'\x00' * 16):
        if spec_id not in SPEC_IDENTITY_MAP or not full_nodes or len(tree_hash_bytes) != 16:
            return ''
        ordered_nodes = TalentBuildCodeDecoder._ordered_nodes(full_nodes)
        if not ordered_nodes:
            return ''
        selected_nodes = list(selected_nodes or ())
        explicit_keys = set()
        selected_lookup = cls._build_selected_lookup(selected_nodes, ordered_nodes, explicit_keys)
        granted_entry_ids = {_to_int(entry) for entry in granted_entry_ids} - {None, 0}
        hero_subtrees = {
            _to_int(node.get('db2_subtree_id')) for node in ordered_nodes
            if node.get('tree_type') == 'hero' and _build_node_key(node) in selected_lookup
        } - {None, 0}
        if not hero_subtrees:
            hero_subtrees = {
                _to_int(node.get('db2_subtree_id')) for node in selected_nodes
                if isinstance(node, dict) and node.get('tree_type') == 'hero'
                and (_to_int(node.get('points') or node.get('rank')) or 0) > 0
            } - {None, 0}
        active = _to_int(active_hero_subtree)
        if len(hero_subtrees) > 1 or (active and hero_subtrees and active not in hero_subtrees):
            return ''
        active = active or next(iter(hero_subtrees), None)
        for node in ordered_nodes:
            key = _build_node_key(node)
            if key in explicit_keys:
                continue
            options = node.get('choice_options') or []
            if any(_to_int(entry.get('node_id')) in granted_entry_ids for entry in (node, *options)):
                selected_lookup[key] = {'points': 1, 'purchased': False}
            elif active and cls._is_hidden_hero_selector(node):
                index = cls._hero_choice_index(options, active)
                if index is not None:
                    selected_lookup[key] = {'points': 1, 'purchased': True, 'choice_selection': index}

        writer = _ImportBitWriter()
        writer.write(header_version, TalentBuildCodeDecoder.HEADER_VERSION_BITS)
        writer.write(spec_id, TalentBuildCodeDecoder.SPEC_ID_BITS)
        for value in tree_hash_bytes:
            writer.write(value, 8)
        return cls._encode_states(writer, ordered_nodes, selected_lookup, spec_id)

    @classmethod
    def selected_hero_subtree(cls, nodes, states, subtrees):
        """多树预设优先采用已购买的隐藏选择器，缺失或冲突时由调用方按点数回退。"""
        choices = set()
        for node in nodes:
            if not cls._is_hidden_hero_selector(node):
                continue
            state = states.get(_build_node_key(node)) or {}
            if state.get('is_choice_node') and state.get('choice_selection') is not None:
                choices.update(h for h in subtrees if h and cls._hero_choice_index(
                    node.get('choice_options') or [], h) == state['choice_selection'])
        return next(iter(choices)) if len(choices) == 1 else None

    @staticmethod
    def _hero_choice_index(options, subtree):
        ids = [_to_int(option.get('db2_subtree_id') or option.get('subtree_id')) for option in options]
        if subtree in ids:
            return ids.index(subtree)
        name = hero_subtree_name_by_id(subtree)
        if not name:
            return None
        matches = [i for i, (entry_id, option) in enumerate(zip(ids, options))
                   if not entry_id and (option.get('name') == name or option.get('name_zh') == hero_subtree_name_zh(name))]
        return matches[0] if len(matches) == 1 else None

    @classmethod
    def _encode_states(cls, writer, ordered_nodes, selected_lookup, spec_id):
        identity = SPEC_IDENTITY_MAP.get(spec_id)
        allowed = spec_hero_subtree_ids(*identity) if identity else frozenset()
        for node in ordered_nodes:
            key = _build_node_key(node)
            state = selected_lookup.get(key)
            # 同职业可共享一棵英雄树。最终写位时统一校验整对，覆盖显式选点、赠送与旧码继承。
            if state and cls._is_hidden_hero_selector(node):
                options = node.get('choice_options') or []
                if len(options) != 2 or {cls._hero_choice_index(options, tree) for tree in allowed} != {0, 1}:
                    selected_lookup.pop(key)
                    state = None
            if not state:
                writer.write(0, 1)
                continue

            points = max(1, int(state.get('points') or 1))
            max_points = max(1, TalentBuildCodeDecoder._effective_max_points(node))
            points = min(points, max_points)
            is_purchased = state.get('purchased') is not False
            is_partially_ranked = points < max_points
            choice_selection = state.get('choice_selection') if state.get('is_choice_node', True) else None
            is_choice_node = choice_selection is not None

            writer.write(1, 1)  # selected
            writer.write(1 if is_purchased else 0, 1)
            if not is_purchased:
                continue
            writer.write(1 if is_partially_ranked else 0, 1)
            if is_partially_ranked:
                writer.write(points, TalentBuildCodeDecoder.RANKS_PURCHASED_BITS)
            writer.write(1 if is_choice_node else 0, 1)
            if is_choice_node:
                writer.write(max(0, min(3, int(choice_selection or 0))), 2)

        build_code = writer.to_string()
        decoded = TalentBuildCodeDecoder.decode_node_states(build_code, ordered_nodes)
        if not cls._states_match(selected_lookup, decoded):
            return ''
        return build_code

    @staticmethod
    def _is_hidden_hero_selector(node):
        return (
            (node.get('tree_type') or 'spec') == 'hero_anchor'
            and node.get('is_choice_node') is True
            and not node.get('is_apex_talent')
            and not node.get('apex_entries')
        )

    @staticmethod
    def _build_selected_lookup(selected_nodes, ordered_nodes, explicit_keys=None):
        ordered_lookup = {_build_node_key(node): node for node in ordered_nodes}
        alias_lookup = {}
        entry_lookup = {}
        for key, node in ordered_lookup.items():
            for alias in _node_alias_keys(node):
                alias_lookup.setdefault(alias, key)
            for option in node.get('choice_options') or []:
                if option.get('node_id'):
                    entry_lookup[(node.get('tree_type') or 'spec', option['node_id'])] = key
                for alias in _node_alias_keys(dict(option, tree_type=node.get('tree_type') or 'spec')):
                    alias_lookup.setdefault(alias, key)
        lookup = {}
        for selected in selected_nodes or []:
            if not isinstance(selected, dict):
                continue
            points = int(selected.get('points') or selected.get('rank') or 0)
            key = _build_node_key(selected)
            if key not in ordered_lookup:
                key = entry_lookup.get((selected.get('tree_type') or 'spec', selected.get('node_id')))
            if not key or key not in ordered_lookup:
                for alias in _node_alias_keys(selected):
                    mapped_key = alias_lookup.get(alias)
                    if mapped_key:
                        key = mapped_key
                        break
            if not key or key not in ordered_lookup:
                key = _resolve_cross_tree_apex_key(selected, ordered_lookup)
            if not key or key not in ordered_lookup:
                continue
            if explicit_keys is not None:
                explicit_keys.add(key)
            if points <= 0:
                continue
            state = {'points': points}
            if selected.get('purchased') is False:
                state['purchased'] = False
            choice_selection = _resolve_choice_selection(ordered_lookup[key], selected)
            if choice_selection is not None:
                state['choice_selection'] = choice_selection
            lookup[key] = state
        return lookup

    @staticmethod
    def _states_match(expected, decoded):
        expected_keys = {key for key, state in expected.items() if int(state.get('points') or 0) > 0}
        decoded_keys = set(decoded.keys())
        if expected_keys != decoded_keys:
            return False
        for key in expected_keys:
            expected_state = expected[key]
            decoded_state = decoded.get(key) or {}
            if int(expected_state.get('points') or 0) != int(decoded_state.get('points') or 0):
                return False
            purchased = expected_state.get('purchased') is not False
            if purchased != decoded_state.get('purchased'):
                return False
            if purchased:
                expected_choice = expected_state.get('choice_selection') if expected_state.get('is_choice_node', True) else None
                if (expected_choice is not None) != decoded_state.get('is_choice_node'):
                    return False
                if expected_choice is not None and int(expected_choice) != decoded_state.get('choice_selection'):
                    return False
        return True


class _ImportBitStream:
    def __init__(self, build_code):
        self.values = [BASE64_LOOKUP.get(char, 0) for char in build_code]
        self.index = 0
        self.extracted_bits = 0
        self.remaining_value = self.values[0] if self.values else 0
        self.total_bits = len(self.values) * 6
        self.bits_read = 0

    def extract(self, bit_width):
        self.bits_read += bit_width
        if self.index >= len(self.values):
            return 0
        value = 0
        bits_needed = bit_width
        extracted_bits = 0
        while bits_needed > 0 and self.index < len(self.values):
            remaining_bits = 6 - self.extracted_bits
            bits_to_extract = min(remaining_bits, bits_needed)
            self.extracted_bits += bits_to_extract
            max_value = 1 << bits_to_extract
            remainder = self.remaining_value % max_value
            self.remaining_value >>= bits_to_extract
            value += (remainder << extracted_bits)
            extracted_bits += bits_to_extract
            bits_needed -= bits_to_extract

            if bits_to_extract >= remaining_bits:
                self.index += 1
                self.extracted_bits = 0
                self.remaining_value = self.values[self.index] if self.index < len(self.values) else 0
        return value


class _ImportBitWriter:
    def __init__(self):
        self.values = []
        self.current_value = 0
        self.written_bits = 0

    def write(self, value, bit_width):
        value = int(value or 0)
        bits_remaining = bit_width
        while bits_remaining > 0:
            remaining_slot_bits = 6 - self.written_bits
            bits_to_write = min(remaining_slot_bits, bits_remaining)
            mask = (1 << bits_to_write) - 1
            chunk = value & mask
            self.current_value |= chunk << self.written_bits
            self.written_bits += bits_to_write
            value >>= bits_to_write
            bits_remaining -= bits_to_write
            if self.written_bits == 6:
                self.values.append(self.current_value)
                self.current_value = 0
                self.written_bits = 0

    def to_string(self):
        values = list(self.values)
        if self.written_bits:
            values.append(self.current_value)
        return ''.join(BASE64_ALPHABET[value] for value in values)


def _resolve_choice_selection(base_node, selected_node):
    # ``choice_options`` may also carry the DB2 entries of a non-choice apex
    # rank pool. Apex nodes never write choice bits.
    if base_node.get('is_apex_talent') or base_node.get('apex_entries'):
        return None

    # A decoded import state is self-describing: preserve its choice-bit shape
    # even when the exact-build DB2 metadata has since changed between a single
    # entry and a choice node. New/editor-created states omit this field and
    # continue to follow the current DB2 node shape below.
    explicit_shape = selected_node.get('is_choice_node')
    if explicit_shape is None:
        explicit_shape = selected_node.get('isChoiceNode')
    explicit_selection = selected_node.get('choice_selection')
    if explicit_selection is None:
        explicit_selection = selected_node.get('choiceSelection')
    if explicit_shape is False:
        return None
    if explicit_shape is True and explicit_selection is not None:
        try:
            index = int(explicit_selection or 0)
        except (TypeError, ValueError):
            index = 0
        return max(0, min(3, index))

    if base_node.get('is_choice_node') is False:
        return None
    options = base_node.get('choice_options') or []
    if not options:
        return None
    if explicit_selection is not None:
        try:
            index = int(explicit_selection)
        except (TypeError, ValueError):
            index = 0
        return max(0, min(len(options) - 1, index))
    entry = _to_int(selected_node.get('node_id') or selected_node.get('nodeID'))
    for index, option in enumerate(options):
        if entry and entry == _to_int(option.get('node_id')):
            return index

    def spells(node):
        return {_to_int(node.get(field)) for field in ('spell_id', 'display_spell_id', 'spellID')} - {None, 0}

    selected_spells = spells(selected_node)
    matches = [i for i, option in enumerate(options) if selected_spells & spells(option)]
    return matches[0] if len(matches) == 1 else None


def _to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _node_alias_keys(node):
    if not isinstance(node, dict):
        return []
    tree_type = node.get('tree_type') or 'spec'
    keys = []
    for field in ('node_id', 'nodeID', 'talent_id', 'talentID', 'spell_id', 'spellID', 'display_spell_id', 'displaySpellID'):
        value = _to_int(node.get(field))
        if value is not None:
            keys.append(f'{tree_type}:{value}')
    return keys


def _resolve_cross_tree_apex_key(selected, ordered_lookup):
    """Resolve only an unambiguous spec/hero_anchor alias of one apex TraitNode."""
    selected_tree = selected.get('tree_type') or 'spec'
    opposite_tree = {'spec': 'hero_anchor', 'hero_anchor': 'spec'}.get(selected_tree)
    if not opposite_tree:
        return ''

    selected_ids = {}
    for identity, fields in (
        ('node', ('node_id', 'nodeID')),
        ('talent', ('talent_id', 'talentID')),
    ):
        for field in fields:
            value = _to_int(selected.get(field))
            if value is not None:
                selected_ids[identity] = value
                break
    if not selected_ids:
        return ''

    candidates = []
    for key, node in ordered_lookup.items():
        if (node.get('tree_type') or 'spec') != opposite_tree:
            continue
        if not (node.get('is_apex_talent') or node.get('apex_entries')):
            continue
        candidate_ids = {
            'node': _to_int(node.get('node_id') if node.get('node_id') is not None else node.get('nodeID')),
            'talent': _to_int(node.get('talent_id') if node.get('talent_id') is not None else node.get('talentID')),
        }
        # Every payload ID must identify the same candidate. This rejects both
        # ambiguous candidates and node/talent ID disagreement.
        if all(candidate_ids.get(identity) == value for identity, value in selected_ids.items()):
            candidates.append(key)
    return candidates[0] if len(candidates) == 1 else ''


def _build_node_key(node):
    tree_type = node.get('tree_type') or 'spec'
    node_identity = node.get('node_id') or node.get('talent_id') or node.get('spell_id') or node.get('display_spell_id')
    return f'{tree_type}:{node_identity}' if node_identity else ''

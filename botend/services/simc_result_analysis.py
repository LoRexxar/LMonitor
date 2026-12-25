"""Read-only analysis of immutable SimulationCraft HTML report artifacts.

The source report is never modified. This module only reads the exact report
bound to a SimulationRun and produces a small structured analysis document for
the workbench UI.
"""
import copy
import logging
import re

from django.core.cache import cache

from botend.services import simc_agent_oss, simc_artifacts
from botend.services.wow_item_display import load_item_display_metadata


_CLASS_NAMES_ZH = {
    "death knight": "死亡骑士", "demon hunter": "恶魔猎手", "druid": "德鲁伊",
    "evoker": "唤魔师", "hunter": "猎人", "mage": "法师", "monk": "武僧",
    "paladin": "圣骑士", "priest": "牧师", "rogue": "潜行者", "shaman": "萨满祭司",
    "warlock": "术士", "warrior": "战士",
}
_SPEC_NAMES_ZH = {
    "devourer": "噬灭",
    "blood": "鲜血", "frost": "冰霜", "unholy": "邪恶", "havoc": "浩劫",
    "vengeance": "复仇", "balance": "平衡", "feral": "野性", "guardian": "守护",
    "restoration": "恢复", "devastation": "湮灭", "preservation": "恩护",
    "augmentation": "增辉", "beast mastery": "野兽控制", "marksmanship": "射击",
    "survival": "生存", "arcane": "奥术", "fire": "火焰", "brewmaster": "酒仙",
    "mistweaver": "织雾", "windwalker": "踏风", "holy": "神圣", "protection": "防护",
    "retribution": "惩戒", "discipline": "戒律", "shadow": "暗影",
    "assassination": "奇袭", "outlaw": "狂徒", "subtlety": "敏锐",
    "elemental": "元素", "enhancement": "增强", "affliction": "痛苦",
    "demonology": "恶魔学识", "destruction": "毁灭", "arms": "武器",
    "fury": "狂怒",
}
_RACE_NAMES_ZH = {
    "haranir": "哈拉尼尔",
    "blood elf": "血精灵", "dark iron dwarf": "黑铁矮人", "draenei": "德莱尼",
    "dracthyr": "龙希尔", "dwarf": "矮人", "earthen": "土灵", "gnome": "侏儒",
    "goblin": "地精", "highmountain tauren": "至高岭牛头人", "human": "人类",
    "kul tiran": "库尔提拉斯人", "lightforged draenei": "光铸德莱尼",
    "mag'har orc": "玛格汉兽人", "mechagnome": "机械侏儒", "night elf": "暗夜精灵",
    "nightborne": "夜之子", "orc": "兽人", "pandaren": "熊猫人", "tauren": "牛头人",
    "troll": "巨魔", "undead": "亡灵", "void elf": "虚空精灵", "vulpera": "狐人",
    "worgen": "狼人", "zandalari troll": "赞达拉巨魔",
}
_FIGHT_STYLE_ZH = {
    "castingpatchwerk5": "施法木桩战（多目标）", "cleaveadd": "多目标顺劈",
    "patchwerk": "木桩战", "hecticaddcleave": "高频小怪顺劈",
    "lightmovement": "轻度移动", "heavymovement": "重度移动",
    "castingpatchwerk": "施法木桩战", "dungeonroute": "地下城路线",
}
_ACTION_LIST_ZH = {
    "sanlayn": "萨莱因", "san_gift": "萨莱因之赐", "high_prio_actions": "高优先级",
    "high_prio": "高优先级", "trinket": "饰品", "utility": "功能技能", "defensives": "减伤",
    "st": "单体", "cleave": "顺劈", "multi_target": "多目标", "trinkets": "饰品",
    "racials": "种族技能", "potions": "药水", "movement": "移动", "variables": "变量",
    "finishers": "终结技", "builders": "产资源", "cds": "爆发技能", "burst": "爆发",
    "burn": "泄能阶段", "conserve": "平稳阶段", "externals": "外部增益",
    "precombat": "战前", "default": "默认", "cooldowns": "爆发技能",
    "aoe": "群体", "single_target": "单体", "single target": "单体",
    "opener": "起手", "execute": "斩杀阶段", "items": "物品",
}
_RESOURCE_ZH = {
    "holy power": "圣能", "soul shards": "灵魂碎片", "combo points": "连击点",
    "chi": "真气", "runes": "符文", "essence": "精华", "arcane charges": "奥术充能",
    "soul fragments": "灵魂残片", "maelstrom weapon": "漩涡武器",
    "rage": "怒气", "energy": "能量", "focus": "集中值", "mana": "法力",
    "runic power": "符文能量", "fury": "恶魔之怒", "pain": "痛苦值",
    "maelstrom": "漩涡值", "insanity": "狂乱值", "astral power": "星界能量",
}
_REPORT_SECTION_KEYS = {
    "results, spec and gear": "results",
    "procs, uptimes & benefits": "procs",
    "parsed player effects": "effects",
    "cooldown waste details": "cooldown_waste",
    "resources": "resources",
    "statistics & data analysis": "statistics",
    "action priority list": "action_priority",
    "stats": "stats",
    "gear": "gear",
    "talents": "talents",
    "scale factors": "scale_factors",
    "scaling": "scale_factors",
    "profile": "profile",
}
_REPORT_SECTION_MAX_TABLES = 20
_REPORT_TABLE_MAX_ROWS = 500
_REPORT_ROW_MAX_CELLS = 24
_REPORT_CELL_MAX_CHARS = 2000
_REPORT_SECTION_MAX_TEXT_BLOCKS = 4
_REPORT_TEXT_BLOCK_MAX_CHARS = 50000
_GEAR_RATING_ROWS = {
    "crit": "crit",
    "haste": "haste",
    "mastery": "mastery",
    "versatility": "versatility",
}


def _report_token(value):
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").casefold()).strip("_")


def _project_report_sections(player_detail):
    """Project SimC sections to bounded, plain-text-only table data."""
    projected = []
    item_ids = set()

    def hidden_by_report(node, boundary):
        current = node
        while current is not None and current is not boundary:
            classes = set(current.get("class") or []) if hasattr(current, "get") else set()
            if classes.intersection({"details", "hide", "childrow"}):
                return True
            current = current.parent
        return False

    def cell_text(cell, table):
        parts = []
        for text_node in cell.find_all(string=True):
            if text_node.find_parent(["script", "style"]):
                continue
            if text_node.find_parent("table") is not table:
                continue
            text = " ".join(str(text_node).split())
            if text:
                parts.append(text)
        return " ".join(parts)[:_REPORT_CELL_MAX_CHARS]

    for section in player_detail.select("div.player-section"):
        if section.find_parent("div", class_="player-section") is not None:
            continue
        heading = section.find(["h2", "h3"])
        title = " ".join(heading.get_text(" ", strip=True).split()) if heading else ""
        key = _REPORT_SECTION_KEYS.get(title.casefold())
        if not key:
            continue

        if key == "statistics":
            candidate_tables = [
                table for table in section.find_all("table")
                if table.find_parent("table") is not None and table.find("table") is None
            ]
            if not candidate_tables:
                candidate_tables = [
                    table for table in section.find_all("table")
                    if table.find_parent("table") is None
                ]
        else:
            candidate_tables = [
                table for table in section.find_all("table")
                if table.find_parent("table") is None
            ]

        tables = []
        for table in candidate_tables:
            if len(tables) >= _REPORT_SECTION_MAX_TABLES:
                break

            rows = []
            for row in table.find_all("tr"):
                if len(rows) >= _REPORT_TABLE_MAX_ROWS:
                    break
                if row.find_parent("table") is not table or hidden_by_report(row, table):
                    continue
                cells = []
                for cell in row.find_all(["th", "td"], recursive=False)[:_REPORT_ROW_MAX_CELLS]:
                    try:
                        colspan = max(1, min(_REPORT_ROW_MAX_CELLS, int(cell.get("colspan") or 1)))
                    except (TypeError, ValueError):
                        colspan = 1
                    try:
                        rowspan = max(1, min(_REPORT_TABLE_MAX_ROWS, int(cell.get("rowspan") or 1)))
                    except (TypeError, ValueError):
                        rowspan = 1
                    projected_cell = {
                        "text": cell_text(cell, table),
                        "header": cell.name == "th",
                        "colspan": colspan,
                        "rowspan": rowspan,
                    }
                    item_link = next((
                        match for anchor in cell.find_all("a", href=True)
                        if (match := re.search(r"(?:item=|/item/)(\d+)", anchor.get("href") or ""))
                    ), None)
                    if item_link:
                        item_id = int(item_link.group(1))
                        projected_cell["item_id"] = item_id
                        item_ids.add(item_id)
                    for link in cell.find_all("a", href=True):
                        if spell := re.search(r"(?:spell=|/spell/)(\d+)", link["href"]):
                            projected_cell["spell_id"] = int(spell[1])
                            break
                    cells.append(projected_cell)
                if cells and any(cell["text"] for cell in cells):
                    rows.append(cells)
            if not rows:
                continue
            label = next((
                cell["text"] for row in rows[:2] for cell in row
                if cell["header"] and cell["text"]
            ), "")[:300]
            tables.append({"label": label, "rows": rows})

        text_blocks = []
        block_candidates = list(section.find_all("pre"))
        if key == "profile" and not block_candidates:
            block_candidates = list(section.select(".subsection.force-wrap p"))
        for block in block_candidates:
            if len(text_blocks) >= _REPORT_SECTION_MAX_TEXT_BLOCKS:
                break
            if block.find_parent("div", class_="player-section") is not section:
                continue
            separator = "\n" if key == "profile" else ""
            text = block.get_text(separator, strip=True).strip()
            if text:
                text_blocks.append(text[:_REPORT_TEXT_BLOCK_MAX_CHARS])

        if tables or text_blocks:
            projected.append({
                "key": key,
                "title": title[:300],
                "tables": tables,
                "text_blocks": text_blocks,
            })
    item_metadata = load_item_display_metadata(item_ids)
    if item_metadata:
        for section in projected:
            for table in section.get("tables") or []:
                for row in table.get("rows") or []:
                    for cell in row:
                        item_id = cell.get("item_id")
                        if item_id in item_metadata:
                            cell["item"] = item_metadata[item_id]
    return projected


def _extract_gear_ratings(sections):
    """Read the four reallocatable ratings from the Stats/Gear Amount column."""
    for section in sections or []:
        if not isinstance(section, dict) or section.get("key") != "stats":
            continue
        for table in section.get("tables") or []:
            rows = table.get("rows") if isinstance(table, dict) else None
            if not isinstance(rows, list):
                continue
            gear_column = None
            header_index = None
            for row_index, row in enumerate(rows):
                texts = [
                    str(cell.get("text") or "").strip()
                    for cell in row if isinstance(cell, dict)
                ]
                for cell_index, text in enumerate(texts):
                    if text.casefold() == "gear amount":
                        gear_column = cell_index
                        header_index = row_index
                        break
                if gear_column is not None:
                    break
            if gear_column is None:
                continue
            ratings = {}
            for row in rows[(header_index or 0) + 1:]:
                texts = [
                    str(cell.get("text") or "").strip()
                    for cell in row if isinstance(cell, dict)
                ]
                if not texts or gear_column >= len(texts):
                    continue
                stat = _GEAR_RATING_ROWS.get(texts[0].casefold())
                value = texts[gear_column]
                if not stat or not re.fullmatch(r"\+?[0-9][0-9,\s]*", value):
                    continue
                ratings[stat] = int(
                    value.lstrip("+").replace(",", "").replace(" ", "")
                )
            if set(ratings) == set(_GEAR_RATING_ROWS.values()):
                return ratings
    return {}


def extract_unbuffed_secondary_stats(report):
    """Return the four real Unbuffed secondary percentages from a parsed report."""
    sections = report.get("sections") if isinstance(report, dict) else None
    for section in sections or []:
        if not isinstance(section, dict) or section.get("key") != "stats":
            continue
        for table in section.get("tables") or []:
            rows = table.get("rows") if isinstance(table, dict) else None
            if not isinstance(rows, list):
                continue
            unbuffed_column = None
            header_index = None
            for row_index, row in enumerate(rows):
                texts = [
                    str(cell.get("text") or "").strip()
                    for cell in row if isinstance(cell, dict)
                ]
                for cell_index, text in enumerate(texts):
                    if text.casefold() == "unbuffed":
                        unbuffed_column = cell_index
                        header_index = row_index
                        break
                if unbuffed_column is not None:
                    break
            if unbuffed_column is None:
                continue
            stats = {}
            for row in rows[(header_index or 0) + 1:]:
                texts = [
                    str(cell.get("text") or "").strip()
                    for cell in row if isinstance(cell, dict)
                ]
                if not texts or unbuffed_column >= len(texts):
                    continue
                stat = _GEAR_RATING_ROWS.get(texts[0].casefold())
                percentage = re.search(r"[-+]?\d+(?:\.\d+)?%", texts[unbuffed_column])
                if stat and percentage:
                    stats[stat] = percentage.group(0)
            if stats:
                return stats
    return {}


_AUTO_IDS = {'auto_attack': 6603, 'auto_attack_mh': 6603, 'auto_attack_oh': 6603, 'auto_shot': 75}
_DETAIL_NAMES = {
    'dot': '持续伤害', 'impact': '命中', 'proc': '触发', 'crit': '暴击', 'haste': '急速',
    'mastery': '精通', 'vers': '全能', 'versatility': '全能', 'vers_penalty': '全能惩罚',
    'final': '终结', 'stacks': '层数', 'stack': '层数', 'echo': '回响', 'accumulator': '累积',
    'main_hand': '主手', 'mh': '主手', 'off_hand': '副手', 'oh': '副手',
}
_ACTION_KEYS = ('action', 'cooldown', 'ability', 'control', 'semantic', 'food', 'talent', 'spell')
_BUFF_KEYS = ('buff', 'debuff', 'dot', 'aura', 'food', 'semantic', 'talent', 'action', 'spell')


def _report_parts(name):
    source = detail = ''
    if match := re.fullmatch(r'(.+?)\s+-\s+[^:]+:\s*(.+)', name):
        source, name = match.groups()
    if match := re.fullmatch(r'(.+?)\s+\(([^()]+)\)', name):
        name, detail = match.groups()
    return name, detail.lstrip('_'), source


def _description(text):
    from botend.services.simc_apl import readable
    clean = readable.plain_text(re.sub(r'<[^>]+>', '', str(text or '').replace('|n', ' ')))
    return readable._tooltip_text(clean)[:600] if clean and clean != '当前资料尚未提供说明。' else ''


_CONTROL_TIPS = {
    'auto_attack': '普通武器自动攻击，造成物理伤害。', 'auto_attack_mh': '主手武器自动攻击，造成物理伤害。',
    'auto_attack_oh': '副手武器自动攻击，造成物理伤害。', 'auto_shot': '远程武器自动射击，造成物理伤害。',
    'waiting': '当前无可施放技能，等待资源恢复或冷却就绪。',
}
_MODIFIER = re.compile(r'_(penalty_(?:crit|haste|mastery|vers|versatility)|\d+|' + '|'.join(_DETAIL_NAMES) + r')$')


def _report_source(raw):
    tokens = set()

    def collect(value):
        for part in _report_parts(str(value or '')):
            key = _report_token(part)
            if not key:
                continue
            tokens.add(key)
            key = key.removeprefix('use_item_')
            tokens.update((key, _MODIFIER.sub('', key)))

    buffs = raw.get('buffs') or {}
    for group in (raw.get('abilities'), buffs.get('dynamic'), buffs.get('constant')):
        for row in group or ():
            collect(row.get('name'))
    for row in raw.get('sample_sequence') or ():
        collect(row.get('action'))
        collect(row.get('action_list'))
        for buff in (row.get('buffs') or '').split(','):
            collect(re.sub(r'\s*\(\d+\)$', '', buff.strip()))
    return ' '.join(sorted(tokens | {token.replace('_', '') for token in tokens}))


def _catalog_entry(name, original, items, sid=None):
    entry = {'name': name, 'name_en': original, 'spell_id': sid}
    for item in items:
        entry['icon_url'] = entry.get('icon_url') or item.get('icon')
        entry['description'] = entry.get('description') or _description(item.get('description'))
        entry['spell_id'] = entry['spell_id'] or item.get('spell_id')
    return {key: value for key, value in entry.items() if value}


class _ReportNames:
    """不同类型分开匹配，只有拼写唯一时才允许折叠分隔符。"""

    def __init__(self, report, pairs, symbols, meta):
        from botend.services.simc_apl.readable import CONTROL_LABELS
        from botend.services.simc_apl.localization_enrichment import SEMANTIC_TOKEN_LABELS
        from botend.services.simc_consumables import SIMC_CONSUMABLE_LABELS

        self.meta = meta
        self.catalog = report['spell_catalog'] = {}
        for sid, data in meta.items():
            if data:
                self.catalog['id:' + sid] = _catalog_entry(data.get('name'), data.get('name_en'), [data], sid)
        self.entries = {}
        self.folded = {}
        controls = dict(CONTROL_LABELS, waiting='等待', auto_attack='自动攻击', auto_attack_mh='主手自动攻击',
                        auto_attack_oh='副手自动攻击', auto_shot='自动射击')
        for kind, labels in [('control', controls), ('semantic', SEMANTIC_TOKEN_LABELS),
                             ('food', SIMC_CONSUMABLE_LABELS)]:
            for token, label in labels.items():
                item = {'name': label}
                if kind == 'food':
                    item['description'] = '战斗消耗品或合剂/食物增益效果。'
                self.add(kind, token, item)
                if kind == 'food':
                    self.add(kind, re.sub(r'_[23]$', '', token), item)
        legacy = {}
        for kind, token, name in pairs or ():
            if name:
                legacy.setdefault((kind, _report_token(token)), set()).add(name)
        for (kind, token), names in legacy.items():
            if len(names) == 1:
                self.add(kind, token, {'name': next(iter(names))})
        for (kind, token), data in (symbols or {}).items():
            self.add(kind, token, data)

        buffs = report.get('buffs') or {}
        for kind, rows in [('ability', report.get('abilities')), ('aura', buffs.get('dynamic')),
                           ('aura', buffs.get('constant'))]:
            for row in rows or ():
                if not isinstance(row, dict):
                    continue
                base, detail, source = _report_parts(row.get('name') or '')
                data = meta.get(str(row.get('spell_id')), {})
                if data:
                    self.add(kind, base, dict(data, spell_id=row.get('spell_id')), replace=not (detail or source))

    def add(self, kind, token, data, replace=True):
        key = _report_token(token)
        if not key or (not replace and (kind, key) in self.entries):
            return
        self.entries[kind, key] = data
        short = key.replace('_', '')
        if self.folded.setdefault(short, key) != key:
            self.folded[short] = None

    def lookup(self, text, buff=False, *, strip_suffix=True):
        token = _report_token(text)
        kinds = _BUFF_KEYS if buff else _ACTION_KEYS
        for key in (token, self.folded.get(token.replace('_', ''))):
            if not key:
                continue
            matches = [self.entries.get((kind, re.sub(r'_[23]$', '', key) if kind == 'food' else key))
                       for kind in kinds]
            matches = [item for item in matches if item]
            if matches:
                return key, matches
        if buff and strip_suffix and (match := _MODIFIER.search(token)):
            base, items = self.lookup(token[:match.start()], True, strip_suffix=False)
            primary = next((m['name'] for m in items if m.get('name') and m['name'] != base), '')
            if primary:
                suffix = match[1]
                if suffix.startswith('penalty_'):
                    detail = _DETAIL_NAMES[suffix[8:]] + '惩罚'
                else:
                    detail = '#' + suffix if suffix.isdigit() else _DETAIL_NAMES[suffix]
                return token, [{'name': f'{primary}（{detail}）'}, *items]
        return token, []

    def label(self, text, buff=False):
        key, matches = self.lookup(text, buff)
        return next((m['name'] for m in matches if m.get('name') and m['name'] != key), text)

    def translate(self, row, field='name', buff=False):
        if not isinstance(row, dict) or not row.get(field):
            return
        original = row[field]
        base, detail, source = _report_parts(original)
        item = field == 'action' and _report_token(base).startswith('use_item_')
        if item:
            base, buff = _report_token(base)[9:], True
        key, matches = self.lookup(base, buff)
        direct = self.meta.get(str(row.get('spell_id')), {})
        name = direct.get('name') or self.label(base, buff)
        if key in _AUTO_IDS:
            name = self.entries['control', key]['name']
        if detail:
            suffix = _DETAIL_NAMES.get(_report_token(detail))
            if not suffix:
                suffix = '#' + detail if detail.isdigit() else self.label(detail, True)
            name += f'（{suffix}）'
        if source:
            name += f'（{self.label(source)}）'
        if item:
            name = '使用物品 · ' + name
        if name != original:
            row[field + '_en'] = original
            row[field] = name

        options = [direct, *matches]
        if field == 'action' and not item:
            options.extend(self.lookup(base, True)[1])
        icons = options
        if field == 'action' and not item:
            icons = [self.entries.get((kind, key), {}) for kind in ('action', 'ability', 'aura')] + options
        icon = next((m['icon'] for m in icons if m.get('icon')), '')
        if not icon and key in _AUTO_IDS:
            icon = self.meta.get(str(_AUTO_IDS[key]), {}).get('icon')
        if icon and 'questionmark' not in icon.lower():
            row['icon_url'] = icon
        entry = _catalog_entry(name, original, options, row.get('spell_id'))
        if icon:
            entry['icon_url'] = icon
        if key in _CONTROL_TIPS:
            entry.setdefault('description', _CONTROL_TIPS[key])
        if item:
            entry.setdefault('description', '使用已装备的饰品或主动道具效果。')
        if row.get('details') and not entry.get('description'):
            entry['description'] = '模拟记录的增益效果。' if buff else '模拟记录的技能伤害与触发数据。'
        if entry.get('description'):
            row['description'] = entry['description']
        if entry.get('spell_id'):
            row.setdefault('spell_id', entry['spell_id'])
        self.catalog.setdefault(('buff:' if buff and not item else 'action:') + _report_token(original), entry)

    def active_buff(self, value):
        name = value.strip()
        stack = re.search(r'\s*\((\d+)\)$', name)
        base = name[:stack.start()] if stack else name
        token = 'buff:' + _report_token(base)
        if token not in self.catalog:
            key, items = self.lookup(base, True)
            self.catalog[token] = _catalog_entry(self.label(base, True), base, items)
        label = self.catalog[token]['name']
        item = {'name': label, 'key': token}
        if stack:
            item['stacks'] = stack[1]
        return label + (stack.group() if stack else ''), item


def localize_report_summary(report, bilingual_pairs=(), spell_names=None, *, typed_symbols=None, spell_meta=None):
    """保留英文原文，优先使用报告法术编号，再按动作或增益槽位解析。"""
    from botend.services.simc_apl.narrative import list_title

    if not isinstance(report, dict):
        return report
    localized = copy.deepcopy(report)
    meta = {str(key): dict(value) for key, value in (spell_meta or {}).items()}
    for sid, name in (spell_names or {}).items():
        if name:
            meta.setdefault(str(sid), {})['name'] = name
    names = _ReportNames(localized, bilingual_pairs, typed_symbols, meta)

    def translate_key(container, key, mapping):
        value = container.get(key)
        if not isinstance(value, str) or not value:
            return
        translated = mapping.get(value.casefold())
        if translated and translated != value:
            container[f"{key}_en"] = value
            container[key] = translated

    character = localized.get("character")
    if isinstance(character, dict):
        translate_key(character, "class", _CLASS_NAMES_ZH)
        translate_key(character, "spec", _SPEC_NAMES_ZH)
        translate_key(character, "race", _RACE_NAMES_ZH)
    simulation = localized.get("simulation")
    if isinstance(simulation, dict):
        translate_key(simulation, "fight_style", _FIGHT_STYLE_ZH)

    for key in ("abilities", "top_abilities"):
        for row in localized.get(key) or []:
            names.translate(row)
    buffs = localized.get("buffs") or {}
    for key in ("dynamic", "constant"):
        for row in buffs.get(key) or []:
            names.translate(row, buff=True)

    for row in localized.get("sample_sequence") or []:
        if not isinstance(row, dict):
            continue
        action = row.get("action") or ''
        if variable := re.fullmatch(r'VAR\s+\[(\w+)\]\s+(.+)', action):
            op, var = variable.groups()
            label = {'set': '设置变量', 'setif': '条件变量', 'add': '累加变量', 'default': '默认变量'}
            row['description'] = '模拟器内部条件变量计算，不消耗公共冷却。'
            row.update(action_en=action, action=f'{label.get(op, op)} · {var}')
        else:
            names.translate(row, 'action')
        action_list = row.get("action_list")
        if isinstance(action_list, str):
            translated_list = _ACTION_LIST_ZH.get(action_list.casefold()) or list_title(action_list)
            if action_list.endswith('_execute'):
                translated_list = list_title(action_list[:-8]) + ' · 斩杀'
            if translated_list and translated_list != action_list:
                row["action_list_en"] = action_list
                row["action_list"] = translated_list
        buffs_text = row.get("buffs")
        if isinstance(buffs_text, str) and buffs_text:
            active = [names.active_buff(part) for part in buffs_text.split(',') if part.strip()]
            row['buff_items'] = [item for _, item in active]
            translated_buffs = ', '.join(text for text, _ in active)
            if translated_buffs != buffs_text:
                row["buffs_en"] = buffs_text
                row["buffs"] = translated_buffs
        resources = row.get("resources")
        if isinstance(resources, str) and resources:
            translated_resources = resources
            for english, chinese in _RESOURCE_ZH.items():
                translated_resources = re.sub(
                    rf"(?<![A-Za-z]){re.escape(english)}(?![A-Za-z])",
                    chinese, translated_resources, flags=re.IGNORECASE,
                )
            if translated_resources != resources:
                row["resources_en"] = resources
                row["resources"] = translated_resources
    return localized


def parse_simc_html_report(html_content):
    """Return a bounded structured analysis document from a SimC HTML report."""
    document = {
        "dps": None,
        "character": {},
        "simulation": {},
        "talents": {},
        "abilities": [],
        "top_abilities": [],
        "sample_sequence": [],
        "buffs": {"dynamic": [], "constant": []},
        "sections": [],
        "gear_ratings": {},
    }
    if not isinstance(html_content, str) or not html_content:
        return document

    dps_match = re.search(r":\s*([\d,]+)\s*dps", html_content, re.IGNORECASE)
    if dps_match:
        try:
            document["dps"] = int(dps_match.group(1).replace(",", ""))
        except ValueError:
            pass

    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html_content, "html.parser")
        return _parse_simc_report_soup(soup, document)
    except Exception:
        # Preserve the public parser's partial-document fallback.
        return document


def _parse_simc_report_soup(soup, document=None):
    """Parse an existing private DOM with the authoritative report metric logic."""
    if document is None:
        document = parse_simc_html_report("")
    try:
        from bs4 import BeautifulSoup

        masthead = soup.find(id="masthead")
        if masthead:
            heading = masthead.get_text(" ", strip=True)
            for key, pattern in (("simc_version", r"SimulationCraft\s+(\S+)"),
                                 ("game_build", r"World of Warcraft (\d+\.\d+\.\d+\.\d+)")):
                match = re.search(pattern, heading)
                if match:
                    document[key] = match.group(1)
        player = soup.find(class_="player")
        if player:
            heading = player.find("h2")
            if heading:
                heading_text = heading.get_text(" ", strip=True)
                name_match = re.match(r"\s*([^:]+):", heading_text)
                if name_match:
                    document["character"]["name"] = name_match.group(1).strip()[:200]
                if document["dps"] is None:
                    heading_dps = re.search(r":\s*([\d,]+)\s*dps", heading_text, re.IGNORECASE)
                    if heading_dps:
                        document["dps"] = int(heading_dps.group(1).replace(",", ""))

            # Current SimC reports keep heavy player details as escaped HTML in
            # .toggle-content, then expand it with JavaScript in the browser.
            # Parse that fragment separately without touching the source file.
            player_detail = player
            toggle_content = player.find("div", class_="toggle-content", recursive=False)
            if toggle_content:
                deferred = toggle_content.find("script", attrs={"type": "text/x-deferred-html"})
                if deferred:
                    fragment_text = deferred.string or deferred.decode_contents()
                else:
                    fragment_text = toggle_content.get_text("", strip=False)
                if "<" in fragment_text and ">" in fragment_text:
                    player_detail = BeautifulSoup(fragment_text, "html.parser")

            character_fields = {
                "Race:": "race", "Class:": "class", "Spec:": "spec", "Level:": "level",
            }
            for item in player_detail.select(".params li"):
                text = item.get_text(" ", strip=True)
                for prefix, key in character_fields.items():
                    if prefix in text:
                        document["character"][key] = text.split(":", 1)[1].strip()[:200]
                        break

            for row in player_detail.select("table.spec tr"):
                cells = row.find_all(["th", "td"], recursive=False)
                if len(cells) < 2:
                    continue
                label = cells[0].get_text(" ", strip=True)
                value = cells[1].get_text(" ", strip=True)
                if label == "Talent" and value:
                    document["talents"]["string"] = value[:2000]
                elif label == "Set Bonus" and value:
                    document["talents"]["set_bonuses"] = [
                        part.strip()[:500] for part in value.splitlines() if part.strip()
                    ][:20]
            set_bonuses = [
                item.get_text(" ", strip=True)[:500]
                for item in player_detail.select("tr.left.nowrap td li")
                if item.get_text(strip=True)
            ]
            if set_bonuses:
                document["talents"]["set_bonuses"] = set_bonuses[:20]

            abilities_table = next((
                table for table in player_detail.select("table.sc.sort")
                if table.find("th") and table.find("th").get_text(" ", strip=True) == "Damage Stats"
            ), None)
            if abilities_table is None:
                abilities_table = next((
                    table for table in soup.select("table.sc.sort")
                    if table.find("th") and table.find("th").get_text(" ", strip=True) == "Damage Stats"
                ), None)
            abilities = []
            if abilities_table:
                header_row = next((
                    row for row in abilities_table.select("thead tr")
                    if any(cell.get_text(" ", strip=True) == "DPS" for cell in row.find_all("th", recursive=False))
                ), None) or abilities_table.find("tr")
                headers = [cell.get_text(" ", strip=True) for cell in header_row.find_all("th", recursive=False)] if header_row else []
                header_index = {name: index for index, name in enumerate(headers)}

                def cell_text(cells, label):
                    index = header_index.get(label)
                    return cells[index].get_text(" ", strip=True)[:300] if index is not None and index < len(cells) else ""

                detail_keys = {
                    "Type": "type", "Executes": "executes", "Direct Results": "direct_results",
                    "Ticks": "ticks", "Tick Results": "tick_results", "Refreshes": "refreshes",
                    "Execute Time per Execution": "execute_time_per_execution",
                    "Tick Time per Tick": "tick_time_per_tick", "Actual Amount": "actual_amount",
                    "Raw Amount": "raw_amount", "Mitigated": "mitigated",
                    "Amount per Total Time": "amount_per_total_time",
                    "Amount per Total Execute Time": "amount_per_total_execute_time",
                }
                for row in abilities_table.select("tr.toprow:not(.childrow)"):
                    cells = row.find_all("td", recursive=False)
                    if len(cells) < 3:
                        continue
                    name = cells[0].get_text(" ", strip=True)[:300]
                    link = cells[0].find("a", href=True)
                    spell_match = re.search(r"(?:spell=|/spell/)(\d+)", link.get("href", "")) if link else None
                    dps_text = cell_text(cells, "DPS")
                    percent_text = cell_text(cells, "DPS%")
                    dps_value = (re.search(r"\(([\d,]+)\)", dps_text) or re.search(r"([\d,]+)", dps_text))
                    percent_value = (re.search(r"\(([\d.]+%)\)", percent_text) or re.search(r"([\d.]+%)", percent_text))
                    percent_number = None
                    if percent_value:
                        try:
                            percent_number = float(percent_value.group(1).rstrip("%"))
                        except ValueError:
                            pass

                    details = {}
                    detail_row = row.find_next_sibling("tr", class_="details")
                    detail_table = detail_row.find("table", class_="details") if detail_row else None
                    if detail_table:
                        detail_headers = [cell.get_text(" ", strip=True) for cell in detail_table.find("tr").find_all(["th", "td"], recursive=False)]
                        detail_value_row = detail_table.find("tr").find_next_sibling("tr")
                        detail_values = detail_value_row.find_all(["th", "td"], recursive=False) if detail_value_row else []
                        for index, label in enumerate(detail_headers):
                            key = detail_keys.get(label)
                            if key and index < len(detail_values):
                                details[key] = detail_values[index].get_text(" ", strip=True)[:300]
                    if name:
                        abilities.append({
                            "name": name,
                            "spell_id": spell_match.group(1) if spell_match else "",
                            "dps": dps_value.group(1).replace(",", "") if dps_value else "",
                            "dps_percent": percent_value.group(1) if percent_value else "",
                            "execute": cell_text(cells, "Execute"),
                            "interval": cell_text(cells, "Interval"),
                            "total_time": cell_text(cells, "Total Time"),
                            "dpe": cell_text(cells, "DPE"),
                            "dpet": cell_text(cells, "DPET"),
                            "type": cell_text(cells, "Type"),
                            "count": cell_text(cells, "Count"),
                            "hit": cell_text(cells, "Hit"),
                            "crit": cell_text(cells, "Crit"),
                            "average": cell_text(cells, "Avg"),
                            "crit_percent": cell_text(cells, "Crit%"),
                            "avoid_percent": cell_text(cells, "Avoid%"),
                            "uptime_percent": cell_text(cells, "Up%"),
                            "details": details,
                            "_percent": percent_number,
                        })
            abilities.sort(key=lambda row: row["_percent"] if row["_percent"] is not None else -1, reverse=True)
            document["abilities"] = [
                {key: value for key, value in row.items() if key != "_percent"}
                for row in abilities
            ]
            document["top_abilities"] = [
                {key: row[key] for key in ("name", "dps", "dps_percent", "spell_id") if row.get(key) or key != "spell_id"}
                for row in abilities[:12]
            ]

            def parse_label_details(container):
                values = {}
                if not container:
                    return values
                key_map = {
                    "max_stacks": "max_stacks", "base duration": "base_duration",
                    "base cooldown": "base_cooldown", "default_chance": "default_chance",
                    "refresh behavior": "refresh_behavior", "stack behavior": "stack_behavior",
                    "stat": "stat", "amount": "amount", "trigger_pct": "trigger_pct",
                    "interval_min/max": "interval_min_max", "trigger_min/max": "trigger_min_max",
                    "duration_min/max": "duration_min_max", "uptime_min/max": "uptime_min_max",
                }
                for item in container.select("ul.label li"):
                    label = item.find("span")
                    if not label:
                        continue
                    raw_label = label.get_text(" ", strip=True).rstrip(":")
                    key = key_map.get(raw_label)
                    if key:
                        full_text = item.get_text(" ", strip=True)
                        values[key] = full_text[len(label.get_text(" ", strip=True)):].strip()[:500]
                return values

            dynamic_table = next((
                table for table in player_detail.select("table.sc")
                if any(th.get_text(" ", strip=True) == "Dynamic Buffs" for th in table.find_all("th"))
            ), None)
            if dynamic_table:
                dynamic_headers = next((
                    [cell.get_text(" ", strip=True) for cell in row.find_all("th", recursive=False)]
                    for row in dynamic_table.select("thead tr")
                    if any(cell.get_text(" ", strip=True) == "Dynamic Buffs" for cell in row.find_all("th", recursive=False))
                ), [])
                if dynamic_headers != ["Dynamic Buffs", "Start", "Refresh", "Total", "Start", "Trigger", "Duration", "Uptime", "Benefit", "Overflow", "Expiry"]:
                    dynamic_headers = []
                dynamic_buffs = []
                for body in dynamic_table.find_all("tbody", recursive=False):
                    if not dynamic_headers:
                        break
                    row = body.find("tr", class_="right", recursive=False)
                    if not row:
                        continue
                    cells = row.find_all("td", recursive=False)
                    if len(cells) < 11:
                        continue
                    link = cells[0].find("a", href=True)
                    spell_match = re.search(r"(?:spell=|/spell/)(\d+)", link.get("href", "")) if link else None
                    detail_row = row.find_next_sibling("tr", class_="details")
                    stack_uptimes = []
                    if detail_row:
                        heading = next((h for h in detail_row.find_all("h4") if h.get_text(" ", strip=True) == "Stack Uptimes"), None)
                        stack_list = heading.find_next_sibling("ul") if heading else None
                        if stack_list:
                            for item in stack_list.find_all("li", recursive=False):
                                label = item.find("span")
                                if label:
                                    stack_uptimes.append({
                                        "stack": label.get_text(" ", strip=True).rstrip(":"),
                                        "uptime": item.get_text(" ", strip=True)[len(label.get_text(" ", strip=True)):].strip()[:100],
                                    })
                    dynamic_buffs.append({
                        "name": cells[0].get_text(" ", strip=True)[:300],
                        "spell_id": spell_match.group(1) if spell_match else "",
                        "trigger_count_start": cells[1].get_text(" ", strip=True)[:100],
                        "trigger_count_refresh": cells[2].get_text(" ", strip=True)[:100],
                        "trigger_count_total": cells[3].get_text(" ", strip=True)[:100],
                        "interval_start": cells[4].get_text(" ", strip=True)[:100],
                        "interval_trigger": cells[5].get_text(" ", strip=True)[:100],
                        "duration": cells[6].get_text(" ", strip=True)[:100],
                        "uptime": cells[7].get_text(" ", strip=True)[:100],
                        "benefit": cells[8].get_text(" ", strip=True)[:100],
                        "overflow": cells[9].get_text(" ", strip=True)[:100],
                        "expiry": cells[10].get_text(" ", strip=True)[:100],
                        "details": parse_label_details(detail_row),
                        "stack_uptimes": stack_uptimes[:100],
                    })
                document["buffs"]["dynamic"] = dynamic_buffs

            constant_table = next((
                table for table in player_detail.select("table.sc")
                if table.find("th") and table.find("th").get_text(" ", strip=True) == "Constant Buffs"
            ), None)
            if constant_table:
                constant_buffs = []
                for body in constant_table.find_all("tbody", recursive=False):
                    row = body.find("tr", recursive=False)
                    if not row or "details" in (row.get("class") or []):
                        continue
                    cell = row.find("td", recursive=False)
                    if not cell:
                        continue
                    link = cell.find("a", href=True)
                    spell_match = re.search(r"(?:spell=|/spell/)(\d+)", link.get("href", "")) if link else None
                    detail_row = row.find_next_sibling("tr", class_="details")
                    constant_buffs.append({
                        "name": cell.get_text(" ", strip=True)[:300],
                        "spell_id": spell_match.group(1) if spell_match else "",
                        "details": parse_label_details(detail_row),
                    })
                document["buffs"]["constant"] = constant_buffs

            sequence_heading = next((
                heading for heading in player_detail.find_all(["h3", "h4"])
                if heading.get_text(" ", strip=True) == "Sample Sequence Table"
            ), None)
            sequence_table = sequence_heading.find_next("table", class_="sc") if sequence_heading else None
            if sequence_table:
                sequence = []
                for row in sequence_table.select("tr"):
                    cells = row.find_all("td", recursive=False)
                    if len(cells) < 6:
                        continue
                    action_cell = cells[2]
                    action_node = action_cell.find("b")
                    action = action_node.get_text(" ", strip=True) if action_node else ""
                    action_text = action_cell.get_text(" ", strip=True)
                    list_match = re.search(r"\[([^\]]+)\]\s*$", action_text)
                    if not action:
                        action = re.sub(r"\s*\[[^\]]+\]\s*$", "", action_text).strip()
                    sequence.append({
                        "time": cells[0].get_text(" ", strip=True)[:50],
                        "marker": cells[1].get_text(" ", strip=True)[:20],
                        "action": action[:300],
                        "action_list": list_match.group(1)[:100] if list_match else "",
                        "target": cells[3].get_text(" ", strip=True)[:300],
                        "resources": cells[4].get_text(" ", strip=True)[:300],
                        "buffs": cells[5].get_text(" ", strip=True)[:2000],
                    })
                document["sample_sequence"] = sequence[:2000]

            document["sections"] = _project_report_sections(player_detail)
            document["gear_ratings"] = _extract_gear_ratings(document["sections"])

        masthead = soup.find(id="masthead")
        if masthead:
            simulation_fields = {
                "Timestamp:": "timestamp", "Iterations:": "iterations",
                "Fight Length:": "fight_length", "Fight Style:": "fight_style",
            }
            for item in masthead.select(".params li"):
                text = item.get_text(" ", strip=True)
                for prefix, key in simulation_fields.items():
                    if prefix in text:
                        document["simulation"][key] = text.split(":", 1)[1].strip()[:200]
                        break
    except Exception:
        # A partial analysis document is preferable to hiding the immutable report.
        pass
    return document


def analyze_run_artifact(task, artifact):
    """Analyze one exact Run-bound HTML artifact without modifying its bytes."""
    if (
        not artifact
        or artifact.task_id != task.id
        or artifact.artifact_type != "html_report"
        or not artifact.run_id
        or artifact.run.task_id != task.id
        or artifact.run.status != 'completed'
    ):
        return None
    artifact_path = str(artifact.file_path or '').replace('\\', '/')
    if artifact_path.startswith('simc_agent_results/'):
        try:
            expected_key = simc_agent_oss.object_key_for_run(artifact.run)
            if artifact_path != expected_key:
                return None
            html_content, verified_sha256 = simc_agent_oss.download_report_html(
                artifact_path,
                expected_size=artifact.file_size,
                expected_sha256=artifact.content_hash,
                expected_lease_fence=artifact.run.lease_token_hash,
            )
        except simc_agent_oss.ReportStorageError:
            return None
        if not artifact.content_hash:
            artifact.content_hash = verified_sha256
            artifact.save(update_fields=['content_hash'])
        return parse_simc_html_report(html_content)
    filename = artifact_path.rsplit('/', 1)[-1]
    validated = simc_artifacts._validated_result(task, filename, run=artifact.run)
    if not validated:
        return None
    report_path, _ = validated
    try:
        html_content = report_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return parse_simc_html_report(html_content)


REPORT_ANALYSIS_CACHE_VERSION = 4


def _report_spec(profile, character):
    actor = _report_token(getattr(profile, 'class_name', '') or character.get('class'))
    spec = _report_token(getattr(profile, 'spec', '') or character.get('spec'))
    from botend.services.simc_player_config import canonical_simc_profile_key
    return canonical_simc_profile_key(spec, actor) if spec else ''


def _report_catalog(raw, spec, use_ptr):
    from botend.models import WowSpellSnapshot
    from botend.services.combat_replay_activity import spell_icons
    from botend.services.simc_apl import readable
    from botend.services.simc_player_config import canonical_simc_profile_identity
    from botend.services.wow_spell_display import SpellDisplayReader
    from botend.wow.talents.versioning import TalentVersionResolver

    branch = 'ptr' if use_ptr else 'retail'
    build = str(raw.get('game_build') or '').strip()
    actor, specialization = canonical_simc_profile_identity(spec)
    try:
        version = TalentVersionResolver.resolve(version_key=branch)
    except ValueError:
        version = None
    symbols = {}
    if actor and specialization:
        try:
            symbols = readable.display_symbols(actor, specialization, version, branch=branch, game_build=build,
                                               source=_report_source(raw))
        except (LookupError, ValueError, RuntimeError) as exc:
            logging.getLogger(__name__).warning('模拟报告词典不可用 %s %s', spec, type(exc).__name__)

    buffs = raw.get('buffs') or {}
    rows = [row for group in (raw.get('abilities'), buffs.get('dynamic'), buffs.get('constant'))
            for row in group or ()]
    ids = {int(row['spell_id']) for row in rows if str(row.get('spell_id')).isdigit()} - {0}
    ids.update(cell['spell_id'] for section in raw.get('sections') or ()
               for table in section.get('tables') or () for row in table['rows']
               for cell in row if cell.get('spell_id'))
    ids.update(_AUTO_IDS.values())
    meta = {sid: {} for sid in ids}
    icons = {}
    pending = ids
    for revision in ([build, ''] if use_ptr and build else ['']):
        reader = SpellDisplayReader(branch, game_build=revision)
        reader.preload(pending)
        for sid in pending:
            data = reader.get(sid, class_name=actor, spec_name=specialization)
            if data.get('name_zh'):
                meta[sid].setdefault('name', data['name_zh'])
            text = _description(data.get('description_zh')) or _description(data.get('aura_description_zh'))
            if text:
                meta[sid].setdefault('description', text)
            if url := readable._ptr_icon(data.get('icon')):
                icons.setdefault(sid, url)
        pending = {sid for sid in ids if not meta[sid].get('name') or not meta[sid].get('description')}

        if use_ptr and reader.name_source:
            from botend.constants.wow import resolve_spec_identity
            from botend.services.simc_ptr_spell_tooltips import open_ptr_spell_tooltips, tooltip_is_chinese
            try:
                spec_id = resolve_spec_identity(class_name=actor, spec_name=specialization)[0]
            except ValueError:
                spec_id = None
            try:
                missing = {sid for sid in pending if not meta[sid].get('description')}
                with open_ptr_spell_tooltips(reader.name_source) as index:
                    tips = index.display_texts(missing, spec_id) if index and missing else {}
                for sid, texts in tips.items():
                    for text in texts:
                        if tooltip_is_chinese(text) and (clean := _description(text)):
                            meta[sid].setdefault('description', clean)
                            break
            except (ValueError, OSError) as exc:
                logging.getLogger(__name__).warning('模拟报告提示库不可用 %s', type(exc).__name__)

    for symbol in symbols.values():
        sid = int(symbol.get('spell_id') or 0)
        if sid in ids:
            for field in ('name', 'description'):
                if symbol.get(field):
                    meta[sid].setdefault(field, symbol[field])
            if symbol.get('icon'):
                icons.setdefault(sid, symbol['icon'])
    if use_ptr:
        icons.update(readable._ptr_icons(ids - icons.keys(), version))
    branches = ('wowxptr', 'wowt', 'wow') if use_ptr else ('wow',)
    missing = {sid for sid in ids if sid not in icons or not meta[sid].get('name') or not meta[sid].get('description')}
    snapshots = list(WowSpellSnapshot.objects.filter(
        spell_id__in=missing, branch__in=branches,
    ).order_by('-updated_at', '-pk').values_list('branch', 'spell_id', 'name_zh', 'icon', 'display_data__default__icon',
        'display_data__default__description_zh', 'display_data__default__aura_description_zh',
        'description', 'aura_description'))
    for source in branches:
        for origin, sid, name, icon, compiled, *texts in snapshots:
            if origin != source:
                continue
            if name:
                meta[sid].setdefault('name', name)
            if not meta[sid].get('description'):
                for text in texts:
                    if (clean := _description(text)) and re.search(r'[\u3400-\u9fff]', clean):
                        meta[sid]['description'] = clean
                        break
            if sid not in icons and (url := readable._ptr_icon(icon) or readable._ptr_icon(compiled)):
                icons[sid] = url
    if unresolved := ids - icons.keys():
        icons.update({sid: url for sid, url in spell_icons(unresolved).items()
                      if url and 'questionmark' not in url.lower()})
    for sid in ids & readable._LOCAL_ICONS.keys() - icons.keys():
        icons[sid] = readable._local_icon(sid)
    for sid, url in icons.items():
        meta[sid]['icon'] = url

    # 无编号的食物和药剂只接受本分支唯一同名记录，不按行查库。
    names = {_report_parts(row['name'])[0] for row in rows if row.get('name') and not row.get('spell_id')}
    candidates = {}
    for name, zh, icon in WowSpellSnapshot.objects.filter(
            branch=branches[0], name__in=names).values_list('name', 'name_zh', 'icon'):
        if name in names:
            candidates.setdefault(name, set()).add((zh, icon))
    for name, values in candidates.items():
        if len(values) == 1:
            zh, icon = values.pop()
            symbols.setdefault(('spell', _report_token(name)), {'name': zh, 'icon': readable._ptr_icon(icon)})
    return symbols, meta


def build_localized_run_report(task, artifact, *, spec_key='', use_ptr=False):
    """仅缓存绑定到本次执行的中文投影，访问权限由入口每次重新校验。"""

    if not artifact or artifact.task_id != task.pk:
        return None
    profile = getattr(task, 'profile', None) if not spec_key else None
    spec = _report_token(spec_key) or _report_spec(profile, {})

    def cache_key():
        fingerprint = artifact.content_hash or artifact.file_size or 0
        return f'simc-report:{REPORT_ANALYSIS_CACHE_VERSION}:{artifact.pk}:{fingerprint}:{int(bool(use_ptr))}'

    spec = spec or cache.get(cache_key() + ':spec', '')
    if spec:
        cached = cache.get(cache_key() + ':' + spec)
        if cached:
            return cached
    raw = analyze_run_artifact(task, artifact)
    if not raw or not (any(value for key, value in raw.items() if key != 'buffs')
                       or any((raw.get('buffs') or {}).values())):
        return None
    if not spec:
        spec = _report_spec(profile, raw.get('character') or {}) or 'unknown'
        cache.set(cache_key() + ':spec', spec, 21600)
    symbols, meta = _report_catalog(raw, spec, use_ptr)
    report = localize_report_summary(raw, typed_symbols=symbols, spell_meta=meta)
    types = {'Direct': '直接伤害', 'Periodic': '持续伤害', 'Direct+Periodic': '直伤 + 持续', 'Action': '动作'}
    abilities = report.get('abilities') or []
    for row in abilities:
        row['type_zh'] = types.get(row.get('type'), row.get('type', ''))
    if abilities:
        report['top_abilities'] = [{key: row[key] for key in (
            'name', 'name_en', 'spell_id', 'icon_url', 'description', 'dps', 'dps_percent') if key in row}
            for row in abilities[:12]]
    cache.set(cache_key() + ':' + spec, report, 21600)
    return report


def reference_report_context(result, raw_url, data_url):
    """只投影展示字段，优先使用本次模拟冻结的天赋与参数。"""
    from botend.services.simc_reference_rankings import ranking_spec_metadata, _scenario_conditions
    from botend.templatetags.wow_tags import wow_icon_oss_url
    from botend.constants.hero_talents import normalize_hero_subtree_names_zh

    info = ranking_spec_metadata(result.config.spec_key)
    params = (result.snapshot or {}).get('simulation_params') or getattr(result.scenario, 'simulation_params', {})
    conditions = _scenario_conditions(dict(raid_buffs=[], fight_style='', use_class_raid_buff=False,
                                           vary_combat_length=0) | params)
    frozen = getattr(result.task.talent_version, 'payload', {}) or {}
    code = frozen.get('talent') or frozen.get('build_code') or getattr(result.talent, 'talent', '')
    meta = dict(spec=info['spec'], icon=wow_icon_oss_url(info['icon']),
                hero=' / '.join(normalize_hero_subtree_names_zh(getattr(result.talent, 'hero_talent_names', None) or [])),
                scenario=getattr(result.scenario, 'name', ''), conditions=conditions,
                targets=params.get('desired_targets'), duration=params.get('max_time'),
                iterations=params.get('iterations'), dps=result.dps,
                profile=getattr(result.profile, 'name', ''), talent=getattr(result.talent, 'name', ''),
                apl=getattr(result.apl, 'name', ''))
    return dict(meta=meta, use_ptr=result.config.use_ptr, talent_code=code,
                raw_report_url=raw_url, data_url=data_url)


def reference_report_data(result, artifact, context):
    from django.http import JsonResponse

    report = build_localized_run_report(result.task, artifact, spec_key=result.config.spec_key,
                                        use_ptr=result.config.use_ptr)
    if not report:
        return JsonResponse({'success': False, 'error': '模拟报告暂时无法解析，可先查看原生 SimC HTML 报告。'}, status=503)
    return JsonResponse(dict(success=True, data=dict(
        report_summary=report, talent_build_code=context['talent_code'], use_ptr=context['use_ptr'],
        raw_report_url=context['raw_report_url'], meta=context['meta'])))

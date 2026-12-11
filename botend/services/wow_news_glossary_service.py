"""文章翻译使用的高置信度 WoW 术语保护。"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from html import unescape
import re
from typing import Dict, Iterable, Sequence, Set, Tuple

from django.db import DatabaseError

from botend.constants.hero_talents import HERO_SUBTREE_NAME_ZH
from botend.constants.wow import CLASS_CN, CLASS_SPEC_MAP, SPEC_CN
from botend.services.ptr_news_spell_names import current_ptr_news_build
from botend.wow.branches import spell_branch_aliases
from utils.log import logger


_TOKEN_TEMPLATE = "⟦WOWTERM_{:03d}⟧"
_TOKEN_PATTERN = re.compile(r"⟦WOWTERM_\d{3,}⟧")
_WORD_BOUNDARY = r"(?<![A-Za-z0-9]){}(?![A-Za-z0-9])"
_NAME_CONNECTORS = {"a", "an", "and", "for", "from", "in", "of", "on", "the", "to", "with"}
TRUSTED_NEWS_TERM_EVIDENCE_PREFIX = "新闻译名官方证据："
_COMMON_ENGLISH_NON_SKILL_WORDS = frozenset("""
    feedback blizzard patch update guide play mail gear track one two three four five
    season tier raid boss pvp arena dungeon delve quest event reward vendor mount title
    forum thread post testing schedule notes design changes overview preview live forever
    classic midnight eclipse warcraft azeroth balance
""".split())
_FOREVER_NAME = re.compile(r"\b(?:World of Warcraft:\s*Forever|WoW(?:\s*:\s*|\s+)Forever)\b", re.I)
_PTR_MENTION = re.compile(r"\bPTR\b|\bPublic Test Realm\b", re.I)
_FROST_MAGE_CONTEXT = re.compile(r"\b(?:Frost\s+Mage|Mage\s*(?:[/:\s]\s*)Frost)\b", re.I)
_SKILL_BEFORE = re.compile(
    r"\b(?:cast(?:s|ing)?|channel(?:s|ing)?|us(?:e|es|ing)|during|damage (?:dealt )?by|"
    r"reset (?:the )?cooldown of|(?:stacks?|charges?) of)\s+$", re.I,
)
_SKILL_AFTER = re.compile(
    r"^(?:['’]s?\s+|\s+|\s*\()(?:(?:initial|impact|periodic|over time)\s+)?"
    r"(?:ranks?|movement speed|cone of damage|damage|cooldown|duration|healing|"
    r"cast(?:s|ing)?|targets?|(?:(?:now|will)\s+(?:always\s+)?)?triggers?|has a \d+% chance)\b", re.I,
)
_SKILL_HIT = re.compile(r"^\s+hits?\s+(?:(?:one|multiple|all|nearby|additional|\d+)\s+)*targets?\b", re.I)
_SKILL_SUMMON = re.compile(r"^\s+summoned by\s+(?:the |your )?\d[- ]set bonus\b", re.I)
_SCOPED_SKILL_STATE = re.compile(r"^\s+(?:(?:is|was)\s+(?:not\s+)?active|secondary effect)\b", re.I)
_ARTICLE_CHANNEL_PREFIXES = {
    branch: re.compile(r"^\s*[\[【]\s*(?:" + names + r")\s*[\]】]", re.I)
    for branch, names in {
        'forever': r'无限',
        'classic': r'怀旧服|Classic|MoP Classic|Cataclysm|TBC|Hardcore|Season of Discovery',
        'ptr': r'PTR|测试服|Beta',
        'retail': r'Live|正式服',
    }.items()
}


def resolve_article_game_version(article) -> str:
    """从文章标题、论坛板块和链接识别新闻所属版本。"""
    source = getattr(article, 'source', '')
    titles = (getattr(article, 'title', '') or '', getattr(article, 'title_cn', '') or '')
    url = (getattr(article, 'url', '') or '').casefold()
    channel = ''
    topic = getattr(article, 'blizzard_topic', None) if source == 'blizzard_tracker' and getattr(article, 'blizzard_topic_id', None) else None
    if topic:
        from botend.services.blizzard_forum import article_channel

        channel = article_channel(article)['game_version']
        if not channel and getattr(topic.category, 'game_version', '') == 'classic':
            channel = 'classic'

    def has_prefix(branch):
        return any(_ARTICLE_CHANNEL_PREFIXES[branch].match(title) for title in titles)

    if channel == 'forever' or has_prefix('forever') or any(map(_FOREVER_NAME.search, titles)) or '/forever/' in url:
        return 'forever'
    if channel == 'classic' or has_prefix('classic') or any(
        path in url for path in ('/classic/', '/cata/', '/mop-classic/', '/tbc/')
    ):
        return 'classic'
    if channel == 'test' or has_prefix('ptr') or any(map(_PTR_MENTION.search, titles)) or any(
        path in url for path in ('/ptr/', '/ptr-2/')
    ):
        return 'ptr'
    if channel == 'retail' or has_prefix('retail') or source in ('wowhead', 'icy_veins', 'blizzard_cn', 'exwind'):
        return 'retail'
    return ''


def article_tooltip_branch(article) -> str:
    branch = resolve_article_game_version(article)
    return branch if branch in ('ptr', 'retail') else ''


def _active_talent_version(branch):
    from botend.models import WowTalentVersion

    return WowTalentVersion.objects.filter(branch=branch, is_active=True).order_by(
        '-is_default_player_tree', '-id',
    ).first()


def active_spell_name_rows(branch, *, require_state=False, ptr_build=None):
    """Select one scoped Chinese version, preserving the existing PTR alias priority."""
    from botend.models import WowSpellSnapshot, WowSpellSnapshotState

    if branch in ('ptr', 'wowt'):
        upstream = 'wowxptr' if branch == 'ptr' else 'wowt'
        ptr_build = current_ptr_news_build(upstream) if ptr_build is None else ptr_build
        if require_state and not ptr_build:
            return None
    branches = (spell_branch_aliases(branch) if branch == 'ptr'
                else ({'beta': 'wow_beta', 'wowt': 'wowt'}.get(branch, 'wow'),))
    for upstream in branches:
        if branch == 'ptr' and (require_state or ptr_build) and upstream != 'wowxptr':
            continue
        query = WowSpellSnapshot.objects.filter(branch=upstream, locale='zhCN').exclude(name='').exclude(name_zh='')
        state = WowSpellSnapshotState.objects.filter(branch=upstream, locale='zhCN').only('snapshot_build').first()
        if state:
            if not state.snapshot_build or (ptr_build and state.snapshot_build != ptr_build):
                continue
            query = query.filter(snapshot_build=state.snapshot_build)
        elif branch != 'ptr' or require_state or ptr_build:
            continue
        if branch != 'ptr' or query.exists():
            return query
    return None


def _skill_context(before, after, *, scoped=False):
    return bool(_SKILL_BEFORE.search(before) or _SKILL_AFTER.match(after) or _SKILL_SUMMON.match(after)
                or (scoped and (_SKILL_HIT.match(after) or _SCOPED_SKILL_STATE.match(after))))

# 数据库不可用时仍可保护少量稳定地下城名；正式数据优先来自激活的 MDT 版本。
_FALLBACK_DUNGEON_TERMS = (
    ("Murder Row", "密谋小径"),
    ("Den of Nalorakk", "纳洛拉克的洞穴"),
    ("The Blinding Vale", "夺目谷"),
    ("Voidscar Arena", "虚空之痕竞技场"),
    ("Altar of Fangs", "毒牙祭坛"),
    ("Ruby Life Pools", "红玉新生法池"),
    ("Temple of Sethraliss", "塞塔里斯神庙"),
    ("King's Rest", "诸王之眠"),
    ("Algethar Academy", "艾杰斯亚学院"),
    ("Magisters Terrace", "魔导师平台"),
    ("Maisara Caverns", "迈萨拉洞窟"),
    ("Nexus Point Xenas", "节点希纳斯"),
    ("Pit of Saron", "萨隆矿坑"),
    ("Seat of the Triumvirate", "执政团之座"),
    ("Skyreach", "通天峰"),
    ("Windrunner Spire", "风行者之塔"),
)


def _split_pascal_name(value: str) -> str:
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(value or "")).strip()


_SPEC_CONTEXT_TERMS = {name.casefold() for name in SPEC_CN if " " not in _split_pascal_name(name)}
_HERO_TERM_KEYS = {name.casefold() for name in HERO_SUBTREE_NAME_ZH}
_HERO_NAME_CONTINUATION = re.compile(
    r"^(?:['’]s)?\s+(?:(?i:of\s+(?:the\s+)?))?"
    r"(?!(?i:hero|talents?|tree|build|(?:class|tier)\s+set)\b)[A-Z][a-z]+\b",
)
_CLASS_NAMES = "|".join(re.escape(_split_pascal_name(name)) for name in CLASS_SPEC_MAP)
_SPEC_NAMES = "|".join(re.escape(_split_pascal_name(name)) for name in SPEC_CN)
_SPEC_CLASS_BEFORE = re.compile(r"\b(?:" + _CLASS_NAMES + r")\s+$", re.I)
_SPEC_CLASS_AFTER = re.compile(r"^\s+(?:" + _CLASS_NAMES + r")\b", re.I)
_SPEC_LIST_BEFORE = re.compile(r"\b(?:" + _SPEC_NAMES + r")(?:\s*[,/]\s*|\s+(?:and|or)\s+)$", re.I)
_SPEC_LIST_AFTER = re.compile(r"^(?:\s*[,/]\s*|\s+(?:and|or)\s+)(?:" + _SPEC_NAMES + r")\b", re.I)


def _specialization_context(english, before, after):
    if not english[:1].isupper() or re.match(r"\s+(?:damage|resistance|school)\b", after, re.I):
        return False
    if re.search(r"(?:\bBattle\.net|\bclass|\bgame)\s+$", before, re.I):
        return False
    return bool(
        (not before.strip() and after.strip() in ("", ":", "："))
        or _SPEC_CLASS_BEFORE.search(before) or _SPEC_CLASS_AFTER.match(after)
        or _SPEC_LIST_BEFORE.search(before) or _SPEC_LIST_AFTER.match(after)
        or (re.search(r"\bfor\s+$", before, re.I) and re.match(r"\s*[,，:：]", after))
    )


def _contains_english_term(text: str, term: str) -> bool:
    if not text or not term:
        return False
    if re.search(_WORD_BOUNDARY.format(re.escape(term)), text, flags=re.IGNORECASE):
        return True
    # 新闻原文经常混用直/弯撇号，甚至把 ``Magisters`` 写成
    # ``Magister's``。上下文筛选只忽略这类标点差异，不改变数据库事实名。
    normalize = lambda value: re.sub(r"[^A-Za-z0-9]+", " ", str(value or "").replace("'", "").replace("’", "")).strip()
    normalized_text = normalize(text)
    normalized_term = normalize(term)
    if normalized_term and re.search(
        _WORD_BOUNDARY.format(re.escape(normalized_term)),
        normalized_text,
        flags=re.IGNORECASE,
    ):
        return True
    return bool(_source_term_aliases(term, text))


def _source_term_aliases(term: str, source_text: str) -> Set[str]:
    """Return only grammatical/punctuation aliases that actually occur in this source."""
    term = str(term or "").strip()
    if not term:
        return set()
    candidates = {term}
    if term.startswith("The "):
        candidates.add(term[4:])
    for value in list(candidates):
        if "'" in value:
            candidates.add(value.replace("'", "’"))
        if "’" in value:
            candidates.add(value.replace("’", "'"))
        first, separator, rest = value.partition(" ")
        if separator and first.endswith("s"):
            candidates.add(first + "' " + rest)
            candidates.add(first + "’ " + rest)
            candidates.add(first[:-1] + "'s " + rest)
            candidates.add(first[:-1] + "’s " + rest)
    for value in list(candidates):
        if value[-1:].isalpha() and not value.casefold().endswith("s"):
            candidates.add(value + "s")
    return {
        value
        for value in candidates
        if re.search(_WORD_BOUNDARY.format(re.escape(value)), source_text or "", flags=re.IGNORECASE)
    }


def _pairs_with_source_aliases(
    pairs: Iterable[Tuple[str, str]], source_text: str,
) -> list[Tuple[str, str]]:
    expanded = []
    for english, chinese in pairs:
        aliases = _source_term_aliases(english, source_text)
        expanded.extend((alias, chinese) for alias in aliases or {english})
    return expanded


def _extract_name_candidates(text: str) -> Set[str]:
    """提取全文的唯一英文专名候选；查询分批不能截断文章后部。"""
    candidates: Set[str] = set()
    for line in re.split(r"[\r\n.!?;:]+", text or ""):
        words = re.findall(r"[A-Za-z][A-Za-z'’-]*", line)
        for start, first in enumerate(words):
            if not first[:1].isupper():
                continue
            phrase = []
            for index in range(start, min(len(words), start + 6)):
                word = words[index]
                if index > start and not (word[:1].isupper() or word.lower() in _NAME_CONNECTORS):
                    if word in {'weapon', 'totem', 'stance', 'form'}:
                        candidates.add(" ".join([*phrase, word.capitalize()]))
                    break
                phrase.append(word)
                if word[:1].isupper():
                    name = " ".join(phrase)
                    candidates.add(name)
                    candidates.add(re.sub(r"['’]s?$", "", name, flags=re.I))
                    if len(phrase) > 1 and name.endswith("s"):
                        candidates.add(name[:-1])
    candidates |= {name.replace("’", "'") for name in candidates if "’" in name}
    candidates |= {name.replace("'", "’") for name in candidates if "'" in name}
    return candidates


def _name_candidate_queries(query, candidates):
    """Yield bounded name queries, exhausting all candidates without a count cap."""
    from django.db import connections

    candidates = sorted(set(candidates))
    if not candidates:
        return
    connection = connections[query.db]
    # Reserve parameters for branch/build/context filters and annotations too.
    _, params = query.query.get_compiler(using=query.db).as_sql()
    batch_size = 1000
    if connection.features.max_query_params:
        batch_size = min(batch_size, connection.features.max_query_params - len(params))
    if connection.ops.max_in_list_size():
        batch_size = min(batch_size, connection.ops.max_in_list_size())
    if batch_size < 1:
        raise ValueError('Name query context exceeds the database parameter limit')
    for offset in range(0, len(candidates), batch_size):
        yield query.filter(name__in=candidates[offset:offset + batch_size])


def has_wowterm_placeholder(text: str) -> bool:
    """Check a decoded copy; never alter stored source or translation text."""
    text = text or ''
    while True:
        if 'WOWTERM_' in text.upper():
            return True
        decoded = unescape(text)
        if decoded == text:
            return False
        text = decoded


@dataclass(frozen=True)
class ProtectedText:
    text: str
    replacements: Dict[str, str]


    def is_intact(self, translated: str) -> bool:
        """检查模型是否完整保留了本次签发的所有占位符。"""
        translated = translated or ""
        return (not has_wowterm_placeholder(_TOKEN_PATTERN.sub('', translated))
                and Counter(_TOKEN_PATTERN.findall(translated)) == Counter(_TOKEN_PATTERN.findall(self.text)))


class WowNewsGlossary:
    """保守合并稳定常量、当前快照和文章上下文中的中英术语。"""

    def __init__(
        self,
        terms: Sequence[Tuple[str, str]] = (),
        *,
        trusted_terms: Iterable[str] = (),
        blocked_terms: Iterable[str] = (),
        controlled_terms: Iterable[str] = (),
        spec_terms: Iterable[str] = (),
        suppress_fallback: bool = False,
    ):
        self._suppress_fallback = suppress_fallback
        self._blocked_terms = {term.casefold() for term in blocked_terms}
        self._controlled_terms = {term.casefold() for term in controlled_terms}
        self._spec_terms = {term.casefold() for term in spec_terms}
        trusted_keys = {str(term or "").strip().casefold() for term in trusted_terms if str(term or "").strip()}
        candidates: Dict[str, set[str]] = {}
        english_names: Dict[str, str] = {}
        for english, chinese in terms:
            english = (english or "").strip()
            chinese = (chinese or "").strip()
            english_key = english.casefold()
            if english_key not in self._blocked_terms and self._is_candidate(
                    english, chinese, allow_single_word=english_key in trusted_keys or english_key in self._controlled_terms):
                candidates.setdefault(english_key, set()).add(chinese)
                english_names.setdefault(english_key, english)

        self._terms = {
            english_names[english_key]: next(iter(chinese_names))
            for english_key, chinese_names in candidates.items()
            if len(chinese_names) == 1
        }
        self._terms_by_key = {english.casefold(): chinese for english, chinese in self._terms.items()}
        self._trusted_terms = {
            english for english in self._terms if english.casefold() in trusted_keys
        }
        names = sorted(self._terms, key=lambda value: (-len(value), value))
        self._pattern = re.compile(
            "|".join(_WORD_BOUNDARY.format(re.escape(name)) for name in names),
            flags=re.IGNORECASE,
        ) if names else None

    @classmethod
    def empty(cls) -> "WowNewsGlossary":
        return cls()

    @classmethod
    def from_pairs(cls, pairs: Iterable[Tuple[str, str]]) -> "WowNewsGlossary":
        return cls(list(pairs))

    @classmethod
    def from_trusted_pairs(cls, pairs: Iterable[Tuple[str, str]]) -> "WowNewsGlossary":
        pairs = list(pairs)
        return cls(pairs, trusted_terms=[english for english, _chinese in pairs])

    @classmethod
    def from_builtin_terms(cls) -> "WowNewsGlossary":
        pairs = []
        for english, chinese in CLASS_CN.items():
            pairs.extend(((english, chinese), (_split_pascal_name(english), chinese)))
        for english, chinese in SPEC_CN.items():
            pairs.extend(((english, chinese), (_split_pascal_name(english), chinese)))
        pairs.extend(
            (f"{_split_pascal_name(spec)} {_split_pascal_name(class_name)}", SPEC_CN[spec] + CLASS_CN[class_name])
            for class_name, specs in CLASS_SPEC_MAP.items() for spec in specs
        )
        pairs.extend((
            ("World of Warcraft: Forever", "《魔兽世界》：“无限”"),
            ("WoW: Forever", "《魔兽世界》：“无限”"),
            ("WoW Forever", "《魔兽世界》：“无限”"),
            # Spell 135716、234505 的双语名称及 443589 的双语说明。
            ("August Celestials", "至尊天神"),
        ))
        pairs.extend(HERO_SUBTREE_NAME_ZH.items())
        pairs.extend(_FALLBACK_DUNGEON_TERMS)
        return cls(pairs, trusted_terms=[name for name, _ in pairs], spec_terms=_SPEC_CONTEXT_TERMS)

    @classmethod
    def from_active_talent_metadata(cls, *, branch: str = 'retail') -> "WowNewsGlossary":
        """读取文章对应的激活天赋版本。"""
        if branch in ('forever', 'classic'):
            return cls.empty()
        try:
            from botend.models import WowTalentNodeMetadata

            version = _active_talent_version(branch or 'retail')
            if not version and branch == 'ptr':
                version = _active_talent_version('retail')
            if not version:
                return cls.empty()
            pairs = WowTalentNodeMetadata.all_objects.filter(
                talent_version=version, name_kind="talent",
            ).exclude(tree_type="hero_anchor").exclude(name="").exclude(name_zh="").values_list("name", "name_zh")
            return cls.from_pairs(pairs)
        except DatabaseError as exc:
            logger.warning("[WowNewsGlossary] cannot load active talent metadata: %s", str(exc)[:300])
            return cls.empty()

    @classmethod
    def from_active_mythic_dungeon_metadata(cls, source_text: str = "") -> "WowNewsGlossary":
        """加载激活 MDT 版本，并只展开文章已命中地下城的局部实体。"""
        try:
            from botend.models import (
                MythicDungeon,
                MythicDungeonAbility,
                MythicDungeonDataVersion,
                MythicDungeonEnemy,
                MythicDungeonFloor,
                MythicDungeonSpell,
            )

            version = MythicDungeonDataVersion.objects.filter(is_active=True).order_by("-imported_at", "-id").first()
            if not version:
                return cls.from_trusted_pairs(_FALLBACK_DUNGEON_TERMS)

            dungeon_rows = list(
                MythicDungeon.objects.filter(data_version=version, is_active=True)
                .exclude(name="").exclude(name_zh="")
                .values("id", "name", "name_zh")
            )
            pairs = list(_FALLBACK_DUNGEON_TERMS)
            pairs.extend((row["name"], row["name_zh"]) for row in dungeon_rows)
            matched_ids = {
                row["id"]
                for row in dungeon_rows
                if not source_text or _contains_english_term(source_text, row["name"])
            }
            contextual_pairs = []
            if matched_ids:
                contextual_pairs.extend(
                    MythicDungeonFloor.objects.filter(dungeon_id__in=matched_ids, is_active=True)
                    .exclude(name="").exclude(name_zh="")
                    .values_list("name", "name_zh")
                )
                contextual_pairs.extend(
                    MythicDungeonEnemy.objects.filter(dungeon_id__in=matched_ids, is_active=True)
                    .exclude(name="").exclude(name_zh="")
                    .values_list("name", "name_zh")
                )
                contextual_pairs.extend(
                    MythicDungeonAbility.objects.filter(enemy__dungeon_id__in=matched_ids, is_active=True)
                    .exclude(name="").exclude(name_zh="")
                    .values_list("name", "name_zh")
                )
                contextual_pairs.extend(
                    MythicDungeonSpell.objects.filter(
                        data_version=version,
                        is_active=True,
                        ability_links__enemy__dungeon_id__in=matched_ids,
                    )
                    .exclude(name="").exclude(name_zh="")
                    .values_list("name", "name_zh")
                    .distinct()
                )
            pairs.extend(contextual_pairs)
            pairs = _pairs_with_source_aliases(pairs, source_text)
            trusted = [english for english, _chinese in pairs]
            return cls(pairs, trusted_terms=trusted)
        except Exception as exc:  # MDT 数据不可用时保留硬编码地下城兜底。
            logger.warning("[WowNewsGlossary] cannot load active mythic dungeon metadata: %s", str(exc)[:300])
            return cls.from_trusted_pairs(_FALLBACK_DUNGEON_TERMS)

    @classmethod
    def from_current_spell_metadata(cls, source_text: str, *, branch: str = '') -> "WowNewsGlossary":
        """按文章文本查询所属版本的法术，单词技能还需出现于技能语境。"""
        if branch in ('forever', 'classic'):
            return cls.empty()
        candidates = _extract_name_candidates(source_text)
        if not candidates:
            return cls.empty()
        if not branch:
            if _PTR_MENTION.search(source_text):
                branch = 'ptr'
            else:
                branch = 'beta' if re.search(r"\bbeta\b", source_text, re.I) else 'retail'
        try:
            query = active_spell_name_rows(branch)
            if query is None:
                return cls.empty()
            pairs = [pair for batch in _name_candidate_queries(query.values_list('name', 'name_zh'), candidates)
                     for pair in batch]
            has_combat_context = any(
                _contains_english_term(source_text, _split_pascal_name(name))
                or _contains_english_term(source_text, name) for name in (*CLASS_CN, *SPEC_CN)
            )
            # Blizzard 可指公司。仅在明确的冰法语境中允许其作为技能候选。
            scoped_blizzard = _FROST_MAGE_CONTEXT.search(source_text)
            controlled = [
                name for name, _ in pairs if has_combat_context and len(name.split()) == 1
                and (name.casefold() not in _COMMON_ENGLISH_NON_SKILL_WORDS
                     or (name.casefold() == 'blizzard' and scoped_blizzard))
            ]
            return cls(_pairs_with_source_aliases(pairs, source_text), controlled_terms=controlled)
        except DatabaseError as exc:
            logger.warning("[WowNewsGlossary] cannot load current spell metadata: %s", str(exc)[:300])
        return cls.empty()

    @classmethod
    def from_current_item_metadata(cls, source_text: str) -> "WowNewsGlossary":
        """按文章已有文本批量查询当前物品快照；单词物品名保持交给模型翻译。"""
        candidates = _extract_name_candidates(source_text)
        if not candidates:
            return cls.empty()
        try:
            from botend.models import WowItemSnapshot

            query = (
                WowItemSnapshot.objects.all()
                .exclude(name="").exclude(name_zh="")
                .values_list("name", "name_zh")
            )
            pairs = [pair for batch in _name_candidate_queries(query, candidates) for pair in batch]
            return cls.from_pairs(pairs)
        except Exception as exc:  # 物品快照缺失不应阻断文章翻译。
            logger.warning("[WowNewsGlossary] cannot load current item metadata: %s", str(exc)[:300])
            return cls.empty()

    @classmethod
    def from_shared_localization(cls, source_text, *, branch: str = ''):
        """读取所属版本共享名称，正式服官方专名可跨分支复用。"""
        from botend.models import WowTalentNodeMetadata
        from botend.services.wow_localization import effective_names

        branch = branch or ('ptr' if _PTR_MENTION.search(source_text) else 'retail')
        reference = _active_talent_version('retail')
        if branch in ('forever', 'classic'):
            if not reference:
                return cls.empty()
            official = WowTalentNodeMetadata.all_objects.filter(
                talent_version=reference, name_kind='phrase', is_current=True,
                localization_evidence__startswith=TRUSTED_NEWS_TERM_EVIDENCE_PREFIX,
            ).values_list('name', 'name_zh')
            pairs = ((english, chinese) for english, chinese in official
                     if _contains_english_term(source_text, english))
            return cls.from_trusted_pairs(_pairs_with_source_aliases(pairs, source_text))
        version = reference if branch == 'retail' else _active_talent_version(branch)
        if not version and not (branch == 'ptr' and reference):
            return cls.empty()

        sources: list[tuple[str, str | None]] = []
        if version:
            sources.append((version.key, None))
        if branch == 'ptr' and reference and (not version or reference.pk != version.pk):
            # phrase 是跨分支的官方专名；复用正式服中央记录，不能为 PTR 复制一份。
            sources.append((reference.key, 'phrase'))

        trusted_phrase_pairs = []
        other_pairs = []
        seen = set()
        for version_key, required_kind in sources:
            for row in effective_names(version_key, source_text=source_text):
                kind, english, chinese = row['kind'], row['name_en'], row['name_zh']
                if kind == 'macro' or (required_kind and kind != required_kind):
                    continue
                if not _contains_english_term(source_text, english):
                    continue
                if kind == 'phrase' and str(row.get('evidence') or '').startswith(TRUSTED_NEWS_TERM_EVIDENCE_PREFIX):
                    # 保留所有官方候选，让词表按译名唯一性判断是否保护。
                    trusted_phrase_pairs.append((english, chinese))
                    continue
                key = (kind, str(english).casefold())
                if key in seen:
                    continue
                seen.add(key)
                other_pairs.append((english, chinese))

        return cls.prioritized(
            cls.from_trusted_pairs(_pairs_with_source_aliases(trusted_phrase_pairs, source_text)),
            cls.from_pairs(_pairs_with_source_aliases(other_pairs, source_text)),
        )

    @classmethod
    def from_news_journal(cls, source_text: str) -> "WowNewsGlossary":
        """Read official names in the article's verified Journal scope only."""
        try:
            from botend.services.news_journal_glossary import read_news_journal_terms
            terms = read_news_journal_terms(source_text)
            return cls(terms.pairs, trusted_terms=terms.trusted,
                       blocked_terms=terms.blocked, controlled_terms=terms.controlled,
                       suppress_fallback=terms.suppress_fallback)
        except Exception as exc:
            logger.warning('[WowNewsGlossary] cannot read news Journal terms: %s', str(exc)[:300])
            return cls.empty()

    @classmethod
    def merged(cls, *glossaries: "WowNewsGlossary") -> "WowNewsGlossary":
        """合并独立来源，并只保留中文候选唯一的英文名称。"""
        pairs = [
            (english, chinese)
            for glossary in glossaries
            for english, chinese in glossary._terms.items()
        ]
        trusted = [
            english
            for glossary in glossaries
            for english in glossary._trusted_terms
        ]
        return cls(pairs, trusted_terms=trusted,
                   blocked_terms=set().union(*(g._blocked_terms for g in glossaries)),
                   controlled_terms=set().union(*(g._controlled_terms for g in glossaries)),
                   spec_terms=set().union(*(g._spec_terms for g in glossaries)))

    @classmethod
    def prioritized(cls, *glossaries: "WowNewsGlossary") -> "WowNewsGlossary":
        """按来源优先级合并；较低优先级不得覆盖已确认的稳定术语。"""
        # A verified scope with incomplete authority must not fall back to any
        # older name source: spell IDs and capitalization cannot prove safety.
        allowed = []
        for glossary in glossaries:
            allowed.append(glossary)
            if glossary._suppress_fallback:
                break
        glossaries = tuple(allowed)
        pairs = []
        trusted = []
        controlled = set()
        specs = set()
        blocked = set().union(*(g._blocked_terms for g in glossaries))
        seen = set()
        for glossary in glossaries:
            for english, chinese in glossary._terms.items():
                key = english.casefold()
                if key in seen or key in blocked:
                    continue
                seen.add(key)
                pairs.append((english, chinese))
                if english in glossary._trusted_terms:
                    trusted.append(english)
                if key in glossary._controlled_terms:
                    controlled.add(key)
                if key in glossary._spec_terms:
                    specs.add(key)
        return cls(pairs, trusted_terms=trusted, blocked_terms=blocked, controlled_terms=controlled, spec_terms=specs,
                   suppress_fallback=any(g._suppress_fallback for g in glossaries))

    @staticmethod
    def _is_candidate(english: str, chinese: str, *, allow_single_word: bool = False) -> bool:
        if not english or not chinese or english == chinese:
            return False
        # 单词术语容易与普通英文混淆，只允许经过稳定常量或文章上下文确认的来源。
        if len(english.split()) < 2 and not allow_single_word:
            return False
        return bool(re.search(r"[A-Za-z]", english))

    @property
    def term_count(self) -> int:
        return len(self._terms)

    @property
    def allows_current_spell_links(self):
        return not self._suppress_fallback

    def allows_local_name(self, name: str, *, scoped=False) -> bool:
        key = name.casefold()
        return key not in self._blocked_terms and (scoped or key not in self._controlled_terms)

    def protect(self, text: str, *, local_matches=(), exact_matches=(), guarded_matches=()) -> ProtectedText:
        text = text or ""
        if self._suppress_fallback:
            local_matches = ()
            exact_matches = ()
        if not text or not (self._pattern or local_matches or exact_matches or guarded_matches):
            return ProtectedText(text=text, replacements={})

        replacements: Dict[str, str] = {}
        term_tokens: Dict[str, str] = {}

        def replace(match: re.Match, localized=None) -> str:
            english = match.group(0)
            if localized == '':  # ambiguous only at this source occurrence
                return english
            english_key = english.casefold()
            if (localized is None and english_key in _HERO_TERM_KEYS
                    and _HERO_NAME_CONTINUATION.match(text[match.end():])):
                # 同名的英雄专精短语不能遮住一个更长的技能专名。
                return english
            if english_key in self._controlled_terms or english_key in self._spec_terms:
                before, after = text[:match.start()], text[match.end():]
                if localized is None and english_key in self._controlled_terms and (
                    (len(english.split()) == 1 and not english[:1].isupper()) or not _skill_context(before, after)
                ):
                    return english
                if localized is None and english_key in self._spec_terms and not _specialization_context(english, before, after):
                    return english
            chinese = localized or self._terms_by_key[english_key]
            identity = (english_key, chinese)
            token = term_tokens.get(identity)
            if token is None:
                token = _TOKEN_TEMPLATE.format(len(term_tokens) + 1)
                term_tokens[identity] = token
                replacements[token] = chinese
            return token

        if not local_matches and not exact_matches and not guarded_matches:
            return ProtectedText(text=self._pattern.sub(replace, text), replacements=replacements)

        # A scoped reading wins only its exact occurrence. Keep the normal
        # leftmost/longest match (e.g. a longer shared name containing it).
        matches = list(exact_matches)
        matches.extend((m, zh) for m, zh in local_matches if self.allows_local_name(m.group(), scoped=True))
        if self._pattern:
            matches.extend((m, None) for m in self._pattern.finditer(text))
        if guarded_matches:
            matches = [pair for pair in matches if not any(
                pair[0].start() < guard.end() and guard.start() < pair[0].end() for guard, _ in guarded_matches
            )]
            matches.extend(guarded_matches)
        parts, pos = [], 0
        for match, localized in sorted(matches, key=lambda pair: (pair[0].start(), -pair[0].end())):
            if match.start() >= pos:
                parts.extend((text[pos:match.start()], replace(match, localized)))
                pos = match.end()
        return ProtectedText(''.join(parts) + text[pos:], replacements)

    @staticmethod
    def restore(text: str, replacements: Dict[str, str]) -> str:
        restored = text or ""
        for token, chinese in replacements.items():
            restored = restored.replace(token, chinese)
        return restored

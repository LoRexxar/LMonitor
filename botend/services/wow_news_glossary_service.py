"""文章翻译使用的高置信度 WoW 术语保护。"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from html import unescape
import re
from typing import Dict, Iterable, Sequence, Set, Tuple

from botend.constants.hero_talents import HERO_SUBTREE_NAME_ZH
from botend.constants.wow import CLASS_CN, SPEC_CN
from utils.log import logger


_TOKEN_TEMPLATE = "⟦WOWTERM_{:03d}⟧"
_TOKEN_PATTERN = re.compile(r"⟦WOWTERM_\d{3,}⟧")
_WORD_BOUNDARY = r"(?<![A-Za-z0-9]){}(?![A-Za-z0-9])"
_NAME_CONNECTORS = {"a", "an", "and", "for", "from", "in", "of", "on", "the", "to", "with"}
TRUSTED_NEWS_TERM_EVIDENCE_PREFIX = "新闻译名官方证据："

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
        words = re.findall(r"[A-Za-z][A-Za-z'’.-]*", line)
        for start, first in enumerate(words):
            if not first[:1].isupper():
                continue
            phrase = []
            for index in range(start, min(len(words), start + 6)):
                word = words[index]
                if index > start and not (word[:1].isupper() or word.lower() in _NAME_CONNECTORS):
                    break
                phrase.append(word)
                if word[:1].isupper():
                    candidates.add(" ".join(phrase))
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
        suppress_fallback: bool = False,
    ):
        self._suppress_fallback = suppress_fallback
        self._blocked_terms = {term.casefold() for term in blocked_terms}
        self._controlled_terms = {term.casefold() for term in controlled_terms}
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
        pairs.extend(HERO_SUBTREE_NAME_ZH.items())
        pairs.extend(_FALLBACK_DUNGEON_TERMS)
        return cls.from_trusted_pairs(pairs)

    @classmethod
    def from_active_talent_metadata(cls) -> "WowNewsGlossary":
        """只加载激活的正式服天赋版本，避免跨构建混用。"""
        try:
            from botend.models import WowTalentNodeMetadata, WowTalentVersion

            version = (
                WowTalentVersion.objects.filter(
                    is_active=True,
                    is_default_player_tree=True,
                    branch="retail",
                )
                .order_by("-id")
                .first()
            )
            if not version:
                return cls.empty()
            pairs = WowTalentNodeMetadata.all_objects.filter(
                talent_version=version, name_kind="talent",
            ).exclude(
                tree_type="hero_anchor",
            ).exclude(
                name="",
            ).exclude(
                name_zh="",
            ).values_list("name", "name_zh")
            return cls.from_pairs(pairs)
        except Exception as exc:  # 元数据不可用时仍允许模型继续翻译。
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
    def from_current_spell_metadata(cls, source_text: str) -> "WowNewsGlossary":
        """按文章已有文本批量查询当前构建法术名称，不扫描网页或外部接口。"""
        candidates = _extract_name_candidates(source_text)
        if not candidates:
            return cls.empty()
        lowered = source_text.lower()
        branch = "wow"
        if re.search(r"\bptr\b|public test realm", lowered, flags=re.IGNORECASE):
            branch = "wowt"
        elif re.search(r"\bbeta\b", lowered, flags=re.IGNORECASE):
            branch = "wow_beta"

        try:
            from botend.models import WowSpellSnapshot, WowSpellSnapshotState

            state = (
                WowSpellSnapshotState.objects.filter(branch=branch, locale="zhCN")
                .only("snapshot_build")
                .first()
            )
            snapshot_build = (getattr(state, "snapshot_build", "") or "").strip()
            if not snapshot_build:
                return cls.empty()
            query = (
                WowSpellSnapshot.objects.filter(
                    branch=branch,
                    locale="zhCN",
                    snapshot_build=snapshot_build,
                )
                .exclude(name="").exclude(name_zh="")
                .values_list("name", "name_zh")
            )
            pairs = [pair for batch in _name_candidate_queries(query, candidates) for pair in batch]
            combat_context_terms = (
                list(CLASS_CN)
                + [_split_pascal_name(name) for name in CLASS_CN]
                + list(SPEC_CN)
                + [_split_pascal_name(name) for name in SPEC_CN]
            )
            has_combat_context = any(
                _contains_english_term(source_text, term)
                for term in combat_context_terms
            )
            trusted = [english for english, _chinese in pairs if has_combat_context and len(english.split()) == 1]
            return cls(pairs, trusted_terms=trusted)
        except Exception as exc:  # 快照不可用时继续使用常量和天赋术语。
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
    def from_shared_localization(cls, source_text):
        """读取当前分支共享名称，并为 PTR 复用正式服全局专名。"""
        from botend.models import WowTalentVersion
        from botend.services.wow_localization import effective_names
        branch = 'ptr' if re.search(r'\bptr\b|public test realm', source_text, re.I) else 'retail'
        version = WowTalentVersion.objects.filter(branch=branch, is_active=True).order_by('-is_default_player_tree', '-id').first()
        reference = WowTalentVersion.objects.filter(
            branch='retail', is_active=True,
        ).order_by('-is_default_player_tree', '-id').first()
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
                   controlled_terms=set().union(*(g._controlled_terms for g in glossaries)))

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
        return cls(pairs, trusted_terms=trusted, blocked_terms=blocked, controlled_terms=controlled,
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

    def allows_local_name(self, name: str) -> bool:
        key = name.casefold()
        return key not in self._blocked_terms and key not in self._controlled_terms

    def protect(self, text: str, *, local_matches=()) -> ProtectedText:
        text = text or ""
        if self._suppress_fallback:
            local_matches = ()
        if not text or not (self._pattern or local_matches):
            return ProtectedText(text=text, replacements={})

        replacements: Dict[str, str] = {}
        term_tokens: Dict[str, str] = {}

        def replace(match: re.Match, localized=None) -> str:
            english = match.group(0)
            if localized == '':  # ambiguous only at this source occurrence
                return english
            english_key = english.casefold()
            if english_key in self._controlled_terms:
                # Scope admits a candidate, not every ordinary use of that word.
                before, after = text[:match.start()], text[match.end():]
                skill_after = re.match(
                    r'\s+(?:(?:initial|impact|periodic|over time)\s+)?'
                    r'(?:damage|duration|cast(?:s|ing)?|cooldown|movement speed|healing|targets?)\b', after, re.I)
                skill_before = re.search(r'\b(?:casts?|casting|channels?|channeling|uses?)\s+$', before, re.I)
                if not (skill_after or skill_before):
                    return english
            chinese = localized or self._terms_by_key[english_key]
            identity = (english_key, chinese)
            token = term_tokens.get(identity)
            if token is None:
                token = _TOKEN_TEMPLATE.format(len(term_tokens) + 1)
                term_tokens[identity] = token
                replacements[token] = chinese
            return token

        if not local_matches:
            return ProtectedText(text=self._pattern.sub(replace, text), replacements=replacements)

        # A scoped reading wins only its exact occurrence. Keep the normal
        # leftmost/longest match (e.g. a longer shared name containing it).
        matches = [(m, zh) for m, zh in local_matches if self.allows_local_name(m.group())]
        if self._pattern:
            matches.extend((m, None) for m in self._pattern.finditer(text))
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

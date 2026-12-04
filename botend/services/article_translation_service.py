import json
import re
import time
from typing import Any, Callable, Dict, List, Optional, Type
from urllib.parse import urljoin

import requests
from django.conf import settings

from core.glm import GLMClient
from botend.services.article_content_service import article_blocks_match_reference, blocks_to_plain_text, dumps_blocks, html_block_translate_texts, loads_blocks, translate_blocks
from botend.services.wow_news_glossary_service import WowNewsGlossary, resolve_article_game_version
from botend.services.news_talent_scope import block_text_items, plain_scopes, protect_units, title_scope
from utils.log import logger


_PTR_TITLE_PREFIX_RE = re.compile(r"^\s*\[\s*ptr\s*\]\s*", re.I)
_TRANSLATED_PTR_TITLE_PREFIX_RE = re.compile(r"^(?:\s*[\[【]\s*(?:PTR|测试服|公共测试服)\s*[\]】]\s*)+", re.I)
_LIVE_TITLE_PREFIX_RE = re.compile(r"^\s*\[\s*live\s*\]\s*", re.IGNORECASE)
_TRANSLATED_LIVE_TITLE_PREFIX_RE = re.compile(r"^\s*\[(?:直播|实时|正式服)\]\s*")
_FOREVER_TITLE_PREFIX_RE = re.compile(r"^\s*\[无限\]\s*")
_NEWS_TITLE_PREFIX_RE = re.compile(r"^\s*\[(?:正式服|怀旧服|无限|魔兽世界)(?:/(?:正式服|怀旧服|无限))*\]\s*")


def normalize_translated_title(source_title: str, translated_title: str) -> str:
    """Restore source channel labels without asking the translation engine."""
    translated_title = (translated_title or "").strip()
    if translated_title and _PTR_TITLE_PREFIX_RE.match(source_title or ''):
        return "[PTR]" + _TRANSLATED_PTR_TITLE_PREFIX_RE.sub('', translated_title)
    news_prefix = _NEWS_TITLE_PREFIX_RE.match(source_title or '')
    if translated_title and news_prefix and news_prefix.group().strip() != '[无限]':
        translated_title = _NEWS_TITLE_PREFIX_RE.sub('', translated_title).strip()
        return news_prefix.group().strip() + translated_title
    if translated_title and _FOREVER_TITLE_PREFIX_RE.match(source_title or ""):
        translated_title = re.sub(r"^(?:\s*\[(?:无限|Forever|永久)\]\s*)+", "", translated_title, flags=re.I)
        return "[无限]{}".format(translated_title)
    if not translated_title or not _LIVE_TITLE_PREFIX_RE.match(source_title or ""):
        return translated_title
    translated_title = _TRANSLATED_LIVE_TITLE_PREFIX_RE.sub("", translated_title, count=1)
    return "[正式服]{}".format(translated_title)


class GLMTranslationEngine:
    """Default article translation engine backed by core.glm.GLMClient."""

    name = "glm"

    def __init__(self, client: Optional[GLMClient] = None):
        self.client = client or GLMClient()

    @property
    def last_error(self) -> str:
        return getattr(self.client, "last_error", "") or ""

    def available(self) -> bool:
        return bool(self.client.available)

    def send_message(self, prompt: str, *, max_tokens: int) -> str:
        return self.client.send_message(prompt, max_tokens=max_tokens, thinking_type="disabled") or ""


class CodexTranslationEngine:
    """OpenAI-compatible fallback engine backed by settings.CODEX_API_CONFIG."""

    name = "codex"

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config if config is not None else {}
        self._managed = config is None
        self.last_error = ""

    def available(self) -> bool:
        if self._managed:
            return GLMClient(scope="translation", provider_keys=("codex",)).available
        return bool((self.config.get("api_key") or "").strip() and (self.config.get("base_url") or "").strip())

    def send_message(self, prompt: str, *, max_tokens: int) -> str:
        self.last_error = ""
        if self._managed:
            client = GLMClient(scope="translation", provider_keys=("codex",))
            result = client.send_message(prompt, max_tokens=max_tokens)
            self.last_error = client.last_error
            return result or ""
        if not self.available():
            self.last_error = "CODEX_API_CONFIG 缺少 api_key/base_url"
            return ""
        base_url = (self.config.get("base_url") or "").strip().rstrip("/") + "/"
        url = urljoin(base_url, "v1/chat/completions")
        model = (self.config.get("model") or "gpt-5.5").strip()
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": "你是专业的游戏资讯翻译。只输出用户要求的翻译结果，不要添加解释。"},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.2,
            "max_tokens": max_tokens,
        }
        try:
            resp = requests.post(
                url,
                headers={
                    "Authorization": "Bearer {}".format((self.config.get("api_key") or "").strip()),
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=int(self.config.get("request_timeout_seconds", 90) or 90),
            )
            if resp.status_code >= 400:
                self.last_error = "Codex HTTP bad status={}: {}".format(resp.status_code, (resp.text or "")[:300])
                return ""
            data = resp.json()
            choices = data.get("choices") or []
            if not choices:
                self.last_error = "Codex response missing choices"
                return ""
            content = ((choices[0].get("message") or {}).get("content") or "").strip()
            if not content:
                self.last_error = "Codex response empty content"
            return content
        except Exception as e:
            self.last_error = "Codex request failed: {}".format(str(e)[:300])
            return ""


class FallbackTranslationEngine:
    name = "fallback"

    def __init__(self, engines: Optional[List[Any]] = None):
        # The managed translation chain includes the existing Codex fallback,
        # ordered centrally; ordinary player/WCL calls do not gain this provider.
        self.engines = engines if engines is not None else [GLMTranslationEngine(client=GLMClient(scope="translation"))]
        self.last_error = ""

    def available(self) -> bool:
        return any(getattr(engine, "available", lambda: False)() for engine in self.engines)

    def send_message(self, prompt: str, *, max_tokens: int) -> str:
        errors = []
        for engine in self.engines:
            if not getattr(engine, "available", lambda: False)():
                errors.append("{} unavailable".format(getattr(engine, "name", engine.__class__.__name__)))
                continue
            try:
                result = engine.send_message(prompt, max_tokens=max_tokens)
            except Exception as e:
                errors.append("{} exception: {}".format(getattr(engine, "name", engine.__class__.__name__), str(e)[:200]))
                continue
            if result:
                self.last_error = ""
                return result
            errors.append("{} empty: {}".format(getattr(engine, "name", engine.__class__.__name__), getattr(engine, "last_error", "")))
        self.last_error = "; ".join([e for e in errors if e])
        return ""


TRANSLATION_ENGINES: Dict[str, Type[Any]] = {
    "glm": GLMTranslationEngine,
    "codex": CodexTranslationEngine,
    "fallback": FallbackTranslationEngine,
}


class ArticleTranslationService:
    """
    Shared article translation service for monitor plugins.

    Keep translation prompts/batching in one place so new engines can be added by
    implementing the same engine interface and registering it in TRANSLATION_ENGINES.
    """

    def __init__(self, engine: Any = None, engine_name: str = "fallback", sleep_func: Callable[[float], None] = time.sleep, glossary: Optional[WowNewsGlossary] = None):
        self.engine = engine if engine is not None else build_translation_engine(engine_name)
        self.sleep_func = sleep_func
        self.glossary = glossary if glossary is not None else WowNewsGlossary.from_builtin_terms()
        self._use_active_talents = glossary is None

    def _talent_glossary(self, branch):
        if self._use_active_talents:
            return WowNewsGlossary.from_active_talent_metadata(branch=branch or 'retail')
        return WowNewsGlossary.empty()

    def _default_glossary(self, branch):
        return WowNewsGlossary.prioritized(self.glossary, self._talent_glossary(branch))

    def _translation_prompt(self, batch: List[str]) -> str:
        return (
            "请把下面 JSON 数组中的每个英文字符串翻译成自然、完整的中文，保持数组长度与顺序一致。"
            "除形如 ⟦WOWTERM_001⟧ 的术语占位符外，不得保留英文普通词、英文说明词或英文技能名；"
            "术语没有本地中文映射时，也应译成中文而不是保留英文。"
            "数组中形如 ⟦WOWTERM_001⟧ 的术语占位符必须原样保留，不得翻译、改写、拆分或删除。"
            "仅输出 JSON 数组（不要输出其它文字/解释/Markdown）。\n\n"
            f"输入JSON：\n{json.dumps(batch, ensure_ascii=False)}"
        )

    def available(self) -> bool:
        return bool(self.engine and getattr(self.engine, "available", lambda: False)())

    def has_engine(self) -> bool:
        return self.available()

    @property
    def last_error(self) -> str:
        return getattr(self.engine, "last_error", "") or ""

    def translate_title(self, title: str, *, glossary: Optional[WowNewsGlossary] = None, branch: str = 'retail') -> str:
        title = (title or "").strip()
        if not title or not self.available():
            return ""
        glossary = glossary or self._default_glossary(branch)
        title_for_translation = _PTR_TITLE_PREFIX_RE.sub("", title, count=1)
        title_for_translation = _NEWS_TITLE_PREFIX_RE.sub("", _LIVE_TITLE_PREFIX_RE.sub("", title_for_translation, count=1), count=1)
        protected, = protect_units(glossary, [title_for_translation], [title_scope(title_for_translation)], branch=branch)
        prompt = (
            "请将以下英文标题翻译成自然、完整的中文，只返回翻译结果，不要添加任何解释。"
            "除形如 ⟦WOWTERM_001⟧ 的术语占位符外，不得保留英文普通词或英文说明词；"
            "术语没有本地中文映射时，也应译成中文而不是保留英文。"
            "其中形如 ⟦WOWTERM_001⟧ 的术语占位符必须原样保留。\n\n"
            f"{protected.text}"
        )
        result = ""
        for _attempt in range(3):
            candidate = (self.engine.send_message(prompt, max_tokens=200) or "").strip().strip('"').strip("'")
            if protected.is_intact(candidate):
                result = candidate
                break
            logger.warning("[ArticleTranslationService] title translation changed protected WoW terminology; retrying")
        translated = glossary.restore(result, protected.replacements) if result else ""
        return normalize_translated_title(title, translated)

    def translate_content(self, content: str, *, glossary: Optional[WowNewsGlossary] = None, branch: str = 'retail') -> str:
        content = (content or "").strip()
        if not content or not self.available():
            return ""
        paragraphs = [p.strip() for p in content.split("\n") if p and p.strip()]
        if not paragraphs:
            return ""

        translated_pairs = []
        glossary = glossary or self._default_glossary(branch)
        protected_units = protect_units(glossary, paragraphs, list(plain_scopes(paragraphs)), branch=branch)
        i = 0
        while i < len(paragraphs):
            batch = []
            total = 0
            while i < len(paragraphs) and len(batch) < 10:
                p = paragraphs[i]
                if batch and (total + len(p) > 4000):
                    break
                batch.append(p)
                total += len(p)
                i += 1

            protected_batch = protected_units[i - len(batch):i]
            prompt = self._translation_prompt([protected.text for protected in protected_batch])
            result = self.engine.send_message(prompt, max_tokens=2400)
            translated_list = None
            if result:
                try:
                    translated_list = json.loads(result)
                except Exception:
                    translated_list = None
            if not isinstance(translated_list, list):
                translated_list = [t.strip() for t in (result or "").splitlines() if t.strip()]

            for j, orig in enumerate(batch):
                trans = ""
                if (
                    j < len(translated_list)
                    and isinstance(translated_list[j], str)
                    and protected_batch[j].is_intact(translated_list[j])
                ):
                    trans = glossary.restore(translated_list[j].strip(), protected_batch[j].replacements)
                translated_pairs.append({"original": orig, "translated": trans})

            self.sleep_func(0.6)

        return json.dumps(translated_pairs, ensure_ascii=False)

    def translate_content_blocks(self, blocks: List[Dict[str, Any]], *, glossary: Optional[WowNewsGlossary] = None, branch: str = 'retail') -> List[Dict[str, Any]]:
        source_blocks = [dict(b) for b in (blocks or []) if isinstance(b, dict)]
        if not source_blocks or not self.available():
            return []

        text_items, scopes = block_text_items(source_blocks)
        if not text_items:
            return source_blocks

        translated_by_index: Dict[int, str] = {}
        glossary = glossary or self._default_glossary(branch)
        protected_units = protect_units(glossary, [text for _, _, text in text_items], scopes, branch=branch)
        i = 0
        while i < len(text_items):
            batch = []
            batch_indexes = []
            total = 0
            while i < len(text_items) and len(batch) < 10:
                item_index, _block_index, text = text_items[i]
                if batch and (total + len(text) > 4000):
                    break
                batch.append(text)
                batch_indexes.append(item_index)
                total += len(text)
                i += 1

            protected_batch = protected_units[i - len(batch):i]
            translated_list = self._translate_protected_batch(protected_batch, glossary=glossary)
            for item_index, translated in zip(batch_indexes, translated_list):
                if translated:
                    translated_by_index[item_index] = translated

            self.sleep_func(0.6)

        result_blocks = []
        for index, block in enumerate(source_blocks):
            new_block = dict(block)
            if block.get("type") == "html":
                translations_by_node_index = {
                    node_index: translated_by_index[item_index]
                    for node_index, (item_index, _block_index, _text) in enumerate(
                        item for item in text_items if item[1] == index
                    )
                    if item_index in translated_by_index
                }
                new_block = html_block_translate_texts(
                    block,
                    {},
                    [],
                    translated_by_node_index=translations_by_node_index,
                )
            else:
                translated = next(
                    (
                        translated_by_index[item_index]
                        for item_index, block_index, _text in text_items
                        if block_index == index and item_index in translated_by_index
                    ),
                    None,
                )
                if translated:
                    new_block["original"] = (block.get("text") or "").strip()
                    new_block["text"] = translated
            result_blocks.append(new_block)
        return result_blocks

    def _translate_protected_batch(
        self,
        protected_batch,
        *,
        glossary: WowNewsGlossary,
        request_budget: Optional[List[int]] = None,
        prompt_prefix: str = "",
    ) -> List[Optional[str]]:
        """Translate a batch while preserving indexes and bounding retries."""
        if not protected_batch:
            return []
        if request_budget is None:
            request_budget = [12]
        translated: List[Optional[str]] = [None] * len(protected_batch)
        pending_indexes = list(range(len(protected_batch)))
        received_result = False
        received_aligned_result = False

        for attempt in range(3):
            if not pending_indexes or request_budget[0] <= 0:
                break
            pending_batch = [protected_batch[index] for index in pending_indexes]
            request_budget[0] -= 1
            try:
                result = self.engine.send_message(
                    prompt_prefix + self._translation_prompt([protected.text for protected in pending_batch]),
                    max_tokens=5000,
                )
                if result:
                    received_result = True
                parsed = json.loads(result)
            except Exception:
                parsed = None

            if isinstance(parsed, list) and len(parsed) == len(pending_batch):
                received_aligned_result = True
                unresolved_indexes = []
                for response_index, original_index in enumerate(pending_indexes):
                    value = parsed[response_index]
                    protected = protected_batch[original_index]
                    if isinstance(value, str):
                        value = value.strip()
                    else:
                        value = ""
                    if value and protected.is_intact(value):
                        restored = glossary.restore(value, protected.replacements).strip()
                        if restored:
                            translated[original_index] = restored
                            continue
                    unresolved_indexes.append(original_index)
                pending_indexes = unresolved_indexes
                if not pending_indexes:
                    return translated

            if attempt < 2 and request_budget[0] > 0:
                self.sleep_func(1)

        if (
            not pending_indexes
            or received_aligned_result
            or not received_result
            or len(pending_indexes) == 1
            or request_budget[0] <= 0
        ):
            return translated

        split_at = max(1, len(pending_indexes) // 2)
        for indexes in (pending_indexes[:split_at], pending_indexes[split_at:]):
            batch_result = self._translate_protected_batch(
                [protected_batch[index] for index in indexes],
                glossary=glossary,
                request_budget=request_budget,
                prompt_prefix=prompt_prefix,
            )
            for original_index, value in zip(indexes, batch_result):
                translated[original_index] = value
        return translated

    def _blocks_look_polluted(self, source_blocks: List[Dict[str, Any]], translated_blocks: List[Dict[str, Any]]) -> bool:
        source_text = blocks_to_plain_text(source_blocks).lower()
        translated_text = blocks_to_plain_text(translated_blocks).lower()
        if not translated_text:
            return False
        for marker in ["pulverize"]:
            source_count = source_text.count(marker)
            translated_count = translated_text.count(marker)
            if translated_count >= max(20, source_count * 10 + 20):
                return True
        return False

    def _needs_content_blocks_translation(self, source_blocks: List[Dict[str, Any]], translated_blocks: List[Dict[str, Any]]) -> bool:
        if not source_blocks:
            return False
        if not translated_blocks or len(translated_blocks) != len(source_blocks):
            return True
        source_text_len = len(blocks_to_plain_text(source_blocks))
        translated_text_len = len(blocks_to_plain_text(translated_blocks))
        # 部分翻译检测：翻译文本长度应接近原文（至少 60%）
        if source_text_len >= 500 and translated_text_len < max(300, int(source_text_len * 0.6)):
            return True
        # 检查是否有未翻译的英文段落残留
        source_plain = blocks_to_plain_text(source_blocks)
        translated_plain = blocks_to_plain_text(translated_blocks)
        # 如果翻译后仍有大量英文（>30%字符是 ASCII），可能翻译不完整
        if source_text_len >= 1000:
            ascii_count = sum(1 for c in translated_plain if ord(c) < 128)
            if ascii_count > len(translated_plain) * 0.3:
                return True
        return False

    def _article_translation_state(self, article):
        """Read the same missing-field and block-quality state for all callers."""
        needs_title = bool((getattr(article, "title", "") or "").strip() and not (getattr(article, "title_cn", "") or "").strip())
        content = (getattr(article, "content", "") or "").strip()
        blocks = loads_blocks(getattr(article, "content_blocks", "") or "")
        translated_blocks = loads_blocks(getattr(article, "content_blocks_cn", "") or "")
        blocks_are_valid = (
            blocks
            and hasattr(article, "content_blocks_cn")
            and article_blocks_match_reference(
                blocks,
                reference_text=content,
                reference_title=getattr(article, "title", "") or "",
            )
        )
        needs_content_cn = bool(content and not (getattr(article, "content_cn", "") or "").strip())
        needs_blocks_cn = bool(blocks_are_valid and self._needs_content_blocks_translation(blocks, translated_blocks))
        return needs_title, needs_content_cn, needs_blocks_cn, blocks

    def needs_translation(self, article) -> bool:
        """Read-only translation need, independent of engine availability."""
        return any(self._article_translation_state(article)[:3])

    def translate_article_fields(self, article, logger_prefix: str = "ArticleTranslationService") -> bool:
        """Translate missing title/content fields and save each field independently."""
        if not self.available():
            return False

        needs_title, needs_content_cn, needs_blocks_cn, blocks = self._article_translation_state(article)
        if not (needs_title or needs_content_cn or needs_blocks_cn):
            return False

        any_translated = False
        article_id = getattr(article, "id", None)
        url = getattr(article, "url", "")
        branch = resolve_article_game_version(article)
        glossary = self._glossary_for_article(article, branch=branch)

        if needs_title:
            try:
                title_cn = self.translate_title(article.title, glossary=glossary, branch=branch)
                if title_cn:
                    article.title_cn = title_cn
                    article.save(update_fields=["title_cn"])
                    any_translated = True
                else:
                    logger.warning(
                        f"[{logger_prefix}] title translate returned empty for article_id={article_id} url={url}; engine_error={self.last_error}"
                    )
            except Exception as e:
                logger.error(
                    f"[{logger_prefix}] title translate exception for article_id={article_id} url={url}: {e}; engine_error={self.last_error}"
                )

        if needs_content_cn or needs_blocks_cn:
            try:
                update_fields = []
                content_cn = getattr(article, "content_cn", "") or ""
                if needs_content_cn:
                    content_cn = self.translate_content(article.content, glossary=glossary, branch=branch)
                    if content_cn:
                        article.content_cn = content_cn
                        update_fields.append("content_cn")
                    else:
                        logger.warning(
                            f"[{logger_prefix}] content translate returned empty for article_id={article_id} url={url}; engine_error={self.last_error}"
                        )

                if needs_blocks_cn:
                    new_blocks = self.translate_content_blocks(blocks, glossary=glossary, branch=branch)
                    if not new_blocks and content_cn:
                        new_blocks = translate_blocks(blocks, content_cn)
                    if new_blocks and self._blocks_look_polluted(blocks, new_blocks):
                        logger.warning(
                            f"[{logger_prefix}] skip polluted content blocks translation for article_id={article_id} url={url}; engine_error={self.last_error}"
                        )
                        new_blocks = []
                    if new_blocks:
                        article.content_blocks_cn = dumps_blocks(new_blocks)
                        update_fields.append("content_blocks_cn")
                    else:
                        logger.warning(
                            f"[{logger_prefix}] content blocks translate returned empty for article_id={article_id} url={url}; engine_error={self.last_error}"
                        )

                if update_fields:
                    article.save(update_fields=update_fields)
                    any_translated = True
            except Exception as e:
                logger.error(
                    f"[{logger_prefix}] content translate exception for article_id={article_id} url={url}: {e}; engine_error={self.last_error}"
                )

        return any_translated

    def _glossary_for_article(self, article, *, branch=None) -> WowNewsGlossary:
        """按稳定术语、地下城上下文、当前构建法术的顺序构建文章词表。"""
        source_text = " ".join([
            getattr(article, "title", "") or "",
            getattr(article, "content", "") or "",
        ])
        branch = resolve_article_game_version(article) if branch is None else branch
        if branch in ('forever', 'classic'):
            return WowNewsGlossary.prioritized(
                WowNewsGlossary.from_builtin_terms(),
                WowNewsGlossary.from_shared_localization(source_text, branch=branch),
            )
        return WowNewsGlossary.prioritized(
            WowNewsGlossary.from_news_journal(source_text),
            self.glossary,
            WowNewsGlossary.from_shared_localization(source_text, branch=branch),
            self._talent_glossary(branch),
            WowNewsGlossary.from_active_mythic_dungeon_metadata(source_text=source_text),
            WowNewsGlossary.from_current_spell_metadata(source_text, branch=branch),
            WowNewsGlossary.from_current_item_metadata(source_text),
        )


def build_translation_engine(engine_name: str = "fallback"):
    engine_cls = TRANSLATION_ENGINES.get(engine_name or "fallback")
    if not engine_cls:
        raise ValueError(f"Unknown translation engine: {engine_name}")
    return engine_cls()


def build_translation_service(engine_name: str = "fallback", engine: Any = None, **kwargs) -> ArticleTranslationService:
    return ArticleTranslationService(engine=engine, engine_name=engine_name, **kwargs)

import json
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Type
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from django.conf import settings

from core.glm import GLMClient
from botend.services.wowhead_source import check_blocks
from botend.services.article_content_service import (
    INLINE_MARK, _has_english_prose,
    apply_html_block_translations, article_blocks_match_reference, blocks_to_plain_text, dumps_blocks,
    has_matching_numbers, html_block_translation_segments, loads_blocks, number_fact_mismatch, translate_blocks,
)
from botend.services.wow_news_glossary_service import WowNewsGlossary, resolve_article_game_version
from botend.services.news_talent_scope import (
    block_text_items, keeps_spell_link_terms, linked_spell_terms, plain_scopes, protect_units, title_scope,
)
from utils.log import logger


_PTR_TITLE_PREFIX_RE = re.compile(r"^\s*\[\s*ptr\s*\]\s*", re.I)
_TRANSLATED_PTR_TITLE_PREFIX_RE = re.compile(r"^(?:\s*[\[【]\s*(?:PTR|测试服|公共测试服)\s*[\]】]\s*)+", re.I)
_LIVE_TITLE_PREFIX_RE = re.compile(r"^\s*\[\s*live\s*\]\s*", re.IGNORECASE)
_TRANSLATED_LIVE_TITLE_PREFIX_RE = re.compile(r"^\s*\[(?:直播|实时|正式服)\]\s*")
_FOREVER_TITLE_PREFIX_RE = re.compile(r"^\s*\[无限\]\s*")
_NEWS_TITLE_PREFIX_RE = re.compile(r"^\s*\[(?:正式服|怀旧服|无限|魔兽世界)(?:/(?:正式服|怀旧服|无限))*\]\s*")
_HAN_TEXT = re.compile(r"[\u3400-\u9fff]+")
_PROSE_URL = re.compile(r"https?://\S+")
_ENGLISH_PHRASE = re.compile(r"(?=\b([A-Za-z]+\s+[A-Za-z]+\s+[A-Za-z]+)\b)")
_ENGLISH_SENTENCE = re.compile(r"[^.!?;。！？；\n]+")
_GUIDE_REFERENCE_ATTRS = ('data-reference-id', 'data-reference-kind', 'data-reference-branch')
_GUIDE_DISPLAY_ATTRS = (*_GUIDE_REFERENCE_ATTRS, 'data-guide-tooltip', 'data-tooltip-title', 'data-tooltip-body',
                        'data-wow-item-tooltip', 'data-wow-item-tooltip-name')


def _parse_json_list(raw: str) -> Optional[list]:
    """只接收一个完整数组，拒绝对象内嵌数组、多个结果及残缺围栏。"""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        # 提取首尾方括号之间的整体，再交给 JSON 解码器验证，不拼接分段输出。
        start, end = raw.find('['), raw.rfind(']')
        if start < 0 or end <= start:
            return None
        before, after = raw[:start], raw[end + 1:]
        if '```' in before or '```' in after:
            opening = re.search(r'```(?:json)?\s*$', before, re.I)
            closing = re.match(r'\s*```', after)
            if not opening or not closing:
                return None
            before, after = before[:opening.start()], after[closing.end():]
        if re.search(r'[][{}"`]', before + after):
            return None
        try:
            value = json.loads(raw[start:end + 1])
        except ValueError:
            return None
    return value if isinstance(value, list) else None


def _merge_failures(diagnostics, reasons, mismatches):
    counts = diagnostics.setdefault('failure_reasons', {})
    for reason, count in reasons.items():
        counts[reason] = counts.get(reason, 0) + count
    if mismatches:
        samples = diagnostics.setdefault('number_mismatches', [])
        samples.extend(mismatches[:max(0, 10 - len(samples))])


def _visible_translation_text(text):
    return _PROSE_URL.sub("", INLINE_MARK.sub("", text)).strip()


def _bluepost_prose(text):
    return _has_english_prose(_visible_translation_text(text))


def _bluepost_translation_accepted(source, translated):
    if Counter(_PROSE_URL.findall(source)) != Counter(_PROSE_URL.findall(translated)):
        return False
    source, translated = map(_visible_translation_text, (source, translated))
    translated_lower = translated.casefold()
    return (translated != source and bool(_HAN_TEXT.search(translated))
            and all(translated.count(part) >= count for part, count in Counter(_HAN_TEXT.findall(source)).items())
            and not any(_has_english_prose(part) and part.casefold() in translated_lower
                        for part in _ENGLISH_PHRASE.findall(source)))


def _bluepost_has_untranslated_blocks(source, translated):
    for original, localized in zip(source, translated):
        if original.get("type") == localized.get("type") == "html":
            _, originals = html_block_translation_segments(original.get("html") or "")
            _, translations = html_block_translation_segments(localized.get("html") or "")
            previous = {_visible_translation_text(segment.visible_text) for segment in translations}
            if any(_bluepost_prose(segment.visible_text) and _visible_translation_text(segment.visible_text) in previous
                   for segment in originals):
                return True
        elif original.get("type") in ("paragraph", "heading", "quote", "list_item"):
            text = original.get("text") or ""
            if text == localized.get("text") and _bluepost_prose(text):
                return True
    return False


def _previous_bluepost_segments(original, localized):
    if localized.get("original_html") != original["html"]:
        return ()
    soup = BeautifulSoup(localized.get("html") or "", "html.parser")
    # 公开 API 会在返回时装饰术语。校验旧译文时只还原这种展示包装。
    for node in soup.select(".guide-ref[data-reference-id][data-reference-kind][data-reference-branch]"):
        for icon in node.select(':scope > img[loading="lazy"][alt=""]'):
            icon.decompose()
        for attr in _GUIDE_DISPLAY_ATTRS:
            node.attrs.pop(attr, None)
        classes = [name for name in node.get("class", []) if name != "guide-ref"]
        if classes:
            node["class"] = classes
        else:
            node.attrs.pop("class", None)
        if node.name == "span" and node.attrs == {"tabindex": "0", "role": "button"}:
            node.unwrap()
    return html_block_translation_segments(str(soup))[1]


def _same_inline_identity(source, previous):
    def identity(tag):
        attrs = tag.attrs
        classes = attrs.get('class', ())
        if 'guide-ref' in classes and all(key in attrs for key in _GUIDE_REFERENCE_ATTRS):
            attrs = {key: value for key, value in attrs.items() if key not in _GUIDE_DISPLAY_ATTRS and key != 'class'}
            remaining = [name for name in classes if name != 'guide-ref']
            if remaining:
                attrs['class'] = remaining
        return tag.name, attrs

    return [identity(tag) for tag in source.tags.values()] == [identity(tag) for tag in previous.tags.values()]


def _retains_source_prose(source, localized):
    original = ' '.join(source.split()).casefold()
    current = ' '.join(localized.split()).casefold()
    if not _bluepost_prose(original):
        return False

    # 英文专名、缩写及提示中的短标签不足以证明段落漏译。
    for match in _ENGLISH_SENTENCE.finditer(original):
        clause = match.group().strip()
        if len(clause) >= 24 and len(re.findall(r'[a-z]+', clause)) >= 5 and clause in current:
            return True
    if original == current:
        words = re.findall(r'[a-z]+', original)
        if len(words) >= 6 or (len(words) >= 4 and not _HAN_TEXT.search(current)):
            return True
    return False


def _strip_title_channel_prefix(title: str) -> str:
    value = _PTR_TITLE_PREFIX_RE.sub("", (title or "").strip(), count=1)
    return _NEWS_TITLE_PREFIX_RE.sub("", _LIVE_TITLE_PREFIX_RE.sub("", value, count=1), count=1).strip()


def _title_translation_accepted(source: str, translated: str, *, bluepost: bool = False) -> bool:
    if bluepost:
        return _bluepost_translation_accepted(source, translated)
    translated = (translated or "").strip()
    if not translated:
        return False
    if not _bluepost_prose(source):
        return True
    source_visible = _visible_translation_text(source)
    translated_visible = _visible_translation_text(translated)
    if translated_visible == source_visible or not _HAN_TEXT.search(translated_visible):
        return False
    if _retains_source_prose(source_visible, translated_visible):
        return False
    translated_lower = translated_visible.casefold()
    return not any(
        _has_english_prose(part) and part.casefold() in translated_lower
        for part in _ENGLISH_PHRASE.findall(source_visible)
    )


def _title_needs_retranslation(source_title: str, translated_title: str, *, bluepost: bool = False) -> bool:
    source_core = _strip_title_channel_prefix(source_title)
    if not source_core:
        return False
    translated_core = _strip_title_channel_prefix(translated_title)
    if not translated_core:
        return True
    if not _bluepost_prose(source_core):
        return False
    if not _HAN_TEXT.search(translated_core):
        return True
    if _retains_source_prose(source_core, translated_core):
        return True
    # 拦截仅替换了少量术语占位符、其余整句仍为英文的半残标题。
    source_words = {word.casefold() for word in re.findall(r"[A-Za-z]{3,}", source_core)}
    leaked_words = [word for word in re.findall(r"[A-Za-z]{3,}", translated_core) if word.casefold() in source_words]
    ascii_letters = sum(1 for ch in translated_core if ch.isascii() and ch.isalpha())
    han_chars = sum(len(part) for part in _HAN_TEXT.findall(translated_core))
    if len(leaked_words) >= 4 and ascii_letters > max(16, han_chars * 2):
        return True
    return False


def _legacy_pairs_from_blocks(source_blocks: List[Dict[str, Any]], translated_blocks: List[Dict[str, Any]]) -> str:
    """从已翻译的结构化块直接派生旧版 content_cn 段落对照，避免对同一篇文章重复调用大模型。"""
    pairs = []
    has_translated = False
    for original, localized in zip(source_blocks, translated_blocks):
        if original.get("type") == "html" and localized.get("type") == "html":
            _, orig_segments = html_block_translation_segments(original.get("html") or "")
            _, trans_segments = html_block_translation_segments(localized.get("html") or "")
            if len(orig_segments) == len(trans_segments) and orig_segments:
                for src_seg, dst_seg in zip(orig_segments, trans_segments):
                    src_text = (src_seg.visible_text or "").strip()
                    dst_text = (dst_seg.visible_text or "").strip()
                    if not src_text:
                        continue
                    if dst_text and (dst_text != src_text or not _bluepost_prose(src_text)):
                        pairs.append({"original": src_text, "translated": dst_text})
                        if dst_text != src_text or _HAN_TEXT.search(dst_text):
                            has_translated = True
                    else:
                        pairs.append({"original": src_text, "translated": ""})
                continue
        orig_text = blocks_to_plain_text([original]).strip()
        trans_text = blocks_to_plain_text([localized]).strip()
        if orig_text:
            translated_val = trans_text if (trans_text and (trans_text != orig_text or not _bluepost_prose(orig_text))) else ""
            pairs.append({"original": orig_text, "translated": translated_val})
            if translated_val and (translated_val != orig_text or _HAN_TEXT.search(translated_val)):
                has_translated = True
    if not pairs or not has_translated:
        return ""
    return json.dumps(pairs, ensure_ascii=False)


def _rich_translation_gaps(source, previous):
    if len(source) != len(previous):
        return
    for index, (original, localized) in enumerate(zip(source, previous)):
        if original.get('type') != 'html' or localized.get('type') != 'html':
            continue
        source_html = original.get('html') or ''
        if not source_html or localized.get('original_html') != source_html:
            continue
        _, originals = html_block_translation_segments(source_html)
        soup, translations = html_block_translation_segments(localized.get('html') or '')
        if len(originals) != len(translations):
            continue
        positions = [position for position, (src, dst) in enumerate(zip(originals, translations))
                     if _same_inline_identity(src, dst) and _retains_source_prose(src.visible_text, dst.visible_text)]
        if positions:
            yield index, originals, soup, translations, positions


def _saved_segment_translation(segment, pairs):
    def unique(text):
        options = pairs.get(' '.join(text.split()), ())
        return next(iter(options)) if len(options) == 1 else ''

    if not segment.has_markup:
        return unique(segment.visible_text)
    # 简版按文本节点存储。只允许逐个节点唯一命中，标签及属性始终来自原文。
    parts = {index: unique(text) for index, text in segment.fallback_parts()}
    return segment.join_fallback(parts) if parts and all(parts.values()) else ''


def _keeps_protected_terms(protected, candidate):
    required = Counter()
    for token, term in protected.replacements.items():
        required[term] += protected.text.count(token)
    return all(candidate.count(term) >= count for term, count in required.items())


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
    supports_parallel_workers = True

    def __init__(self, client: Optional[GLMClient] = None):
        self.client = client or GLMClient()

    @property
    def last_error(self) -> str:
        return getattr(self.client, "last_error", "") or ""

    def available(self) -> bool:
        return bool(self.client.available)

    def send_message(self, prompt: str, *, max_tokens: int) -> str:
        return self.client.send_message(prompt, max_tokens=max_tokens, thinking_type="disabled") or ""

    def fork_for_worker(self):
        if isinstance(self.client, GLMClient):
            return GLMTranslationEngine(
                client=GLMClient(scope=self.client.scope, provider_keys=self.client._provider_keys)
            )
        return None


class CodexTranslationEngine:
    """OpenAI-compatible fallback engine backed by settings.CODEX_API_CONFIG."""

    name = "codex"
    supports_parallel_workers = True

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

    def fork_for_worker(self):
        return CodexTranslationEngine(config=None if self._managed else dict(self.config))


class FallbackTranslationEngine:
    name = "fallback"

    def __init__(self, engines: Optional[List[Any]] = None):
        # The managed translation chain includes the existing Codex fallback,
        # ordered centrally; ordinary player/WCL calls do not gain this provider.
        self.engines = engines if engines is not None else [GLMTranslationEngine(client=GLMClient(scope="translation"))]
        self.last_error = ""

    @property
    def supports_parallel_workers(self) -> bool:
        return bool(self.engines) and all(getattr(e, "supports_parallel_workers", False) is True for e in self.engines)

    def available(self) -> bool:
        return any(getattr(engine, "available", lambda: False)() for engine in self.engines)

    def fork_for_worker(self):
        forked = []
        for engine in self.engines:
            fork_fn = getattr(engine, "fork_for_worker", None)
            child = fork_fn() if callable(fork_fn) else None
            if child is None:
                return None
            forked.append(child)
        return FallbackTranslationEngine(engines=forked)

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

    def __init__(self, engine: Any = None, engine_name: str = "fallback", sleep_func: Callable[[float], None] = time.sleep, glossary: Optional[WowNewsGlossary] = None, max_concurrency: Optional[int] = None):
        self.engine = engine if engine is not None else build_translation_engine(engine_name)
        self.sleep_func = sleep_func
        self.glossary = glossary if glossary is not None else WowNewsGlossary.from_builtin_terms()
        self._use_active_talents = glossary is None
        self.max_concurrency = max_concurrency

    def _effective_concurrency(self) -> int:
        if self.max_concurrency is not None:
            return max(1, int(self.max_concurrency))
        if getattr(self.engine, "supports_parallel_workers", False) is True:
            return 3
        return 1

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
            "原文若混有已经存在的中文，请原样保留这些中文，只翻译其中的英文。"
            "数组中形如 ⟦WOWTERM_001⟧ 的术语占位符必须原样保留，不得翻译、改写、拆分或删除。"
            "原样保留所有成对的 ⟦TAG_1⟧…⟦/TAG_1⟧ 和独立的 ⟦ATOM_1⟧，保持配对与嵌套，标签内文字仍需翻译。"
            "完整保留数值、小数、百分比、时间与距离单位及其含义。勿互换持续时间、触发间隔、删除值与新增值。"
            "英文拼写出的小数字词（如 seven、three）译成汉字（如「七」「三」），原有阿拉伯数字保持阿拉伯数字。"
            "数据挖掘中的 Apply Aura: Dummy 统一译为「施加光环：虚拟效果」。数值后的 of Spell Power 和 of Attack Power "
            "分别完整译为「法术强度」和「攻击强度」，不要残留英文 of。"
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

    def translate_title(self, title: str, *, glossary: Optional[WowNewsGlossary] = None, branch: str = 'retail',
                        bluepost: bool = False) -> str:
        title = (title or "").strip()
        if not title or not self.available():
            return ""
        if bluepost and not _bluepost_prose(title):
            return title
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
                restored = glossary.restore(candidate, protected.replacements)
                if _title_translation_accepted(title_for_translation, restored, bluepost=bluepost):
                    result = candidate
                    break
            logger.warning("[ArticleTranslationService] title translation rejected (protected term or untranslated prose); retrying")
        translated = glossary.restore(result, protected.replacements) if result else ""
        return normalize_translated_title(title, translated)

    def translate_content(self, content: str, *, glossary: Optional[WowNewsGlossary] = None, branch: str = 'retail',
                          bluepost: bool = False) -> str:
        content = (content or "").strip()
        if not content or not self.available():
            return ""
        paragraphs = [p.strip() for p in content.split("\n") if p and p.strip()]
        if not paragraphs:
            return ""

        translated_pairs = []
        glossary = glossary or self._default_glossary(branch)
        if bluepost:
            validators = [lambda translated, source=source: has_matching_numbers(source, translated)
                          for source in paragraphs]
            translated, _ = self._translate_block_units(
                paragraphs, list(plain_scopes(paragraphs)), validators, glossary, branch, bluepost=True,
            )
            return json.dumps([{"original": source, "translated": value or ""}
                               for source, value in zip(paragraphs, translated)], ensure_ascii=False)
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
            batch_translations = [""] * len(batch)
            for attempt in range(2):
                result = self.engine.send_message(prompt, max_tokens=2400)
                translated_list = _parse_json_list(result)
                if translated_list is None:
                    # 保留逐行纯文本回退，避免把未闭合的围栏当成段落译文。
                    lines = result.splitlines() if isinstance(result, str) and '```' not in result else []
                    translated_list = [t.strip() for t in lines if t.strip()]

                for j in range(len(batch)):
                    if (
                        not batch_translations[j]
                        and j < len(translated_list)
                        and isinstance(translated_list[j], str)
                        and protected_batch[j].is_intact(translated_list[j])
                    ):
                        batch_translations[j] = glossary.restore(
                            translated_list[j].strip(), protected_batch[j].replacements
                        )
                if all(batch_translations) or attempt == 1:
                    break
                self.sleep_func(0.6)

            for orig, trans in zip(batch, batch_translations):
                translated_pairs.append({"original": orig, "translated": trans})

            self.sleep_func(0.3)

        return json.dumps(translated_pairs, ensure_ascii=False)

    def translate_content_blocks(self, blocks: List[Dict[str, Any]], *, glossary: Optional[WowNewsGlossary] = None,
                                 branch: str = 'retail', bluepost: bool = False,
                                 previous_blocks=None, diagnostics=None) -> List[Dict[str, Any]]:
        source_blocks = [dict(b) for b in (blocks or []) if isinstance(b, dict)]
        if not source_blocks or not self.available():
            return []

        fragments = {
            index: html_block_translation_segments(block["html"])
            for index, block in enumerate(source_blocks)
            if block.get("type") == "html" and block.get("html")
        }
        text_items, scopes = block_text_items(source_blocks, {
            index: segments for index, (_, segments) in fragments.items()
        })
        items_by_block = {}
        for item_index, block_index, _ in text_items:
            items_by_block.setdefault(block_index, []).append(item_index)
        segment_by_item = {
            item: segment
            for block_index, (_, segments) in fragments.items()
            for item, segment in zip(items_by_block.get(block_index, ()), segments)
        }
        glossary = glossary or self._default_glossary(branch)
        texts = [text for _, _, text in text_items]
        link_terms = linked_spell_terms(
            [segment_by_item.get(index) for index in range(len(texts))], branch,
            verify=self._use_active_talents and glossary.allows_current_spell_links,
        )
        validators = [
            (lambda translated, segment=segment_by_item[index], terms=link_terms[index]:
             segment.accepts(translated) and keeps_spell_link_terms(translated, terms)
             and not _retains_source_prose(segment.visible_text, _visible_translation_text(translated)))
            if index in segment_by_item else
            (lambda translated, source=source: has_matching_numbers(source, translated))
            for index, source in enumerate(texts)
        ]
        translations = [None] * len(texts)
        if bluepost and previous_blocks and len(previous_blocks) == len(source_blocks):
            candidates = {}
            for block_index, (original, previous) in enumerate(zip(source_blocks, previous_blocks)):
                ids = items_by_block.get(block_index, ())
                if block_index in fragments:
                    old_segments = _previous_bluepost_segments(original, previous)
                    if len(old_segments) == len(ids):
                        candidates.update((index, segment.source) for index, segment in zip(ids, old_segments)
                                          if _same_inline_identity(segment_by_item[index], segment))
                elif ids and previous.get("type") == original["type"] and previous.get("original") == original.get("text"):
                    candidates[ids[0]] = previous.get("text") or ""
            if candidates:
                protected = protect_units(glossary, texts, scopes, branch=branch, link_terms=link_terms)
                for index, candidate in candidates.items():
                    # A preserved href does not verify the old reading of an unproven spell label.
                    if (all(link_terms[index].values()) and validators[index](candidate)
                            and _bluepost_translation_accepted(texts[index], candidate)
                            and _keeps_protected_terms(protected[index], candidate)):
                        translations[index] = candidate
        pending = [index for index, value in enumerate(translations) if value is None]
        values, failures = self._translate_block_units(
            [texts[index] for index in pending], [scopes[index] for index in pending],
            [validators[index] for index in pending], glossary, branch, bluepost=bluepost, diagnostics=diagnostics,
            link_terms=[link_terms[index] for index in pending],
        )
        for index, value in zip(pending, values):
            translations[index] = value
        rejected = {pending[index]: reason for index, reason in failures.items()}
        markup_retries = [index for index in sorted(rejected) if not translations[index] and index in segment_by_item
                          and segment_by_item[index].has_markup]
        retry_values, retry_failures = self._translate_block_units(
            [texts[index] for index in markup_retries], [scopes[index] for index in markup_retries],
            [validators[index] for index in markup_retries], glossary, branch, attempts=1, bluepost=bluepost,
            diagnostics=diagnostics, link_terms=[link_terms[index] for index in markup_retries],
            prompt_prefix="重译整个句子。逐一保留 ⟦TAG_i⟧ 与 ⟦/TAG_i⟧ 的配对和嵌套，以及每个标签内外的数值及单位。\n",
        )
        for index, value in zip(markup_retries, retry_values):
            translations[index] = value
        rejected.update((markup_retries[index], reason) for index, reason in retry_failures.items())
        fallback = []
        for index in markup_retries:
            if not translations[index]:
                fallback.extend((index, part, text) for part, text in segment_by_item[index].fallback_parts())
        if fallback:
            part_validators = [lambda value, segment=segment_by_item[index], source=text:
                               segment.accepts_fallback_part(source, value) for index, _, text in fallback]
            guarded_labels = [next((chinese for ident, chinese in link_terms[index].items()
                                    if any(parent is segment_by_item[index].tags[ident]
                                           for parent in segment_by_item[index].parts[part].parents)), None)
                              for index, part, _ in fallback]
            retry_values, _ = self._translate_block_units(
                [text for _, _, text in fallback],
                [scopes[index] for index, _, _ in fallback],
                part_validators, glossary, branch, bluepost=bluepost, diagnostics=diagnostics,
                guarded_labels=guarded_labels,
            )
            parts_by_item = {}
            for (index, part, text), value, validator, label in zip(fallback, retry_values, part_validators, guarded_labels):
                if not value:
                    (value,), _ = self._translate_block_units(
                        [text], [scopes[index]], [validator], glossary, branch, attempts=1, bluepost=bluepost,
                        diagnostics=diagnostics, guarded_labels=[label],
                        prompt_prefix="完整翻译这段文字，保留每个数值和单位，勿省略片段或留下英文说明。\n",
                    )
                if value:
                    parts_by_item.setdefault(index, {})[part] = value
            whole_terms = protect_units(
                glossary, [texts[index] for index in parts_by_item], [scopes[index] for index in parts_by_item],
                branch=branch, link_terms=[link_terms[index] for index in parts_by_item],
            )
            for (index, parts), protected in zip(parts_by_item.items(), whole_terms):
                segment = segment_by_item[index]
                candidate = segment.join_fallback(parts)
                if (candidate and validators[index](candidate)
                        and _keeps_protected_terms(protected, candidate)
                        and (not bluepost or _bluepost_translation_accepted(segment.source, candidate))):
                    translations[index] = candidate

        if diagnostics is not None:
            diagnostics["reused"] = len(texts) - len(pending)
            diagnostics["translated"] = sum(bool(translations[index]) and _bluepost_prose(texts[index]) for index in pending)
            diagnostics["unresolved"] = {
                (block + 1, position): rejected.get(index, "翻译服务未返回可对齐文本")
                for block, items in items_by_block.items() for position, index in enumerate(items, start=1)
                if not translations[index] and _bluepost_prose(texts[index])
            }

        result_blocks = []
        for index, block in enumerate(source_blocks):
            values = [translations[item] for item in items_by_block.get(index, ())]
            if index in fragments:
                soup, segments = fragments[index]
                block = apply_html_block_translations(block, soup, segments, values)
            elif values and values[0]:
                block = {**block, "original": (block.get("text") or "").strip(), "text": values[0]}
            result_blocks.append(block)
        return result_blocks

    def _translate_block_units(self, texts, scopes, validators, glossary, branch, *, attempts=3, prompt_prefix="",
                               bluepost=False, diagnostics=None, link_terms=None, guarded_labels=None):
        if not texts:
            return [], {}
        protected_units = protect_units(glossary, texts, scopes, branch=branch, link_terms=link_terms)
        if guarded_labels:
            for index, (source, label) in enumerate(zip(texts, guarded_labels)):
                if label is not None and (match := re.fullmatch(r'.+', source, re.S)):
                    protected_units[index] = glossary.protect(source, guarded_matches=[(match, label)])
        translations = [None] * len(texts)
        indexes = []
        for index, source in enumerate(texts):
            if bluepost and not _bluepost_prose(source):
                translations[index] = source
            else:
                indexes.append(index)
        if bluepost:
            validators = [
                lambda value, source=source, validate=validate:
                    validate(value) and _bluepost_translation_accepted(source, value)
                for source, validate in zip(texts, validators)
            ]
        rejected, cursor = {}, 0
        batches = []
        while cursor < len(indexes):
            batch, length = [], 0
            while cursor < len(indexes) and len(batch) < 10:
                index = indexes[cursor]
                size = len(protected_units[index].text)
                if batch and length + size > 4000:
                    break
                cursor += 1
                batch.append(index)
                length += size
            batches.append(batch)

        concurrency = min(self._effective_concurrency(), len(batches))
        if concurrency > 1:
            def run_batch(batch):
                worker_engine = self.engine
                if getattr(self.engine, "supports_parallel_workers", False) is True:
                    fork_fn = getattr(self.engine, "fork_for_worker", None)
                    worker_engine = (fork_fn() if callable(fork_fn) else None) or self.engine
                failed = {}
                batch_diag = {} if diagnostics is not None else None
                values = self._translate_protected_batch(
                    [protected_units[index] for index in batch], glossary=glossary,
                    validators=[validators[index] for index in batch],
                    rejected=failed, attempts=attempts, prompt_prefix=prompt_prefix,
                    diagnostics=batch_diag,
                    sources=[texts[index] for index in batch],
                    engine=worker_engine,
                )
                return batch, values, failed, batch_diag

            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                for batch, values, failed, batch_diag in pool.map(run_batch, batches):
                    for index, value in zip(batch, values):
                        translations[index] = value
                    rejected.update((batch[index], reason) for index, reason in failed.items())
                    if diagnostics is not None and batch_diag:
                        if 'failure_reasons' in batch_diag:
                            _merge_failures(diagnostics, batch_diag.pop('failure_reasons'),
                                            batch_diag.pop('number_mismatches', []))
                        for key, count in batch_diag.items():
                            diagnostics[key] = diagnostics.get(key, 0) + count
        else:
            for batch_pos, batch in enumerate(batches):
                failed = {}
                values = self._translate_protected_batch(
                    [protected_units[index] for index in batch], glossary=glossary,
                    validators=[validators[index] for index in batch],
                    rejected=failed, attempts=attempts, prompt_prefix=prompt_prefix,
                    diagnostics=diagnostics, sources=[texts[index] for index in batch],
                )
                for index, value in zip(batch, values):
                    translations[index] = value
                rejected.update((batch[index], reason) for index, reason in failed.items())
                if batch_pos + 1 < len(batches):
                    self.sleep_func(0.3)
        return translations, rejected

    def _translate_protected_batch(
        self,
        protected_batch,
        *,
        glossary: WowNewsGlossary,
        request_budget: Optional[List[int]] = None,
        prompt_prefix: str = "",
        validators=None,
        rejected=None,
        attempts=3,
        diagnostics=None,
        sources=None,
        engine=None,
    ) -> List[Optional[str]]:
        """Translate a batch while preserving indexes and bounding retries."""
        if not protected_batch:
            return []
        active_engine = engine if engine is not None else self.engine
        if request_budget is None:
            request_budget = [12]
        translated: List[Optional[str]] = [None] * len(protected_batch)
        pending_indexes = list(range(len(protected_batch)))
        received_result = False
        received_aligned_result = False

        for attempt in range(attempts):
            if not pending_indexes or request_budget[0] <= 0:
                break
            pending_batch = [protected_batch[index] for index in pending_indexes]
            request_budget[0] -= 1
            accepted = 0
            failures = Counter()
            mismatches = []
            try:
                result = active_engine.send_message(
                    prompt_prefix + self._translation_prompt([protected.text for protected in pending_batch]),
                    max_tokens=5000,
                )
            except (TypeError, ValueError, requests.RequestException):
                failures['request_error'] += 1
                parsed = None
            else:
                parsed = _parse_json_list(result)
                if not result or (isinstance(result, str) and not result.strip()):
                    failures['empty_response'] += 1
                else:
                    received_result = True
                    if parsed is None:
                        failures['invalid_json'] += 1
                    elif len(parsed) != len(pending_batch):
                        failures['length_mismatch'] += 1

            if not failures:
                received_aligned_result = True
                unresolved_indexes = []
                for response_index, original_index in enumerate(pending_indexes):
                    value = parsed[response_index]
                    protected = protected_batch[original_index]
                    if isinstance(value, str):
                        value = value.strip()
                    else:
                        value = ""
                    reason = "术语占位符校验失败"
                    if value and protected.is_intact(value):
                        restored = glossary.restore(value, protected.replacements).strip()
                        if restored and (validators is None or validators[original_index](restored)):
                            translated[original_index] = restored
                            accepted += 1
                            continue
                        reason = "结构或译文质量校验失败"
                        if sources is not None and (delta := number_fact_mismatch(sources[original_index], restored)):
                            reason = "数值或单位校验失败"
                            mismatches.append(delta)
                    if value and rejected is not None:
                        rejected[original_index] = reason
                    failures[reason if value else 'empty_item'] += 1
                    unresolved_indexes.append(original_index)
                pending_indexes = unresolved_indexes
            if failures:
                logger.warning("[ArticleTranslationService] batch=%d accepted=%d failure_reasons=%s number_mismatches=%s",
                               len(pending_batch), accepted, dict(failures), mismatches)
                if diagnostics is not None:
                    _merge_failures(diagnostics, failures, mismatches)
            if diagnostics is not None:
                key = "successful_calls" if accepted else "failed_calls"
                diagnostics[key] = diagnostics.get(key, 0) + 1
            if not pending_indexes:
                return translated

            if attempt + 1 < attempts and request_budget[0] > 0:
                self.sleep_func(1)

        if (
            not pending_indexes
            or attempts == 1
            or received_aligned_result
            or not received_result
            or len(pending_indexes) == 1
            or request_budget[0] <= 0
        ):
            return translated

        split_at = max(1, len(pending_indexes) // 2)
        for indexes in (pending_indexes[:split_at], pending_indexes[split_at:]):
            split_rejected = {}
            batch_result = self._translate_protected_batch(
                [protected_batch[index] for index in indexes],
                glossary=glossary,
                request_budget=request_budget,
                prompt_prefix=prompt_prefix,
                validators=[validators[index] for index in indexes] if validators is not None else None,
                rejected=split_rejected,
                attempts=attempts,
                diagnostics=diagnostics,
                sources=[sources[index] for index in indexes] if sources is not None else None,
                engine=active_engine,
            )
            if rejected is not None:
                rejected.update((indexes[index], reason) for index, reason in split_rejected.items())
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

    def repair_missing_blocks(self, article, *, reuse_only=False, diagnostics=None, previous_blocks=None, glossary=None):
        """只替换同源富文本中的漏译段，保留已有中文段和原始正文。"""
        source = loads_blocks(getattr(article, 'content_blocks', '') or '')
        previous = previous_blocks if previous_blocks is not None else loads_blocks(article.content_blocks_cn or '')
        gaps = list(_rich_translation_gaps(source, previous))
        if diagnostics is not None:
            diagnostics.update(gaps=sum(len(group[-1]) for group in gaps), reused=0, translated=0)
        if not gaps or not article_blocks_match_reference(source, reference_text=article.content or '',
                                                          reference_title=article.title or ''):
            return []

        pairs = {}
        for pair in loads_blocks(article.content_cn or ''):
            key = ' '.join((pair.get('original') or '').split())
            value = (pair.get('translated') or '').strip()
            if key and value:
                pairs.setdefault(key, set()).add(value)

        branch = resolve_article_game_version(article)
        glossary = glossary or self._glossary_for_article(article, branch=branch)
        items, scopes = block_text_items(source)
        scope_by_position = {}
        for (_, block, _), scope in zip(items, scopes):
            scope_by_position.setdefault(block, []).append(scope)
        result = list(previous)
        model_slots = 16
        for index, originals, soup, translations, positions in gaps:
            segments = [originals[pos] for pos in positions]
            texts = [segment.source for segment in segments]
            active_scopes = [scope_by_position[index][pos] for pos in positions]
            link_terms = linked_spell_terms(segments, branch,
                                            verify=self._use_active_talents and glossary.allows_current_spell_links)
            protected = protect_units(glossary, texts, active_scopes, branch=branch, link_terms=link_terms)
            validators = [lambda value, segment=segment, terms=terms, old=translations[pos].visible_text:
                          segment.accepts(value) and keeps_spell_link_terms(value, terms)
                          and _bluepost_translation_accepted(segment.source, value)
                          and not _retains_source_prose(segment.visible_text, value)
                          and all(value.count(part) >= count for part, count in Counter(_HAN_TEXT.findall(old)).items())
                          for pos, segment, terms in zip(positions, segments, link_terms)]
            approved, pending = {}, []
            for offset, segment in enumerate(segments):
                candidate = _saved_segment_translation(segment, pairs)
                if candidate and validators[offset](candidate) and _keeps_protected_terms(protected[offset], candidate):
                    approved[offset] = candidate
                    continue
                pending.append(offset)
            if diagnostics is not None:
                diagnostics['reused'] += len(approved)
            if pending and model_slots and not reuse_only and self.available():
                selected = pending[:model_slots]
                values, _ = self._translate_block_units(
                    [texts[i] for i in selected], [active_scopes[i] for i in selected],
                    [validators[i] for i in selected], glossary, branch, attempts=1, diagnostics=diagnostics,
                    link_terms=[link_terms[i] for i in selected],
                    prompt_prefix=(
                        '完整补译整段。保留原文的阿拉伯数字、数值和内联标签，英文时间和距离单位译为中文'
                        '（如 sec→秒、yd→码）。冠词 a/an 需要表达数量时用汉字“一”，不要新增阿拉伯数字 1。\n'
                    ),
                )
                translated = {i: value for i, value in zip(selected, values) if value}
                approved.update(translated)
                model_slots -= len(selected)
                if diagnostics is not None:
                    diagnostics['translated'] += len(translated)
            if approved:
                for offset, candidate in approved.items():
                    translations[positions[offset]].apply(candidate, soup)
                result[index] = {**previous[index], 'html': str(soup)}
        return result if result != previous else []

    def _needs_content_blocks_translation(self, source_blocks: List[Dict[str, Any]], translated_blocks: List[Dict[str, Any]]) -> bool:
        if not source_blocks:
            return False
        if not translated_blocks or len(translated_blocks) != len(source_blocks):
            return True
        source_plain = blocks_to_plain_text(source_blocks)
        translated_plain = blocks_to_plain_text(translated_blocks)
        source_text_len = len(source_plain)
        translated_text_len = len(translated_plain)
        if all(block.get("type") == "html" for block in source_blocks):
            if source_plain and not translated_plain:
                return True
            if source_text_len < 500:
                return False
            if translated_text_len < source_text_len * 0.18:
                return True
            letters = [char for char in translated_plain if char.isalpha()]
            return sum(char.isascii() for char in letters) > len(letters) * 0.35
        # 部分翻译检测：翻译文本长度应接近原文（至少 60%）
        if source_text_len >= 500 and translated_text_len < max(300, int(source_text_len * 0.6)):
            return True
        # 检查是否有未翻译的英文段落残留
        # 如果翻译后仍有大量英文（>30%字符是 ASCII），可能翻译不完整
        if source_text_len >= 1000:
            ascii_count = sum(1 for c in translated_plain if ord(c) < 128)
            if ascii_count > len(translated_plain) * 0.3:
                return True
        return False

    def _article_translation_state(self, article):
        """Read the same missing-field and block-quality state for all callers."""
        bluepost = getattr(article, "source", "") == "blizzard_tracker"
        needs_title = _title_needs_retranslation(
            getattr(article, "title", "") or "",
            getattr(article, "title_cn", "") or "",
            bluepost=bluepost,
        )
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
        needs_blocks_cn = bool(blocks_are_valid and (
            any(_rich_translation_gaps(blocks, translated_blocks))
            or self._needs_content_blocks_translation(blocks, translated_blocks)
            or (bluepost and _bluepost_has_untranslated_blocks(blocks, translated_blocks))
        ))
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
        bluepost = getattr(article, "source", "") == "blizzard_tracker"
        options = {"glossary": glossary, "branch": branch}
        if bluepost:
            options["bluepost"] = True

        if needs_title:
            try:
                title_cn = self.translate_title(article.title, **options)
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
                previous_blocks = loads_blocks(getattr(article, "content_blocks_cn", "") or "") if needs_blocks_cn else []
                targeted = bool(needs_blocks_cn and any(_rich_translation_gaps(blocks, previous_blocks)))
                new_blocks = []

                if needs_blocks_cn:
                    if targeted:
                        new_blocks = self.repair_missing_blocks(article)
                    elif bluepost:
                        new_blocks = self.translate_content_blocks(blocks, previous_blocks=previous_blocks, **options)
                    else:
                        new_blocks = self.translate_content_blocks(blocks, **options)
                    if new_blocks and getattr(article, "source", "") == "wowhead":
                        check_blocks(new_blocks, blocks)
                    if new_blocks and self._blocks_look_polluted(blocks, new_blocks):
                        logger.warning(
                            f"[{logger_prefix}] skip polluted content blocks translation for article_id={article_id} url={url}; engine_error={self.last_error}"
                        )
                        new_blocks = []

                # 优先从结构化富文译文直接派生旧版 content_cn，避免同一篇文章调两次大模型。
                if needs_content_cn and new_blocks and not targeted:
                    derived_cn = _legacy_pairs_from_blocks(blocks, new_blocks)
                    if derived_cn:
                        content_cn = derived_cn
                        article.content_cn = content_cn
                        update_fields.append("content_cn")

                if needs_content_cn and not (article.content_cn or "").strip():
                    content_cn = self.translate_content(article.content, **options)
                    if content_cn:
                        article.content_cn = content_cn
                        if "content_cn" not in update_fields:
                            update_fields.append("content_cn")
                    else:
                        logger.warning(
                            f"[{logger_prefix}] content translate returned empty for article_id={article_id} url={url}; engine_error={self.last_error}"
                        )

                if needs_blocks_cn:
                    if not new_blocks and content_cn and not targeted:
                        new_blocks = translate_blocks(blocks, content_cn)
                    if new_blocks and not previous_blocks and content_cn:
                        # 老 ID 可能晚于巡检水位才拿到正文。当场复用本次简版中的合格段，
                        # 富文引擎已经走过原有重试，补齐步骤本身不再调用模型。
                        recovered = self.repair_missing_blocks(article, reuse_only=True, previous_blocks=new_blocks,
                                                               glossary=glossary)
                        if recovered:
                            new_blocks = recovered
                    if new_blocks and getattr(article, "source", "") == "wowhead":
                        check_blocks(new_blocks, blocks)
                    if new_blocks and self._blocks_look_polluted(blocks, new_blocks):
                        logger.warning(
                            f"[{logger_prefix}] skip polluted content blocks translation for article_id={article_id} url={url}; engine_error={self.last_error}"
                        )
                        new_blocks = []
                    if new_blocks:
                        previous = getattr(article, "content_blocks_cn", "") or ""
                        complete = bluepost and not _bluepost_has_untranslated_blocks(blocks, new_blocks)
                        if (targeted or not bluepost or complete or not previous) and dumps_blocks(new_blocks) != previous:
                            article.content_blocks_cn = dumps_blocks(new_blocks)
                            update_fields.append("content_blocks_cn")
                        if complete and not targeted and loads_blocks(content_cn):
                            legacy = _legacy_pairs_from_blocks(blocks, new_blocks)
                            if legacy and legacy != content_cn:
                                article.content_cn = legacy
                                if "content_cn" not in update_fields:
                                    update_fields.append("content_cn")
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

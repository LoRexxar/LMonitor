"""翻译 12.2 预览文本，官方同构建文字优先，结构和数值由本地校验。"""
from collections import Counter
from dataclasses import dataclass
import hashlib
import re

from botend.services.class_guide_translation_cache import GuideTranslationCache
from botend.services.download_checkpoint import encoded
from botend.services.wow_news_glossary_service import ProtectedText, WowNewsGlossary, has_wowterm_placeholder


CJK = re.compile(r'[\u3400-\u9fff]+')
LATIN = re.compile(r'[A-Za-z]+')
MARKUP = (r'<[^>]+>|https?://[^\s<>]+|\[\[[^\n]+?\]\]|'
          r'(?:\[\d+\])+[%％]?|（(?:动态数值|随战斗条件变化)）|'
          r'\|(?:H[^|]+\|h\[?|T[^|]+\|t|A[^|]+\|a|c[0-9a-fA-F]{8}|cn[A-Za-z_]+:|r|n)|\]?\|h|&(?:#[0-9]+|[A-Za-z]+);')
VARIABLE = r'\$\{[^{}]+\}|\$\[[!\d,\s]*|\$\]|\$\??[\w@.]+(?:;)?|\$[<>=*/+-]'
NUMBER = r'[+\-−]?\d+(?:[.,]\d+)*(?:-[Xx][Ll](?![A-Za-z0-9_]))?[%％]?'
INVARIANT = re.compile(f'{MARKUP}|{VARIABLE}|{NUMBER}')
STRUCTURE = re.compile(f'{MARKUP}|{VARIABLE}')
PROTECTED = re.compile(f'{INVARIANT.pattern}|{CJK.pattern}')
TOKEN = re.compile(r'⟦WOWTERM_8\d{5}⟧')
ABBREVIATIONS = {'pvp', 'pve', 'ptr', 'aoe', 'dps', 'npc', 'id', 'xl'}
ROMAN_NUMERALS = {'I', 'II', 'III', 'IV', 'V', 'VI', 'VII', 'VIII', 'IX', 'X'}
SINGLE_RETRY_LIMIT = 80
SINGLE_RETRY_PROMPT = (
    '上一轮未通过 PTR 文本校验。只重译这一项，完整翻译名称或说明。'
    '逐字保留每个术语、数值、链接及变量占位符，次数和相对顺序与输入一致。'
    '只返回一个含单个中文字符串的 JSON 数组。\n'
)


def needs_translation(text):
    words = LATIN.findall(STRUCTURE.sub(' ', text or ''))
    return bool(words) and (not CJK.search(text) or any(
        word.lower() not in ABBREVIATIONS and word not in ROMAN_NUMERALS for word in words
    ))


def official_text(text):
    return bool(text and CJK.search(text) and not needs_translation(text))


def faithful(source, result):
    return (official_text(result) and not TOKEN.search(result) and not has_wowterm_placeholder(result)
            and STRUCTURE.findall(source) == STRUCTURE.findall(result)
            and Counter(INVARIANT.findall(source)) == Counter(INVARIANT.findall(result)))


@dataclass
class PendingText:
    source: str
    packed: ProtectedText
    restore_tokens: dict
    cache: GuideTranslationCache


class PreviewTranslator:
    def __init__(self, glossary, machine_terms=()):
        self.glossary = glossary
        self.machine_terms = set(machine_terms)
        self.pending = {}
        self.results = {}

    def queue(self, source):
        if source in self.results or source in self.pending:
            return
        tokens = {}

        def protect(match):
            token = f'⟦WOWTERM_{800000 + len(tokens)}⟧'
            tokens[token] = match[0]
            return token

        protected = self.glossary.protect(PROTECTED.sub(protect, source))
        key = hashlib.sha256(encoded(['ptr-preview-text-v1', source, protected.text, protected.replacements])).hexdigest()
        cache = GuideTranslationCache(key, source, protected, markup=False)
        cached = cache.get()
        if cached and faithful(source, cached):
            self.results[source] = (cached, 'machine')
            return
        if not LATIN.search(TOKEN.sub('', re.sub(r'⟦WOWTERM_\d+⟧', '', protected.text))):
            expanded = self.glossary.restore(protected.text, protected.replacements)
            expanded = TOKEN.sub(lambda match: tokens[match[0]], expanded)
            if faithful(source, expanded):
                origin = 'machine' if self.machine_terms.intersection(protected.replacements.values()) else 'official_terms'
                self.results[source] = (expanded, origin)
                return
        self.pending[source] = PendingText(source, protected, tokens, cache)

    def _accept(self, entry, answer):
        if not answer or Counter(TOKEN.findall(answer)) != Counter(entry.restore_tokens.keys()):
            return
        result = TOKEN.sub(lambda match: entry.restore_tokens[match[0]], answer)
        if faithful(entry.source, result):
            cached = entry.cache.store(result)
            if not faithful(entry.source, cached):
                raise ValueError('同源翻译缓存与 PTR 原文标记不一致')
            self.results[entry.source] = (cached, 'machine')

    def generate(self, service, progress):
        pending = [entry for entry in self.pending.values() if entry.source not in self.results]
        if not pending:
            return
        if not service.available():
            raise ValueError('翻译服务不可用；已缓存结果可在服务恢复后继续复用')
        offset = 0
        while offset < len(pending):
            end, size = offset, 0
            while end < len(pending) and end - offset < 18:
                length = len(pending[end].packed.text)
                if end > offset and size + length > 4500:
                    break
                end, size = end + 1, size + length
            batch = pending[offset:end]
            translated = service._translate_protected_batch([entry.packed for entry in batch], glossary=self.glossary)
            for entry, answer in zip(batch, translated, strict=True):
                self._accept(entry, answer)
            progress(f'PTR 文本翻译 {end}/{len(pending)}')
            offset = end
        for round_number in (1, 2):
            unresolved = [entry for entry in pending if entry.source not in self.results]
            if not unresolved:
                break
            retries = unresolved[:SINGLE_RETRY_LIMIT]
            for entry in retries:
                answer, = service._translate_protected_batch(
                    [entry.packed], glossary=self.glossary, request_budget=[1], prompt_prefix=SINGLE_RETRY_PROMPT,
                )
                self._accept(entry, answer)
            recovered = sum(entry.source in self.results for entry in retries)
            progress(f'PTR 第 {round_number} 轮逐条重试 {recovered}/{len(retries)} 条通过，{len(unresolved) - recovered} 条仍待补')


def build_glossary(pairs, learned=()):
    return WowNewsGlossary.prioritized(WowNewsGlossary.from_trusted_pairs(pairs),
                                       WowNewsGlossary.from_trusted_pairs(learned),
                                       WowNewsGlossary.from_builtin_terms())

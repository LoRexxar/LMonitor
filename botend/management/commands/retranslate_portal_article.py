import json
import re
from collections import Counter

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from botend.services.wowhead_source import check_blocks
from botend.models import WowArticle
from botend.services.article_content_service import (
    blocks_to_plain_text, dumps_blocks, loads_blocks, normalize_wowhead_html_fragment,
)
from botend.services.article_translation_service import (
    ArticleTranslationService, FallbackTranslationEngine, _bluepost_has_untranslated_blocks,
)
from botend.services.wow_news_glossary_service import article_tooltip_branch, resolve_article_game_version


_CONTENT_FIELDS = ("content", "content_blocks", "content_cn", "content_blocks_cn")
_LONG_ENGLISH = re.compile(r"\b[A-Za-z]{4,}\b")


def _english_count(blocks, legacy):
    if blocks:
        return len(_LONG_ENGLISH.findall(blocks_to_plain_text(blocks)))
    return sum(len(_LONG_ENGLISH.findall(str(pair.get("translated") or ""))) for pair in loads_blocks(legacy))


def _legacy_pairs(source, translated):
    return json.dumps([
        {"original": original, "translated": blocks_to_plain_text([result])}
        for block, result in zip(source, translated)
        if (original := blocks_to_plain_text([block]))
    ], ensure_ascii=False)


class Command(BaseCommand):
    help = "规范化指定文章正文并重译现有结构化内容。"

    def add_arguments(self, parser):
        parser.add_argument("--ids", required=True, help="逗号分隔的文章 ID。")
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--normalize-only", action="store_true", help="仅保存 Wowhead 原文的规范化结果，跳过翻译。")
        mode.add_argument("--recover-saved-translations", action="store_true", help="仅用已验证的简版旧译补齐同源富文段，不调用模型。")
        mode.add_argument("--repair-missing", action="store_true", help="只补同源富文中仍残留原文的段落。")
        parser.add_argument("--dry-run", action="store_true", help="打印预览，跳过文章写入。")
        parser.add_argument("--no-tooltip-fetch", action="store_true", help="仅用本地缓存和快照填充内嵌提示卡。")
        parser.add_argument("--refetch", action="store_true", help="先从原文重新抓取并解析 Wowhead 结构化正文（含视频预览、图片转存与内嵌提示卡），再执行规范化或重译。")

    def handle(self, *args, **options):
        try:
            ids = list(dict.fromkeys(int(item.strip()) for item in options["ids"].split(",")))
        except ValueError as exc:
            raise CommandError("--ids 需要逗号分隔的文章整数 ID。") from exc
        articles = WowArticle.objects.in_bulk(ids)
        missing = [str(ident) for ident in ids if ident not in articles]
        if missing:
            raise CommandError(f"找不到文章 {'、'.join(missing)}。")

        recover = options['recover_saved_translations']
        if recover:
            service = ArticleTranslationService(engine=FallbackTranslationEngine(engines=[]))
        else:
            service = None if options["normalize_only"] else ArticleTranslationService()
        if service is not None and not recover and not service.available():
            raise CommandError("当前没有可用的文章翻译引擎。")
        for ident in ids:
            if recover or options['repair_missing']:
                self._repair_missing(articles[ident], service=service, dry_run=options['dry_run'], reuse_only=recover)
                continue
            self._process(articles[ident], service=service, dry_run=options["dry_run"],
                          tooltip_fetcher=False if options["no_tooltip_fetch"] else None,
                          refetch=options["refetch"])

    def _repair_missing(self, article, *, service, dry_run, reuse_only):
        fields = (*_CONTENT_FIELDS, 'source', 'title', 'url', 'blizzard_topic_id')
        previous = {field: getattr(article, field) for field in fields}
        diagnostics = {}
        repaired = service.repair_missing_blocks(article, reuse_only=reuse_only, diagnostics=diagnostics)
        if repaired and not dry_run:
            with transaction.atomic():
                current = WowArticle.objects.select_for_update().filter(pk=article.pk).values(*fields).get()
                if current != previous:
                    raise CommandError(f'文章 #{article.pk} 在补译期间已有正文更新，请重试。')
                article.content_blocks_cn = dumps_blocks(repaired)
                article.save(update_fields=['content_blocks_cn'])
        reused = diagnostics['reused']
        translated = diagnostics['translated']
        self.stdout.write(f"文章 #{article.pk} {'预览' if dry_run else '执行'}，漏译候选 {diagnostics['gaps']} 段，"
                          f"可验证复用 {reused} 段，新增译文 {translated} 段，尚待补译 {diagnostics['gaps'] - reused - translated} 段。")

    def _refetch_wowhead_blocks(self, article):
        from botend.controller.plugins.wow.wowheadMonitor import wowheadMonitor
        from botend.models import MonitorTask
        from utils.LReq import LReq

        task = MonitorTask.objects.filter(name="wowheadMonitor").first()
        req = LReq(is_chrome=False)
        try:
            if task is not None:
                req.set_current_task(task)
            monitor = wowheadMonitor(req, task)
            fetched = monitor._fetch_article_blocks(
                article.url or "",
                reference_text=article.content or article.description or "",
                reference_title=article.title or "",
                allow_plain_fallback=False,
            )
            if not fetched and monitor.body_rejection:
                raise CommandError(f"文章 #{article.pk} 重抓拒绝。{monitor.body_rejection}")
            return fetched
        finally:
            req.set_current_task(None)

    def _process(self, article, *, service, dry_run, tooltip_fetcher=None, refetch=False):
        old = {field: getattr(article, field) for field in _CONTENT_FIELDS}
        values = {}
        stats = Counter()
        blocks = loads_blocks(article.content_blocks)
        if refetch and article.source == "wowhead" and article.url:
            fetched_blocks = self._refetch_wowhead_blocks(article)
            if not fetched_blocks:
                raise CommandError(f"文章 #{article.pk} 原文重抓失败或正文未通过完整性校验，原数据已保留。")
            try:
                check_blocks(fetched_blocks, blocks, fetching=True)
            except ValueError as exc:
                raise CommandError(f"重抓拒绝，保留原文和译文。{exc}") from exc
            blocks = fetched_blocks
            values.update(content_blocks=dumps_blocks(blocks), content=blocks_to_plain_text(blocks))
        elif article.source == "wowhead" and blocks:
            branch = resolve_article_game_version(article) or article_tooltip_branch(article)
            blocks = [
                {**block, "html": normalize_wowhead_html_fragment(
                    block["html"], base_url=article.url or "", stats=stats,
                    materialize_tooltips=True, branch=branch, fetcher=tooltip_fetcher,
                )} if block.get("type") == "html" and block.get("html") else block
                for block in blocks
            ]
            values.update(content_blocks=dumps_blocks(blocks), content=blocks_to_plain_text(blocks))
        old_english = _english_count(loads_blocks(article.content_blocks_cn), article.content_cn)
        new_english = old_english
        translation_notes = ""
        if service is not None:
            if not blocks:
                raise CommandError(f"文章 #{article.pk} 没有可重译的结构化正文。")
            for field, value in values.items():
                setattr(article, field, value)
            branch = resolve_article_game_version(article)
            glossary = service._glossary_for_article(article, branch=branch)
            bluepost = article.source == "blizzard_tracker"
            options = {}
            diagnostics = {}
            if bluepost:
                options = {"previous_blocks": loads_blocks(old["content_blocks_cn"]), "diagnostics": diagnostics}
            translated = service.translate_content_blocks(blocks, glossary=glossary, branch=branch, bluepost=bluepost,
                                                          **options)
            if bluepost:
                unresolved = diagnostics.get("unresolved") or {}
                success = diagnostics.get('successful_calls', 0)
                failed = diagnostics.get('failed_calls', 0)
                translation_notes = (f" 调用 {success + failed} 次，其中 {success} 次返回有效译段、{failed} 次无有效译段。"
                                     f"保留旧译 {diagnostics.get('reused', 0)} 段，新增 {diagnostics.get('translated', 0)} 段。")
                if unresolved:
                    details = "、".join(f"第 {block} 块第 {position} 段{reason}"
                                       for (block, position), reason in list(unresolved.items())[:10])
                    raise CommandError(f"文章 #{article.pk} 有 {len(unresolved)} 段未通过重译。{details}。"
                                       f"{translation_notes.strip()} 原文和原译文已保留。")
            if article.source == "wowhead":
                try:
                    check_blocks(translated, blocks)
                except ValueError as exc:
                    raise CommandError(f"重译拒绝，保留原文和译文。{exc}") from exc
            if len(translated) != len(blocks):
                reason = "翻译服务未返回可对齐的正文块"
            elif blocks_to_plain_text(translated) == blocks_to_plain_text(blocks):
                reason = "候选正文没有译文变化"
            elif ((bluepost and _bluepost_has_untranslated_blocks(blocks, translated))
                  or service._blocks_look_polluted(blocks, translated)):
                reason = "候选正文未通过质量检查"
            else:
                reason = ""
            if reason:
                raise CommandError(f"文章 #{article.pk} 未生成可用译文。{reason}。{translation_notes.strip()} 原文和原译文已保留。")
            values.update(content_blocks_cn=dumps_blocks(translated), content_cn=_legacy_pairs(blocks, translated))
            new_english = _english_count(translated, "")

        changed = [field for field, value in values.items() if old[field] != value]
        if changed and not dry_run:
            with transaction.atomic():
                current = WowArticle.objects.select_for_update().get(pk=article.pk)
                if any(getattr(current, field) != value for field, value in old.items()):
                    raise CommandError(f"文章 #{article.pk} 在重译期间已有正文更新，请重试。")
                for field in changed:
                    setattr(current, field, values[field])
                current.save(update_fields=changed)
        status = "预览" if dry_run else "已保存" if changed else "无需更新"
        self.stdout.write(
            f"文章 #{article.pk} {status}。职业标题 {stats['class_headings']} 处，"
            f"列表游离节点 {stats['list_nodes']} 处，反斜杠 {stats['backslashes']} 个，"
            f"Diff 公共边界 {stats['diff_pairs']} 组，内嵌提示卡 {stats['inline_tooltips']} 处，"
            f"译文残留长英文词 {old_english} → {new_english}。{translation_notes}"
        )

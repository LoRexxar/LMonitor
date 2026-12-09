from django.core.management.base import BaseCommand, CommandError

from botend.controller.plugins.wow.WagoSkillDiffMonitor import WagoDiffUnavailable, WagoSkillDiffMonitor
from botend.models import WowSkillDiffReport


class Command(BaseCommand):
    help = '使用原构建区间重建职业技能改动报告。'

    def add_arguments(self, parser):
        selection = parser.add_mutually_exclusive_group(required=True)
        selection.add_argument('--ids', help='逗号分隔的报告 ID。')
        selection.add_argument('--latest', type=int, metavar='N', help='重建最近生成的 N 份报告。')
        parser.add_argument('--no-ai', action='store_true', help='生成报告时不调用翻译模型。')

    def handle(self, *args, **options):
        if options['ids'] is not None:
            try:
                ids = list(dict.fromkeys(int(value.strip()) for value in options['ids'].split(',')))
            except ValueError as exc:
                raise CommandError('--ids 需要逗号分隔的整数。') from exc
            indexed = WowSkillDiffReport.objects.in_bulk(ids)
            missing = [str(ident) for ident in ids if ident not in indexed]
            if missing:
                raise CommandError(f'找不到报告 {"、".join(missing)}。')
            reports = [indexed[ident] for ident in ids]
        else:
            count = options['latest']
            if count < 1:
                raise CommandError('--latest 必须大于零。')
            reports = list(WowSkillDiffReport.objects.order_by('-created_at', '-pk')[:count])
        if not reports:
            raise CommandError('没有可重建的报告。')

        for report in reports:
            monitor = WagoSkillDiffMonitor(None, None)
            monitor.locale = report.locale
            try:
                result = monitor._generate_report(
                    report.branch, report.from_build, report.to_build,
                    display_from_build=report.display_from_build, display_to_build=report.display_to_build,
                    allow_ai_translate=not options['no_ai'], update_snapshots=False,
                )
            except WagoDiffUnavailable as exc:
                raise CommandError(f'报告 #{report.pk} 重建失败。{exc}') from exc
            if not result or result.get('diff_unavailable') or not result.get('content_html_path'):
                raise CommandError(f'报告 #{report.pk} 重建失败。{(result or {}).get("error") or "上游未返回可用差分。"}')
            old_spells, old_classes = report.spell_count, report.class_count
            fields = ('content_html_path', 'content_md', 'changed_tables_json', 'class_count', 'spell_count')
            for field in fields:
                setattr(report, field, result[field])
            report.save(update_fields=[*fields, 'updated_at'])
            self.stdout.write(self.style.SUCCESS(
                f'报告 #{report.pk} 已重建。核心改动 {old_spells} → {report.spell_count}，'
                f'涉及职业 {old_classes} → {report.class_count}，新版包含职业套装 {result["tier_count"]} 项、'
                f'PvP {result["pvp_count"]} 项、底层折叠 {result["minor_count"]} 项。'
            ))

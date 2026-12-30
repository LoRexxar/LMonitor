"""保留旧命令名称，避免旧脚本误投。"""
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    def handle(self, **options):
        raise CommandError('单报告切换入口已关闭，请使用方案管理')

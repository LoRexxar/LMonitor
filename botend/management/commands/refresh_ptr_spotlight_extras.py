from django.core.management.base import BaseCommand

from botend.services.ptr_spotlight_extras import refresh_ptr_spotlight_extras


class Command(BaseCommand):
    help = '刷新首页测试服开发笔记与日程快照。'

    def add_arguments(self, parser):
        parser.add_argument('--force', action='store_true', help='立即刷新，跳过轮询间隔。')
        parser.add_argument('--no-ai', action='store_true', help='仅用脚本和已缓存的解析结果。')

    def handle(self, *args, **options):
        published = refresh_ptr_spotlight_extras(poll=not options['force'], allow_ai=not options['no_ai'])
        self.stdout.write('测试服专区快照已发布。' if published else '测试服专区快照本次未更新。')

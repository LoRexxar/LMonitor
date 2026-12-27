"""显式管理 PTR 71601 本批正式重算。"""
import json

from django.core.management.base import BaseCommand, CommandError
from django.core.exceptions import ObjectDoesNotExist

from botend.services.simc_release_71601 import execute


class Command(BaseCommand):
    help = '预演、创建、验收或回退 PTR 71601 批次。默认只读。'

    def add_arguments(self, parser):
        parser.add_argument('action', nargs='?', default='preview',
                            choices=['precheck', 'preview', 'verify', 'queue', 'retry', 'status', 'publish', 'rollback'])
        parser.add_argument('--user-id', type=int)
        parser.add_argument('--binary', help='13 号执行节点实测 SHA256')

    def handle(self, action, user_id, binary, **options):
        try:
            result = execute(action, user_id, binary)
        except (ValueError, ObjectDoesNotExist) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result, ensure_ascii=False))

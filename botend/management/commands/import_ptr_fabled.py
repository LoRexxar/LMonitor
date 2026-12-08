import json

from django.core.management.base import BaseCommand, CommandError

from botend.services.ptr_fabled import PACKAGE_PATH
from botend.services.ptr_fabled_import import ingest


class Command(BaseCommand):
    help = '预检已核验的 PTR 异闻装备包，提供预检令牌后追加到当前批次。'

    def add_arguments(self, parser):
        parser.add_argument('package', nargs='?', default=str(PACKAGE_PATH))
        parser.add_argument('--apply-before')

    def handle(self, *args, **options):
        try:
            receipt = ingest(options['package'], options['apply_before'])
        except (ValueError, KeyError, TypeError, OSError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(receipt))

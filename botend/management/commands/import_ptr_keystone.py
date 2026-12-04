import json
from django.core.management.base import BaseCommand, CommandError
from botend.services.ptr_keystone_import import ingest


class Command(BaseCommand):
    help = 'Preflight a reviewed standalone PTR keystone package (insert-only).'

    def add_arguments(self, parser):
        parser.add_argument('package')
        parser.add_argument('--apply-before')

    def handle(self, *args, **opts):
        try:
            receipt = ingest(opts['package'], opts['apply_before'])
        except (ValueError, KeyError, TypeError, OSError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(receipt))

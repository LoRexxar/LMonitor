"""Synchronize per-spec default talent Entry IDs from an exact-build DB2 dump."""
from botend.services.talent_source_retention import protect_sources
import csv
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from botend.constants.wow import SPEC_IDENTITY_MAP
from botend.models import WowTalentNodeMetadata, WowTalentVersion
from botend.wow.talents.grants import (
    DB2_GRANT_TABLES, PTR_VISIBILITY_REVISION, derive_granted_entries, derive_hidden_spec_nodes,
)
from botend.wow.talents.metadata import AUTHORITATIVE_TALENT_SOURCES


class Command(BaseCommand):
    help = '按同 build 的 TraitCond 同步职业树赠点与 PTR 专精可见性，默认只读预览'

    def add_arguments(self, parser):
        parser.add_argument('--version-key', required=True)
        parser.add_argument('--build', required=True)
        parser.add_argument('--dump-dir', required=True)
        parser.add_argument('--apply', action='store_true')

    @protect_sources
    def handle(self, *args, **options):
        build = options['build'].strip()
        version = WowTalentVersion.objects.get(key=options['version_key'])
        if not build or version.current_build != build:
            raise CommandError(f'目标版本 build={version.current_build!r} 与 DB2 build={build!r} 不一致')
        dump_dir = Path(options['dump_dir'])
        # A dump under a different build directory must not be silently applied.
        if dump_dir.name not in (build, 'current'):
            from botend.services.talent_source_retention import managed_source_matches
            if not managed_source_matches(dump_dir, version.branch, build):
                raise CommandError('DB2 目录须匹配 --build，或具有同分支同构建的受管来源清单')
        tables = {}
        for name in DB2_GRANT_TABLES:
            path = dump_dir / (name + '.csv')
            if not path.is_file():
                raise CommandError(f'缺少 DB2 表 {path}')
            with path.open(newline='', encoding='utf-8-sig') as stream:
                tables[name] = list(csv.DictReader(stream))
            if not tables[name]:
                raise CommandError(f'DB2 表为空: {path}')
        rows = list(WowTalentNodeMetadata.objects.filter(
            talent_version=version, tree_type__in=('class', 'hero') if version.branch == 'ptr' else ('class',),
            source__in=AUTHORITATIVE_TALENT_SOURCES,
        ).values('class_name', 'spec_name', 'tree_type', 'talent_id', 'node_id'))
        try:
            hidden = derive_hidden_spec_nodes(tables, rows) if version.branch == 'ptr' else None
            class_rows = (row for row in rows if row['tree_type'] == 'class')
            specs = derive_granted_entries(tables, class_rows, hidden_by_spec=hidden)
        except (KeyError, ValueError, TypeError) as exc:
            raise CommandError(f'DB2 职业树条件不可用: {exc}') from exc
        identities = {str(spec_id) for spec_id in SPEC_IDENTITY_MAP}
        if set(specs) != identities:
            raise CommandError(f'赠送专精覆盖不完整：缺失 {sorted(identities - set(specs))}，未知 {sorted(set(specs) - identities)}')
        snapshot = {'build': build, 'specs': specs}
        if hidden is not None:
            snapshot['hidden_spec_nodes'] = hidden
            snapshot['visibility_revision'] = PTR_VISIBILITY_REVISION
            self.stdout.write(f'PTR 可见性版本={PTR_VISIBILITY_REVISION} 隐藏节点关系={sum(map(len, hidden.values()))}')
        total = sum(map(len, specs.values()))
        self.stdout.write(f'预检通过：build={build} 专精={len(specs)} Entry关系={total} 防战={specs.get("73")}')
        if not options['apply']:
            self.stdout.write('只读预览；需 --apply 才写入。')
            return
        with transaction.atomic():
            locked = WowTalentVersion.objects.select_for_update().get(pk=version.pk)
            if locked.current_build != build:
                raise CommandError('版本 build 在预检期间发生变化，拒绝写入')
            if locked.granted_entries_json != snapshot:
                locked.granted_entries_json = snapshot
                locked.save(update_fields=['granted_entries_json'])
        self.stdout.write(self.style.SUCCESS('版本行职业树条件已同步，请回查 API。'))

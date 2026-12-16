"""副本报告读图、来源隔离和离线发布。"""
import hashlib
from io import BytesIO, StringIO
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.template.loader import render_to_string
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from PIL import Image

from botend.models import PtrAtlasAsset, PtrAtlasBuild, PtrAtlasDungeon, WowInstanceChangeReport, WowInstanceIcon, WowSpellSnapshot
from botend.services import wow_instance_change_icons as icons

BUILD = '12.2.0.71509'
OLD = '12.2.0.71371'


def image():
    out = BytesIO()
    Image.new('RGB', (32, 32), 'purple').save(out, 'WEBP')
    return out.getvalue()


class InstanceIconTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        override = self.settings(BASE_DIR=self.root)
        override.enable()
        self.addCleanup(override.disable)
        icons._atlas.cache_clear()
        self.addCleanup(icons._atlas.cache_clear)
        self.spells(BUILD, '1315510,1394892,0\n42,777,0\n')
        self.csv(BUILD, 'JournalEncounterCreature', 'zhCN',
                 'JournalEncounterID,OrderIndex,CreatureDisplayInfoID,FileDataID\n'
                 '2914,1,100,999\n2914,0,142581,8471849\n2915,0,123,0\n')

    def spells(self, build, data):
        self.csv(build, 'SpellMisc', 'enUS', 'SpellID,SpellIconFileDataID,DifficultyID\n' + data)

    def csv(self, build, table, locale, data):
        source = icons.source('wowxptr', build).source
        source.directory.mkdir(parents=True, exist_ok=True)
        path = source.directory / (table + ('.enUS' if locale == 'enUS' else '') + '.csv')
        path.write_bytes(data.encode())
        path.with_suffix('.csv.manifest.json').write_text(json.dumps({
            'identity': source.identity(table, locale), 'sha256': hashlib.sha256(data.encode()).hexdigest(),
        }), encoding='utf-8')

    def unit(self):
        return {'kind': 'boss', 'id': 2914, 'name': '莫诺克', 'spells': [
            {'id': 1315510, 'name': '技能', 'records': [{'build': BUILD, 'spell_id': 42}]}]}

    def test_exact_file_reuses_other_spell_atlas_and_static_in_constant_queries(self):
        self.spells(OLD, '1315510,136194,0\n99,1394892,0\n')
        asset = PtrAtlasAsset.objects.create(digest='b' * 64, media_type='image/webp', content=image())
        build = PtrAtlasBuild.objects.create(version=OLD, zone_id=1, released_at=timezone.now())
        PtrAtlasDungeon.objects.create(build=build, map_id=1, encounter_id=1, name='副本',
            client_data={'spells': {'1315510': {'icon': 'a' * 64}, '99': {'icon': asset.pk}}})
        units = [self.unit() for _ in range(40)]
        for i, unit in enumerate(units):
            unit['spells'][0]['records'].append({'build': BUILD, 'spell_id': 500 + i})
        with patch.object(icons, 'section_icon_urls', return_value={777: '/ok', 8471849: '/boss'}), \
                patch('requests.Session.request', side_effect=AssertionError('禁止外网')), \
                CaptureQueriesContext(connection) as queries:
            icons.decorate('wowxptr', units)
        self.assertLessEqual(len(queries), 5)
        self.assertEqual(units[0]['portrait'], '/boss')
        self.assertIn(asset.pk, units[-1]['spells'][0]['icon'])
        self.assertEqual(self.client.get(units[0]['spells'][0]['icon']).content, image())
        html = render_to_string('portal/_wow_instance_chunk.html', {'section': {'units': units}})
        self.assertEqual(html.count('loading="lazy"'), 80)
        self.assertNotIn('关联法术', html)
        html = render_to_string('portal/_wow_instance_chunk.html', {'section': {'units': units}, 'verify': True})
        self.assertEqual(html.count('loading="lazy"'), 120)
        self.assertIn('src="/ok"', html)

    def test_known_fdid_never_uses_stale_spell_or_companion(self):
        WowInstanceIcon.objects.create(branch='wowxptr', build=OLD, kind='spell', entity_id=1315510, file_id=136194)
        for branch, build, sid in [('wow', BUILD, 5), ('wowxptr', '12.1.0.71000', 6),
                                   ('wowxptr', OLD, 1315510), ('wowxptr', OLD, 7)]:
            WowSpellSnapshot.objects.create(branch=branch, snapshot_build=build, spell_id=sid, icon='old')
        keys = {('spell', sid) for sid in (5, 6, 7, 1315510)} | {('boss', 2915), ('trash', 2914)}
        with patch.object(icons, 'section_icon_urls', return_value={136194: '/wrong', 999: '/wrong', 123: '/wrong'}), \
                patch.object(icons, 'wow_icon_oss_url', return_value='/same-branch'):
            urls = icons.resolve('wowxptr', BUILD, keys)
        self.assertEqual({k: v for k, v in urls.items() if v}, {('spell', 7): '/same-branch'})

    def test_published_filename_same_major_and_report_build_precedence(self):
        icons.WowTalentVersion.objects.create(branch='ptr', key='test-version', current_build=OLD,
                                             is_active=True, source_dir=str(self.root))
        (self.root / 'file_data_icon_cache.csv').write_text(
            'FileDataID,IconName\n1394892,spell_new\n136194,spell_old\n', encoding='utf-8')
        self.spells(OLD, '1315510,136194,0\n')
        unit = self.unit()
        unit['spells'][0]['records'][0]['build'] = OLD
        with patch.object(icons, 'section_icon_urls', return_value={}), \
                patch.object(icons, 'wow_icon_oss_url', return_value='/released') as published:
            icons.decorate('wowxptr', [unit], BUILD)
        published.assert_called_once_with('spell_new')
        self.assertEqual(unit['spells'][0]['icon'], '/released')

    def test_online_skips_redirect_and_continues_with_valid_assets(self):
        report = WowInstanceChangeReport.objects.create(
            branch='wowxptr', channel='build', source_id=88, status='published',
            document={'coordinate': {'to_build': BUILD}, 'instances': [{'units': [self.unit()]}]})
        with patch.object(icons, 'section_icon_urls', return_value={}), \
                patch('botend.management.commands.publish_instance_icons.http_session') as session:
            get = session.return_value.__enter__.return_value.get
            response = get.return_value.__enter__.return_value
            response.iter_content.return_value = [image()]

            def download(url, **kwargs):
                self.assertFalse(kwargs['allow_redirects'])
                self.assertEqual(kwargs['params'], {'version': BUILD})
                response.status_code = 302 if url.endswith('/777') else 200
                return get.return_value

            get.side_effect = download
            errors = StringIO()
            call_command('publish_instance_icons', '--report-id', str(report.pk), '--apply',
                         stdout=StringIO(), stderr=errors)
            self.assertIn('HTTP 302', errors.getvalue())
            self.assertEqual(get.call_count, 3)
            self.assertEqual(WowInstanceIcon.objects.filter(asset__isnull=False).count(), 2)
            self.assertIsNone(WowInstanceIcon.objects.get(file_id=777).asset_id)
            self.assertEqual(PtrAtlasAsset.objects.count(), 1)

    def test_preview_apply_retry_and_missing_files(self):
        report = WowInstanceChangeReport.objects.create(
            branch='wowxptr', channel='build', source_id=88, status='published',
            document={'coordinate': {'to_build': BUILD}, 'instances': [{'units': [self.unit()]}]})
        (self.root / '1394892.webp').write_bytes(image())
        (self.root / '8471849.webp').write_bytes(b'not an image')
        args = ['publish_instance_icons', '--report-id', str(report.pk), '--asset-dir', str(self.root), '--offline']
        with patch.object(icons, 'section_icon_urls', return_value={}), patch('requests.Session.request') as network:
            call_command(*args, '--dry-run', stdout=StringIO())
            self.assertFalse(WowInstanceIcon.objects.exists())
            self.assertFalse(PtrAtlasAsset.objects.exists())
            call_command(*args, '--apply', stdout=StringIO())
            self.assertEqual(PtrAtlasAsset.objects.count(), 1)
            boss = WowInstanceIcon.objects.get(kind='boss')
            self.assertEqual(boss.file_id, 8471849)
            self.assertIsNone(boss.asset_id)
            out = StringIO()
            call_command(*args, '--apply', stdout=out)
            self.assertIn('索引变更 0', out.getvalue())
            (self.root / '8471849.webp').write_bytes(image())
            call_command('publish_instance_icons', '--all-recent', '--offline', '--apply',
                         '--asset-dir', str(self.root), stdout=StringIO())
            boss.refresh_from_db()
            self.assertTrue(boss.asset_id)
            network.assert_not_called()
            with patch.object(icons, 'table', side_effect=AssertionError('已有索引')):
                units = [self.unit()]
                icons.decorate('wowxptr', units)
            self.assertTrue(units[0]['portrait'])
            self.assertFalse(units[0]['spells'][0]['records'][0]['icon'])
            self.assertEqual(WowInstanceChangeReport.objects.get().document, report.document)

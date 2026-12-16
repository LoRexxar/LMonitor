"""阅读、核查、离线资料和翻译缓存的整链回归。"""
import hashlib
from io import StringIO
import json
from pathlib import Path
import sqlite3
import tempfile
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from botend.models import WowInstanceChangeReport, WowInstanceSpellText, WowSpellSnapshot, WowWagoBuildEvent
from botend.services import wow_instance_spell_text as text
from botend.services.wow_instance_change_icons import source
from botend.services.wow_instance_changes import build_projection
from botend.tests.test_wow_instance_changes import Source, journal, row

BUILD = '12.2.0.71509'
OLD = '12.2.0.71371'
BRANCH = 'wowxptr'


class InstanceTextTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        override = self.settings(BASE_DIR=self.root)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(text._atlas_data.cache_clear)
        event = WowWagoBuildEvent.objects.create(branch=BRANCH, locale='enUS', from_build=OLD,
            to_build=BUILD, status='no_class_change', changed_tables_json='["SpellEffect"]')
        db2 = Source(journal())
        db2.names = lambda ids: {104: 'Charged Echo'}
        document = build_projection(event, lambda *_: db2, ['SpellEffect'],
                                    lambda *args: [row(600, SpellID=104, EffectBasePointsF=111, Action='added')])
        spell = document['instances'][0]['units'][0]['spells'][0]
        item = spell['records'][0]
        item.update(proof='baseline', action='改动', difficulties=['普通', '英雄', '史诗钥石', '史诗'],
                    spell_id=1323663, spell_name='回响',
                    player_fields=[dict(field='EffectBasePointsF', label='效果基础值', before=88, after=111)])
        item['evidence']['after']['EffectIndex'] = 0
        spell['records'] = [dict(item, id=600 + i) for i in range(41)]
        self.report = WowInstanceChangeReport.objects.create(channel='build', source_id=178, branch=BRANCH,
            status='published', title='副本回放', document=document, published_at=timezone.now())
        self.report.refresh_from_db()
        self.url = reverse('portal_wow_instance_change', args=[self.report.pk])

    def index(self, version, values):
        path = text._ptr_spell_name_index(version).with_suffix('.tooltips.sqlite3')
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path)
        with db:
            db.execute('CREATE TABLE source(version,branch,build,locale,hashes)')
            db.execute('INSERT INTO source VALUES(?,?,?,?,?)', (text._PROOF_VERSION, 'ptr', version,
                       'zhCN', json.dumps({'Spell': 'a'*64})))
            db.execute('CREATE TABLE tooltip(id INTEGER PRIMARY KEY,description,description_status)')
            db.executemany('INSERT INTO tooltip VALUES(?,?,?)', values)
        db.close()

    def test_reader_merges_but_keeps_evidence(self):
        self.index(OLD, [(104, '$@spelldesc105', 'partial'), (105, '造成$s1点暗影伤害。', 'rendered')])
        reader = self.client.get(self.url)
        self.assertContains(reader, '造成暗影伤害。')
        for value in ('同构建基表', '普通、英雄', '效果 1', '关联法术', '仅本次值', '仅新构建值',
                      '法术 #104', 'wow-instance-record-scope', '$s1', '$@spelldesc'):
            self.assertNotContains(reader, value)
        self.assertContains(reader, '<del>88</del>', count=1)
        self.assertContains(reader, '<ins>111</ins>', count=1)
        verify = self.client.get(self.url, {'verify': 1})
        for value in ('同构建基表', '普通、英雄', '效果 1', '关联法术', '法术 #104', 'evidence=0.0.0.39'):
            self.assertContains(verify, value)
        self.assertContains(self.client.get(self.url, {'verify': 1, 'fragment': 0, 'offset': 40}),
                            'evidence=0.0.0.40')
        self.assertContains(self.client.get(self.url, {'evidence': '0.0.0.40'}), 'SpellEffect #640')
        self.assertContains(self.client.get(self.url, {'q': '640'}), '<ins>111</ins>')

    def test_offline_csv_translation_cache_and_priority(self):
        directory = source(BRANCH, BUILD).source
        directory.directory.mkdir(parents=True)
        path = directory.directory / 'Spell.csv'
        path.write_text('ID,Name_lang,Description_lang\n104,Charged Echo,$@spelldesc105\n'
                        '105,,Deals 25 damage.\n', encoding='utf8')
        path.with_suffix('.csv.manifest.json').write_text(json.dumps({
            'identity': directory.identity('Spell', 'zhCN'), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()
        }), encoding='utf8')
        args = ['sync_instance_change_descriptions', '--report-id', str(self.report.pk)]
        with patch('botend.management.commands.sync_instance_change_descriptions._translate_batch',
                   return_value=['充能回响', '造成[[DIFF_0]]点伤害。']) as ai:
            call_command(*args, '--dry-run', stdout=StringIO())
            self.assertFalse(WowInstanceSpellText.objects.exists())
            call_command(*args, '--offline', '--apply', stdout=StringIO())
            self.assertContains(self.client.get(self.url), 'Deals 25 damage.')
            ai.assert_not_called()
            call_command(*args, '--apply', stdout=StringIO())
            call_command('sync_instance_change_descriptions', '--all-recent', '--apply', stdout=StringIO())
            page = self.client.get(self.url)
            self.assertContains(page, 'title="原英文：Charged Echo"')
            self.assertContains(page, 'title="原英文：Deals 25 damage."')
            self.assertContains(page, '造成25点伤害。')
            ai.assert_called_once()
        self.index(BUILD, [(104, '造成30点火焰伤害。', 'rendered')])
        page = self.client.get(self.url)
        self.assertContains(page, '造成30点火焰伤害。')
        self.assertNotContains(page, 'Deals 25 damage.')
        self.assertEqual(WowInstanceChangeReport.objects.get().document, self.report.document)

    def test_batch_branch_and_cache_isolation(self):
        self.index(OLD, [(101, '仅旧版。', 'rendered'), (102, '$@spelldesc102', 'partial')])
        self.index(BUILD, [(101, '新版。', 'rendered')])
        for branch, version, sid in [('wow', BUILD, 102), (BRANCH, '12.1.7.71200', 103), (BRANCH, OLD, 104)]:
            WowSpellSnapshot.objects.create(branch=branch, locale='zhCN', snapshot_build=version, spell_id=sid,
                                             name_zh='中文技能', description='技能说明。')
        WowInstanceSpellText.objects.create(branch=BRANCH, build=OLD, spell_id=105,
            translations={'name': {'source': 'Old Name', 'zh': '过期译名'}})
        with CaptureQueriesContext(connection) as queries:
            result, _ = text.resolve(BRANCH, BUILD, {i: 'New Name' for i in range(1, 401)})
        self.assertLessEqual(len(queries), 4)
        self.assertEqual(result[101]['description'], '新版。')
        self.assertNotIn('description', result[102])
        self.assertNotIn('description', result[103])
        self.assertEqual(result[104], {'name': '中文技能', 'description': '技能说明。'})
        self.assertEqual(result[105]['name'], 'New Name')

    def test_sort_never_includes_large_document(self):
        for flags in (['--all-recent'], ['--report-id', str(self.report.pk)]):
            with CaptureQueriesContext(connection) as queries:
                call_command('publish_instance_icons', *flags, '--dry-run', stdout=StringIO())
            sql = [q['sql'] for q in queries if WowInstanceChangeReport._meta.db_table in q['sql']]
            self.assertEqual(len(sql), 2)
            self.assertIn('ORDER BY', sql[0])
            self.assertNotIn('document', sql[0])
            self.assertIn('document', sql[1])
            self.assertNotIn('ORDER BY', sql[1])

    def test_bad_translation_cannot_change_numbers(self):
        from botend.management.commands.sync_instance_change_descriptions import translate
        with patch('botend.management.commands.sync_instance_change_descriptions._translate_batch',
                   return_value=['造成50点伤害。']):
            self.assertFalse(translate(['Deals 25 damage.']))

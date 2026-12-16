"""71371 实采片段离线回放；仅 380 档使用真实数值，其他档验证写入边界。"""
from copy import deepcopy
import csv
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.core.management import call_command, CommandError
from django.test import TestCase

from botend.models import SeasonMeta, WowItemSnapshot, WowItemVariantSnapshot as Variant
from botend.services import ptr_journal_difficulty as journal
from botend.services.gear_builder import _ptr_variant_text
from botend.services.ptr_item_effect_refresh import _fetch, _parse, _wowhead_session, original_drop
from botend.services.simc_benchmark_config import benchmark_item_displays


class RefreshTests(TestCase):
    def setUp(self):
        self.fixture = json.loads((Path(__file__).parent / 'fixtures/ptr_effects_71371.json').read_bytes())
        self.build = self.fixture['build']
        self.ids = list(map(int, self.fixture['blocks']))
        self.season = SeasonMeta.objects.create(
            season_key=journal.PTR_SEASON, is_active=False, gear_batch_key=journal.BATCH,
            game_build=journal.BUILD, gear_sync_report={'preview_digest': journal.OVERLAY},
            gear_sync_status='ready', mplus_zone_id=1, raid_zone_id=2)
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / self.build
        self.root.mkdir()
        for table, rows in self.fixture['db2'].items():
            if table == 'Spell':
                for locale, data in rows.items():
                    self.table(f'Spell.{locale}', data)
            else:
                self.table(table, rows)
        self.table('ItemBonus', [dict(ID=1, ParentItemBonusListID=101, Type=1, Value_0=0)])
        self.session = Mock()
        self.session.get.side_effect = self.fetch
        session = patch('botend.services.ptr_item_effect_refresh._wowhead_session')
        session.start().return_value.__enter__.return_value = self.session
        self.addCleanup(session.stop)

    @patch('botend.services.ptr_item_effect_refresh._get_configured_proxies', return_value={'https': 'http://proxy.test'})
    def test_wowhead_session_and_http_error_url(self, proxies):
        with _wowhead_session() as session:
            self.assertTrue(session.trust_env)
            self.assertEqual(session.proxies, proxies.return_value)
            url = 'https://nether.wowhead.com/ptr-2/tooltip/item/110017?locale=enus&ilvl=380'
            retry = session.get_adapter(url).max_retries
            self.assertTrue(retry.is_retry('GET', 429))
            self.assertTrue(retry.is_retry('GET', 503))
            with patch.object(session, 'send', return_value=Mock(status_code=403)) as send:
                with self.assertRaisesMessage(ValueError, f'110017 提示 HTTP 403（{url}）'):
                    _fetch(session, 110017, 380, [])
                request = send.call_args.args[0]
                self.assertEqual(request.url, url)
                self.assertEqual(request.headers['User-Agent'], 'Mozilla/5.0 (compatible; LMonitor-GearBuilder/1.0)')
                self.assertEqual(request.headers['Accept'], 'application/json')

    def table(self, key, rows):
        with (self.root / f'{key}.csv').open('w', newline='', encoding='utf8') as stream:
            writer = csv.DictWriter(stream, fieldnames=rows[0])
            writer.writeheader()
            writer.writerows(rows)

    def variant(self, ident, kind='mythic_plus', level=380):
        item, _ = WowItemSnapshot.objects.get_or_create(item_id=ident, defaults=dict(
            inventory_type=12, metadata={'branch_display': {'ptr': {'name_zh': '测试饰品'}}}))
        legacy = [dict(description='Use: Old', spell_id=165534)]
        meta = dict(ptr_localization=dict(effects=legacy, sources=['保留来源'], name_zh='原中文名'),
                    ptr_item={'name_zh': '测试饰品'}, variant_scope=kind)
        if kind == 'difficulty_drop':
            meta = dict(difficulty_drop={'item_id': ident}, tooltip_source={'url': 'https://nether.wowhead.com/ptr-2/tooltip/item/110017?bonus=101'})
        return Variant.objects.create(season=self.season, item=item, data_branch='ptr',
            game_build='' if kind == 'difficulty_drop' else journal.BUILD, batch_key=journal.BATCH,
            variant_key=f'{kind}-{level}', variant_type='drop_equipment', item_level=level,
            effects_json=legacy, metadata=meta, source_json=[{'type': 'raid'}],
            bonus_ids=[] if kind == 'ptr-2-default' else [101])

    def fetch(self, url, **kwargs):
        self.assertTrue(url.startswith('https://nether.wowhead.com/ptr-2/tooltip/item/'))
        self.assertFalse(kwargs['allow_redirects'])
        ident = url.split('?')[0].split('/')[-1]
        html = '<!--ilvl-->380' + self.fixture['blocks'][ident]
        return Mock(status_code=200, content=html.encode(), json=lambda: dict(tooltip=html))

    def command(self, *ids, apply=False):
        output = StringIO()
        call_command('refresh_ptr_item_effects', '--build', self.build, '--dbc-dir', str(self.root),
                     '--item-id', *map(str, ids), *(['--apply'] if apply else []), stdout=output)
        return json.loads(output.getvalue())

    def test_single_anchor_unchanged(self):
        templates = {1312105: dict(id=1312105, en='Gain $s1 Haste.', zh='获得$s1点急速。')}
        html = ('<!--ilvl-->380<!--useText:0-->Equip: <a href="/ptr-2/spell=1312105">'
                'Gain 123 Haste.</a><!--useText:1-->')
        result, rejected = _parse(dict(tooltip=html), 380, {1312105: dict(ID=1, TriggerType=1)}, templates, {})
        self.assertFalse(rejected)
        self.assertEqual(result[0]['description_zh'], '装备：获得123点急速。')

    def test_bucket_linked_tooltip(self):
        from botend.services.ptr_item_effect_refresh import _catalog, _templates
        from botend.services.journal_source import WagoJournalSource

        self.build = '12.2.0.71509'
        self.root = Path(self.temp.name) / self.build
        self.root.mkdir()
        self.table('ItemBonus', [dict(ID=1, ParentItemBonusListID=101, Type=1, Value_0=0)])
        self.table('SpellCooldowns', [dict(ID=1, SpellID=1319137, DifficultyID=0, RecoveryTime=60000)])
        source = WagoJournalSource(self.build, self.temp.name, branch='ptr')
        variant = self.variant(281643)
        self.table('ItemXItemEffect', [dict(ID=n, ItemID=281643, ItemEffectID=n) for n in (236873, 236874)])
        self.table('ItemEffect', [dict(ID=236873, SpellID=1312036, TriggerType=1, CoolDownMSec=0),
                                  dict(ID=236874, SpellID=1319137, TriggerType=0, CoolDownMSec=60000)])
        for lang, equip, linked in [('enUS', 'Store water.', 'Heal $1312036s1 for $1312036s3 sec.'),
                                   ('zhCN', '储水。', '恢复$1312036s1点生命，持续$1312036s3秒。')]:
            self.table('Spell.' + lang, [dict(ID=1312036, Description_lang=equip),
                dict(ID=1319137, Description_lang='$@spelldesc1312069'), dict(ID=1312069, Description_lang=linked)])
        allowed, templates, cds = _catalog(source, [variant])
        for level, amount in ((367, 71476), (380, 81485)):
            html = (f'<!--ilvl-->{level}<!--useText:0-->Equip: <a href="/ptr-2/spell=1312036">Store water.</a>'
                    '<!--useText:1--><!--useText:2-->Use: <a href="/ptr-2/spell=1319137">'
                    '<a target="_blank" href="https://www.wowhead.com/ptr-2/spell=1312069">'
                    f'Heal <!--pts1:0:0:1312036:1-->{amount} for 5 sec.</a></a> (1 Min Cooldown)<!--useText:3-->')
            effects, rejected = _parse(dict(tooltip=html), level, allowed[variant.pk], templates, cds)
            self.assertFalse(rejected)
            self.assertEqual([e['spell_id'] for e in effects], [1312036, 1319137])
            self.assertIn(f'恢复{amount}点生命，持续5秒', effects[1]['description_zh'])
            for bad in (html.replace('1312069', '165534'), html.replace('1312069', '1312036'),
                        html.replace('><a target', '></a><a target').replace('</a></a>', '</a>')):
                with self.assertRaisesRegex(ValueError, '锚点'):
                    _parse(dict(tooltip=bad), level, allowed[variant.pk], templates, cds)
        for lang in ('enUS', 'zhCN'):
            self.table('Spell.' + lang, [dict(ID=1319137, Description_lang='$@spelldesc1319137')])
        with self.assertRaisesRegex(ValueError, '循环'):
            _templates(source, {1319137})

    def test_same_major_replaces_higher_build_but_rejects_other_major(self):
        row = self.variant(110017)
        row.metadata['ptr_effect_refresh'] = {'build': '12.2.0.99999'}
        row.save(update_fields=['metadata'])
        self.assertEqual(self.command(110017, apply=True)['changed'], 1)
        row.refresh_from_db()
        self.assertEqual(row.metadata['ptr_effect_refresh']['build'], self.build)
        row.game_build = '12.1.7.71423'
        row.save(update_fields=['game_build'])
        with self.assertRaisesMessage(CommandError, '非 12.2'):
            self.command(110017, apply=True)

    def test_real_380_three_scopes_and_unchanged_batch(self):
        variants = [self.variant(110017, k) for k in ('ptr-2-default', 'difficulty_drop', 'mythic_plus')]
        variants += [self.variant(i) for i in self.ids if i != 110017]
        before = [journal.variant_fields(v) for v in variants]
        self.fixture['blocks']['110017'] += '<!--useText:1-->Use: <a href="/ptr-2/spell=165534">Old</a><!--useText:2-->'
        self.assertEqual(self.command(*self.ids)['changed'], 7)
        self.assertFalse(Variant.objects.filter(metadata__has_key='ptr_effect_refresh').exists())
        result = self.command(*self.ids, apply=True)
        self.assertEqual(result['items'][0]['rejected_count'], 3)
        self.assertEqual(result['changed'], 7)
        amounts = {110017: ['急速', '817', '10秒', '1分钟'], 178850: ['269103'],
                   212756: ['1039908', '17935'], 250223: ['3696 * 12'], 159653: ['16348']}
        for v, old in zip(variants, before):
            v.refresh_from_db()
            ident = v.item.item_id
            self.assertEqual((v.game_build, v.batch_key), (old['game_build'], journal.BATCH))
            self.assertEqual(v.source_json, [{'type': 'raid'}])
            self.assertEqual(v.metadata['ptr_effect_refresh']['build'], self.build)
            self.assertEqual(v.metadata['ptr_localization']['effects'], v.effects_data)
            self.assertEqual(len(v.effects_data), 1)
            if ident == 110017:
                self.assertEqual(v.effects_data[0]['spell_id'], 1323746)
            if 'difficulty_drop' in v.metadata:
                self.assertEqual(original_drop(ident, journal.variant_fields(v)), old)
                tampered = deepcopy(journal.variant_fields(v))
                tampered['effects_json'] = []
                with self.assertRaises(ValueError):
                    original_drop(ident, tampered)
            else:
                self.assertEqual(v.metadata['ptr_localization']['sources'], ['保留来源'])
                self.assertEqual(v.metadata['ptr_localization']['name_zh'], '原中文名')
                self.assertEqual(_ptr_variant_text(v)['effects'][0]['description_zh'], v.effects_data[0]['description_zh'])
            for token in amounts[ident]:
                self.assertIn(token, v.effects_data[0]['description_zh'])
        self.assertEqual(self.command(*self.ids, apply=True)['changed'], 0)

    def test_invalid_anchor_wrong_level_or_cooldown_prevents_whole_write(self):
        self.variant(159653)
        self.variant(110017)
        text = self.fixture['blocks']['110017']
        for corrupted in (text.replace('spell=1323746', 'spell=165534'), text.replace('1 Min', '2 Min'),
                          text.replace('Haste', 'Versatility')):
            self.fixture['blocks']['110017'] = corrupted
            with self.assertRaises(CommandError):
                self.command(159653, 110017, apply=True)
            self.assertFalse(Variant.objects.filter(metadata__has_key='ptr_effect_refresh').exists())
        with self.assertRaises(ValueError):
            _parse(dict(tooltip='<!--ilvl-->15' + text), 380, {}, {}, {})

    def test_default_preflight_rejects_foreign_spell(self):
        from botend.services.journal_source import WagoJournalSource
        from botend.services.ptr_item_effect_refresh import guard_default_effects
        source = WagoJournalSource(self.build, self.root.parent, branch='ptr')
        variants = {110017: {'effects_json': [{'spell_id': 1323746}]}}
        guard_default_effects(source, variants)
        variants[110017]['effects_json'].append({'spell_id': 165534})
        with self.assertRaisesMessage(ValueError, '165534'):
            guard_default_effects(source, variants)

    def test_changed_variant_during_fetch_cancels_write(self):
        v = self.variant(110017)
        def concurrent(*args, **kwargs):
            Variant.objects.filter(pk=v.pk).update(metadata={'concurrent': 1})
            return self.fetch(*args, **kwargs)

        self.session.get.side_effect = concurrent
        with self.assertRaisesMessage(CommandError, '刷新期间'):
            self.command(110017, apply=True)
        v.refresh_from_db()
        self.assertEqual(v.metadata, {'concurrent': 1})
        self.assertEqual(v.effects_data[0]['spell_id'], 165534)

    def test_bonus_only_effect_is_variant_scoped(self):
        self.variant(110017)
        self.table('ItemXItemEffect', [dict(ID=1, ItemID=1, ItemEffectID=238917)])
        self.table('ItemBonus', [dict(ID=1, ParentItemBonusListID=101, Type=23, Value_0=238917)])
        self.assertEqual(self.command(110017)['changed'], 1)
        self.variant(110017, 'ptr-2-default')
        with self.assertRaises(CommandError):
            self.command(110017, apply=True)

    def test_raid_benchmark_nearest_effect_without_overriding_exact(self):
        raids = {380: [282505, 282510, 282511, 282512, 282513, 282517, 282518, 282519],
                 389: [282506, 282509, 282514, 282515, 282516]}
        for ident, level in [(i, lv) for lv, ids in raids.items() for i in ids]:
            v = self.variant(ident, 'ptr-2-default', level)
            v.metadata = {'data_branch': 'ptr'}
            v.effects_json = [{'description_zh': f'装备：参考伤害{level}。'}]
            v.save()
            reference, exact = benchmark_item_displays([
                dict(item_id=ident, item_level=target, is_ptr=True)
                for target in (367 if level == 380 else 380, level)])
            self.assertIn(f'参考伤害{level}', reference['tooltip'])
            self.assertIn(f'装等 {level} · 模拟装等', reference['tooltip'])
            self.assertFalse(reference['tooltip_complete'])
            self.assertNotIn('参考属性', exact['tooltip'])
            self.assertIn(f'参考伤害{level}', exact['tooltip'])

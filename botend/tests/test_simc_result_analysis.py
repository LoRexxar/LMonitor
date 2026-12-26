from django.test import SimpleTestCase, TestCase, override_settings

from botend.services.simc_result_analysis import localize_report_summary, parse_simc_html_report


class SimcResultAnalysisTests(SimpleTestCase):
    def test_preserves_full_ability_and_buff_metrics_from_deferred_report(self):
        ability_rows = ''.join(
            f'''<tbody><tr class="toprow right">
              <td><a href="https://www.wowhead.com/spell={1000 + index}">Ability {index}</a></td>
              <td>{20000 - index}</td><td>{20 - index / 10:.1f}%</td><td>{10 + index:.1f}</td>
              <td>2.{index}s</td><td>12.{index}s</td><td>{3000 + index}</td><td>{4000 + index}</td>
              <td>Direct</td><td>{30 + index}</td><td>{5000 + index}</td><td>{9000 + index}</td>
              <td>{6000 + index}</td><td>25.{index}%</td><td>1.{index}%</td><td>80.{index}%</td>
            </tr><tr class="details hide"><td colspan="16">
              <table class="details"><tr><th>Type</th><th>Executes</th><th>Direct Results</th><th>Ticks</th><th>Tick Results</th><th>Refreshes</th><th>Execute Time per Execution</th><th>Tick Time per Tick</th><th>Actual Amount</th><th>Raw Amount</th><th>Mitigated</th><th>Amount per Total Time</th><th>Amount per Total Execute Time</th></tr>
              <tr><td>damage</td><td>{10 + index}.25</td><td>{9 + index}.00</td><td>{8 + index}.00</td><td>{7 + index}.00</td><td>{index}.50</td><td>1.25</td><td>2.50</td><td>123,456.00</td><td>150,000.00</td><td>17.70%</td><td>411.52</td><td>900.10</td></tr></table>
            </td></tr></tbody>'''
            for index in range(13)
        )
        html = f'''<html><body>
          <div class="player"><h2>Tester: 95,132 dps</h2><div class="toggle-content">
          <script type="text/x-deferred-html">
            <table class="sc sort stripetoprow"><thead><tr>
              <th>Damage Stats</th><th>DPS</th><th>DPS%</th><th>Execute</th><th>Interval</th>
              <th>Total Time</th><th>DPE</th><th>DPET</th><th>Type</th><th>Count</th>
              <th>Hit</th><th>Crit</th><th>Avg</th><th>Crit%</th><th>Avoid%</th><th>Up%</th>
            </tr></thead>{ability_rows}</table>
            <table class="sc sort stripebody"><thead>
              <tr><th></th><th colspan="3">Trigger Count</th><th colspan="2">Interval</th></tr>
              <tr><th>Dynamic Buffs</th><th>Start</th><th>Refresh</th><th>Total</th><th>Start</th><th>Trigger</th><th>Duration</th><th>Uptime</th><th>Benefit</th><th>Overflow</th><th>Expiry</th></tr>
            </thead><tbody>
              <tr class="right"><td><a href="https://www.wowhead.com/spell=1719">Recklessness</a></td><td>1.0</td><td>2.0</td><td>3.0</td><td>60.0s</td><td>40.0s</td><td>12.0s</td><td>42.50%</td><td>91.20%</td><td>0.3 (0.4)</td><td>1.5</td></tr>
              <tr class="details hide"><td colspan="11"><div><h4>Buff Details</h4><ul class="label"><li><span>max_stacks:</span>2</li><li><span>base duration:</span>12.00</li></ul></div><div><h4>Trigger Details</h4><ul class="label"><li><span>trigger_pct:</span>97.50%</li><li><span>uptime_min/max:</span>10.00% / 80.00%</li></ul><h4>Stack Uptimes</h4><ul><li><span class="label">recklessness_1:</span>30.00%</li><li><span class="label">recklessness_2:</span>12.50%</li></ul></div></td></tr>
            </tbody></table>
            <table class="sc stripebody"><thead><tr><th>Constant Buffs</th></tr></thead><tbody>
              <tr><td><a href="https://www.wowhead.com/spell=6673">Battle Shout</a></td></tr>
              <tr class="details hide"><td><h4>Buff Details</h4><ul class="label"><li><span>max_stacks:</span>1</li><li><span>base duration:</span>3600.00</li></ul></td></tr>
            </tbody></table>
          </script></div></div>
        </body></html>'''

        report = parse_simc_html_report(html)

        self.assertEqual(len(report['abilities']), 13)
        self.assertEqual(len(report['top_abilities']), 12)
        ability = report['abilities'][0]
        self.assertEqual(ability['spell_id'], '1000')
        self.assertEqual(ability['execute'], '10.0')
        self.assertEqual(ability['interval'], '2.0s')
        self.assertEqual(ability['crit_percent'], '25.0%')
        self.assertEqual(ability['uptime_percent'], '80.0%')
        self.assertEqual(ability['details']['executes'], '10.25')
        self.assertEqual(ability['details']['ticks'], '8.00')
        self.assertEqual(ability['details']['refreshes'], '0.50')
        self.assertEqual(ability['details']['actual_amount'], '123,456.00')

        self.assertEqual(len(report['buffs']['dynamic']), 1)
        buff = report['buffs']['dynamic'][0]
        self.assertEqual(buff['spell_id'], '1719')
        self.assertEqual(buff['trigger_count_total'], '3.0')
        self.assertEqual(buff['uptime'], '42.50%')
        self.assertEqual(buff['benefit'], '91.20%')
        self.assertEqual(buff['details']['trigger_pct'], '97.50%')
        self.assertEqual(buff['stack_uptimes'], [
            {'stack': 'recklessness_1', 'uptime': '30.00%'},
            {'stack': 'recklessness_2', 'uptime': '12.50%'},
        ])
        self.assertEqual(report['buffs']['constant'][0]['name'], 'Battle Shout')
        self.assertEqual(report['buffs']['constant'][0]['details']['base_duration'], '3600.00')

    def test_parses_sample_skill_sequence_table_from_deferred_report(self):
        html = '''<html><body>
          <div class="player"><h2>Tester: 95,132 dps</h2><div class="toggle-content">
          <script type="text/x-deferred-html">
            <h3>Sample Sequence Table</h3>
            <div class="toggle-content hide">
              <table class="sc"><thead><tr>
                <th>Time</th><th>#</th><th>Name [List]</th><th>Target</th><th>Resources</th><th>Buffs</th>
              </tr></thead><tbody>
                <tr class="left"><td class="right">Pre</td><td>1</td><td><b>berserker_stance</b><br/>[precombat]</td><td>Tester</td><td>0.0/130 <b>0%</b> rage</td><td></td></tr>
                <tr class="left"><td class="right">0:08.320</td><td>W</td><td><b>rampage</b><br/>[thane]</td><td>Fluffy Pillow</td><td>79.8/130 <b>61%</b> rage</td><td>avatar, enrage, frenzy(3)</td></tr>
              </tbody></table>
            </div>
          </script></div></div>
        </body></html>'''

        report = parse_simc_html_report(html)

        self.assertEqual(report['sample_sequence'], [
            {
                'time': 'Pre',
                'marker': '1',
                'action': 'berserker_stance',
                'action_list': 'precombat',
                'target': 'Tester',
                'resources': '0.0/130 0% rage',
                'buffs': '',
            },
            {
                'time': '0:08.320',
                'marker': 'W',
                'action': 'rampage',
                'action_list': 'thane',
                'target': 'Fluffy Pillow',
                'resources': '79.8/130 61% rage',
                'buffs': 'avatar, enrage, frenzy(3)',
            },
        ])

    def test_projects_complete_report_sections_as_bounded_plain_text(self):
        sections = '''
          <div class="player-section"><h3>Results, Spec and Gear</h3><table class="sc">
            <tr><th>DPS</th><th>DPS Error</th><th>DPS Range</th><th>DPR</th></tr>
            <tr><td>91,082.8</td><td>1,976.3 / 2.170%</td><td>38,484.4 / 42.3%</td><td>7,594.4</td></tr>
          </table></div>
          <div class="player-section"><h3>Procs, Uptimes &amp; Benefits</h3><table class="sc">
            <tr><th>Proc</th><th>Count</th><th>Interval</th></tr><tr><td>Tactician</td><td>4.0</td><td>4.9s</td></tr>
          </table></div>
          <div class="player-section"><h3>Parsed Player Effects</h3><table class="sc">
            <tr><th>Passive Effects</th><th>Spell</th><th>ID</th><th>Value</th></tr>
            <tr><td>All Crit</td><td>Cruel Strikes</td><td>392777</td><td>2.00%</td></tr>
            <tr class="details hide"><td><table><tr><td>must not leak nested detail</td></tr></table></td></tr>
          </table></div>
          <div class="player-section"><h3>Cooldown waste details</h3><table class="sc">
            <tr><th>Ability</th><th>Average</th></tr><tr><td>Mortal Strike</td><td>0.903</td></tr>
          </table></div>
          <div class="player-section"><h3>Resources</h3><table class="sc">
            <tr><th>Gains</th><th>Type</th><th>Total</th><th>Overflow</th></tr>
            <tr><td>Bloodsurge</td><td>Rage</td><td>13.64</td><td>0.00</td></tr>
          </table></div>
          <div class="player-section"><h3>Statistics &amp; Data Analysis</h3><div><table class="layout"><tr><td>
            <table class="sc"><tr><th>DPS</th><th>Mean</th><th>Min</th><th>Max</th></tr><tr><td>Distribution</td><td>91,082.8</td><td>70,000</td><td>110,000</td></tr></table>
          </td></tr></table></div></div>
          <div class="player-section"><h3>Action Priority List</h3><table class="sc">
            <tr><th></th><th></th><th>actions.default</th></tr><tr><th>#</th><th>count</th><th>action,conditions</th></tr>
            <tr><td>A</td><td>4.91</td><td>mortal_strike,if=rage&gt;30</td></tr>
          </table></div>
          <div class="player-section"><h3>Stats</h3><table class="sc">
            <tr><th></th><th>Raid-Buffed</th><th>Unbuffed</th><th>Gear Amount</th></tr>
            <tr><th>Strength</th><td>2277</td><td>2198</td><td>1243 (878)</td></tr>
          </table></div>
          <div class="player-section"><h3>Gear</h3><table class="sc">
            <tr><th>Source</th><th>Slot</th><th>Average Item Level: 288.00</th></tr>
            <tr><th>Local</th><th>Head</th><td>Night Ender's Tusks</td></tr>
            <tr><th colspan="2"></th><td>ilevel: 289, stats: { +115 Mastery }</td></tr>
          </table></div>
          <div class="player-section"><h3>Talents</h3><table class="sc talents">
            <tr><th></th><th colspan="2">Warrior Talents [34]</th></tr><tr><th>1</th><td><a href="/spell/2457">Battle Stance [1]</a></td><td></td></tr>
          </table></div>
          <div class="player-section"><h3>Profile</h3><pre>warrior="Tester"\nlevel=90\nactions=/mortal_strike</pre></div>
        '''
        html = f'''<html><body><div class="player"><h2>Tester: 91,083 dps</h2><div class="toggle-content">
          <script type="text/x-deferred-html">{sections}</script>
        </div></div></body></html>'''

        report = parse_simc_html_report(html)

        projected = {section['key']: section for section in report['sections']}
        self.assertEqual(list(projected), [
            'results', 'procs', 'effects', 'cooldown_waste', 'resources',
            'statistics', 'action_priority', 'stats', 'gear', 'talents', 'profile',
        ])
        self.assertEqual(projected['results']['tables'][0]['rows'][1][0]['text'], '91,082.8')
        self.assertEqual(projected['resources']['tables'][0]['rows'][1][0]['text'], 'Bloodsurge')
        self.assertEqual(projected['statistics']['tables'][0]['rows'][1][1]['text'], '91,082.8')
        self.assertEqual(projected['gear']['tables'][0]['rows'][2][1]['text'], 'ilevel: 289, stats: { +115 Mastery }')
        self.assertEqual(projected['talents']['tables'][0]['rows'][0][1]['colspan'], 2)
        self.assertEqual(projected['talents']['tables'][0]['rows'][1][1]['spell_id'], 2457)
        self.assertEqual(projected['profile']['text_blocks'], [
            'warrior="Tester"\nlevel=90\nactions=/mortal_strike',
        ])
        self.assertNotIn('must not leak nested detail', str(report['sections']))

    def test_localizes_report_with_existing_apl_pairs_and_preserves_english(self):
        report = {
            'character': {'class': 'Warrior', 'spec': 'Fury', 'race': 'Orc'},
            'simulation': {'fight_style': 'Patchwerk'},
            'abilities': [
                {'name': 'Rampage', 'spell_id': '184367'},
                {'name': 'Unknown Strike', 'spell_id': ''},
            ],
            'top_abilities': [{'name': 'Rampage'}],
            'buffs': {
                'dynamic': [{'name': 'Recklessness', 'spell_id': '1719'}],
                'constant': [{'name': 'Battle Shout', 'spell_id': '6673'}],
            },
            'sample_sequence': [{
                'action': 'rampage', 'action_list': 'precombat',
                'buffs': 'avatar, enrage, frenzy(3)',
                'resources': '79.8/130 61% rage',
            }],
        }
        pairs = [
            ('action', 'rampage', '暴怒'),
            ('buff', 'recklessness', '鲁莽'),
            ('buff', 'avatar', '天神下凡'),
            ('buff', 'enrage', '激怒'),
            ('buff', 'frenzy', '狂乱'),
            ('action', 'battle_shout', '战斗怒吼'),
        ]

        localized = localize_report_summary(report, pairs)

        self.assertEqual(localized['character'], {
            'class': '战士', 'class_en': 'Warrior',
            'spec': '狂怒', 'spec_en': 'Fury',
            'race': '兽人', 'race_en': 'Orc',
        })
        self.assertEqual(localized['simulation']['fight_style'], '木桩战')
        self.assertEqual(localized['simulation']['fight_style_en'], 'Patchwerk')
        self.assertEqual(localized['abilities'][0]['name'], '暴怒')
        self.assertEqual(localized['abilities'][0]['name_en'], 'Rampage')
        self.assertEqual(localized['abilities'][1]['name'], 'Unknown Strike')
        self.assertNotIn('name_en', localized['abilities'][1])
        self.assertEqual(localized['top_abilities'][0]['name'], '暴怒')
        self.assertEqual(localized['buffs']['dynamic'][0]['name'], '鲁莽')
        self.assertEqual(localized['buffs']['constant'][0]['name'], '战斗怒吼')
        self.assertEqual(localized['sample_sequence'][0]['action'], '暴怒')
        self.assertEqual(localized['sample_sequence'][0]['action_en'], 'rampage')
        self.assertEqual(localized['sample_sequence'][0]['action_list'], '战前')
        self.assertEqual(localized['sample_sequence'][0]['buffs'], '天神下凡, 激怒, 狂乱(3)')
        self.assertEqual(localized['sample_sequence'][0]['resources'], '79.8/130 61% 怒气')


@override_settings(OSS_CONFIG={'base_url': 'https://icons.example'})
class LocalizedReportTests(TestCase):
    def test_report_consumables_and_distinct_effect_ids(self):
        from botend.services.simc_result_analysis import _report_icons
        icons = _report_icons({1325345, 1325375, 1323899, 1325478, 1328807, 1329517}, True)
        self.assertEqual(len(icons), 6)
        self.assertEqual(icons[1325478], icons[1329517])
        local = _report_icons({1259658, 1237006, 342428, 1297652}, True)
        self.assertTrue(local[1259658].endswith('/5793729.webp'))
        self.assertTrue(local[342428].endswith('/3528313.webp'))
        self.assertNotEqual(icons[1325345], icons[1325375])
        self.assertFalse(_report_icons({1325345, 1325375}, False))
        self.assertEqual(_report_icons({1325478}, False)[1325478], icons[1325478])
        raw = {
            'sections': [{'key': 'profile', 'text_blocks': ['potion=lights_potential_2']}],
            'buffs': {'dynamic': [{'name': "Light's Potential", 'spell_id': 1236616}],
                      'constant': [{'name': 'Harandar Celebration'}, {'name': 'Flask of the Blood Knights'}]},
            'sample_sequence': [{'action': 'potion', 'buffs': 'lights_potential (2)'}],
        }
        meta = {1236616: dict(icon='/potion.jpg', name='圣光潜力')}
        localized = localize_report_summary(raw, spell_meta=meta)
        step = localized['sample_sequence'][0]
        self.assertEqual(step['icon_url'], '/potion.jpg')
        self.assertEqual(step['buffs'], '圣光潜力 (2)')
        self.assertEqual(localized['spell_catalog'][step['buff_items'][0]['key']]['spell_id'], 1236616)
        self.assertTrue(all(x.get('icon_url') for x in localized['buffs']['constant']))
        raw['buffs']['dynamic'].append({'name': "Light's Potential", 'spell_id': 9})
        self.assertNotIn('icon_url', localize_report_summary(raw, spell_meta=meta)['sample_sequence'][0])
        raw['buffs']['dynamic'].pop()
        raw['sections'] = []
        self.assertNotIn('icon_url', localize_report_summary(raw, spell_meta=meta)['sample_sequence'][0])

    def test_report_equipment_uses_original_slot_and_stats(self):
        from bs4 import BeautifulSoup
        from botend.services.simc_result_analysis import _report_build, _project_report_sections
        from unittest.mock import patch
        fragment = BeautifulSoup("""
        <div class="player-section"><h3>Results, Spec and Gear</h3><table class="sc"><tr><th>Set Bonus</th>
        <td><ul><li><a href="/item-set=2128">Apex</a></li><li><a href="/spell=1322278">2pc</a></li>
        <li><a href="/spell=1322279">4pc</a></li></ul></td></tr></table></div>
        <div class="player-section"><h3>Gear</h3><table class="sc">
        <tr><th>Local</th><th>Finger2</th><td><a href="/item=42">Ring</a></td></tr>
        <tr><th></th><td>ilevel: 389, stats: { +84 Crit }, <a href="/spell/10">A</a>
        <a href="/spell=11">B</a> catalysed from: <a href="/item=268222">C</a></td></tr></table></div>
        <div class="player-section"><h3>Profile</h3><pre>warrior="demo"
spec=fury
finger2=ring,id=42,ilevel=389,bonus_id=40/1300</pre></div>""", 'html.parser')
        sections = _project_report_sections(fragment)
        self.assertEqual(sections[0]['tables'][0]['rows'][0][1]['set_links'], [None, 1322278, 1322279])
        gear = sections[1]['tables'][0]['rows']
        self.assertEqual(gear[1][1]['spell_ids'], [10, 11])
        self.assertEqual(gear[1][1]['catalysed_from'], 268222)
        self.assertNotIn('item_id', gear[1][1])
        report = dict(game_build='12.2.0.71601', sections=sections)
        for ptr in (False, True):
            with patch('botend.services.simc_player_config.load_item_tooltip_metadata') as items:
                items.return_value = [dict(id=42, name='Ring', display_name='指环', tooltip='参考 380',
                                           item_level=380, quality=4, reference_variant=True)]
                html = _report_build(report, '', ptr)['equipment']
                req = items.call_args.args[0][0]
                self.assertEqual((req['game_build'], req['bonus_ids'], req['spec_name'].lower()),
                                 ('12.2.0.71601', '40/1300', 'fury'))
                self.assertEqual(items.call_args.kwargs.get('aggregate_branch') == 'ptr', ptr)
                self.assertIn('模拟装等 389', html)
                self.assertIn('+84 暴击', html)
                self.assertNotIn('参考 380', html)

    def test_branches_cache_sequence_and_metadata(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from django.core.cache import cache
        from botend.models import WowSpellSnapshot
        from botend.services.simc_result_analysis import build_localized_run_report

        raw = parse_simc_html_report('<header id="masthead">SimulationCraft 123 World of Warcraft 12.2.0.12345</header>')
        self.assertEqual((raw['simc_version'], raw['game_build']), ('123', '12.2.0.12345'))
        raw.update(character=dict(spec='devourer', race='haranir'), simulation=dict(fight_style='CastingPatchwerk5'),
                   abilities=[dict(name='test_spell', type='Direct', spell_id=777)],
                   buffs=dict(dynamic=[dict(name='proc', spell_id=777)], constant=[dict(name='passive', spell_id=777)]),
                   sample_sequence=[dict(action='Test Spell', action_list='builders', resources='maelstrom weapon, chi')])
        for branch in ('wow', 'wowt', 'wowxptr'):
            WowSpellSnapshot.objects.create(branch=branch, locale='zhCN', spell_id=777, name_zh=branch, icon='inv_'+branch)
        task = SimpleNamespace(pk=42)
        artifact = SimpleNamespace(pk=90873, task_id=42, content_hash='example')
        with patch('botend.templatetags.wow_tags.published_image_url', side_effect=lambda url: '/assets/' + url.split('/')[-1]), patch(
                'botend.services.simc_result_analysis.analyze_run_artifact', return_value=raw) as parse:
            for ptr, branch in ((False, 'wow'), (True, 'wowxptr')):
                key = f'simc-report:5:90873:example:{int(ptr)}:demo'
                cache.delete(key)
                self.addCleanup(cache.delete, key)
                report = build_localized_run_report(task, artifact, spec_key='demo', use_ptr=ptr)
                self.assertEqual(build_localized_run_report(task, artifact, spec_key='demo', use_ptr=ptr), report)
                self.assertEqual(report['character']['race'], '哈拉尼尔')
                self.assertEqual(report['character']['spec'], '噬灭')
                self.assertEqual(report['simulation']['fight_style'], '施法木桩战（多目标）')
                self.assertEqual(report['abilities'][0]['type_zh'], '直接伤害')
                action = report['sample_sequence'][0]
                self.assertEqual((action['resources'], action['action_list']), ('漩涡武器, 真气', '产资源'))
                self.assertEqual(action['action'], branch)
                self.assertEqual(action['icon_url'], f'/assets/inv_{branch}.jpg')
                for rows in (report['top_abilities'], report['buffs']['dynamic'], report['buffs']['constant']):
                    self.assertEqual(rows[0]['name'], branch)
                    self.assertEqual(rows[0]['icon_url'], action['icon_url'])
            self.assertEqual(parse.call_count, 2)

    def test_slots_details_sources_and_sequence(self):
        symbols = {
            ('action', 'heart_strike'): {'name': '心脏打击', 'icon': '/heart'},
            ('buff', 'heart_strike'): {'name': '心脏打击增益'},
            ('talent', 'bloodied_blade'): {'name': '染血利刃'},
            ('action', 'dancing_rune_weapon'): {'name': '符文刃舞'},
            ('buff', 'death_and_decay'): {'name': '枯萎凋零'},
            ('action', 'a_bc'): {'name': '甲'}, ('action', 'ab_c'): {'name': '乙'},
        }
        report = localize_report_summary({
            'abilities': [{'name': 'Heart Strike (_bloodied_blade)'}, {'name': 'Charge (_impact)', 'spell_id': 1}],
            'buffs': {'dynamic': [
                {'name': 'dancing_rune_weapon - dancing_rune_weapon: Transfusion', 'spell_id': 2},
                {'name': 'Blood-Soaked Ground', 'spell_id': 3}, {'name': 'Potion of Recklessness (Crit)'},
                {'name': 'Flask of the Blood Knights'}]},
            'sample_sequence': [
                {'action': 'heart_strike', 'buffs': 'heart_strike, bloodsoaked_ground(3), death_and_decay'},
                {'action': 'charge', 'action_list': 'colossus_st'},
                {'action': 'VAR [setif] execute', 'action_list': 'colossus_execute'},
                {'action': 'auto_attack_mh'}, {'action': 'abc'}, {'action': 'ab_c'}],
        }, typed_symbols=symbols, spell_meta={
            1: {'name': '冲锋', 'icon': '/charge', 'description': '$s1'},
            2: {'name': '鲜血灌注'}, 3: {'name': '染血之地'}, 6603: {'icon': '/auto'}})
        self.assertEqual([a['name'] for a in report['abilities']], ['心脏打击（染血利刃）', '冲锋（命中）'])
        self.assertEqual([b['name'] for b in report['buffs']['dynamic']],
                         ['鲜血灌注（符文刃舞）', '染血之地', '鲁莽药水（暴击）', '血骑士合剂'])
        steps = report['sample_sequence']
        self.assertEqual([s['action'] for s in steps], ['心脏打击', '冲锋', '条件变量 · execute', '主手自动攻击', 'abc', '乙'])
        self.assertEqual(steps[0]['buffs'], '心脏打击增益, 染血之地(3), 枯萎凋零')
        self.assertEqual(steps[1]['icon_url'], '/charge')
        self.assertNotIn('description', steps[1])
        self.assertEqual(steps[3]['icon_url'], '/auto')
        self.assertEqual([s['action_list'] for s in steps[1:3]], ['巨神兵 · 单体', '巨神兵 · 斩杀'])

    def test_ptr_compiled_metadata_and_replay_fallback(self):
        from unittest.mock import patch
        from botend.models import WowSpellSnapshot
        from botend.services.simc_result_analysis import _report_catalog

        build = '12.2.0.71601'
        WowSpellSnapshot.objects.create(branch='wowxptr', locale='zhCN', spell_id=1329517,
            snapshot_build=build, display_data={'game_build': build, 'default': {
                'name_zh': '致命压制', 'description_zh': '<b>提高伤害</b>' + '。' * 700}})
        raw = {'game_build': build, 'abilities': [{'name': 'Critical Overpower', 'spell_id': '1329517'}],
               'sample_sequence': [{'action': 'critical_overpower'}]}
        with patch('botend.services.simc_apl.readable.display_symbols', return_value={}) as symbols:
            typed, meta = _report_catalog(raw, 'warrior_arms', True)
        symbols.assert_called_once_with('warrior', 'arms', None, branch='ptr', game_build=build,
                                        source='critical_overpower criticaloverpower')
        row = localize_report_summary(raw, typed_symbols=typed, spell_meta=meta)['sample_sequence'][0]
        self.assertEqual(row['action'], '致命压制')
        self.assertTrue(row['icon_url'].endswith('3c59e0140771e7d74b30f728d37715381e4a21e8388ea42595680e520134c6dd.webp'))
        self.assertTrue(row['description'].startswith('提高伤害'))
        self.assertEqual(len(row['description']), 600)

    def test_localized_names_preserve_spell_links_and_equipment_snapshot(self):
        from botend.services.simc_result_analysis import _report_catalog, _bind_report_gear
        from unittest.mock import patch
        effects = 'ilevel: 389, stats: { +12 Crit }, item effects: { equip: Venomcursed Ascendance , use: Other }'
        raw = {'abilities': [{'name': 'Void Blast (_aoe)', 'spell_id': '1325375'}],
               'buffs': {'dynamic': [{'name': 'Venomcursed Ascendance', 'spell_id': '1317581'}]},
               'sample_sequence': [{'action': 'Waiting', 'buffs': 'venomcursed_ascendance(2)'}],
               'sections': [{'key': 'gear', 'tables': [{'rows': [
                   [{}, {'text': 'Feet'}, {'item_id': 281759, 'text': "Slaughterfiend's Skullcrushers"}],
                   [{'text': effects, 'effect_links': [[1317582, 'Venomcursed Ascendance'], [1236701, 'Other']],
                     'spell_id': 1317582, 'spell_ids': [1317582, 1236701]}]]}]},
                   {'key': 'profile', 'text_blocks': ['actions=void_blast']}]}
        with patch('botend.services.wow_spell_display.SpellDisplayReader') as reader:
            reader.return_value.get.side_effect = lambda sid, **kw: {'name_zh': '本版效果'} if sid == 1317582 else {}
            _, meta = _report_catalog(raw, '', False)
        report = localize_report_summary(raw, spell_meta=meta)
        self.assertEqual(report['abilities'][0]['name'], '虚空冲击（范围伤害）')
        self.assertEqual(report['sample_sequence'][0]['buffs'], '毒咒飞升(2)')
        rows = report['sections'][0]['tables'][0]['rows']
        item = dict(display_name='Skullcrushers', display_icon='/feet.jpg')
        _bind_report_gear(rows, {('feet', 281759): item}, report['spell_catalog'], {})
        self.assertEqual(item['display_name'], '屠戮之鬼的碎颅战靴')
        self.assertIn('本版效果', item['tooltip_text'])
        self.assertIn('+12 暴击', item['tooltip_text'])
        self.assertEqual(rows[1][0]['text'], effects)
        self.assertEqual([x['spell_id'] for x in rows[1][0]['display_parts'] if 'spell_id' in x], [1317582, 1236701])
        self.assertEqual(report['sections'][1], raw['sections'][1])

    def test_installed_spell_files_backfill_damage_and_buffs(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from botend.models import WowTalentVersion
        from botend.services.combat_replay_activity import _installed_spell_files, _file_icon_names
        from botend.services.simc_result_analysis import _report_catalog

        raw = {'abilities': [{'name': 'Rune of Critical Mass', 'spell_id': 1325431}],
               'buffs': {'dynamic': [{'name': 'Venomcursed Ascendance', 'spell_id': 1317581}]},
               'sample_sequence': [{'action': 'rune_of_critical_mass', 'buffs': 'venomcursed_ascendance'}]}
        with TemporaryDirectory() as folder:
            Path(folder, 'SpellMisc.csv').write_text(
                'SpellID,DifficultyID,SpellIconFileDataID,ActiveIconFileDataID\n'
                '1325431,0,7554223,0\n1317581,0,5764920,0\n', encoding='utf8')
            Path(folder, 'file_data_icon_cache.csv').write_text(
                'FileDataID,IconName\n7554223,inv_12_dh_void_ability_wastenot\n', encoding='utf8')
            WowTalentVersion.objects.update_or_create(key='retail', defaults=dict(
                branch='retail', is_active=True, status='active', source_dir=folder))
            caches = (_installed_spell_files, _file_icon_names)
            before = [cache.cache_info().misses for cache in caches]
            for _ in range(2):
                symbols, meta = _report_catalog(raw, '', False)
                report = localize_report_summary(raw, typed_symbols=symbols, spell_meta=meta)
                self.assertIn('inv_12_dh_void_ability_wastenot', report['abilities'][0]['icon_url'])
                step = report['sample_sequence'][0]
                key = step['buff_items'][0]['key']
                self.assertIn('inv_ability_poison_debuff', report['spell_catalog'][key]['icon_url'])
                self.assertEqual(report['buffs']['dynamic'][0]['icon_url'], report['spell_catalog'][key]['icon_url'])
            self.assertEqual([cache.cache_info().misses for cache in caches], [n + 1 for n in before])

    def test_ring_effect_uses_equipped_enchantment_only(self):
        from unittest.mock import patch
        from botend.services.simc_result_analysis import _report_build
        scroll = 'https://oss.wowdaily.cn/wow_icons_oss/small/inv_12_profession_enchanting_enchantedvellum_blue.jpg'
        for enchant_id in (7967, 1234):
            report = {'sections': [{'key': 'profile', 'text_blocks': ['finger1=ring,id=42']}],
                      'spell_catalog': {'id:1236701': {'icon_url': '/trade_engineering.jpg'}}}
            gear = dict(slot='finger1', item_id=42, item_level=344, name='Ring', display_name='戒指',
                        enchant=dict(enchantment_id=enchant_id, icon_url=scroll, display_name='附魔'))
            with patch('botend.services.simc_player_config.parse_manual_player_config',
                       return_value={'equipment': [gear]}):
                _report_build(report, '', False)
            self.assertEqual(report['spell_catalog']['id:1236701']['icon_url'],
                             scroll if enchant_id == 7967 else '/trade_engineering.jpg')

    def test_sequence_catalog_modifiers_and_controls(self):
        from botend.services.simc_result_analysis import _report_source
        raw = {'sample_sequence': [{'action': 'Waiting', 'action_list': 'sanlayn',
                'buffs': 'rage_stacks (7), rage_penalty_Vers, rage_2, rage_echo'},
                {'action': 'use_item_rage'}]}
        self.assertIn('rage', _report_source(raw).split())
        report = localize_report_summary(raw, typed_symbols={('buff', 'rage'): {
            'name': '激怒', 'icon': '/rage.webp', 'description': '造成额外伤害'}})
        wait, item = report['sample_sequence']
        self.assertEqual((wait['action'], wait['action_list']), ('等待', '萨莱因'))
        self.assertIn('冷却', wait['description'])
        self.assertEqual(item['action'], '使用物品 · 激怒')
        self.assertEqual(wait['buffs'], '激怒（层数） (7), 激怒（全能惩罚）, 激怒（#2）, 激怒（回响）')
        for ref in wait['buff_items']:
            self.assertNotIn('description', ref)
            self.assertEqual(report['spell_catalog'][ref['key']]['icon_url'], '/rage.webp')

    def test_ptr_section_tooltip(self):
        from unittest.mock import patch
        from botend.services.simc_result_analysis import _report_catalog
        raw = {'sections': [{'tables': [{'rows': [[{'spell_id': 2457}]]}]}]}
        with patch('botend.services.wow_spell_display.SpellDisplayReader') as reader, patch(
                'botend.services.simc_ptr_spell_tooltips.open_ptr_spell_tooltips') as tips, patch(
                'botend.services.simc_apl.readable.display_symbols', return_value={}), patch(
                'botend.services.combat_replay_activity.spell_icons', return_value={}):
            reader.return_value.get.return_value = {'name_zh': '战斗姿态'}
            tips.return_value.__enter__.return_value.display_texts.return_value = {2457: ('进入战斗姿态。', '')}
            _, meta = _report_catalog(raw, 'warrior_arms', True)
        entry = localize_report_summary(raw, spell_meta=meta)['spell_catalog']['id:2457']
        self.assertEqual(entry['description'], '进入战斗姿态。')

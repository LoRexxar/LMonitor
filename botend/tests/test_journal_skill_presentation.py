from django.template.loader import render_to_string
from django.test import SimpleTestCase
from bs4 import BeautifulSoup

from botend.services.journal_service import compile_journal
from botend.services.journal_snapshot import project_difficulty, filter_skills
from botend.tests.test_adventure_journal import fixture
from botend.templatetags.site_images import journal_art_url
from botend.services.journal_skill_art import section_icon_urls


class JournalSkillPresentationTests(SimpleTestCase):
    def test_section_art_precedence_and_text_only_phase(self):
        tables = fixture()
        child = tables['JournalEncounterSection'][2]
        child['IconFlags'] = str(4 | 16 | 32 | 64)
        tables['SpellMisc'] = [{'SpellID': '100', 'DifficultyID': '0', 'SpellIconFileDataID': '136025'}]
        for explicit, expected in [(0, 136025), (135735, 135735)]:
            with self.subTest(explicit=explicit):
                child['IconFileDataID'] = explicit
                rows, catalog, _ = compile_journal(tables)
                phase, = filter_skills(project_difficulty(rows[0]['encounters'][0], 2), 'healer')['skills']
                self.assertEqual(phase['icon'], 0)
                self.assertEqual(phase['children'][0]['icon'], expected)
                self.assertIn(expected, catalog['art_ids'])
                doc = BeautifulSoup(render_to_string('portal/_journal_skill.html', {'skill': phase}), 'html.parser')
                self.assertIsNone(doc.select_one('#skill-41 > summary img'))
                self.assertEqual([b.text for b in doc.select('#skill-42 summary [data-tag]')], ['致命', '重要', '可打断'])
                self.assertEqual(doc.select_one('#skill-42 summary [data-role]').text, '治疗')


    def test_catalogue_entry_is_only_visible_outside_preview(self):
        for has_preview, selected, visible in ((True, False, True), (True, True, False), (False, False, False)):
            with self.subTest(has_preview=has_preview, selected=selected):
                html = render_to_string('portal/adventure_journal.html', {
                    'release': {'counts': {}}, 'has_ptr_preview': has_preview, 'is_ptr_season': selected,
                    'ptr_season_label': '至暗之夜第 3 赛季 · 12.2 PTR', 'catalog_filter_data': {'rows': []},
                })
                doc = BeautifulSoup(html, 'html.parser')
                entries = doc.select('main a[href$="?tier=-122"]:not([hidden])')
                self.assertEqual(len(entries), int(visible))
                if visible:
                    self.assertIsNotNone(entries[0].find_parent(class_='journal-catalog-heading'))

    def test_only_released_art_is_an_image(self):
        # A real release receipt, not an invented CDN path.
        from botend.services.site_image_assets import published_image_map
        import re
        fid = next(int(m[1]) for k in published_image_map() if (m := re.fullmatch(r'/portal/adventure-journal/art/(\d+)/\?v=2', k)))
        for val in (fid, 0, 9999999999, 'https://example.org/fake.png'):
            row = {'icon': val, 'id': 77, 'title': '晶体投掷'}
            row['icon_url'] = section_icon_urls([row]).get(val, '')
            doc = BeautifulSoup(render_to_string('portal/_journal_skill.html', {'skill': row}), 'html.parser')
            img = doc.select_one('summary img')
            if val == fid:
                self.assertIsNotNone(img)
                self.assertEqual(img['src'], journal_art_url(fid))
                self.assertEqual(img['alt'], '')
            else:
                self.assertIsNone(img)

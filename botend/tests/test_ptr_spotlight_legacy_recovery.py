import hashlib
import json
from urllib.parse import urlencode

from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from botend.models import DashboardUserGroup, PtrSpotlightItem, PtrSpotlightSettings


def previous_revision(key, value, fields):
    # 612bdeed / pre-countdown document editor: deliberately not the live form helper.
    state = [key, value, False, fields]
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


class LegacyDocumentRecoveryTests(TestCase):
    def setUp(self):
        editor = get_user_model().objects.create_user('legacy-editor', is_staff=True)
        DashboardUserGroup.objects.create(name='navigation', permission_codes=['portal.navigation']).users.add(editor)
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(editor)
        self.base = reverse('dashboard_ptr_spotlight')
        self.client.get(self.base + 'tools/?new=tool')
        self.csrf = self.client.cookies['csrftoken'].value

    def test_invalid_previous_item_form_recovers_bound_form_only_in_tools(self):
        initial = dict(title='Original', description='published', url='/old/', icon='link', position=2, enabled=True)
        item = PtrSpotlightItem.objects.create(kind='tool', **initial)
        target = str(item.pk)
        revision = previous_revision('edit', target, initial)
        submitted = dict(initial, title='draft <A>', description='draft notes', icon='chart',
                         position=17, url='http://example.org/invalid', revision=revision,
                         csrfmiddlewaretoken=self.csrf, action='save')
        del submitted['enabled']
        response = self.client.post(self.base + '?edit=' + target, submitted)
        self.assertEqual(response.status_code, 400)
        self.assertTemplateUsed(response, 'dashboard/index.html')
        doc = BeautifulSoup(response.content, 'html.parser')
        self.assertTrue(doc.select_one('#sidebar [data-dashboard-section="ptr-spotlight-tools"]'))
        self.assertEqual(len(doc.select('form[data-ptr-form]')), 1)
        panel = doc.select_one('#ptr-spotlight-tools')
        form = panel.select_one('[data-ptr-content] form')
        for name in ('title', 'revision', 'url', 'position'):
            self.assertEqual(form.select_one(f'[name={name}]')['value'], str(submitted[name]))
        self.assertEqual(form.select_one('textarea[name=description]').get_text().strip(), submitted['description'])
        self.assertEqual(form.select_one('[name=icon] option[selected]')['value'], 'chart')
        self.assertFalse(form.select_one('[name=enabled]').has_attr('checked'))
        self.assertIn('HTTPS', form.select_one('[name=url]').parent.select_one('.errorlist').get_text())
        self.assertTrue(form.select_one('[value=delete][data-ptr-confirm]'))
        item.refresh_from_db()
        self.assertEqual(item.title, initial['title'])
        # Another tab sees stored data, not a session-wide draft.
        endpoint = self.base + 'tools/?edit=' + target
        self.assertNotContains(self.client.get(endpoint), submitted['description'])
        self.assertEqual(self.client.post(endpoint, dict(submitted, url='/corrected/')).status_code, 200)
        item.refresh_from_db()
        self.assertEqual((item.title, item.url, item.enabled), (submitted['title'], '/corrected/', False))

    def test_pre_countdown_settings_conflict_links_to_current_form_without_rebasing(self):
        initial = dict(title='Old title', news_heading='News', tools_heading='Tools', enabled=True, auto_news=True)
        PtrSpotlightSettings.objects.update_or_create(pk=1, defaults={**initial, 'countdown_label': 'Retain this'})
        response = self.client.post(self.base + '?settings=1', {
            **initial, 'title': 'Do not publish', 'revision': previous_revision('settings', '1', initial),
            'action': 'save', 'csrfmiddlewaretoken': self.csrf,
        })
        self.assertEqual(response.status_code, 409)
        self.assertTemplateUsed(response, 'dashboard/index.html')
        doc = BeautifulSoup(response.content, 'html.parser')
        panel = doc.select_one('#ptr-spotlight-settings [data-ptr-content]')
        self.assertIn('已变化', panel.select_one('[role=alert]').get_text())
        self.assertIsNone(panel.select_one('form'))
        link = panel.select_one('a[href]')['href']
        self.assertEqual(link, reverse('dashboard') + '?' + urlencode({
            'section': 'ptr-spotlight-settings', 'ptr_target': 'settings:1',
        }))
        self.assertEqual(self.client.get(link).status_code, 200)
        settings = PtrSpotlightSettings.objects.get(pk=1)
        self.assertEqual((settings.title, settings.countdown_label), ('Old title', 'Retain this'))

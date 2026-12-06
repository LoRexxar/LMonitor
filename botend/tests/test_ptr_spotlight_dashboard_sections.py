from django.contrib.auth import get_user_model
from django.test import TestCase

from botend.models import DashboardUserGroup


class PtrSpotlightDashboardSectionTests(TestCase):
    sections = ('ptr-spotlight-settings', 'ptr-spotlight-news', 'ptr-spotlight-tools')

    def test_section_access_and_sidebar_use_both_existing_gates(self):
        navigation = DashboardUserGroup.objects.create(name='Navigation', permission_codes=['portal.navigation'])
        other = DashboardUserGroup.objects.create(name='Other', permission_codes=['news.index'])
        for name, staff, admin, group, allowed in [
            ('editor', True, False, navigation, True),
            ('reader', False, False, navigation, False),
            ('staff', True, False, other, False),
            ('admin', False, True, None, True),
        ]:
            with self.subTest(name=name):
                user = get_user_model().objects.create_user(name, is_staff=staff, is_superuser=admin)
                if group:
                    group.users.add(user)
                self.client.force_login(user)
                landing = self.client.get('/dashboard/', {'section': 'portal-navigation' if group == navigation or admin else 'news'})
                self.assertTemplateUsed(landing, 'dashboard/index.html')
                if group == navigation or admin:
                    self.assertContains(landing, 'data-section="portal-navigation"', count=1)
                for section in self.sections:
                    direct = self.client.get('/dashboard/', {'section': section})
                    if allowed:
                        self.assertContains(landing, f'data-dashboard-section="{section}"', count=1)
                        self.assertContains(direct, f'id="{section}"', count=1)
                        self.assertEqual(direct.context['dashboard_default_section'], section)
                    else:
                        self.assertNotContains(landing, f'data-dashboard-section="{section}"')
                        self.assertNotContains(landing, f'id="{section}"')
                        self.assertEqual(direct.status_code, 403)

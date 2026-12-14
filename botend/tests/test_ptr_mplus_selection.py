from datetime import datetime, timezone

from django.test import SimpleTestCase

from botend.services.ptr_mplus_selection import select_spec_samples


class PtrUploadRegionSelectionTests(SimpleTestCase):
    def test_selects_one_run_across_upload_regions_per_realm_and_dungeon(self):
        now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        base = dict(class_name='Mage', spec_name='Fire', character_name='Sample', realm='Broxigar',
                    encounter_id=161195, fight_started_at=now, is_timed=True, keystone_level=15, dps=200)
        samples = [
            dict(base, region='us', report_code='us', dps=900),
            dict(base, region='eu', report_code='eu', realm='broxi-gar', keystone_level=18),
            dict(base, region='cn', report_code='cn', character_name='sample', keystone_level=17),
            dict(base, region='cn', report_code='other-dungeon', encounter_id=60725),
            dict(base, region='us', report_code='other-realm', realm='Anasterian'),
        ]
        selected = select_spec_samples(samples, as_of=now)['Mage', 'Fire']
        self.assertEqual([row['report_code'] for row in selected], ['eu', 'other-dungeon', 'other-realm'])

    def test_empty_realm_dedupes_repeated_names_within_the_same_dungeon(self):
        now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        base = dict(class_name='Mage', spec_name='Fire', character_name='角色', realm='',
                    encounter_id=161195, fight_started_at=now, is_timed=True, keystone_level=15, dps=200)
        samples = [
            dict(base, region='cn', report_code='cn'),
            dict(base, region='us', report_code='us', keystone_level=17),
            dict(base, region='cn', report_code='known-realm', realm='Broxigar'),
            dict(base, region='cn', report_code='other-dungeon', encounter_id=60725),
        ]
        selected = select_spec_samples(samples, as_of=now)['Mage', 'Fire']
        self.assertEqual([row['report_code'] for row in selected], ['us', 'known-realm', 'other-dungeon'])

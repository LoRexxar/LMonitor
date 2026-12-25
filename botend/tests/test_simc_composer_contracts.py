"""SimC Composer 当前语义契约测试。

这些测试只验证 Composer 的语义槽解析和模板渲染。任务/Worker 的执行契约由
reference worker/API 测试覆盖；本模块不再制造保存正文、hash 或 manifest 的冻结任务。
"""
from django.contrib.auth.models import User
from django.test import TestCase

from botend.models import SimcApl, SimcContentTemplate, SimcProfile
from botend.services.simc_composer import SimcComposer


class ComposerTestCase(TestCase):
    spec = "fury"
    spec_key = "warrior_fury"
    class_name = "warrior"

    def setUp(self):
        self.user = User.objects.create_user(username=self.id().replace(".", "_")[-120:])

    def template(self, content="{player_identity}\n{talents}\n{equipment}\n{action_list}\n{output_options}", **kwargs):
        defaults = {
            "source": SimcContentTemplate.SOURCE_USER,
            "spec": self.spec_key,
            "content": content,
            "is_active": True,
        }
        defaults.update(kwargs)
        return SimcContentTemplate.objects.create(**defaults)

    def default_equipment(self, content=None, **kwargs):
        defaults = {
            "user_id": None,
            "source": SimcProfile.SOURCE_SIMC_UPSTREAM,
            "system_key": f"simc_upstream:{self.spec_key}",
            "spec": self.spec_key,
            "class_name": self.class_name,
            "name": "Default player",
            "player_config_mode": "manual_equipment",
            "player_equipment": content or 'warrior="TemplateActor"\nspec=fury\nhead=,id=999999',
            "is_active": True,
        }
        defaults.update(kwargs)
        return SimcProfile.objects.create(**defaults)

    def apl(self, content="actions=/bloodthirst", **kwargs):
        defaults = {
            "name": "Default APL",
            "spec": self.spec_key,
            "class_name": self.class_name,
            "content": content,
            "source": "simc_upstream",
            "is_system": True,
            "is_active": True,
        }
        defaults.update(kwargs)
        return SimcApl.objects.create(**defaults)

    def compose(self, template, **overrides):
        request = {
            "spec": self.spec,
            "base_template_id": template.id,
            "player_import_mode": "manual_equipment",
            "player_equipment": f'{self.class_name}="Player"\nspec={self.spec}\nhead=,id=212048',
            "_result_file_path": "simc/result.html",
        }
        request.update(overrides)
        return SimcComposer(self.user.id).compose(request)


class SimcComposerEquipmentSlotResolutionTests(ComposerTestCase):
    def setUp(self):
        super().setUp()
        self.base = self.template()
        self.default_equipment()

    def test_frozen_omnium_and_independent_build_are_composed_once(self):
        from botend.services.simc_task_service import _build_profile_payload

        expected = (
            'rune_of_unleashed_fire/rune_of_voidtainted_shell/rune_of_lingering/'
            'rune_of_the_versatile_warrior/rune_of_overload/rune_of_empowerment/rune_of_critical_mass'
        )
        for raw in (expected, '136822:1/136816/136817/136820:1/141201/141294/141198'):
            with self.subTest(raw=raw):
                profile = SimcProfile(name='万奥', spec=self.spec_key, player_config_mode='manual_equipment',
                                      player_equipment='warrior="Player"\nspec=fury\nhead=,id=212048\n'
                                                       'talents=STALE\nomnium_talents=136825\nomnium_talents=' + raw)
                frozen = _build_profile_payload(profile)
                content, _, error = self.compose(
                    self.base, player_equipment=frozen['player_equipment'], talent='INDEPENDENT_BUILD',
                )
                self.assertIsNone(error)
                self.assertEqual(
                    [line for line in content.splitlines() if line.startswith(('talents=', 'omnium_talents='))],
                    ['talents=INDEPENDENT_BUILD', 'omnium_talents=' + expected],
                )

    def test_manual_equipment_emits_explicit_stat_overrides(self):
        base = self.base
        base.content = (
            '{player_identity}\n{equipment}\n{stat_overrides}\n'
            '{action_list}\n{simulation_options}\n{output_options}'
        )
        base.save(update_fields=['content'])
        content, _, error = self.compose(
            base, gear_strength=93330, gear_crit=10730, gear_haste=18641,
            gear_mastery=21785, gear_versatility=6757,
        )

        self.assertIsNone(error)
        self.assertEqual(content.splitlines().count('gear_strength=93330'), 1)
        self.assertEqual(content.splitlines().count('gear_crit_rating=10730'), 1)
        self.assertEqual(content.splitlines().count('gear_haste_rating=18641'), 1)
        self.assertEqual(content.splitlines().count('gear_mastery_rating=21785'), 1)
        self.assertEqual(content.splitlines().count('gear_versatility_rating=6757'), 1)

    def test_attribute_only_emits_every_explicit_stat_override(self):
        base = self.base
        base.content = (
            '{player_identity}\n{equipment}\n{stat_overrides}\n'
            '{action_list}\n{simulation_options}\n{output_options}'
        )
        base.save(update_fields=['content'])
        content, _, error = self.compose(
            base, player_import_mode='attribute_only', gear_strength=93330,
            gear_crit=None, gear_haste=678, gear_mastery=None,
            gear_versatility=456,
        )

        self.assertIsNone(error)
        self.assertEqual(content.splitlines().count('gear_strength=93330'), 1)
        self.assertIn('gear_haste_rating=678', content)
        self.assertIn('gear_versatility_rating=456', content)
        self.assertNotIn('gear_crit_rating=', content)
        self.assertNotIn('gear_mastery_rating=', content)

    def test_explicit_raid_buffs_render_all_managed_overrides_and_empty_really_clears(self):
        base = self.base
        base.content = '{player_identity}\n{equipment}\n{simulation_options}\n{output_options}'
        base.save(update_fields=['content'])

        selected, _, error = self.compose(
            base, raid_buffs=['arcane_intellect', 'battle_shout'],
        )
        self.assertIsNone(error)
        self.assertIn('override.arcane_intellect=1', selected)
        self.assertIn('override.battle_shout=1', selected)
        self.assertIn('override.mark_of_the_wild=0', selected)

        cleared, _, error = self.compose(base, raid_buffs=[])
        self.assertIsNone(error)
        self.assertIn('optimal_raid=0', cleared)
        self.assertIn('override.arcane_intellect=0', cleared)
        self.assertIn('override.battle_shout=0', cleared)

        mage_default, _, error = self.compose(
            base, spec='arcane', _trusted_class_name='mage',
            player_equipment='mage="Player"\nspec=arcane\nhead=,id=212048',
        )
        self.assertIsNone(error)
        self.assertIn('override.arcane_intellect=1', mage_default)
        self.assertIn('override.battle_shout=0', mage_default)

        warrior_default, _, error = self.compose(base, spec='warrior_fury')
        self.assertIsNone(error)
        self.assertIn('override.arcane_intellect=0', warrior_default)
        self.assertIn('override.battle_shout=1', warrior_default)

        rogue_default, _, error = self.compose(
            base, spec='outlaw', _trusted_class_name='rogue',
            player_equipment='rogue="Player"\nspec=outlaw\nhead=,id=212048',
        )
        self.assertIsNone(error)
        self.assertIn('override.arcane_intellect=0', rogue_default)
        self.assertIn('override.battle_shout=0', rogue_default)

    def test_class_raid_buff_can_be_combined_with_explicit_extra_buffs(self):
        self.base.content = '{player_identity}\n{equipment}\n{simulation_options}\n{output_options}'
        self.base.save(update_fields=['content'])

        combined, _, error = self.compose(
            self.base,
            spec='arcane',
            _trusted_class_name='mage',
            player_equipment='mage="Player"\nspec=arcane\nhead=,id=212048',
            use_class_raid_buff=True,
            raid_buffs=['bloodlust'],
        )
        self.assertIsNone(error)
        self.assertIn('override.arcane_intellect=1', combined)
        self.assertIn('override.bloodlust=1', combined)
        self.assertIn('override.battle_shout=0', combined)

        extras_only, _, error = self.compose(
            self.base,
            spec='arcane',
            _trusted_class_name='mage',
            player_equipment='mage="Player"\nspec=arcane\nhead=,id=212048',
            use_class_raid_buff=False,
            raid_buffs=['bloodlust'],
        )
        self.assertIsNone(error)
        self.assertIn('override.arcane_intellect=0', extras_only)
        self.assertIn('override.bloodlust=1', extras_only)

    def test_manual_equipment_removes_stale_template_stat_overrides(self):
        self.base.content = (
            '{player_identity}\n{equipment}\ngear_strength=93330\n'
            'gear_crit_rating=10730\n{simulation_options}\n{output_options}'
        )
        self.base.save(update_fields=['content'])

        content, _, error = self.compose(self.base)

        self.assertIsNone(error)
        self.assertNotIn('gear_strength=', content)
        self.assertNotIn('gear_crit_rating=', content)

    def test_battlenet_null_strength_removes_stale_template_override(self):
        self.base.content = (
            'warrior="Legacy"\nspec=fury\ngear_strength=93330\n'
            '{action_list}\n{simulation_options}\n{output_options}'
        )
        self.base.save(update_fields=['content'])

        content, _, error = self.compose(
            self.base,
            player_import_mode='battlenet',
            player_equipment='',
            battlenet_region='eu',
            battlenet_realm='kazzak',
            battlenet_character='tester',
            gear_strength=None,
        )

        self.assertIsNone(error)
        self.assertNotIn('gear_strength=', content)
        self.assertNotIn('warrior="Legacy"', content)

    def test_authoritative_validation_uses_service_template_and_requested_apl(self):
        from types import SimpleNamespace

        profile = SimpleNamespace(
            spec='fury', player_config_mode='manual_equipment',
            player_equipment='warrior="Validator"\nspec=fury\nhead=,id=212048',
            talent='BUILD', battlenet_region='', battlenet_realm='',
            battlenet_character='', gear_crit=1, gear_haste=2,
            gear_mastery=3, gear_versatility=4,
        )
        content = SimcComposer(self.user.id).compose_validation_input(
            profile, 'actions=/bloodthirst')
        self.assertIn('warrior="Validator"', content)
        self.assertIn('actions=/bloodthirst', content)
        self.assertIn('html=validation-result.html', content)

    def test_saved_profile_talent_overrides_embedded_manual_export_talent(self):
        from types import SimpleNamespace

        profile = SimpleNamespace(
            spec='balance', class_name='druid_balance', use_ptr=True,
            player_config_mode='manual_equipment',
            player_equipment=(
                'ptr=1\ndruid="Validator"\nspec=balance\n'
                'talents=sSTALE_EXPORT_BUILD\n'
                'omnium_talents=136822:1/136819:1\n'
                'head=,id=212048'
            ),
            talent='CANONICAL_PROFILE_BUILD', battlenet_region='', battlenet_realm='',
            battlenet_character='', gear_crit=None, gear_haste=None,
            gear_mastery=None, gear_versatility=None,
        )

        content = SimcComposer(self.user.id).compose_validation_input(
            profile, 'actions=/wrath')

        self.assertEqual(content.splitlines().count('ptr=1'), 1)
        self.assertIn('talents=CANONICAL_PROFILE_BUILD', content)
        self.assertIn('omnium_talents=136822:1/136819:1', content)
        self.assertNotIn('sSTALE_EXPORT_BUILD', content)

    def test_ptr_profile_validation_uses_ptr_database(self):
        from types import SimpleNamespace

        profile = SimpleNamespace(
            spec='fury', use_ptr=True, player_config_mode='manual_equipment',
            player_equipment='warrior="Validator"\nspec=fury\nhead=,id=212048',
            talent='', battlenet_region='', battlenet_realm='', battlenet_character='',
            gear_crit=None, gear_haste=None, gear_mastery=None, gear_versatility=None,
        )

        content = SimcComposer(self.user.id).compose_validation_input(
            profile, 'actions=/bloodthirst')

        self.assertEqual(content.splitlines().count('ptr=1'), 1)
        self.assertLess(content.index('ptr=1'), content.index('warrior="Validator"'))

    def test_simulation_options_render_ptr_only_when_frozen_profile_requests_it(self):
        ptr_template = self.template(
            content='{simulation_options}\n{player_identity}\n{equipment}\n{action_list}\n{output_options}',
            name='PTR option template', owner_user_id=self.user.id,
        )

        ptr_content, _, ptr_error = self.compose(ptr_template, use_ptr=True)
        live_content, _, live_error = self.compose(ptr_template, use_ptr=False)
        legacy_content, _, legacy_error = self.compose(ptr_template)

        self.assertIsNone(ptr_error)
        self.assertIsNone(live_error)
        self.assertIsNone(legacy_error)
        self.assertEqual(ptr_content.splitlines().count('ptr=1'), 1)
        self.assertNotIn('ptr=', live_content)
        self.assertNotIn('ptr=', legacy_content)

    def test_authoritative_validation_disambiguates_short_spec_with_trusted_class(self):
        from types import SimpleNamespace

        cases = (
            ('deathknight', 'frost'),
            ('paladin', 'protection'),
        )
        for class_name, spec in cases:
            with self.subTest(class_name=class_name, spec=spec):
                profile = SimpleNamespace(
                    spec=spec, class_name=class_name,
                    player_config_mode='manual_equipment',
                    player_equipment=(
                        f'{class_name}="Validator"\nspec={spec}\nhead=,id=212048'),
                    talent='', battlenet_region='', battlenet_realm='',
                    battlenet_character='', gear_crit=0, gear_haste=0,
                    gear_mastery=0, gear_versatility=0,
                )
                content = SimcComposer(self.user.id).compose_validation_input(
                    profile, 'actions=/auto_attack')
                self.assertIn(f'{class_name}="Validator"', content)
                self.assertIn(f'spec={spec}', content)

    def test_authoritative_validation_accepts_canonical_system_profile_spec(self):
        from types import SimpleNamespace

        profile = SimpleNamespace(
            spec='warrior_fury', class_name='warrior',
            player_config_mode='manual_equipment',
            player_equipment='warrior="Validator"\nspec=fury\nhead=,id=212048',
            talent='', battlenet_region='', battlenet_realm='',
            battlenet_character='', gear_crit=0, gear_haste=0,
            gear_mastery=0, gear_versatility=0,
        )

        content = SimcComposer(None).compose_validation_input(
            profile, 'actions=/bloodthirst')

        self.assertIn('warrior="Validator"', content)
        self.assertIn('spec=fury', content)
        self.assertIn('actions=/bloodthirst', content)

    def test_authoritative_validation_composes_canonical_wcl_full_export(self):
        from types import SimpleNamespace

        profile = SimpleNamespace(
            id=344, user_id=None,
            spec='deathknight_frost', class_name='deathknight_frost', use_ptr=True,
            player_config_mode='wcl',
            player_equipment=(
                '# WCL snapshot\nptr=1\ndeathknight=MID2_DeathKnight_Frost\n'
                'spec=frost\nlevel=90\nrace=orc\ndefault_actions=1\n'
                'class_talents=s207104:1\nspec_talents=s194912:1\n'
                'hero_talents=s444040:1\nhead=,id=271474,ilevel=334'
            ),
            talent='CANONICAL_WCL_BUILD_CODE',
            battlenet_region='', battlenet_realm='', battlenet_character='',
            gear_strength=None, gear_crit=None, gear_haste=None,
            gear_mastery=None, gear_versatility=None,
        )

        content = SimcComposer(None).compose_validation_input(
            profile, 'actions=/auto_attack')

        self.assertIn('deathknight=MID2_DeathKnight_Frost', content)
        self.assertIn('spec=frost', content)
        self.assertIn('talents=CANONICAL_WCL_BUILD_CODE', content)
        self.assertNotIn('class_talents=', content)
        self.assertNotIn('spec_talents=', content)
        self.assertNotIn('hero_talents=', content)
        self.assertIn('head=,id=271474,ilevel=334', content)
        self.assertEqual(content.splitlines().count('talents=CANONICAL_WCL_BUILD_CODE'), 1)
        self.assertEqual(content.splitlines().count('ptr=1'), 1)
        self.assertNotIn('default_actions=', content)

    def test_wcl_default_actions_cannot_override_frozen_apl(self):
        final, manifest, error = self.compose(
            self.base,
            player_import_mode='wcl',
            player_equipment=(
                'warrior="WCL_Player"\nspec=fury\nlevel=90\nrace=orc\n'
                'default_actions=1\nhead=,id=271474,ilevel=334'
            ),
            talent='FROZEN_BUILD',
            override_action_list='actions=/bloodthirst\nactions+=/rampage',
        )

        self.assertIsNone(error)
        self.assertNotIn('default_actions=', final)
        self.assertIn('actions=/bloodthirst', final)
        self.assertIn('actions+=/rampage', final)
        self.assertEqual(manifest.slots['action_list']['source'], 'user_override')

    def test_authoritative_validation_keeps_legacy_wcl_node_lists_without_build_code(self):
        from types import SimpleNamespace

        profile = SimpleNamespace(
            id=999, user_id=None,
            spec='deathknight_frost', class_name='deathknight_frost', use_ptr=True,
            player_config_mode='wcl',
            player_equipment=(
                'ptr=1\ndeathknight=Legacy_WCL\nspec=frost\nlevel=90\n'
                'class_talents=s207104:1\nspec_talents=s194912:1\n'
                'hero_talents=s444040:1\nhead=,id=271474,ilevel=334'
            ),
            talent='', battlenet_region='', battlenet_realm='', battlenet_character='',
            gear_strength=None, gear_crit=None, gear_haste=None,
            gear_mastery=None, gear_versatility=None,
        )

        content = SimcComposer(None).compose_validation_input(
            profile, 'actions=/auto_attack')

        self.assertIn('class_talents=s207104:1', content)
        self.assertIn('spec_talents=s194912:1', content)
        self.assertIn('hero_talents=s444040:1', content)
        self.assertNotIn('\ntalents=', content)

    def test_authoritative_validation_preserves_battlenet_actor_coordinates(self):
        from types import SimpleNamespace

        profile = SimpleNamespace(
            spec='fury', player_config_mode='battlenet', player_equipment='',
            talent='', battlenet_region='eu', battlenet_realm='kazzak',
            battlenet_character='Validator', gear_crit=0, gear_haste=0,
            gear_mastery=0, gear_versatility=0,
        )
        content = SimcComposer(self.user.id).compose_validation_input(
            profile, 'actions=/bloodthirst')
        self.assertIn('armory=eu,kazzak,Validator', content)
        self.assertIn('actions=/bloodthirst', content)

    def test_manual_equipment_blocks_default_equipment(self):
        final, manifest, error = self.compose(self.base)
        self.assertIsNone(error)
        self.assertIn("id=212048", final)
        self.assertNotIn("id=999999", final)
        self.assertEqual(manifest.slots["equipment"]["source"], "manual_equipment")

    def test_addon_export_blocks_default_and_is_split_into_slots(self):
        export = (
            'warrior="AddonPlayer"\nspec=fury\nlevel=80\nrace=orc\n'
            "talents=BUILD\nhead=,id=111111\nactions=/charge"
        )
        final, manifest, error = self.compose(
            self.base, player_import_mode="addon_full_export", player_equipment=export
        )
        self.assertIsNone(error)
        self.assertIn('warrior="AddonPlayer"', final)
        self.assertIn("talents=BUILD", final)
        self.assertIn("id=111111", final)
        self.assertIn("actions=/charge", final)
        self.assertNotIn("id=999999", final)
        for slot in ("player_identity", "talents", "equipment", "action_list"):
            self.assertEqual(manifest.slots[slot]["source"], "addon_export")
        self.assertEqual(sum(line.startswith("head=") for line in final.splitlines()), 1)

    def test_empty_armory_equipment_occupies_slot_without_fallback(self):
        final, manifest, error = self.compose(
            self.base,
            player_import_mode="battlenet",
            player_equipment="",
            battlenet_region="us",
            battlenet_realm="area-52",
            battlenet_character="testchar",
            _server_preflight={"character": {"class": "warrior", "spec": "fury"}},
        )
        self.assertIsNone(error)
        self.assertIn("armory=us,area-52,testchar", final)
        self.assertNotIn("id=999999", final)
        self.assertEqual(manifest.slots["equipment"]["source"], "battlenet_armory")
        self.assertEqual(manifest.slots["equipment"]["status"], "empty")

    def test_saved_battlenet_snapshot_composes_without_live_armory(self):
        snapshot = (
            'warrior="Snapshotter"\nlevel=80\nrace=orc\nspec=fury\n'
            'head=,id=212048,bonus_id=10255/10390,enchant_id=7352,gem_id=213743\n'
            'main_hand=,id=222222'
        )
        final, manifest, error = self.compose(
            self.base,
            player_import_mode="battlenet",
            player_equipment=snapshot,
            talent="FROZEN_BUILD",
            battlenet_region="eu",
            battlenet_realm="Kazzak",
            battlenet_character="Snapshotter",
        )
        self.assertIsNone(error)
        self.assertIn('warrior="Snapshotter"', final)
        self.assertIn('head=,id=212048', final)
        self.assertIn('talents=FROZEN_BUILD', final)
        self.assertNotIn('armory=', final)
        self.assertEqual(manifest.slots["player_identity"]["source"], "battlenet_snapshot")
        self.assertEqual(manifest.slots["equipment"]["source"], "battlenet_snapshot")


class SimcComposerIdentitySlotResolutionTests(ComposerTestCase):
    def setUp(self):
        super().setUp()
        self.base = self.template()

    def test_matching_battlenet_identity_composes_one_armory_actor(self):
        final, _, error = self.compose(
            self.base,
            player_import_mode="battlenet",
            player_equipment="",
            battlenet_region="us",
            battlenet_realm="area-52",
            battlenet_character="testchar",
            _server_preflight={"character": {"class": "warrior", "spec": "fury"}},
        )
        self.assertIsNone(error)
        self.assertEqual([line for line in final.splitlines() if line.startswith("armory=")],
                         ["armory=us,area-52,testchar"])

    def test_class_qualified_spec_matches_short_spec_in_manual_export(self):
        final, _, error = self.compose(
            self.base,
            spec="warrior_arms",
            player_import_mode="manual_equipment",
            player_equipment='warrior="Benchmark"\nspec=arms\nhead=,id=212048',
        )
        self.assertIsNone(error)
        self.assertIn('warrior="Benchmark"', final)
        self.assertIn("spec=arms", final)

    def test_battlenet_identity_replaces_static_actor_in_legacy_base_template(self):
        self.base.content = (
            'warrior="LMonitor_SimC"\n'
            'spec={spec}\n'
            'level=80\n'
            'race=mechagnome\n'
            'role=attack\n'
            'position=back\n'
            'fight_style={fight_style}\n'
            'max_time={time}\n'
            'html={result_file}\n'
            'desired_targets={target_count}\n\n'
            'talents={talent}\n'
            'potion=tempered_potion_3\n'
            'flask=flask_of_alchemical_chaos_3\n'
            'food=the_sushi_special\n'
            'augmentation=crystallized\n'
            'temporary_enchant=main_hand:algari_mana_oil_3\n\n'
            '{player_config}\n\n'
            '{action_list}'
        )
        self.base.save(update_fields=["content"])
        final, _, error = self.compose(
            self.base,
            player_import_mode="battlenet",
            player_equipment="",
            battlenet_region="eu",
            battlenet_realm="Blackmoore",
            battlenet_character="Zornfalte",
            _server_preflight={"character": {"class": "warrior", "spec": "fury"}},
        )
        self.assertIsNone(error)
        self.assertIn("armory=eu,Blackmoore,Zornfalte", final)
        self.assertNotIn('warrior="LMonitor_SimC"', final)
        for stale_player_line in (
            'spec=fury', 'level=80', 'race=mechagnome', 'role=attack', 'position=back',
            'talents=', 'potion=tempered_potion_3', 'flask=flask_of_alchemical_chaos_3',
            'food=the_sushi_special', 'augmentation=crystallized',
            'temporary_enchant=main_hand:algari_mana_oil_3',
        ):
            self.assertNotIn(stale_player_line, final)
        lines = [line.strip() for line in final.splitlines() if line.strip()]
        self.assertEqual(lines.count("armory=eu,Blackmoore,Zornfalte"), 1)
        self.assertIn('fight_style=Patchwerk', lines)
        self.assertIn('desired_targets=1', lines)

    def test_default_full_health_does_not_emit_actor_scoped_enemy_option(self):
        self.base.content = '{simulation_options}\n{player_identity}\n{equipment}\n{output_options}'
        self.base.save(update_fields=['content'])
        final, _, error = self.compose(self.base, enemy_initial_health_percentage=100)
        self.assertIsNone(error)
        self.assertNotIn('enemy_initial_health_percentage=100', final.splitlines())

    def test_initial_target_health_percentage_overrides_the_default_full_health(self):
        self.base.content = '{player_identity}\n{equipment}\n{simulation_options}\n{output_options}'
        self.base.save(update_fields=['content'])
        final, _, error = self.compose(
            self.base,
            enemy_initial_health_percentage=20,
        )
        self.assertIsNone(error)
        self.assertIn('enemy_initial_health_percentage=20', final.splitlines())

    def test_battlenet_spec_conflict_is_rejected(self):
        final, manifest, error = self.compose(
            self.base,
            spec="arms",
            player_import_mode="battlenet",
            player_equipment="",
            battlenet_region="us",
            battlenet_realm="area-52",
            battlenet_character="testchar",
            _server_preflight={"character": {"class": "warrior", "spec": "fury"}},
        )
        self.assertIsNone(final)
        self.assertIsNone(manifest)
        self.assertIn("冲突", error)

    def test_battlenet_class_conflict_is_rejected(self):
        final, _, error = self.compose(
            self.base,
            spec="fire",
            player_import_mode="battlenet",
            player_equipment="",
            battlenet_region="us",
            battlenet_realm="area-52",
            battlenet_character="testchar",
            _server_preflight={"character": {"class": "warrior", "spec": "fire"}},
        )
        self.assertIsNone(final)
        self.assertIn("冲突", error)

    def test_export_spec_conflict_is_rejected(self):
        final, _, error = self.compose(
            self.base,
            spec="arms",
            player_import_mode="addon_full_export",
            player_equipment='warrior="Player"\nspec=fury\nhead=,id=1',
        )
        self.assertIsNone(final)
        self.assertIn("冲突", error)

    def test_player_export_keeps_all_valid_profile_fields_when_split(self):
        parsed = SimcComposer(self.user.id)._parse_player_export(
            'warrior="炎色雷灬"\n'
            'level=90\n'
            'race=orc\n'
            'region=cn\n'
            'server=死亡之翼\n'
            'role=attack\n'
            'professions=enchanting=100/jewelcrafting=100\n'
            'spec=fury\n'
            'tabard=,id=35279,content_tuning=394\n'
            'head=,id=249952\n'
        )
        self.assertIn('region=cn', parsed['identity'])
        self.assertIn('server=死亡之翼', parsed['identity'])
        self.assertIn('tabard=,id=35279,content_tuning=394', parsed['equipment'])

    def test_legacy_singular_talent_directive_is_canonicalized_for_simc(self):
        parsed = SimcComposer(self.user.id)._parse_player_export(
            'demonhunter="Legacy"\n'
            'level=90\n'
            'spec=havoc\n'
            'talent=LEGACY_BUILD\n'
            'head=,id=249952\n'
        )
        self.assertEqual(parsed['talents'], 'talents=LEGACY_BUILD')

    def test_composed_player_block_keeps_profile_fields_outside_known_whitelist(self):
        final, _, error = self.compose(
            self.base,
            player_equipment=(
                'warrior="炎色雷灬"\nlevel=90\nrace=orc\nregion=cn\n'
                'server=死亡之翼\nrole=attack\nprofessions=enchanting=100\n'
                'spec=fury\ntalents=BASE\ntabard=,id=35279,content_tuning=394\n'
                'head=,id=249952'
            ),
        )
        self.assertIsNone(error)
        for line in (
            'region=cn', 'server=死亡之翼', 'role=attack',
            'professions=enchanting=100',
            'tabard=,id=35279,content_tuning=394',
        ):
            self.assertIn(line, final)


class SimcComposerAplSlotResolutionTests(ComposerTestCase):
    def test_frozen_apl_overrides_actions_embedded_in_profile_export(self):
        base = self.template()
        final, manifest, error = self.compose(
            base,
            player_equipment=(
                'warrior="Player"\n'
                'spec=fury\n'
                'head=,id=212048\n'
                'actions=/old_profile_action'
            ),
            override_action_list='actions=/selected_frozen_apl',
        )
        self.assertIsNone(error)
        self.assertIn('actions=/selected_frozen_apl', final)
        self.assertNotIn('actions=/old_profile_action', final)
        self.assertEqual(manifest.slots['action_list']['source'], 'user_override')

    def test_explicit_empty_apl_does_not_fall_back(self):
        base = self.template()
        selected = self.apl("actions=/rampage")
        final, manifest, error = self.compose(
            base, selected_apl_id=selected.id, override_action_list=""
        )
        self.assertIsNone(error)
        self.assertNotIn("rampage", final)
        self.assertEqual(manifest.slots["action_list"]["source"], "user_explicit_empty")
        self.assertEqual(manifest.slots["action_list"]["status"], "explicit_empty")

    def test_selected_apl_is_resolved_by_reference(self):
        base = self.template()
        selected = self.apl("actions=/execute", source="user", is_system=False,
                            owner_user_id=self.user.id)
        final, manifest, error = self.compose(base, selected_apl_id=selected.id)
        self.assertIsNone(error)
        self.assertIn("actions=/execute", final)
        self.assertEqual(manifest.slots["action_list"]["source_id"], selected.id)

    def test_other_users_private_apl_is_not_resolved(self):
        base = self.template()
        other = User.objects.create_user(username="other_apl_owner")
        selected = self.apl(source="user", is_system=False, owner_user_id=other.id)
        composer = SimcComposer(self.user.id)
        result = composer._resolve_action_list({"spec": "fury", "selected_apl_id": selected.id})
        self.assertEqual(result.status, "missing")
        self.assertIn("无权访问", result.error)


class SimcComposerTemplateRenderingTests(ComposerTestCase):
    def test_all_supported_placeholders_are_replaced(self):
        base = self.template(
            "fight_style={fight_style}\nmax_time={time}\ndesired_targets={target_count}\n"
            "{simulation_options}\n{player_identity}\n{talents}\n{equipment}\n"
            "{stat_overrides}\n{action_list}\n{output_options}"
        )
        final, _, error = self.compose(
            base, fight_style="Patchwerk", time=300, target_count=1,
            player_import_mode="attribute_only",
            override_action_list="actions=/execute", gear_crit=123,
        )
        self.assertIsNone(error)
        for placeholder in ("{fight_style}", "{time}", "{target_count}",
                            "{simulation_options}", "{player_identity}", "{talents}",
                            "{equipment}", "{stat_overrides}", "{action_list}",
                            "{output_options}"):
            self.assertNotIn(placeholder, final)
        self.assertIn("gear_crit_rating=123", final)
        self.assertIn("html=simc/result.html", final)
        self.assertEqual(
            [line for line in final.splitlines() if line.startswith('html=')],
            ['html=simc/result.html'],
        )

    def test_final_content_has_one_actor_and_one_spec(self):
        final, _, error = self.compose(self.template())
        self.assertIsNone(error)
        actor_lines = [line for line in final.splitlines() if line.startswith('warrior=')]
        spec_lines = [line for line in final.splitlines() if line.startswith("spec=")]
        self.assertEqual(len(actor_lines), 1)
        self.assertEqual(len(spec_lines), 1)

    def test_unknown_placeholder_is_rejected(self):
        final, manifest, error = self.compose(
            self.template("{player_identity}\n{equipment}\n{unknown_placeholder}")
        )
        self.assertIsNone(final)
        self.assertIsNone(manifest)
        self.assertIn("{unknown_placeholder}", error)

    def test_output_is_appended_when_legacy_template_omits_output_slot(self):
        final, _, error = self.compose(self.template("{player_identity}\n{equipment}"))
        self.assertIsNone(error)
        self.assertEqual([line for line in final.splitlines() if line.startswith("html=")],
                         ["html=simc/result.html"])


class SimcComposerReferenceAccessTests(ComposerTestCase):
    def test_invalid_explicit_template_reference_fails_closed(self):
        missing = SimcContentTemplate(id=999999)
        final, manifest, error = self.compose(missing)
        self.assertIsNone(final)
        self.assertIsNone(manifest)
        self.assertIn("未找到", error)

    def test_other_users_private_template_is_not_resolved(self):
        other = User.objects.create_user(username="other_template_owner")
        private = self.template(owner_user_id=other.id)
        final, _, error = self.compose(private)
        self.assertIsNone(final)
        self.assertIn("未找到", error)

    def test_global_template_is_resolved(self):
        global_template = self.template(owner_user_id=None)
        final, manifest, error = self.compose(global_template)
        self.assertIsNone(error)
        self.assertIsNotNone(final)
        self.assertEqual(manifest.base_template_id, global_template.id)


class SimcComposerNonWarriorSpecTests(ComposerTestCase):
    spec = "fire"
    spec_key = "mage_fire"
    class_name = "mage"

    def test_mage_defaults_are_selected_by_spec_reference(self):
        base = self.template()
        equipment = self.default_equipment(
            'mage="DefaultMage"\nspec=fire\nhead=,id=777701'
        )
        apl = self.apl("actions=/fireball")
        final, manifest, error = self.compose(
            base, player_import_mode="attribute_only", player_equipment=""
        )
        self.assertIsNone(error)
        self.assertIn('mage="DefaultMage"', final)
        self.assertEqual(sum(line.startswith('mage=') for line in final.splitlines()), 1)
        self.assertIn("id=777701", final)
        self.assertIn("actions=/fireball", final)
        self.assertEqual(manifest.slots["equipment"]["source_id"], equipment.id)
        self.assertEqual(manifest.slots["action_list"]["source_id"], apl.id)

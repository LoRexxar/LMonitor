from contextlib import closing
from io import BytesIO
from math import atan2, cos, sin
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from PIL import Image

from botend.journal_models import JournalEncounter, JournalInstance, JournalRelease, JournalState
from botend.models import WowSpellSnapshot
from botend.services import combat_boss_mechanics as mechanics
from botend.services import combat_log_analysis as analysis
from botend.services import combat_log_localization as localization
from botend.services import combat_log_replay, combat_replay_activity, combat_replay_maps, combat_wcl_catalog
from botend.services import combat_wcl_index as index


BOSSES = {
    53540: ("Azhemoth", "艾泽巨兽", 272999),
    53544: ("The Oracle", "神谕者", 274608),
    53545: ("Gemellus Prime", "至尊吉美尔鲁斯", 266913),
    53546: ("Echo of Archaedas", "阿扎达斯的回响", 272770),
    53549: ("Noctinaxx", "诺克提纳克斯", 265255),
}
NOCTINAXX = dict(mapID=2698, x=107491, y=121385, facing=-501)
ORACLE = dict(mapID=2709, x=-62850, y=-563958, facing=-311)


def event(time, spell=0, *, kind="damage", source=2, target=1, **fields):
    return dict(type=kind, fight=12, timestamp=time, abilityGameID=spell, sourceID=source,
                targetID=target, amount=100, **fields)


def sample(coordinates, *, resource_actor=2):
    return {**coordinates, "hitPoints": 2000, "maxHitPoints": 3000, "resourceActor": resource_actor}


class PtrRaidTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        release = JournalRelease.objects.create(build="12.1.0.69587+ptr-12.2.0.71269", status="complete")
        JournalState.objects.create(active_release=release)
        worldcore = JournalInstance.objects.create(release=release, journal_id=1327, name="世界之核", kind="raid")
        gearhold = JournalInstance.objects.create(release=release, journal_id=1328, name="齿轮堡", kind="raid")
        for encounter, (_, name, npc) in BOSSES.items():
            JournalEncounter.objects.create(
                instance=gearhold if encounter == 53549 else worldcore, journal_id=encounter - 50000, name=name,
                payload={"dungeon_encounter_id": encounter - 50000,
                         "creatures": [{"name": name, "npc_id": npc}, {"name": "艾泽里特水晶", "npc_id": 265256}],
                         "sections": [
                             dict(id=1, spell_id=901001, title="英雄测试技能", difficulty_ids=[15], tags=["致命"]),
                             dict(id=2, spell_id=901002, title="史诗测试技能", difficulty_ids=[16], tags=["致命"]),
                         ]},
            )

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(COMBAT_LOG_ROOT=self.root / "archives"))
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("测试不能调用外网")))

    def fight(self, encounter, stream):
        english, _, npc = BOSSES[encounter]
        fight = dict(id=12, label=english, name=english, encounterID=encounter, kill=False, dungeon=False,
                     difficulty=4, startTime=0, endTime=40_000, fightPercentage=0)
        names = {1294387: "Shatterfall", 1327328: "Void Convulsions", 901001: "Heroic test"}
        ids = {e["abilityGameID"] for e in stream} | {e["extraAbilityGameID"] for e in stream if "extraAbilityGameID" in e}
        raw = dict(code="ABCDEFGHIJKLMNOP", startTime=1_800_000_000_000, masterData=dict(
            actors=[dict(id=1, gameID=1, type="Player", name="甲"),
                    dict(id=2, gameID=npc, type="NPC", name=english),
                    dict(id=3, gameID=3, type="Player", name="乙"),
                    dict(id=4, gameID=0, type="Environment", name="Environment"),
                    dict(id=5, gameID=265256, type="NPC", name="Azerite Crystal")],
            abilities=[dict(gameID=sid, name=names.get(sid, str(sid))) for sid in sorted(ids)],
        ))
        ident = uuid4()
        path = self.root / f"{ident}.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            index.build(db, raw, fight, sorted(stream, key=lambda row: row["timestamp"]))
            db.execute(f"PRAGMA user_version={index.INDEX_REVISION}")
        report = SimpleNamespace(pk=ident, published=str(ident), wcl_index=path, wcl_source={},
                                 summary={"position_revision": 3, "state_revision": 1,
                                          "sessions": [{"build": "WCL", "format": "WCL"}]})
        with analysis.database(report) as db:
            row = dict(db.execute("SELECT * FROM fight").fetchone())
        return report, row

    def test_wcl_samples_are_exclusive_and_use_real_map_coordinates(self):
        for encounter, raw, expected, vector in (
            (53549, NOCTINAXX, (1213.85, -1074.91), (-.9560, -.2932)),
            (53544, ORACLE, (-5639.58, 628.5), (.03159, .99950)),
        ):
            with self.subTest(encounter=encounter):
                report, fight = self.fight(encounter, [
                    event(1000, 10, **sample(raw)),
                    event(1100, 10, **sample({**raw, "x": float("inf")})),
                    event(1200, 10, **sample({**raw, "facing": True}, resource_actor=1)),
                    event(1300, 10, **sample({**raw, "mapID": True})),
                ])
                self.assertTrue(index.current(report.wcl_index))
                with analysis.database(report) as db:
                    rows = db.execute("""SELECT s.line,a.name,s.map,s.x,s.y,s.facing FROM sample s
                                         JOIN actor a ON a.id=s.actor ORDER BY s.line""").fetchall()
                    self.assertEqual([tuple(r) for r in db.execute("SELECT line FROM replay_hp ORDER BY line")],
                                     [(2,), (4,)])
                first, second = rows
                self.assertEqual(tuple(first)[:5], (1, "甲", raw["mapID"], *expected))
                self.assertEqual((second["line"], second["name"], second["facing"]), (3, BOSSES[encounter][1], None))
                facing = first["facing"]
                dot = cos(facing) * vector[0] + sin(facing) * vector[1]
                cross = cos(facing) * vector[1] - sin(facing) * vector[0]
                self.assertLess(abs(atan2(cross, dot)), .02)
                _, replay = combat_log_replay.read(report, fight["id"])
                bounds = replay["maps"][0]["terrain"]["bounds"]
                self.assertTrue(bounds[0] <= expected[0] <= bounds[2] and bounds[1] <= expected[1] <= bounds[3])
                self.assertIn("/12.2.0.71269/", replay["maps"][0]["terrain"]["url"])

    def test_floor_asset_routes_bind_each_build_and_compose_webp(self):
        self.client.force_login(get_user_model().objects.create_user(username="ptr-map"))
        catalog = combat_replay_maps.catalog()
        for floor_id, instance in ((2698, 3086), (2709, 3051), (2610, 3004)):
            floor = catalog["floors"][str(floor_id)]
            x0, y0, x1, y1 = floor["bounds"]
            observed = dict(id=floor_id, x0=x0, y0=y0, x1=x1, y1=y1)
            combat_replay_maps.attach_floor_assets([observed], instance)
            build = "12.2.0.71269" if floor_id in (2698, 2709) else "12.1.7.71087"
            self.assertIn(f"/{build}/{floor['art']}", observed["terrain"]["url"])

        width, height, tile_width, tile_height, ids = catalog["art"]["2225"]
        ptr = reverse("combat_replay_map", args=["12.2.0.71269", 2225])
        old = reverse("combat_replay_map", args=["12.1.7.71087", 2225])
        with self.settings(BASE_DIR=self.root), patch.object(
            combat_replay_maps, "read_tile", side_effect=lambda fid, *, build: Image.new("RGBA", (tile_width, tile_height))
        ) as tiles:
            self.assertEqual(self.client.get(old).status_code, 404)
            response = self.client.get(ptr)
            self.assertEqual((response.status_code, response["Content-Type"]), (200, "image/webp"))
            with Image.open(BytesIO(response.content)) as image:
                self.assertEqual((image.format, image.size), ("WEBP", (width, height)))
            self.assertCountEqual([call.args[0] for call in tiles.call_args_list], ids)
            self.assertTrue(all(call.kwargs["build"] == "12.2.0.71269" for call in tiles.call_args_list))
            self.assertEqual(self.client.get(ptr).content, response.content)
            self.assertEqual(tiles.call_count, len(ids))

    def test_mechanics_heroic_environment_events_and_replay(self):
        nearby = {**ORACLE, "x": ORACLE["x"] - 300}
        streams = {
            53540: [event(2000, 901001, source=4), event(2200, 999001, source=4)],
            53544: [
                event(2000, 1319598), event(2100, 1319598), event(6000, 1319374),
                event(7000, 1322175, kind="applydebuff"), event(7200, 20, target=3, **sample(nearby)),
                event(7500, 1322175, kind="removedebuff", **sample(ORACLE)),
            ],
            53545: [
                event(1000, 1325658, kind="begincast"),
                event(1200, 10, kind="interrupt", source=1, target=2, extraAbilityGameID=1325658),
                event(2000, 1322963, kind="applydebuff"),
                event(2300, 11, kind="dispel", source=3, extraAbilityGameID=1322963),
                event(4000, 1315863, kind="applydebuff"), event(4500, 20, target=3, **sample(nearby)),
                event(4700, 1315863, kind="removedebuff", **sample(ORACLE)),
                event(8000, 1318409, kind="applydebuff"), event(8700, 1318409, kind="applydebuffstack", stack=3),
            ],
            53546: [
                event(1000, 1319739, kind="begincast"), event(2000, 1319739, kind="cast"),
                event(2100, 1322677, kind="applydebuff"),
                event(2300, 11, kind="dispel", source=3, extraAbilityGameID=1322677),
                event(4000, 1333950), event(4200, 1333950), event(4400, 1333950), event(9000, 1327328, source=4),
                event(9100, 1327328, source=3), event(9200, kind="death", source=4),
            ],
            53549: [
                event(1000, 10, target=2, source=1, **sample(NOCTINAXX)),
                event(2000, 1297084), event(4000, 1323466), event(6000, 1294387, source=5),
                event(6100, 1294387, kind="cast", source=5),
            ],
        }
        expected = {
            53544: {"desolation_beam_avoid": "fail", "mindshatter_soak": "fail", "dark_discharge_tank": "warn"},
            53545: {"silent_oblivion_interrupt": "pass", "astral_cinders_dispel": "pass",
                    "psychic_sear_splash": "warn", "cosmic_rip_stacks": "fail"},
            53546: {"titanic_barrage_interrupt": "fail", "titanic_barrage_dispel": "pass",
                    "purging_protocol_avoid": "fail", "void_convulsions_observed": "warn"},
            53549: {"divebomb_soak": "fail", "sonic_blast_frontal": "fail", "shatterfall_avoid": "fail"},
        }
        for raw, stream in streams.items():
            with self.subTest(encounter=raw):
                report, fight = self.fight(raw, [
                    event(50, 20, source=1, target=2), event(50, 20, source=3, target=2), *stream,
                ])
                self.assertEqual(fight["name"], BOSSES[raw][1])
                result = mechanics.evaluate_fight(report, fight)
                self.assertEqual(result["encounter_id"], raw - 50000)
                self.assertEqual(result["mode_label"], "冒险手册自动识别" if raw == 53540 else "专属精调规则 + 冒险手册")
                checks = {row["id"]: row for row in result["items"]}
                self.assertIn("journal-901001", checks)
                self.assertNotIn("journal-901002", checks)
                for key, status in expected.get(raw, {}).items():
                    self.assertEqual(checks[key]["status"], status, checks[key])
                if raw == 53545:
                    occurrence, = checks["psychic_sear_splash"]["occurrences"]
                    self.assertIn("乙（3 码）", occurrence["detail"])
                elif raw == 53546:
                    self.assertEqual(result["deaths"], 1)
                    check = checks["void_convulsions_observed"]
                    self.assertEqual((check["title"], check["trigger_count"], check["deaths"]),
                                     ("虚空痉挛越界全团爆发", 1, 1))
                    self.assertEqual(check["occurrences"][0]["actor_name"], "Environment")
                elif raw == 53549:
                    with analysis.database(report) as db:
                        roster = combat_replay_activity.boss_roster(db, report, fight)[-fight["id"]]
                        add = db.execute("SELECT id FROM actor WHERE name='艾泽里特水晶'").fetchone()[0]
                    self.assertIn(add, roster["summons"])
                    _, replay = combat_log_replay.read(report, fight["id"])
                    self.assertTrue(next(a for a in replay["actors"] if a["id"] == add)["is_boss_add"])
                    events = replay["mechanics"]["events"]
                    self.assertTrue(any(e["rule_id"] == "sonic_blast_frontal" and e["shape"] == "cone" for e in events))
        JournalEncounter.objects.filter(payload__dungeon_encounter_id=3540).delete()
        report, fight = self.fight(53540, streams[53540])
        fallback = mechanics.evaluate_fight(report, fight)
        self.assertEqual(fallback["mode_label"], "日志自动识别")
        self.assertEqual(fallback["items"], [])

    def test_catalog_and_localization_preserve_source_precedence(self):
        report = dict(startTime=1_800_000_000_000, title="The Worldcore (PTR)",
                      zone={"id": 60, "name": "The Worldcore (PTR)"},
                      fights=[dict(encounterID=53549, difficulty=4, name="Noctinaxx", fightPercentage=None, kill=True)])
        combat_wcl_catalog.summarize([report])
        self.assertEqual((report["zone_label"], report["title_label"]), ("世界之核（PTR）", "世界之核（PTR）"))
        self.assertEqual(report["fights"][0]["label"], "诺克提纳克斯")
        self.assertEqual(report["fights"][0]["encounterID"], 53549)
        original = {901001: "Heroic test", 1327328: "Void Convulsions"}
        self.assertEqual(localization.spell_names(original), {901001: "英雄测试技能", 1327328: "虚空痉挛"})
        WowSpellSnapshot.objects.create(branch="wow", locale="zhCN", spell_id=1327328, name_zh="正式服优先名")
        self.assertEqual(localization.spell_names(original)[1327328], "正式服优先名")

"""烈毒之渊逐场构造机制，覆盖成功、缺证据与边界。"""

import json
import sqlite3
import zlib

from django.test import SimpleTestCase

from botend.services.combat_replay_venom import build


class VenomReplayTests(SimpleTestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE actor(id INTEGER, family TEXT, guid TEXT);
            INSERT INTO actor VALUES (1,'Player','Player-1'),(2,'Player','Player-2'),(3,'Player','Player-3'),
                (10,'Creature','Creature-0-0-0-0-257911-1'),(11,'Creature','Creature-0-0-0-0-261521-1'),
                (12,'Creature','Creature-0-0-0-0-268204-1');
            CREATE TABLE fact(line INTEGER PRIMARY KEY, ms INTEGER, kind TEXT, src INTEGER, dst INTEGER,
                              spell TEXT, extra_spell TEXT, aura_stacks INTEGER);
            CREATE TABLE sample(line INTEGER PRIMARY KEY, actor INTEGER, ms INTEGER, map INTEGER, x REAL, y REAL, facing REAL);
            CREATE TABLE wcl_event(line INTEGER PRIMARY KEY, payload BLOB);
        """)

    def emit(self, t, q, dst, kind="AURA_APPLIED", *, src=10, stack=None, extra=None, raw=None):
        line = self.db.execute("INSERT INTO fact VALUES (NULL,?,?,?,?,?,?,?)",
                               (1000+t, "SPELL_"+kind, src, dst, q, extra, stack)).lastrowid
        if raw is not None:
            blob = zlib.compress(json.dumps({"unmitigatedAmount":raw}).encode())
            self.db.execute("INSERT INTO wcl_event VALUES (?,?)", (line, blob))

    def point(self, actor, t, x, z, floor=1):
        self.db.execute("INSERT INTO sample VALUES (NULL,?,?,?,?,?,?)", (actor, 1000+t, floor, -z, -x, 0))

    def read(self, key, *casts):
        scene = dict(key=key, floor=1, x=0, y=0)
        return build(self.db, (1, 999, 1000, 21000), scene, True, casts)

    def test_soulcoil_orbit_and_inner(self):
        self.emit(500, 1287434, 1)
        self.emit(2000, 1287434, 1, "AURA_REMOVED")
        self.emit(3000, 1287434, 2)
        self.point(1, 2000, 8, 13, floor=2)
        self.point(1, 2001, 10, 20)
        self.emit(3100, 1299988, 1)
        self.emit(3600, 1300468, 12)
        cues = self.read(41)
        self.assertEqual([(e["a"], e["at"]) for e in cues if e["style"]=="orbit"], [(2000, [10,20])])
        self.assertEqual([e["id"] for e in cues if e["style"] in ("inner", "echo")], [1,12])

    def test_toxin_pair_and_burst(self):
        for i in [1,2,3]:
            self.emit(500, 1284590, i, stack=1)
            self.emit(1200, 1284813, i, "DAMAGE", raw=i*200)
            self.point(i, 3000, i, 5)
            self.emit(3000, 1284590, i, "AURA_REMOVED")
        self.emit(3001, 1284941, 2, "DAMAGE")
        cues = self.read(50)
        self.assertEqual([e["green"] for e in cues if e["style"]=="toxin"], [1,2,3])
        self.assertEqual([(e["id"],e["source"]) for e in cues if e["style"]=="pair"], [(1,3)])
        self.assertEqual(sum(e["label"].endswith("爆炸") for e in cues), 1)

    def test_toxin_unknown_color_and_mismatch(self):
        self.db.execute("DROP TABLE wcl_event")
        for i in [1,2]:
            self.emit(100, 1284590, i, stack=1)
            self.emit(700, 1284590, i, "AURA_APPLIED_DOSE", stack=3)
        cues = self.read(50)
        self.assertEqual([e["green"] for e in cues if e["style"]=="toxin"], [None,None,3,3])
        self.assertEqual([e["label"] for e in cues if e["style"]=="pair"], ["未消除 · 3 层"])

    def test_foam_drop_requires_exit_and_near_position(self):
        for i in (1,2,3):
            self.emit(200, 1281913, i)
        for i in (1,2):
            self.emit(2000, 1281913, i, "AURA_REMOVED")
        self.point(1, 2000, 11, 22)
        self.point(2, 120, 30, 30)
        self.point(3, 2000, 30, 40)
        self.assertEqual([(c["a"],c["at"]) for c in self.read(59) if c["style"]=="cross"], [(2000,[11,22])])

    def test_shell_and_interrupt_no_false_landing(self):
        self.emit(500, 1296094, 2, "CAST_START")
        self.emit(700, 42, 10, "INTERRUPT", src=1, extra=1286922)
        self.point(10, 1800, 0, 0)
        self.point(1, 1800, 0, 12)
        cues = self.read(64, (800,1800,"1296062",1,10))
        self.assertEqual([e["style"] for e in cues], ["ring","break","shell"])
        self.assertEqual(cues[-1]["yaw"], 0)

    def test_storm_fans_use_resolution_target(self):
        for i, q in enumerate([1277101,1277031], 1):
            self.emit(3000, q, i, "CAST_SUCCESS")
            self.point(i, 3000, 0, i*10)
        self.point(10, 3000, 0, 0)
        cues = self.read(69, (1000,3000,"1277002",0,10), (2000,3000,"1277027",0,10))
        self.assertEqual([(e["color"],e["yaw"]) for e in cues], [("blue",0),("lime",0)])

    def test_twins_shrink_pool_and_wave_stop(self):
        self.emit(500, 1290814, 1)
        self.emit(1500, 1290814, 1, "AURA_REMOVED")
        self.point(1, 1500, 14, 7)
        self.emit(2000, 1290956, 10)
        self.emit(4000, 1290956, 10, "AURA_REMOVED")
        self.assertEqual([(e["style"],e["a"],e["b"]) for e in self.read(71)],
                         [("shrink",500,1500),("pool",1500,20000),("waves",2000,4000)])

    def test_altar_color_pickup_and_verified_cleave(self):
        for i,q in [(10,1282403),(11,1310554)]:
            self.emit(500, q, 0, "CAST_SUCCESS", src=i)
            self.point(i, 500, 0, 12)
        self.point(1, 1500, 0, 11)
        self.emit(1500, 1310498, 1)
        self.point(10, 5000, 0, 0)
        self.point(2, 5000, 0, 6)
        cast = (3000,5000,"1299684",2,10)
        self.assertEqual([e["b"] for e in self.read(77, cast) if e["style"]=="ball"], [20000,1500])
        self.emit(5001, 1299838, 3)
        cues = self.read(77, cast)
        self.assertEqual([(e["color"],e["b"]) for e in cues if e["style"]=="ball"], [("lime",5001),("violet",1500)])

    def test_altar_bombs_need_two_contacts_and_removal(self):
        self.emit(100, 1309105, 11)
        self.point(11, 2000, 0, 0)
        for i in [1,2]:
            self.emit(200, 1310881, i)
            self.emit(2000, 1310881, i, "AURA_REMOVED")
            self.point(i, 2000, i*4, 0)
        self.assertFalse(any(e["style"]=="beam" for e in self.read(77)))
        self.emit(2020, 1309105, 11, "AURA_REMOVED")
        self.assertEqual(sum(e["style"]=="beam" for e in self.read(77)), 2)

    def test_ulatek_bite_locations_separate_and_scoped(self):
        for i in (1,2):
            self.emit(2600, 1295838, i, "DAMAGE")
            self.point(i, 2600, 10*i, 0)
        self.emit(22000, 1295838, 3, "DAMAGE")
        cues = self.read(78, (100,2100,"1295905",0,10))
        self.assertEqual([e["at"] for e in cues if e["style"]=="soak"], [[10,0],[20,0]])

    def test_grotto_orb_and_bubble_use_distinct_sources(self):
        self.emit(100, 1257717, 10, "CAST_SUCCESS")
        self.emit(300, 1313393, 1, "PERIODIC_DAMAGE")
        self.point(1, 300, 8, 5)
        self.emit(600, 1313448, 2, "DAMAGE")
        self.point(2, 600, -10, 0)
        self.emit(1200, 1313448, 3, "DAMAGE")
        self.point(3, 1200, 9, 5)
        self.emit(3000, 1258150, 10, "CAST_SUCCESS")
        self.emit(4500, 1257717, 10, "CAST_SUCCESS")
        cues = self.read(3379)
        self.assertEqual([(e["a"], e["b"], e["estimated"]) for e in cues if e["style"]=="bubble"],
                         [(100, 3000, True), (4500, 20000, True)])
        self.assertEqual([(e["at"], e["b"]) for e in cues if e["style"]=="frost"], [([8,5],1200)])
        self.assertEqual(self.read(3513), [])

    def test_darkness_ends_at_radiance_or_early_transition(self):
        self.emit(6200, 1303169, 11, "CAST_SUCCESS")
        self.emit(12400, 1301110, 1)
        self.emit(14400, 1301110, 1, "AURA_REMOVED")
        cues = self.read(3513, (100, 1100, "1302951", 0, 10), (8000, 9000, "1302951", 0, 10))
        self.assertEqual([(e["a"], e["b"]) for e in cues if e["style"]=="darkness"],
                         [(1100,6200),(9000,12400)])

    def test_gate_needs_impact_and_nearby_restabilization(self):
        for player in (1, 2, 3):
            self.emit(500, 1308873, player)
            self.emit(5500, 1308873, player, "AURA_REMOVED")
            self.point(player, 5500, player*10, 0)
        for player in (1, 2):
            self.emit(5502, 1308874, player, "DAMAGE")
        self.emit(8800, 1318472, 3, "DAMAGE")
        self.point(3, 8800, 11, 0)
        cues = self.read(3513)
        self.assertEqual([(e["at"], e["b"]) for e in cues if e["style"]=="portal"],
                         [([10,0],8800),([20,0],20000)])

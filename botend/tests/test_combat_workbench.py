import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import TestCase, override_settings
from django.urls import reverse

from botend.management.commands.combat_log_storage import transfer
from botend.models import CombatLogCollection, CombatLogPolicy, CombatLogReview, WowItemSnapshot, WowSpellSnapshot
from botend.models import JournalEncounter, JournalInstance, JournalRelease, JournalState, MythicDungeon, MythicDungeonDataVersion, MythicDungeonEnemy
from botend.models import PlayerSpecTopPlayer, SeasonMeta, SpecDungeonRanking, SpecRaidRanking, WowTalentNodeMetadata, WowTalentVersion
from botend.services import combat_log_actor
from botend.services import combat_log_analysis as analysis
from botend.services import combat_log_archive as archive
from botend.services import combat_log_localization as localization
from botend.services import combat_public_events


def fixture(day=1):
    player, enemy = 'Player-1,"甲",0,0', 'Creature-1,"首领",0,0'
    geom = "Player-1,0,700,1000,0,0,0,0,0,0,3,60,100,0,101.0,55.0,2201,1.25,80"
    mob_geom = geom.replace("Player-1", "Creature-1")
    events = [
        (
            0,
            "COMBAT_LOG_VERSION,22,ADVANCED_LOG_ENABLED,1,BUILD_VERSION,12.1.0,PROJECT_ID,1",
        ),
        (1, 'CHALLENGE_MODE_START,"地城",55,2,10,[9,10]'),
        (
            2,
            f'SPELL_DAMAGE,{player},{enemy},11,"小怪伤害",4,{mob_geom},20,30,-1,4,0,0,0,nil,nil,nil,ST',
        ),
        (4, 'ENCOUNTER_START,42,"团本首领",8,5,55'),
        (5, f'SPELL_CAST_START,{enemy},{player},22,"读条",4'),
        (6, f'SPELL_CAST_SUCCESS,{enemy},{player},22,"读条",4'),
        (
            7,
            f'SPELL_DAMAGE,{enemy},{player},33,"爆炸",4,{geom},100,120,20,4,0,0,0,nil,nil,nil,ST',
        ),
        (8, f'SPELL_HEAL,{player},{player},44,"治疗",4,{geom},90,90,15,0,nil'),
        (9, f'SPELL_AURA_APPLIED,{enemy},{player},55,"光环",4,DEBUFF'),
        (10, f'SPELL_DISPEL,{player},{player},66,"驱散",4,55,"光环",4,DEBUFF'),
        (11, f'SPELL_AURA_REMOVED,{enemy},{player},55,"光环",4,DEBUFF'),
        (12, f'SPELL_CAST_START,{enemy},{player},22,"读条",4'),
        (13, f'SPELL_INTERRUPT,{player},{enemy},77,"打断",4,22,"读条",4'),
        (14, f"UNIT_DIED,0,nil,0,0,{player}"),
        (15, 'ENCOUNTER_END,42,"团本首领",8,5,0'),
        (
            16,
            f'SPELL_DAMAGE,{player},{enemy},11,"小怪伤害",4,{mob_geom},50,55,-1,4,0,0,0,nil,nil,nil,ST',
        ),
        (30, "CHALLENGE_MODE_END,55,1,10,29000"),
    ]
    return b"".join(
        f"9/{day}/2026 18:00:{sec:02}.000+8  {row}\r\n".encode() for sec, row in events
    )


def boss_fixture(day, second=False):
    rows = fixture(day).decode().replace('Creature-1,"首领"', 'Creature-1,"团本首领"').splitlines()
    hp = rows[2].replace("18:00:02", "18:00:05")
    late = hp.replace("18:00:05", "18:00:11").replace(",700,1000", ",250,1000")
    cast = rows[4].replace("SPELL_CAST_START", "SPELL_CAST_SUCCESS").replace(
        'Creature-1,"团本首领",0,0,Player-1,"甲"', 'Player-1,"甲",0,0,Creature-1,"团本首领"')
    rows.insert(5, hp)
    rows.insert(6, cast)
    if second:
        rows.insert(7, cast)
        rows.insert(8, cast.replace("SPELL_CAST_SUCCESS", "SPELL_CAST_FAILED"))
        rows = [r.replace("18:00:06.000+8  SPELL_CAST_SUCCESS",
                          "18:00:06.000+8  SPELL_INTERRUPT").replace(
                              'Creature-1,"团本首领",0,0,Player-1,"甲",0,0,22,"读条",4',
                              'Player-1,"甲",0,0,Creature-1,"团本首领",0,0,77,"打断",4,22,"读条",4')
                if "18:00:06" in r else r for r in rows]
    rows.insert(next(i for i,r in enumerate(rows) if "18:00:12" in r), late.replace(",250,1000", ",350,1000") if second else late)
    text = "\n".join(rows)+"\n"
    if second:
        text = text.replace("18:00:05.000+8  SPELL_CAST_START", "18:00:05.500+8  SPELL_CAST_START")
    return text.encode()


def replay_wave_fixture():
    rows = fixture().splitlines(keepends=True)
    rows[-2] = rows[-2].replace('Player-1,"甲"'.encode(), 'Player-2,"乙"'.encode())
    return b"".join(rows)


def replay_unit_fixture():
    rows = fixture().decode().splitlines()
    player = 'Player-1,"甲",0,0'
    boss = 'Creature-0-1-1-1-999111-A,"团本首领",0,0'
    phase = 'Creature-0-1-1-1-999112-B,"后续首领",0,0'
    guards = [f'Creature-0-1-1-1-999333-{n},"卫士",0,0' for n in ("A", "B")]
    pets = ['Pet-1,"克鲁昆",0,0', 'Pet-2,"厚皮冬",0,0']
    summon = 'Creature-0-1-1-1-999444-A,"野生小鬼",0,0'
    totem = 'Vehicle-0-1-1-1-999445-A,"治疗图腾",0,0'
    passive = 'Creature-0-1-1-1-999446-A,"背景单位",0,0'
    helper = 'Creature-0-1-1-1-999447-A,"先祖",0,0'

    def row(t, kind, source, target, tail):
        return f"9/1/2026 18:00:{t}+8  {kind},{source},{target},{tail}"

    def coord(t, unit, x, y, hp=700, maximum=1000, *, kind="SPELL_DAMAGE"):
        guid = unit.split(",", 1)[0]
        sample = f"{guid},0,{hp},{maximum},0,0,0,0,0,0,3,60,100,0,{x},{y},2201,1.25,80"
        return row(t, kind, player, unit, f'11,"位置采样",4,{sample},20,30,-1,4,0,0,0,nil,nil,nil,ST')

    rows[4:-2] = [r.replace('Creature-1,"首领",0,0', boss) for r in rows[4:-2]]
    rows[-1] = rows[-1].replace("18:00:30", "18:00:45").replace("29000", "44000")
    events = [
        coord("04.010", player, 101, 55),
        coord("04.041", boss, 104, 58),
        coord("12.100", phase, 109, 58, 1000),
        coord("13.000", phase, 109, 58, 600),
        row("07.010", "SPELL_SUMMON", player, summon, '87,"召唤",4'),
        row("07.020", "SPELL_SUMMON", pets[0], totem, '87,"召唤",4'),
        row("07.030", "SPELL_SUMMON", boss, passive, '87,"召唤",4'),
        row("07.040", "SPELL_AURA_APPLIED", helper, player, '55,"增益",4,BUFF'),
        coord("07.500", summon, 98, 55, kind="SPELL_ENERGIZE"),
        coord("07.501", totem, 98, 57),
        coord("07.502", helper, 99, 55, kind="SPELL_ENERGIZE"),
    ]
    for n, (guard, pet) in enumerate(zip(guards, pets)):
        events.extend([
            row(f"07.1{n}0", "SPELL_SUMMON", boss, guard, '87,"召唤",4'),
            row(f"07.4{n}0", "SPELL_CAST_SUCCESS", guard, player, '88,"震击",4'),
            coord(f"07.5{n}3", guard, 101+n, 57+n),
            coord(f"07.5{n}4", pet, 107+n, 56+n),
        ])
    return ("\r\n".join(sorted(rows+events, key=lambda value: value[9:21]))+"\r\n").encode()


def register_replay_unit_encounter():
    release = JournalRelease.objects.create(build="12.1.0", status="complete")
    JournalState.objects.create(active_release=release)
    instance = JournalInstance.objects.create(release=release, journal_id=21, name="测试团本", kind="raid")
    JournalEncounter.objects.create(
        instance=instance, journal_id=999, name="团本首领",
        payload={"dungeon_encounter_id": 42, "creatures": [{"name": name}
                 for name in ("团本首领", "后续首领", "背景单位")]},
    )


def raid_fixture(day, second=False):
    return b"".join(line.replace(b',8,5,', b',16,20,') for line in boss_fixture(day, second).splitlines(keepends=True)
                    if b"CHALLENGE_MODE_" not in line)


def phased_raid_fixture(reset=False, gradual_reset=False):
    def timestamp(ms, row):
        minutes, within_minute = divmod(ms, 60_000)
        seconds, millis = divmod(within_minute, 1000)
        return f"9/2/2026 18:{minutes:02}:{seconds:02}.{millis:03}+8  {row}\r\n"

    boss = 'Creature-0-0-0-0-257911-0001,"阶段首领",0,0'
    first = boss if reset else boss.replace("阶段首领", "首领甲")
    second = 'Creature-0-0-0-0-259854-0002,"首领乙",0,0'
    add1 = 'Creature-0-0-0-0-261218-0003,"重复小怪",0,0'
    add2 = add1.replace("0003", "0004")
    summon = 'Creature-0-0-0-0-261521-0005,"短命召唤物",0,0'
    illusion = add1.replace("261218-0003", "261219-0006")
    player = 'Player-1,"玩家1",0,0'

    def damage(source, target, hp, maximum, spell='33,"爆炸"'):
        guid = target.split(",", 1)[0]
        unit = f"{guid},0,{hp},{maximum},0,0,0,0,0,0,3,60,100,0,101.0,55.0,2201,1.25,80"
        return f"SPELL_DAMAGE,{source},{target},{spell},4,{unit},100,120,20,4,0,0,0,nil,nil,nil,ST"

    rows = [timestamp(0, "COMBAT_LOG_VERSION,22,ADVANCED_LOG_ENABLED,1,BUILD_VERSION,12.1.0,PROJECT_ID,1")]
    attempt_count = 1 if reset else (2 if gradual_reset else 8)
    for i in range(attempt_count):
        last_hp = 450 if reset else (0 if gradual_reset or i in (1, 2) else 50)
        end = 65000 if gradual_reset and i == 1 else 25000
        events = [
            (0, 'ENCOUNTER_START,3429,"阶段首领",16,20'),
            (1000, damage(player, first, 1000, 1000)),
            (7000, damage(player, first, 800, 1000)),
            (12000, damage(player, first, last_hp, 1000)),
            (end, 'ENCOUNTER_END,3429,"阶段首领",16,20,0'),
        ]
        if reset:
            events.extend([(12100, damage(player, first, 1000, 1000)), (20000, damage(player, first, 600, 1000))])
        elif gradual_reset:
            events.extend([(16000, damage(player, second, 1000, 1000)), (20000, damage(player, second, 0, 1000))])
            if i == 1:
                for actor, offset, health in (
                    (first, 21000, (19, 140, 300, 440, 512, 456)),
                    (second, 23000, (5, 190, 350, 540, 782, 716)),
                ):
                    for delta, hp in zip((0, 8000, 17000, 25000, 35000, 39000), health):
                        events.append((offset + delta, damage(player, actor, hp, 1000)))
        elif i == 1:
            for offset, add in enumerate((add1, add2, illusion), 21):
                for step in range(3):
                    events.append((offset*1000 + step*100, damage(player, add, 1000, 1000)))
            for step, hp in enumerate((100, 90, 80)):
                events.append((4000 + step*100, damage(player, summon, hp, 100)))
            events.extend([(16000, damage(player, second, 1000, 1000)), (20000, damage(player, second, 600, 1000))])
            for n, moment in enumerate((11000, 17000, 19000, 21000), 1):
                target = f'Player-{n},"玩家{n}",0,0'
                skill = '88,"震击"' if n in (2, 3) else '89,"烈焰"'
                events.extend([(moment-100, damage(first if n == 1 else second, target, 0, 1000, skill)),
                               (moment, f"UNIT_DIED,0,nil,0,0,{target}")])
        elif i == 2:
            events.extend([(3000, damage(player, second, 1000, 1000)), (14000, damage(player, second, 600, 1000))])
        rows.extend(timestamp(1000 + i*30000 + moment, row) for moment, row in sorted(events))
    return "".join(rows).encode()


def altar_raid_progress_fixture():
    origin = 1000
    zul = 'Creature-0-0-0-0-257911-0001,"祖尔加",0,0'
    mal = 'Creature-0-0-0-0-259854-0002,"妖术领主玛拉卡斯",0,0'
    player = 'Player-1,"玩家1",0,0'

    def timestamp(ms, row):
        minutes, within_minute = divmod(ms, 60_000)
        seconds, millis = divmod(within_minute, 1000)
        return f"9/2/2026 18:{minutes:02}:{seconds:02}.{millis:03}+8  {row}\r\n"

    def samples(boss, observations):
        guid = boss.split(",", 1)[0]
        for moment, pct in observations:
            unit = f"{guid},0,{round(pct * 1000)},100000,0,0,0,0,0,0,3,60,100,0,101.0,55.0,2201,1.25,80"
            yield moment, f'SPELL_DAMAGE,{player},{boss},33,"攻击",4,{unit},100,120,20,4,0,0,0,nil,nil,nil,ST'

    initial_zul = [(100, 100), (60_000, 77), (150_000, 5), (157_000, 0.001), (250_000, 0.001), (350_000, 0)]
    initial_mal = [(165_000, 100), (260_000, 48), (347_000, 0.001), (349_000, 0), (350_000, 0.001)]
    early_zul = [(351_900, 1.2), (357_000, 10), (359_000, 9.95)]
    early_mal = [(351_870, 2), (359_000, 25.9), (361_000, 25.85)]
    attempts = [
        (352_000, 0, [], []),
        (366_000, 0, early_zul + [(365_000, 24)], early_mal + [(365_000, 40)]),
    ]
    for zul_peak, zul_residual, mal_peak, mal_residual in ((49.3, 42.6, 79.7, 71.9), (40.6, 32.1, 69.8, 62.3),
                                                           (65, 0, 62, 0)):
        zul_recovery = early_zul + [(371_000, 25), (386_000, zul_peak), (400_000, zul_peak - 2),
                                    (449_400, zul_residual)]
        mal_recovery = early_mal + [(371_000, 51.8), (373_000, 51.75), (385_970, mal_peak),
                                    (400_000, mal_peak - 2), (449_400, mal_residual)]
        attempts.append((450_000, int(zul_residual == 0), zul_recovery, mal_recovery))

    rows = [timestamp(0, "COMBAT_LOG_VERSION,22,ADVANCED_LOG_ENABLED,1,BUILD_VERSION,12.1.0,PROJECT_ID,1")]
    for end, kill, zul_recovery, mal_recovery in attempts:
        events = [(0, 'ENCOUNTER_START,3429,"盘卷祭坛",16,20'),
                  (end, f'ENCOUNTER_END,3429,"盘卷祭坛",16,20,{kill}')]
        events.extend(samples(zul, initial_zul + zul_recovery))
        events.extend(samples(mal, initial_mal + mal_recovery))
        rows.extend(timestamp(origin + moment, row) for moment, row in sorted(events))
        origin += end + 5000
    return "".join(rows).encode()


def register_phased_raid_bosses(name="阶段首领", creatures=("首领甲", "首领乙", "重复小怪", "短命召唤物")):
    release = JournalRelease.objects.create(build="12.1.0", status="complete")
    JournalState.objects.create(active_release=release)
    instance = JournalInstance.objects.create(release=release, journal_id=21, name="测试团本", kind="raid")
    JournalEncounter.objects.create(
        instance=instance, journal_id=999, name=name,
        payload={"dungeon_encounter_id": 3429, "creatures": [{"name": creature} for creature in creatures]},
    )


def altar_mechanics_fixture(extra_events=()):
    boss = 'Creature-0-1-1-1-257911-A,"祖尔加",0,0'
    first, second = 'Player-1,"甲",0,0', 'Player-2,"乙",0,0'
    tank = 'Player-3,"坦克",0,0'

    def damage(target, spell, x, y, *, source=boss, hp=700):
        guid = target.split(",", 1)[0]
        sample = f"{guid},0,{hp},1000,0,0,0,0,0,0,3,60,100,0,{x:.1f},{y:.1f},2201,1.25,80"
        return f"SPELL_DAMAGE,{source},{target},{spell},4,{sample},100,120,20,4,0,0,0,nil,nil,nil,ST"

    def aura(kind, target, spell, stacks=None):
        count = f",{stacks}" if stacks is not None else ""
        return f"SPELL_AURA_{kind},{boss},{target},{spell},4,DEBUFF{count}"

    events = [
        (0, 'ENCOUNTER_START,3429,"盘卷祭坛",16,20'),
        (200, 'COMBATANT_INFO,Player-3,0,73,[]'),
        (400, damage(boss, '11,"进攻"', 100, 55, source=first, hp=950)),
        (1000, f'SPELL_CAST_START,{boss},{first},1286399,"恐惧哀嚎",4'),
        (1500, f'SPELL_INTERRUPT,{second},{boss},77,"打断",4,1286399,"恐惧哀嚎",4'),
        (3000, f'SPELL_CAST_START,{boss},{first},9996399,"恐惧哀嚎",4'),
        (3800, f'SPELL_CAST_SUCCESS,{boss},{first},9996399,"恐惧哀嚎",4'),
        (4500, damage(first, '1283594,"处斩"', 101, 55)),
        (4550, damage(second, '1283594,"处斩"', 109, 55)),
        (4650, damage(first, '1283606,"处决"', 101, 55)),
        (6000, damage(tank, '1299684,"撕裂"', 100, 55)),
        (6200, damage(first, '1299684,"撕裂"', 101, 55)),
        (6250, damage(second, '772001,"撕裂"', 109, 55, source=first)),
        (7000, f"UNIT_DIED,0,nil,0,0,{first}"),
        (7100, aura("APPLIED", second, '1282287,"毒牙"')),
        (8700, f'SPELL_DISPEL,{tank},{second},66,"净化",4,1282287,"毒牙",4,DEBUFF'),
        (8701, aura("REMOVED", second, '1282287,"毒牙"')),
        (9000, aura("APPLIED", second, '1310881,"幽暗炸弹"')),
        (9800, damage(second, '1283290,"剧毒之地"', 105, 55)),
        (9900, damage(tank, '130001,"测试位置"', 110, 55)),
        (10000, aura("REMOVED", second, '1310881,"幽暗炸弹"')),
        (10100, aura("APPLIED", tank, '1286837,"墓缚"')),
        (11000, aura("APPLIED", second, '1310881,"幽暗炸弹"')),
        (11300, damage(second, '1310882,"幽暗炸弹"', 105, 55)),
        (11300, aura("REMOVED", second, '1310881,"幽暗炸弹"')),
        (12000, aura("APPLIED", second, '1299838,"毒液爆裂"')),
        (13000, aura("APPLIED_DOSE", second, '1299838,"毒液爆裂"', 6)),
        (14000, aura("REMOVED", second, '1299838,"毒液爆裂"')),
        (14500, damage(boss, '11,"进攻"', 100, 55, source=second, hp=200)),
        (15000, 'ENCOUNTER_END,3429,"盘卷祭坛",16,20,0'),
    ]
    rows = ["9/2/2026 18:00:00.000+8  COMBAT_LOG_VERSION,22,ADVANCED_LOG_ENABLED,1,BUILD_VERSION,12.1.0,PROJECT_ID,1"]
    for start in (1000, 20000):
        for delta, event in sorted([*events, *extra_events], key=lambda item: item[0]):
            seconds, millis = divmod(start + delta, 1000)
            rows.append(f"9/2/2026 18:00:{seconds:02}.{millis:03}+8  {event}")
    return ("\r\n".join(rows)+"\r\n").encode()


def venom_raid_mechanics_fixture():
    tank = 'Player-1,"坦克",0,0'
    players = [tank, *(f'Player-{number},"队员{number}",0,0' for number in range(2, 7))]
    carrier, partner = players[1:3]
    rows = ["9/2/2026 18:00:00.000+8  COMBAT_LOG_VERSION,22,ADVANCED_LOG_ENABLED,1,BUILD_VERSION,12.1.0,PROJECT_ID,1"]

    def damage(boss, target, spell, x=100):
        guid = target.split(",", 1)[0]
        sample = f"{guid},0,700,1000,0,0,0,0,0,0,3,60,100,0,{x:.1f},55.0,2201,1.25,80"
        return f"SPELL_DAMAGE,{boss},{target},{spell},4,{sample},100,120,20,4,0,0,0,nil,nil,nil,ST"

    def encounter(start, encounter_id, name, events):
        common = [
            (0, f'ENCOUNTER_START,{encounter_id},"{name}",16,20'),
            (200, 'COMBATANT_INFO,Player-1,0,73,[]'),
            (11000, f'ENCOUNTER_END,{encounter_id},"{name}",16,20,0'),
        ]
        for delta, event in sorted([*common, *events], key=lambda item: item[0]):
            seconds, millis = divmod(start + delta, 1000)
            rows.append(f"9/2/2026 18:00:{seconds:02}.{millis:03}+8  {event}")

    boss = 'Creature-0-1-1-1-3470-A,"盘魂者内克扎莉",0,0'
    encounter(1000, 3470, "盘魂者内克扎莉", [
        (1000, f'SPELL_AURA_APPLIED,{boss},{carrier},1290361,"盘魂",4,DEBUFF'),
        (2000, f'SPELL_AURA_APPLIED,{boss},{partner},1287426,"精华撕裂",4,DEBUFF'),
        (4500, f'SPELL_DISPEL,{tank},{partner},66,"净化",4,1287426,"精华撕裂",4,DEBUFF'),
    ])

    boss = 'Creature-0-1-1-1-3420-A,"斯索拉克",0,0'
    mutilate, ravage = '1277027,"毁伤"', '1277002,"劫掠"'
    encounter(13000, 3420, "斯索拉克", [
        (1000, damage(boss, tank, ravage)),
        *((2000 + index * 10, damage(boss, player, mutilate)) for index, player in enumerate(players[:5])),
        *((5000 + index * 10, damage(boss, player, mutilate)) for index, player in enumerate(players)),
    ])

    boss = 'Creature-0-1-1-1-3421-A,"双子毒牙",0,0'
    hatchling = 'Creature-0-1-1-1-3421-B,"幼蛇",0,0'
    encounter(25000, 3421, "双子毒牙", [
        (1000, f'SPELL_AURA_APPLIED,{boss},{carrier},1290336,"永恒毒液",4,DEBUFF'),
        (2000, f'SPELL_AURA_APPLIED_DOSE,{boss},{carrier},1290336,"永恒毒液",4,DEBUFF,8'),
        (3000, f'SPELL_CAST_START,{hatchling},0,nil,0,0,1308385,"脏腑爆裂",4'),
        (3500, f'SPELL_INTERRUPT,{tank},{hatchling},77,"打断",4,1308385,"脏腑爆裂",4'),
        (4600, damage(boss, partner, '1291478,"腐蚀唾液"')),
    ])

    boss = 'Creature-0-1-1-1-3492-A,"乌拉特克",0,0'
    encounter(37000, 3492, "乌拉特克", [
        (400, f'SPELL_CAST_SUCCESS,{carrier},{boss},1002,"进攻",4'),
        (500, f'SPELL_CAST_SUCCESS,{partner},{boss},1002,"进攻",4'),
        (1000, f'SPELL_AURA_APPLIED,{boss},{carrier},1307612,"剧毒之壳",4,DEBUFF'),
        (1050, f'SPELL_AURA_APPLIED,{boss},{partner},1307612,"剧毒之壳",4,DEBUFF'),
        (3000, damage(boss, carrier, '1001,"测试位置"', 100)),
        (3050, damage(boss, partner, '1001,"测试位置"', 102)),
        (4000, f'SPELL_AURA_REMOVED,{boss},{carrier},1307612,"剧毒之壳",4,DEBUFF'),
        (6000, f'SPELL_AURA_APPLIED,{boss},{carrier},1295905,"毒蛇之咬",4,DEBUFF'),
        (7500, f'SPELL_AURA_APPLIED,{boss},{carrier},1318329,"钙化尸骸",4,DEBUFF'),
    ])
    return ("\r\n".join(rows) + "\r\n").encode()


class CombatWorkbenchTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            self.settings(
                COMBAT_LOG_ROOT=root / "hot", COMBAT_LOG_COLD_ROOT=root / "cold"
            )
        )
        User = get_user_model()
        self.owner = User.objects.create_user(username="主视角")
        self.member = User.objects.create_user(username="队员")
        self.client.force_login(self.owner)
        self.report = self.ingest(self.owner, 1)
        self.samples = analysis.catalog([self.report])[0]

    def ingest(self, owner, day, data=None):
        data = fixture(day) if data is None else data
        r = archive.create(owner, f"第{day}晚.txt", len(data))
        archive.put_part(owner, r.pk, 0, data)
        with patch.object(archive, "launch", side_effect=archive.collect):
            with self.captureOnCommitCallbacks(execute=True):
                archive.enqueue(owner, r.pk)
        r.refresh_from_db()
        self.assertEqual(r.state, "ready", r.message)
        return r

    def test_new_index_uses_partial_indexes_for_boss_events_and_deaths(self):
        with analysis.database(self.report) as db:
            self.assertEqual(db.execute("PRAGMA page_size").fetchone()[0], 8192)
            for table, expected in (
                ("event", {"death_lines"}),
                ("fact", {"fact_boss_time", "fact_key_time", "fact_wave"}),
                ("opportunity", {"opportunity_boss", "opportunity_key"}),
            ):
                indexes = db.execute(f"PRAGMA index_list({table})").fetchall()
                self.assertTrue(expected <= {row["name"] for row in indexes if row["partial"]})
            self.assertNotIn("fact_skill_line", {row["name"] for row in db.execute("PRAGMA index_list(fact)")})
            self.assertTrue(db.execute("SELECT 1 FROM sqlite_stat1 WHERE idx='fact_boss_time'").fetchone())

            boss_plan = db.execute(
                "EXPLAIN QUERY PLAN SELECT line FROM fact WHERE boss=? AND kind=? AND ms BETWEEN ? AND ?",
                (2, "SPELL_CAST_START", 0, 10**15),
            ).fetchall()
            death_plan = db.execute(
                "EXPLAIN QUERY PLAN SELECT line FROM event WHERE kind='UNIT_DIED' AND line BETWEEN ? AND ?",
                (4, 15),
            ).fetchall()
            self.assertIn("fact_boss_time", boss_plan[0]["detail"])
            self.assertIn("death_lines", death_plan[0]["detail"])

    def test_legacy_report_redirects_by_report_state_and_access(self):
        from django.utils import timezone

        report = self.report
        url = reverse("combat_report", args=[report.pk])
        library = reverse("combat_logs") + "?source=uploads"
        self.assertRedirects(self.client.get(url), reverse("combat_battles") + f"?log={report.pk}",
                             fetch_redirect_response=False)
        self.assertRedirects(self.client.get(url, {"fight": "2"}),
                             reverse("combat_analysis", args=[report.pk]) + "?fight=2",
                             fetch_redirect_response=False)
        report.summary["index_version"] = analysis.VERSION - 1
        report.save(update_fields=["summary"])
        self.assertRedirects(self.client.get(url), library, fetch_redirect_response=False)
        for state in ("uploading", "paused", "queued", "running", "failed"):
            with self.subTest(state=state):
                type(report).objects.filter(pk=report.pk).update(state=state)
                self.assertRedirects(self.client.get(url), library, fetch_redirect_response=False)
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.owner)
        type(report).objects.filter(pk=report.pk).update(expires_at=timezone.now())
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_comparison_reuses_localized_database_and_reports_progress(self):
        from django.http import QueryDict
        from botend.services import combat_boss_comparison as bosses

        report = self.ingest(self.owner, 2, phased_raid_fixture())
        samples = analysis.catalog([report])[0]
        with patch.object(analysis, "database", wraps=analysis.database) as database, patch.object(
            bosses.combat_loading, "message",
        ) as message:
            result = bosses.comparison(samples, QueryDict())
        database.assert_called_once_with(report)
        self.assertEqual(len(result["choices"]), 8)
        self.assertTrue(all("mechanics" in sample and "early_deaths" in sample for sample in result["shown"]))
        self.assertEqual([call.args[0] for call in message.call_args_list], [
            "正在计算各场首领血线与阶段进度…", "正在汇总重点场次的早期减员与机制检查…",
        ])

    def test_immutable_derived_cache_survives_local_cache_reset(self):
        from types import SimpleNamespace
        from django.conf import settings
        from django.core.cache.backends.locmem import LocMemCache

        first = LocMemCache("derived-first-worker", {})
        second = LocMemCache("derived-second-worker", {})
        kind = "fixture:hp"
        report = self.report
        expected = {1: ([3, 4], {7})}
        with patch.object(localization, "cache", first):
            self.assertEqual(localization.cached(report, kind, lambda: expected, persistent=True), expected)
        self.assertTrue(list((Path(settings.COMBAT_LOG_ROOT) / "analysis-derived").glob("*.djcache")))

        def unexpected():
            self.fail("应命中磁盘缓存")

        with patch.object(localization, "cache", second):
            self.assertEqual(localization.cached(report, kind, unexpected, persistent=True), expected)
            other = SimpleNamespace(pk=report.pk, published="new-publication")
            self.assertEqual(localization.cached(other, kind, lambda: "new", persistent=True), "new")
            with TemporaryDirectory() as folder, self.settings(COMBAT_LOG_ROOT=Path(folder)/"hot"):
                self.assertEqual(localization.cached(report, kind, lambda: "other root", persistent=True), "other root")

        with patch.object(localization, "cache", second), patch.object(
            localization, "_derived_storage", side_effect=OSError("disk unavailable"),
        ):
            self.assertEqual(localization.cached(report, "unavailable", lambda: "computed", persistent=True), "computed")

    def test_superuser_can_read_unshared_logs_and_collections(self):
        admin = get_user_model().objects.create_superuser(username="管理员")
        book = CombatLogCollection.objects.create(owner=self.owner, title="未共享合集")
        library = reverse("combat_logs") + "?source=uploads"
        battles = reverse("combat_battles") + f"?source=1&log={self.report.pk}"
        detail = reverse("combat_report", args=[self.report.pk])
        download = reverse("combat_download", args=[self.report.pk])
        collection = reverse("combat_collection", args=[book.pk])
        highlights = reverse("combat_highlights", args=[self.report.pk])
        death = {"fight": 1, "death": 14}

        self.client.force_login(admin)
        page = self.client.get(library)
        self.assertContains(page, self.report.filename)
        self.assertContains(page, book.title)
        self.assertContains(self.client.get(battles), "团本首领")
        self.assertRedirects(self.client.get(detail), reverse("combat_battles") + f"?log={self.report.pk}",
                             fetch_redirect_response=False)
        self.assertContains(self.client.get(collection), book.title)
        response = self.client.get(download)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), fixture())
        with patch("core.glm.GLMClient") as model:
            model.return_value.available = True
            model.return_value.send_message.return_value = "[7]"
            self.assertEqual(self.client.post(highlights, death).json(), {"lines": [7]})

        own_report = self.ingest(admin, 2)
        response = self.client.post(collection, {"action": "attach", "report": own_report.pk})
        self.assertEqual(response.status_code, 404)
        remove = reverse("combat_remove", args=[self.report.pk])
        self.assertEqual(self.client.post(remove).status_code, 404)

        self.client.force_login(self.member)
        page = self.client.get(library)
        self.assertNotContains(page, self.report.filename)
        self.assertNotContains(page, book.title)
        for url in (battles, detail, download, collection):
            self.assertEqual(self.client.get(url).status_code, 404, url)
        self.assertEqual(self.client.post(highlights, death).status_code, 404)

    def test_cached_battle_directory_rechecks_filters_revision_and_reader(self):
        from botend.dashboard import combat_library
        from django.utils import timezone

        book = CombatLogCollection.objects.create(owner=self.owner, title="共享目录")
        book.reports.add(self.report)
        book.readers.add(self.member)
        self.client.force_login(self.member)
        url = reverse("combat_battles")
        query = {"log": str(self.report.pk)}
        browser = {"HTTP_SEC_FETCH_DEST":"document", "HTTP_ACCEPT":"text/html"}
        fetch = {"HTTP_SEC_FETCH_DEST":"empty", "HTTP_ACCEPT":"text/html"}
        with patch.object(combat_library, "local_groups", wraps=combat_library.local_groups) as groups:
            cold = self.client.get(url, query, **browser)
            self.assertTemplateUsed(cold, "dashboard/combat_loading.html")
            page = self.client.get(cold.context["continue_url"], **fetch, HTTP_X_COMBAT_NAVIGATION="continue")
            self.assertEqual(page.status_code, 200)
            warm = self.client.get(url, query, **browser)
            self.assertEqual(warm.content, page.content)
            self.assertIn("no-store", warm["Cache-Control"])
            self.assertEqual(groups.call_count, 1)
            reload = self.client.get(url, query, **browser, HTTP_CACHE_CONTROL="no-cache")
            self.assertIn("refresh=1", reload.context["continue_url"])
            changed = self.client.get(url, {**query, "q":"另一组筛选"}, **browser)
            self.assertTemplateUsed(changed, "dashboard/combat_loading.html")
            type(self.report).objects.filter(pk=self.report.pk).update(updated_at=timezone.now())
            self.assertTemplateUsed(self.client.get(url, query, **browser), "dashboard/combat_loading.html")
            self.assertEqual(self.client.get(url, query, **fetch).status_code, 200)
            self.assertEqual(groups.call_count, 2)
            book.readers.remove(self.member)
            self.assertEqual(self.client.get(url, query, **browser).status_code, 404)

    def test_replay_cache_separates_document_and_chunks(self):
        from botend.services import combat_log_replay

        url = reverse("combat_replay", args=[self.report.pk, self.samples[0]["id"]])
        fetch = {"HTTP_SEC_FETCH_DEST":"empty"}
        with patch.object(combat_log_replay, "read", wraps=combat_log_replay.read) as read:
            page = self.client.get(url, **fetch)
            chunk = self.client.get(url, {"chunk":0}, **fetch)
            self.assertEqual((page.status_code, chunk.status_code), (200, 200))
            self.assertEqual(self.client.get(url, **fetch).content, page.content)
            self.assertEqual(self.client.get(url, {"chunk":0}, **fetch).json(), chunk.json())
            self.assertEqual(read.call_count, 2)

    def test_analysis_back_preserves_first_wave_cache_key_and_large_pages(self):
        from django.http import HttpResponse
        from botend.dashboard import combat_workbench
        from uuid import uuid4

        url = reverse("combat_analysis", args=[self.report.pk]) + "?fight=1"
        browser = {"HTTP_SEC_FETCH_DEST":"document", "HTTP_ACCEPT":"text/html"}
        ajax = {"HTTP_SEC_FETCH_DEST":"empty"}
        first = self.client.get(url, **ajax)
        self.assertEqual(first.context["active_wave"]["label"], "第 1 波")
        key = first.context["replay_back"]
        self.assertEqual(key, "fight=1")
        replay = self.client.get(reverse("combat_replay", args=[self.report.pk, 1]), {"back":key})
        self.assertEqual(replay.context["analysis_url"], url)
        with patch.object(analysis, "run", wraps=analysis.run) as run:
            for subpage in (replay, self.client.get(first.context["players"][0]["actor_url"]),
                    self.client.get(reverse("combat_evidence", args=[self.report.pk, 7]), {"back":key}),
                    self.client.get(reverse("combat_review", args=[self.report.pk, 1, "death", 14]), {"back":key})):
                self.assertEqual(subpage.context["analysis_url"], url)
                returned = self.client.get(subpage.context["analysis_url"], **browser)
                self.assertEqual(returned.content, first.content)
                self.assertIn("no-store", returned["Cache-Control"])
            run.assert_not_called()

        large = b"a" * (600 * 1024)
        with patch.object(combat_workbench, "render_analysis", side_effect=[HttpResponse(large), HttpResponse(large+b"2"), HttpResponse(large+b"3")]) as compute:
            url += "&wave=all"
            self.assertEqual(self.client.get(url, **ajax).content, large)
            self.assertEqual(self.client.get(url, **browser).content, large)
            self.assertEqual(self.client.get(url+"&refresh=1", **ajax).content, large+b"2")
            self.assertEqual(self.client.get(url, **browser).content, large+b"2")
            new_version = uuid4()
            type(self.report).objects.filter(pk=self.report.pk).update(published=new_version)
            self.assertEqual(self.client.get(url, **ajax).content, large+b"3")
            self.assertEqual(compute.call_count, 3)
        probe = self.client.get(url, **ajax, HTTP_X_COMBAT_VIEW="revision")
        self.assertTrue(probe.json()["identity"].endswith(str(new_version)))

    def test_player_panel_uses_recorded_build_and_cast_filters(self):
        import sqlite3
        import zlib
        from contextlib import closing
        from types import SimpleNamespace

        from django.core.cache import cache
        from django.db import OperationalError, connection
        from botend.models import WowSpellEffectSnapshot
        from botend.services import combat_log_visuals as visuals

        version = WowTalentVersion.objects.create(key="combat-tree", current_build="12.1.0", branch="retail")
        for index, tree in enumerate(("class", "hero", "spec"), 1):
            WowTalentNodeMetadata.objects.create(talent_version=version, class_name="Mage", spec_name="Fire",
                tree_type=tree, talent_id=700+index, node_id=800+index, spell_id=100+index, row=1, column=1,
                name_zh=f"快照天赋{index}", source="db2", db2_subtree_id=10 if tree == "hero" else 0)
        WowItemSnapshot.objects.create(item_id=300, name_zh="快照法杖")
        rows = fixture(2).splitlines(keepends=True)
        ratings = [100,200,300,400,0]+list(range(17))
        info = ('9/2/2026 18:00:01.500+8  COMBATANT_INFO,Player-1,0,' + ','.join(map(str, ratings))
                + ',63,[(701,801,1),(702,802,1),(703,803,1)],(),[(300,613,(990),(3),(991,610))],[]\r\n').encode()
        cast = '9/2/2026 18:00:05.500+8  SPELL_CAST_SUCCESS,Player-1,"甲",0,0,Creature-1,"首领",0,0,409,"法术",4\r\n'.encode()
        other = cast.replace(b"Player-1", b"Player-2").replace("甲".encode(), "乙".encode())
        healer = b"9/2/2026 18:00:05.500+8  COMBATANT_INFO,Player-2,0,105,[(701,801,1)]\r\n"
        teammate = b"9/2/2026 18:00:06.500+8  COMBATANT_INFO,Player-4,0,73,[(701,801,1)]\r\n"
        outsider = rows[8].replace('Player-1,"甲"'.encode(), 'Player-3,"路过玩家"'.encode())
        report = self.ingest(self.owner, 2, b"".join([*rows[:2], info, *rows[2:5], *([cast]*82), healer, other,
                                                     *rows[5:8], teammate, rows[8], outsider, *rows[9:]]))
        with closing(sqlite3.connect(archive.index_path(report))) as db:
            self.assertEqual(db.execute("SELECT kind FROM fact JOIN actor ON actor.id=dst WHERE guid='Player-3'").fetchone(),
                             ("SPELL_AURA_APPLIED",))
            # 模拟旧索引中同一轴上落到场次边界外的残留事件。
            db.execute("INSERT INTO actor VALUES (999,'Player-5','其他场次玩家','Player')")
            db.execute("INSERT INTO fact(line,ms,keystone,kind,src,spell) "
                       "SELECT end_line+1,end_ms,id,'SPELL_CAST_SUCCESS',999,'409' FROM fight WHERE id=1")
            db.commit()
        path = reverse("combat_analysis", args=[report.pk])
        page = self.client.get(path, {"fight":1})
        self.assertNotContains(page, "角色与天赋")
        self.assertEqual([tab[0] for tab in page.context["player_tabs"]], ["玩家详情", "施法序列"])
        for _, url, _, _ in page.context["player_tabs"]:
            self.assertNotIn("actor=", url)
        for season, score in ((1, 2400), (2, 2550)):
            PlayerSpecTopPlayer.objects.create(season_id=season, region="tw", realm="测试服",
                                               character_name="甲", class_name="Mage", spec_name="Fire", score=score)
        profile = {"fight":1, "panel":"player", "actor":"Player-1"}
        with patch.object(combat_log_actor, "inspect") as inspect:
            roster_page = self.client.get(path, {"fight":1, "panel":"player", "source":"Player-1"})
            inspect.assert_not_called()
        self.assertContains(roster_page, "参战玩家列表（3 人）")
        self.assertNotContains(roster_page, "本场实战")
        tank, healer_row, damage = roster_page.context["player_roster"]
        self.assertEqual([(p["guid"], p["role_label"]) for p in (tank, healer_row, damage)],
                         [("Player-4", "坦克"), ("Player-2", "治疗"), ("Player-1", "输出")])
        self.assertIsNone(healer_row["rio_score"])
        self.assertEqual((damage["item_level"], damage["rio_score"], damage["deaths"]), (613, 2550, 1))
        self.assertAlmostEqual(damage["dps"], 70 / 29)
        self.assertAlmostEqual(damage["hps"], 75 / 29)
        for text in ("613", "2,550", "2.4 / 2.6"):
            self.assertContains(roster_page, text)
        self.assertEqual(self.client.get(path, dict(profile, actor="Player-99")).status_code, 404)

        fragment = self.client.get(path, profile, headers={"X-Combat-View": "player-detail"})
        self.assertTemplateUsed(fragment, "dashboard/_combat_player_detail.html")
        self.assertTemplateNotUsed(fragment, "dashboard/combat_explorer.html")
        self.assertNotContains(fragment, "参战玩家列表")
        for text in ("快照法杖", "快照天赋1", "本场实战"):
            self.assertContains(fragment, text)

        detail = self.client.get(path, profile)
        self.assertContains(detail, "参战玩家列表（3 人）")
        self.assertContains(detail, "本场实战")
        self.assertTemplateUsed(detail, "portal/spec_detail/_talent_tree.html")
        build, = detail.context["builds"]
        self.assertEqual([tree["tree_type"] for tree in build["render_model"]["trees"]], ["class", "hero", "spec"])
        self.assertEqual((dict(build["stats"])["智力"], build["item_level"], build["gear"][0]["name"]), (400,613,"快照法杖"))
        self.assertEqual(detail.context["player_metrics"]["damage"], 70)
        detail = self.client.get(path, dict(profile, actor="Player-2"))
        self.assertEqual(detail.context["actor"]["guid"], "Player-2")
        with patch.object(combat_log_actor, "inspect") as inspect:
            default_casts = self.client.get(path, {"fight":1, "panel":"casts"})
            inspect.assert_not_called()
        self.assertContains(default_casts, "点击上方任意玩家加载其施法序列")
        self.assertNotContains(default_casts, "应用施法筛选")
        self.assertEqual([p["guid"] for p in default_casts.context["player_roster"]],
                         [p["guid"] for p in roster_page.context["player_roster"]])
        direct_casts = self.client.get(path + fragment.context["casts_url"])
        self.assertEqual(direct_casts.context["actor"]["guid"], "Player-1")
        self.assertEqual(direct_casts.context["profile_url"], "?fight=1&panel=player&actor=Player-1")
        params = dict(fight=1, panel="casts", actor="Player-1", cast_kind="SPELL_CAST_SUCCESS", from_ms=4000, to_ms=5000)
        cast_fragment = self.client.get(path, params, headers={"X-Combat-View": "player-detail"})
        self.assertTemplateUsed(cast_fragment, "dashboard/_combat_player_detail.html")
        self.assertTemplateNotUsed(cast_fragment, "dashboard/combat_explorer.html")
        self.assertContains(cast_fragment, "甲")
        self.assertContains(cast_fragment, "应用施法筛选")
        self.assertContains(cast_fragment, "后续施法")
        self.assertEqual(len(cast_fragment.context["casts"]), 80)
        casts = self.client.get(path, params)
        self.assertContains(casts, "参战玩家列表（3 人）")
        self.assertContains(casts, "应用施法筛选")
        self.assertContains(casts, "后续施法")
        self.assertEqual({p["guid"] for p in casts.context["players"]}, {"Player-1", "Player-2", "Player-4"})
        self.assertNotContains(casts, "路过玩家")
        self.assertNotContains(casts, "其他场次玩家")
        bench = self.client.get(path, dict(params, actor="Player-4"))
        self.assertEqual(bench.context["actor"]["guid"], "Player-4")
        self.assertContains(bench, "当前时间与动作筛选下没有匹配的施法。")
        self.assertEqual(len(casts.context["casts"]), 80)
        later = self.client.get(path + casts.context["next_casts"])
        self.assertEqual(len(later.context["casts"]), 2)
        self.assertEqual({c["kind"] for c in later.context["casts"]}, {"SPELL_CAST_SUCCESS"})
        self.assertFalse(self.client.get(path, dict(params, to_ms=4400)).context["casts"])
        original_nodes = visuals.TalentMetadataProvider.get_full_tree_nodes

        def incomplete_choice(provider, *args):
            nodes = original_nodes(provider, *args)
            node = next(node for node in nodes if node["node_id"] == 801)
            node["choice_options"] = [{"node_id": 801, "name": "缺少编号的选项"}]
            return nodes

        with patch.object(visuals.TalentMetadataProvider, "get_full_tree_nodes", incomplete_choice):
            incomplete = self.client.get(path, profile)
        self.assertContains(incomplete, "缺少与该快照匹配的完整天赋树资料")
        self.assertContains(incomplete, "快照天赋1")
        self.assertTemplateNotUsed(incomplete, "portal/spec_detail/_talent_tree.html")
        with patch.object(visuals, "build_talent_render_model", return_value=SimpleNamespace(layout_mode="three-column")):
            self.assertContains(self.client.get(path, profile), "快照天赋1")

        for model in (WowItemSnapshot, WowSpellEffectSnapshot, WowSpellSnapshot):
            with self.subTest(missing_catalog=model.__name__):
                table = connection.ops.quote_name(model._meta.db_table)

                def missing_catalog(execute, sql, params, many, context):
                    if table in sql:
                        raise OperationalError("辅助资料表不可用")
                    return execute(sql, params, many, context)

                if model is WowSpellSnapshot:
                    cache.delete(f"combat-zh-v1:{report.pk}:{report.published}:entities")
                with connection.execute_wrapper(missing_catalog), self.assertLogs(visuals.__name__, level="WARNING"):
                    missing_gear = self.client.get(path, profile)
                self.assertContains(missing_gear, "物品 #300" if model is WowItemSnapshot else "快照法杖")
                self.assertContains(missing_gear, "#990")
                if model is WowSpellSnapshot:
                    self.assertContains(missing_gear, "缺少与该快照匹配的完整天赋树资料")
        with closing(sqlite3.connect(archive.index_path(report))) as db:
            db.execute("DROP TABLE combatant_profile")
            db.execute("DROP TABLE replay_hp")
            db.commit()
        old_panel = self.client.get(path, profile)
        self.assertContains(old_panel, "快照法杖")
        self.assertEqual(old_panel.context["health"], {})
        legacy = self.client.get(reverse("combat_actor", args=[report.pk, 1, "Player-1"]))
        self.assertEqual(legacy.context["builds"][0]["gear"][0]["id"], 300)
        with patch.object(archive, "read_block", side_effect=zlib.error), self.assertLogs(visuals.__name__, level="WARNING"):
            self.assertContains(self.client.get(path, profile), "这条快照缺少可识别的属性与装备")
        report.part_size = 0
        for sessions in ([], [{}]):
            with self.subTest(sessions=sessions):
                report.summary["sessions"] = sessions
                report.save(update_fields=["summary", "part_size"])
                with patch.object(archive, "read_block") as read_block, self.assertLogs(visuals.__name__, level="WARNING"):
                    invalid = self.client.get(path, profile)
                    read_block.assert_not_called()
                self.assertContains(invalid, "快照天赋1")
                self.assertTemplateNotUsed(invalid, "portal/spec_detail/_talent_tree.html")

    def test_cast_panel_with_only_passive_targets_shows_empty_state(self):
        rows = fixture(2).splitlines(keepends=True)
        report = self.ingest(self.owner, 2, b"".join([*rows[:3], rows[3], rows[8], rows[14], rows[-1]]))
        fight = next(s for s in analysis.catalog([report])[0] if s["kind"] == "首领")
        url = reverse("combat_analysis", args=[report.pk])
        params = {"fight":fight["id"], "panel":"casts"}
        page = self.client.get(url, params)
        self.assertContains(page, "本场没有可确认的参战玩家。")
        self.assertFalse(page.context["player_roster"])
        self.assertEqual(self.client.get(url, dict(params, actor="Player-1")).status_code, 404)

    def test_wcl_combatant_profile_persists_without_talent_payload(self):
        import json
        import sqlite3
        from contextlib import closing
        from botend.services import combat_wcl_index

        code = "A" * 16
        raw = dict(code=code, startTime=0, masterData=dict(actors=[dict(id=1, type="Player", name="甲")], abilities=[]))
        fight = dict(id=1, startTime=0, endTime=1000, dungeon=False, kill=True, encounterID=1, label="首领", difficulty=16)
        snapshots = [dict(type="combatantinfo", sourceID=1, timestamp=0, specID=63, strength=25,
                          versatilityDamageDone=14, gear=[dict(id=301, itemLevel=613, permanentEnchant=901, gems=[dict(id=902)])]),
                     dict(type="cast", sourceID=1, timestamp=200, abilityGameID=100)]
        with closing(sqlite3.connect(":memory:")) as db:
            combat_wcl_index.build(db, raw, fight, snapshots)
            guid, payload = db.execute("SELECT guid,payload FROM combatant_profile").fetchone()
            self.assertEqual(guid, f"Player-WCL-{code}-1")
            data = json.loads(payload)
            self.assertEqual(data["stats"], {"strength":25, "versatility":14})
            self.assertEqual(data["gear"], [dict(id=301, slot=0, itemLevel=613, enchants=[901], gems=[902])])

    def test_wcl_player_panel_renders_recorded_gear_and_talents(self):
        from botend.services import combat_wcl_index

        code = "C" * 16
        fight = dict(id=1, startTime=0, endTime=1000, kill=True, encounterID=1, name="测试首领", difficulty=16, fightPercentage=0)
        actor = dict(id=1, type="Player", name="ArchiveMage-Test-Realm", subType="Mage")
        ability = dict(gameID=100, name="测试技能")
        raw = dict(code=code, title="归档报告", startTime=1730000000000, zone={"id":55},
                   fights=[fight], masterData=dict(actors=[actor], abilities=[ability]))
        snapshots = [dict(type="combatantinfo", fight=1, timestamp=0, sourceID=1, specID=63, itemLevel=617,
                          gear=[dict(id=301, itemLevel=613)], talentTree=[dict(id=801, rank=2, spellID=100)]),
                     dict(type="cast", fight=1, timestamp=200, sourceID=1, abilityGameID=100)]
        guid = f"Player-WCL-{code}-1"
        WowItemSnapshot.objects.create(item_id=301, name_zh="归档装备")
        for realm, score in (("Test Realm", 2600), ("another-realm", 3000)):
            PlayerSpecTopPlayer.objects.create(season_id=1, region="tw", realm=realm,
                                               character_name="archivemage", class_name="Mage", spec_name="Fire", score=score)
        with patch.object(combat_wcl_index, "read", side_effect=[raw, {"events":{"data":snapshots, "nextPageTimestamp":None}}]):
            landing = self.client.get(reverse("combat_wcl_single", args=[code, 1]), follow=True)
        self.assertEqual(landing.status_code, 200)
        url = reverse("combat_analysis", args=[landing.context["report"].pk])
        page = self.client.get(url, {"fight":1, "panel":"player", "actor":guid})
        self.assertContains(page, "本场实战")
        self.assertContains(page, "归档装备")
        self.assertEqual(page.context["builds"][0]["gear"][0]["itemLevel"], 613)
        player, = page.context["player_roster"]
        self.assertEqual((player["item_level"], player["rio_score"]), (617, 2600))
        self.assertEqual(page.context["actor"]["guid"], guid)
        self.assertEqual(page.context["builds"][0]["items"][0]["rank"], 2)

    def test_observed_talent_spec_and_spell_icons_reach_workbench(self):
        version = WowTalentVersion.objects.create(key="visual-retail", branch="retail")
        WowTalentNodeMetadata.objects.create(talent_version=version, class_name="Mage", spec_name="Fire",
            talent_id=701, node_id=801, name_zh="实测天赋", icon="spell_fire_flamebolt")
        WowSpellSnapshot.objects.create(branch="wow", locale="zhCN", spell_id=11, icon="spell_fire_fireball")
        lines = fixture(2).splitlines(keepends=True)
        info = b"9/2/2026 18:00:01.500+8  COMBATANT_INFO,Player-1,0,63,[(701,801,2)],[(999,998,1)]\r\n"
        lines.insert(2, info)
        r = self.ingest(self.owner, 2, b"".join(lines))
        sample = next(s for s in analysis.catalog([r])[0] if s["kind"] == "钥匙")
        path = reverse("combat_analysis", args=[r.pk])
        query = {"fight": sample["id"], "wave": "all"}
        page = self.client.get(path, query)
        row = next(a for a in page.context["rows"] if a["ident"] == "Player-1")
        self.assertEqual(row["icon_label"], "法师 · 火焰")
        actor = self.client.get(row["actor_url"])
        self.assertContains(actor, "实测天赋")
        self.assertContains(actor, "spell_fire_flamebolt.jpg")
        self.assertEqual([(t["entry"], t["rank"]) for t in actor.context["builds"][0]["items"]], [(801, 2)])
        self.assertEqual(self.client.get(actor.context["analysis_url"]).context["selected"]["id"], sample["id"])
        self.assertContains(self.client.get(path, dict(query, group="ability")), "spell_fire_fireball.jpg")
        self.assertContains(self.client.get(path, dict(query, panel="events")), "spell_fire_fireball.jpg")
        choices = self.client.get(path, dict(query, panel="pick", group="ability"), HTTP_X_COMBAT_VIEW="choices")
        self.assertTrue(any("spell_fire_fireball.jpg" in item["icon"] for item in choices.json()["items"]))

    def test_buff_window_unions_sources_and_preserves_actor_scope(self):
        rows = fixture().decode().splitlines(keepends=True)
        aura = rows[8].replace("DEBUFF", "BUFF")
        def event(second, action, other=False):
            row = aura.replace(":09.", f":{second:02}.").replace("APPLIED", action)
            return row.replace("Creature-1", "Creature-2") if other else row
        extra = [event(0, "APPLIED"), event(6, "APPLIED", True), event(8, "REFRESH"),
                 event(9, "REMOVED"), event(11, "REMOVED", True), event(13, "APPLIED")]
        report = self.ingest(self.owner, 2, "".join(sorted(rows + extra)).encode())
        path = reverse("combat_analysis", args=[report.pk])
        query = dict(fight=1, metric="auras", wave="-2", start=6, end=9)
        page = self.client.get(path, query)
        self.assertContains(page, "Buff 覆盖率")
        buff, = page.context["coverage"]
        self.assertEqual((buff["seconds"], buff["window_seconds"], buff["percent"]), (3, 3, 100))
        actor = self.client.get(page.context["players"][0]["actor_url"])
        self.assertEqual([(a["category"], a["seconds"]) for a in actor.context["auras"]], [("BUFF", 3), ("DEBUFF", 1)])
        whole = self.client.get(path, {**query, "start":0, "end":25}).context["coverage"][0]
        self.assertEqual((whole["seconds"], whole["window_seconds"], whole["percent"]), (8, 11, 72.73))
        self.assertEqual(self.client.get(path, {**query, "aura_view":"self", "source":"Creature-1"}).context["coverage"][0]["seconds"], 2)
        self.assertEqual(self.client.get(path, {**query, "start":13, "end":15}).context["coverage"], [])
        pick = self.client.get(path, {**query, "panel":"pick", "group":"ability"}, HTTP_X_COMBAT_VIEW="choices")
        self.assertEqual([(r["id"], r["hits"]) for r in pick.json()["items"]], [("55", 0)])

    def test_buff_windows_use_each_attempts_observed_duration(self):
        first = self.ingest(self.owner, 2, fixture(2).replace(b"DEBUFF", b"BUFF"))
        second = self.ingest(self.owner, 3, fixture(3).replace(b"DEBUFF", b"BUFF")
                             .replace(b"18:00:15.000", b"18:00:19.000"))
        samples = [s for s in analysis.catalog([first, second])[0] if s["kind"] == "首领"]
        result = analysis.run(samples, {"metric":"auras", "panel":"table", "start":"5", "end":"15"})
        self.assertEqual([(r["seconds"], r["window_seconds"], r["percent"]) for r in result["coverage"]],
                         [(2, 6, 33.33), (2, 10, 20)])

    def test_cast_sides_and_failed_keypresses(self):
        rows = fixture(2).splitlines(keepends=True)
        player_cast = rows[5].replace('Creature-1,"首领",0,0,Player-1,"甲"'.encode(),
                                      'Player-1,"甲",0,0,Creature-1,"首领"'.encode())
        failed = player_cast.replace(b"SPELL_CAST_SUCCESS", b"SPELL_CAST_FAILED")
        summon = player_cast.replace(b"SPELL_CAST_SUCCESS", b"SPELL_SUMMON").replace(b"Creature-1", b"Creature-9")
        pet_cast = player_cast.replace(b"Player-1", b"Creature-9")
        report = self.ingest(self.owner, 2, b"".join(rows[:6] + [player_cast, failed, summon, pet_cast] + rows[6:]))
        path = reverse("combat_analysis", args=[report.pk])
        query = {"fight": 2, "panel": "casts", "actor": "Player-1"}
        sequence = self.client.get(path, query)
        self.assertContains(sequence, "默认隐藏")
        kinds = [row["kind"] for row in sequence.context["casts"]]
        self.assertIn("SPELL_CAST_SUCCESS", kinds)
        self.assertNotIn("SPELL_CAST_FAILED", kinds)
        failures = self.client.get(path, dict(query, cast_kind="SPELL_CAST_FAILED"))
        self.assertEqual([row["kind"] for row in failures.context["casts"]], ["SPELL_CAST_FAILED"])
        player = self.client.get(path, {"fight": 2, "metric": "casts", "side": "all"})
        self.assertEqual([(r["ident"], r["hits"]) for r in player.context["rows"]], [("Player-1", 1)])
        self.assertNotContains(player, '<select name="side">')
        for attribution, expected in (("owner", {"Player-1": 2}), ("separate", {"Player-1": 1, "Creature-9": 1})):
            pets = self.client.get(path, {"fight": 2, "metric": "casts", "pets": attribution})
            self.assertEqual({r["ident"]: r["hits"] for r in pets.context["rows"]}, expected)
        enemy_url = next(url for _, url, _, metric in player.context["cast_tabs"] if metric == "enemycasts")
        enemies = self.client.get(path + enemy_url)
        self.assertEqual([(r["ident"], r["hits"]) for r in enemies.context["rows"]], [("Creature-1", 3)])

    def test_heal_totals_and_incoming_damage_drilldown(self):
        rows = fixture(2).splitlines(keepends=True)
        npc_heal = rows[7].replace(b"Player-1", b"Creature-1")
        npc_heals_player = rows[7].replace(b"Player-1", b"Creature-1", 1)
        report = self.ingest(self.owner, 2, b"".join(rows[:8] + [npc_heal, npc_heals_player] + rows[8:]))
        path = reverse("combat_analysis", args=[report.pk])
        heal = self.client.get(path, {"fight": 2, "metric": "heal", "side": "npc", "group": "target"})
        self.assertContains(heal, "过量治疗量")
        self.assertContains(heal, "<th>过量治疗</th>")
        tabs = {key: label for label, _, _, key in heal.context["metric_tabs"]}
        self.assertEqual(tabs["heal"], "治疗")
        self.assertNotIn("overheal", tabs)
        self.assertEqual([(r["ident"], r["value"], r["excess"], r["hits"]) for r in heal.context["rows"]],
                         [("Player-1", 75, 15, 1)])
        self.assertEqual((heal.context["total_excess"], round(heal.context["total_excess_pct"], 1)), (15, 16.7))
        legacy = self.client.get(path, {"fight": 2, "metric": "overheal"})
        self.assertContains(legacy, "有效治疗量")
        self.assertEqual(legacy.context["metric"], "heal")
        taken = self.client.get(path, {"fight": 2, "metric": "taken"})
        spells = self.client.get(path + taken.context["rows"][0]["url"])
        sources = self.client.get(path + spells.context["rows"][0]["url"])
        self.assertEqual((sources.context["group"], sources.wsgi_request.GET["target"],
                          sources.wsgi_request.GET["ability"]), ("source", "Player-1", "33"))
        self.assertEqual([r["ident"] for r in sources.context["rows"]], ["Creature-1"])

    def test_applied_debuff_keeps_enemy_targets_and_separates_casters(self):
        rows = fixture(2).splitlines(keepends=True)
        outgoing = rows[8].replace('Creature-1,"首领",0,0,Player-1,"甲"'.encode(),
                                   'Player-1,"甲",0,0,Creature-1,"首领"'.encode())
        second = outgoing.replace(b"Player-1", b"Player-2")
        shared_buff = outgoing.replace(b"Creature-1", b"Player-2").replace(b"DEBUFF", b"BUFF")
        self_buff = shared_buff.replace(b"Player-2", b"Player-1")
        report = self.ingest(self.owner, 2, b"".join(rows[:9] + [outgoing, second, shared_buff, self_buff] + rows[9:]))
        path = reverse("combat_analysis", args=[report.pk])
        buffs = self.client.get(path, {"fight": 2, "metric": "auras", "target": "Player-1"})
        self.assertEqual([r["guid"] for r in buffs.context["coverage"]], ["Player-1"])
        buffs_given = self.client.get(path + buffs.context["aura_perspective"]["applied_url"])
        self.assertEqual([r["guid"] for r in buffs_given.context["coverage"]], ["Player-2"])
        held = self.client.get(path, {"fight": 2, "metric": "debuffs"})
        self.assertContains(held, "持有 Debuff（自身获得）")
        self.assertContains(held, "施加 Debuff（对外施加）")
        self.assertEqual([r["guid"] for r in held.context["coverage"]], ["Player-1"])
        applied = self.client.get(path + held.context["aura_perspective"]["applied_url"])
        self.assertContains(applied, "<th>施加者</th>")
        self.assertEqual({(r["guid"], tuple(r["sources"])) for r in applied.context["coverage"]},
                         {("Creature-1", ("Player-1",)), ("Creature-1", ("Player-2",))})
        mine = self.client.get(path, {"fight": 2, "metric": "debuffs", "target": "Player-1"})
        applied = self.client.get(path + mine.context["aura_perspective"]["applied_url"])
        self.assertNotIn("target", applied.wsgi_request.GET)
        self.assertEqual([(r["guid"], tuple(r["sources"])) for r in applied.context["coverage"]],
                         [("Creature-1", ("Player-1",))])
        self.assertEqual(applied.context["matched_hits"], 1)
        restored = self.client.get(path + applied.context["aura_perspective"]["self_url"])
        self.assertEqual(restored.wsgi_request.GET["target"], "Player-1")
        self.assertNotIn("source", restored.wsgi_request.GET)

    def test_damage_metrics_and_buff_debuff_self_perspective(self):
        rows = fixture(2).decode().splitlines(True)
        buff_row = rows[8].replace("DEBUFF", "BUFF").replace(',55,"光环"', ',77,"自增益"').replace("Creature-1", "Player-1")
        debuff_at_death = rows[8].replace("18:00:09.000", "18:00:13.000")
        raw = "".join([*rows[:9], buff_row, *rows[9:13], debuff_at_death, *rows[13:]]).encode()
        report = self.ingest(self.owner, 2, raw)
        path = reverse("combat_analysis", args=[report.pk])

        # 1. Damage table exposes hits, average, max_val, DPS and renders dedicated headers
        dmg_page = self.client.get(path, {"fight": 1, "metric": "damage", "source": "Player-1", "group": "ability"})
        self.assertContains(dmg_page, "打击次数")
        self.assertContains(dmg_page, "平均每击")
        self.assertContains(dmg_page, "最高单击")
        dmg_row = dmg_page.context["rows"][0]
        self.assertGreater(dmg_row["hits"], 0)
        self.assertIsNotNone(dmg_row["avg"])
        self.assertIsNotNone(dmg_row["max_val"])

        # 2. Switching from damage (source=Player-1) to Buff / Debuff maps source -> target (self-received)
        tabs = {key: url for _label, url, _active, key in dmg_page.context["metric_tabs"]}
        self.assertIn("target=Player-1", tabs["auras"])
        self.assertNotIn("source=Player-1", tabs["auras"])
        self.assertIn("target=Player-1", tabs["debuffs"])

        # 3. Buff vs Debuff are strictly separated and expose trigger count (applications) & source_label
        buff_page = self.client.get(path, {"fight": 1, "metric": "auras", "wave": "-2", "target": "Player-1"})
        self.assertEqual([r["spell"] for r in buff_page.context["coverage"]], ["77"])
        self.assertEqual(buff_page.context["coverage"][0]["applications"], 1)
        self.assertEqual(buff_page.context["aura_perspective"]["mode"], "self")

        debuff_page = self.client.get(path, {"fight": 1, "metric": "debuffs", "wave": "-2", "target": "Player-1"})
        self.assertContains(debuff_page, "Debuff 覆盖率")
        self.assertEqual([r["spell"] for r in debuff_page.context["coverage"]], ["55"])
        self.assertEqual(debuff_page.context["coverage"][0]["applications"], 2)
        self.assertEqual(debuff_page.context["aura_perspective"]["mode"], "self")

        # 4. Deaths view renders WCL-style death cards with killing blow and active state instead of a generic group table
        death_page = self.client.get(path, {"fight": 1, "metric": "deaths", "wave": "-2"})
        self.assertContains(death_page, "逐次死亡复盘")
        self.assertContains(death_page, "致死原因")
        self.assertNotContains(death_page, "贡献明细")
        self.assertEqual(len(death_page.context["deaths"]), 1)
        death = death_page.context["deaths"][0]
        self.assertEqual(death["guid"], "Player-1")
        self.assertIsNotNone(death["killing_blow"])
        self.assertEqual(death["killing_blow"]["spell"], "爆炸")
        self.assertGreater(death["recent_damage"], 0)
        self.assertEqual([a["spell"] for a in death["active_buffs"]], ["77"])
        self.assertEqual([a["spell"] for a in death["active_debuffs"]], ["55"])

    def test_missing_icons_resolve_only_recorded_ids_of_readable_report(self):
        from botend.services.combat_replay_activity import spell_icons
        self.assertTrue(spell_icons([53])[53].endswith("/ability_backstab.jpg"))
        sid = "1900000055"
        report = self.ingest(self.owner, 2, fixture(2).replace(b',55,"', b',1900000055,"'))
        url = reverse("combat_spell_icons", args=[report.pk])
        with patch("botend.services.combat_replay_activity._tooltip_icon", return_value="spell_fire_fireball") as lookup:
            data = self.client.get(url, {"id":[sid,sid,"99999"]}).json()
            self.assertTrue(data["icons"][sid].endswith("/spell_fire_fireball.jpg"))
            self.assertEqual(set(data["icons"]), {sid})
            self.assertEqual(self.client.get(url, {"id":sid}).json(), data)
            self.assertEqual(spell_icons([sid])[int(sid)], data["icons"][sid])
            lookup.assert_called_once_with("wow", int(sid))
            self.assertEqual(self.client.get(url, {"id":list(range(1,10))}).status_code, 400)
            self.client.force_login(self.member)
            self.assertEqual(self.client.get(url, {"id":"55"}).status_code, 404)

    def test_selected_logs_drive_battles_replay_and_character_comparison(self):
        from bs4 import BeautifulSoup
        from urllib.parse import urlsplit
        from django.http import QueryDict

        second = self.ingest(self.owner, 2)
        private = self.ingest(self.member, 3)
        logs = [str(second.pk), str(self.report.pk)]
        workspace = reverse("combat_workspace")
        library = reverse("combat_logs")
        library_shell = BeautifulSoup(self.client.get(library).content, "html.parser").select_one(".combat-shell")
        self.assertFalse(library_shell.select('.crumb, a[href="/"]'))
        home = self.client.get(library, {"log": logs, "analyze": "battle"}, follow=True)
        self.assertEqual(home.request["PATH_INFO"], reverse("combat_battles"))
        self.assertEqual(len(home.context["groups"][0]["pulls"]), 2)
        self.assertFalse(CombatLogCollection.objects.exists())
        overview = self.client.get(home.context["groups"][0]["combined_url"])
        self.assertEqual(len(overview.context["comparisons"]), 2)
        self.assertContains(overview, 'class="attempt-table" open')
        for pull in overview.context["comparisons"]:
            detail = self.client.get(pull["url"])
            self.assertEqual((detail.context["report"].pk, detail.context["selected"]["id"]),
                             (pull["report"].pk, pull["id"]))
            self.assertURLEqual(detail.context["directory_url"], home.context["groups"][0]["focus_url"])
            self.assertEqual(QueryDict(urlsplit(detail.context["directory_url"]).query).getlist("log"), logs)
        group_compare = self.client.get(overview.context["players_url"])
        self.assertEqual(group_compare.context["target_group"], overview.context["cohort"])
        detail = self.client.get(overview.context["comparisons"][0]["url"])
        self.assertEqual(len(detail.context["scope_logs"]), 2)
        report, fight = detail.context["report"], detail.context["selected"]["id"]
        replay = self.client.get(reverse("combat_replay", args=[report.pk, fight]),
                                 {"back": detail.context["replay_back"]})
        shell = BeautifulSoup(replay.content, "html.parser").select_one(".combat-shell")
        self.assertFalse(shell.select('main .crumb, a[href="/"]'))
        header = shell.select_one("#combat-navigation .replay-head")
        self.assertEqual(header.select_one("h1").get_text(strip=True), replay.context["fight"]["name"])
        self.assertEqual([a["href"] for a in header.select(".replay-back")], [replay.context["analysis_url"]])
        self.assertEqual([a["href"] for a in header.select(".replay-menu a")],
                         [detail.context["directory_url"], replay.context["change_url"], library])
        self.assertEqual(len(header.select(".replay-menu li")), len(logs))
        self.assertEqual(header.select_one('a[aria-label="角色对照"]')["href"], replay.context["players_url"])
        self.assertEqual(self.client.get(replay.context["analysis_url"]).context["selected"]["id"], fight)
        compare = self.client.get(replay.context["players_url"])
        self.assertEqual(compare.context["pairing"], "same")
        self.assertEqual(compare.context["run"], f"{report.pk}.{fight}")
        state = QueryDict(urlsplit(compare.context["battle_url"]).query)
        self.assertEqual(state.getlist("log"), logs)
        self.assertEqual(state["sample"], str(report.pk))
        selected = self.client.get(compare.context["change_url"])
        self.assertEqual({r["value"] for r in selected.context["rows"] if r["checked"]}, set(logs))
        q = {"log": logs, "mode": "players", "left": "Player-1", "right": "Player-1"}
        duel = self.client.get(workspace, q).context
        self.assertEqual([str(w["sample"]["report"].pk) for w in duel["winners"]], logs)
        events = self.client.get(duel["skills"][0]["sides"][0]["url"]).context
        self.assertEqual((events["panel"], len(events["scope_logs"])), ("events", 2))
        returned = self.client.get(events["players_url"]).context
        self.assertEqual([str(w["sample"]["report"].pk) for w in returned["winners"]], logs)
        self.assertEqual(self.client.get(workspace, dict(q, options="left", left_file=private.pk)).status_code, 404)
        self.assertEqual(self.client.get(workspace, {"log": logs + [private.pk]}).status_code, 404)
        automatic = self.client.get(library, {"analyze":"players"}, follow=True)
        self.assertEqual(automatic.request["PATH_INFO"], library)
        self.assertContains(automatic, "请先勾选")

    def test_altar_mechanics_rules_evidence_replay_and_comparison(self):
        from bs4 import BeautifulSoup
        from urllib.parse import parse_qs, urlsplit
        from botend.services import combat_boss_mechanics as mechanics
        from botend.services import combat_log_replay

        report = self.ingest(self.owner, 2, altar_mechanics_fixture())
        sample = analysis.catalog([report])[0][0]
        with patch.object(mechanics, "_positions", wraps=mechanics._positions) as positions:
            result = mechanics.evaluate_fight(report, sample)
        self.assertEqual([ms-sample["start_ms"] for _, ms in positions.call_args.args[-1]], [10000, 11300])
        self.assertEqual(result["encounter_id"], 3429)
        rules = {item["id"]: item for item in result["items"] if item["source"] == "custom"}
        self.assertEqual(len(rules), 13)
        fear = rules["fearsome_wail_interrupt"]
        self.assertEqual((fear["status"], fear["trigger_count"], fear["fail_count"]), ("fail", 2, 1))
        self.assertEqual([o["status"] for o in fear["occurrences"]], ["pass", "fail"])
        self.assertEqual(fear["players"][0]["guid"], "Player-2")
        soak = rules["soak_chop"]
        self.assertEqual((soak["status"], soak["trigger_count"]), ("fail", 1))
        self.assertIn("2 人参与", soak["occurrences"][0]["detail"])
        self.assertIn("处决", soak["occurrences"][0]["detail"])
        cleave = rules["cleave_frontal"]
        self.assertEqual((cleave["status"], cleave["deaths"], len(cleave["players"])), ("fail", 1, 1))
        self.assertEqual(cleave["players"][0]["guid"], "Player-1")
        self.assertEqual(rules["venom_fang_dispel"]["status"], "pass")
        self.assertIn("均耗 1.6", rules["venom_fang_dispel"]["headline"])
        self.assertEqual(rules["venom_burst_stack"]["status"], "warn")
        self.assertEqual(rules["venom_pool_avoid"]["status"], "warn")
        shadow = rules["shadow_bomb_splash"]
        self.assertEqual(shadow["status"], "fail")
        bomb = shadow["occurrences"][0]
        self.assertIn("墓缚", bomb["detail"])
        self.assertIn("坦克（5 码）", bomb["detail"])
        self.assertNotIn("甲（", bomb["detail"])
        self.assertEqual(bomb["t_ms"], 10000)
        splash = shadow["occurrences"][1]
        self.assertEqual((splash["t_ms"], splash["status"]), (11300, "warn"))
        self.assertIn("坦克（5 码）", splash["detail"])

        _, manifest = combat_log_replay.read(report, sample["id"])
        replay = manifest["mechanics"]
        self.assertEqual(replay["mode_label"], "专属精调规则 + 冒险手册")
        rule = next(item for item in replay["rules"] if item["id"] == "shadow_bomb_splash")
        self.assertEqual((rule["status_label"], rule["fail_count"], rule["warn_count"], rule["trigger_count"]),
                         ("失误", 1, 1, 2))
        event = next(e for e in replay["events"] if e["rule_id"] == "shadow_bomb_splash")
        self.assertEqual((event["shape"], event["radius_yards"], event["t"], event["end_t"]),
                         ("circle", 15, 10000, 15000))
        self.assertEqual(event["line"], bomb["line"])
        self.assertTrue(event["target_id"])
        self.assertEqual(event["status_label"], "失误")
        self.assertEqual(event["phase"], "P2 / P3")
        self.assertIn(event["target_id"], event["targets"])
        self.assertEqual(len(event["targets"]), 2)
        self.assertEqual(event["evidence_url"], bomb["evidence_url"])

        url = reverse("combat_analysis", args=[report.pk])
        data = self.client.get(url, {"fight": sample["id"]})
        soup = BeautifulSoup(data.content, "html.parser")
        navigation = soup.select_one('.analysis-tabs a[href*="panel=mechanics"]')
        self.assertIsNone(soup.select_one('.metric-links a[href*="panel=mechanics"]'))
        page = self.client.get(url + navigation["href"])
        self.assertContains(page, "机制检查")
        soup = BeautifulSoup(page.content, "html.parser")
        failure = soup.select_one("#mechanic-shadow_bomb_splash")
        self.assertEqual(failure["data-status"], "fail")
        self.assertEqual(failure.select_one(".mechanic-status").get_text(), "失误")
        self.assertTrue(failure.select_one(".mechanic-evidence").has_attr("open"))
        self.assertIsNone(soup.select_one(".mechanics-view .metrics"))
        statuses = soup.select_one('[aria-label="机制状态筛选"]')
        self.assertIn(f'失误 ({result["statuses"]["fail"]})', statuses.get_text())
        lethal = soup.select_one('.mechanic-totals a[href*="mechanic_status=deaths"]')
        self.assertIn("is-danger", lethal["class"])
        lethal_page = BeautifulSoup(self.client.get(url + lethal["href"]).content, "html.parser")
        self.assertIsNotNone(lethal_page.select_one("#mechanic-cleave_frontal"))
        self.assertIsNone(lethal_page.select_one("#mechanic-shadow_bomb_splash"))
        jump = soup.select_one('#mechanic-shadow_bomb_splash a[href*="mech="]')
        self.assertEqual(parse_qs(urlsplit(jump["href"]).query)["t"], ["10000"])
        self.assertEqual(parse_qs(urlsplit(jump["href"]).query)["mech"], ["shadow_bomb_splash"])
        self.assertEqual(self.client.get(bomb["evidence_url"]).status_code, 200)
        filtered = self.client.get(url, {"fight": sample["id"], "panel": "mechanics", "mechanic_status": "warn"})
        self.assertContains(filtered, "毒液爆裂叠层")
        self.assertNotContains(filtered, "幽暗炸弹溅射")

        compare = self.client.get(reverse("combat_workspace"), {"log": report.pk, "panel": "boss", "cohort": sample["cohort"]})
        self.assertContains(compare, "首领机制检查对比")
        table = BeautifulSoup(compare.content, "html.parser").select_one("#boss-mechanics table")
        self.assertEqual(len(table.select("thead th")), 10)
        self.assertEqual(len(table.select("tbody tr")), 2)
        self.assertTrue(all("panel=mechanics" in a["href"] for a in table.select("tbody th a")))

    def test_venom_raid_mechanics_rules_cover_all_eight_encounters(self):
        from botend.services import combat_boss_mechanics as mechanics

        expected = {"3470": 8, "3445": 8, "3497": 8, "3455": 8, "3420": 8, "3421": 9, "3429": 13, "3492": 10}
        rules = mechanics._rules()
        self.assertEqual({key: len(rules.get(key, ())) for key in expected}, expected)
        self.assertEqual(sum(len(rules[key]) for key in expected), 72)
        for encounter_id in expected:
            encounter_rules = rules[encounter_id]
            self.assertEqual(len({rule["id"] for rule in encounter_rules}), len(encounter_rules))
            for rule in encounter_rules:
                with self.subTest(encounter_id=encounter_id, rule=rule["id"]):
                    for key in ("id", "title", "phase", "summary_hint"):
                        self.assertTrue(rule[key].strip(), key)
                    self.assertIn(rule["check_type"], mechanics._CHECKS)
                    self.assertIn(rule["severity"], ("critical", "important", "info"))
                    self.assertTrue(rule["spells"])
                    for spell in (*rule["spells"], *rule.get("punish_spells", ())):
                        self.assertIsInstance(spell, str)
                        self.assertGreater(int(spell), 0)
                    for spell_name in (*rule["spell_names"], *rule.get("punish_names", ())):
                        self.assertTrue(spell_name.strip())

                    replay = rule["replay"]
                    shape = replay["shape"]
                    self.assertIn(shape, ("circle", "cone", "line", "ring", "pulse"))
                    self.assertRegex(replay["color"], r"^#[0-9a-fA-F]{6}$")
                    self.assertGreater(replay["duration_ms"], 0)
                    if shape in ("circle", "pulse"):
                        self.assertGreater(replay["radius_yards"], 0)
                    if shape == "cone":
                        self.assertGreater(replay["cone_range_yards"], 0)
                        self.assertGreater(replay["cone_angle_deg"], 0)
                        self.assertLessEqual(replay["cone_angle_deg"], 360)

    def test_venom_raid_mechanics_evaluate_and_replay_multiple_encounters(self):
        from botend.services import combat_boss_mechanics as mechanics
        from botend.services import combat_log_replay

        report = self.ingest(self.owner, 2, venom_raid_mechanics_fixture())
        samples = {int(sample["game_id"]): sample for sample in analysis.catalog([report])[0]}
        checks = {
            3470: [
                ("soulcoiled_mc", "fail", "ring", 1000, "最高 1 层"),
                ("essence_rend_dispel", "pass", "ring", 2000, "2.5 秒后驱散"),
            ],
            3420: [
                ("ravage_frontal", "pass", "cone", 1000, "本轮无非坦受击"),
                ("mutilate_soak", "fail", "cone", 2000, "5 人参与"),
                ("mutilate_soak", "pass", "cone", 5000, "6 人参与"),
            ],
            3421: [
                ("eternal_venom_stacks", "fail", "ring", 2000, "最高 8 层"),
                ("visceral_burst_interrupt", "pass", "pulse", 3000, "成功打断"),
                ("corrosive_spittle_avoid", "fail", "line", 4600, "连续受击 1 次"),
            ],
            3492: [
                ("toxic_shell_splash", "warn", "circle", 4000, "3 码内"),
                ("serpents_bite_calcify", "fail", "circle", 6000, "钙化尸骸"),
            ],
        }
        self.assertEqual(samples.keys(), checks.keys())
        for encounter_id, expected in checks.items():
            with self.subTest(encounter_id=encounter_id):
                sample = samples[encounter_id]
                evaluated = mechanics.evaluate_fight(report, sample)
                self.assertTrue(evaluated["has_custom_rules"])
                self.assertEqual(evaluated["mode_label"], "专属精调规则 + 冒险手册")
                custom = {item["id"]: item for item in evaluated["items"] if item["source"] == "custom"}
                _, manifest = combat_log_replay.read(report, sample["id"])
                replay = manifest["mechanics"]
                self.assertTrue(replay["has_custom_rules"])
                self.assertEqual(replay["encounter_id"], encounter_id)
                self.assertEqual(replay["mode_label"], evaluated["mode_label"])
                events = {(event["rule_id"], event["t"]): event for event in replay["events"]}

                for rule_id, status, shape, time, detail in expected:
                    with self.subTest(rule=rule_id, time=time):
                        item = custom[rule_id]
                        occurrence = next(row for row in item["occurrences"] if row["t_ms"] == time)
                        self.assertEqual(occurrence["status"], status)
                        self.assertIn(detail, occurrence["detail"])
                        event = events[rule_id, time]
                        self.assertEqual((event["status"], event["shape"], event["line"]),
                                         (status, shape, occurrence["line"]))
                        self.assertTrue(event["source_id"])
                        if shape == "pulse":
                            self.assertEqual(len(event["targets"]), 1)
                        else:
                            self.assertTrue(event["target_id"])

                if encounter_id == 3420:
                    cleave = events["ravage_frontal", 1000]
                    self.assertEqual(custom["ravage_frontal"]["players"], [])
                    self.assertEqual((cleave["cone_range_yards"], cleave["cone_angle_deg"]), (20, 60))
                    self.assertEqual(len(events["mutilate_soak", 5000]["targets"]), 6)
                if encounter_id == 3492:
                    splash = events["toxic_shell_splash", 4000]
                    self.assertEqual(splash["radius_yards"], 3)
                    self.assertEqual(len(splash["targets"]), 2)

    def test_boss_mechanics_uses_journal_difficulty_and_log_fallback(self):
        from botend.services import combat_boss_mechanics as mechanics
        from botend.services import combat_log_replay

        fight = self.samples[1]
        raw = mechanics.evaluate_fight(self.report, fight)
        self.assertEqual(raw["mode_label"], "日志自动识别")
        fallback = next(item for item in raw["items"] if item["title"] == "读条" and item["source"] == "log")
        self.assertIn("敌方施法或读条", fallback["observed"])
        self.assertNotIn("advice", fallback)
        _, manifest = combat_log_replay.read(self.report, fight["id"])
        logged = manifest["mechanics"]
        self.assertEqual(logged["mode_label"], "日志自动识别")
        cast = next(event for event in logged["events"] if event["rule_id"] == "log-22")
        self.assertEqual((cast["shape"], cast["status"], cast["radius_yards"]), ("pulse", "pass", 8))
        self.assertTrue(cast["targets"])
        debuff = next(event for event in logged["events"] if event["rule_id"] == "log-55")
        self.assertEqual((debuff["shape"], debuff["end_t"]-debuff["t"]), ("ring", 4000))

        release = JournalRelease.objects.create(build="12.1.0", status="complete")
        JournalState.objects.create(active_release=release)
        instance = JournalInstance.objects.create(release=release, journal_id=21, name="测试地城", kind="dungeon")
        JournalEncounter.objects.create(instance=instance, journal_id=998, name="团本首领", payload={
            "dungeon_encounter_id": 42, "sections": [
                dict(id=1, parent=0, title="第一阶段", spell_id=0, difficulty_ids=[8]),
                dict(id=2, parent=1, title="读条", spell_id=22, difficulty_ids=[8], tags=["可打断"],
                     roles=["dps"], descriptions={"8": "打断关键技能"}),
                dict(id=3, parent=1, title="关键读条", spell_id=999, difficulty_ids=[8], tags=["致命"]),
                dict(id=4, parent=0, title="其他难度", spell_id=888, difficulty_ids=[16], tags=["致命"]),
            ],
        })
        key = self.samples[0]
        with analysis.database(self.report) as db:
            wave = next(wave for wave in analysis.pull_catalog(db, key) if wave["id"] < 0)
        result = mechanics.evaluate_fight(self.report, key, wave=wave)
        self.assertFalse(result["has_custom_rules"])
        self.assertEqual(result["mode_label"], "冒险手册自动识别")
        checks = {item["id"]: item for item in result["items"]}
        self.assertEqual(set(checks), {"journal-22", "journal-999"})
        self.assertEqual(checks["journal-22"]["phase"], "第一阶段")
        self.assertEqual(checks["journal-22"]["fail_count"], 1)
        self.assertEqual(checks["journal-22"]["roles"], ["dps"])
        self.assertEqual(checks["journal-22"]["effect"], "打断关键技能")
        self.assertIn("打断顺序", checks["journal-22"]["advice"])
        self.assertEqual(checks["journal-999"]["status"], "unseen")
        event = checks["journal-22"]["occurrences"][0]
        self.assertEqual(event["t_ms"], 4000)
        self.assertIn("wave=-2", event["replay_url"])
        _, manifest = combat_log_replay.read(self.report, key["id"])
        key_mechanics = manifest["mechanics"]
        self.assertEqual(key_mechanics["mode_label"], "冒险手册自动识别")
        recorded = next(event for event in key_mechanics["events"] if event["rule_id"] == "journal-22")
        self.assertEqual((recorded["t"], recorded["shape"], recorded["radius_yards"]), (4000, "pulse", 10))
        self.assertTrue(any(item["status"] == "unseen" for item in key_mechanics["rules"]))
        url = reverse("combat_analysis", args=[self.report.pk])
        self.assertContains(self.client.get(url, {"fight": 1, "panel": "mechanics", "wave": -2}), "打断关键技能")
        self.assertContains(self.client.get(url, {"fight": 1, "panel": "mechanics", "wave": "all"}), "请选择单场首领战")
        self.assertContains(self.client.get(url, {"panel": "mechanics", "part": 1}), "请选择单场首领战")

    def test_key_replay_mechanics_offsets_and_aggregates_repeated_bosses(self):
        from botend.services import combat_log_replay

        rows = fixture().decode().splitlines(keepends=True)
        boss_rows = [r for r in rows if 4 <= int(r[15:17]) <= 15]
        repeated = [r[:15]+f"{int(r[15:17])+13:02}"+r[17:] for r in boss_rows]
        report = self.ingest(self.owner, 1, "".join(rows[:-1]+repeated+rows[-1:]).encode())
        _, manifest = combat_log_replay.read(report, 1)
        replay = manifest["mechanics"]
        rule = next(item for item in replay["rules"] if item["id"] == "log-22")
        self.assertEqual(rule["trigger_count"], 4)
        self.assertEqual(sum(item["id"] == rule["id"] for item in replay["rules"]), 1)
        self.assertEqual([e["t"] for e in replay["events"] if e["rule_id"] == rule["id"]],
                         [4000, 11000, 17000, 24000])

    def test_replay_mechanics_reads_legacy_positions_without_sample_time(self):
        import sqlite3
        from contextlib import closing
        from botend.services import combat_log_replay

        report = self.ingest(self.owner, 2, altar_mechanics_fixture())
        with closing(sqlite3.connect(archive.index_path(report))) as db:
            db.execute("DROP INDEX sample_time")
            db.commit()
        report.summary["position_revision"] = 1
        _, manifest = combat_log_replay.read(report, 1)
        bomb = next(e for e in manifest["mechanics"]["events"] if e["rule_id"] == "shadow_bomb_splash")
        self.assertEqual((bomb["t"], bomb["shape"], bomb["status"]), (10000, "circle", "fail"))
        self.assertEqual(len(bomb["targets"]), 2)

    def test_mechanics_positions_seek_once_for_each_player(self):
        import sqlite3
        from contextlib import closing

        from botend.services import combat_boss_mechanics as mechanics
        from botend.services.combat_log_facts import INDEXES, SCHEMA

        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            db.executescript(SCHEMA + INDEXES)
            db.executemany(
                "INSERT INTO sample(line,actor,ms,map,x,y,hp) VALUES (?,1,?,2201,105,55,700)",
                ((line, line) for line in range(1, 20001))
            )
            db.executemany("INSERT INTO sample(line,actor,ms,map,x,y,hp) VALUES (?,?,?,?,?,?,?)", [
                (20001, 2, 22900, 2201, 105, 55, 700),
                (20002, 3, 22910, 2201, 110, 55, 700),
                (20003, 3, 22920, None, None, None, 700),
            ])
            players = {1, 2, 3}
            steps, plans = [], []

            class InstrumentedConnection:
                def execute(self, sql, params):
                    plans.append([row[3] for row in db.execute("EXPLAIN QUERY PLAN "+sql, params)])
                    return db.execute(sql, params)

            db.set_progress_handler(lambda: steps.append(None) or 0, 1)
            with patch.object(mechanics.combat_replay_activity, "player_ids", return_value=players):
                positions = mechanics._positions(
                    InstrumentedConnection(), self.report, self.samples[1], (2, 1, 20004, 0, 24000),
                    [(20004, 24000)]
                )
            db.set_progress_handler(None, 0)
            self.assertEqual([row["actor"] for row in positions[20004]], [2])
            self.assertEqual(len(plans), len(players))
            self.assertTrue(all(len(plan) == 1 and "sample_actor_line" in plan[0] and "SEARCH" in plan[0]
                                for plan in plans), plans)
            self.assertLess(len(steps), 300)

    def test_mechanics_prioritizes_active_phases(self):
        from botend.services import combat_boss_mechanics as mechanics

        p2_spells = (b"1286399,", b"9996399,", b"1310881,", b"1310882,", b"1286837,")
        raw = b"".join(row for row in altar_mechanics_fixture().splitlines(keepends=True)
                       if not any(spell in row for spell in p2_spells))
        report = self.ingest(self.owner, 2, raw)
        sample = analysis.catalog([report])[0][0]
        items = mechanics.evaluate_fight(report, sample)["items"]
        phases = list(dict.fromkeys(item["phase"] for item in items))
        self.assertLess(phases.index("P1 / P3"), phases.index("P2 / P3"))
        self.assertLess(phases.index("P1"), phases.index("P2 / P3"))
        self.assertEqual((items[0]["phase"], items[0]["status"]), ("P1 / P3", "fail"))
        p1 = [item["status"] for item in items if item["phase"] == "P1 / P3"]
        self.assertEqual(p1[:4], ["fail", "fail", "warn", "warn"])
        self.assertTrue(all(item["status"] == "unseen" for item in items if item["phase"] == "P2 / P3"))

    def test_mechanics_damage_fallback_deduplicates_same_target(self):
        from botend.services import combat_boss_mechanics as mechanics

        rows = [row for row in altar_mechanics_fixture().splitlines(keepends=True)
                if not (b"SPELL_AURA_REMOVED" in row and b"1310881," in row)]
        duplicates = [row.replace(b".300+8", b".500+8") for row in rows if b"1310882," in row]
        raw = b"".join(sorted(rows+duplicates, key=lambda row: row[9:21]))
        report = self.ingest(self.owner, 2, raw)
        sample = analysis.catalog([report])[0][0]
        with patch.object(mechanics, "_positions", wraps=mechanics._positions) as positions:
            result = mechanics.evaluate_fight(report, sample)
        moments = positions.call_args.args[-1]
        self.assertEqual([ms-sample["start_ms"] for _, ms in moments], [11300])
        shadow = next(rule for rule in result["items"] if rule["id"] == "shadow_bomb_splash")
        blast = next(event for event in shadow["occurrences"] if event["t_ms"] == 11300)
        self.assertEqual(blast["status"], "warn")
        self.assertIn("坦克（5 码）", blast["detail"])

    def test_replay_mechanics_limits_passive_rules_and_preserves_custom_events(self):
        from collections import Counter
        from botend.services import combat_log_replay

        release = JournalRelease.objects.create(build="12.1.0", status="complete")
        JournalState.objects.create(active_release=release)
        instance = JournalInstance.objects.create(release=release, journal_id=21, name="测试团本", kind="raid")
        spells = [(1282403, "凝结的毒液"), *((770000+n, f"周期伤害 {n}") for n in range(15))]
        JournalEncounter.objects.create(instance=instance, journal_id=999, name="盘卷祭坛", payload={
            "dungeon_encounter_id": 3429,
            "sections": [dict(id=index, parent=0, title=name, spell_id=spell, difficulty_ids=[16])
                         for index, (spell, name) in enumerate(spells, 1)],
        })
        source = 'Creature-0-1-1-1-257911-A,"祖尔加",0,0'
        player = 'Player-4,"持续伤害目标",0,0'
        coords = "Player-4,0,700,1000,0,0,0,0,0,0,3,60,100,0,150.0,65.0,2201,1.25,80"
        extra = ['9/2/2026 18:00:08.500+8  UNIT_DIED,0,nil,0,0,' + player]
        for spell, name in spells:
            count, start, step = (650, 2000, 8) if spell == 1282403 else (45, 6000, 35)
            for i in range(count):
                sec, ms = divmod(start+i*step, 1000)
                extra.append(f'9/2/2026 18:00:{sec:02}.{ms:03}+8  SPELL_DAMAGE,{source},{player},{spell},"{name}",4,'
                             f'{coords},100,120,20,4,0,0,0,nil,nil,nil,ST')
        lines = altar_mechanics_fixture().decode().splitlines() + extra
        report = self.ingest(self.owner, 2, ("\r\n".join(sorted(lines, key=lambda row: row[9:21]))+"\r\n").encode())
        _, manifest = combat_log_replay.read(report, 1)
        mechanics = manifest["mechanics"]
        passive_id = "journal-1282403"
        passive = next(rule for rule in mechanics["rules"] if rule["id"] == passive_id)
        self.assertEqual(passive["trigger_count"], 650)
        events = mechanics["events"]
        self.assertEqual(len(events), 600)
        counts = Counter(event["rule_id"] for event in events if event["rule_id"].startswith("journal-"))
        self.assertEqual(counts[passive_id], 40)
        self.assertLessEqual(max(counts.values()), 40)
        self.assertTrue(all(event["status"] == "warn" for event in events if event["rule_id"] == passive_id))
        self.assertTrue(any(event["rule_id"] == "venom_fang_dispel" and event["status"] == "pass" for event in events))

    def test_mechanics_tank_cleave_and_enemy_death_are_normal(self):
        from botend.services import combat_boss_mechanics as mechanics
        from botend.services import combat_log_replay

        boss = 'Creature-0-1-1-1-257911-A,"祖尔加",0,0'
        caster = 'Creature-0-1-1-1-261218-A,"怨毒盘魂者",0,0'
        unresolved = caster.replace("261218-A", "261218-B")
        extra = [
            (5750, f'SPELL_CAST_SUCCESS,{boss},0,nil,0,0,1307292,"凋零撕裂",4'),
            (8000, f'SPELL_CAST_START,{caster},0,nil,0,0,1308011,"恐惧哀嚎",4'),
            (10480, f"UNIT_DIED,0,nil,0,0,{caster}"),
            (11200, f'SPELL_CAST_START,{unresolved},0,nil,0,0,1286399,"恐惧哀嚎",4'),
        ]
        lines = altar_mechanics_fixture(extra).splitlines(keepends=True)
        raw = b"".join(
            row.replace(b"SPELL_CAST_SUCCESS", b"SPELL_CAST_START") if b"18:00:25.750" in row else row
            for row in lines if not (b",1299684," in row and (b"Player-1," in row or b"18:00:26.000" in row))
        )
        report = self.ingest(self.owner, 2, raw)
        first, second = analysis.catalog([report])[0]
        rules = {item["id"]: item for item in mechanics.evaluate_fight(report, first)["items"]}
        cleave = rules["cleave_frontal"]
        self.assertEqual((cleave["status"], cleave["trigger_count"], cleave["players"]), ("pass", 1, []))
        self.assertIn("0 名非坦受击（坦克承受 1 次）", cleave["headline"])
        cast_only = next(item for item in mechanics.evaluate_fight(report, second)["items"]
                         if item["id"] == "cleave_frontal")
        self.assertEqual(cast_only["status"], "pass")
        self.assertIn("观测到 1 次施法", cast_only["headline"])
        fear = rules["fearsome_wail_interrupt"]
        self.assertEqual((fear["fail_count"], fear["warn_count"], fear["trigger_count"]), (1, 1, 4))
        self.assertIn("1 / 4 打断 · 1 次读条中击杀 · 漏断 1 次", fear["headline"])
        killed = next(event for event in fear["occurrences"] if event["t_ms"] == 8000)
        self.assertEqual((killed["status"], killed["detail"]), ("pass", "读条中被击杀中断"))

        for sample, time in ((first, 6000), (second, 5750)):
            _, manifest = combat_log_replay.read(report, sample["id"])
            cone = next(event for event in manifest["mechanics"]["events"] if event["rule_id"] == "cleave_frontal")
            self.assertEqual((cone["t"], cone["status"], cone["shape"]), (time, "pass", "cone"))
            self.assertEqual((cone["cone_range_yards"], cone["cone_angle_deg"]), (18, 60))
            self.assertEqual(cone["targets"], [])
            self.assertTrue(cone["source_id"])

    def test_mechanics_separates_shadow_gravebound_and_resonance_evidence(self):
        from botend.services import combat_boss_mechanics as mechanics
        from botend.services import combat_log_replay

        boss = 'Creature-0-1-1-1-257911-A,"祖尔加",0,0'
        carrier, tank = 'Player-2,"乙",0,0', 'Player-3,"坦克",0,0'
        victim, executed = 'Player-4,"期间阵亡者",0,0', 'Player-5,"处决目标",0,0'

        def event(kind, target, spell, detail=""):
            return f"SPELL_{kind},{boss},{target},{spell},4{detail}"

        extra = [
            (2000, event("CAST_SUCCESS", "0,nil,0,0", '1285643,"恐惧行军"')),
            (2200, event("CAST_SUCCESS", "0,nil,0,0", '1312132,"恶毒共鸣"')),
            (4700, event("AURA_APPLIED", tank, '1286837,"墓缚"', ",DEBUFF")),
            (4900, event("AURA_REMOVED", tank, '1286837,"墓缚"', ",DEBUFF")),
            (4950, event("CAST_SUCCESS", executed, '1297906,"墓缚处决"')),
            (5000, event("AURA_APPLIED", victim, '1286837,"墓缚"', ",DEBUFF")),
            (5250, event("DAMAGE", victim, '1287722,"精魂抹除"', ",100,100,0,4,0,0,0")),
            (5400, f"UNIT_DIED,0,nil,0,0,{victim}"),
            (6500, event("DAMAGE", carrier, '1299396,"死亡之拥"', ",100,100,0,4,0,0,0")),
            (7300, event("AURA_APPLIED", executed, '1286837,"墓缚"', ",DEBUFF")),
            (7700, event("CAST_SUCCESS", executed, '1297906,"墓缚处决"')),
            (10150, event("AURA_APPLIED", carrier, '1286837,"墓缚"', ",DEBUFF")),
            (10200, event("DAMAGE", carrier, '1308330,"墓缚"', ",100,100,0,4,0,0,0")),
            (10210, event("DAMAGE", tank, '1308330,"墓缚"', ",100,100,0,4,0,0,0")),
            (10300, event("AURA_REMOVED", carrier, '1286837,"墓缚"', ",DEBUFF")),
            (12200, event("AURA_APPLIED", executed, '1285911,"令人不安的凝视"', ",DEBUFF")),
            (13500, event("AURA_REMOVED", executed, '1285911,"令人不安的凝视"', ",DEBUFF")),
            (13600, event("AURA_APPLIED", carrier, '1312132,"恶毒共鸣"', ",DEBUFF")),
        ]
        original_splash_times = (b"18:00:11.100", b"18:00:30.100")
        raw = b"".join(row for row in altar_mechanics_fixture(extra).splitlines(keepends=True)
                       if not (b",1286837," in row and any(time in row for time in original_splash_times)))
        report = self.ingest(self.owner, 2, raw)
        sample = analysis.catalog([report])[0][0]
        rules = {item["id"]: item for item in mechanics.evaluate_fight(report, sample)["items"]}

        shadow = rules["shadow_bomb_splash"]
        self.assertEqual((shadow["trigger_count"], shadow["fail_count"], shadow["warn_count"]), (2, 0, 2))
        self.assertTrue(all("坦克（5 码）" in event["detail"] for event in shadow["occurrences"]))
        gravebound = rules["gravebound_survival"]
        self.assertEqual((gravebound["trigger_count"], gravebound["fail_count"], gravebound["deaths"]), (4, 2, 1))
        by_player = {event["target_name"]:event for event in gravebound["occurrences"]}
        self.assertEqual(by_player["坦克"]["status"], "pass")
        self.assertEqual(by_player["乙"]["status"], "pass")
        self.assertIn("期间或随后阵亡", by_player["期间阵亡者"]["detail"])
        self.assertIn("墓缚处决", by_player["处决目标"]["detail"])
        gaze = rules["unsettling_gaze"]
        self.assertEqual((gaze["trigger_count"], gaze["fail_count"]), (1, 1))
        self.assertIn("恶毒共鸣", gaze["occurrences"][0]["detail"])
        self.assertEqual(rules["soul_obliteration_intermission"]["deaths"], 1)
        _, manifest = combat_log_replay.read(report, sample["id"])
        widow = next(event for event in manifest["mechanics"]["events"] if event["rule_id"] == "widows_kiss_avoid")
        self.assertEqual((widow["status"], widow["radius_yards"]), ("fail", 50))

    def test_mechanics_groups_twenty_venom_players_into_each_wave(self):
        from botend.services import combat_boss_mechanics as mechanics
        from botend.services import combat_log_replay

        boss = 'Creature-0-1-1-1-257911-A,"祖尔加",0,0'
        extra = []
        for number in range(1, 21):
            player = f'Player-{number+10},"叠层玩家 {number}",0,0'
            aura = f'{boss},{player},1299838,"毒液爆裂",4,DEBUFF'
            extra.extend([
                (1000, f"SPELL_AURA_APPLIED,{aura}"),
                (1500, f"SPELL_AURA_APPLIED_DOSE,{aura},6"),
                (6200, f"SPELL_AURA_APPLIED_DOSE,{aura},{8 if number == 20 else 7}"),
                (8000, f"SPELL_AURA_REMOVED,{aura}"),
            ])
        original_stacks = 'Player-2,"乙",0,0,1299838,'.encode()
        raw = b"".join(row for row in altar_mechanics_fixture(extra).splitlines(keepends=True)
                       if original_stacks not in row)
        report = self.ingest(self.owner, 2, raw)
        sample = analysis.catalog([report])[0][0]
        rule = next(item for item in mechanics.evaluate_fight(report, sample)["items"]
                    if item["id"] == "venom_burst_stack")
        self.assertEqual((rule["trigger_count"], rule["fail_count"], rule["warn_count"]), (2, 1, 1))
        self.assertEqual(rule["headline"], "共 2 波 · 1 波超限 · 峰值 8 层")
        self.assertEqual([event["detail"] for event in rule["occurrences"]],
                         ["全团 20 人 · 最高 6 层", "全团 20 人 · 最高 8 层"])
        _, manifest = combat_log_replay.read(report, sample["id"])
        events = [event for event in manifest["mechanics"]["events"] if event["rule_id"] == rule["id"]]
        self.assertEqual([(e["t"],e["status"],len(e["targets"])) for e in events],
                         [(1000, "warn", 8), (6200, "fail", 8)])

    def test_boss_review_ranks_relay_attempts_and_limits_wipe_review_to_first_three_deaths(self):
        from bs4 import BeautifulSoup

        register_phased_raid_bosses()
        report = self.ingest(self.owner, 2, phased_raid_fixture())
        directory = self.client.get(reverse("combat_battles"), {"log": report.pk})
        self.assertContains(directory, "首领开荒复盘")
        url = reverse("combat_workspace")
        params = {"log": report.pk, "panel": "boss", "cohort": analysis.catalog([report])[0][0]["cohort"]}
        page = self.client.get(url, params)
        self.assertContains(page, "首领血量走势")
        self.assertContains(page, "团灭归因与早死复盘")
        self.assertNotContains(page, "玩家行为对照")
        self.assertNotContains(page, "失误复盘锚点")
        soup = BeautifulSoup(page.content, "html.parser")
        self.assertNotIn(report.filename, soup.select_one("#attempts").get_text())

        ctx = page.context
        low, advanced, twins = ctx["choices"][:3]
        self.assertEqual((low["stage_index"], low["stage_hp"]), (1, 5))
        self.assertEqual((advanced["stage_index"], advanced["stage_hp"]), (2, 60))
        self.assertEqual([c["phase"] for c in twins["curves"]], ["P1", "P1"])
        self.assertEqual(ctx["base"]["key"], advanced["key"])
        self.assertEqual(len(ctx["shown"]), 6)
        self.assertEqual([(c["phase"], c["name"]) for c in advanced["curves"]],
                         [("P1", "首领甲"), ("P2", "首领乙")])
        self.assertEqual(advanced["phase_milestones"], [
            {"phase": "P1", "name": "首领甲", "start_sec": 1, "end_sec": 12, "min_hp": 0},
            {"phase": "P2", "name": "首领乙", "start_sec": 16, "end_sec": 20, "min_hp": 60},
        ])
        groups = soup.select(".boss-group")
        self.assertEqual([g.has_attr("open") for g in groups], [True, False])
        filtered = self.client.get(url, dict(params, phase="P1"))
        filtered_groups = BeautifulSoup(filtered.content, "html.parser").select(".boss-group")
        self.assertEqual([g.has_attr("hidden") for g in filtered_groups], [True, False])
        self.assertTrue(filtered_groups[1].has_attr("open"))

        self.assertEqual([(d["name"], d["phase"]) for d in advanced["early_deaths"]],
                         [("玩家1", "P1"), ("玩家2", "P2"), ("玩家3", "P2")])
        self.assertEqual(ctx["fatal_skills"], [
            {"name": "震击", "count": 2, "share": 200/3, "phase": "P2", "time": "0:18"},
            {"name": "烈焰", "count": 1, "share": 100/3, "phase": "P1", "time": "0:11"},
        ])
        death = advanced["early_deaths"][1]
        for kind in ("review", "replay"):
            self.assertIn(death[kind], [a["href"] for a in soup.select("#wipe-review a")])
            self.assertEqual(self.client.get(death[kind]).status_code, 200)
        self.assertTrue(death["replay"].endswith("?t=17000"))

        manual = self.client.get(url, dict(params, compare_attempt=[low["key"], advanced["key"]], base=low["key"]))
        self.assertEqual([s["key"] for s in manual.context["shown"]], [low["key"], advanced["key"]])
        self.assertEqual(len(manual.context["choices"]), 8)
        scoped = self.client.get(url, dict(params, attempt=low["key"]))
        self.assertEqual([s["key"] for s in scoped.context["shown"]], [low["key"]])
        invalid = self.client.get(url, dict(params, base="other"))
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("基准场次", invalid.json()["message"])

    def test_boss_review_splits_same_actor_reset_before_chart_sampling(self):
        report = self.ingest(self.owner, 2, phased_raid_fixture(reset=True))
        url = reverse("combat_workspace")
        page = self.client.get(url, {"log": report.pk, "panel": "boss",
                                     "cohort": analysis.catalog([report])[0][0]["cohort"]})
        self.assertEqual(page.status_code, 200)
        sample = page.context["base"]
        self.assertEqual((sample["stage_index"], sample["stage_boss"], sample["stage_hp"]), (2, "阶段首领", 60))
        p1, p2 = page.context["charts"]
        self.assertEqual((p1["phase"], p2["phase"]), ("P1", "P2"))
        self.assertEqual((p1["points"][-1], p2["points"][0]), ([12, 45], [12.1, 100]))

    def test_boss_review_groups_gradual_resets_and_ranks_them_ahead_of_p2(self):
        register_phased_raid_bosses()
        report = self.ingest(self.owner, 2, phased_raid_fixture(gradual_reset=True))
        page = self.client.get(reverse("combat_workspace"), {
            "log": report.pk, "panel": "boss", "cohort": analysis.catalog([report])[0][0]["cohort"],
        })
        self.assertEqual(page.status_code, 200)
        p2, p4 = page.context["choices"]
        self.assertEqual((p2["stage_index"], p2["stage_hp"]), (2, 0))
        self.assertEqual([(c["phase"], c["name"], c["minimum"]) for c in p4["curves"]], [
            ("P1", "首领甲", 0), ("P2", "首领乙", 0), ("P3", "首领甲", 51.2),
            ("P4", "首领甲", 45.6), ("P4", "首领乙", 71.6),
        ])
        self.assertEqual((p4["stage_index"], p4["stage_label"]), (4, "P4 · 首领甲 45.6% / 首领乙 71.6%"))
        self.assertEqual([s["key"] for s in page.context["shown"]], [p4["key"], p2["key"]])

    def test_altar_boss_review_splits_noisy_recovery_and_ranks_joint_health(self):
        register_phased_raid_bosses("盘卷祭坛", ("祖尔加", "妖术领主玛拉卡斯"))
        report = self.ingest(self.owner, 2, altar_raid_progress_fixture())
        page = self.client.get(reverse("combat_workspace"), {
            "log": report.pk, "panel": "boss", "cohort": analysis.catalog([report])[0][0]["cohort"],
        })
        self.assertEqual(page.status_code, 200)
        p2, p3, p4_high, p4_low, kill = page.context["choices"]
        for attempt in page.context["choices"]:
            self.assertEqual(attempt["phase_milestones"][:2], [
                {"phase": "P1", "name": "祖尔加", "start_sec": 0.1, "end_sec": 157, "min_hp": 0},
                {"phase": "P2", "name": "妖术领主玛拉卡斯", "start_sec": 165, "end_sec": 347, "min_hp": 0},
            ])
            self.assertEqual(attempt["curves"][0]["points"][-1], [157, 0])
        self.assertEqual((p2["stage_index"], p3["stage_index"], p4_high["stage_index"], p4_low["stage_index"]),
                         (2, 3, 4, 4))
        self.assertEqual(p3["stage_label"], "P3 · 复活祖尔加（回血至 24.0%）")
        self.assertEqual(p3["phase_milestones"][-1]["targets"], [("祖尔加", 24)])
        self.assertEqual(p3["curves"][-1]["points"][0], [351.9, 1.2])

        for attempt, peaks, residuals, average in ((p4_high, (49.3, 79.7), (42.6, 71.9), 57.2),
                                                    (p4_low, (40.6, 69.8), (32.1, 62.3), 47.2)):
            with self.subTest(number=attempt["number"]):
                regen, main, other = attempt["curves"][2:]
                self.assertEqual((regen["phase"], regen["kind"], regen["name"], regen["minimum"]),
                                 ("P3", "regen", "祖尔加", peaks[0]))
                self.assertIsNone(regen["zero_ms"])
                self.assertEqual(regen["points"][-1], [386, peaks[0]])
                self.assertEqual([(curve["phase"], curve["kind"], curve["name"], curve["points"][0],
                                   curve["minimum"]) for curve in (main, other)], [
                    ("P4", "combat", "祖尔加", [386, peaks[0]], residuals[0]),
                    ("P4", "combat", "妖术领主玛拉卡斯", [385.97, peaks[1]], residuals[1]),
                ])
                self.assertEqual(attempt["stage_hp"], average)
                self.assertEqual(attempt["stage_label"],
                                 f"P4 · 祖尔加 {residuals[0]:.1f}% / 妖术领主玛拉卡斯 {residuals[1]:.1f}%")
        # 即使玛拉卡斯峰值更低，盘卷祭坛的回血阶段也只追踪祖尔加。
        self.assertEqual(kill["phase_milestones"][2]["targets"], [("祖尔加", 65)])
        self.assertEqual([(group["key"], [a["number"] for a in group["attempts"]])
                          for group in page.context["groups"]],
                         [("kill", [5]), ("P4", [4, 3]), ("P3", [2]), ("P2", [1])])
        self.assertEqual(kill["stage_label"], "击杀")
        self.assertContains(page, "祖尔加（复活回血） · 351.9–386.0 秒 · 回血至 40.6%")
        self.assertContains(page, "祖尔加 + 妖术领主玛拉卡斯 · 386.0–449.4 秒 · 32.1% / 62.3%")

    def test_boss_health_curves_keep_similar_recovery_targets(self):
        from botend.services.combat_boss_comparison import phase_curves

        def actor(name, unit, points):
            return dict(name=name, unit=unit, start=points[0][0], end=points[-1][0], points=points)

        first = actor("首领甲", 1, [(100, 100), (10_000, 0), (20_000, 5), (28_000, 20),
                                     (31_000, 30), (34_000, 28.5)])
        for other_peak, expected in ((44, ["首领甲", "首领乙"]), (45, ["首领甲"])):
            with self.subTest(other_peak=other_peak):
                second = actor("首领乙", 2, [(12_000, 100), (18_000, 0), (20_000, 5), (28_000, 25),
                                              (31_000, other_peak), (34_000, other_peak)])
                curves = phase_curves([first, second], 0, 1000)
                self.assertEqual([c["name"] for c in curves if c["phase"] == "P3"], expected)
                self.assertEqual([(c["name"], c["minimum"]) for c in curves if c["phase"] == "P4"],
                                 [("首领甲", 28.5), ("首领乙", other_peak)])

    def test_boss_health_curves_distinguish_dormant_hp_from_low_health(self):
        from botend.services.combat_boss_comparison import phase_curves

        points = [(100, 100), (10_000, 0.001), (15_000, 0), (20_000, 0.001),
                  (24_000, 1.2), (34_000, 24)]
        actor = dict(name="首领甲", unit=1, start=100, end=34_000, points=points)
        combat, regen = phase_curves([actor], 0, 1000)
        self.assertEqual((combat["end_sec"], combat["zero_ms"], regen["start_sec"]), (10, 10_000, 24))

        for residual in (0.05, 0.1):
            with self.subTest(residual=residual):
                points = [(100, 100), (10_000, residual), (15_000, residual)]
                actor = dict(name="首领甲", unit=1, start=100, end=15_000, points=points)
                combat, = phase_curves([actor], 0, 1000)
                self.assertEqual((combat["end_sec"], combat["zero_ms"], combat["minimum"]), (15, None, residual))

    def test_dungeon_boss_is_a_wave_of_a_specific_run(self):
        other = self.ingest(self.owner, 2)
        private = self.ingest(self.member, 3)
        logs = [self.report.pk, other.pk]
        directory = self.client.get(reverse("combat_battles"), {"log": logs})
        group, = directory.context["groups"]
        self.assertEqual(len(group["pulls"]), 2)
        self.assertContains(directory, "大秘境首领明细")
        self.assertNotContains(directory, "首领开荒复盘")
        for pull in group["pulls"]:
            boss, = pull["bosses"]
            page = self.client.get(boss["wave_url"])
            self.assertEqual(page.context["selected"]["kind"], "钥匙")
            self.assertEqual(page.context["active_wave"]["id"], -boss["id"])
            self.assertEqual(page.context["report"].pk, boss["report"].pk)
        url = reverse("combat_workspace")
        menu = self.client.get(url, {"log": logs, "mode": "boss"})
        self.assertFalse(menu.context["overview"])
        cohort = analysis.catalog([other])[0][1]["cohort"]
        self.assertEqual(self.client.get(url, {"log": logs, "panel": "boss", "cohort": cohort}).status_code, 400)
        self.assertEqual(self.client.get(url, {"log": private.pk, "mode": "boss"}).status_code, 404)

    def test_failed_bosses_count_results_and_link_attributed_deaths(self):
        rows = raid_fixture(2).splitlines(keepends=True)
        end_only = next(row for row in rows if b"ENCOUNTER_END" in row).replace(b":15.", b":45.")
        raid = self.ingest(self.owner, 2, b"".join(rows) + end_only)
        directory = self.client.get(reverse("combat_battles"), {"log": [self.report.pk, raid.pk]})
        attempts = directory.context["failed_bosses"]
        self.assertEqual(len(attempts), 3)
        self.assertContains(directory, "首领失败记录 · 3 次")
        self.assertContains(directory, "减员与时长未知")
        nested, complete, marker = attempts
        self.assertIn("wave=", nested["deaths_url"])
        self.assertNotIn("deaths_url", marker)
        for fight in (nested, complete):
            review = self.client.get(fight["deaths_url"])
            self.assertEqual(review.context["total"], 1)
            event, = review.context["events"]
            self.assertEqual(event["kind"], "UNIT_DIED")
            self.assertEqual(self.client.get(event["review_url"]).status_code, 200)
        summary, excluded = analysis.overview(analysis.catalog([raid])[0])
        self.assertFalse(excluded)
        self.assertEqual((summary[0]["count"], summary[0]["failed"], summary[0]["deaths"]), (2, 2, 1))

    def test_unassigned_keystone_boss_and_rebuild_of_old_directory(self):
        raw = fixture(2).splitlines(keepends=True)
        # 模拟只有钥匙开场、重复版本头、同地图首领的历史归档。
        source = b"".join([raw[0], raw[1], raw[0].replace(b":00.000", b":21.000"),
                           raw[3].replace(b":04.000", b":24.000"), raw[14].replace(b":15.000", b":45.000")])
        report = self.ingest(self.owner, 2, source)
        report.summary["boundary_revision"] = 2
        key, boss = report.summary["activity_index"]
        boss["parent"] = None
        report.save(update_fields=["summary"])
        url = reverse("combat_battles")
        old = self.client.get(url, {"log": report.pk})
        group, fragments = old.context["groups"]
        self.assertEqual(group["name"], key["name"])
        self.assertEqual(fragments["key"], "fragments")
        focused = self.client.get(fragments["focus_url"])
        self.assertEqual(focused.context["active"]["key"], "fragments")
        self.assertEqual(focused.context["active"]["pulls"][0]["name"], boss["name"])
        self.assertContains(old, "未归入场次的地下城记录")
        self.assertContains(old, "从已有归档重新识别场次")
        self.assertNotContains(old, "团本首领 · 难度")
        self.assertNotContains(old, "首领开荒复盘")
        with patch.object(archive, "launch", side_effect=archive.collect), self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("combat_rebuild", args=[report.pk]))
        fresh = self.client.get(url, {"log": report.pk})
        self.assertNotContains(fresh, "未归入场次的地下城记录")
        self.assertNotContains(fresh, "从已有归档重新识别场次")
        self.assertContains(fresh, "大秘境首领明细")

    def test_dungeon_comparison_keeps_log_map_and_key_level(self):
        higher = fixture(2).replace(b"55,2,10,[9,10]", b"55,7,21,[11]").replace(b"END,55,1,10,", b"END,55,1,21,")
        second = self.ingest(self.owner, 2, higher)
        second.source_filename = "第二晚原始日志.txt"
        second.save(update_fields=["source_filename"])
        different = self.ingest(self.owner, 3, fixture(3).replace(b",55,", b",66,").replace(b",5,55", b",5,66"))
        directory = self.client.get(reverse("combat_battles"), {"log":[self.report.pk, second.pk, different.pk]})
        primary, other = directory.context["groups"]
        self.assertEqual([p["level_label"] for p in primary["pulls"]], ["+10", "+21"])
        panel, = primary["sidebar_comparisons"]
        other_panel, = other["sidebar_comparisons"]
        self.assertNotIn("compare_url", other_panel)
        focused = self.client.get(panel["focus_url"])
        self.assertEqual(focused.context["active"]["key"], panel["key"])
        self.assertEqual([p["level_label"] for p in panel["pulls"]], ["+10", "+21"])
        page = self.client.get(panel["compare_url"])
        self.assertContains(page, "地城 +21")
        self.assertContains(page, "第二晚原始日志.txt")
        self.assertNotContains(page, "难度 8")
        self.assertEqual({s["report"].pk for s in page.context["shown"]}, {self.report.pk, second.pk})
        self.assertEqual({s["level_label"] for s in page.context["shown"]}, {"+10","+21"})
        for s in page.context["shown"]:
            detail = self.client.get(s["url"])
            self.assertEqual((detail.context["report"].pk, detail.context["active_wave"]["id"]), (s["report"].pk, -s["id"]))

    def test_delayed_and_repeated_headers_keep_key_boss_boundaries(self):
        rows = fixture().splitlines(keepends=True)
        raw = b"".join([
            rows[1], rows[3].replace(b",5,55", b",5,0"), rows[0].replace(b":00.000", b":04.500"),
            *rows[4:14], rows[0].replace(b":00.", b":15."), rows[14], rows[15],
            rows[0].replace(b":00.", b":29."), rows[-1],
        ])
        report = self.ingest(self.owner, 3, raw)
        key, boss = report.summary["activity_index"]
        self.assertEqual((key["result"], boss["result"], boss["parent"]), ("已完成", "失败", key["id"]))
        self.assertEqual((key["session"], boss["session"], report.summary["orphan_keys"]), (1, 1, 0))
        with analysis.database(report) as db:
            self.assertEqual(db.execute("SELECT DISTINCT keystone FROM fact WHERE boss=?", (boss["id"],)).fetchone()[0], key["id"])

    def test_non_key_combat_has_its_own_directory_panel(self):
        rows = fixture().splitlines(keepends=True)
        zone = b'9/1/2026 18:00:01.000+8  ZONE_CHANGE,55,"Normal",23\r\n'
        report = self.ingest(self.owner, 3, b"".join([rows[0], zone, rows[2]]))
        page = self.client.get(reverse("combat_battles"), {"log":report.pk, "focus":"non-key"})
        group, = page.context["groups"]
        self.assertEqual(page.context["active"], group)
        pull, = group["pulls"]
        self.assertEqual((pull["level_label"], pull["result"]), ("史诗（非钥匙）", "已记录"))
        self.assertEqual(self.client.get(pull["url"]).status_code, 200)

    def test_target_boundaries_participants_and_public_benchmarks(self):
        rows = fixture(2).splitlines(keepends=True)
        rows.insert(2, b"9/2/2026 18:00:01.500+8  COMBATANT_INFO,Player-1,0,63,[]\r\n")
        rows.insert(4, rows[3].replace(b"Player-1", b"Player-2").replace("甲".encode(), "乙".encode()))
        r = self.ingest(self.owner, 2, b"".join(rows))
        sample, boss = analysis.catalog([r])[0]
        url = reverse("combat_workspace")
        query = dict(log=str(r.pk), mode="players", target_group=sample["cohort"], run=f"{r.pk}.1",
                     left="Player-1", right="Player-2", pairing="same")
        same = self.client.get(url, query).context
        self.assertEqual([side["amount"] for side in same["results"]], [70, 20])
        self.assertEqual(same["skills"][0]["values"], [70, 20])
        self.assertEqual((same["total_contrast"]["side"], same["total_contrast"]["gap"],
                          same["total_contrast"]["percent"]), ("A", 50, "250%"))
        self.assertEqual(same["matrix"]["heal"]["values"], [75, 0])
        self.assertEqual(same["matrix"]["overheal"]["values"], [15, 0])
        self.assertEqual(same["matrix"]["interrupts"]["values"], [1, 0])
        self.assertEqual(same["matrix"]["deaths"]["values"], [1, 0])
        hits = self.client.get(url, dict(query, measure="events")).context["skills"][0]["delta"]
        self.assertEqual((hits["left"], hits["right"], hits["amount"]), ("2", "1", "1"))
        average = self.client.get(url, dict(query, measure="average")).context["skills"][0]["delta"]
        self.assertEqual((average["left"], average["right"], average["percent"]), ("35", "20", "75%"))
        no_average = self.client.get(url, dict(query, metric="heal", measure="average")).context["skills"][0]["delta"]
        self.assertEqual(no_average["status"], "数据不足")
        received = self.client.get(url, dict(query, metric="taken", breakdown="unit")).context
        self.assertEqual(received["skills"][0]["name"], "首领")
        self.assertEqual(received["skills"][0]["values"], [80, 0])
        self.assertEqual(received["total_contrast"]["percent"], "")
        tick = self.client.get(url, dict(query, breakdown="time", left="Player-2", right="Player-1")).context
        self.assertEqual((tick["skills"][0]["delta"]["side"], tick["skills"][0]["name"]), ("B", "0:00 – 0:30"))
        self.assertEqual(tick["matrix"]["casts"]["delta"]["status"], "持平")
        returned = self.client.get(self.client.get(same["battle_url"]).context["players_url"])
        self.assertEqual((returned.context["left"], returned.context["right"]), ("Player-1", "Player-2"))
        self.assertEqual(self.client.get(url, dict(query, run=f"{r.pk}.2")).status_code, 404)
        self.assertEqual(self.client.get(url, dict(log=r.pk, part=[1, 2])).status_code, 400)
        wrong_actor = dict(query, target_group=boss["cohort"], run=f"{r.pk}.2")
        self.assertEqual(self.client.get(url, wrong_actor).status_code, 400)

        season = SeasonMeta.objects.create(season_key="test", season_name="测试赛季", game_build="12.1.0.999",
            mplus_zone_id=1, raid_zone_id=2, mplus_encounters=[{"id": 916, "name": "地城"}],
            raid_encounters=[{"id": 917, "name": "团本首领"}])
        fields = dict(season_id=season.pk, dungeon_id=916, dungeon_name="地城", keystone_level=10,
                      class_name="Mage", spec_name="Fire", character_name="公开甲", fight_id=3,
                      dps=500, score=200, report_code="RankA")
        for changes in ({}, dict(score=199, dps=9000), dict(score=999, keystone_level=11),
                        dict(score=1000,spec_name="Frost"), dict(score=1001, dungeon_id=999)):
            SpecDungeonRanking.objects.create(**(fields | changes))
        public = self.client.get(url, dict(query, pairing="public")).context
        self.assertEqual((public["reference"]["score"],public["reference"]["dps"]), (200,500))
        self.assertIn("RankA#fight=3", public["reference"]["url"])
        self.assertAlmostEqual(public["gap"], 70/29 - 500)
        self.assertEqual(public["rate_contrast"]["side"], "B")
        self.assertIsNone(public["duration_contrast"]["gap"])
        meta = dict(fights=[dict(id=3, encounterID=916, keystoneLevel=10, friendlyPlayers=[2], startTime=0, endTime=30000)],
                    masterData=dict(actors=[dict(type="Player", id=2, name="公开甲", server="", subType="Mage"),
                                            dict(type="Pet", id=3, name="水元素", petOwner=2)],
                                    abilities=[dict(gameID=11, name="小怪伤害")]))
        def page(events, cursor):
            return {"events": {"data": [dict(fight=3, **e) for e in events], "nextPageTimestamp": cursor}}
        first = page([dict(timestamp=0, type="damage", abilityGameID=11, sourceID=3, targetID=5, amount=105),
                      dict(timestamp=1, type="cast", abilityGameID=1, sourceID=2),
                      dict(timestamp=1, type="cast", abilityGameID=11, sourceID=2),
                      dict(timestamp=2, type="interrupt", abilityGameID=77, extraAbilityGameID=22, sourceID=2)], 200)
        last = page([dict(timestamp=200, type="damage", abilityGameID=33, sourceID=6, targetID=2, amount=40),
                     dict(timestamp=201, type="death", targetID=3)], None)
        with patch.object(combat_public_events.SpecDetailBase, "_wcl_graphql") as upstream:
            wrap = lambda data: {"reportData": {"report": data}}
            upstream.side_effect = [wrap(meta), wrap(first), None]
            read = dict(query, pairing="public", read_public=1, detail="taken", scale="rate")
            failed = self.client.get(url, read)
            self.assertContains(failed, "重新读取明细")
            self.assertNotIn("public_matrix", failed.context)
            upstream.side_effect = list(map(wrap, [meta, first, last]))
            detailed = self.client.get(url, read).context
            self.assertEqual(detailed["public_matrix"]["taken"]["left"], "80")
            self.assertEqual(detailed["public_matrix"]["taken"]["right"], "40")
            self.assertEqual(detailed["public_matrix"]["damage"]["right"], "105")
            self.assertEqual(detailed["public_matrix"]["casts"]["right"], "1")
            self.assertEqual(detailed["public_matrix"]["deaths"]["right"], "0")
            self.assertEqual(detailed["detail_rate"]["right"], "1.33")
            detail_url = next(link for key, _, _, link in detailed["public_links"] if key == "damage")
            cached = self.client.get(url + detail_url.split("#")[0])
            self.assertEqual(cached.context["detail"], "damage")
            utility = self.client.get(url, dict(read, detail="interrupts", scale="total"))
            self.assertContains(utility, "打断了哪些读条")
            self.assertEqual(utility.context["mechanisms"][0]["delta"]["gap"], 0)
            self.assertEqual(utility.context["mechanisms"][0]["spell"], "22")
            self.assertEqual(upstream.call_count, 6)
        SpecDungeonRanking.objects.all().delete()
        self.assertContains(self.client.get(url, dict(query,pairing="public")), "暂无同专精")
        raid = [line.replace(b',8,5,', b',16,20,') for line in rows if b'CHALLENGE_MODE' not in line]
        rr = self.ingest(self.owner, 3, b"".join(raid))
        fields = dict(season_id=season.pk, boss_id=917, boss_name="团本首领", difficulty=5,
                      class_name="Mage",spec_name="Fire",character_name="公开乙", fight_id=4,report_code="RankB",dps=700)
        for changes in ({}, dict(difficulty=4,dps=900), dict(dps=680)):
            SpecRaidRanking.objects.create(**(fields | changes))
        page = self.client.get(url, dict(log=rr.pk, mode="players",run=f"{rr.pk}.1",pairing="public",left="Player-1"))
        self.assertEqual(page.context["reference"]["dps"], 700)

    def test_same_filter_drives_totals_evidence_windows_and_waves(self):
        key, boss = self.samples
        result = analysis.run([key], {}, single=True)
        self.assertEqual(result["total"], 70)
        self.assertEqual(len(result["waves"]), 3)
        self.assertEqual(
            analysis.run([key], {"wave": str(result["waves"][0]["id"])}, single=True)[
                "total"
            ],
            20,
        )
        for metric, total in [
            ("taken", 80),
            ("heal", 75),
            ("overheal", 15),
            ("interrupts", 1),
            ("deaths", 1),
        ]:
            result = analysis.run([boss], {"metric": metric}, single=True)
            self.assertEqual(result["total"], total)
            self.assertEqual(sum(e["value"] for e in result["events"]), total)
        result = analysis.run(
            [boss],
            {
                "metric": "taken",
                "anchor": "22",
                "occurrence": "1",
                "before": "0",
                "beyond": "2",
            },
            single=True,
        )
        self.assertEqual(result["total"], 0)  # 右端事件不计入。
        self.assertEqual(result["rules"][0]["outcomes"]["完成"]["n"], 1)
        missing = analysis.run([boss], {"anchor": "22", "occurrence": "3"})
        self.assertEqual(
            (len(missing["comparisons"]), len(missing["excluded"])), (0, 1)
        )
        url = reverse("combat_actor", args=[self.report.pk, boss["id"], "Player-1"])
        page = self.client.get(url)
        self.assertContains(page, "位置、血量与资源采样")
        self.assertEqual(page.context["maps"][2201][0]["hp"], 700)
        self.assertEqual(page.context["auras"][0]["seconds"], 2)
        self.assertContains(
            self.client.get(
                reverse("combat_analysis", args=[self.report.pk]), {"fight": 1}
            ),
            "第 1 波",
        )

    def test_pull_picker_scopes_stats_events_and_review(self):
        report = self.ingest(self.owner, 2, fixture().split(b'9/1/2026 18:00:30')[0])
        url = reverse("combat_analysis", args=[report.pk])
        first = self.client.get(url, {"fight":1}).context
        waves = first["waves"]
        self.assertEqual([w["label"] for w in waves], ["第 1 波","团本首领","第 2 波"])
        self.assertEqual((first["active_wave"]["id"],first["total"]), (waves[0]["id"],20))
        boss_query = {"fight":1,"wave":waves[1]["id"],"metric":"taken","panel":"events"}
        boss = self.client.get(url,boss_query).context
        self.assertEqual(boss["total"],80)
        self.assertEqual(boss["rate"],round(80/11,2))
        self.assertEqual([e["line"] for e in boss["events"]],[7])
        review = self.client.get(url,dict(boss_query,panel="review")).context
        self.assertEqual(review["rules"][0]["n"],2)
        third = self.client.get(url,dict(fight=1,wave=waves[2]["id"])).context
        self.assertEqual(third["total"],50)
        self.assertIsNone(third["rate"])
        self.assertEqual(self.client.get(url,dict(fight=1,wave="all")).context["total"],70)
        self.assertEqual(self.client.get(url,dict(fight=1,wave="-999")).status_code,400)

    def test_replay_scopes_positions_and_markers_to_fight(self):
        key = reverse("combat_replay", args=[self.report.pk, 1])
        boss = reverse("combat_replay", args=[self.report.pk, 2])
        manifest = self.client.get(key).context["replay"]
        self.assertEqual(manifest["duration"], 29000)
        self.assertEqual({p["family"] for p in manifest["actors"]}, {"Player", "Creature"})
        self.assertEqual(manifest["maps"][0]["id"], 2201)
        self.assertEqual(manifest["deaths"][0]["t"], 13000)
        data = self.client.get(boss, {"chunk": 0}).json()
        self.assertEqual([p[1] for p in data["points"]], [3000, 4000])
        self.assertEqual(data["points"][0][2:], [2201, 101.0, 55.0, 700, 1000, 1.25])
        death = next(e for e in data["events"] if e["kind"] == "UNIT_DIED")
        self.assertEqual(death["t"], 10000)
        self.assertContains(self.client.get(death["url"]), "UNIT_DIED")
        self.assertEqual(self.client.get(key, {"chunk": 1}).status_code, 404)
        self.assertEqual(self.client.get(key, {"chunk": 0, "revision": "过期"}).status_code, 409)
        self.client.force_login(self.member)
        for params in ({}, {"chunk": 0}, {"event_page": 0}):
            self.assertEqual(self.client.get(key, params).status_code, 404)

    def test_replay_reports_pull_players_and_filters_recent_events(self):
        rows = replay_wave_fixture().splitlines(keepends=True)
        rows.insert(3, '9/1/2026 18:00:02.000+8  SPELL_CAST_SUCCESS,Player-3,"丙",0,0,Creature-1,"首领",0,0,99,"技能",4\r\n'.encode())
        snapshot = b"9/1/2026 18:00:04.500+8  COMBATANT_INFO,Player-4,0,63,[]\r\n"
        passive = rows[7].replace(b"18:00:07.000", b"18:00:07.500")
        passive = passive.replace('Player-1,"甲"'.encode(), 'Player-5,"路人"'.encode()).replace(b"Player-1", b"Player-5")
        rows.insert(8, passive)
        rows.insert(5, snapshot)
        teammate = '9/1/2026 18:00:20.000+8  SPELL_CAST_SUCCESS,Creature-1,"首领",0,0,Player-4,"丁",0,0,22,"读条",4\r\n'
        rows.insert(-1, teammate.encode())
        report = self.ingest(self.owner, 2, b"".join(rows))
        url = reverse("combat_replay", args=[report.pk, 1])
        replay = self.client.get(url).context["replay"]
        players = {a["id"]: a["guid"] for a in replay["actors"] if a["family"] == "Player"}
        self.assertEqual(set(players.values()), {"Player-1", "Player-2", "Player-3", "Player-4"})
        self.assertEqual([[players[a] for a in p["actors"]] for p in replay["pulls"]],
                         [["Player-1"], ["Player-1"], ["Player-2"]])
        for kind, expected in [
            ("HEAL", [(7000, "治疗")]),
            ("DEBUFF", [(8000, "光环"), (10000, "光环")]),
            ("SPELL_DISPEL", [(9000, "驱散")]),
        ]:
            with self.subTest(kind=kind):
                response = self.client.get(url, {"chunk": 0, "kind": kind})
                self.assertEqual(response.status_code, 200)
                self.assertEqual([(e["t"], e["spell"]) for e in response.json()["events"]], expected)
        self.assertEqual(self.client.get(url, {"chunk": 0, "kind": "INVALID"}).status_code, 400)

    def test_replay_boss_sources_follow_pull_boundaries(self):
        version = MythicDungeonDataVersion.objects.create(key="boss-catalog", is_active=True)
        dungeon = MythicDungeon.objects.create(data_version=version,key="test",name="地城")
        MythicDungeonEnemy.objects.create(dungeon=dungeon,key="first",npc_id=999111,name="第一位",is_boss=True)
        rows = fixture().decode().replace('Creature-1,','Creature-0-1-1-1-999111-A,').splitlines(keepends=True)
        # 第二位首领按交战名识别，同时施法的小怪不应获得首领列。
        second = rows[5].replace("999111-A","999222-B").replace('"首领"','"团本首领"')
        add = rows[5].replace("999111-A","999333-C").replace('"首领"','"小怪"')
        outside = second.replace("18:00:06","18:00:16").replace('22,"读条"','99,"战后施法"')
        report = self.ingest(self.owner, 7, "".join(rows[:6] + [second,add] + rows[6:-1] + [outside,rows[-1]]).encode())
        from botend.services import combat_replay_activity as activity

        key = next(sample for sample in analysis.catalog([report])[0] if sample["kind"] == "钥匙")
        with analysis.database(report) as database:
            class Plans:
                def __init__(self):
                    self.rows = []

                def execute(self, sql, params=()):
                    self.rows.extend(row["detail"] for row in database.execute("EXPLAIN QUERY PLAN " + sql, params))
                    return database.execute(sql, params)

            checked = Plans()
            _, _, summons = activity.unit_affiliation(checked, report, key)
            self.assertEqual(summons, {})
            self.assertTrue(any("fact_src_line" in row for row in checked.rows), checked.rows)
            self.assertTrue(any("fact_dst_line" in row for row in checked.rows), checked.rows)
            checked.rows.clear()
            groups = activity.boss_groups(checked, report, key)
            self.assertEqual(set(groups), {-2})
            self.assertTrue(any("fact_src_line" in row for row in checked.rows), checked.rows)
            self.assertTrue(any("fact_dst_line" in row for row in checked.rows), checked.rows)

        url = reverse("combat_replay", args=[report.pk,1])
        data = self.client.get(url).context["replay"]
        first,second = [next(p["id"] for p in data["actors"] if tag in p["guid"])
                        for tag in ("999111","999222")]
        windows = data["boss_windows"]
        self.assertEqual([(w["id"],w["t"],w["end"],set(w["actors"])) for w in windows],
                         [(-2,3000,14000,{first,second})])
        for fid in (1,2):
            scoped = reverse("combat_replay",args=[report.pk,fid])
            casts = self.client.get(scoped,{"track":"casts","chunk":0}).json()["casts"]
            self.assertEqual({c["actor"] for c in casts},{first,second})
            self.assertNotIn("99",{c["spell_id"] for c in casts})
        solo = self.client.get(scoped).context["replay"]
        self.assertEqual((solo["boss_windows"][0]["t"],solo["boss_windows"][0]["end"]), (0,11000))

    def test_replay_units_classify_bosses_and_friendly_sub_units(self):
        register_replay_unit_encounter()
        raw = replay_unit_fixture().decode().replace("18:00:15.000", "18:00:43.000")
        rows = raw.splitlines()
        summon_sample = next(r for r in rows if "18:00:07.500" in r)

        def player_buff(t, guid, name):
            return f'9/1/2026 18:00:{t}+8  SPELL_AURA_APPLIED,Player-1,"甲",0,0,{guid},"{name}",0,0,55,"先知先觉",4,BUFF'

        rows.extend([
            summon_sample.replace("07.500", "07.600").replace("999444-A", "999444-B"),
            player_buff("07.601", "Creature-0-1-1-1-999448-A", "阿卡丽之魂"),
            summon_sample.replace("07.500", "07.602").replace("999444-A", "999448-B").replace("野生小鬼", "阿卡丽之魂"),
            player_buff("07.603", "Creature-0-1-1-1-999333-A", "卫士"),
            player_buff("07.604", "Creature-0-1-1-1-999333-C", "训练守护者"),
        ])
        report = self.ingest(self.owner, 7, ("\r\n".join(sorted(rows, key=lambda r: r[9:21]))+"\r\n").encode())
        url = reverse("combat_replay", args=[report.pk, 2])
        replay = self.client.get(url).context["replay"]
        actors = {a["guid"]: a for a in replay["actors"]}
        expected = {
            "Player-1": ("friendly", False, None),
            "Pet-1": ("friendly", True, "pet"),
            "Pet-2": ("friendly", True, "pet"),
            "Creature-0-1-1-1-999444-A": ("friendly", True, "summon"),
            "Creature-0-1-1-1-999444-B": ("friendly", True, "summon"),
            "Creature-0-1-1-1-999447-A": ("friendly", True, "summon"),
            "Creature-0-1-1-1-999448-A": ("friendly", True, "summon"),
            "Creature-0-1-1-1-999448-B": ("friendly", True, "summon"),
            "Vehicle-0-1-1-1-999445-A": ("friendly", True, "totem"),
            "Creature-0-1-1-1-999333-A": ("enemy", False, None),
            "Creature-0-1-1-1-999333-B": ("enemy", False, None),
            "Creature-0-1-1-1-999333-C": ("friendly", True, "summon"),
            "Creature-0-1-1-1-999111-A": ("enemy", False, None),
        }
        for guid, semantics in expected.items():
            actor = actors[guid]
            self.assertEqual((actor["side"], actor["sub_unit"], actor.get("sub_kind")), semantics, guid)
        bosses = [actors[f"Creature-0-1-1-1-999{npc}"]["id"] for npc in ("111-A", "112-B")]
        guards = sorted(a["id"] for a in actors.values() if a["name"] == "卫士")
        window = replay["boss_windows"][0]
        self.assertEqual(window["primary_actors"], bosses)
        self.assertEqual(window["actors"], bosses+guards)
        self.assertEqual({a["id"] for a in actors.values() if a.get("is_boss")}, set(bosses))
        self.assertEqual({a["id"] for a in actors.values() if a.get("is_boss_add")}, set(guards))
        anchor = replay["boss_anchors"][bosses[0]]
        self.assertEqual((anchor["t"], anchor["map"], anchor["x"], anchor["y"]), (41, 2201, 104, 58))
        carry = self.client.get(url, {"chunk": 1}).json()["player_positions"]
        self.assertTrue(set(bosses).issubset({row[0] for row in carry}))

    def test_replay_damage_checkpoints_casts_and_pet_credit(self):
        rows = fixture().splitlines(keepends=True)
        cast = 'SPELL_CAST_SUCCESS,Player-1,"甲",0,0,Creature-1,"首领",0,0,22,"读条",4'
        def at(second, row):
            return f"9/1/2026 18:00:{second}.000+8  {row}\r\n".encode()
        summon = 'SPELL_SUMMON,Player-1,"甲",0,0,Pet-9,"狼",0,0,88,"召唤",1'
        pet = rows[2].replace(b"Player-1", b"Pet-9", 1).replace(b"18:00:02", b"18:00:31")
        report = self.ingest(self.owner, 4, b"".join([
            *rows[:7], rows[2].replace(b"18:00:02",b"18:00:07"), *rows[7:-1],
            at(29,summon), at(29,summon.replace("Pet-9","Creature-9")), at(30,cast.replace("SUCCESS","START")), at(31,cast),
            at(31,cast.replace("Player-1","Player-2").replace("甲","乙")),
            at(31,cast.replace("SUCCESS","FAILED")), pet, pet.split(b",20,30,-1")[0]+b"\r\n",
            pet.replace(b"Pet-9",b"Creature-9"),
            rows[-1].replace(b"18:00:30",b"18:00:41"),
        ]))
        url = reverse("combat_replay", args=[report.pk, 1])
        WowSpellSnapshot.objects.create(branch="wow",locale="enUS",spell_id=22,icon="spell_frost_frostbolt02")
        manifest = self.client.get(url).context["replay"]
        self.assertTrue(manifest["cast_icons"][22].endswith("/small/spell_frost_frostbolt02.jpg"))
        actor = next(p["id"] for p in manifest["actors"] if p["guid"]=="Player-1")
        first,boss_pull,second,third = manifest["pulls"]
        self.assertEqual([(p["t"],p["end"]) for p in manifest["pulls"]],
                         [(1000,1000),(3000,14000),(15000,15000),(30000,30000)])
        self.assertEqual([p["label"] for p in manifest["pulls"]],["第 1 波","团本首领","第 2 波","第 3 波"])
        self.assertEqual(manifest["damage_buckets"], [(0,actor,20,0,boss_pull["id"]),(0,actor,20,0,first["id"]),
            (0,actor,50,0,second["id"]),(1,actor,20,0,0),(1,actor,20,1,third["id"])])
        chunk = self.client.get(url, {"chunk":1}).json()["activity"]
        self.assertEqual(chunk["damage"], [[30000,actor,20,0,0],[30000,actor,20,1,third["id"]]])
        self.assertEqual([r["t"] for r in chunk["casts"]], [29000,30000,30000,30000])
        cast_slice = self.client.get(url, {"track":"casts", "chunk":1}).json()
        self.assertEqual(cast_slice, {"casts":chunk["casts"][1:]})
        self.assertEqual(self.client.get(url, {"track":"casts", "chunk":1, "revision":"过期"}).status_code,409)
        self.assertEqual({r["spell_id"] for r in chunk["casts"]},{"22"})
        self.assertEqual([r["kind"] for r in chunk["casts"]], ["SPELL_CAST_START","SPELL_CAST_SUCCESS",
                                                               "SPELL_CAST_SUCCESS","SPELL_CAST_FAILED"])
        self.assertEqual(len({r["actor"] for r in chunk["casts"]}), 2)
        self.assertEqual([r["line"] for r in chunk["casts"]], sorted(r["line"] for r in chunk["casts"]))
        boss = reverse("combat_replay", args=[report.pk, 2])
        with patch("botend.services.combat_replay_activity._tooltip_icon",return_value="spell_frost_frostbolt02") as lookup:
            self.assertEqual(self.client.get(boss,{"cast_icon":22}).status_code,404)
            self.assertEqual(self.client.get(url,{"cast_icon":44}).status_code,404)
            self.assertEqual(self.client.get(url,{"cast_icon":22,"revision":"过期"}).status_code,409)
            lookup.assert_not_called()
            icon = self.client.get(url,{"cast_icon":22})
            self.assertEqual(icon.status_code,302)
            self.assertTrue(icon.url.endswith("/small/spell_frost_frostbolt02.jpg"))
            lookup.assert_called_once_with("wow",22)
            lookup.return_value = "not_published_fixture"
            self.assertEqual(self.client.get(url,{"cast_icon":22}).status_code,404)
        self.assertEqual(self.client.get(boss, {"chunk":0}).json()["activity"], {"casts":[],"damage":[[3000,actor,20,0,0]]})
        self.assertEqual(self.client.get(boss).context["replay"]["pulls"],[])
        report.summary["replay_damage_revision"] = 1
        report.save(update_fields=["summary"])
        self.assertEqual(self.client.get(url).context["replay"]["damage_buckets"], manifest["damage_buckets"])

    def test_spell_translation_respects_identity_and_published_names(self):
        ptr = WowTalentVersion.objects.create(key="names-ptr",branch="ptr")
        beta = WowTalentVersion.objects.create(key="names-beta",branch="beta")
        for version, sid, english, zh in ((ptr,55,"Aura","测试光环"),(ptr,56,"Earlier","旧名称"),
                                         (ptr,57,"Duplicate","译名甲"),(beta,57,"Duplicate","译名乙")):
            WowTalentNodeMetadata.all_objects.create(talent_version=version,name_kind="spell",localization_only=True,
                                                      reference_id=sid,name=english,name_zh=zh)
        WowSpellSnapshot.objects.create(branch="wow",locale="zhCN",spell_id=58,name="旧技能",
                                        display_data={"default":{"name_zh":"已发布中文名"}})
        self.assertEqual(localization.spell_names({55:"Aura",56:"New",57:"Duplicate",58:"Spell",59:"Aura"}),
                         {55:"测试光环",58:"已发布中文名"})

    def test_shared_chinese_names_join_game_ids_and_keep_raw_evidence(self):
        raw = fixture(3).decode().replace("Creature-1","Creature-0-1-2-3-9876-00000001").replace('"首领"','"Caster"')
        for previous, english in (("读条","Bolt"),("爆炸","Burst"),("光环","Mark"),("地城","Dungeon"),("团本首领","Encounter")):
            raw = raw.replace(previous,english)
        report = self.ingest(self.owner,3,raw.encode())
        version = MythicDungeonDataVersion.objects.create(key="names",label="名称",is_active=True)
        dungeon = MythicDungeon.objects.create(data_version=version,key="test",name="Dungeon",name_zh="测试地下城",map_id=2)
        MythicDungeonEnemy.objects.create(dungeon=dungeon,key="caster",npc_id=9876,name="Caster",name_zh="唤雷者")
        release = JournalRelease.objects.create(build="12.1.0",status="complete")
        JournalState.objects.create(active_release=release)
        instance = JournalInstance.objects.create(release=release,journal_id=21,name="测试手册",kind="dungeon")
        JournalEncounter.objects.create(instance=instance,journal_id=999,name="测试首领",payload={"dungeon_encounter_id":42})
        for sid, zh in ((22,"寒冰箭"),(33,"震荡爆发"),(55,"雷霆印记")):
            WowSpellSnapshot.objects.create(branch="wow",locale="zhCN",spell_id=sid,name=zh)
        catalog = analysis.catalog([report])[0]
        self.assertEqual([r["name"] for r in catalog],["测试地下城","测试首领"])
        self.assertEqual(report.summary["activity_index"][0]["name"],"Dungeon")
        replay = reverse("combat_replay",args=[report.pk,2])
        people = self.client.get(replay).context["replay"]["actors"]
        self.assertEqual({p["name"] for p in people},{"甲","唤雷者"})
        player = next(p["id"] for p in people if p["family"]=="Player")
        auras = self.client.get(replay,{"subject":player,"chunk":0}).json()["auras"]
        self.assertTrue(any(a["spell"]=="雷霆印记" and a["source"]=="唤雷者" for a in auras))
        result = self.client.get(replay,{"event_page":0,"kind":"SPELL_CAST_START","q":"寒冰箭"}).json()
        self.assertEqual([(e["source"],e["spell"]) for e in result["events"]],[("唤雷者","寒冰箭")]*2)
        for term in ("Bolt","Caster","22"):
            self.assertEqual(self.client.get(replay,{"event_page":0,"kind":"SPELL_CAST_START","q":term}).json(),result)
        archive_view = archive.read_report(report,2,14)
        self.assertEqual(archive_view["interrupts"][0]["spell"],"寒冰箭")
        self.assertEqual(archive_view["interrupts"][0]["target"],"唤雷者")
        damage = archive_view["last_damage"]
        self.assertEqual((damage["source"],damage["skill"]),("唤雷者","震荡爆发"))
        self.assertIn('"Burst"',damage["raw"])
        self.assertIn('"Caster"',damage["raw"])

    def test_replay_event_finder_uses_fight_clock_and_interrupted_spell(self):
        key = reverse("combat_replay", args=[self.report.pk, 1])
        boss = reverse("combat_replay", args=[self.report.pk, 2])
        params = {"kind": "SPELL_INTERRUPT", "event_page": 0}
        for query in ("读条", "22", "打断", "77", "甲", "首领"):
            result = self.client.get(key, dict(params, q=query)).json()
            self.assertFalse(result["more"])
            self.assertEqual([(e["t"], e["interrupted_spell"]) for e in result["events"]], [(12000, "读条")])
        self.assertEqual(self.client.get(boss, params).json()["events"][0]["t"], 9000)
        self.assertEqual(self.client.get(boss, dict(params, q="%")).json()["events"], [])
        for invalid in ({"event_page": -1}, dict(params, kind="未知"), dict(params, chunk=0)):
            self.assertEqual(self.client.get(boss, invalid).status_code, 400)
        self.assertEqual(self.client.get(boss, dict(params, revision="过期")).status_code, 409)

    def test_replay_event_pages_preserve_events_at_the_same_millisecond(self):
        rows = fixture().splitlines(keepends=True)
        report = self.ingest(self.owner, 3, b"".join(rows[:5] + [rows[4]]*26 + rows[5:]))
        url = reverse("combat_replay", args=[report.pk, 2])
        first, last = [self.client.get(url, {"event_page": page, "kind": "SPELL_CAST_START"}).json()
                       for page in (0, 1)]
        self.assertTrue(first["more"])
        self.assertFalse(last["more"])
        lines = [row["line"] for page in (first, last) for row in page["events"]]
        self.assertEqual(lines, sorted(set(lines)))
        self.assertEqual((len(first["events"]), len(last["events"])), (25, 3))

    def test_replay_chunks_overlap_and_preserve_coordinate_owner(self):
        lines = fixture().splitlines(keepends=True)
        movement = lines[6].replace(b"SPELL_DAMAGE", b"SWING_DAMAGE_LANDED").replace(
            ',33,"爆炸",4'.encode(), b""
        )
        key_end = lines[-1].replace(b"18:00:30", b"18:01:10")
        data = b"".join(lines[:-1] + [
            movement.replace(b"18:00:07", b"18:00:29"),
            movement.replace(b"18:00:07", b"18:00:32").replace(b",101.0,55.0", b",108.0,50.0"),
            movement.replace(b"18:00:07", b"18:01:05").replace(b",2201,", b",2202,"),
            key_end,
        ])
        report = self.ingest(self.owner, 3, data)
        url = reverse("combat_replay", args=[report.pk, 1])
        page = self.client.get(url)
        self.assertEqual([m["id"] for m in page.context["replay"]["maps"]], [2201, 2202])
        actor = next(a["id"] for a in page.context["replay"]["actors"] if a["family"] == "Player")
        self.assertEqual(page.context["replay"]["player_anchors"][actor]["t"], 6000)
        first = self.client.get(url, {"chunk": 0}).json()["points"]
        next_chunk = self.client.get(url, {"chunk": 1}).json()
        self.assertEqual(next_chunk["player_positions"][0][:2], [actor,7000])
        second = next_chunk["points"]
        for point in [p for p in first if p[1] >= 28000]:
            self.assertEqual(point[0], actor)
            self.assertIn(point, second)
        self.assertIn((31000, 108.0), [(p[1], p[3]) for p in second])
        taken = self.client.get(reverse("combat_analysis", args=[report.pk]), {"fight": 1, "metric": "taken"})
        self.assertEqual(taken.context["total"], 80)
        self.assertContains(taken, url)

    def test_replay_reads_short_advanced_layout_in_format_22(self):
        data = fixture().replace(b",1000,0,0,0,0,0,0,3,60,100", b",1000,0,0,0,0,3,60,100")
        data = data.replace(b"100,120,20,4", b"1,1,0,4")
        report = self.ingest(self.owner, 2, data)
        url = reverse("combat_replay", args=[report.pk, 2])
        points = self.client.get(url, {"chunk": 0}).json()["points"]
        self.assertEqual(points[0][2:5], [2201, 101.0, 55.0])
        self.assertEqual(points[0][-1], 1.25)

    def test_replay_floor_uses_client_bounds_and_mdt_landmarks(self):
        raw = fixture().replace(b",55,2,10", b",2813,587,10").replace(
            b"CHALLENGE_MODE_END,55", b"CHALLENGE_MODE_END,2813"
        ).replace(b"101.0,55.0,2201", b"8729.39089,-4882.56901,2433")
        report = self.ingest(self.owner, 3, raw)
        for fight in (1, 2):
            url = reverse("combat_replay", args=[report.pk, fight])
            terrain = self.client.get(url).context["replay"]["maps"][0]["terrain"]
            self.assertEqual(terrain["name"], "密谋小径")
            self.assertIn("murder-row/floor-1.webp", terrain["url"])
            x0, y0, x1, y1 = terrain["bounds"]
            u = (y1 + 4882.56901) / (y1 - y0)
            v = (x1 - 8729.39089) / (x1 - x0)
            a, b, c, d, e, f = terrain["matrix"]
            # 客户端世界位置对应 MDT 的 NPC 236085、第 4 个刷新点。
            self.assertAlmostEqual((a*u + c*v + e)*1920, 0.83240*1920, delta=3)
            self.assertAlmostEqual((b*u + d*v + f)*1280, 0.78206*1280, delta=3)

    def test_replay_floor_disambiguation_and_assets(self):
        from botend.services.combat_replay_maps import attach_floor_assets, catalog
        from django.contrib.staticfiles import finders
        from PIL import Image
        index = catalog()
        def terrain_at(map_id, instance=None):
            x0, y0, x1, y1 = index["floors"][str(map_id)]["bounds"]
            sample = dict(id=map_id, x0=x0, x1=x1, y0=y0, y1=y1)
            attach_floor_assets([sample], instance)
            return sample.get("terrain")

        self.assertIsNone(terrain_at(2433, 999))
        self.assertEqual(terrain_at(2095)["name"], "注能室")
        self.assertEqual(terrain_at(2094)["name"], "红玉瞭望台")
        self.assertNotEqual(terrain_at(2095)["matrix"], terrain_at(2094)["matrix"])
        self.assertEqual(terrain_at(2511)["source"], "客户端")
        for key, floor in index["floors"].items():
            if not floor.get("mdt") and not floor.get("bundled"):
                continue
            asset = terrain_at(int(key))["url"].split("/static/")[-1]
            self.assertTrue(finders.find(asset), asset)
            with Image.open(finders.find(asset)) as image:
                expected = (1920, 1280) if floor.get("mdt") else tuple(index["art"][str(floor["art"])][:2])
                self.assertEqual(image.size, expected)

    def test_native_floor_art_cache_and_missing_tiles(self):
        from PIL import Image
        from botend.services import combat_replay_maps as maps
        index = maps.catalog()
        floor = index["floors"]["186"]
        art = floor["art"]
        url = reverse("combat_replay_map", args=[index["build"], art])
        layout = index["art"][str(art)]
        with TemporaryDirectory() as root, self.settings(BASE_DIR=root):
            with patch.object(maps, "read_tile", side_effect=OSError("缺少切片")):
                self.assertEqual(self.client.get(url).status_code, 503)
            with patch.object(maps, "read_tile", return_value=Image.new("RGBA", tuple(layout[2:4]), "blue")) as reader:
                result = self.client.get(url)
                self.assertEqual(result["Content-Type"], "image/webp")
                self.assertEqual(reader.call_count, len(layout[4]))
                self.assertEqual(self.client.get(url).content, result.content)
                self.assertEqual(reader.call_count, len(layout[4]))
            self.assertEqual(self.client.get(reverse("combat_replay_map", args=["unknown", art])).status_code, 404)

    def test_native_floor_tile_order_and_partial_edges(self):
        from io import BytesIO
        from PIL import Image
        from botend.services.combat_replay_maps import compose
        layout = [33, 35, 32, 32, ["red", "blue", "yellow", "black"]]
        raw = compose(layout, lambda color: Image.new("RGBA", (32, 32), color))
        with Image.open(BytesIO(raw)) as image:
            self.assertEqual(image.size, (33, 35))
            red, green, blue = image.getpixel((16, 16))[:3]
            self.assertGreater(red, max(green, blue) + 150)
            red, green, blue = image.getpixel((32, 16))[:3]
            self.assertGreater(blue, max(red, green) + 60)
            red, green, blue = image.getpixel((16, 34))[:3]
            self.assertGreater(min(red, green), blue + 100)

    def test_legacy_format20_retains_world_positions(self):
        data = fixture().replace(b"COMBAT_LOG_VERSION,22", b"COMBAT_LOG_VERSION,20")
        data = data.replace(b",1000,0,0,0,0,0,0,3,60,100", b",1000,0,0,0,0,3,60,100")
        report = self.ingest(self.owner, 4, data)
        url = reverse("combat_replay", args=[report.pk, 2])
        self.assertEqual(self.client.get(url, {"chunk": 0}).json()["points"][0][2:5], [2201, 101.0, 55.0])

    def test_replay_subject_auras_survive_seek_and_separate_casters(self):
        rows = fixture().splitlines(keepends=True)
        aura = rows[8]
        def change(second, action=b"APPLIED", suffix=b"DEBUFF", other=False):
            row = aura.replace(b"18:00:09", f"18:00:{second:02}".encode())
            row = row.replace(b"AURA_APPLIED", b"AURA_" + action).replace(b"DEBUFF", suffix)
            return row.replace(b"Creature-1", b"Creature-2") if other else row

        # 开战前施放、同技能双施法者、跨窗口、同毫秒移除与再次施加。
        data = b"".join([rows[0], change(0, suffix=b"BUFF"), *rows[1:8],
                         change(9), change(9, other=True), change(10, b"APPLIED_DOSE", b"DEBUFF,4"),
                         change(11, b"REFRESH"), change(32, b"REMOVED_DOSE", b"DEBUFF,2"),
                         change(33, b"REMOVED"), change(33), rows[13].replace(b":14.", b":34."),
                         rows[14].replace(b":15.", b":35."), rows[-1].replace(b":30.", b":45.")])
        report = self.ingest(self.owner, 2, data)
        url = reverse("combat_replay", args=[report.pk, 2])
        player = next(a["id"] for a in self.client.get(url).context["replay"]["actors"] if a["guid"]=="Player-1")
        def active(payload, t, category):
            return sorted((a["stacks"], a["action"]) for a in payload["auras"] if a["category"]==category
                          and a["t"]<=t and (a["until"] is None or a["until"]>t))
        first, second = [self.client.get(url, {"subject":player, "chunk":n}).json() for n in (0, 1)]
        self.assertEqual(active(first, 0, "BUFF"), [(1,"获得")])
        self.assertEqual(active(first, 7000, "DEBUFF"), [(1,"获得"), (4,"刷新")])
        self.assertEqual(active(first, 28000, "DEBUFF"), [(1,"获得"), (2,"减层")])
        self.assertEqual(active(first, 29000, "DEBUFF"), [(1,"获得"), (1,"获得")])
        self.assertEqual(active(second, 30000, "DEBUFF"), [])
        self.assertEqual(active(second, 30000, "BUFF"), [])
        self.assertEqual(second["health"][-1][2:], [0, None])
        self.assertNotIn("party_auras", self.client.get(url, {"chunk":0}).json())
        counted = self.client.get(url, {"chunk":0,"party_auras":1}).json()["party_auras"]
        self.assertEqual(counted, [[player,0,1,0], [player,5000,1,2], [player,30000,0,0]])
        self.assertFalse(self.client.get(url, {"chunk":1,"party_auras":1}).json()["party_auras"])
        records = self.client.get(url, {"kind":"DEBUFF","event_page":0}).json()["events"]
        self.assertIn(("SPELL_AURA_REMOVED_DOSE",2), [(r["kind"], r["aura_stacks"]) for r in records])

    def test_delayed_key_header_keeps_roster_offsets_and_session_boundaries(self):
        rows = fixture().splitlines(keepends=True)
        info = b"9/1/2026 18:00:01.000+8  COMBATANT_INFO,Player-1,0,270,[]\r\n"
        header = rows[0].replace(b":00.000", b":02.000")
        first = b"".join([rows[1], info, header, *rows[2:-1]])
        # 第二场在另一个版本会话中，之前的未完成钥匙应止于新开场的上一行。
        second = b"".join([rows[1], info, header, *rows[2:]]).replace(b"9/1/", b"9/2/")
        report = self.ingest(self.owner, 2, first+second)
        with analysis.database(report) as db:
            keys = db.execute("SELECT * FROM fight WHERE kind='钥匙' ORDER BY id").fetchall()
            self.assertEqual(len(keys), 2)
            self.assertEqual([k["session"] for k in keys], [1, 2])
            self.assertEqual(keys[0]["end_line"]+1, keys[1]["start_line"])
            self.assertEqual(keys[1]["end_line"], report.summary["lines"])
            self.assertEqual(keys[1]["result"], "已完成")
            for key in keys:
                hit = db.execute("SELECT * FROM fact WHERE keystone=? AND src_spec=270 ORDER BY line LIMIT 1", (key["id"],)).fetchone()
                self.assertTrue(hit)
                raw = (first+second)[hit["offset"]:hit["offset"]+hit["length"]]
                self.assertEqual(raw, (first+second).splitlines(keepends=True)[hit["line"]-1])
            self.assertEqual(db.execute("SELECT count(*) FROM fight WHERE parent IS NOT NULL").fetchone()[0], 2)

    def test_replay_uses_the_logged_specialization_icon(self):
        from botend.constants.wow import specialization_catalog

        rows = fixture().splitlines(keepends=True)
        info = b"9/1/2026 18:00:04.500+8  COMBATANT_INFO,Player-1,0,63,[]\r\n"
        report = self.ingest(self.owner, 2, b"".join(rows[:4] + [info] + rows[4:]))
        url = reverse("combat_replay", args=[report.pk, 2])
        actors = self.client.get(url).context["replay"]["actors"]
        fire = next(s for s in specialization_catalog() if s["spec_id"] == 63)
        player = next(a for a in actors if a["guid"] == "Player-1")
        self.assertEqual((player["spec"], player["spec_icon"]), (fire["label"], fire["icon"]))
        self.assertTrue(all("spec_icon" not in a for a in actors if a["family"] != "Player"))

    def test_replay_health_without_coordinates_and_threshold_crossings(self):
        rows = fixture().splitlines(keepends=True)
        def health(second, value):
            return (rows[6].replace(b":07.", f":{second:02}.".encode()).replace(b",700,1000,", f",{value},1000,".encode())
                    .replace(b",2201,", b",0,"))
        snapshot = b"9/1/2026 18:00:04.500+8  COMBATANT_INFO,Player-1,0,63,[]\r\n"
        report = self.ingest(self.owner, 2, b"".join([rows[0], rows[1], rows[3], snapshot, health(5,900),
            health(6,350),health(7,150),health(8,850),health(9,200),health(14,180),rows[14],rows[-1]]))
        url = reverse("combat_replay", args=[report.pk, 2])
        manifest = self.client.get(url).context["replay"]
        self.assertFalse(manifest["maps"])
        player = next(a["id"] for a in manifest["actors"] if a["guid"]=="Player-1")
        health_rows = self.client.get(url, {"subject":player,"chunk":0}).json()["health"]
        self.assertEqual([r[2] for r in health_rows], [900,350,150,850,200,180])
        low = self.client.get(url, {"subject":player,"threshold":35}).json()["samples"]
        self.assertEqual([(e["t"],e["reason"]) for e in low], [(2000,"跌至阈值"), (5000,"跌至阈值"), (10000,"采样间断后")])
        self.assertEqual(self.client.get(url, {"subject":player,"threshold":101}).status_code,400)
        self.assertEqual(self.client.get(url, {"subject":player,"threshold":35,"revision":"过期"}).status_code,409)
        self.assertEqual(self.client.get(url, {"subject":player,"chunk":0,"revision":"过期"}).status_code,409)
        self.client.force_login(self.member)
        for query in ({"subject":player,"threshold":35}, {"subject":player,"chunk":0}):
            self.assertEqual(self.client.get(url, query).status_code,404)

    def test_replay_legacy_subject_and_new_session(self):
        rows = fixture().splitlines(keepends=True)
        # 第一段在钥匙结束前再次获得光环，第二个日志头应当切断它。
        report = self.ingest(self.owner, 2, b"".join(rows[:-1] + [rows[8].replace(b":09.",b":27."), rows[-1]])+fixture(2))
        url = reverse("combat_replay", args=[report.pk, 3])
        player = next(a["id"] for a in self.client.get(url).context["replay"]["actors"] if a["family"]=="Player")
        payload = self.client.get(url, {"subject":player,"chunk":0}).json()
        self.assertTrue(all(a["t"]>=0 for a in payload["auras"]))
        report.summary.pop("state_revision")
        report.save(update_fields=["summary"])
        payload = self.client.get(url, {"subject":player,"chunk":0}).json()
        self.assertFalse(payload["detailed"])
        self.assertEqual(payload["auras"],[])
        self.assertTrue(payload["health"])
        self.assertContains(self.client.get(url),"从归档补建回放索引")

    def test_replay_empty_and_legacy_indexes(self):
        report = self.ingest(self.owner, 2, fixture(2).replace(b"ADVANCED_LOG_ENABLED,1", b"ADVANCED_LOG_ENABLED,0"))
        self.assertContains(self.client.get(reverse("combat_replay", args=[report.pk, 1])), "本场没有可播放的坐标")
        self.report.summary.pop("position_revision")
        self.report.save(update_fields=["summary"])
        url = reverse("combat_replay", args=[self.report.pk, 1])
        self.assertContains(self.client.get(url), "旧索引仅包含玩家位置")
        self.assertIsNone(self.client.get(url, {"chunk": 0}).json()["points"][0][-1])

    def test_drawer_choices_and_evidence_use_the_current_scope(self):
        url = reverse("combat_analysis", args=[self.report.pk])
        query = dict(fight=2, metric="taken", panel="pick", group="ability", term="爆炸")
        response = self.client.get(url, query, HTTP_X_COMBAT_VIEW="choices")
        data = response.json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(str(data["items"][0]["id"]), "33")
        self.assertEqual(data["items"][0]["hits"], 1)
        self.assertIsNone(data["next"])
        query["start"] = 8
        self.assertEqual(self.client.get(url, query, HTTP_X_COMBAT_VIEW="choices").json()["count"], 0)
        evidence = reverse("combat_evidence", args=[self.report.pk, 7])
        raw = self.client.get(evidence, HTTP_X_COMBAT_VIEW="evidence").json()
        self.assertEqual(raw["line"], 7)
        self.assertEqual(raw["ability"], "爆炸")
        self.assertIn("SPELL_DAMAGE", raw["raw"])
        self.assertFalse(raw["clipped"])
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(evidence, HTTP_X_COMBAT_VIEW="evidence").status_code, 404)
        self.assertEqual(self.client.get(url, query, HTTP_X_COMBAT_VIEW="choices").status_code, 404)

    def test_report_sequence_preserves_filters_and_prevents_nested_double_count(self):
        report = self.ingest(self.owner, 2, fixture(1) + fixture(2))
        url = reverse("combat_analysis", args=[report.pk])
        page = self.client.get(url, {"metric": "taken"})
        self.assertEqual(page.context["total"], 160)
        self.assertEqual(page.context["covered"], 2)
        self.assertEqual([s["id"] for s in page.context["comparisons"]], [1, 3])
        page = self.client.get(
            url,
            {"part": ["2", "4"], "metric": "taken", "ability": "33", "panel": "events"},
        )
        self.assertEqual(page.context["total"], 160)
        self.assertEqual({e["sample"] for e in page.context["events"]}, {2, 4})
        first = self.client.get(url + page.context["comparisons"][0]["url"])
        self.assertEqual(first.context["position"], 1)
        self.assertEqual(first.context["total"], 80)
        second = self.client.get(url + first.context["next_fight"]["url"])
        self.assertEqual(second.context["selected"]["id"], 4)
        self.assertEqual(second.context["panel"], "events")
        combined = self.client.get(url + second.context["combined_url"])
        self.assertEqual(combined.context["total"], 160)
        self.assertEqual(combined.wsgi_request.GET.getlist("part"), ["2", "4"])

    def test_players_best_manual_fallback_and_access(self):
        CombatLogPolicy.objects.create(scope=str(self.owner.pk), max_reports=5)
        better = self.ingest(
            self.owner, 2, fixture(2).replace(b",20,30,-1", b",200,300,-1")
        )

        def player_b(day):
            return (
                fixture(day)
                .replace(b"Player-1", b"Player-2")
                .replace("甲".encode(), "乙".encode())
            )

        right = self.ingest(self.owner, 3, player_b(3))
        self.ingest(
            self.owner,
            4,
            player_b(4)
            .replace(b",55,2,10,[", b",55,2,12,[")
            .replace(b",50,55,-1", b",5000,5500,-1"),
        )
        # 总伤害更高、耗时更久的记录不能按总量夺走每秒最佳。
        slower = (
            fixture(5)
            .replace(b",20,30,-1", b",220,300,-1")
            .replace(b"18:00:30.", b"18:00:59.")
        )
        self.ingest(self.owner, 5, slower)
        url = reverse("combat_player_comparison")
        query = dict(left="Player-1", right="Player-2")
        page = self.client.get(url, query)
        a, b = page.context["winners"]
        self.assertEqual(
            (a["sample"]["report"].pk, b["sample"]["report"].pk), (better.pk, right.pk)
        )
        self.assertEqual((a["amount"], b["amount"]), (250, 70))
        self.assertEqual(a["seconds"], 29)
        self.assertEqual(
            sum(t["values"][0] or 0 for t in page.context["timeline"]), 250
        )
        cell = next(r for r in page.context["skills"] if r["spell"] == "11")["sides"][0]
        self.assertEqual(self.client.get(cell["url"]).context["total"], cell["amount"])
        # 旧索引没有预聚合时仍使用相同的事件口径。
        self.report.summary.pop("player_totals_version")
        self.report.summary.pop("player_catalog")
        self.report.save(update_fields=["summary"])
        page = self.client.get(
            url,
            dict(query, left_file=self.report.pk, right_file=right.pk, left_fight="1"),
        )
        self.assertEqual([r["amount"] for r in page.context["winners"]], [70, 70])
        mismatch = self.client.get(
            url,
            dict(
                query,
                left_file=self.report.pk,
                left_fight="2",
                right_file=right.pk,
                right_fight="1",
            ),
        )
        self.assertContains(mismatch, "没有同一副本或首领")
        self.assertFalse(mismatch.context.get("winners"))
        hps = self.client.get(url, dict(query, metric="heal", detail="interrupts"))
        self.assertEqual(hps.context["unit"], "分钟")
        self.assertEqual([w["sample"]["id"] for w in hps.context["winners"]], [2, 2])
        self.assertEqual([w["amount"] for w in hps.context["winners"]], [75, 75])
        self.assertEqual(hps.context["skills"][0]["sides"][0]["hits"], 1)
        self.client.force_login(self.member)
        self.assertEqual(
            self.client.get(url, dict(query, left_file=better.pk)).status_code, 404
        )
        self.assertNotContains(self.client.get(url), "Player-1")

    def test_team_sources_bookmark_rules_and_revocation(self):
        book = CombatLogCollection.objects.create(owner=self.owner, title="开荒")
        book.reports.add(self.report)
        url = reverse("combat_collection", args=[book.pk])
        self.client.post(url, {"action": "invite", "username": self.member.username})
        self.client.force_login(self.member)
        other = self.ingest(self.member, 2)
        self.client.post(url, {"action": "attach", "report": other.pk})
        cohort = self.samples[1]["cohort"]
        params = {"cohort": cohort, "metric": "taken", "group": "ability"}
        page = self.client.get(url, params)
        self.assertContains(page, "跨日志样本")
        self.assertEqual(page.context["total"], 160)
        self.assertEqual(len(page.context["comparisons"]), 2)
        self.assertEqual(
            self.client.get(
                reverse("combat_download", args=[self.report.pk])
            ).status_code,
            404,
        )
        event = reverse("combat_evidence", args=[self.report.pk, 7])
        self.assertContains(self.client.get(event), "爆炸")
        self.client.force_login(self.owner)
        from urllib.parse import urlencode

        query = url + "?" + urlencode(params)
        self.client.post(query, {"action": "bookmark", "name": "承伤"})
        self.assertEqual(book.bookmarks.get().filters, params)
        for kind, trigger, response, label in [
            ("impact", 22, 33, "记录受击"),
            ("dispel", 55, 55, "记录驱散"),
        ]:
            page = self.client.post(
                query,
                {
                    "action": "rule",
                    "name": label,
                    "kind": kind,
                    "trigger": trigger,
                    "response": response,
                    "window": 4,
                },
                follow=True,
            )
            self.assertEqual(page.context["matrix"]["totals"], {label: 2})
            self.assertTrue(
                all(op["responses"] for op in page.context["matrix"]["rounds"])
            )
        self.client.post(url, {"action": "revoke", "username": self.member.username})
        self.assertEqual(book.reports.count(), 1)
        self.client.force_login(self.member)
        for path in [event, url, reverse("combat_report", args=[self.report.pk])]:
            self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(
            self.client.get(reverse("combat_report", args=[other.pk])).status_code, 302
        )

    def test_explore_pivot_cell_and_event_scope(self):
        url = reverse("combat_analysis", args=[self.report.pk])
        query = dict(
            fight=2, metric="taken", group="target", cross="ability", panel="pivot"
        )
        result = self.client.get(url, query)
        self.assertContains(result, "交叉表")
        row = result.context["rows"][0]
        self.assertEqual(row["name"], "甲")
        self.assertEqual(row["cells"][0]["value"], 80)
        detail = self.client.get(url + row["cells"][0]["url"])
        self.assertEqual([e["line"] for e in detail.context["events"]], [7])
        self.assertContains(detail, "SPELL_DAMAGE")
        for metric, side, total in [
            ("damage", "npc", 80),
            ("dispels", "players", 1),
            ("auras", "players", 0),
            ("enemycasts", "players", 3),
            ("deaths", "players", 1),
        ]:
            page = self.client.get(
                url, dict(fight=2, metric=metric, side=side, panel="events")
            )
            self.assertEqual(page.context["total"], total)
        self.assertContains(page, "死亡复盘")

    def test_curve_uses_the_filtered_table_and_bucket_boundaries(self):
        url = reverse("combat_analysis", args=[self.report.pk])
        query = dict(
            fight=1,
            metric="damage",
            group="ability",
            seriesgroup="ability",
            series=["11"],
        )
        ctx = self.client.get(url, query).context
        self.assertEqual(ctx["curves"][0]["values"], [20, 50])
        self.assertEqual(sum(ctx["curves"][0]["values"]), ctx["total"])
        ctx = self.client.get(url, dict(query, start=10)).context
        self.assertEqual(ctx["curves"][0]["values"], [50])
        ctx = self.client.get(url, dict(query, group="target")).context
        self.assertFalse(ctx["curves"])

    def test_team_pivot_cell_includes_events_from_both_reports(self):
        book = CombatLogCollection.objects.create(
            owner=self.owner, title="同技能跨场比较"
        )
        other = self.ingest(self.owner, 2)
        book.reports.add(self.report, other)
        url = reverse("combat_collection", args=[book.pk])
        page = self.client.get(
            url,
            dict(
                cohort=self.samples[1]["cohort"],
                metric="taken",
                panel="pivot",
                group="target",
                cross="ability",
            ),
        )
        cell = page.context["rows"][0]["cells"][0]
        self.assertEqual(cell["value"], 160)
        detail = self.client.get(url + cell["url"])
        self.assertEqual(
            {event["filename"] for event in detail.context["events"]},
            {self.report.filename, other.filename},
        )
        self.assertEqual(sum(e["value"] for e in detail.context["events"]), 160)

    def test_select_duplicate_recording_explicitly(self):
        book = CombatLogCollection.objects.create(owner=self.owner, title="同场双视角")
        other = self.ingest(self.member, 1)
        book.reports.add(self.report, other)
        url = reverse("combat_collection", args=[book.pk])
        params = {"cohort": self.samples[1]["cohort"], "metric": "taken"}
        page = self.client.get(url, params)
        self.assertEqual(page.context["total"], 80)
        self.assertEqual(len(page.context["skipped"]), 1)
        page = self.client.get(url, dict(params, file=other.pk))
        self.assertEqual(page.context["comparisons"][0]["report"].pk, other.pk)
        self.assertEqual(page.context["total"], 80)

    def test_compare_selected_attempts_and_reopen_bookmark(self):
        from urllib.parse import urlencode

        book = CombatLogCollection.objects.create(
            owner=self.owner, title="指定开荒场次"
        )
        other = self.ingest(self.owner, 2)
        latest = self.ingest(self.owner, 3)
        book.reports.add(self.report, other, latest)
        url = reverse("combat_collection", args=[book.pk])
        boss = self.samples[1]
        keys = [f"{r.pk}.{boss['start_line']}" for r in (self.report, latest)]
        query = "?" + urlencode(
            {"cohort": boss["cohort"], "metric": "taken", "attempt": keys}, doseq=True
        )
        self.client.post(url + query, {"action": "bookmark", "name": "开荒首末场"})
        saved = self.client.get(url).context["bookmarks"][0]["url"]
        page = self.client.get(url + saved)
        self.assertEqual(page.context["total"], 160)
        self.assertEqual(
            {r["report"].pk for r in page.context["comparisons"]},
            {self.report.pk, latest.pk},
        )
        book.reports.remove(latest)
        page = self.client.get(url + saved)
        self.assertEqual(page.context["total"], 80)
        self.assertTrue(page.context["skipped"])

    def test_roster_required_for_overlapping_recordings(self):
        other = self.ingest(self.member, 2)
        first = dict(self.samples[1], roster="相同")
        second = dict(first, report=other)

        def count(variant):
            return len(analysis.unique_attempts([first, variant])[0])

        self.assertEqual(count(second), 1)
        self.assertEqual(count(dict(second, roster="另一队")), 2)
        self.assertEqual(count(dict(second, roster="")), 2)
        self.assertEqual(count(dict(second, start_ms=first["end_ms"])), 2)

    def test_ai_snapshot_is_validated_and_reused(self):
        url = reverse("combat_review", args=[self.report.pk, 2, "mechanic", "22"])
        fetch = {"HTTP_SEC_FETCH_DEST":"empty"}
        self.assertContains(self.client.get(url, **fetch), "响应")
        with patch("core.glm.GLMClient") as ctor:
            ai = ctor.return_value
            ai.available = True
            ai.send_message.return_value = '[{"hypothesis":"需查看第二次响应","check":"检查打断原行","lines":[12,13]}]'
            self.assertContains(self.client.post(url), "检查打断原行")
            self.assertContains(self.client.get(url, **fetch), "检查打断原行")
            self.client.post(url)
            self.assertEqual(ai.send_message.call_count, 1)
            self.assertNotIn("Player-1", ai.send_message.call_args.args[0])
            ai.send_message.return_value = (
                '[{"hypothesis":"示例","check":"复核","lines":[9000]}]'
            )
            death = reverse("combat_review", args=[self.report.pk, 2, "death", "14"])
            self.assertContains(self.client.post(death), "未返回可引用")
        self.assertEqual(CombatLogReview.objects.exclude(findings=[]).count(), 1)

    def test_offline_pack_live_evidence_restore_and_rebuild(self):
        source = fixture()
        transfer(self.report.pk, "cold")
        self.report.refresh_from_db()
        self.assertTrue(
            (archive.directory(self.report, "cold") / "archive.zip").is_file()
        )
        self.assertFalse(list(archive.directory(self.report).glob("*.gz")))
        self.assertEqual(b"".join(archive.archived_chunks(self.report)), source)
        self.assertContains(
            self.client.get(reverse("combat_evidence", args=[self.report.pk, 7])),
            "爆炸",
        )
        old = self.report.published
        with patch.object(archive, "launch") as worker:
            with self.captureOnCommitCallbacks(execute=True):
                archive.enqueue(self.owner, self.report.pk, rebuild=True)
        self.report.refresh_from_db()
        self.assertEqual(self.report.published, old)
        self.assertEqual(archive.index_path(self.report).stem, str(old))
        archive.collect(*worker.call_args.args)
        self.report.refresh_from_db()
        self.assertNotEqual(self.report.published, old)
        self.assertEqual(self.report.digest, hashlib.sha256(source).hexdigest())
        transfer(self.report.pk, "hot")
        self.report.refresh_from_db()
        self.assertEqual(b"".join(archive.archived_chunks(self.report)), source)
        self.assertEqual(
            analysis.run([analysis.catalog([self.report])[0][1]], {"metric": "heal"})[
                "total"
            ],
            75,
        )

    def test_collection_ai_only_sends_owned_samples_and_invalidates_changed_scope(self):
        from urllib.parse import urlencode

        book = CombatLogCollection.objects.create(owner=self.owner, title="机制对照")
        book.reports.add(self.report, self.ingest(self.owner, 2))
        cohort = self.samples[1]["cohort"]
        rule = book.mechanics.create(
            name="爆炸",
            kind="impact",
            cohort=cohort,
            trigger="22",
            response="33",
            window=4,
        )
        url = (
            reverse("combat_collection", args=[book.pk])
            + "?"
            + urlencode({"cohort": cohort, "rule": rule.pk})
        )
        with patch("core.glm.GLMClient") as ctor:
            model = ctor.return_value
            model.available = True
            model.send_message.return_value = '[{"hypothesis":"两轮均有受击记录","check":"查看触发与响应","lines":[1,2]}]'
            page = self.client.post(url, {"action": "generate-rule"})
            self.assertContains(page, "两轮均有受击记录")
            self.assertEqual(len(page.context["rule_notes"][0]["urls"]), 2)
            self.assertNotIn("Player-1", model.send_message.call_args.args[0])
            self.client.post(url, {"action": "generate-rule"})
            self.assertEqual(model.send_message.call_count, 1)
            book.reports.add(self.ingest(self.member, 3))
            self.assertNotContains(self.client.get(url), "两轮均有受击记录")
            self.assertEqual(
                self.client.post(url, {"action": "generate-rule"}).status_code, 404
            )
            self.assertEqual(model.send_message.call_count, 1)

    def test_idle_upload_releases_reservation_and_resume_rechecks_quota(self):
        with self.settings(COMBAT_LOG_ACCOUNT_BYTES=self.report.size + 1024):
            upload = archive.create(self.owner, "断点.txt", 1024)
            archive.pause_upload(self.owner, upload.pk)
            upload.refresh_from_db()
            self.assertEqual(upload.reserved_bytes, 0)
            another = archive.create(self.owner, "另一份.txt", 1024)
            with self.assertRaisesMessage(ValueError, "配额不足"):
                archive.put_part(self.owner, upload.pk, 0, b"x" * 1024)
            archive.pause_upload(self.owner, another.pk)
            archive.put_part(self.owner, upload.pk, 0, b"x" * 1024)
            upload.refresh_from_db()
            self.assertEqual((upload.state, upload.reserved_bytes), ("uploading", None))

    def test_queue_recovers_lost_worker_without_publishing_abandoned_attempt(self):
        from django.utils import timezone

        with patch.object(archive, "launch"):
            archive.enqueue(self.owner, self.report.pk, rebuild=True)
            self.report.refresh_from_db()
            abandoned = self.report.attempt
            type(self.report).objects.filter(pk=self.report.pk).update(
                state="running", updated_at=timezone.now() - archive.LEASE * 2
            )
            self.assertTrue(archive.drain())
            self.report.refresh_from_db()
            self.assertEqual((self.report.state, self.report.recoveries), ("ready", 1))
            self.assertNotEqual(self.report.published, abandoned)
            self.assertFalse(archive.collect(self.report.pk, abandoned))

@override_settings(SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies")
class CombatReplayBrowserTests(StaticLiveServerTestCase):
    def test_boss_mechanics_deep_link_filters_and_draws_hidden_target(self):
        from playwright.sync_api import expect, sync_playwright
        from urllib.parse import parse_qs, urlsplit

        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(COMBAT_LOG_ROOT=root/"hot", COMBAT_LOG_COLD_ROOT=root/"cold"))
        user = get_user_model().objects.create_user(username="回放机制验收")
        raw = altar_mechanics_fixture(extra_events=(
            (201, 'COMBATANT_INFO,Player-1,0,63,[]'),
            (202, 'COMBATANT_INFO,Player-2,0,65,[]'),
        ))
        report = archive.create(user, "盘卷祭坛回放.txt", len(raw))
        archive.put_part(user, report.pk, 0, raw)
        with patch.object(archive, "launch", side_effect=archive.collect):
            archive.enqueue(user, report.pk)
        self.client.force_login(user)
        url = self.live_server_url + reverse("combat_replay", args=[report.pk, 1])
        deep_link = url + "?t=10000&mech=shadow_bomb_splash&background=grid"
        with sync_playwright() as pw, pw.chromium.launch(channel="msedge") as browser:
            page = browser.new_page(viewport={"width":1440,"height":1000})
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.live_server_url) else route.abort())
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda event: errors.append(event.text)
                    if event.type == "error" and not event.text.endswith(("net::ERR_FAILED", "net::ERR_ABORTED")) else None)
            page.context.add_cookies([{"url":self.live_server_url,"name":"sessionid",
                                       "value":self.client.cookies["sessionid"].value}])
            page.add_init_script("""{
                localStorage.setItem('combat-replay.display.v1','{"names":false}');
                const prototype = CanvasRenderingContext2D.prototype;
                const transform = prototype.setTransform, text = prototype.fillText;
                prototype.setTransform = function(...args) {
                    if (this.canvas.id === 'arena') this.canvas.mechanicLabels = [];
                    return transform.apply(this,args);
                };
                prototype.fillText = function(value,...args) {
                    if (this.canvas.id === 'arena' && this.canvas.mechanicLabels && value.includes('幽暗炸弹'))
                        this.canvas.mechanicLabels.push(value);
                    return text.call(this,value,...args);
                };
            }""")
            page.goto(deep_link)
            mechanics_tab = page.locator("#tab-mechanics")
            expect(mechanics_tab).to_have_attribute("aria-selected","true")
            expect(page.locator("#mech-rule")).to_have_value("shadow_bomb_splash")
            layer = page.locator("#show-mechanics")
            expect(layer).to_be_checked()
            expect(page.locator("#names")).not_to_be_checked()
            expect(page.locator("#mechanic-strip button")).to_have_count(2)
            items = page.locator('#mech-list [data-rule-id="shadow_bomb_splash"]')
            expect(items).to_have_count(2)
            expect(page.locator("#mech-active")).to_contain_text("幽暗炸弹")
            expect(page.locator("#load-state")).to_have_text("")
            labels = "() => document.querySelector('#arena').mechanicLabels.some(text => text.includes('15码'))"
            page.wait_for_function(labels)

            target = page.locator("#unit-legend-list").get_by_role("button", name="乙", exact=True)
            target.click()
            expect(target).to_have_attribute("aria-pressed","false")
            page.wait_for_function(labels)
            layer.uncheck()
            page.wait_for_function("() => document.querySelector('#arena').mechanicLabels.length === 0")
            layer.check()
            page.wait_for_function(labels)

            clock = page.locator("#clock")
            clock.fill("2000")
            items.first.get_by_role("button",name="定位").click()
            expect(clock).to_have_value("10000")
            expect(items.first).to_have_class("replay-event-card mech-card is-focused")
            page.locator("#mech-status").select_option("warn")
            expect(items).to_have_count(1)
            marker = page.locator("#mechanic-strip button")
            expect(marker).to_have_count(1)
            marker.click()
            expect(clock).to_have_value("11300")
            expect(page.locator("#mech-active")).to_contain_text("告警")
            expect(items.first.get_by_role("link",name="原文")).to_be_visible()
            items.first.get_by_role("button",name="循环±5s").click()
            expect(page.locator("#loop-toggle")).to_have_attribute("aria-pressed","true")

            page.locator("#tab-casts").click()
            share = parse_qs(urlsplit(page.locator("#moment").get_attribute("href")).query)
            self.assertEqual(share["mech"],["shadow_bomb_splash"])
            self.assertEqual(share["tab"],["casts"])
            self.assertEqual(share["mechStatus"],["warn"])
            actions = page.get_by_role("group", name="快速选择施法单位")
            roster = page.locator("#activity-players")
            for role, key, name in (("治疗", "healer", "乙"), ("输出", "dps", "甲"), ("坦克", "tank", "坦克")):
                actions.get_by_role("button", name=role, exact=True).click()
                expect(roster.locator("input:checked")).to_have_count(1)
                expect(roster.locator(f'.caster-chip[data-role="{key}"]').get_by_role("checkbox", name=f"{name} · {role}")).to_be_checked()
            page.goto(deep_link+"&tab=units")
            expect(page.locator("#tab-units")).to_have_attribute("aria-selected","true")
            expect(page.locator("#mech-rule")).to_have_value("shadow_bomb_splash")
            mechanics_tab.click()
            quick = page.locator("#mech-quick-bar")
            stage_bar = page.locator("#stage-mechanics-bar")
            bomb = quick.get_by_role("button", name="幽暗炸弹溅射", exact=False)
            expect(bomb).to_have_attribute("aria-pressed","true")
            expect(stage_bar).to_contain_text("幽暗炸弹溅射")
            quick.get_by_role("button",name="关闭机制").click()
            expect(layer).not_to_be_checked()
            expect(stage_bar).to_be_hidden()
            expect(page.locator("#mech-active")).to_be_empty()
            page.wait_for_function("() => document.querySelector('#arena').mechanicLabels.length === 0")
            quick.get_by_role("button",name="开启机制").click()
            expect(layer).to_be_checked()
            page.wait_for_function(labels)
            stage_bar.get_by_role("button",name="关闭 幽暗炸弹溅射").click()
            expect(stage_bar).to_be_hidden()
            expect(bomb).to_have_attribute("aria-pressed","false")
            expect(items).to_have_count(0)
            expect(page.locator("#mechanic-strip")).to_be_hidden()
            quick.get_by_role("button",name="全部", exact=True).click()
            expect(bomb).to_have_attribute("aria-pressed","true")
            expect(page.locator("#mech-rule")).to_have_value("")
            quick.get_by_role("button",name="仅异常").click()
            expect(page.locator("#mech-status")).to_have_value("abnormal")
            expect(page.locator('#mech-list [data-status="pass"]')).to_have_count(0)
            bomb.click()
            expect(items).to_have_count(0)
            expect(page.locator('#mechanic-strip [data-rule-id="shadow_bomb_splash"]')).to_have_count(0)
            page.locator("#mech-rule").select_option("shadow_bomb_splash")
            expect(bomb).to_have_attribute("aria-pressed","true")
            expect(items).to_have_count(2)
            self.assertEqual(errors, [])


class BossReviewBrowserTests(StaticLiveServerTestCase):
    @classmethod
    def _make_connections_override(cls):
        return {}

    def test_mechanics_mode_tabs_and_failure_shortcut(self):
        import re
        from playwright.sync_api import expect, sync_playwright

        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(COMBAT_LOG_ROOT=root/"hot", COMBAT_LOG_COLD_ROOT=root/"cold"))
        user = get_user_model().objects.create_user(username="机制标签验收")
        raw = altar_mechanics_fixture()
        report = archive.create(user, "机制标签.txt", len(raw))
        archive.put_part(user, report.pk, 0, raw)
        with patch.object(archive, "launch", side_effect=archive.collect):
            archive.enqueue(user, report.pk)
        self.client.force_login(user)
        url = self.live_server_url + reverse("combat_analysis", args=[report.pk]) + "?fight=1"
        with sync_playwright() as pw, pw.chromium.launch(channel="msedge") as browser:
            page = browser.new_page(viewport={"width":1440,"height":1000})
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.live_server_url) else route.abort())
            page.context.add_cookies([{"url":self.live_server_url,"name":"sessionid",
                                       "value":self.client.cookies["sessionid"].value}])
            page.goto(url)
            tabs = page.get_by_role("navigation", name="分析模式")
            stats = tabs.get_by_role("link", name="数据统计")
            mechanics = tabs.get_by_role("link", name="机制检查", exact=False)
            sidebar = page.get_by_role("navigation", name="分析视图", exact=True)
            expect(stats).to_have_attribute("aria-current","page")
            expect(sidebar.get_by_text("角色剖析")).to_be_visible()
            expect(sidebar.get_by_role("link", name="机制检查")).to_have_count(0)
            mechanics.click()
            expect(mechanics).to_have_attribute("aria-current","page")
            expect(sidebar).to_have_count(0)
            work = page.locator(".mechanics-view")
            panel = work.locator(".mechanic-panel")
            self.assertAlmostEqual(panel.bounding_box()["width"],work.bounding_box()["width"],delta=1)
            failure = page.locator("#mechanic-shadow_bomb_splash")
            expect(failure).to_have_attribute("data-status","fail")
            expect(failure).to_have_css("border-inline-start-width","4px")
            expect(failure.locator(".mechanic-evidence")).to_have_attribute("open","")
            expect(failure.locator(".mechanic-advice")).to_contain_text("15 码")
            page.locator('.mechanic-index a[href="#mechanic-shadow_bomb_splash"]').click()
            expect(failure).to_be_focused()
            expect(failure.locator(".mechanic-focus a")).to_have_attribute("href", re.compile("t=10000&"))
            page.locator(".mechanic-totals").get_by_role("link", name="失误项", exact=False).click()
            expect(page.locator('.mechanic-card:not([data-status="fail"])')).to_have_count(0)
            expect(failure).to_be_visible()
            page.set_viewport_size({"width":390,"height":820})
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"),391)
            expect(page.locator(".mechanic-picker select")).to_be_visible()
            page.locator(".mechanic-toggle").click()
            expect(page.locator(".mechanic-totals")).to_be_visible()
            stats.click()
            expect(stats).to_have_attribute("aria-current","page")
            expect(sidebar.get_by_text("角色剖析")).to_be_attached()
            self.assertNotIn("mechanic_status",page.url)

    def test_player_sidebar_and_navigation_recover_from_failed_requests(self):
        from urllib.parse import parse_qs, urlsplit

        from playwright.sync_api import expect, sync_playwright

        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(COMBAT_LOG_ROOT=root/"hot", COMBAT_LOG_COLD_ROOT=root/"cold"))
        user = get_user_model().objects.create_user(username="导航恢复验收")
        raw = fixture()
        report = archive.create(user, "导航恢复.txt", len(raw))
        archive.put_part(user, report.pk, 0, raw)
        with patch.object(archive, "launch", side_effect=archive.collect):
            archive.enqueue(user, report.pk)
        self.client.force_login(user)
        path = reverse("combat_analysis", args=[report.pk])
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            try:
                page = browser.new_page(viewport={"width":1280,"height":820})
                page.context.add_cookies([{"url":self.live_server_url,"name":"sessionid",
                                           "value":self.client.cookies["sessionid"].value}])
                page.goto(self.live_server_url + path + "?fight=1&metric=damage&panel=table")
                rail = page.get_by_role("navigation", name="分析视图")
                player = rail.get_by_role("link", name="玩家详情", exact=True)
                casts = rail.get_by_role("link", name="施法序列", exact=True)
                damage = rail.get_by_role("link", name=analysis.METRICS["damage"], exact=True)
                heal = rail.get_by_role("link", name=analysis.METRICS["heal"], exact=True)
                notice = page.locator(".query-notice")
                explorer = page.locator("#explorer")
                expect(notice).to_be_hidden()
                for link, glyph in ((player, "player"), (casts, "cast-sequence")):
                    expect(link.locator("svg.icon")).to_have_attribute("aria-hidden", "true")
                    self.assertTrue(link.locator("svg use").get_attribute("href").endswith("#" + glyph))
                    for prop in ("font-size", "line-height", "padding"):
                        self.assertEqual(link.evaluate("(el, key) => getComputedStyle(el)[key]", prop),
                                         damage.evaluate("(el, key) => getComputedStyle(el)[key]", prop))
                    expect(link.locator("svg.icon")).to_have_css("width", "15px")
                page.set_viewport_size({"width":390,"height":820})
                rail.locator(".metric-toggle").click()
                title = rail.get_by_role("heading", name="角色剖析")
                expect(title).to_be_visible()
                expect(title).to_have_css("grid-column", "1 / -1")
                expect(player).to_be_visible()
                expect(casts).to_be_visible()
                page.set_viewport_size({"width":1280,"height":820})

                player_failure = "status"

                def route_request(route):
                    request = route.request
                    query = parse_qs(urlsplit(request.url).query)
                    if (request.resource_type == "fetch" and request.headers.get("x-combat-navigation") != "continue"
                            and query.get("panel") == ["player"]):
                        if player_failure == "status":
                            return route.fulfill(status=500, content_type="application/json", body="无效响应")
                        if player_failure == "network":
                            return route.abort("connectionfailed")
                    route.continue_()

                page.route(lambda url: urlsplit(url).path == path, route_request)
                player.click()
                expect(notice).to_contain_text("无法更新视图，请重试。")
                expect(notice).to_be_visible()
                expect(explorer).not_to_have_attribute("aria-busy", "true")
                expect(page.locator("#combat-pending")).to_be_hidden()
                notice.get_by_role("button", name="关闭").click()
                expect(notice).to_be_hidden()
                player.click()
                expect(notice).to_be_visible()
                page.keyboard.press("Escape")
                expect(notice).to_be_hidden()
                player.click()
                expect(notice).to_be_visible()
                self.assertEqual(urlsplit(damage.get_attribute("href")).query, urlsplit(page.url).query)
                with page.expect_request(lambda request: "refresh=1" in request.url and "metric=damage" in request.url):
                    damage.click()
                expect(notice).to_be_hidden()
                expect(explorer).not_to_have_attribute("aria-busy", "true")
                player_failure = "network"
                player.click()
                expect(notice).to_contain_text("连接失败")
                expect(notice).to_be_visible()
                heal.click()
                expect(heal).to_have_attribute("aria-current", "true")
                expect(notice).to_be_hidden()
                player_failure = "status"
                player.click()
                expect(notice).to_be_visible()
                player_failure = None
                notice.get_by_role("button", name="重试").click()
                expect(page.get_by_role("heading", name="参战玩家列表（1 人）")).to_be_visible()
                expect(player).to_have_attribute("aria-current", "true")
                expect(notice).to_be_hidden()
                expect(explorer).not_to_have_attribute("aria-busy", "true")

                page.goto(self.live_server_url + path + "?fight=1&metric=damage&panel=table")
                player_failure = "status"
                player.click()
                expect(notice).to_be_visible()
                with page.expect_request(lambda request: request.is_navigation_request() and "panel=player" in request.url):
                    notice.get_by_role("button", name="重试").click()
                expect(page.get_by_role("heading", name="参战玩家列表（1 人）")).to_be_visible()
                expect(notice).to_be_hidden()
            finally:
                browser.close()

    def test_player_panels_keep_navigation_and_reuse_session_fragments(self):
        from playwright.sync_api import expect, sync_playwright

        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(COMBAT_LOG_ROOT=root/"hot", COMBAT_LOG_COLD_ROOT=root/"cold"))
        user = get_user_model().objects.create_user(username="玩家工作台验收")
        version = WowTalentVersion.objects.create(key="combat-browser-tree", current_build="12.1.0", branch="retail")
        for n, tree in enumerate(("class", "hero", "spec"), 1):
            WowTalentNodeMetadata.objects.create(talent_version=version, class_name="Mage", spec_name="Fire",
                tree_type=tree, node_id=800+n, talent_id=700+n, row=1, column=1, name_zh=f"实战天赋{n}",
                source="db2", db2_subtree_id=10 if tree == "hero" else 0)
        rows = replay_wave_fixture().splitlines(keepends=True)
        info = b"9/1/2026 18:00:01.500+8  COMBATANT_INFO,Player-1,0,63,[(701,801,1),(702,802,1),(703,803,1)]\r\n"
        raw = b"".join([*rows[:2], info, *rows[2:]])
        report = archive.create(user, "玩家工作台.txt", len(raw))
        archive.put_part(user, report.pk, 0, raw)
        with patch.object(archive, "launch", side_effect=archive.collect):
            archive.enqueue(user, report.pk)
        self.client.force_login(user)
        path = reverse("combat_analysis", args=[report.pk])
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            try:
                page = browser.new_page(viewport={"width":1280,"height":820})
                page.context.add_cookies([{"url":self.live_server_url,"name":"sessionid",
                                           "value":self.client.cookies["sessionid"].value}])
                page.goto(self.live_server_url + path + "?fight=1&source=Player-1")
                rail = page.get_by_role("navigation", name="分析视图")
                expect(rail.get_by_role("link", name="玩家详情")).to_be_visible()
                loads = []
                page.on("request", lambda req: loads.append(req.url) if req.resource_type == "fetch"
                        and path in req.url and "X-Combat-View".lower() not in req.headers else None)
                rail.get_by_role("link", name="玩家详情").click()
                roster = page.locator("section.player-roster")
                expect(roster.get_by_role("heading", name="参战玩家列表（2 人）")).to_be_visible()
                expect(roster).to_be_visible()
                expect(page.get_by_role("heading", name="本场实战")).to_have_count(0)
                first = roster.get_by_role("link", name="查看详情 · 甲")
                second = roster.get_by_role("link", name="查看详情 · 乙")
                with page.expect_request(lambda req: req.headers.get("x-combat-view") == "player-detail"):
                    first.click()
                expect(page.get_by_role("heading", name="本场实战")).to_be_visible()
                stage = page.locator(".talent-stage-scale-wrapper")
                expect(stage.locator(".talent-panel")).to_have_count(3)
                page.wait_for_function("parseFloat(document.querySelector('.talent-stage-scale-wrapper')?.style.height) > 0")
                expect(first).to_have_attribute("aria-current", "true")
                roster.get_by_role("cell", name="乙", exact=True).click()
                expect(second).to_have_attribute("aria-current", "true")
                self.assertIn("actor=Player-2", page.url)
                casts_tab = rail.get_by_role("link", name="施法序列", exact=True)
                casts_tab.click()
                expect(roster).to_be_visible()
                expect(page.get_by_text("点击上方任意玩家加载其施法序列")).to_be_visible()
                cast_link = roster.get_by_role("link", name="查看施法 · 乙")
                with page.expect_request(lambda req: req.headers.get("x-combat-view") == "player-detail"):
                    cast_link.click()
                expect(page.get_by_role("heading", name="施法序列", exact=True)).to_be_visible()
                expect(cast_link).to_have_attribute("aria-current", "true")
                captured = len(loads)
                page.go_back()
                expect(page.get_by_role("heading", name="本场实战")).to_be_visible()
                expect(second).to_have_attribute("aria-current", "true")
                page.go_forward()
                expect(page.get_by_role("heading", name="施法序列", exact=True)).to_be_visible()
                self.assertEqual(len(loads), captured)
                rail.get_by_role("link", name=analysis.METRICS["damage"], exact=True).click()
                expect(page.get_by_role("heading", name="贡献明细")).to_be_visible()
                self.assertEqual(len(loads), captured)
                page.go_back()
                expect(page.get_by_role("heading", name="施法序列", exact=True)).to_be_visible()
                with page.expect_request(lambda req: path in req.url and "refresh=1" in req.url):
                    page.get_by_role("button", name="应用施法筛选").click()
            finally:
                browser.close()

    def test_library_delete_confirmation_and_dungeon_sidebar(self):
        from playwright.sync_api import expect, sync_playwright

        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(COMBAT_LOG_ROOT=root/"hot", COMBAT_LOG_COLD_ROOT=root/"cold"))
        user = get_user_model().objects.create_user(username="目录验收")
        reports = []
        for day, level in ((1,10), (2,14)):
            raw = fixture(day).replace(b",10,[", f",{level},[".encode()).replace(b",1,10,29000", f",1,{level},29000".encode())
            report = archive.create(user, f"目录验收{day}.txt", len(raw))
            archive.put_part(user, report.pk, 0, raw)
            with patch.object(archive, "launch", side_effect=archive.collect):
                archive.enqueue(user, report.pk)
            reports.append(report)
        self.client.force_login(user)
        directory = reverse("combat_battles") + "?" + "&".join(f"log={r.pk}" for r in reports)
        library = reverse("combat_logs") + "?source=uploads"
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            try:
                page = browser.new_page(viewport={"width":1280,"height":820})
                page.context.add_cookies([{"url":self.live_server_url,"name":"sessionid",
                                           "value":self.client.cookies["sessionid"].value}])
                page.goto(self.live_server_url + directory)
                boss = page.locator(".picker-comparisons [data-focus]")
                expect(boss).to_be_visible()
                starting_url = page.url
                key = boss.get_attribute("data-focus")
                boss.click()
                self.assertTrue(page.url.startswith(starting_url + "&focus="))
                panel = page.locator(f"#panel-{key}")
                expect(panel.locator(".picker-level")).to_have_text(["+10", "+14"])
                expect(panel.get_by_role("link", name="进入首领横向对比")).to_be_visible()
                page.go_back()
                expect(panel).to_be_hidden()
                page.set_viewport_size({"width":390,"height":820})
                page.locator(".picker-select select").select_option(key)
                expect(panel).to_be_visible()
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 391)
                panel.get_by_role("link", name="进入首领横向对比").click()
                expect(page.get_by_role("heading", name="对照场次")).to_be_visible()
                report_row = page.get_by_role("row").filter(has_text="目录验收2")
                single = report_row.get_by_role("link", name="单场分析")
                expect(single).to_be_visible()
                self.assertIn(f"sample={reports[1].pk}", single.get_attribute("href"))

                page.goto(self.live_server_url + library)
                remove = page.get_by_role("button", name="删除 目录验收1.txt")
                message = []
                def cancel(dialog):
                    message.append(dialog.message)
                    dialog.dismiss()
                page.once("dialog", cancel)
                remove.click()
                self.assertIn("同时删除服务器上的原始归档与索引文件", message[0])
                expect(remove).to_be_visible()
                page.once("dialog", lambda dialog: dialog.accept())
                remove.click()
                expect(remove).to_have_count(0)
                expect(page).to_have_url(self.live_server_url + library)
                expect(page.get_by_role("button", name="删除 目录验收2.txt")).to_be_visible()
                self.assertFalse(archive.directory(reports[0], create=False).exists())
            finally:
                browser.close()

    def test_replay_map_panels_wave_following_and_review_timeline(self):
        from playwright.sync_api import expect, sync_playwright

        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(COMBAT_LOG_ROOT=root/"hot", COMBAT_LOG_COLD_ROOT=root/"cold"))
        user = get_user_model().objects.create_user(username="回放交互验收")
        raw = replay_wave_fixture()
        report = archive.create(user, "回放交互.txt", len(raw))
        archive.put_part(user, report.pk, 0, raw)
        with patch.object(archive, "launch", side_effect=archive.collect):
            archive.enqueue(user, report.pk)
        self.client.force_login(user)
        path = reverse("combat_replay", args=[report.pk, 1])
        replay = self.client.get(path).context["replay"]
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            try:
                page = browser.new_page(viewport={"width":1440,"height":1000}, device_scale_factor=1.25)
                page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.live_server_url) else route.abort())
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.context.add_cookies([{"url":self.live_server_url, "name":"sessionid",
                                           "value":self.client.cookies["sessionid"].value}])
                page.add_init_script("""{
                    const arc = CanvasRenderingContext2D.prototype.arc;
                    CanvasRenderingContext2D.prototype.arc = function(x,y,r,...rest) {
                        if (this.canvas.id === 'arena' && r === 10) this.canvas.playerX = x;
                        return arc.call(this,x,y,r,...rest);
                    };
                }""")
                page.goto(self.live_server_url + path + "?t=8000&background=grid")
                canvas = page.locator("#arena")
                expect(canvas).to_be_visible()
                page.wait_for_function("document.querySelector('#arena').playerX > 0")
                canvas.scroll_into_view_if_needed()
                bounds = canvas.bounding_box()
                self.assertAlmostEqual(bounds["height"], 660, delta=1)
                self.assertAlmostEqual(canvas.evaluate("c => c.playerX"), bounds["width"]/2, delta=2)
                self.assertGreater(bounds["width"], 0.7*page.locator(".replay-layout").bounding_box()["width"])
                x, y = bounds["x"]+bounds["width"]/2+100, bounds["y"]+150
                before_scroll = page.evaluate("window.scrollY")
                page.mouse.move(x,y)
                page.mouse.wheel(0,-150)
                expect(page.locator("#zoom")).to_have_value("custom")
                ratio = float(page.locator("#zoom-custom").text_content().split()[1].rstrip("×"))
                self.assertGreater(ratio, 1)
                focused_x = bounds["width"]/2 - 100*(ratio-1)
                self.assertAlmostEqual(canvas.evaluate("c => c.playerX"), focused_x, delta=2)
                self.assertEqual(page.evaluate("window.scrollY"), before_scroll)
                page.mouse.move(x,y)
                page.mouse.down()
                page.mouse.move(x+40,y+20)
                page.mouse.up()
                self.assertAlmostEqual(canvas.evaluate("c => c.playerX"), focused_x+40, delta=3)
                page.locator("#zoom-in").click()
                expect(page.locator("#zoom")).to_have_value("custom")
                canvas.dispatch_event("wheel", {"deltaY":10000,"clientX":x,"clientY":y})
                expect(page.locator("#zoom-custom")).to_have_text("自定义 0.5×")
                canvas.dispatch_event("wheel", {"deltaY":-10000,"clientX":x,"clientY":y})
                expect(page.locator("#zoom-custom")).to_have_text("自定义 16×")
                page.locator("#focus-players").click()
                expect(page.locator("#zoom")).to_have_value("battle")
                page.locator("#aside-toggle").click()
                expect(page.locator("#replay-aside")).to_be_hidden()
                self.assertGreater(canvas.bounding_box()["width"], bounds["width"]+300)
                page.locator("#aside-toggle").click()
                expect(page.locator("#replay-aside")).to_be_visible()

                meter = page.locator(".damage-meter")
                meter.scroll_into_view_if_needed()
                handle = page.locator("#meter-title").bounding_box()
                page.mouse.move(handle["x"]+3,handle["y"]+4)
                page.mouse.down()
                page.mouse.move(0,0)
                page.mouse.up()
                page.wait_for_function("document.querySelector('.damage-meter').offsetLeft === 0")
                page.locator("#aside-toggle").click()
                meter.scroll_into_view_if_needed()
                handle = page.locator("#meter-title").bounding_box()
                page.mouse.move(handle["x"]+3,handle["y"]+4)
                page.mouse.down()
                page.mouse.move(1439,handle["y"]+30)
                page.mouse.up()
                page.set_viewport_size({"width":390,"height":820})
                page.wait_for_function("""() => {
                    const meter = document.querySelector('.damage-meter');
                    return meter.offsetLeft + meter.offsetWidth <= meter.offsetParent.clientWidth + 1 &&
                        meter.offsetTop + meter.offsetHeight <= meter.offsetParent.clientHeight + 1;
                }""")
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 391)
                page.set_viewport_size({"width":1440,"height":1000})
                page.locator("#aside-toggle").click()

                roster = page.locator("#activity-players label:visible")
                expect(roster).to_have_count(2)
                page.locator("#meter-pull").click()
                expect(roster).to_contain_text(["甲"])
                last_wave = replay["pulls"][-1]
                page.locator("#replay-wave").select_option(str(last_wave["id"]))
                expect(roster).to_contain_text(["乙"])
                expect(roster).to_have_count(1)
                expect(page.locator("#activity-count")).to_contain_text(last_wave["label"])
                page.locator("#replay-wave-jump").click()
                expect(page.locator("#clock")).to_have_value(str(last_wave["t"]))
                page.locator("#replay-wave").select_option("all")
                expect(roster).to_have_count(2)

                axis = page.locator("#cast-scroll")
                follow = page.locator("#cast-follow")
                page.locator("#activity-all").click()
                axis.evaluate("el => {el.scrollTop = 37.5}")
                page.wait_for_function("document.querySelector('#cast-scroll').scrollTop > 250")
                expect(follow).to_have_attribute("aria-pressed","true")
                axis.press("PageUp")
                expect(follow).to_have_text("回到当前时间")
                follow.click()
                expect(follow).to_have_attribute("aria-pressed","true")
                scroll_top = axis.evaluate("el => el.scrollTop")
                self.assertGreater(scroll_top, 250)
                page.locator("#play").click()
                page.wait_for_function("top => document.querySelector('#cast-scroll').scrollTop > top + 10", arg=scroll_top)
                expect(follow).to_have_attribute("aria-pressed","true")
                page.locator("#play").click()
                page.locator("#clock").fill("8000")
                page.get_by_role("tab", name="战斗事件").click()
                page.locator("#recent-kind").select_option("HEAL")
                card = page.locator("#event-list .replay-event-card").first
                expect(card).to_contain_text("0:07.000")
                expect(card.locator(".combat-event-badge")).to_have_text("治疗")
                expect(card.get_by_role("link",name="查看原文",exact=False)).to_be_visible()
                card.get_by_role("button",name="跳转回放",exact=False).click()
                expect(page.locator("#clock")).to_have_value("7000")
                page.get_by_text("查找全场事件",exact=True).click()
                page.locator("#event-kind").select_option("UNIT_DIED")
                expect(page.locator("#found-events .combat-event-badge")).to_have_text("死亡")

                death = replay["deaths"][0]
                page.goto(self.live_server_url + reverse("combat_review", args=[report.pk, 1, "death", death["line"]]))
                expect(page.get_by_role("heading",name="死亡前十秒")).to_be_visible()
                expect(page.locator("#review-damage-total")).to_have_text("80")
                expect(page.locator("#review-heal-total")).to_have_text("75")
                expect(page.locator("tr.combat-event-death")).to_contain_text("死亡")
                page.goto(self.live_server_url + reverse("combat_review", args=[report.pk, 1, "mechanic", 22]))
                expect(page.get_by_role("heading",name="读条机会")).to_be_visible()
                expect(page.locator("#review-event-total")).to_have_text("2")
                expect(page.locator(".review-timeline .combat-event-badge")).to_have_text(["完成","打断"])
                self.assertFalse(errors)
            finally:
                browser.close()

    def test_replay_fits_floor_and_shares_slow_speed(self):
        from datetime import datetime, timezone
        from io import BytesIO
        from urllib.parse import parse_qs, urlsplit

        from PIL import Image
        from playwright.sync_api import expect, sync_playwright

        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(COMBAT_LOG_ROOT=root/"hot", COMBAT_LOG_COLD_ROOT=root/"cold"))
        user = get_user_model().objects.create_user(username="整层地图与慢放")
        raw = replay_wave_fixture().replace(
            '"地城",55,'.encode(), '"地城",3086,'.encode(),
        ).replace(b"CHALLENGE_MODE_END,55,", b"CHALLENGE_MODE_END,3086,").replace(
            'ENCOUNTER_START,42,"团本首领",8,5,55'.encode(), 'ENCOUNTER_START,42,"团本首领",8,5,3086'.encode(),
        ).replace(
            b",101.0,55.0,2201,", b",860.0,-1440.0,2698,",
        )
        report = archive.create(user, "齿轮堡回放.txt", len(raw))
        archive.put_part(user, report.pk, 0, raw)
        with patch.object(archive, "launch", side_effect=archive.collect):
            archive.enqueue(user, report.pk)
        self.client.force_login(user)
        path = reverse("combat_replay", args=[report.pk, 1])
        replay = self.client.get(path).context["replay"]
        self.assertGreater(replay["duration"], 4000)
        floor, = replay["maps"]
        self.assertEqual((floor["id"], floor["terrain"]["name"]), (2698, "齿轮堡"))
        art = floor["terrain"]["url"]
        tile = BytesIO()
        Image.new("RGB", (16, 16), "#396177").save(tile, "WEBP")

        with sync_playwright() as pw, pw.chromium.launch(channel="msedge") as browser:
            for width, scheme in ((1440, "light"), (390, "dark")):
                with self.subTest(width=width):
                    page = browser.new_page(viewport={"width": width, "height": 900}, color_scheme=scheme)
                    try:
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.context.add_cookies([{"url": self.live_server_url, "name": "sessionid",
                                                   "value": self.client.cookies["sessionid"].value}])
                        page.route("**/*", lambda route: route.continue_()
                                   if route.request.url.startswith(self.live_server_url) else route.abort())
                        page.route(self.live_server_url + art, lambda route: route.fulfill(
                            content_type="image/webp", body=tile.getvalue(),
                        ))
                        page.add_init_script("""{
                            const drawImage = CanvasRenderingContext2D.prototype.drawImage;
                            CanvasRenderingContext2D.prototype.drawImage = function(image, ...args) {
                                if (this.canvas.id === 'arena' && image.src?.endsWith('/2225/')) {
                                    const {a, d, e, f} = this.getTransform();
                                    this.canvas.floorRect = [e, f, a, d];
                                }
                                return drawImage.call(this, image, ...args);
                            };
                        }""")
                        page.clock.install()
                        page.goto(self.live_server_url + path + "?t=8000")
                        canvas = page.locator("#arena")
                        moment = page.locator("#moment")
                        expect(page.locator("#zoom")).to_have_value("battle")
                        expect(page.locator("#map-reading")).to_contain_text("客户端 底图")
                        for _ in range(24):
                            page.locator("#zoom-out").click()
                            if "zoomFit=1" in moment.get_attribute("href"):
                                break

                        def assert_full_floor():
                            x, y, w, h = canvas.evaluate("canvas => canvas.floorRect")
                            self.assertGreater(w, 0)
                            self.assertGreater(h, 0)
                            self.assertGreaterEqual(x, 0)
                            self.assertGreaterEqual(y, 0)
                            self.assertAlmostEqual(2*x+w, canvas.evaluate("canvas => canvas.width"), delta=1)
                            self.assertAlmostEqual(2*y+h, canvas.evaluate("canvas => canvas.height"), delta=1)

                        initial_link = parse_qs(urlsplit(moment.get_attribute("href")).query)
                        self.assertLess(float(initial_link["zoom"][0]), .5)
                        self.assertEqual(initial_link["zoomFit"], ["1"])
                        assert_full_floor()
                        page.locator("#focus-players").click()
                        canvas.dispatch_event("wheel", {"deltaY": 10000, "clientX": 40, "clientY": 30})
                        assert_full_floor()

                        quick = page.locator("#slow-toggle")
                        speed = page.locator("#speed")
                        quick.click()
                        expect(speed).to_have_value("0.5")
                        expect(quick).to_have_attribute("aria-pressed", "true")
                        quick.click()
                        expect(speed).to_have_value("1")
                        expect(quick).to_have_attribute("aria-pressed", "false")
                        speed.select_option("0.25")
                        clock = page.locator("#clock")
                        clock.fill("0")
                        expect(page.locator("#load-state")).to_have_text("")
                        start = int(clock.input_value())
                        page.locator("#play").click()
                        page.clock.run_for(2000)
                        elapsed = int(clock.input_value()) - start
                        self.assertTrue(470 <= elapsed <= 550, elapsed)
                        page.locator("#play").click()

                        link = moment.get_attribute("href")
                        zoom_label = page.locator("#zoom-custom").text_content()
                        self.assertEqual(parse_qs(urlsplit(link).query)["speed"], ["0.25"])
                        page.goto(link)
                        expect(speed).to_have_value("0.25")
                        expect(page.locator("#zoom")).to_have_value("custom")
                        expect(page.locator("#zoom-custom")).to_have_text(zoom_label)
                        expect(page.locator("#map-reading")).to_contain_text("客户端 底图")
                        assert_full_floor()
                        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width+1)
                        page.goto(self.live_server_url + path + "?speed=.5")
                        expect(speed).to_have_value("0.5")
                        expect(quick).to_have_attribute("aria-pressed", "true")
                        speed.select_option("4")
                        expect(speed).to_have_value("4")
                        self.assertEqual(parse_qs(urlsplit(moment.get_attribute("href")).query)["speed"], ["4"])
                        # 模拟一次长帧，4 倍速不能一步跳过 640 毫秒，随后仍须追上播放进度。
                        clock.fill("0")
                        expect(page.locator("#load-state")).to_have_text("")
                        now = page.evaluate("Date.now()") / 1000
                        page.clock.pause_at(datetime.fromtimestamp(now + 1, timezone.utc))
                        page.locator("#play").click()
                        page.clock.fast_forward(160)
                        self.assertEqual(int(clock.input_value()), 133)
                        page.clock.run_for(840)
                        self.assertAlmostEqual(int(clock.input_value()), 4000, delta=65)
                        page.locator("#play").click()
                        self.assertFalse(errors)
                    finally:
                        page.close()

    def test_replay_exports_downloadable_video_and_cancels(self):
        import json
        import re
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from io import BytesIO
        from threading import Thread

        from PIL import Image
        from playwright.sync_api import expect, sync_playwright

        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(COMBAT_LOG_ROOT=root/"hot", COMBAT_LOG_COLD_ROOT=root/"cold"))
        user = get_user_model().objects.create_user(username="回放视频导出")
        raw = replay_wave_fixture().replace(
            '"地城",55,'.encode(), '"地城",3086,'.encode(),
        ).replace(b"18:00:30.000+8  CHALLENGE_MODE_END,55,1,10,29000",
                  b"18:04:30.000+8  CHALLENGE_MODE_END,3086,1,10,269000").replace(
            'ENCOUNTER_START,42,"团本首领",8,5,55'.encode(), 'ENCOUNTER_START,42,"团本首领",8,5,3086'.encode(),
        ).replace(
            b",101.0,55.0,2201,", b",860.0,-1440.0,2698,",
        )
        report = archive.create(user, "齿轮堡导出.txt", len(raw))
        archive.put_part(user, report.pk, 0, raw)
        with patch.object(archive, "launch", side_effect=archive.collect):
            archive.enqueue(user, report.pk)
        self.client.force_login(user)
        path = reverse("combat_replay", args=[report.pk, 1])
        response = self.client.get(path)
        replay = response.context["replay"]
        self.assertGreater(replay["duration"], 180000)
        floor, = replay["maps"]
        terrain = floor["terrain"]
        art = terrain["url"]
        tile = BytesIO()
        Image.new("RGB", (16,16), "#396177").save(tile, "WEBP")
        pixels = tile.getvalue()

        class AssetHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type","image/webp")
                self.send_header("Cache-Control","no-store")
                self.end_headers()
                self.wfile.write(pixels)

            def log_message(self, *args):
                return

        # 必须走真实二源 HTTP。Playwright 的 fulfill 会绕过这一图片请求的 CORS 校验。
        asset_server = ThreadingHTTPServer(("127.0.0.1",0),AssetHandler)
        self.addCleanup(asset_server.server_close)
        asset_thread = Thread(target=asset_server.serve_forever,daemon=True)
        asset_thread.start()
        self.addCleanup(asset_thread.join)
        self.addCleanup(asset_server.shutdown)
        asset_origin = f"http://127.0.0.1:{asset_server.server_port}"
        asset_prefix = asset_origin+"/task062-cors/"
        bad_icon, bad_atlas = asset_prefix+"spec.webp", asset_prefix+"atlas.webp"
        terrain.update(url=bad_atlas, nativeUrl=art)
        next(actor for actor in replay["actors"] if actor["family"] == "Player")["spec_icon"] = bad_icon
        html, replacements = re.subn(
            r'(<script id="replay-data" type="application/json">).*?(</script>)',
            lambda match: match[1]+json.dumps(replay)+match[2], response.content.decode(), flags=re.S,
        )
        self.assertEqual(replacements,1)
        image_policy = response.headers.get("Content-Security-Policy","img-src 'self' https://oss.wowdaily.cn data: blob:")

        with sync_playwright() as pw, pw.chromium.launch(channel="msedge") as browser:
            for width, scheme in ((1440,"light"),(390,"dark")):
                with self.subTest(width=width):
                    page = browser.new_page(viewport={"width":width,"height":844}, color_scheme=scheme)
                    try:
                        errors, console_errors = [], []
                        page.on("pageerror", lambda error: errors.append(str(error)))

                        def console(message):
                            if message.type != "error":
                                return
                            if (asset_prefix not in message.text
                                  and asset_prefix not in (message.location.get("url") or "")
                                  and message.text != "Failed to load resource: net::ERR_FAILED"):
                                console_errors.append(message.text)

                        def external(route):
                            if route.request.url.startswith((self.live_server_url,asset_prefix)):
                                route.continue_()
                            else:
                                route.fulfill(status=200, body="")

                        page.on("console", console)
                        page.context.add_cookies([{"url":self.live_server_url,"name":"sessionid",
                                                   "value":self.client.cookies["sessionid"].value}])
                        page.route("**/*",external)
                        page.route(self.live_server_url+art, lambda route: route.fulfill(
                            content_type="image/webp", body=pixels,
                        ))
                        page.route(self.live_server_url+path+"?t=8000", lambda route: route.fulfill(
                            content_type="text/html; charset=utf-8", body=html, headers={
                                "Content-Security-Policy":image_policy+" "+asset_origin,
                            },
                        ))
                        page.add_init_script("""{
                            const prefix = """+json.dumps(asset_prefix)+""";
                            let original;
                            Object.defineProperty(window,'publishedImageUrl',{
                                set: fn => { original = fn; },
                                get: () => url => url?.startsWith(prefix) ? url : original?.(url)
                            });
                        }""")
                        page.add_init_script(r"""{
                            // 保留没有 WebCodecs 时的实时录制、取消和跨域回退覆盖。
                            delete window.VideoEncoder;
                            window.replayCapture = {tracks:[],images:[],rejected:[],fallback:false};
                            const src = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype,'src');
                            Object.defineProperty(HTMLImageElement.prototype,'src',{...src,set(url) {
                                if (this.crossOrigin === 'anonymous' && url.includes('/task062-cors/')) {
                                    this.addEventListener('error',() => replayCapture.rejected.push(url),{once:true});
                                }
                                src.set.call(this,url);
                            }});
                            const capture = HTMLCanvasElement.prototype.captureStream;
                            HTMLCanvasElement.prototype.captureStream = function(...args) {
                                const stream = capture.apply(this,args);
                                replayCapture.tracks.push({id:this.id,size:[this.width,this.height],fps:args[0],
                                    track:stream.getVideoTracks()[0]});
                                return stream;
                            };
                            const drawImage = CanvasRenderingContext2D.prototype.drawImage;
                            CanvasRenderingContext2D.prototype.drawImage = function(image,...args) {
                                if (!this.canvas.id && [960,1280].includes(this.canvas.width)) {
                                    const images = replayCapture.images;
                                    if (!images.includes(image.src)) images.push(image.src);
                                }
                                return drawImage.call(this,image,...args);
                            };
                            const fill = CanvasRenderingContext2D.prototype.fillText;
                            CanvasRenderingContext2D.prototype.fillText = function(value,...args) {
                                if (!this.canvas.id && [960,1280].includes(this.canvas.width) && /^\d+$/.test(value)) {
                                    replayCapture.fallback = true;
                                }
                                return fill.call(this,value,...args);
                            };
                        }""")
                        page.goto(self.live_server_url+path+"?t=8000")
                        expect(page.locator("#load-state")).to_have_text("")
                        dialog = page.locator("#export-dialog")
                        page.locator("#export-video").click()
                        expect(dialog).to_be_visible()
                        self.assertTrue(dialog.evaluate(
                            "(el) => el.getBoundingClientRect().left >= 0 && el.getBoundingClientRect().right <= innerWidth "
                            "&& el.scrollWidth <= el.clientWidth && document.documentElement.scrollWidth <= innerWidth"
                        ))
                        range_select = page.locator("#export-range")
                        speed = page.locator("#export-speed")
                        start_button = page.locator("#export-start-btn")
                        summary = page.locator("#export-summary")
                        expect(range_select).to_have_value("around30")
                        self.assertTrue(range_select.locator("option[value=loop]").evaluate("option => option.disabled"))
                        range_select.select_option("full")
                        expect(speed).to_have_value("1")
                        expect(summary).to_contain_text("视频时长 269 秒")
                        expect(start_button).to_be_enabled()
                        speed.select_option("0.25")
                        expect(start_button).to_be_enabled()
                        range_select.select_option("custom")
                        page.locator("#export-end").fill("270")
                        expect(start_button).to_be_disabled()
                        range_select.select_option("full")
                        expect(speed).to_have_value("0.25")
                        expect(start_button).to_be_enabled()
                        page.keyboard.press("Escape")
                        expect(dialog).not_to_be_visible()
                        page.locator("#loop-toggle").click()
                        page.locator("#export-video").click()
                        expect(range_select).to_have_value("loop")
                        expect(range_select.locator("option[value=loop]")).to_contain_text("00:")
                        range_select.select_option("custom")
                        page.locator("#export-start").fill("6")
                        page.locator("#export-end").fill("10")
                        speed.select_option("2")
                        expect(summary).to_contain_text("视频时长 2 秒")
                        expect(page.locator("#export-camera")).to_have_value("auto")
                        quality = page.locator("#export-quality")
                        expect(quality).to_have_value("compact")
                        expect(summary).to_contain_text("约 0.3 MB")
                        size, fps = [960,540], 40
                        if width == 390:
                            quality.select_option("hd")
                            expect(summary).to_contain_text("约 0.5 MB")
                            size, fps = [1280,720], 48
                        status = page.locator("#export-status")
                        start_button.click()
                        expect(status).to_contain_text("正在录制", timeout=12000)
                        expect(page.locator("#play")).to_have_text("播放")
                        playhead = page.locator("#clock").input_value()
                        page.locator("#export-cancel-btn").click()
                        expect(status).to_have_text("已取消导出。")
                        expect(page.locator("#export-result")).not_to_be_visible()
                        expect(start_button).to_be_enabled()
                        page.wait_for_function("replayCapture.tracks.every(({track}) => track.readyState === 'ended')")

                        with page.expect_download(timeout=20000) as saved:
                            start_button.click()
                            expect(status).to_contain_text("已生成", timeout=16000)
                        download = saved.value
                        name = download.suggested_filename
                        self.assertRegex(name, r"_00m06s-00m10s_2x\.(mp4|webm)$")
                        content = download.path().read_bytes()
                        self.assertGreater(len(content),1000)
                        if name.endswith(".mp4"):
                            self.assertEqual(content[4:8],b"ftyp")
                        else:
                            self.assertTrue(content.startswith(bytes.fromhex("1a45dfa3")))
                        expect(page.locator("#export-download")).to_be_visible()
                        expect(page.locator("#clock")).to_have_value(playhead)
                        rejected = page.evaluate("replayCapture.rejected")
                        self.assertTrue({bad_atlas,bad_icon} <= set(rejected),rejected)
                        self.assertEqual(page.evaluate("replayCapture.images"),[self.live_server_url+art])
                        self.assertTrue(page.evaluate("replayCapture.fallback"))
                        tracks = page.evaluate("replayCapture.tracks.map(({id,size,fps,track}) => [id,size,fps,track.readyState])")
                        self.assertGreaterEqual(len(tracks),2)
                        self.assertTrue(all(track == ["",size,fps,"ended"] for track in tracks),tracks)
                        playable = page.locator("#export-download").evaluate("""link => new Promise((resolve,reject) => {
                            const video = document.createElement('video');
                            video.muted = true;
                            const timer = setTimeout(() => reject(Error('播放下载的视频超时')),8000);
                            video.onended = () => {
                                clearTimeout(timer);
                                resolve({size:[video.videoWidth,video.videoHeight],duration:video.currentTime});
                            };
                            video.onerror = () => {
                                clearTimeout(timer);
                                reject(Error(video.error.message));
                            };
                            video.src = link.href;
                            video.play().catch(reject);
                        })""")
                        self.assertEqual(playable["size"],size)
                        self.assertGreater(playable["duration"],1.5)
                        if width == 1440:
                            self.assertLess(len(content)*8/playable["duration"],1_400_000)
                        with page.expect_download() as repeated:
                            start_button.click()
                        self.assertEqual(repeated.value.path().read_bytes(),content)
                        self.assertEqual(page.evaluate("replayCapture.tracks.length"),len(tracks))
                        blob_url = page.locator("#export-download").get_attribute("href")
                        page.locator("#export-close").click()
                        expect(dialog).not_to_be_visible()
                        self.assertFalse(errors,errors)
                        self.assertFalse(console_errors,console_errors)
                        self.assertFalse(page.evaluate("url => fetch(url).then(() => true, () => false)",blob_url))
                    finally:
                        page.close()

    def test_replay_camera_keeps_moving_units_in_view(self):
        from playwright.sync_api import expect, sync_playwright

        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(COMBAT_LOG_ROOT=root/"hot", COMBAT_LOG_COLD_ROOT=root/"cold"))
        user = get_user_model().objects.create_user(username="战斗回放自动跟焦")
        register_replay_unit_encounter()
        player = 'Player-1,"甲",0,0'
        boss = 'Creature-0-1-1-1-999111-A,"团本首领",0,0'
        add = 'Creature-0-1-1-1-999333-A,"卫士",0,0'
        events = [
            (0,"COMBAT_LOG_VERSION,22,ADVANCED_LOG_ENABLED,1,BUILD_VERSION,12.1.0,PROJECT_ID,1"),
            (1000,'ENCOUNTER_START,42,"团本首领",16,20'),
            (1005,f'SPELL_SUMMON,{boss},{add},87,"召唤",4'),
            (1050,f'SPELL_CAST_SUCCESS,{add},{player},88,"震击",4'),
        ]
        near = ((101,55),(103,58),(106,56))
        spread = ((255,152),(285,-65),(74,250))
        gathered = ((281,245),(283,248),(286,246))
        for t, positions in ((1100,near),(2200,spread),(3200,spread),(3900,gathered),(5500,gathered)):
            for offset,(target,(x,y)) in enumerate(zip((player,boss,add),positions)):
                source = boss if target == player else player
                guid = target.split(",",1)[0]
                coord = f"{guid},0,700,1000,0,0,0,0,0,0,3,60,100,0,{x},{y},2201,1.25,80"
                events.append((t+offset,
                    f'SPELL_DAMAGE,{source},{target},11,"位置采样",4,{coord},20,30,-1,4,0,0,0,nil,nil,nil,ST'))
        events.append((6500,'ENCOUNTER_END,42,"团本首领",16,20,1'))
        raw = "".join(f"9/1/2026 18:00:{t//1000:02}.{t%1000:03}+8  {event}\r\n"
                      for t,event in events).encode()
        report = archive.create(user,"自动跟焦.txt",len(raw))
        archive.put_part(user,report.pk,0,raw)
        with patch.object(archive,"launch",side_effect=archive.collect):
            archive.enqueue(user,report.pk)
        self.client.force_login(user)
        path = reverse("combat_replay",args=[report.pk,1])
        replay = self.client.get(path).context["replay"]
        self.assertEqual({a["name"] for a in replay["actors"] if a.get("is_boss")},{"团本首领"})
        self.assertEqual({a["name"] for a in replay["actors"] if a.get("is_boss_add")},{"卫士"})

        with sync_playwright() as pw, pw.chromium.launch(channel="msedge") as browser:
            page = browser.new_page(viewport={"width":1440,"height":1000})
            page.context.add_cookies([{"url":self.live_server_url,"name":"sessionid",
                                       "value":self.client.cookies["sessionid"].value}])
            page.route("**/*",lambda route: route.continue_()
                       if route.request.url.startswith(self.live_server_url) else route.abort())
            page.add_init_script("""{
                window.cameraAudit = {live:[],exported:[]};
                const proto = CanvasRenderingContext2D.prototype;
                const rect = proto.fillRect, arc = proto.arc, move = proto.moveTo;
                const begin = proto.beginPath, fill = proto.fill;
                proto.fillRect = function(x,y,w,h) {
                    if (x === 0 && y === 0 && this.fillStyle === '#16202c' &&
                        (this.canvas.id === 'arena' || this.canvas.width === 960)) {
                        this.markers = {w,h,units:{}};
                        (this.canvas.id === 'arena' ? cameraAudit.live : cameraAudit.exported).push(this.markers);
                    }
                    return rect.call(this,x,y,w,h);
                };
                proto.beginPath = function() {
                    this.markerPath = null;
                    return begin.call(this);
                };
                proto.arc = function(x,y,r,...rest) {
                    this.markerPath ||= {x,y,r};
                    return arc.call(this,x,y,r,...rest);
                };
                proto.moveTo = function(x,y) {
                    this.markerPath ||= {x,y};
                    return move.call(this,x,y);
                };
                proto.fill = function(...args) {
                    if (this.markers && this.markerPath) {
                        const {x,y,r} = this.markerPath;
                        const kind = {'#ef7b83':['boss',13],'#e8a75d':['add',8]}[this.fillStyle];
                        if (kind && r === undefined) this.markers.units[kind[0]] = [x,y+kind[1]];
                        if (r === 10) this.markers.units.player = [x,y];
                    }
                    return fill.apply(this,args);
                };
            }""")

            def assert_in_view(frames):
                names = {"player","boss","add"}
                self.assertGreater(len(frames),10)
                self.assertTrue(all(set(frame["units"]) == names for frame in frames),frames[:4])
                for frame in frames:
                    for x,y in frame["units"].values():
                        self.assertTrue(frame["w"]*.08-1 <= x <= frame["w"]*.92+1,frame)
                        self.assertTrue(frame["h"]*.08-1 <= y <= frame["h"]*.92+1,frame)
                add_positions = [frame["units"]["add"][0] for frame in frames]
                self.assertGreater(max(add_positions)-min(add_positions),70)

            page.goto(self.live_server_url+path+"?t=500&background=grid")
            expect(page.locator("#load-state")).to_have_text("")
            expect(page.locator("#zoom")).to_have_value("battle")
            expect(page.locator("#clock")).to_have_value("500")
            page.wait_for_function("Object.keys(cameraAudit.live.at(-1)?.units || {}).length === 3")
            page.evaluate("cameraAudit.live.length = 0")
            page.locator("#play").click()
            page.wait_for_function("Number(document.getElementById('clock').value) >= 3400")
            page.locator("#play").click()
            assert_in_view(page.evaluate("cameraAudit.live"))

            clock = page.locator("#clock")
            clock.fill("1500")
            broad = page.evaluate("cameraAudit.live.at(-1).units")
            boss_only = page.locator("#unit-legend-boss-only")
            boss_only.click()
            narrow = page.evaluate("cameraAudit.live.at(-1).units")
            self.assertEqual(set(narrow),{"player","boss"})
            self.assertGreater(abs(narrow["player"][0]-narrow["boss"][0]),
                               abs(broad["player"][0]-broad["boss"][0]))
            boss_only.click()
            clock.fill("500")
            canvas = page.locator("#arena")
            canvas.scroll_into_view_if_needed()
            page.locator("#zoom-in").click()
            page.locator("#zoom-in").click()
            bounds = canvas.bounding_box()
            x,y = bounds["x"]+bounds["width"]/2,bounds["y"]+bounds["height"]/2
            page.mouse.move(x,y)
            page.mouse.down()
            page.mouse.move(x+130,y+35,steps=5)
            page.mouse.up()
            expect(page.locator("#zoom")).to_have_value("custom")
            original = page.evaluate("cameraAudit.live.at(-1)")
            self.assertGreater(original["units"]["player"][0],original["w"]/2+80)

            def export(mode):
                page.locator("#export-video").click()
                camera = page.locator("#export-camera")
                expect(camera).to_have_value("auto")
                camera.select_option(mode)
                page.locator("#export-range").select_option("custom")
                page.locator("#export-start").fill("0.5")
                page.locator("#export-end").fill("4.5")
                page.locator("#export-speed").select_option("4")
                page.evaluate("cameraAudit.exported.length = 0")
                with page.expect_download(timeout=20000):
                    page.locator("#export-start-btn").click()
                    expect(page.locator("#export-status")).to_contain_text("已生成",timeout=16000)
                page.locator("#export-close").click()
                clock.dispatch_event("input")
                self.assertEqual(page.evaluate("cameraAudit.live.at(-1)"),original)
                return page.evaluate("cameraAudit.exported")

            automatic = export("auto")
            # 4 倍速下 4 秒战斗生成 60 帧，渲染负载不能改变帧数。
            self.assertEqual(len(automatic),60)
            assert_in_view(automatic)
            locked = export("current")
            self.assertEqual(set(locked[0]["units"]),{"player","boss","add"})
            self.assertLess(len(locked[-1]["units"]),3)

    def test_replay_map_unit_legend_hover_and_trash_lanes(self):
        from playwright.sync_api import expect, sync_playwright

        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(COMBAT_LOG_ROOT=root/"hot", COMBAT_LOG_COLD_ROOT=root/"cold"))
        user = get_user_model().objects.create_user(username="地图图例验收")
        register_replay_unit_encounter()
        raw = replay_unit_fixture()
        report = archive.create(user, "地图图例.txt", len(raw))
        archive.put_part(user, report.pk, 0, raw)
        with patch.object(archive, "launch", side_effect=archive.collect):
            archive.enqueue(user, report.pk)
        self.client.force_login(user)
        url = reverse("combat_replay", args=[report.pk, 1])
        pulls = self.client.get(url).context["replay"]["pulls"]

        with sync_playwright() as pw, pw.chromium.launch(channel="msedge") as browser:
            page = browser.new_page(viewport={"width":1440,"height":1000})
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.live_server_url) else route.abort())
            page.context.add_cookies([{"url":self.live_server_url, "name":"sessionid",
                                       "value":self.client.cookies["sessionid"].value}])
            page.add_init_script("""{
                const arc = CanvasRenderingContext2D.prototype.arc;
                CanvasRenderingContext2D.prototype.arc = function(x,y,r,...rest) {
                    if (this.canvas.id === 'arena' && r === 10) this.canvas.playerPoint = {x,y};
                    return arc.call(this,x,y,r,...rest);
                };
            }""")
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            canvas = page.locator("#arena")
            reading = page.locator("#map-reading")
            solo = reverse("combat_replay", args=[report.pk, 2])
            page.goto(self.live_server_url + solo + "?background=grid")
            expect(page.locator("#clock")).to_have_value("10")
            expect(reading).to_contain_text("视野内 2 个单位")
            expect(page.locator(".legend-group[data-side=enemy]").get_by_role("button")).to_have_accessible_name("团本首领 ×1")
            page.goto(self.live_server_url + url + "?t=0&background=grid")
            tooltip = page.locator("#arena-tooltip")
            player = page.locator("#unit-legend").get_by_role("button", name="甲", exact=True)
            expect(reading).to_contain_text("视野内 1 个单位")
            point = canvas.evaluate("c => c.playerPoint")
            canvas.hover(position=point)
            expect(tooltip).to_contain_text("甲")
            expect(tooltip).to_contain_text("70%")
            player.click()
            expect(reading).to_contain_text("视野内 0 个单位")
            canvas.hover(position=point)
            expect(tooltip).to_be_hidden()
            player.click()
            expect(reading).to_contain_text("视野内 1 个单位")

            clock = page.locator("#clock")
            clock.fill("3010")
            enemy = page.locator(".legend-group[data-side=enemy]")
            friendly = page.locator(".legend-group[data-side=friendly]")
            first_boss = enemy.get_by_role("button", name="团本首领 ×1")
            expect(enemy.locator(".legend-group-head")).to_have_text("敌方 · 2")
            expect(friendly.locator(".legend-group-head")).to_have_text("友方 · 1")
            expect(first_boss).to_be_visible()
            expect(enemy.get_by_text("后续首领")).to_have_count(0)
            expect(reading).to_contain_text("视野内 3 个单位")
            page.locator("#tab-units").click()
            page.locator("#npcs").uncheck()
            expect(reading).to_contain_text("视野内 2 个单位")
            first_boss.click()
            expect(reading).to_contain_text("视野内 1 个单位")
            page.locator("#unit-legend-reset").click()
            page.locator("#npcs").check()
            page.locator("#tab-casts").click()

            clock.fill("8500")
            expect(enemy.get_by_text("后续首领")).to_have_count(0)
            guards = enemy.get_by_role("button", name="卫士 ×2")
            pets = friendly.get_by_role("button", name="宠物 ×2")
            summons = friendly.get_by_role("button", name="召唤物 ×2")
            totems = friendly.get_by_role("button", name="图腾 ×1")
            expect(guards).to_be_visible()
            expect(enemy.get_by_role("button").first).to_have_class("is-boss")
            expect(friendly.get_by_role("button").first).to_have_accessible_name("甲")
            for choice in (pets, summons, totems):
                expect(choice).to_have_attribute("aria-pressed", "false")
            expect(reading).to_contain_text("视野内 4 个单位")
            pets.click()
            expect(reading).to_contain_text("视野内 6 个单位")
            summons.click()
            expect(reading).to_contain_text("视野内 8 个单位")
            guards.click()
            expect(reading).to_contain_text("视野内 6 个单位")
            page.locator("#unit-legend-reset").click()
            expect(reading).to_contain_text("视野内 4 个单位")

            boss_only = page.locator("#unit-legend-boss-only")
            self.assertAlmostEqual(page.locator(".unit-legend").bounding_box()["width"],148,delta=1)
            boss_only.click()
            expect(guards).to_have_attribute("aria-pressed","false")
            expect(reading).to_contain_text("视野内 2 个单位")
            page.locator("#unit-legend-reset").click()
            expect(guards).to_have_attribute("aria-pressed","true")
            player_id = page.locator("#actor").locator("option").filter(has_text="甲 ·").get_attribute("value")
            player.click(modifiers=["Shift"])
            expect(page.locator("#actor")).to_have_value(player_id)
            expect(page.locator("#tab-units")).to_have_attribute("aria-selected","true")
            expect(player).to_have_attribute("aria-pressed","true")
            page.locator("#actor").select_option("")
            page.locator("#reset-view").click()
            page.locator("#tab-casts").click()

            def drag(handle, dx, dy):
                handle.scroll_into_view_if_needed()
                grip = handle.bounding_box()
                x, y = grip["x"]+grip["width"]/2, grip["y"]+grip["height"]/2
                page.mouse.move(x,y)
                page.mouse.down()
                page.mouse.move(x+dx,y+dy,steps=4)
                page.mouse.up()

            for selector, dx, toggle in ((".unit-legend", 56, "#unit-legend-toggle"),
                                         (".damage-meter", -56, "#meter-toggle")):
                panel = page.locator(selector)
                handle = panel.locator(".panel-resize-handle")
                if selector == ".damage-meter":
                    drag(panel.locator("#meter-title"), -42, -35)
                    expect(panel).to_have_class("damage-meter is-positioned")
                before = panel.bounding_box()
                drag(handle, dx, -46)
                after = panel.bounding_box()
                self.assertGreater(after["width"], before["width"]+40)
                self.assertGreater(after["height"], before["height"]+35)
                if selector == ".damage-meter":
                    for offset, size in (("x", "width"), ("y", "height")):
                        self.assertAlmostEqual(after[offset]+after[size], before[offset]+before[size], delta=2)
                drag(panel.locator('[data-resize="height"]'), 0, 32)
                drag(panel.locator('[data-resize="width"]'), -dx*0.75, 0)
                reduced = panel.bounding_box()
                self.assertLess(reduced["width"], after["width"]-35)
                self.assertLess(reduced["height"], after["height"]-28)
                if selector == ".damage-meter":
                    for offset, size in (("x", "width"), ("y", "height")):
                        self.assertAlmostEqual(reduced[offset]+reduced[size], before[offset]+before[size], delta=2)
                page.locator(toggle).click()
                expect(handle).to_be_hidden()
                self.assertLess(panel.bounding_box()["height"], before["height"])
                page.locator(toggle).click()
                expect(handle).to_be_visible()

            splitter = page.get_by_role("separator", name="调整右侧面板宽度")
            aside = page.locator("#replay-aside")
            base_width = aside.bounding_box()["width"]
            drag(splitter, -54, 0)
            self.assertAlmostEqual(aside.bounding_box()["width"],base_width+54,delta=2)
            splitter.press("ArrowRight")
            self.assertAlmostEqual(aside.bounding_box()["width"],base_width+30,delta=2)
            splitter.press("Home")
            self.assertAlmostEqual(aside.bounding_box()["width"],300,delta=2)
            page.locator("#activity-damage").get_by_role("button",name="观察 甲").click()
            expect(page.locator("#actor")).to_have_value(player_id)
            expect(page.locator("#tab-units")).to_have_attribute("aria-selected","true")
            page.locator("#tab-casts").click()

            lane = page.locator(".cast-player").filter(has_text="团本首领")
            add_lanes = page.locator(".cast-player").filter(has_text="首领小怪")
            expect(lane).to_have_count(1)
            expect(add_lanes).to_have_count(0)
            page.get_by_role("group", name="快速选择施法单位").get_by_role("button", name="仅首领").click()
            expect(page.locator('#activity-players input:checked')).to_have_count(0)
            expect(page.locator('#activity-bosses .caster-chip[data-role="boss"] input:checked')).to_have_count(2)
            guard_pick = page.locator("#activity-bosses").get_by_role("checkbox", name="卫士 #1 · 小怪")
            expect(guard_pick).not_to_be_checked()
            guard_pick.check()
            expect(add_lanes).to_have_count(1)
            expect(add_lanes.first).to_contain_text("卫士 #1")
            main_pick = page.locator("#activity-bosses").get_by_role("checkbox", name="团本首领 · 首领")
            main_pick.uncheck()
            page.locator("#moment").focus()
            share = page.locator("#moment").get_attribute("href")
            self.assertIn("bossOff=Creature-0-1-1-1-999111-A", share)
            self.assertIn("bossOn=Creature-0-1-1-1-999333-A", share)
            page.goto(share)
            expect(lane).to_have_count(0)
            expect(add_lanes).to_have_count(1)
            search = page.locator("#activity-search")
            search.fill("小怪")
            expect(page.locator("#activity-bosses label:visible")).to_have_count(2)
            page.locator("#activity-all").click()
            expect(add_lanes).to_have_count(2)
            page.locator("#activity-none").click()
            expect(add_lanes).to_have_count(0)
            search.fill("首领")
            expect(page.locator("#activity-bosses label:visible")).to_have_count(2)
            page.locator("#activity-all").click()
            expect(lane).to_have_count(1)
            expect(add_lanes).to_have_count(0)
            search.fill("")
            wave = page.locator("#replay-wave")
            wave.select_option(str(pulls[0]["id"]))
            expect(lane).to_have_count(0)
            expect(page.locator("#activity-bosses label")).to_have_count(0)
            wave.select_option(str(pulls[1]["id"]))
            expect(lane).to_have_count(1)
            clock.fill(str(pulls[0]["t"]))
            expect(lane).to_have_count(0)
            wave.select_option("all")

            with page.expect_response(lambda response: "chunk=1" in response.url and "track=" not in response.url):
                clock.fill("36000")
            expect(page.locator("#load-state")).to_have_text("")
            expect(reading).to_contain_text("视野内 1 个单位")
            canvas.hover(position=canvas.evaluate("c => c.playerPoint"))
            expect(tooltip).to_contain_text("阵亡")
            # 关闭浏览器前等尾部回放请求结束，避免 Windows 仍占用测试索引。
            page.wait_for_load_state("networkidle")
            self.assertEqual(errors, [])

    def test_wait_page_handles_gateway_failure_offline_and_deadline(self):
        from playwright.sync_api import expect, sync_playwright
        self.client.force_login(get_user_model().objects.create_user(username="等待异常"))
        url = self.live_server_url + reverse("combat_wcl_report", args=["A"*16])
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            try:
                page = browser.new_page(viewport={"width":390, "height":820}, color_scheme="dark", reduced_motion="reduce")
                page.context.add_cookies([{"url":self.live_server_url, "name":"sessionid",
                                           "value":self.client.cookies["sessionid"].value}])
                page.route("**/*_clwait=*", lambda route:route.fulfill(status=504, body="Gateway timeout"))
                page.goto(url)
                expect(page.get_by_role("alert")).to_contain_text("服务器响应超时")
                expect(page.locator(".wait-panel")).to_have_attribute("data-state", "error")
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 391)
                expect(page.locator(".portal-header")).to_be_visible()
                expect(page.get_by_role("link",name="返回日志库")).to_be_visible()
                page.unroute("**/*_clwait=*")
                page.add_init_script("""{
                    const fetchNormally = window.fetch.bind(window);
                    window.fetch = (url, options) => String(url).includes('_clwait=')
                        ? new Promise((resolve, reject) => options.signal.addEventListener('abort',
                              () => reject(new DOMException('已中止', 'AbortError')), {once:true}))
                        : fetchNormally(url, options);
                }""")
                page.clock.install()
                page.get_by_role("link", name="重新读取").click()
                expect(page.locator("[data-stop]")).to_be_visible()
                expect(page.locator(".wait-symbol")).to_have_css("animation-name", "none")
                expect(page.locator(".wait-skeleton")).to_be_visible()
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 391)
                page.set_viewport_size({"width": 1440, "height": 900})
                self.assertGreater(page.locator(".wait-panel").bounding_box()["width"], 1200)
                expect(page.get_by_role("link", name="返回日志库", exact=True)).to_have_count(1)
                page.clock.fast_forward(121000)
                expect(page.get_by_role("alert")).to_contain_text("已超过 2 分钟")
                page.get_by_role("link", name="重新读取").click()
                expect(page.locator("[data-stop]")).to_be_visible()
                page.context.set_offline(True)
                expect(page.get_by_role("alert")).to_contain_text("网络连接已断开")
            finally:
                browser.close()

    def test_open_slow_wcl_report_and_retry(self):
        from threading import Event
        from playwright.sync_api import expect, sync_playwright
        from botend.services.combat_wcl_account import WclError
        from botend.services import combat_wcl_catalog
        from botend.tests.test_combat_wcl_catalog import source

        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(COMBAT_LOG_ROOT=root/"hot", COMBAT_LOG_COLD_ROOT=root/"cold"))
        self.client.force_login(get_user_model().objects.create_user(username="读取进度"))
        release = Event()
        calls = []
        def delayed(codes, binding):
            calls.append(codes)
            if len(calls) == 1:
                release.wait(12)
            if len(calls) <= 2:
                raise WclError("WCL 报告读取失败")
            rows = [source(codes[0])]
            combat_wcl_catalog.summarize(rows)
            return rows
        path = reverse("combat_wcl_report", args=["A"*16])
        with patch.object(combat_wcl_catalog, "fetch_reports", side_effect=delayed), sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            try:
                page = browser.new_page()
                page.context.add_cookies([{"url":self.live_server_url, "name":"sessionid",
                                           "value":self.client.cookies["sessionid"].value}])
                page.goto(self.live_server_url + path, wait_until="commit")
                page.wait_for_function("""() => {
                    if (!document.querySelector('[data-stage]')?.innerText.includes('向 WCL 请求 1 份报告')
                        || document.querySelector('.combat-wait-time').innerText.includes('已等待 0 秒')) return false;
                    document.querySelector('[data-stop]').click();
                    return true;
                }""", timeout=8000)
                expect(page.locator("[data-stage]")).to_have_text("已停止等待。")
                release.set()
                page.get_by_role("link", name="重新尝试").click()
                expect(page.get_by_role("alert")).to_contain_text("WCL 报告读取失败")
                page.get_by_role("link", name="重新读取", exact=True).click()
                expect(page.get_by_role("heading", name="战斗分组")).to_be_visible()
                self.assertEqual(len(calls), 3)
                self.assertEqual(page.url, self.live_server_url + path)
                page.goto(self.live_server_url + reverse("combat_logs") + "?source=uploads")
                continuations = []
                page.on("request", lambda req: continuations.append(req.url) if "_clwait=" in req.url else None)
                page.goto(self.live_server_url + path)
                expect(page.get_by_role("heading", name="战斗分组")).to_be_visible()
                self.assertEqual(continuations, [])
                self.assertEqual(len(calls), 3)
            finally:
                release.set()
                browser.close()

    def test_raid_chart_cursor_and_early_death_navigation(self):
        from playwright.sync_api import expect, sync_playwright

        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(COMBAT_LOG_ROOT=root/"hot", COMBAT_LOG_COLD_ROOT=root/"cold"))
        user = get_user_model().objects.create_user(username="首领复盘验收")
        for day in (2, 3):
            raw = raid_fixture(day, day == 3)
            report = archive.create(user, f"团本第{day}晚.txt", len(raw))
            archive.put_part(user, report.pk, 0, raw)
            with patch.object(archive, "launch", side_effect=archive.collect):
                archive.enqueue(user, report.pk)
        self.client.force_login(user)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            try:
                page = browser.new_page(viewport={"width":1280, "height":800})
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.context.add_cookies([{"url":self.live_server_url, "name":"sessionid",
                                           "value":self.client.cookies["sessionid"].value}])
                page.goto(self.live_server_url+reverse("combat_logs"))
                page.locator("#log-selection").wait_for()
                for box in page.locator("#log-selection input[type=checkbox]").all():
                    box.check()
                page.get_by_role("button", name="分析所选日志").click()
                page.get_by_role("link", name="首领开荒复盘", exact=True).click()
                expect(page.locator("#boss-chart")).to_be_visible()
                page.locator("#boss-cursor").fill("7")
                readings = page.locator("[data-cursor-hp]")
                expect(readings.first).to_have_text("P1 · 团本首领 25%")
                expect(readings.nth(1)).to_have_text("P1 · 团本首领 35%")
                chart = page.locator("#boss-chart")
                chart.click(position={"x": 42, "y": 30})
                expect(page.locator("#boss-cursor")).to_have_value("0")
                page.set_viewport_size({"width":390, "height":844})
                death = page.locator("#wipe-review").get_by_role("link", name="定位回放").first
                expect(death).to_be_visible()
                self.assertIn("?t=10000", death.get_attribute("href"))
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 391)
                self.assertFalse(errors)
            finally:
                browser.close()

    def test_altar_boss_chart_cursor_reads_recovery_then_both_targets(self):
        from urllib.parse import urlencode

        from playwright.sync_api import expect, sync_playwright

        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(COMBAT_LOG_ROOT=root/"hot", COMBAT_LOG_COLD_ROOT=root/"cold"))
        register_phased_raid_bosses("盘卷祭坛", ("祖尔加", "妖术领主玛拉卡斯"))
        user = get_user_model().objects.create_user(username="盘卷祭坛阶段验收")
        raw = altar_raid_progress_fixture()
        report = archive.create(user, "盘卷祭坛阶段.txt", len(raw))
        archive.put_part(user, report.pk, 0, raw)
        with patch.object(archive, "launch", side_effect=archive.collect):
            archive.enqueue(user, report.pk)
        self.client.force_login(user)
        report.refresh_from_db()
        self.assertEqual(report.state, "ready", report.message)
        path = reverse("combat_workspace") + "?" + urlencode({
            "log": report.pk, "panel": "boss", "cohort": analysis.catalog([report])[0][0]["cohort"],
        })
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.context.add_cookies([{"url": self.live_server_url, "name": "sessionid",
                                           "value": self.client.cookies["sessionid"].value}])
                page.goto(self.live_server_url + path)
                cursor = page.locator("#boss-cursor")
                reading = page.locator('[data-cursor-hp="4"]')
                expect(page.locator("#boss-chart")).to_be_visible()
                for second, expected in (("150", "P1 · 祖尔加 5%"), ("165", "P2 · 妖术领主玛拉卡斯 100%"),
                                         ("371", "P3 · 祖尔加 25%"),
                                         ("400", "P4 · 祖尔加 38.6%、妖术领主玛拉卡斯 67.8%")):
                    cursor.fill(second)
                    expect(reading).to_have_text(expected)
                self.assertFalse(errors)
            finally:
                browser.close()

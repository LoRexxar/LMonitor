"""12.2 PTR 公开样本，账号目录内以原子清单控制可见性。"""
import json
import uuid
from types import SimpleNamespace

from botend.services import combat_log_archive


BATCH = "ptr-202612"
MANIFEST_SHA256 = "918a6a3f64ae88ba40c75f6c36be606597f0233a2ae6aaa0b5c4ffa9632bfd92"


def directory(user):
    return combat_log_archive.directory(SimpleNamespace(pk=BATCH), create=False) / str(user.pk)


def catalog(user):
    try:
        return json.loads((directory(user) / "published.json").read_text(encoding="utf8"))
    except FileNotFoundError:
        return {}


def visibility_key(user, item):
    return f"combat-ptr-public:{BATCH}:{user.pk}:{item['code']}:{item['revision']}"


def key(user, item):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"lmonitor/{BATCH}/{user.pk}/{item['code']}/{item['id']}"))


def listing(catalog):
    from botend.services.combat_log_analysis import cohort_key
    from botend.services.combat_log_localization import _fight_names
    from botend.services.combat_wcl_catalog import DIFFICULTY

    bosses = {item["boss"] for item in catalog.values()}
    names = _fight_names([dict(kind="首领", id=i, game_id=i) for i in bosses])
    groups = {}
    for key, item in catalog.items():
        minutes, seconds = divmod(item["duration"] // 1000, 60)
        boss, level = item["boss"], item["level"]
        group = groups.setdefault((boss, level), dict(label=names[boss], difficulty=DIFFICULTY[level],
                                                     cohort=cohort_key("首领", boss, level, "WCL"), rows=[]))
        group["rows"].append(dict(item, pk=key, side="甲" if not group["rows"] else "乙", length=f"{minutes}:{seconds:02d}",
                                  team=item["fingerprint"][:6], stamp=item["date"][5:16]))
    return dict(groups=groups.values(), count=len(catalog), bosses={b: names[b] for b in sorted(bosses)},
                teams=sorted({item["fingerprint"][:6] for item in catalog.values()}))

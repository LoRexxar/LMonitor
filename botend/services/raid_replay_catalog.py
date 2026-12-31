"""离线包与网站共用副本结构，正式目录仅保存不可变的 OSS 对象键。"""

import re
from pathlib import Path
from urllib.parse import urlsplit

CATALOG = Path(__file__).resolve().parents[1] / "data" / "raid_replays.json"
ASSETS_3D_CATALOG = Path(__file__).resolve().parents[1] / "data" / "raid_replay_3d_assets.json"
FILMS_3D_CATALOG = CATALOG.with_name("raid_replay_films_3d.json")
VARIANTS = ("lesson", "quiet", "full")


def apply_courses(groups, live, light, courses, *, clips_only=False):
    """按完整录像和原讲稿挂接阶段课。特写、全程、实景轨迹保留各自的原件。"""
    for group in groups:
        for boss in group["bosses"]:
            identity = f"{group['raid']}/{group['difficulty']}/{boss['k']}"
            course = courses.get(identity)
            if not course or course["source"] != boss["films"].get("full") or course["script"] != boss["films"].get("lesson"):
                continue
            boss["hasCourse"] = True
            if clips_only:
                continue
            rows, starts = [], []
            for cue in course["rows"]:
                if "original" in cue:
                    row = {**boss["rows"][cue["original"]], **cue}
                else:
                    row = dict(
                        cue,
                        role=cue.get("role") or "全团",
                        tip=cue.get("tip") or cue["skill"],
                        short=cue.get("short") or cue["skill"],
                        acts=cue.get("acts") or [""] * 4,
                        aliases=cue.get("aliases") or "",
                        featured=cue.get("featured", False),
                    )
                if not rows or row["phase"] != rows[-1]["phase"]:
                    starts.append(len(rows))
                row.update(h=0, say="".join(row["lines"]), cycle=len(starts) - 1)
                rows.append(row)
            boss.update(clipCount=len(boss["rows"]), cycles=starts, rows=rows)
            boss["times"][0] = rows[-1]["b"]
            for kind in ("lesson", "quiet"):
                media = course["media"]
                digest = media[kind]
                prefix = f"raid-replays/{identity}/{kind}-"
                boss["films"][kind] = f"{prefix}{digest}.mp4"
                light[digest] = media["light-" + kind]
                if identity in live:
                    live[identity][kind] = prefix + media["audio-" + kind] + ".m4a"


def public_base(config):
    base = (config.get("base_url") or "").rstrip("/")
    url = urlsplit(base)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.query or url.fragment or re.search(r"[\s\\?#]", base)):
        raise ValueError("OSS_CONFIG 需要可信的 HTTPS 公开地址")
    return base


def clips(groups):
    seen = set()
    if not isinstance(groups, list) or not groups:
        raise ValueError("回放目录为空")
    for group in groups:
        raid, difficulty = group["raid"], group["difficulty"]
        if not all(re.fullmatch(r"[a-zA-Z0-9_-]+", part) for part in (raid, difficulty)):
            raise ValueError("无效的副本或难度")
        identity = raid, difficulty
        if identity in seen or not group["bosses"]:
            raise ValueError("重复或空的副本难度")
        seen.add(identity)
        bosses = set()
        for boss in group["bosses"]:
            key, films = boss["k"], boss["films"]
            if type(key) is not int or key <= 0 or key in bosses:
                raise ValueError("重复或无效的首领编号")
            bosses.add(key)
            if group.get("ptr"):
                expected = set(VARIANTS)
                if boss["evidence"] == "手册推演":
                    expected.remove("full")
                if set(films) != expected or ("full" in films) != any(
                    row["s"] is not None for row in boss["rows"]
                ):
                    raise ValueError("PTR 片源与实战证据不一致")
            elif not films.get("full") or set(films).difference(VARIANTS) or (
                "quiet" in films and "lesson" not in films
            ):
                raise ValueError("片源组合不完整")
            for field in ("guide", "log"):
                if boss.get(field) and not boss[field].startswith("https://"):
                    raise ValueError("参考链接必须使用 HTTPS")
            for variant, value in films.items():
                if not isinstance(value, str) or not value:
                    raise ValueError("空片源")
                yield difficulty, films, variant, f"raid-replays/{raid}/{difficulty}/{key}/{variant}-"


def playback(groups, config):
    base = public_base(config)
    for _, films, variant, prefix in clips(groups):
        key = films[variant]
        if not re.fullmatch(re.escape(prefix) + r"[0-9a-f]{64}\.mp4", key):
            raise ValueError("片源与目录不匹配")
        films[variant] = f"{base}/{key}"
    return groups


def attach_live(groups, config, manifest, voices=None):
    """仅启用与已验证视频坐标一致且四项齐全的实时资源。"""
    base = public_base(config)
    for group in groups:
        for boss in group["bosses"]:
            boss.pop("live", None)
            boss.pop("voices", None)
            identity = f"{group['raid']}/{group['difficulty']}/{boss['k']}"
            assets = manifest.get(identity) if isinstance(manifest, dict) else None
            if not isinstance(assets, dict):
                continue
            urls = {}
            for kind in ("data", *VARIANTS):
                key = assets.get(kind)
                prefix = re.escape(f"raid-replays/{identity}/{kind}-")
                extension = "json.gz" if kind == "data" else "m4a"
                if not isinstance(key, str) or not re.fullmatch(prefix + r"[0-9a-f]{64}\." + re.escape(extension), key):
                    break
                urls[kind] = f"{base}/{key}"
            else:
                boss["live"] = urls
                # 分速音轨与阶段讲稿同时换版，兼容没有分速音轨的旧特写。
                track = voices.get(identity) if isinstance(voices, dict) else None
                if not boss.get("cycles") or not isinstance(track, dict):
                    continue
                source, rates = track.get("source"), track.get("rates")
                if not isinstance(rates, dict) or assets["lesson"] != f"raid-replays/{identity}/lesson-{source}.m4a":
                    continue
                boss["voices"] = {
                    speed: f"{base}/raid-replays/{identity}/voice-{speed}-{digest}.m4a"
                    for speed, digest in rates.items()
                    if speed in ("50", "75", "100", "125", "150", "200")
                    and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)
                }


def attach_light(groups, digests):
    """原片摘要变更后自动停用旧的流畅片源。目录只提供摘要，不能切换域名或跨首领取片。"""
    if not isinstance(digests, dict):
        return
    for group in groups:
        for boss in group["bosses"]:
            boss.pop("light", None)
            sources = dict(boss["films"])
            if "live" in boss:
                sources["audio"] = boss["live"]["full"]
            urls = {}
            for variant, url in sources.items():
                folder, filename = url.rsplit("/", 1)
                name, suffix = filename.split("-", 1)
                original, extension = suffix.rsplit(".", 1)
                digest = digests.get(original)
                if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
                    urls[variant] = f"{folder}/light/{name}-{digest}.{extension}"
            if urls:
                boss["light"] = urls


def assets_3d(config, manifest):
    """校验 3D 模型 OSS 对象键并返回 filename -> HTTPS URL 映射。无效项静默忽略，回退本地静态资源。"""
    if not isinstance(manifest, dict) or not manifest:
        return {}
    try:
        base = public_base(config)
    except ValueError:
        return {}
    urls = {}
    for name, key in manifest.items():
        if not isinstance(name, str):
            continue
        if re.fullmatch(r"[a-z0-9_]+\.glb", name):
            suffix = r"\.glb(?:\.gz)?"
        elif re.fullmatch(r"hero_[a-z0-9]+_[0-9]+\.webp", name):
            suffix = r"\.webp"
        else:
            continue
        stem = name.rsplit(".", 1)[0]
        pattern = r"raid-replays/assets/" + re.escape(stem) + r"-[0-9a-f]{64}" + suffix
        if isinstance(key, str) and re.fullmatch(pattern, key):
            urls[name] = f"{base}/{key}"
    return urls


def attach_films_3d(groups, config, manifest):
    """校验并挂接预录实景 3D MP4（raid_replay_films_3d.json），与像素版 films 同步并存。"""
    if not isinstance(manifest, dict) or not manifest:
        return
    try:
        base = public_base(config)
    except ValueError:
        return
    for group in groups:
        for boss in group["bosses"]:
            boss.pop("films3d", None)
            identity = f"{group['raid']}/{group['difficulty']}/{boss['k']}"
            entry = manifest.get(identity)
            if not isinstance(entry, dict):
                continue
            urls = {}
            for variant in VARIANTS:
                if variant not in boss.get("films", {}):
                    continue
                key = entry.get(variant)
                prefix = re.escape(f"raid-replays/{identity}/3d-{variant}-")
                if isinstance(key, str) and re.fullmatch(prefix + r"[0-9a-f]{64}\.mp4", key):
                    urls[variant] = f"{base}/{key}"
            if urls:
                boss["films3d"] = urls

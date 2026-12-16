"""从核对过的本批公开事件离线建立单场工作台索引。"""
from contextlib import closing
import gzip
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import uuid

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError
from django.core.files import locks

from botend.services import combat_ptr_samples as samples, combat_wcl_index as index
from botend.services.combat_replay_activity import DAMAGE_REVISION
from botend.services.combat_wcl_catalog import summarize


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def stream(source, fight, item):
    cursor = fight["startTime"]
    count = 0
    for page_no, line in enumerate(source, 1):
        page = json.loads(line)
        if cursor is None:
            raise CommandError("末页之后还有数据。")
        for event in page["data"]:
            if event["fight"] != fight["id"] or not cursor <= event["timestamp"] <= fight["endTime"]:
                raise CommandError("事件超出本场分页范围。")
            count += 1
            yield event
        following = page["nextPageTimestamp"]
        if following is not None and not cursor < following <= fight["endTime"]:
            raise CommandError("事件分页不连续。")
        cursor = following
    if cursor is not None or count != item["events"] or page_no != item["pages"]:
        raise CommandError("分页或事件数不匹配。")


def build(path, package, user_id, item):
    staging = path.with_suffix(".partial")
    with gzip.open(package, "rt", encoding="utf8") as source:
        raw = json.loads(next(source))
        fight, = raw["fights"]
        if (raw["visibility"] != "public" or raw["code"] != item["code"] or fight["id"] != item["id"]
                or fight["encounterID"] != item["boss"] or fight["difficulty"] != item["level"]
                or fight["kill"] != item["kill"] or item["ending"] != [fight["kill"]]):
            raise CommandError("报告与场次清单不符。")
        summarize([raw])
        meta = dict(user=user_id, account=None, code=item["code"], fight=item["id"], focus=fight["key"],
                    title=f"{fight['label']} · {fight['difficulty_label']} · {item['fingerprint'][:6]}",
                    talent_revision=1, revision=str(uuid.uuid4()), replay_damage_revision=DAMAGE_REVISION,
                    batch=samples.BATCH, sha256=item["sha256"])
        with staging.open("wb"):
            pass
        with closing(sqlite3.connect(staging)) as db:
            db.execute("PRAGMA journal_mode=OFF")
            db.execute("PRAGMA synchronous=OFF")
            db.execute("PRAGMA temp_store=MEMORY")
            index.build(db, raw, fight, stream(source, fight, item))
            db.execute(f"PRAGMA user_version={index.INDEX_REVISION}")
            db.execute("CREATE TABLE wcl_source(meta TEXT)")
            db.execute("INSERT INTO wcl_source VALUES (?)", (json.dumps(meta),))
            db.commit()
    os.replace(staging, path)


def verify(path, user_id, item):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        meta = json.loads(db.execute("SELECT meta FROM wcl_source").fetchone()[0])
        if (meta["user"] != user_id or meta["sha256"] != item["sha256"]
                or db.execute("PRAGMA user_version").fetchone()[0] != index.INDEX_REVISION
                or not db.execute("SELECT 1 FROM sample LIMIT 1").fetchone()
                or not db.execute("SELECT 1 FROM wcl_event LIMIT 1").fetchone()):
            raise CommandError(f"索引不匹配 {path.name}")
        return meta


class Command(BaseCommand):
    help = "预览、导入、复核或撤下指定账号的 12.2 PTR 公开实战"

    def add_arguments(self, parser):
        parser.add_argument("--user-id", type=int, required=True)
        parser.add_argument("--batch", choices=[samples.BATCH], required=True)
        parser.add_argument("--source", type=Path)
        parser.add_argument("--action", choices=["preview", "apply", "verify", "withdraw"], default="preview")

    def handle(self, user_id, source, action, **options):
        user = get_user_model().objects.get(pk=user_id, is_active=True)
        root = samples.directory(user)
        published = root / "published.json"
        if action != "withdraw":
            if not source or digest(source / "manifest.json") != samples.MANIFEST_SHA256:
                raise CommandError("请指定核对过的本批材料目录。")
            rows = json.loads((source / "manifest.json").read_bytes())
            for row in rows:
                package = source / f"{row['code']}-{row['id']}.jsonl.gz"
                if digest(package) != row["sha256"]:
                    raise CommandError(f"校验失败 {package.name}")
            self.stdout.write(f"账号 {user_id}，核对通过 {len(rows)} 场，{sum(r['events'] for r in rows)} 条事件")
            if action == "preview":
                return
        root.mkdir(parents=True, exist_ok=True)
        with (root / "publish.lock").open("ab") as lock:
            if not locks.lock(lock, locks.LOCK_EX | locks.LOCK_NB):
                raise CommandError("同账号批次正在操作。")
            if action == "withdraw":
                if published.exists():
                    entries = samples.catalog(user)
                    os.replace(published, root / "withdrawn.json")
                    cache.delete_many([samples.visibility_key(user, item) for item in entries.values()])
                self.stdout.write("已撤下本批入口与直链，保留离线索引。")
                return
            result = {}
            for row in rows:
                key = samples.key(user, row)
                path = root / f"{key}.sqlite3"
                if action == "apply" and not path.exists():
                    build(path, source / f"{row['code']}-{row['id']}.jsonl.gz", user_id, row)
                meta = verify(path, user_id, row)
                result[key] = dict(row, revision=meta["revision"])
                self.stdout.write(f"{len(result)}/{len(rows)} {row['code']} #{row['id']}")
            if result != samples.catalog(user):
                if action == "verify":
                    raise CommandError("可见目录与索引不一致。")
                tmp = root / "published.tmp"
                tmp.write_text(json.dumps(result), encoding="utf8")
                os.replace(tmp, published)
            self.stdout.write("已核对全部索引和账号目录。")

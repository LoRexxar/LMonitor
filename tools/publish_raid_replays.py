"""团本回放发布。默认只校验和计算哈希，--apply 才联网。

python -B tools/publish_raid_replays.py 目录.json --settings-root 项目根目录
可重复指定 --difficulty mythic 或 --variant full 分批备片。
最后不带筛选执行 --apply，全部校验成功才原子替换网站目录。
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import xml.etree.ElementTree as ET

import requests

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from botend.services.raid_replay_catalog import CATALOG, VARIANTS, clips, public_base


class PublishError(Exception):
    """仅输出本工具生成的错误，不回显 SDK 的签名请求。"""


def settings_config(root):
    sys.path.insert(0, str(root.resolve()))
    try:
        from LMonitor.settings import OSS_CONFIG
    finally:
        sys.path.pop(0)
    fields = ("access_key_id", "access_key_secret", "bucket_name", "region", "base_url")
    if not all(OSS_CONFIG.get(k) for k in fields):
        raise PublishError("项目 OSS_CONFIG 不完整")
    public_base(OSS_CONFIG)
    return OSS_CONFIG


def verify_ranges(url, path, size):
    length = min(65536, size)
    with path.open("rb") as source:
        for start in sorted({0, (size - length) // 2, size - length}):
            end = start + length - 1
            source.seek(start)
            headers = {"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"}
            with requests.get(url, headers=headers, stream=True, allow_redirects=False, timeout=(8, 45)) as r:
                if (r.status_code != 206 or r.headers.get("Content-Range") != f"bytes {start}-{end}/{size}"
                        or r.headers.get("Content-Type", "").split(";")[0].strip().lower() != "video/mp4"
                        or r.raw.read(length + 1) != source.read(length)):
                    raise PublishError(f"播放地址区间校验失败，HTTP {r.status_code}，起点 {start}")


class Store:
    def __init__(self, config, checkpoint):
        import alibabacloud_oss_v2 as oss

        self.sdk = oss
        self.base = public_base(config)
        self.bucket = config["bucket_name"]
        cfg = oss.config.load_default()
        cfg.region = config["region"]
        if not re.fullmatch(r"[a-z0-9-]+", cfg.region):
            raise PublishError("无效的 OSS 地域")
        cfg.endpoint = f"https://oss-{cfg.region}.aliyuncs.com"
        cfg.disable_ssl = False
        cfg.credentials_provider = oss.credentials.StaticCredentialsProvider(
            access_key_id=config["access_key_id"], access_key_secret=config["access_key_secret"]
        )
        self.client = oss.Client(cfg)
        # 版本控制开启或暂停时 OSS 不保证禁止覆盖，沿用站内图片发布工具的检查。
        result = self.client.invoke_operation(oss.OperationInput(
            op_name="GetBucketVersioning", method="GET", bucket=self.bucket, parameters={"versioning": ""}
        ))
        xml = ET.fromstring(result.http_response.content)
        if (result.status_code != 200 or xml.tag.split("}")[-1] != "VersioningConfiguration"
                or len(xml) or (xml.text or "").strip()):
            raise PublishError("无法确认 OSS 禁止覆盖生效")
        checkpoint.mkdir(parents=True, exist_ok=True)
        # SDK 对 checkpoint_dir 调用 dirname，保留末尾分隔符。
        self.uploader = self.client.uploader(
            enable_checkpoint=True, checkpoint_dir=os.path.join(checkpoint, ''), leave_parts_on_error=True,
            part_size=8 * 1024 * 1024, parallel_num=3,
        )

    def head(self, key):
        try:
            return self.client.head_object(self.sdk.HeadObjectRequest(bucket=self.bucket, key=key))
        except self.sdk.exceptions.OperationError as exc:
            error = exc.unwrap()
            if isinstance(error, self.sdk.exceptions.ServiceError) and error.status_code == 404:
                return None
            raise

    def ensure(self, path, key, digest, size):
        head = self.head(key)
        if head is None:
            request = self.sdk.PutObjectRequest(
                bucket=self.bucket, key=key, content_type="video/mp4", metadata={"sha256": digest},
                forbid_overwrite=True, cache_control="public, max-age=31536000, immutable",
            )
            self.uploader.upload_file(request, str(path))
            head = self.head(key)
        if (head is None or head.status_code != 200 or head.content_length != size
                or head.content_type != "video/mp4" or (head.metadata or {}).get("sha256") != digest):
            raise PublishError("对象长度、类型或 SHA-256 元数据不符，拒绝覆盖")
        verify_ranges(f"{self.base}/{key}", path, size)


def changed(path, original):
    current = path.stat()
    return (current.st_size, current.st_mtime_ns) != (original.st_size, original.st_mtime_ns)


def publish(source, store=None, difficulties=(), variants=(), output=CATALOG):
    source = source.resolve(strict=True)
    raw = source.read_bytes()
    groups = json.loads(raw)
    plan = []
    for difficulty, films, variant, prefix in clips(groups):
        if difficulties and difficulty not in difficulties:
            continue
        if variants and variant not in variants:
            continue
        path = (source.parent / films[variant]).resolve(strict=True)
        if not path.is_relative_to(source.parent) or path.suffix.lower() != ".mp4" or not path.is_file():
            raise PublishError("输入片源必须是包内 MP4 文件")
        stat = path.stat()
        with path.open("rb") as stream:
            if stream.read(12)[4:8] != b"ftyp":
                raise PublishError("未识别到 MP4 文件头")
            stream.seek(0)
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        films[variant] = prefix + digest + ".mp4"
        plan.append((path, films[variant], digest, stat))
    if not plan:
        raise PublishError("未选中任何片源")
    print(f"选中 {len(plan)} 个视频，共 {sum(row[3].st_size for row in plan):,} 字节", flush=True)
    if store is None:
        print("预演完成，未联网或写入目录")
        return
    for index, (path, key, digest, stat) in enumerate(plan, 1):
        print(f"[{index}/{len(plan)}] {key}", flush=True)
        if changed(path, stat):
            raise PublishError("片源在计算哈希后发生变化，请重试")
        store.ensure(path, key, digest, stat.st_size)
    if difficulties or variants:
        print("本批片源校验通过，未发布目录。请去掉筛选执行 --apply 完成发布")
        return
    if source.read_bytes() != raw or any(changed(row[0], row[3]) for row in plan):
        raise PublishError("离线包在发布期间发生变化，请重试")
    data = (json.dumps(groups, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".raid-replays-", delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, output)
    print(f"全部片源校验通过，已发布 {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("--settings-root", type=Path, default=ROOT)
    parser.add_argument("--difficulty", action="append")
    parser.add_argument("--variant", choices=VARIANTS, action="append")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        config = settings_config(args.settings_root)
        print("项目 OSS 配置字段齐全，公开地址为 HTTPS")
        store = Store(config, ROOT / ".cache" / "raid-replay-checkpoints") if args.apply else None
        publish(args.catalog, store, args.difficulty, args.variant)
    except PublishError as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit(f"发布中止，未更新正式目录。请检查配置、输入与 OSS 权限（{type(exc).__name__}）")


if __name__ == "__main__":
    main()

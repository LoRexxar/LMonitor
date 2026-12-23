"""团本回放 3D 模型资产 OSS 发布工具（gzip 预压缩 + 内容哈希 + immutable 永久缓存）。

默认只计算哈希与预演，--apply 才联网上传并原子更新 botend/data/raid_replay_3d_assets.json。

python -B tools/publish_raid3d_assets.py --dry-run
python -B tools/publish_raid3d_assets.py --apply --settings-root /home/lighthouse/LMonitor
"""

import argparse
import gzip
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

from botend.services.raid_replay_catalog import ASSETS_3D_CATALOG, assets_3d, public_base

ASSETS_DIR = ROOT / "static" / "portal" / "raid3d" / "assets"


class PublishError(Exception):
    """仅输出本工具生成的错误，不回显签名或密钥。"""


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


def compress_glb(raw_bytes):
    if raw_bytes[:4] != b"glTF":
        raise PublishError("未识别到合法 GLB 文件头")
    return gzip.compress(raw_bytes, compresslevel=6, mtime=0)


def verify_public(url, expected_gz, expected_raw_sha):
    with requests.get(url, headers={"Accept-Encoding": "identity"}, allow_redirects=False, timeout=(8, 60)) as r:
        if r.status_code != 200:
            raise PublishError(f"公网校验失败，HTTP {r.status_code} ({url})")
        body = r.content
        if body != expected_gz:
            raise PublishError(f"公网回读内容与压缩包不一致 ({url})")
        if hashlib.sha256(gzip.decompress(body)).hexdigest() != expected_raw_sha:
            raise PublishError(f"公网回读解压后哈希不一致 ({url})")


class Store:
    def __init__(self, config):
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
        result = self.client.invoke_operation(oss.OperationInput(
            op_name="GetBucketVersioning", method="GET", bucket=self.bucket, parameters={"versioning": ""}
        ))
        xml = ET.fromstring(result.http_response.content)
        if (result.status_code != 200 or xml.tag.split("}")[-1] != "VersioningConfiguration"
                or len(xml) or (xml.text or "").strip()):
            raise PublishError("无法确认 OSS 禁止覆盖生效")

    def head(self, key):
        try:
            return self.client.head_object(self.sdk.HeadObjectRequest(bucket=self.bucket, key=key))
        except self.sdk.exceptions.OperationError as exc:
            error = exc.unwrap()
            if isinstance(error, self.sdk.exceptions.ServiceError) and error.status_code == 404:
                return None
            raise

    def ensure(self, key, gz_bytes, raw_sha, gz_sha):
        head = self.head(key)
        if head is None:
            self.client.put_object(self.sdk.PutObjectRequest(
                bucket=self.bucket,
                key=key,
                body=gz_bytes,
                content_type="application/gzip",
                cache_control="public, max-age=31536000, immutable",
                forbid_overwrite=True,
                metadata={"sha256": gz_sha, "raw_sha256": raw_sha},
            ))
            head = self.head(key)
        if (head is None or head.status_code != 200 or head.content_length != len(gz_bytes)
                or head.content_type != "application/gzip"
                or (head.metadata or {}).get("sha256") != gz_sha):
            raise PublishError(f"对象长度、类型或 SHA-256 元数据不符，拒绝覆盖 ({key})")
        verify_public(f"{self.base}/{key}", gz_bytes, raw_sha)


def publish(assets_dir=ASSETS_DIR, store=None, output=ASSETS_3D_CATALOG, config=None):
    files = sorted(p for p in Path(assets_dir).glob("*.glb") if p.is_file())
    if not files:
        raise PublishError("未找到任何 .glb 资产文件")
    plan = []
    manifest = {}
    tot_raw = tot_gz = 0
    for path in files:
        if not re.fullmatch(r"[a-z0-9_]+\.glb", path.name):
            raise PublishError(f"非法文件名：{path.name}")
        raw = path.read_bytes()
        gz = compress_glb(raw)
        raw_sha = hashlib.sha256(raw).hexdigest()
        gz_sha = hashlib.sha256(gz).hexdigest()
        key = f"raid-replays/assets/{path.stem}-{gz_sha}.glb.gz"
        manifest[path.name] = key
        plan.append((path.name, key, gz, raw_sha, gz_sha))
        tot_raw += len(raw)
        tot_gz += len(gz)
    print(f"选中 {len(plan)} 个 GLB，原始 {tot_raw:,} 字节，gzip 后 {tot_gz:,} 字节", flush=True)
    if store is None:
        print("预演完成，未联网或写入清单")
        return manifest
    for index, (name, key, gz, raw_sha, gz_sha) in enumerate(plan, 1):
        print(f"[{index}/{len(plan)}] {name} -> {key} ({len(gz)/1024:.1f} KB)", flush=True)
        store.ensure(key, gz, raw_sha, gz_sha)
    if config is not None and len(assets_3d(config, manifest)) != len(manifest):
        raise PublishError("生成清单未通过目录校验")
    data = (json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".raid3d-assets-", delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, output)
    print(f"全部 {len(plan)} 个 3D 模型校验通过，已发布清单 {output}", flush=True)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--assets-dir", type=Path, default=ASSETS_DIR)
    parser.add_argument("--settings-root", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path, default=ASSETS_3D_CATALOG)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        config = settings_config(args.settings_root) if args.apply else None
        store = Store(config) if args.apply else None
        publish(args.assets_dir, store, args.output, config)
    except PublishError as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit(f"发布中止，未更新正式清单。请检查配置、输入与 OSS 权限（{type(exc).__name__}）")


if __name__ == "__main__":
    main()

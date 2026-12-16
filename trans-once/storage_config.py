"""对象存储（MinIO）集成配置：从 platform_settings 读取，落库而非 .env。

存储段结构（platform_settings.key = 'storage'）：
    {
      "endpoints": [
        {"id": "uuid", "name": "公司 MinIO", "endpoint": "http://…:9000",
         "accessKey": "…", "secretKeyEnc": "…", "bucket": "transonce", "useTls": …}
      ],
      "activeEndpoint": "<uuid>",
    }

读取侧（storage.py 的 `_runtime()`）：
- DB 有激活端点 → 用它（secret 解密）；
- DB 无配置 → 回退 .env 的 MINIO_*（存量部署零变化）；
- DB 有端点但全未激活 → 同样回退 .env，制品上传不至于直接失败。

写入侧：密钥加密落库（secretKeyEnc），读取永远不给明文（接口只回掩码）。
配置更新后调用方负责 storage.reset_client() 使缓存失效。
"""
from __future__ import annotations

import uuid as _uuid

import db
from psycopg2.extras import Json
from security import decrypt_secret, encrypt_secret

STORAGE_KEY = "storage"

_ENDPOINT_FIELDS = ("id", "name", "endpoint", "accessKey", "bucket", "useTls")


def _row() -> dict:
    r = db.fetch_one("SELECT value FROM platform_settings WHERE key = %s", (STORAGE_KEY,))
    return dict(r["value"]) if r and r.get("value") else {}


def _normalize_endpoint(raw: dict) -> dict:
    endpoint = str(raw.get("endpoint") or "").strip()
    if "://" in endpoint:
        scheme, _, rest = endpoint.partition("://")
        if scheme not in ("http", "https"):
            raise ValueError(f"端点协议不支持: {endpoint}")
        use_tls = scheme == "https"
        host = rest
    else:
        host, use_tls = endpoint, bool(raw.get("useTls"))
    if not host:
        raise ValueError("端点地址不能为空")
    return {
        "id": str(raw.get("id") or _uuid.uuid4()),
        "name": str(raw.get("name") or "").strip() or host,
        "endpoint": host,
        "accessKey": str(raw.get("accessKey") or "").strip(),
        "secretKey": str(raw.get("secretKey") or ""),  # 仅写入路径出现
        "bucket": str(raw.get("bucket") or "").strip() or "transonce",
        "useTls": bool(use_tls),
    }


def list_endpoints() -> list[dict]:
    """存库端点（含解密后的 secretKey，仅后端内部使用）。"""
    out = []
    for raw in _row().get("endpoints") or []:
        item = {
            "id": str(raw.get("id")),
            "name": raw.get("name") or "",
            "endpoint": raw.get("endpoint") or "",
            "accessKey": raw.get("accessKey") or "",
            "secretKey": decrypt_secret(raw.get("secretKeyEnc")) or "",
            "bucket": raw.get("bucket") or "transonce",
            "useTls": bool(raw.get("useTls")),
        }
        out.append(item)
    return out


def active_endpoint() -> dict | None:
    """当前激活端点；无配置/无激活 → None（调用方回退 .env）。"""
    row = _row()
    active_id = row.get("activeEndpoint")
    if not active_id:
        return None
    for item in list_endpoints():
        if item["id"] == str(active_id):
            return item
    return None


def _save(row: dict) -> None:
    db.execute(
        """INSERT INTO platform_settings (key, value, updated_at)
           VALUES (%s, %s, now())
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
        (STORAGE_KEY, Json(row)),
    )


def create_endpoint(body: dict) -> dict:
    item = _normalize_endpoint(body)
    if not item["accessKey"] or not item["secretKey"]:
        raise ValueError("访问密钥 / 秘密密钥不能为空")
    row = _row()
    endpoints = list(row.get("endpoints") or [])
    stored = {k: v for k, v in item.items() if k != "secretKey"}
    stored["secretKeyEnc"] = encrypt_secret(item["secretKey"]) or None
    endpoints.append(stored)
    row["endpoints"] = endpoints
    if not row.get("activeEndpoint"):
        row["activeEndpoint"] = item["id"]  # 首个端点自动激活
    _save(row)
    return {**item, "secretKey": ""}


def update_endpoint(endpoint_id: str, body: dict) -> dict:
    row = _row()
    endpoints = list(row.get("endpoints") or [])
    target = next((e for e in endpoints if str(e.get("id")) == endpoint_id), None)
    if target is None:
        raise LookupError("存储端点不存在")
    merged = {
        "id": endpoint_id,
        "name": body.get("name", target.get("name")),
        "endpoint": body.get("endpoint", target.get("endpoint")),
        "accessKey": body.get("accessKey", target.get("accessKey")),
        "bucket": body.get("bucket", target.get("bucket")),
        "useTls": bool(body.get("useTls", target.get("useTls"))),
        # secretKey：未传 → 保留原密文；传空串 → 清空；传值 → 替换
        "secretKey": body.get("secretKey") if "secretKey" in body else None,
    }
    item = _normalize_endpoint({**merged, "endpoint": merged["endpoint"] or target["endpoint"]})
    secret_provided = "secretKey" in body
    if not item["accessKey"]:
        raise ValueError("访问密钥不能为空")
    if secret_provided and not item["secretKey"] and not target.get("secretKeyEnc"):
        raise ValueError("秘密密钥不能为空")
    stored = {k: v for k, v in item.items() if k != "secretKey"}
    if secret_provided and item["secretKey"]:
        stored["secretKeyEnc"] = encrypt_secret(item["secretKey"]) or None
    else:
        stored["secretKeyEnc"] = target.get("secretKeyEnc")
    endpoints[endpoints.index(target)] = stored
    row["endpoints"] = endpoints
    _save(row)
    return {**item, "secretKey": ""}


def delete_endpoint(endpoint_id: str) -> None:
    row = _row()
    endpoints = [e for e in (row.get("endpoints") or []) if str(e.get("id")) != endpoint_id]
    row["endpoints"] = endpoints
    if row.get("activeEndpoint") == endpoint_id:
        row["activeEndpoint"] = endpoints[0]["id"] if endpoints else None
    _save(row)


def activate_endpoint(endpoint_id: str) -> dict:
    row = _row()
    if not any(str(e.get("id")) == endpoint_id for e in row.get("endpoints") or []):
        raise LookupError("存储端点不存在")
    row["activeEndpoint"] = endpoint_id
    _save(row)
    return row

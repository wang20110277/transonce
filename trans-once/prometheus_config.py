"""Prometheus 监控集成配置：从 platform_settings 读取，落库而非 .env。

与 storage_config（MinIO）同口径的平台级集成：
- 配置段结构（platform_settings.key = 'prometheus'）：
    {
      "endpoints": [
        {"id": "uuid", "name": "公司 Prometheus", "baseUrl": "http://…:9090",
         "username": "…", "passwordEnc": "…", "insecureTls": false}
      ],
      "activeEndpoint": "<uuid>",
    }
- 读取侧（prometheus_client）：DB 有激活端点 → 用它；无配置 → 明确报
  「未配置」引导到集成配置页，不回退 .env；
- 写入侧：Basic Auth 密码加密落库（passwordEnc），读取永远不给明文
  （接口只回掩码）；
- 同一时间只有一个激活端点；告警同步（routers/prometheus.py）与
  监控查询代理都只走激活端点。
"""
from __future__ import annotations

import uuid as _uuid

import db
from psycopg2.extras import Json
from security import decrypt_secret, encrypt_secret

PROMETHEUS_KEY = "prometheus"


def _row() -> dict:
    r = db.fetch_one(
        "SELECT value FROM platform_settings WHERE key = %s", (PROMETHEUS_KEY,)
    )
    return dict(r["value"]) if r and r.get("value") else {}


def _normalize_endpoint(raw: dict) -> dict:
    """校验并规整端点字段；password 仅在写入路径短暂出现。

    baseUrl 规则与 gitlab_client.normalize_base_url 一致：缺协议时补
    http://（内网 Prometheus 常见），主机名不能为空。
    """
    base_url = str(raw.get("baseUrl") or "").strip().rstrip("/")
    if not base_url:
        raise ValueError("Prometheus 地址不能为空")
    if not base_url.startswith(("http://", "https://")):
        base_url = "http://" + base_url
    if "://" not in base_url:
        raise ValueError("Prometheus 地址格式不正确")
    insecure_tls = base_url.startswith("http://") and bool(raw.get("insecureTls"))
    # https:// 地址永远走校验；http:// + 显式勾选跳过校验（自签/IP 证书场景）。
    return {
        "id": str(raw.get("id") or _uuid.uuid4()),
        "name": str(raw.get("name") or "").strip() or base_url,
        "baseUrl": base_url,
        "username": str(raw.get("username") or "").strip(),
        "password": str(raw.get("password") or ""),  # 仅写入路径出现
        "insecureTls": bool(insecure_tls),
    }


def list_endpoints() -> list[dict]:
    """存库端点（含解密后的 password，仅后端内部使用）。"""
    out = []
    for raw in _row().get("endpoints") or []:
        out.append({
            "id": str(raw.get("id")),
            "name": raw.get("name") or "",
            "baseUrl": raw.get("baseUrl") or "",
            "username": raw.get("username") or "",
            "password": decrypt_secret(raw.get("passwordEnc")) or "",
            "insecureTls": bool(raw.get("insecureTls")),
        })
    return out


def active_endpoint() -> dict | None:
    """当前激活端点；无配置/无激活 → None（调用方明确报「未配置」）。"""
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
        (PROMETHEUS_KEY, Json(row)),
    )


def create_endpoint(body: dict) -> dict:
    item = _normalize_endpoint(body)
    if not item["baseUrl"]:
        raise ValueError("Prometheus 地址不能为空")
    row = _row()
    endpoints = list(row.get("endpoints") or [])
    stored = {k: v for k, v in item.items() if k != "password"}
    stored["passwordEnc"] = encrypt_secret(item["password"]) or None
    endpoints.append(stored)
    row["endpoints"] = endpoints
    if not row.get("activeEndpoint"):
        row["activeEndpoint"] = item["id"]  # 首个端点自动激活
    _save(row)
    return {**item, "password": ""}


def update_endpoint(endpoint_id: str, body: dict) -> dict:
    row = _row()
    endpoints = list(row.get("endpoints") or [])
    target = next((e for e in endpoints if str(e.get("id")) == endpoint_id), None)
    if target is None:
        raise LookupError("Prometheus 端点不存在")
    # password 三态：未传 → 保留原密文；空串 → 清空；传值 → 替换。
    password_provided = "password" in body
    merged = {
        "id": endpoint_id,
        "name": body.get("name", target.get("name")),
        "baseUrl": body.get("baseUrl", target.get("baseUrl")),
        "username": body.get("username", target.get("username")),
        "password": body.get("password") if password_provided else None,
        "insecureTls": bool(body.get("insecureTls", target.get("insecureTls"))),
    }
    item = _normalize_endpoint(merged)
    if not item["name"]:
        item["name"] = item["baseUrl"]
    stored = {k: v for k, v in item.items() if k != "password"}
    if password_provided and item["password"]:
        stored["passwordEnc"] = encrypt_secret(item["password"]) or None
    else:
        stored["passwordEnc"] = target.get("passwordEnc")
    endpoints[endpoints.index(target)] = stored
    row["endpoints"] = endpoints
    _save(row)
    return {**item, "password": ""}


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
        raise LookupError("Prometheus 端点不存在")
    row["activeEndpoint"] = endpoint_id
    _save(row)
    return row

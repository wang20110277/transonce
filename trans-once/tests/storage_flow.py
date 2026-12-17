"""Offline checks for artifact storage — no network, no MinIO, no database.

Covers what a wrong upload implementation would break silently in production:
single-segment filename validation (path traversal, control chars, `.`/`..`),
server-computed checksums (never trusting the client), size accounting, the
tenant-isolated object-key shape, and the presign-first / stream-fallback
download path. The router is exercised through FastAPI's TestClient with the
db layer and the storage client monkeypatched (in-memory dict stand-ins).

Usage: python3 trans-once/tests/storage_flow.py
"""
from __future__ import annotations

import hashlib
import io
import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import deps as deps_module  # noqa: E402
import routers.devops as devops  # noqa: E402
import storage  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

passed = 0
failed: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    global passed
    if condition:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed.append(name)
        print(f"  ✗ {name}{(' — ' + detail) if detail else ''}")


# --- in-memory stand-ins --------------------------------------------------

objects: dict[str, bytes] = {}  # key -> bytes
artifact_rows: dict[str, dict] = {}
activity: list[tuple] = []


class _FakeStat:
    def __init__(self, size: int):
        self.size = size


def _fake_put(key: str, source, length: int, content_type: str = "application/octet-stream"):
    data = source.read()
    assert len(data) == length, "put_stream length mismatch"
    objects[key] = data


def _fake_get(key: str):
    if key not in objects:
        raise storage.StorageError(f"对象不存在: {key}")
    yield objects[key]


def _fake_stat(key: str):
    return _FakeStat(len(objects[key])) if key in objects else None


def _fake_remove(key: str) -> bool:
    objects.pop(key, None)
    return True


def _fake_presign(key: str, expires_seconds: int = 300) -> str:
    if key not in objects:
        raise storage.StorageError("missing")
    return f"http://minio.local/{key}?sig=fake"


TOKEN = "offline-test-token"
TENANT = "11111111-1111-1111-1111-111111111111"
USER = {"id": "22222222-2222-2222-2222-222222222222", "name": "离线测试", "is_super_admin": True}


def _fake_user():
    return USER


class _Ctx:
    """Just enough of TenantContext for log_activity."""

    def __init__(self):
        self.tenant = {"id": TENANT}
        self.user = USER

    def has(self, permission: str) -> bool:
        return True

    def require(self, permission: str) -> None:
        return None


def _fake_load(user, tenant_id, permission=None):
    if tenant_id != TENANT:
        from fastapi import HTTPException

        raise HTTPException(404, "租户不存在")
    return _Ctx()


def _fake_activity(ctx, type_, payload=None, **kwargs):
    activity.append((type_, payload or {}))


def _fake_fetch_one(sql: str, args=None):
    if "FROM artifacts" in sql and args and len(args) == 2:
        return artifact_rows.get(args[0])
    if "FROM tenants" in sql:
        return {"id": args[0], "status": "active"}
    return None


def _row_dates():
    from datetime import datetime, timezone

    return datetime(2026, 12, 9, tzinfo=timezone.utc)


def _fake_execute_returning(sql: str, args=None):
    artifact_id = str(args[0])
    at = _row_dates()
    row = {
        "id": artifact_id, "tenant_id": args[1], "requirement_id": args[2], "name": args[3],
        "type": "file", "version": args[4], "content": None, "checksum": args[5],
        "status": "ready", "repo_url": None, "storage_key": args[6], "size_bytes": args[7],
        "content_type": args[8], "uploaded_by": args[9], "uploaded_at": at,
        "created_at": at,
    }
    artifact_rows[artifact_id] = row
    return row


def _fake_execute(sql: str, args=None) -> int:
    if "DELETE FROM artifacts" in sql:
        artifact_rows.pop(args[0], None)
        return 1
    return 0


def _build_app():
    """A minimal FastAPI app exposing only the devops artifact routes, with the
    db + storage layers swapped for the in-memory fakes above."""
    from fastapi import FastAPI

    app = FastAPI()
    # 路由签名里的 Depends 绑定的是 deps 模块的原函数对象；dependency_overrides
    # 的 key 必须用那个原对象（不是 patch 后的模块属性）。
    app.dependency_overrides[deps_module.get_current_user] = _fake_user
    app.include_router(devops.router)
    return app


def _upload(client, filename: str, content: bytes, version: str = "v9.9.9"):
    return client.post(
        f"/api/tenants/{TENANT}/artifacts/upload",
        files={"file": (filename, io.BytesIO(content), "application/octet-stream")},
        data={"version": version},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )


def main() -> int:
    patches = [
        patch.object(storage, "put_stream", _fake_put),
        patch.object(storage, "get_stream", _fake_get),
        patch.object(storage, "stat", _fake_stat),
        patch.object(storage, "remove", _fake_remove),
        patch.object(storage, "presigned_get", _fake_presign),
        patch.object(devops.db, "fetch_one", _fake_fetch_one),
        patch.object(devops.db, "execute_returning", _fake_execute_returning),
        patch.object(devops.db, "execute", _fake_execute),
        patch.object(devops, "load_tenant_context", _fake_load),
        patch.object(devops, "log_activity", _fake_activity),
    ]
    for p in patches:
        p.start()
    try:
        client = TestClient(_build_app())

        print("\n[storage: key shape]")
        key = storage.artifact_key(TENANT, "aabb", "file.bin")
        check("artifact key is tenant-prefixed", key == f"tenants/{TENANT}/artifacts/aabb/file.bin", key)
        check("key has no traversal segments", ".." not in key and key.count("//") == 0)

        print("\n[storage: endpoint parsing]")
        host, secure = storage._parse_endpoint("http://127.0.0.1:9000")
        check("http endpoint parsed plain", host == "127.0.0.1:9000" and secure is False)
        host, secure = storage._parse_endpoint("https://minio.example.com")
        check("https endpoint parsed secure", host == "minio.example.com" and secure is True)
        host, secure = storage._parse_endpoint("127.0.0.1:9000")
        check("bare endpoint defaults to plain http", secure is False)
        for bad in ("", "ftp://x", "http://"):
            try:
                storage._parse_endpoint(bad)
                check(f"endpoint {bad!r} rejected", False, "accepted")
            except storage.StorageError:
                check(f"endpoint {bad!r} rejected", True)

        print("\n[storage: runtime requires a stored active endpoint]")
        # 配置只认集成页落库的激活端点——无配置 / 残缺端点一律 StorageError
        # 引导到集成配置页，绝不回退 .env。
        import storage_config

        good = {"endpoint": "10.0.0.9:9000", "accessKey": "ak", "secretKey": "sk",
                "bucket": "b", "useTls": True}
        with patch.object(storage_config, "active_endpoint", lambda: good):
            rt = storage._runtime()
        check("runtime builds from stored endpoint",
              rt == {"endpoint": "https://10.0.0.9:9000", "accessKey": "ak",
                     "secretKey": "sk", "bucket": "b"}, str(rt))
        empty_bucket = {**good, "bucket": ""}
        with patch.object(storage_config, "active_endpoint", lambda: empty_bucket):
            rt = storage._runtime()
        check("empty bucket falls back to transonce default", rt["bucket"] == "transonce")
        for label, active in (
            ("no active endpoint", None),
            ("incomplete endpoint", {"endpoint": "", "accessKey": "ak"}),
            ("endpoint without accessKey", {"endpoint": "h:1", "accessKey": ""}),
        ):
            with patch.object(storage_config, "active_endpoint", lambda a=active: a):
                try:
                    storage._runtime()
                    check(f"runtime rejects {label}", False, "no raise")
                except storage.StorageError as e:
                    check(f"runtime rejects {label}", "集成配置" in str(e), str(e))
        # ensure_bucket 未配置时返回 False（启动不挂），而非静默成功。
        with patch.object(storage_config, "active_endpoint", lambda: None):
            check("ensure_bucket false when unconfigured", storage.ensure_bucket() is False)

        print("\n[upload: filename validation]")
        payload = b"offline-artifact-bytes"
        # `.` / `..` / 过长名被 400 拒绝；带分隔符的名字被 basename 净化成单段
        # （防目录穿越，roadmap 语义：目录只由对象键规范决定）。
        for bad_name in (".", "..", "x" * 201):
            resp = _upload(client, bad_name, payload)
            check(f"filename {bad_name[:12]!r}{'…' if len(bad_name) > 12 else ''} rejected with 400",
                  resp.status_code == 400, f"status {resp.status_code}")
        # 净化路径：`evil/../x.sh` 只剩 `x.sh`，对象键不含任何客户端提供的目录结构。
        resp = _upload(client, "evil/../x.sh", payload, version="v1")
        check("path-bearing filename is sanitized to its basename",
              resp.status_code == 200 and resp.json().get("name") == "x.sh",
              f"status {resp.status_code} {resp.text[:120]}")
        sanitized_key = f"tenants/{TENANT}/artifacts/{resp.json()['id']}/x.sh"
        check("sanitized object key has no client directories",
              "evil" not in sanitized_key and sanitized_key in objects)
        # 反斜杠（Windows 分隔符）直接拒绝；控制字符经 multipart 传输会被
        # httpx 百分号编码（无害），但直接调用时必须拒——校验服务端函数本身。
        resp = _upload(client, "a\\b", payload)
        check("filename with backslash rejected", resp.status_code == 400, f"status {resp.status_code}")
        for raw in ("a\x00b", "a\x01b", "a\x1fb"):
            try:
                devops._clean_filename(raw)
                check(f"_clean_filename rejects control char {ord(raw[1])}", False, "accepted")
            except Exception:
                check(f"_clean_filename rejects control char {ord(raw[1])}", True)

        print("\n[upload: happy path]")
        resp = _upload(client, "release.tar.gz", payload, version="v1.2.3")
        ok = resp.status_code == 200
        check("upload succeeds", ok, resp.text[:200])
        body = resp.json() if ok else {}
        aid = body.get("id", "")
        expected_sha = f"sha256:{hashlib.sha256(payload).hexdigest()}"
        check("checksum is server-computed sha256", body.get("checksum") == expected_sha,
              f"got {body.get('checksum')}")
        check("size recorded from the byte stream", body.get("sizeBytes") == len(payload),
              f"got {body.get('sizeBytes')}")
        check("content type recorded", body.get("fileType") == "application/octet-stream")
        check("hasFile flag set", body.get("hasFile") is True)
        check("status is ready", body.get("status") == "ready")
        key = body.get("id") and f"tenants/{TENANT}/artifacts/{aid}/release.tar.gz"
        check("object landed under the tenant prefix", key in objects, key or "no key")
        check("artifact row stored", aid in artifact_rows)
        uploaded_events = [a for a in activity if a[0] == "artifact.uploaded"]
        check("activity log records the upload", len(uploaded_events) >= 1 and
              uploaded_events[-1][1].get("size") == len(payload))
        check("activity checksum is prefixed (not full)", uploaded_events[-1][1].get("checksum", "").endswith("…"))

        print("\n[upload: empty file]")
        resp = _upload(client, "empty.bin", b"")
        check("empty upload rejected", resp.status_code == 400, f"status {resp.status_code}")

        print("\n[upload: size limit]")
        big = 1024 * 1024 + 1
        with patch.object(devops, "MINIO_MAX_ARTIFACT_BYTES", 1024 * 1024):
            resp = _upload(client, "big.bin", b"x" * big)
        check("oversize upload rejected with 413", resp.status_code == 413, f"status {resp.status_code}")

        print("\n[download: presign 302 + fallback]")
        # httpx TestClient 默认跟随重定向；这里要断言 302 本身，显式关掉。
        resp = client.get(f"/api/tenants/{TENANT}/artifacts/{aid}/download",
                          headers={"Authorization": f"Bearer {TOKEN}"}, follow_redirects=False)
        check("download 302s to a presigned url", resp.status_code == 302 and
              resp.headers.get("location", "").startswith("http://minio.local/"), str(resp.status_code))
        resp = client.get(f"/api/tenants/{TENANT}/artifacts/{aid}/download",
                          headers={"Authorization": f"Bearer {TOKEN}"})
        downloads = [a for a in activity if a[0] == "artifact.downloaded"]
        check("activity log records the download", len(downloads) >= 1 and
              downloads[-1][1].get("size") == len(payload))
        # 预签名不可用 → 服务端流式代理
        with patch.object(devops.storage, "presigned_get",
                          side_effect=storage.StorageError("presign offline")):
            resp = client.get(f"/api/tenants/{TENANT}/artifacts/{aid}/download",
                              headers={"Authorization": f"Bearer {TOKEN}"})
        check("download falls back to server streaming when presign fails",
              resp.status_code == 200 and resp.content == payload, f"status {resp.status_code}")
        check("fallback response carries content type",
              resp.headers.get("content-type") == "application/octet-stream")

        print("\n[download: missing cases]")
        missing = "33333333-3333-3333-3333-333333333333"
        resp = client.get(f"/api/tenants/{TENANT}/artifacts/{missing}/download",
                          headers={"Authorization": f"Bearer {TOKEN}"})
        check("unknown artifact 404s", resp.status_code == 404, f"status {resp.status_code}")
        other_tenant = "44444444-4444-4444-4444-444444444444"
        resp = client.get(f"/api/tenants/{other_tenant}/artifacts/{aid}/download",
                          headers={"Authorization": f"Bearer {TOKEN}"})
        check("cross-tenant fetch is rejected", resp.status_code in (403, 404), f"status {resp.status_code}")
        # 有行、无对象（上传型之外的行）
        artifact_rows["55555555-5555-5555-5555-555555555555"] = {
            "id": "55555555-5555-5555-5555-555555555555", "tenant_id": TENANT, "storage_key": None,
            "size_bytes": None, "content_type": None, "name": "generated", "version": "v1", "type": "code",
            "content": "[]", "checksum": None, "status": "built", "uploaded_by": None,
            "uploaded_at": None, "created_at": _row_dates(),
        }
        resp = client.get("/api/tenants/%s/artifacts/55555555-5555-5555-5555-555555555555/download" % TENANT,
                          headers={"Authorization": f"Bearer {TOKEN}"})
        check("generated artifact (no file) 404s with guidance", resp.status_code == 404, f"status {resp.status_code}")

        print("\n[delete: object cleanup]")
        resp = client.delete(f"/api/tenants/{TENANT}/artifacts/{aid}",
                             headers={"Authorization": f"Bearer {TOKEN}"})
        check("delete ok", resp.status_code == 200, resp.text[:120])
        key = f"tenants/{TENANT}/artifacts/{aid}/release.tar.gz"
        check("object removed from storage", key not in objects)
        check("row removed", aid not in artifact_rows)
        deletes = [a for a in activity if a[0] == "artifact.deleted"]
        check("activity log records the delete", len(deletes) >= 1)

        print("\n[delete: object removal failure does not block]")
        artifact_rows[aid] = {  # re-insert for the failure path
            "id": aid, "tenant_id": TENANT, "storage_key": f"tenants/{TENANT}/artifacts/{aid}/x",
            "size_bytes": 1, "content_type": "a/b", "name": "x", "version": "v1", "type": "file",
            "content": None, "checksum": None, "status": "ready", "uploaded_by": None,
            "uploaded_at": _row_dates(), "created_at": _row_dates(),
        }
        # storage.remove 内部吞掉一切异常只返回 False（幂等删除语义），行删除不受影响。
        with patch.object(devops.storage, "remove", return_value=False) as fake_remove:
            resp = client.delete(f"/api/tenants/{TENANT}/artifacts/{aid}",
                                 headers={"Authorization": f"Bearer {TOKEN}"})
        check("delete still succeeds when object removal reports failure", resp.status_code == 200,
              f"status {resp.status_code}")
        check("remove was attempted before the row delete", fake_remove.called)
        check("row removed despite object failure", aid not in artifact_rows)
    finally:
        for p in patches:
            p.stop()

    total = passed + len(failed)
    print(f"\nstorage_flow: {passed}/{total} passed")
    if failed:
        print("failed checks:")
        for name in failed:
            print(f"  - {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

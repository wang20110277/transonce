"""MinIO (S3) object storage for uploaded artifacts.

A thin, lazily-created singleton around the `minio` package. Only four
operations are exposed on purpose:

    put_stream / get_stream / presigned_get / remove

Object keys follow `tenants/{tenant_id}/artifacts/{artifact_id}/{filename}` —
tenant isolation comes from the key prefix plus server-side access checks in
the router (never from bucket boundaries, and never from client-side links).

配置来源（`_runtime()`）：集成配置页落库的激活端点优先；没有落库配置时
回退 .env 的 MINIO_*（存量部署零变化）。DB 配置变化后调用方需
`reset_client()` 重建缓存客户端。

All errors surface as `StorageError` so callers can map them to 5xx without
importing minio internals.
"""
from __future__ import annotations

import logging
from typing import BinaryIO, Iterator
from urllib.parse import urlsplit

from config import (
    MINIO_ACCESS_KEY,
    MINIO_BUCKET,
    MINIO_ENDPOINT,
    MINIO_PRESIGN_SECONDS,
    MINIO_SECRET_KEY,
)

log = logging.getLogger("transonce.storage")


class StorageError(RuntimeError):
    """Any failure talking to the object store."""


def _runtime() -> dict:
    """Resolve the active runtime config: DB (integrations page) over .env.

    Returns {"endpoint": http(s)://… or host:port, "accessKey", "secretKey",
    "bucket"}. The DB probe never raises — a broken settings row falls back
    to the env config instead of taking artifact upload down with it.
    """
    try:
        import storage_config

        active = storage_config.active_endpoint()
        if active and active.get("endpoint") and active.get("accessKey"):
            scheme = "https" if active.get("useTls") else "http"
            return {
                "endpoint": f"{scheme}://{active['endpoint']}",
                "accessKey": active["accessKey"],
                "secretKey": active["secretKey"],
                "bucket": active.get("bucket") or MINIO_BUCKET,
            }
    except Exception as e:  # noqa: BLE001 - settings row is best-effort
        log.warning("storage settings probe failed, falling back to env: %s", e)
    return {
        "endpoint": MINIO_ENDPOINT,
        "accessKey": MINIO_ACCESS_KEY,
        "secretKey": MINIO_SECRET_KEY,
        "bucket": MINIO_BUCKET,
    }


def _parse_endpoint(endpoint: str) -> tuple[str, bool]:
    """Accept `http://host:port`, `https://host:port` or bare `host:port`.

    Returns (host:port, secure). Bare endpoints default to plain HTTP so the
    local docker-compose MinIO (127.0.0.1:9000) works either way.
    """
    endpoint = (endpoint or "").strip()
    if not endpoint:
        raise StorageError("MINIO_ENDPOINT 未配置")
    if "://" in endpoint:
        parts = urlsplit(endpoint)
        if parts.scheme not in ("http", "https"):
            raise StorageError(f"MINIO_ENDPOINT 协议不支持: {endpoint}")
        host = parts.netloc or parts.hostname
        if not host:
            raise StorageError(f"MINIO_ENDPOINT 缺少主机: {endpoint}")
        return host, parts.scheme == "https"
    return endpoint, False


_client = None
_client_key: tuple[str, str, str] | None = None  # endpoint/access/bucket identity


def client():
    """Lazily build (and cache) the Minio client. Re-created when the active
    config changes (DB activation switch or env), which also keeps offline
    tests that monkeypatch config happy."""
    global _client, _client_key
    rt = _runtime()
    key = (rt["endpoint"], rt["accessKey"], rt["bucket"])
    if _client is None or key != _client_key:
        try:
            from minio import Minio
        except ImportError as e:  # pragma: no cover - dependency declared
            raise StorageError("缺少 minio 依赖（pip install minio）") from e
        host, secure = _parse_endpoint(rt["endpoint"])
        _client = Minio(host, access_key=rt["accessKey"], secret_key=rt["secretKey"], secure=secure)
        _client_key = key
    return _client


def _bucket() -> str:
    return _runtime()["bucket"]


def reset_client() -> None:
    """Drop the cached client (used by tests and after config changes)."""
    global _client, _client_key
    _client = None
    _client_key = None


def ensure_bucket() -> bool:
    """Idempotently create the configured bucket. Returns True on success,
    False when the store is unreachable (startup must stay non-fatal)."""
    try:
        c = client()
        if not c.bucket_exists(_bucket()):
            c.make_bucket(_bucket())
            log.info("created MinIO bucket %s", _bucket())
        return True
    except Exception as e:  # noqa: BLE001 - health probe, never fatal
        log.warning("MinIO bucket check failed: %s", e)
        return False


def artifact_key(tenant_id: str, artifact_id: str, filename: str) -> str:
    """Object key for an uploaded artifact file (tenant-prefixed)."""
    return f"tenants/{tenant_id}/artifacts/{artifact_id}/{filename}"


def put_stream(key: str, source: BinaryIO, length: int, content_type: str = "application/octet-stream") -> None:
    """Stream an already-spooled file into the bucket. `length` must be exact —
    the router computes it from the spooled tempfile, not the client."""
    from minio.error import MinioException

    try:
        client().put_object(_bucket(), key, source, length, content_type=content_type)
    except Exception as e:
        raise StorageError(f"上传对象存储失败: {e}") from e
    finally:
        source.close() if hasattr(source, "close") else None


def get_stream(key: str) -> Iterator[bytes]:
    """Yield the object's bytes in chunks (server-side streaming proxy)."""
    from minio.error import MinioException

    try:
        response = client().get_object(_bucket(), key)
    except MinioException as e:
        raise StorageError(f"对象不存在或不可读: {e}") from e
    except Exception as e:
        raise StorageError(f"读取对象存储失败: {e}") from e
    try:
        yield from response.stream(1024 * 1024)
    except Exception as e:
        raise StorageError(f"读取对象存储中断: {e}") from e
    finally:
        try:
            response.close()
            response.release_conn()
        except Exception:
            pass


def stat(key: str) -> dict | None:
    """HEAD the object: size + content type, or None when missing."""
    try:
        return client().stat_object(_bucket(), key)
    except Exception:
        return None


def presigned_get(key: str, expires_seconds: int = MINIO_PRESIGN_SECONDS) -> str:
    """Time-limited GET URL handed out via 302 redirect."""
    from datetime import timedelta

    try:
        return client().presigned_get_object(
            _bucket(), key, expires=timedelta(seconds=expires_seconds)
        )
    except Exception as e:
        raise StorageError(f"生成下载链接失败: {e}") from e


def remove(key: str) -> bool:
    """Delete an object; missing objects are fine. Returns False only when the
    delete call itself failed — callers log and continue (idempotent removal)."""
    try:
        client().remove_object(_bucket(), key)
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("remove %s failed (row deletion continues): %s", key, e)
        return False

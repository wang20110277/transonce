"""Environments (human-managed IP/secrets), artifacts, CI/CD, deployments,
monitoring and alerting."""
import hashlib
import os
import tempfile
from datetime import datetime, timezone

from fastapi import APIRouter, Body, Depends, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import RedirectResponse, StreamingResponse
from psycopg2.extras import Json

import alert_notify
import db
import net_guard
import notifiers
import orchestration
import serializers
import storage
import urllib.parse
import uuid
from config import MINIO_MAX_ARTIFACT_BYTES
from deps import get_current_user, load_tenant_context, log_activity
from security import decrypt_secret, encrypt_secret

router = APIRouter(prefix="/api/tenants/{tenant_id}", tags=["devops"])


def _env_or_404(tenant_id: str, environment_id: str) -> dict:
    row = db.fetch_one(
        "SELECT * FROM environments WHERE id=%s AND tenant_id=%s", (environment_id, tenant_id)
    )
    if not row:
        raise HTTPException(404, "环境不存在")
    return row


OS_TYPES = ("linux", "windows")

# --- environments --------------------------------------------------------

@router.get("/environments")
def list_environments(tenant_id: str, user: dict = Depends(get_current_user)):
    load_tenant_context(user, tenant_id, "environments")
    rows = db.fetch_all(
        "SELECT * FROM environments WHERE tenant_id=%s ORDER BY created_at", (tenant_id,)
    )
    return [serializers.environment(r) for r in rows]


@router.post("/environments")
def create_environment(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "env.manage")
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "请输入环境名称")
    os_type = body.get("osType") or "linux"
    if os_type not in OS_TYPES:
        raise HTTPException(400, "操作系统仅支持 Linux 或 Windows")
    row = db.execute_returning(
        """INSERT INTO environments
           (tenant_id, name, kind, base_url, ip, username, password_enc, config, managed_by, os_type)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
        (
            tenant_id, name, body.get("kind") or "test", body.get("baseUrl"), body.get("ip"),
            body.get("username"), encrypt_secret(body.get("password")),
            Json(body.get("config") or {}), user["id"], os_type,
        ),
    )
    log_activity(ctx, "environment.created", {"name": name, "kind": row["kind"]})
    return serializers.environment(row)


@router.patch("/environments/{environment_id}")
def update_environment(tenant_id: str, environment_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "env.manage")
    env = _env_or_404(tenant_id, environment_id)
    os_type = body.get("osType") or env.get("os_type") or "linux"
    if os_type not in OS_TYPES:
        raise HTTPException(400, "操作系统仅支持 Linux 或 Windows")
    password_enc = encrypt_secret(body["password"]) if body.get("password") else env.get("password_enc")
    row = db.execute_returning(
        """UPDATE environments
           SET name=%s, kind=%s, base_url=%s, ip=%s, username=%s, password_enc=%s, config=%s, os_type=%s
           WHERE id=%s AND tenant_id=%s RETURNING *""",
        (
            body.get("name") or env["name"], body.get("kind", env["kind"]),
            body.get("baseUrl", env.get("base_url")), body.get("ip", env.get("ip")),
            body.get("username", env.get("username")), password_enc,
            Json(body.get("config") if body.get("config") is not None else env.get("config") or {}),
            os_type, environment_id, tenant_id,
        ),
    )
    log_activity(ctx, "environment.updated", {"name": row["name"]})
    return serializers.environment(row)


@router.delete("/environments/{environment_id}")
def delete_environment(tenant_id: str, environment_id: str, user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "env.manage")
    env = _env_or_404(tenant_id, environment_id)
    db.execute("DELETE FROM environments WHERE id=%s AND tenant_id=%s", (environment_id, tenant_id))
    log_activity(ctx, "environment.deleted", {"name": env["name"]})
    return {"ok": True}


@router.post("/environments/{environment_id}/reveal")
def reveal_password(tenant_id: str, environment_id: str, user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "secret.read")
    env = _env_or_404(tenant_id, environment_id)
    log_activity(ctx, "environment.secret_revealed", {"name": env["name"]})
    return {"password": decrypt_secret(env.get("password_enc"))}


# --- artifacts -----------------------------------------------------------

@router.get("/artifacts")
def list_artifacts(
    tenant_id: str,
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: dict = Depends(get_current_user),
):
    load_tenant_context(user, tenant_id, "artifacts")
    rows = db.fetch_all(
        "SELECT * FROM artifacts WHERE tenant_id=%s ORDER BY created_at DESC LIMIT %s OFFSET %s",
        (tenant_id, limit, offset),
    )
    return [serializers.artifact(r) for r in rows]


@router.get("/artifacts/{artifact_id}")
def get_artifact(tenant_id: str, artifact_id: str, user: dict = Depends(get_current_user)):
    load_tenant_context(user, tenant_id, "artifacts")
    row = db.fetch_one("SELECT * FROM artifacts WHERE id=%s AND tenant_id=%s", (artifact_id, tenant_id))
    if not row:
        raise HTTPException(404, "制品不存在")
    return serializers.artifact(row)


@router.delete("/artifacts/{artifact_id}")
def delete_artifact(tenant_id: str, artifact_id: str, user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "artifacts")
    artifact = _artifact_or_404(tenant_id, artifact_id)
    # 对象删除失败只记日志不阻断行删除（storage.remove 内部已吞掉异常）。
    if artifact.get("storage_key"):
        storage.remove(artifact["storage_key"])
    db.execute("DELETE FROM artifacts WHERE id=%s AND tenant_id=%s", (artifact_id, tenant_id))
    log_activity(ctx, "artifact.deleted", {"artifactId": artifact_id, "name": artifact["name"]})
    return {"ok": True}


def _artifact_or_404(tenant_id: str, artifact_id: str) -> dict:
    row = db.fetch_one("SELECT * FROM artifacts WHERE id=%s AND tenant_id=%s", (artifact_id, tenant_id))
    if not row:
        raise HTTPException(404, "制品不存在")
    return row


def _clean_filename(raw: str) -> str:
    """单段文件名校验：拒绝空名、路径分隔符、`.`/`..` 与控制字符。

    语义沿用 sidebar 的 assertSingleSegmentName：上传的文件名永远只是一个段，
    绝不带目录结构——目录由对象键规范 `tenants/{tid}/artifacts/{aid}/` 决定。
    """
    name = (raw or "").strip()
    if not name or name in (".", ".."):
        raise HTTPException(400, "文件名不能为空")
    if "/" in name or "\\" in name or "\x00" in name:
        raise HTTPException(400, "文件名不能包含路径分隔符")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise HTTPException(400, "文件名不能包含控制字符")
    if len(name) > 200:
        raise HTTPException(400, "文件名过长（≤200 字符）")
    return name


@router.post("/artifacts/upload")
async def upload_artifact(
    tenant_id: str,
    file: UploadFile = File(...),
    version: str = Form(default=""),
    requirementId: str | None = Form(default=None),
    user: dict = Depends(get_current_user),
):
    """multipart 流式接收：先落 tempfile（绝不全量读内存），SHA-256 边读边算，
    再 put_stream 进 MinIO。checksum 以服务端实算为准，不信客户端声明。"""
    ctx = load_tenant_context(user, tenant_id, "artifact.upload")
    name = _clean_filename(os.path.basename(file.filename or ""))
    version = (version or "").strip() or "v0.1.0"
    content_type = (file.content_type or "application/octet-stream").strip() or "application/octet-stream"

    fd, spool_path = tempfile.mkstemp(prefix="artifact-", suffix=".part")
    sha = hashlib.sha256()
    size = 0
    try:
        with os.fdopen(fd, "wb") as spool:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MINIO_MAX_ARTIFACT_BYTES:
                    raise HTTPException(
                        413,
                        f"文件超出上限 {MINIO_MAX_ARTIFACT_BYTES // (1024 * 1024)} MiB",
                    )
                sha.update(chunk)
                spool.write(chunk)
        if size == 0:
            raise HTTPException(400, "上传的文件为空")
        artifact_id = uuid.uuid4()
        key = storage.artifact_key(tenant_id, str(artifact_id), name)
        with open(spool_path, "rb") as fh:
            storage.put_stream(key, fh, size, content_type)
    except HTTPException:
        raise
    except storage.StorageError as e:
        raise HTTPException(502, f"对象存储不可用：{e}") from e
    finally:
        try:
            os.unlink(spool_path)
        except OSError:
            pass
        await file.close()

    # 行先落库再暴露：对象已写入，行插入失败时对象成为孤儿——按键前缀可被
    # 管理端清理，但不阻塞主流程报错。
    try:
        row = db.execute_returning(
            """INSERT INTO artifacts
               (id, tenant_id, requirement_id, name, type, version, content, checksum,
                status, repo_url, storage_key, size_bytes, content_type, uploaded_by, uploaded_at)
               VALUES (%s, %s, %s, %s, 'file', %s, NULL, %s, 'ready', NULL, %s, %s, %s, %s, now())
               RETURNING *""",
            (
                str(artifact_id), tenant_id, requirementId, name, version,
                f"sha256:{sha.hexdigest()}", key, size, content_type, user["id"],
            ),
        )
    except Exception as e:
        storage.remove(key)  # 行没建成，回滚对象，不留孤儿
        raise HTTPException(500, f"制品记录写入失败: {e}") from e
    log_activity(ctx, "artifact.uploaded", {
        "artifactId": str(artifact_id), "name": name, "size": size,
        "checksum": f"sha256:{sha.hexdigest()[:16]}…", "version": version,
    })
    return serializers.artifact(row)


@router.get("/artifacts/{artifact_id}/download")
def download_artifact(tenant_id: str, artifact_id: str, user: dict = Depends(get_current_user)):
    """下载：优先 302 到 5 分钟有效的预签名 URL；预签名不可用时服务端流式代理。"""
    ctx = load_tenant_context(user, tenant_id, "artifacts")
    artifact = _artifact_or_404(tenant_id, artifact_id)
    if not artifact.get("storage_key"):
        raise HTTPException(404, "该制品没有上传文件（生成型制品请用「查看内容」）")
    log_activity(ctx, "artifact.downloaded", {
        "artifactId": str(artifact["id"]), "size": artifact.get("size_bytes"),
        "checksum": (artifact.get("checksum") or "")[:16] + "…",
    })
    name = artifact["name"]
    quoted = urllib.parse.quote(name)
    disposition = f"attachment; filename*=UTF-8''{quoted}"
    try:
        url = storage.presigned_get(artifact["storage_key"])
        return RedirectResponse(url, status_code=302)
    except storage.StorageError:
        # 预签名失败（如签名算法不可用）时退回服务端代理，保证下载总能走通。
        def stream():
            try:
                yield from storage.get_stream(artifact["storage_key"])
            except storage.StorageError as e:
                raise HTTPException(502, f"对象存储读取失败: {e}") from e

        return StreamingResponse(
            stream(),
            media_type=artifact.get("content_type") or "application/octet-stream",
            headers={"Content-Disposition": disposition},
        )


@router.get("/artifacts/{artifact_id}/file")
def artifact_file_info(tenant_id: str, artifact_id: str, user: dict = Depends(get_current_user)):
    """给前端判断用：这个制品有没有文件、多大、什么类型。"""
    load_tenant_context(user, tenant_id, "artifacts")
    artifact = _artifact_or_404(tenant_id, artifact_id)
    stat = storage.stat(artifact["storage_key"]) if artifact.get("storage_key") else None
    return {
        "hasFile": bool(artifact.get("storage_key")),
        "sizeBytes": artifact.get("size_bytes"),
        "contentType": artifact.get("content_type"),
        "objectExists": bool(stat),
    }


@router.post("/artifacts/{artifact_id}/release")
def release_artifact(tenant_id: str, artifact_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "deployment")
    artifact = db.fetch_one("SELECT * FROM artifacts WHERE id=%s AND tenant_id=%s", (artifact_id, tenant_id))
    if not artifact:
        raise HTTPException(404, "制品不存在")
    env = _env_or_404(tenant_id, body.get("environmentId"))
    return orchestration.deploy_artifact(ctx, artifact, env, body.get("notes"))


# --- pipelines -----------------------------------------------------------

@router.get("/pipelines")
def list_pipelines(
    tenant_id: str,
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: dict = Depends(get_current_user),
):
    load_tenant_context(user, tenant_id, "pipelines")
    rows = db.fetch_all(
        "SELECT * FROM pipelines WHERE tenant_id=%s ORDER BY created_at DESC LIMIT %s OFFSET %s",
        (tenant_id, limit, offset),
    )
    return [serializers.pipeline(r) for r in rows]


@router.post("/pipelines")
def create_pipeline(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "pipelines")
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "请输入流水线名称")
    project_id = body.get("projectId")
    if project_id and not db.fetch_one(
        "SELECT id FROM projects WHERE id=%s AND tenant_id=%s", (project_id, tenant_id)
    ):
        raise HTTPException(400, "项目不存在或不属于当前租户")
    jenkins_connection_id = body.get("jenkinsConnectionId") or None
    jenkins_job = (body.get("jenkinsJob") or "").strip() or None
    if jenkins_job and not jenkins_connection_id:
        raise HTTPException(400, "绑定 Jenkins 任务需要先选择连接")
    if jenkins_connection_id:
        if not db.fetch_one(
            "SELECT id FROM jenkins_connections WHERE id=%s AND tenant_id=%s",
            (jenkins_connection_id, tenant_id),
        ):
            raise HTTPException(400, "Jenkins 连接不存在或不属于当前租户")
    row = db.execute_returning(
        """INSERT INTO pipelines
           (tenant_id, project_id, name, description, stages, trigger,
            jenkins_connection_id, jenkins_job, created_by)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
        (
            tenant_id, body.get("projectId"), name, body.get("description"),
            Json(body.get("stages") or []), body.get("trigger") or "manual",
            jenkins_connection_id if jenkins_job else None, jenkins_job, user["id"],
        ),
    )
    log_activity(ctx, "pipeline.created", {"name": name, "jenkinsJob": jenkins_job})
    return serializers.pipeline(row)


@router.post("/pipelines/{pipeline_id}/run-sync")
def run_pipeline_sync(
    tenant_id: str, pipeline_id: str, user: dict = Depends(get_current_user)
):
    """同步 running 状态的 Jenkins run 到当前真实状态。"""
    ctx = load_tenant_context(user, tenant_id, "pipelines")
    pipeline = db.fetch_one("SELECT * FROM pipelines WHERE id=%s AND tenant_id=%s", (pipeline_id, tenant_id))
    if not pipeline:
        raise HTTPException(404, "流水线不存在")
    run = db.fetch_one(
        """SELECT * FROM pipeline_runs WHERE pipeline_id=%s AND tenant_id=%s
           AND status='running' ORDER BY started_at DESC LIMIT 1""",
        (pipeline_id, tenant_id),
    )
    if not run:
        raise HTTPException(400, "没有待同步的运行记录")
    return orchestration.sync_pipeline_run(ctx, run)


@router.delete("/pipelines/{pipeline_id}")
def delete_pipeline(tenant_id: str, pipeline_id: str, user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "pipelines")
    db.execute("DELETE FROM pipelines WHERE id=%s AND tenant_id=%s", (pipeline_id, tenant_id))
    log_activity(ctx, "pipeline.deleted", {"pipelineId": pipeline_id})
    return {"ok": True}


@router.post("/pipelines/{pipeline_id}/run")
def run_pipeline(tenant_id: str, pipeline_id: str, body: dict = Body(default={}), user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "pipelines")
    pipeline = db.fetch_one("SELECT * FROM pipelines WHERE id=%s AND tenant_id=%s", (pipeline_id, tenant_id))
    if not pipeline:
        raise HTTPException(404, "流水线不存在")
    return orchestration.run_pipeline(ctx, pipeline, body.get("artifactId"))


@router.get("/pipeline-runs")
def list_pipeline_runs(
    tenant_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: dict = Depends(get_current_user),
):
    load_tenant_context(user, tenant_id, "pipelines")
    rows = db.fetch_all(
        "SELECT * FROM pipeline_runs WHERE tenant_id=%s"
        " ORDER BY started_at DESC LIMIT %s OFFSET %s",
        (tenant_id, limit, offset),
    )
    return [serializers.pipeline_run(r) for r in rows]


# --- deployments ---------------------------------------------------------

@router.get("/deployments")
def list_deployments(
    tenant_id: str,
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: dict = Depends(get_current_user),
):
    load_tenant_context(user, tenant_id, "deployment")
    rows = db.fetch_all(
        """SELECT d.*, a.name AS artifact_name FROM deployments d
           LEFT JOIN artifacts a ON a.id=d.artifact_id
           WHERE d.tenant_id=%s ORDER BY d.deployed_at DESC LIMIT %s OFFSET %s""",
        (tenant_id, limit, offset),
    )
    return [serializers.deployment(r) for r in rows]


@router.post("/deployments")
def create_deployment(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "deployment")
    artifact = db.fetch_one(
        "SELECT * FROM artifacts WHERE id=%s AND tenant_id=%s", (body.get("artifactId"), tenant_id)
    )
    if not artifact:
        raise HTTPException(404, "制品不存在")
    env = _env_or_404(tenant_id, body.get("environmentId"))
    return orchestration.deploy_artifact(ctx, artifact, env, body.get("notes"))


# --- monitoring ----------------------------------------------------------

def _monitor_or_404(tenant_id: str, monitor_id: str) -> dict:
    row = db.fetch_one("SELECT * FROM monitors WHERE id=%s AND tenant_id=%s", (monitor_id, tenant_id))
    if not row:
        raise HTTPException(404, "监控项不存在")
    return row


def _validated_monitor_url(tenant_id: str, url: str) -> str:
    envs = db.fetch_all(
        "SELECT base_url, ip FROM environments WHERE tenant_id=%s", (tenant_id,)
    )
    try:
        return net_guard.validate_url(url, net_guard.targets_from_environments(envs))
    except net_guard.UnsafeTarget as e:
        raise HTTPException(400, f"监控地址不被允许：{e}") from e


@router.get("/monitors")
def list_monitors(
    tenant_id: str,
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: dict = Depends(get_current_user),
):
    load_tenant_context(user, tenant_id, "monitoring")
    rows = db.fetch_all(
        """SELECT m.*, e.name AS environment_name FROM monitors m
           LEFT JOIN environments e ON e.id=m.environment_id
           WHERE m.tenant_id=%s ORDER BY m.created_at LIMIT %s OFFSET %s""",
        (tenant_id, limit, offset),
    )
    return [serializers.monitor(r) for r in rows]


@router.post("/monitors")
def create_monitor(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "monitor.manage")
    env = None
    url = body.get("url")
    if body.get("environmentId"):
        env = _env_or_404(tenant_id, body["environmentId"])
        url = url or env.get("base_url") or (f"http://{env['ip']}" if env.get("ip") else None)
    if not url:
        raise HTTPException(400, "请提供监控 URL 或选择已配置访问地址的环境")
    url = _validated_monitor_url(tenant_id, url)
    name = (body.get("name") or "").strip() or f"{env['name'] if env else '服务'} 健康检查"
    row = db.execute_returning(
        """INSERT INTO monitors
           (tenant_id, environment_id, name, url, method, expected_status, interval_seconds, created_by)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
        (
            tenant_id, env["id"] if env else None, name, url, body.get("method") or "GET",
            body.get("expectedStatus") or 200, body.get("intervalSeconds") or 300, user["id"],
        ),
    )
    enriched = dict(row)
    enriched["environment_name"] = env["name"] if env else None
    log_activity(ctx, "monitor.created", {"name": name, "url": url})
    return serializers.monitor(enriched)


@router.patch("/monitors/{monitor_id}")
def update_monitor(tenant_id: str, monitor_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "monitor.manage")
    m = _monitor_or_404(tenant_id, monitor_id)
    url = _validated_monitor_url(tenant_id, body.get("url") or m["url"])
    row = db.execute_returning(
        """UPDATE monitors SET name=%s, url=%s, method=%s, expected_status=%s, interval_seconds=%s
           WHERE id=%s RETURNING *""",
        (
            body.get("name") or m["name"], url,
            body.get("method", m["method"]), body.get("expectedStatus", m["expected_status"]),
            body.get("intervalSeconds", m["interval_seconds"]), monitor_id,
        ),
    )
    log_activity(ctx, "monitor.updated", {"name": row["name"]})
    return serializers.monitor(row)


@router.delete("/monitors/{monitor_id}")
def delete_monitor(tenant_id: str, monitor_id: str, user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "monitor.manage")
    m = _monitor_or_404(tenant_id, monitor_id)
    db.execute("DELETE FROM monitors WHERE id=%s", (monitor_id,))
    log_activity(ctx, "monitor.deleted", {"name": m["name"]})
    return {"ok": True}


@router.post("/monitors/{monitor_id}/check")
def check_monitor(tenant_id: str, monitor_id: str, user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "monitoring")
    m = _monitor_or_404(tenant_id, monitor_id)
    return orchestration.check_monitor(ctx, m)


@router.post("/monitors/check-all")
def check_all(tenant_id: str, user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "monitoring")
    rows = db.fetch_all("SELECT * FROM monitors WHERE tenant_id=%s", (tenant_id,))
    out = []
    for m in rows:
        try:
            out.append(orchestration.check_monitor(ctx, m))
        except Exception:
            pass
    return out


# --- alert channels ------------------------------------------------------

def _channel_or_404(tenant_id: str, channel_id: str) -> dict:
    row = db.fetch_one(
        "SELECT * FROM alert_channels WHERE id=%s AND tenant_id=%s", (channel_id, tenant_id)
    )
    if not row:
        raise HTTPException(404, "告警通道不存在")
    return row


def _uuid_list(values, label: str) -> list[str]:
    """校验每一项都是合法的 UUID 字符串，去重并保持传入顺序。"""
    out: list[str] = []
    for value in values or []:
        try:
            out.append(str(uuid.UUID(str(value))))
        except (ValueError, AttributeError, TypeError):
            raise HTTPException(400, f"{label}里有无效的 ID") from None
    return list(dict.fromkeys(out))


def _channel_fields(body: dict, current: dict | None) -> dict:
    """校验新建 / 修改通道的请求体，返回要写入的列。`current` 为 None 表示新建。"""
    base = current or {}
    raw_name = body.get("name")
    if raw_name is not None and not isinstance(raw_name, str):
        raise HTTPException(400, "通道名称必须是字符串")
    name = (raw_name or base.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "请输入通道名称")
    if len(name) > 50:
        raise HTTPException(400, "通道名称不超过 50 个字")
    provider = body.get("provider") or base.get("provider")
    if provider not in notifiers.PROVIDERS:
        raise HTTPException(400, "不支持的平台，仅支持钉钉、企微、飞书")
    fields: dict = {"name": name, "provider": provider}
    raw_webhook = body.get("webhook")
    if raw_webhook is not None and not isinstance(raw_webhook, str):
        raise HTTPException(400, "Webhook 地址必须是字符串")
    webhook = (raw_webhook or "").strip()
    if webhook:
        # 夹了空白或控制字符的地址能通过解析，但发送前就会失败，异常文本还会带出路径里的凭证。
        if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in webhook):
            raise HTTPException(400, "Webhook 地址不能包含空白或控制字符")
        try:
            parts = urllib.parse.urlsplit(webhook)
        except ValueError as e:  # 例如 http://[
            raise HTTPException(400, "Webhook 地址格式不正确") from e
        # 内网地址放行（企业微信、飞书有私有化网关）：把地址自己的主机名放进白名单。
        host = (parts.hostname or "").strip("[]").lower()
        try:
            fields["webhook_enc"] = encrypt_secret(net_guard.validate_url(webhook, {host}))
        except net_guard.UnsafeTarget as e:
            raise HTTPException(400, f"Webhook 地址不被允许：{e}") from e
    elif current is None:
        raise HTTPException(400, "请输入 Webhook 地址")
    elif provider != current["provider"]:
        # 各平台的地址格式不同，换了平台还沿用旧地址只会在发送时失败。
        raise HTTPException(400, "更换平台时请重新填写 Webhook 地址")
    # 密钥三态：不传保留，空串清除，非空替换。
    if body.get("secret") is not None:
        secret = str(body["secret"]).strip()
        if secret and provider == "wecom":
            raise HTTPException(400, "企微群机器人不支持签名，无需填写密钥")
        fields["secret_enc"] = encrypt_secret(secret)
    elif provider == "wecom" and base.get("secret_enc"):
        # 企业微信不支持签名：换到企业微信而请求体没带密钥时，把原来的密钥一并清掉。
        fields["secret_enc"] = None
    if "enabled" in body:
        fields["enabled"] = bool(body.get("enabled"))
    if "events" in body:
        events = body.get("events")
        if not isinstance(events, dict) or set(events) - set(notifiers.EVENTS):
            raise HTTPException(400, "events 只能包含 monitor、manual、status")
        fields["events"] = {
            **notifiers.DEFAULT_EVENTS, **(base.get("events") or {}),
            **{key: bool(value) for key, value in events.items()},
        }
    return fields


@router.get("/alert-channels")
def list_alert_channels(tenant_id: str, user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id)
    # 只读接口：有告警中心权限即可（录入问题的弹窗要知道有没有可用通道）。
    if not (ctx.has("alerts") or ctx.has("alert.channel.manage")):
        raise HTTPException(403, "缺少权限: alerts")
    rows = db.fetch_all(
        "SELECT * FROM alert_channels WHERE tenant_id=%s ORDER BY created_at", (tenant_id,)
    )
    return [serializers.alert_channel(r) for r in rows]


@router.post("/alert-channels")
def create_alert_channel(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "alert.channel.manage")
    fields = _channel_fields(body, None)
    row = db.execute_returning(
        """INSERT INTO alert_channels
           (tenant_id, name, provider, webhook_enc, secret_enc, enabled, events, created_by)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
        (
            tenant_id, fields["name"], fields["provider"], fields["webhook_enc"],
            fields.get("secret_enc"), fields.get("enabled", True),
            Json(fields.get("events") or notifiers.DEFAULT_EVENTS), user["id"],
        ),
    )
    log_activity(ctx, "alert.channel.created",
                 {"channelId": row["id"], "name": row["name"], "provider": row["provider"]})
    return serializers.alert_channel(row)


@router.patch("/alert-channels/{channel_id}")
def update_alert_channel(tenant_id: str, channel_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "alert.channel.manage")
    channel = _channel_or_404(tenant_id, channel_id)
    fields = _channel_fields(body, channel)
    labels = {"name": "name", "provider": "provider", "webhook_enc": "webhook", "secret_enc": "secret",
              "enabled": "enabled", "events": "events"}

    def unchanged(column: str) -> bool:
        # 地址和密钥按解密后的明文比较：每次加密的密文都不同，直接比密文会把没改的记成改动。
        if column in ("webhook_enc", "secret_enc"):
            return decrypt_secret(fields[column]) == decrypt_secret(channel.get(column))
        if column == "events":
            return fields[column] == (channel.get("events") or {})
        return fields[column] == channel.get(column)

    changed = [labels[column] for column in fields if not unchanged(column)]
    assignments = ", ".join(f"{column}=%s" for column in fields) + ", updated_at=now()"
    values = [Json(fields[column]) if column == "events" else fields[column] for column in fields]
    row = db.execute_returning(
        f"UPDATE alert_channels SET {assignments} WHERE id=%s AND tenant_id=%s RETURNING *",
        (*values, channel_id, tenant_id),
    )
    log_activity(ctx, "alert.channel.updated",
                 {"channelId": channel_id, "name": row["name"], "fields": changed})
    return serializers.alert_channel(row)


@router.delete("/alert-channels/{channel_id}")
def delete_alert_channel(tenant_id: str, channel_id: str, user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "alert.channel.manage")
    channel = _channel_or_404(tenant_id, channel_id)
    db.execute("DELETE FROM alert_channels WHERE id=%s AND tenant_id=%s", (channel_id, tenant_id))
    log_activity(ctx, "alert.channel.deleted", {"name": channel["name"], "provider": channel["provider"]})
    return {"ok": True}


@router.post("/alert-channels/{channel_id}/test")
def test_alert_channel(tenant_id: str, channel_id: str, user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "alert.channel.manage")
    channel = _channel_or_404(tenant_id, channel_id)
    row = alert_notify.send_test(tenant_id, channel, user["id"])
    log_activity(ctx, "alert.channel.tested",
                 {"channelId": channel_id, "name": channel["name"], "status": row["status"]})
    return serializers.alert_delivery(row)


@router.get("/alert-channels/deliveries")
def list_alert_deliveries(
    tenant_id: str,
    channelId: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=200),
    user: dict = Depends(get_current_user),
):
    load_tenant_context(user, tenant_id, "alert.channel.manage")
    sql = "SELECT * FROM alert_deliveries WHERE tenant_id=%s"
    args: list = [tenant_id]
    if channelId:
        # 这一列是 uuid 类型：不是合法 UUID 时在这里拒绝，不让它变成数据库错误。
        sql += " AND channel_id=%s"
        args.append(_uuid_list([channelId], "通道")[0])
    sql += " ORDER BY created_at DESC LIMIT %s"
    args.append(limit)
    return [serializers.alert_delivery(r) for r in db.fetch_all(sql, tuple(args))]


# --- alerts --------------------------------------------------------------

# 列表和单条查询共用：带上监控名、环境名和录入人姓名。
_ALERT_SELECT = """SELECT al.*, m.name AS monitor_name, e.name AS environment_name,
                          cb.name AS created_by_name
                   FROM alerts al
                   LEFT JOIN monitors m ON m.id=al.monitor_id
                   LEFT JOIN environments e ON e.id=al.environment_id
                   LEFT JOIN users cb ON cb.id=al.created_by"""
_DELIVERIES_PER_ALERT = 10


def _alert_select_row(tenant_id: str, alert_id: str) -> dict:
    try:
        key = str(uuid.UUID(str(alert_id)))
    except (ValueError, AttributeError, TypeError):
        raise HTTPException(404, "告警不存在") from None
    row = db.fetch_one(_ALERT_SELECT + " WHERE al.tenant_id=%s AND al.id=%s", (tenant_id, key))
    if not row:
        raise HTTPException(404, "告警不存在")
    return row


def _alert_page(tenant_id: str, rows: list[dict]) -> list[dict]:
    """把告警行变成接口返回：补上被通知人姓名和推送记录，各用一次批量查询，不逐条查。"""
    if not rows:
        return []
    # 被通知人这一列是 UUID[]，psycopg2 取出来是数组字面量字符串，先用 to_user_ids 统一成列表。
    ids_by_alert = {str(r["id"]): alert_notify.to_user_ids(r.get("notified_user_ids")) for r in rows}
    names = alert_notify.notified_names([u for ids in ids_by_alert.values() for u in ids])
    history: dict[str, list[dict]] = {}
    for delivery in db.fetch_all(
        "SELECT * FROM alert_deliveries WHERE tenant_id=%s AND alert_id = ANY(%s::uuid[]) ORDER BY created_at DESC",
        (tenant_id, [str(r["id"]) for r in rows]),
    ):
        bucket = history.setdefault(str(delivery["alert_id"]), [])
        if len(bucket) < _DELIVERIES_PER_ALERT:
            bucket.append(delivery)
    items = []
    for r in rows:
        item = serializers.alert(r)
        item["notifiedUsers"] = [
            {"id": u, "name": names[u]} for u in ids_by_alert[str(r["id"])] if u in names
        ]
        item["deliveries"] = [serializers.alert_delivery(d) for d in history.get(str(r["id"]), [])]
        items.append(item)
    return items


def _alert_item(tenant_id: str, alert_id: str) -> dict:
    return _alert_page(tenant_id, [_alert_select_row(tenant_id, alert_id)])[0]


def _active_member_ids(tenant_id: str, user_ids) -> list[str]:
    """通知人员：每一项都必须是本租户状态为 active 的成员。"""
    ids = _uuid_list(user_ids, "通知人员")
    if not ids:
        return []
    rows = db.fetch_all(
        "SELECT user_id FROM tenant_members WHERE tenant_id=%s AND status='active' AND user_id = ANY(%s::uuid[])",
        (tenant_id, ids),
    )
    if {str(r["user_id"]) for r in rows} != set(ids):
        raise HTTPException(400, "通知人员里有人不是本租户的在用成员")
    return ids


@router.get("/alerts")
def list_alerts(
    tenant_id: str,
    status: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: dict = Depends(get_current_user),
):
    load_tenant_context(user, tenant_id, "alerts")
    sql = _ALERT_SELECT + " WHERE al.tenant_id=%s"
    args: list = [tenant_id]
    if status:
        sql += " AND al.status=%s"
        args.append(status)
    sql += " ORDER BY al.created_at DESC LIMIT %s OFFSET %s"
    args += [limit, offset]
    return _alert_page(tenant_id, db.fetch_all(sql, tuple(args)))


@router.post("/alerts")
def create_alert(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "alerts")
    title = (body.get("title") or "").strip()
    if not title:
        raise HTTPException(400, "请输入问题标题")
    if len(title) > 200:
        raise HTTPException(400, "标题不超过 200 个字")
    severity = body.get("severity") or "warning"
    if severity not in notifiers.SEVERITIES:
        raise HTTPException(400, "级别仅支持 info、warning、critical")
    detail = (body.get("detail") or "").strip()
    if len(detail) > 4000:
        raise HTTPException(400, "详细说明不超过 4000 个字")
    environment_id = None
    if body.get("environmentId"):
        environment_id = _env_or_404(tenant_id, body["environmentId"])["id"]
    monitor_id = None
    if body.get("monitorId"):
        monitor = _monitor_or_404(tenant_id, body["monitorId"])
        monitor_id = monitor["id"]
        environment_id = environment_id or monitor.get("environment_id")
    notified = _active_member_ids(tenant_id, body.get("notifiedUserIds"))
    row = db.execute_returning(
        """INSERT INTO alerts
           (tenant_id, monitor_id, environment_id, severity, title, detail,
            source, created_by, notified_user_ids)
           VALUES (%s, %s, %s, %s, %s, %s, 'manual', %s, %s::uuid[]) RETURNING *""",
        (tenant_id, monitor_id, environment_id, severity, title, detail or None, user["id"], notified),
    )
    pushed = []
    if body.get("push") is not False:
        pushed = alert_notify.notify(tenant_id, "manual", row, actor_id=user["id"])
    log_activity(ctx, "alert.created", {
        "alertId": row["id"], "severity": severity, "notifiedUserIds": notified, "pushed": len(pushed),
    })
    return _alert_item(tenant_id, row["id"])


@router.post("/alerts/{alert_id}/resend")
def resend_alert(
    tenant_id: str, alert_id: str, body: dict = Body(default={}), user: dict = Depends(get_current_user),
):
    ctx = load_tenant_context(user, tenant_id, "alerts")
    alert = _alert_select_row(tenant_id, alert_id)
    wanted = None
    if "channelIds" in body:
        # channelIds 只能缩小范围：必须都是本租户的通道。不传表示全部，显式传空数组是错的。
        wanted = _uuid_list(body["channelIds"], "通道")
        if not wanted:
            raise HTTPException(400, "channelIds 不能是空数组；不传表示推给所有符合条件的通道")
        owned = db.fetch_all(
            "SELECT id FROM alert_channels WHERE tenant_id=%s AND id = ANY(%s::uuid[])", (tenant_id, wanted)
        )
        if {str(c["id"]) for c in owned} != set(wanted):
            raise HTTPException(400, "只能重发到本租户的告警通道")
    deliveries = alert_notify.notify(
        tenant_id, "manual" if alert.get("source") == "manual" else "monitor", alert,
        actor_id=user["id"], channel_ids=wanted,
    )
    log_activity(ctx, "alert.resent", {"alertId": alert["id"], "count": len(deliveries)})
    return {"deliveries": [serializers.alert_delivery(d) for d in deliveries]}


@router.patch("/alerts/{alert_id}")
def update_alert(tenant_id: str, alert_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "alerts")
    alert = _alert_select_row(tenant_id, alert_id)
    status = body.get("status")
    if status not in ("open", "acknowledged", "resolved"):
        raise HTTPException(400, "无效的告警状态")
    ack_by = user["id"] if status == "acknowledged" else alert.get("acknowledged_by")
    ack_at = datetime.now(timezone.utc) if status == "acknowledged" else alert.get("acknowledged_at")
    row = db.execute_returning(
        """UPDATE alerts SET status=%s, acknowledged_by=%s, acknowledged_at=%s,
           resolved_at=CASE WHEN %s='resolved' THEN now() ELSE NULL END
           WHERE id=%s AND tenant_id=%s RETURNING *""",
        (status, ack_by, ack_at, status, alert["id"], tenant_id),
    )
    log_activity(ctx, "alert.updated", {"alertId": alert["id"], "status": status})
    pushed = []
    if status != alert.get("status"):
        pushed = alert_notify.notify(tenant_id, "status", row, actor_id=user["id"])
    return {**_alert_item(tenant_id, alert["id"]), "pushed": [serializers.alert_delivery(d) for d in pushed]}

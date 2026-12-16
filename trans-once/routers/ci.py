"""CI/CD 集成：Jenkins 连接与任务绑定。

连接持有加密的「用户名 + API Token」（`ci.manage`）。任何有 `pipelines`
菜单权限的成员都能读取连接列表并浏览任务（触发真实构建仍走流水线 run，
由 `pipelines` 权限把关），管理连接、改绑定才需要 `ci.manage`。
"""
from fastapi import APIRouter, Body, Depends, HTTPException, Query
from psycopg2.extras import Json

import db
import jenkins_client
import serializers
from deps import get_current_user, load_tenant_context, log_activity
from security import decrypt_secret, encrypt_secret

router = APIRouter(prefix="/api/tenants/{tenant_id}", tags=["ci"])


def _connection_or_404(tenant_id: str, connection_id: str) -> dict:
    row = db.fetch_one(
        "SELECT * FROM jenkins_connections WHERE id=%s AND tenant_id=%s",
        (connection_id, tenant_id),
    )
    if not row:
        raise HTTPException(404, "连接不存在")
    return row


def _credentials(conn: dict) -> tuple[str, str, str, bool]:
    """(base_url, username, token, insecure_tls)——解密失败给空 token，触发时统一报错。"""
    return (
        conn["base_url"],
        conn["username"],
        decrypt_secret(conn.get("token_enc")) or "",
        bool(conn.get("insecure_tls")),
    )


# --- connections ----------------------------------------------------------

@router.get("/jenkins/connections")
def list_connections(tenant_id: str, user: dict = Depends(get_current_user)):
    load_tenant_context(user, tenant_id, "pipelines")
    rows = db.fetch_all(
        """SELECT c.*,
                  (SELECT count(*) FROM pipelines p
                    WHERE p.jenkins_connection_id = c.id) AS bound_pipelines
           FROM jenkins_connections c WHERE c.tenant_id=%s ORDER BY c.created_at""",
        (tenant_id,),
    )
    return [serializers.jenkins_connection(r) for r in rows]


@router.post("/jenkins/connections")
def create_connection(tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "ci.manage")
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "请输入连接名称")
    username = (body.get("username") or "").strip()
    token = (body.get("token") or "").strip()
    if not username or not token:
        raise HTTPException(400, "需要 Jenkins 用户名与 API Token")
    try:
        base_url = jenkins_client.normalize_base_url(body.get("baseUrl") or "")
    except jenkins_client.JenkinsError as e:
        raise HTTPException(400, str(e)) from e
    insecure_tls = bool(body.get("insecureTls"))
    try:
        account = jenkins_client.fetch_current_user(base_url, username, token, insecure_tls).get("name")
    except jenkins_client.JenkinsError as e:
        raise HTTPException(400, f"连接测试失败：{e}") from e
    row = db.execute_returning(
        """INSERT INTO jenkins_connections
           (tenant_id, name, base_url, username, token_enc, account, insecure_tls,
            status, created_by)
           VALUES (%s, %s, %s, %s, %s, %s, %s, 'active', %s) RETURNING *""",
        (tenant_id, name, base_url, username, encrypt_secret(token), account,
         insecure_tls, user["id"]),
    )
    log_activity(ctx, "jenkins.connected", {
        "name": name, "baseUrl": base_url, "account": account,
    })
    return serializers.jenkins_connection({**row, "bound_pipelines": 0})


@router.patch("/jenkins/connections/{connection_id}")
def update_connection(
    tenant_id: str, connection_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)
):
    ctx = load_tenant_context(user, tenant_id, "ci.manage")
    conn = _connection_or_404(tenant_id, connection_id)
    name = (body.get("name") or "").strip() or conn["name"]
    username = (body.get("username") or "").strip() or conn["username"]
    token = (body.get("token") or "").strip()
    token_enc = encrypt_secret(token) if token else conn.get("token_enc")
    if not token_enc:
        raise HTTPException(400, "需要 Jenkins API Token")
    try:
        base_url = jenkins_client.normalize_base_url(body.get("baseUrl") or conn["base_url"])
    except jenkins_client.JenkinsError as e:
        raise HTTPException(400, str(e)) from e
    insecure_tls = bool(body.get("insecureTls", conn.get("insecure_tls")))
    account = conn.get("account")
    if token or username != conn["username"] or base_url != conn["base_url"] \
            or insecure_tls != bool(conn.get("insecure_tls")):
        try:
            account = jenkins_client.fetch_current_user(
                base_url, username, decrypt_secret(token_enc) or "", insecure_tls
            ).get("name")
        except jenkins_client.JenkinsError as e:
            raise HTTPException(400, f"连接测试失败：{e}") from e
    row = db.execute_returning(
        """UPDATE jenkins_connections
           SET name=%s, base_url=%s, username=%s, token_enc=%s, account=%s,
               insecure_tls=%s, status='active', last_error=NULL
           WHERE id=%s RETURNING *""",
        (name, base_url, username, token_enc, account, insecure_tls, connection_id),
    )
    bound = db.fetch_one(
        "SELECT count(*) AS c FROM pipelines WHERE jenkins_connection_id=%s", (connection_id,)
    )["c"]
    log_activity(ctx, "jenkins.updated", {"name": name})
    return serializers.jenkins_connection({**row, "bound_pipelines": bound})


@router.delete("/jenkins/connections/{connection_id}")
def delete_connection(tenant_id: str, connection_id: str, user: dict = Depends(get_current_user)):
    ctx = load_tenant_context(user, tenant_id, "ci.manage")
    conn = _connection_or_404(tenant_id, connection_id)
    db.execute("DELETE FROM jenkins_connections WHERE id=%s", (connection_id,))
    log_activity(ctx, "jenkins.disconnected", {"name": conn["name"]})
    return {"ok": True}


# --- jobs -----------------------------------------------------------------

@router.get("/jenkins/connections/{connection_id}/jobs")
def list_jobs(
    tenant_id: str, connection_id: str, q: str | None = Query(default=None),
    user: dict = Depends(get_current_user),
):
    """实时拉取任务列表（不落库，量小且多变）。有 pipelines 菜单即可读。"""
    load_tenant_context(user, tenant_id, "pipelines")
    conn = _connection_or_404(tenant_id, connection_id)
    base_url, username, token, insecure = _credentials(conn)
    try:
        jobs = jenkins_client.fetch_jobs(base_url, username, token, insecure)
    except jenkins_client.JenkinsError as e:
        db.execute(
            "UPDATE jenkins_connections SET status='error', last_error=%s WHERE id=%s",
            (str(e), connection_id),
        )
        raise HTTPException(502, f"获取任务列表失败：{e}") from e
    db.execute(
        "UPDATE jenkins_connections SET status='active', last_error=NULL, last_sync_at=now()"
        " WHERE id=%s", (connection_id,),
    )
    if q:
        needle = q.strip().lower()
        jobs = [j for j in jobs if needle in j["name"].lower()]
    return {"jobs": jobs}


@router.post("/jenkins/connections/{connection_id}/test")
def test_connection(tenant_id: str, connection_id: str, user: dict = Depends(get_current_user)):
    """手动「测试连接」：实时验证凭据（不修改存储的凭据）。"""
    load_tenant_context(user, tenant_id, "ci.manage")
    conn = _connection_or_404(tenant_id, connection_id)
    base_url, username, token, insecure = _credentials(conn)
    try:
        who = jenkins_client.fetch_current_user(base_url, username, token, insecure)
    except jenkins_client.JenkinsError as e:
        db.execute(
            "UPDATE jenkins_connections SET status='error', last_error=%s WHERE id=%s",
            (str(e), connection_id),
        )
        raise HTTPException(502, f"连接失败：{e}") from e
    row = db.execute_returning(
        "UPDATE jenkins_connections SET status='active', last_error=NULL WHERE id=%s RETURNING *",
        (connection_id,),
    )
    bound = db.fetch_one(
        "SELECT count(*) AS c FROM pipelines WHERE jenkins_connection_id=%s", (connection_id,)
    )["c"]
    return {
        "ok": True,
        "account": who.get("name"),
        "connection": serializers.jenkins_connection({**row, "bound_pipelines": bound}),
    }


# --- pipeline binding -----------------------------------------------------

@router.put("/pipelines/{pipeline_id}/jenkins")
def bind_pipeline_jenkins(
    tenant_id: str, pipeline_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)
):
    """绑定/解绑流水线与 Jenkins 任务。job 为空表示解绑（回到平台模拟执行）。"""
    ctx = load_tenant_context(user, tenant_id, "ci.manage")
    pipeline = db.fetch_one(
        "SELECT * FROM pipelines WHERE id=%s AND tenant_id=%s", (pipeline_id, tenant_id)
    )
    if not pipeline:
        raise HTTPException(404, "流水线不存在")
    connection_id = body.get("connectionId") or None
    job = (body.get("job") or "").strip() or None
    if job and not connection_id:
        raise HTTPException(400, "绑定任务需要先选择 Jenkins 连接")
    if connection_id:
        _connection_or_404(tenant_id, connection_id)
        # 校验任务确实存在，避免绑定一个拼错的 job 名
        conn = _connection_or_404(tenant_id, connection_id)
        base_url, username, token, insecure = _credentials(conn)
        if job:
            try:
                jenkins_client.fetch_build(
                    base_url, username, token, job, 1, insecure
                )
            except jenkins_client.JenkinsError as e:
                # 没跑过任何构建的 job 会 404——用列表确认存在性
                try:
                    jobs = jenkins_client.fetch_jobs(base_url, username, token, insecure)
                except jenkins_client.JenkinsError as e2:
                    raise HTTPException(502, f"获取任务列表失败：{e2}") from e2
                if job not in {j["name"] for j in jobs}:
                    raise HTTPException(400, f"Jenkins 上不存在任务：{job}") from e
    row = db.execute_returning(
        """UPDATE pipelines
           SET jenkins_connection_id=%s, jenkins_job=%s WHERE id=%s RETURNING *""",
        (connection_id if job else None, job, pipeline_id),
    )
    log_activity(ctx, "pipeline.jenkins_bound" if job else "pipeline.jenkins_unbound", {
        "pipelineId": pipeline_id, "job": job, "connectionId": connection_id,
    })
    return serializers.pipeline(row)


@router.get("/pipelines/{pipeline_id}/jenkins/last-build")
def pipeline_last_build(tenant_id: str, pipeline_id: str, user: dict = Depends(get_current_user)):
    """看绑定任务最近一次构建（卡片角标用）；未绑定返回 job=null。"""
    load_tenant_context(user, tenant_id, "pipelines")
    pipeline = db.fetch_one(
        "SELECT * FROM pipelines WHERE id=%s AND tenant_id=%s", (pipeline_id, tenant_id)
    )
    if not pipeline:
        raise HTTPException(404, "流水线不存在")
    if not pipeline.get("jenkins_job"):
        return {"job": None}
    conn = db.fetch_one(
        "SELECT * FROM jenkins_connections WHERE id=%s",
        (pipeline["jenkins_connection_id"],),
    )
    if not conn:
        return {"job": None, "error": "连接已删除"}
    base_url, username, token, insecure = _credentials(conn)
    try:
        info = _last_build_summary(base_url, username, token, pipeline["jenkins_job"], insecure)
    except jenkins_client.JenkinsError as e:
        return {"job": pipeline["jenkins_job"], "error": str(e)}
    return {"job": pipeline["jenkins_job"], "lastBuild": info}


def _last_build_summary(base_url: str, username: str, token: str, job: str, insecure: bool) -> dict:
    data = jenkins_client.fetch_job_info(base_url, username, token, job, insecure)
    last = (data or {}).get("lastBuild")
    if not last:
        return {}
    return {
        "number": last.get("number"),
        "building": bool(last.get("building")),
        "result": last.get("result"),
        "url": last.get("url"),
        "timestamp": last.get("timestamp"),
        "duration": last.get("duration"),
    }

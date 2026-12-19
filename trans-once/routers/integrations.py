"""统一集成配置：GitLab / Jenkins / MinIO 一处管理，业务侧读激活配置。

页面权限 `integrations`；连接管理沿用各自的动作权限（repo.manage /
ci.manage），存储端点属于平台级设置（超管，同 /api/auth/settings 的口径）。

激活语义：
- gitlab_connections / jenkins_connections：同租户同类型最多一条 is_active；
  业务页面（代码仓库浏览、流水线绑定）默认使用激活的那条；
- MinIO 端点存 platform_settings（storage 段），activeEndpoint 指定当前
  端点。storage 运行时**只认**落库的激活端点——未配置时上传/下载直接
  报错引导到本页，不再回退 .env。
"""
from fastapi import APIRouter, Body, Depends, HTTPException, Query
from psycopg2.extras import Json

import db
import gitlab_client
import jenkins_client
import prometheus_config
import serializers
import storage
import storage_config
from config import EXECUTION_MODE
from deps import get_current_user, load_tenant_context, log_activity
from security import decrypt_secret, encrypt_secret, mask_secret

router = APIRouter(prefix="/api/tenants/{tenant_id}", tags=["integrations"])

CONNECTION_TABLES = {"gitlab": "gitlab_connections", "jenkins": "jenkins_connections"}


def _table_or_404(kind: str) -> str:
    table = CONNECTION_TABLES.get(kind)
    if not table:
        raise HTTPException(404, "未知的集成类型")
    return table


def _conn_or_404(tenant_id: str, kind: str, connection_id: str) -> dict:
    table = _table_or_404(kind)
    row = db.fetch_one(
        f"SELECT * FROM {table} WHERE id=%s AND tenant_id=%s", (connection_id, tenant_id)
    )
    if not row:
        raise HTTPException(404, "连接不存在")
    return row


# --- 汇总视图 --------------------------------------------------------------

@router.get("/integrations")
def list_integrations(tenant_id: str, user: dict = Depends(get_current_user)):
    """集成配置页的统一视图：三类集成的连接 + 激活标记 + 权限提示。"""
    ctx = load_tenant_context(user, tenant_id, "integrations")
    gitlab = db.fetch_all(
        """SELECT c.*, (SELECT count(*) FROM git_repos r WHERE r.connection_id=c.id) AS repo_count
           FROM gitlab_connections c WHERE c.tenant_id=%s ORDER BY c.is_active DESC, c.created_at""",
        (tenant_id,),
    )
    jenkins = db.fetch_all(
        """SELECT c.*,
                  (SELECT count(*) FROM pipelines p WHERE p.jenkins_connection_id=c.id) AS bound_pipelines
           FROM jenkins_connections c WHERE c.tenant_id=%s ORDER BY c.is_active DESC, c.created_at""",
        (tenant_id,),
    )
    # 存储端点：超管可见（平台级）；普通成员只看到「是否已配置」的概要。
    endpoints_payload = None
    if user.get("is_super_admin"):
        row = storage_config._row()
        endpoints = []
        for e in row.get("endpoints") or []:
            endpoints.append({
                "id": str(e.get("id")),
                "name": e.get("name") or "",
                "endpoint": e.get("endpoint") or "",
                "accessKey": e.get("accessKey") or "",
                "hasSecretKey": bool(e.get("secretKeyEnc")),
                "secretKeyMasked": mask_secret(decrypt_secret(e.get("secretKeyEnc"))),
                "bucket": e.get("bucket") or "transonce",
                "useTls": bool(e.get("useTls")),
            })
        endpoints_payload = {
            "endpoints": endpoints,
            "activeEndpoint": row.get("activeEndpoint"),
            "configured": bool(row.get("activeEndpoint")),
        }
    # Prometheus 端点：同样平台级超管可见；普通成员只看到是否已配置。
    prometheus_payload = None
    if user.get("is_super_admin"):
        prow = prometheus_config._row()
        p_endpoints = []
        for e in prow.get("endpoints") or []:
            p_endpoints.append({
                "id": str(e.get("id")),
                "name": e.get("name") or "",
                "baseUrl": e.get("baseUrl") or "",
                "username": e.get("username") or "",
                "hasPassword": bool(e.get("passwordEnc")),
                "passwordMasked": mask_secret(decrypt_secret(e.get("passwordEnc"))),
                "insecureTls": bool(e.get("insecureTls")),
            })
        prometheus_payload = {
            "endpoints": p_endpoints,
            "activeEndpoint": prow.get("activeEndpoint"),
            "configured": bool(prow.get("activeEndpoint")),
        }
    return {
        "gitlab": [serializers.gitlab_connection(r) for r in gitlab],
        "jenkins": [serializers.jenkins_connection(r) for r in jenkins],
        "storage": endpoints_payload,
        "prometheus": prometheus_payload,
        "executionMode": EXECUTION_MODE,
        "canManage": {
            "gitlab": ctx.has("repo.manage"),
            "jenkins": ctx.has("ci.manage"),
            "storage": ctx.is_super_admin,
            "prometheus": ctx.is_super_admin,
        },
    }


# --- 激活切换 --------------------------------------------------------------

@router.post("/integrations/{kind}/connections/{connection_id}/activate")
def activate_connection(
    tenant_id: str, kind: str, connection_id: str, user: dict = Depends(get_current_user)
):
    """把某条连接设为该类型的激活连接（同类型互斥）。"""
    table = _table_or_404(kind)
    permission = "repo.manage" if kind == "gitlab" else "ci.manage"
    ctx = load_tenant_context(user, tenant_id, permission)
    conn = _conn_or_404(tenant_id, kind, connection_id)
    db.execute(
        f"UPDATE {table} SET is_active = (id = %s) WHERE tenant_id = %s",
        (connection_id, tenant_id),
    )
    log_activity(ctx, f"{kind}.activated", {"name": conn["name"]})
    row = db.fetch_one(f"SELECT * FROM {table} WHERE id=%s", (connection_id,))
    return serializers.gitlab_connection(row) if kind == "gitlab" else serializers.jenkins_connection(row)


# --- GitLab 连接 CRUD（从 coderepos 迁移语义，激活联动）---------------------

@router.post("/integrations/gitlab/connections")
def create_gitlab_connection(
    tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)
):
    ctx = load_tenant_context(user, tenant_id, "repo.manage")
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "请输入连接名称")
    token = (body.get("token") or "").strip()
    if not token:
        raise HTTPException(400, "需要 GitLab 访问令牌（建议只读 read_api 权限）")
    try:
        base_url = gitlab_client.normalize_base_url(body.get("baseUrl") or "")
    except gitlab_client.GitlabError as e:
        raise HTTPException(400, str(e)) from e
    insecure_tls = bool(body.get("insecureTls"))
    try:
        account = gitlab_client.fetch_current_user(base_url, token, insecure_tls).get("username")
    except gitlab_client.GitlabError as e:
        raise HTTPException(400, f"连接测试失败：{e}") from e
    is_active = _activate_first(tenant_id, "gitlab_connections", body.get("isActive"))
    row = db.execute_returning(
        """INSERT INTO gitlab_connections
           (tenant_id, name, base_url, token_enc, account, mode, status,
            insecure_tls, is_active, created_by)
           VALUES (%s,%s,%s,%s,%s,'live','active',%s,%s,%s) RETURNING *""",
        (tenant_id, name, base_url, encrypt_secret(token), account,
         insecure_tls, is_active, user["id"]),
    )
    log_activity(ctx, "gitlab.connected", {
        "name": name, "baseUrl": base_url, "account": account, "active": is_active,
    })
    return serializers.gitlab_connection({**row, "repo_count": 0})


@router.patch("/integrations/gitlab/connections/{connection_id}")
def update_gitlab_connection(
    tenant_id: str, connection_id: str, body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    ctx = load_tenant_context(user, tenant_id, "repo.manage")
    conn = _conn_or_404(tenant_id, "gitlab", connection_id)
    name = (body.get("name") or "").strip() or conn["name"]
    try:
        base_url = gitlab_client.normalize_base_url(body.get("baseUrl") or conn["base_url"])
    except gitlab_client.GitlabError as e:
        raise HTTPException(400, str(e)) from e
    token = (body.get("token") or "").strip()
    token_enc = encrypt_secret(token) if token else conn.get("token_enc")
    insecure_tls = bool(body.get("insecureTls", conn.get("insecure_tls")))
    account = conn.get("account")
    if token or base_url != conn["base_url"] or insecure_tls != bool(conn.get("insecure_tls")):
        try:
            account = gitlab_client.fetch_current_user(
                base_url, decrypt_secret(token_enc) or "", insecure_tls
            ).get("username")
        except gitlab_client.GitlabError as e:
            raise HTTPException(400, f"连接测试失败：{e}") from e
    row = db.execute_returning(
        """UPDATE gitlab_connections
           SET name=%s, base_url=%s, token_enc=%s, account=%s, insecure_tls=%s,
               status='active', last_error=NULL
           WHERE id=%s RETURNING *""",
        (name, base_url, token_enc, account, insecure_tls, connection_id),
    )
    repo_count = db.fetch_one(
        "SELECT count(*) AS c FROM git_repos WHERE connection_id=%s", (connection_id,)
    )["c"]
    log_activity(ctx, "gitlab.updated", {"name": name})
    return serializers.gitlab_connection({**row, "repo_count": repo_count})


@router.delete("/integrations/gitlab/connections/{connection_id}")
def delete_gitlab_connection(
    tenant_id: str, connection_id: str, user: dict = Depends(get_current_user)
):
    ctx = load_tenant_context(user, tenant_id, "repo.manage")
    conn = _conn_or_404(tenant_id, "gitlab", connection_id)
    db.execute("DELETE FROM gitlab_connections WHERE id=%s", (connection_id,))
    # 删掉的是激活连接时，把最早的一条补位为激活（若还有剩余）。
    _refill_active(tenant_id, "gitlab_connections")
    log_activity(ctx, "gitlab.disconnected", {"name": conn["name"]})
    return {"ok": True}


def _activate_first(tenant_id: str, table: str, requested: bool | None) -> bool:
    """创建连接时决定 is_active：显式传了就用它；否则「该类型还没有任何
    激活连接」时自动激活（首条即默认）。"""
    if requested is not None:
        return bool(requested)
    row = db.fetch_one(
        f"SELECT 1 FROM {table} WHERE tenant_id=%s AND is_active LIMIT 1", (tenant_id,)
    )
    return row is None


def _refill_active(tenant_id: str, table: str) -> None:
    db.execute(
        f"""UPDATE {table} c SET is_active = TRUE
            WHERE c.tenant_id = %s AND NOT EXISTS (
                SELECT 1 FROM {table} c2 WHERE c2.tenant_id=%s AND c2.is_active
            ) AND c.created_at = (
                SELECT MIN(c3.created_at) FROM {table} c3 WHERE c3.tenant_id=%s
            )""",
        (tenant_id, tenant_id, tenant_id),
    )


# --- Jenkins 连接 CRUD（从 ci.py 迁移语义，激活联动）------------------------

@router.post("/integrations/jenkins/connections")
def create_jenkins_connection(
    tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)
):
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
    is_active = _activate_first(tenant_id, "jenkins_connections", body.get("isActive"))
    row = db.execute_returning(
        """INSERT INTO jenkins_connections
           (tenant_id, name, base_url, username, token_enc, account,
            insecure_tls, is_active, status, created_by)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'active', %s) RETURNING *""",
        (tenant_id, name, base_url, username, encrypt_secret(token), account,
         insecure_tls, is_active, user["id"]),
    )
    log_activity(ctx, "jenkins.connected", {
        "name": name, "baseUrl": base_url, "account": account, "active": is_active,
    })
    return serializers.jenkins_connection({**row, "bound_pipelines": 0})


@router.patch("/integrations/jenkins/connections/{connection_id}")
def update_jenkins_connection(
    tenant_id: str, connection_id: str, body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    ctx = load_tenant_context(user, tenant_id, "ci.manage")
    conn = _conn_or_404(tenant_id, "jenkins", connection_id)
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


@router.delete("/integrations/jenkins/connections/{connection_id}")
def delete_jenkins_connection(
    tenant_id: str, connection_id: str, user: dict = Depends(get_current_user)
):
    ctx = load_tenant_context(user, tenant_id, "ci.manage")
    conn = _conn_or_404(tenant_id, "jenkins", connection_id)
    db.execute("DELETE FROM jenkins_connections WHERE id=%s", (connection_id,))
    _refill_active(tenant_id, "jenkins_connections")
    log_activity(ctx, "jenkins.disconnected", {"name": conn["name"]})
    return {"ok": True}


# --- 存储端点（MinIO，平台级，超管）----------------------------------------

@router.post("/integrations/storage/endpoints")
def create_storage_endpoint(
    tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)
):
    if not user.get("is_super_admin"):
        raise HTTPException(403, "只有超级管理员可以配置对象存储")
    ctx = load_tenant_context(user, tenant_id, "integrations")
    try:
        item = storage_config.create_endpoint(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    storage.reset_client()
    storage.ensure_bucket()
    log_activity(ctx, "storage.endpoint_created", {
        "name": item["name"], "endpoint": item["endpoint"], "bucket": item["bucket"],
    })
    return _storage_endpoint_view(item["id"])


@router.put("/integrations/storage/endpoints/{endpoint_id}")
def update_storage_endpoint(
    tenant_id: str, endpoint_id: str, body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    if not user.get("is_super_admin"):
        raise HTTPException(403, "只有超级管理员可以配置对象存储")
    ctx = load_tenant_context(user, tenant_id, "integrations")
    try:
        storage_config.update_endpoint(endpoint_id, body)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    storage.reset_client()
    log_activity(ctx, "storage.endpoint_updated", {"endpointId": endpoint_id})
    return _storage_endpoint_view(endpoint_id)


@router.delete("/integrations/storage/endpoints/{endpoint_id}")
def delete_storage_endpoint(
    tenant_id: str, endpoint_id: str, user: dict = Depends(get_current_user)
):
    if not user.get("is_super_admin"):
        raise HTTPException(403, "只有超级管理员可以配置对象存储")
    ctx = load_tenant_context(user, tenant_id, "integrations")
    try:
        storage_config.delete_endpoint(endpoint_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    storage.reset_client()
    log_activity(ctx, "storage.endpoint_deleted", {"endpointId": endpoint_id})
    return {"ok": True}


@router.post("/integrations/storage/endpoints/{endpoint_id}/activate")
def activate_storage_endpoint(
    tenant_id: str, endpoint_id: str, user: dict = Depends(get_current_user)
):
    if not user.get("is_super_admin"):
        raise HTTPException(403, "只有超级管理员可以配置对象存储")
    ctx = load_tenant_context(user, tenant_id, "integrations")
    try:
        storage_config.activate_endpoint(endpoint_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    storage.reset_client()
    ok = storage.ensure_bucket()
    log_activity(ctx, "storage.endpoint_activated", {
        "endpointId": endpoint_id, "reachable": ok,
    })
    return {**_storage_endpoint_view(endpoint_id), "reachable": ok}


@router.post("/integrations/storage/test")
def test_storage_endpoint(
    tenant_id: str, body: dict = Body(default={}), user: dict = Depends(get_current_user)
):
    """连通性测试：不落库，直接用 body 里的临时配置试一把。"""
    if not user.get("is_super_admin"):
        raise HTTPException(403, "只有超级管理员可以配置对象存储")
    load_tenant_context(user, tenant_id, "integrations")
    from minio import Minio

    endpoint = str(body.get("endpoint") or "").strip()
    use_tls = bool(body.get("useTls"))
    if "://" in endpoint:
        scheme, _, host = endpoint.partition("://")
        use_tls = scheme == "https"
        endpoint = host
    if not endpoint:
        raise HTTPException(400, "端点地址不能为空")
    try:
        c = Minio(endpoint, access_key=str(body.get("accessKey") or ""),
                  secret_key=str(body.get("secretKey") or ""), secure=use_tls)
        bucket = str(body.get("bucket") or "transonce")
        exists = c.bucket_exists(bucket)
        return {"ok": True, "bucketExists": exists, "bucket": bucket}
    except Exception as e:  # noqa: BLE001 - probe
        raise HTTPException(502, f"连接对象存储失败：{e}") from e


def _storage_endpoint_view(endpoint_id: str) -> dict:
    item = next(
        (e for e in storage_config.list_endpoints() if e["id"] == endpoint_id), None
    )
    if not item:
        raise HTTPException(404, "存储端点不存在")
    row = storage_config._row()
    return {
        "id": item["id"],
        "name": item["name"],
        "endpoint": item["endpoint"],
        "accessKey": item["accessKey"],
        "hasSecretKey": bool(item["secretKey"]),
        "secretKeyMasked": mask_secret(item["secretKey"]),
        "bucket": item["bucket"],
        "useTls": item["useTls"],
        "isActive": row.get("activeEndpoint") == item["id"],
    }

"""Prometheus 监控集成：查询代理、target 巡检与告警同步。

路由挂在 devops 的 `/api/tenants/{tenant_id}` 前缀下（本文件 router 不
带 prefix，由 devops.py include），与监控/告警页面同域。

权限口径：
- 查询 / target / 告警同步：`monitoring` 菜单（与运维监控页一致）；
- 端点 CRUD/激活（平台级，platform_settings）：超级管理员（同 MinIO）。

告警同步语义：POST /monitors/prometheus/sync 把 Prometheus 的活跃告警
（firing/pending）落成 alerts 行（source='prometheus'，detail 带实例与
摘要）；firing→warning/critical，pending→info。标题以 alertname 为锚：
同租户同监控名且 status='open' 的已有行不重复建（按 title 判等，与
monitor 告警「一开一关」的合并语义对齐——Prometheus 侧恢复后用户在
告警中心手动解决，解决后再次触发会建新行）。
"""
from fastapi import APIRouter, Body, Depends, HTTPException

import db
import prometheus_client
import prometheus_config
import serializers
from deps import get_current_user, load_tenant_context, log_activity
from security import mask_secret

# 前缀 /api：路由路径自带 /tenants/{tenant_id} 段（与 devops 同域），
# 注册在 main.py 的 devops 之后。
router = APIRouter(prefix="/api", tags=["prometheus"])


def _active_or_error() -> dict:
    endpoint = prometheus_config.active_endpoint()
    if not endpoint:
        raise HTTPException(
            502, "Prometheus 未配置——请到「集成配置」页添加并激活端点"
        )
    return endpoint


def _prom(endpoint: dict) -> dict:
    try:
        return prometheus_client.check_connection(endpoint)
    except prometheus_client.PrometheusError:
        return {"version": "unknown", "reachable": False}


# --- 端点配置（平台级，超管；同 MinIO 口径） ------------------------------


def _endpoint_view(endpoint_id: str) -> dict:
    item = next(
        (e for e in prometheus_config.list_endpoints() if e["id"] == endpoint_id), None
    )
    if not item:
        raise HTTPException(404, "Prometheus 端点不存在")
    row = prometheus_config._row()
    return {
        "id": item["id"],
        "name": item["name"],
        "baseUrl": item["baseUrl"],
        "username": item["username"],
        "hasPassword": bool(item["password"]),
        "passwordMasked": mask_secret(item["password"]),
        "insecureTls": item["insecureTls"],
        "isActive": row.get("activeEndpoint") == item["id"],
    }


@router.post("/tenants/{tenant_id}/integrations/prometheus/endpoints")
def create_prometheus_endpoint(
    tenant_id: str, body: dict = Body(...), user: dict = Depends(get_current_user)
):
    if not user.get("is_super_admin"):
        raise HTTPException(403, "只有超级管理员可以配置 Prometheus")
    ctx = load_tenant_context(user, tenant_id, "integrations")
    body = dict(body)
    try:
        body["baseUrl"] = prometheus_client.normalize_base_url(
            str(body.get("baseUrl") or "")
        )
    except prometheus_client.PrometheusError as e:
        raise HTTPException(400, str(e)) from e
    try:
        item = prometheus_config.create_endpoint(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    probe = _prom({"baseUrl": item["baseUrl"], "username": item["username"],
                   "password": body.get("password") or "",
                   "insecureTls": item["insecureTls"]})
    log_activity(ctx, "prometheus.endpoint_created", {
        "name": item["name"], "baseUrl": item["baseUrl"],
        "reachable": probe.get("reachable"),
    })
    return {**_endpoint_view(item["id"]), **probe}


@router.put("/tenants/{tenant_id}/integrations/prometheus/endpoints/{endpoint_id}")
def update_prometheus_endpoint(
    tenant_id: str, endpoint_id: str, body: dict = Body(...),
    user: dict = Depends(get_current_user),
):
    if not user.get("is_super_admin"):
        raise HTTPException(403, "只有超级管理员可以配置 Prometheus")
    ctx = load_tenant_context(user, tenant_id, "integrations")
    body = dict(body)
    if body.get("baseUrl") is not None:
        try:
            body["baseUrl"] = prometheus_client.normalize_base_url(
                str(body.get("baseUrl") or "")
            )
        except prometheus_client.PrometheusError as e:
            raise HTTPException(400, str(e)) from e
    try:
        prometheus_config.update_endpoint(endpoint_id, body)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    log_activity(ctx, "prometheus.endpoint_updated", {"endpointId": endpoint_id})
    return _endpoint_view(endpoint_id)


@router.delete("/tenants/{tenant_id}/integrations/prometheus/endpoints/{endpoint_id}")
def delete_prometheus_endpoint(
    tenant_id: str, endpoint_id: str, user: dict = Depends(get_current_user)
):
    if not user.get("is_super_admin"):
        raise HTTPException(403, "只有超级管理员可以配置 Prometheus")
    ctx = load_tenant_context(user, tenant_id, "integrations")
    try:
        prometheus_config.delete_endpoint(endpoint_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    log_activity(ctx, "prometheus.endpoint_deleted", {"endpointId": endpoint_id})
    return {"ok": True}


@router.post("/tenants/{tenant_id}/integrations/prometheus/endpoints/{endpoint_id}/activate")
def activate_prometheus_endpoint(
    tenant_id: str, endpoint_id: str, user: dict = Depends(get_current_user)
):
    if not user.get("is_super_admin"):
        raise HTTPException(403, "只有超级管理员可以配置 Prometheus")
    ctx = load_tenant_context(user, tenant_id, "integrations")
    try:
        prometheus_config.activate_endpoint(endpoint_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    endpoint = prometheus_config.active_endpoint() or {}
    probe = _prom(endpoint)
    log_activity(ctx, "prometheus.endpoint_activated", {
        "endpointId": endpoint_id, "reachable": probe.get("reachable"),
    })
    return {**_endpoint_view(endpoint_id), **probe}


@router.post("/tenants/{tenant_id}/integrations/prometheus/test")
def test_prometheus_endpoint(
    tenant_id: str, body: dict = Body(default={}), user: dict = Depends(get_current_user)
):
    """连通性测试：不落库，直接用 body 里的临时配置试一把。

    body.endpointId 指向已落库端点时，留空的 username / password 沿用库里的
    值（编辑弹窗不回显密码，测试必须在不动密文的前提下补全凭证）。
    """
    if not user.get("is_super_admin"):
        raise HTTPException(403, "只有超级管理员可以配置 Prometheus")
    load_tenant_context(user, tenant_id, "integrations")
    stored: dict = {}
    if body.get("endpointId"):
        stored = next(
            (e for e in prometheus_config.list_endpoints()
             if e["id"] == str(body["endpointId"])),
            None,
        ) or {}
        if not stored:
            raise HTTPException(404, "Prometheus 端点不存在")
    try:
        base_url = prometheus_client.normalize_base_url(str(body.get("baseUrl") or ""))
    except prometheus_client.PrometheusError as e:
        raise HTTPException(400, str(e)) from e
    username = body.get("username")
    password = body.get("password")
    endpoint = {
        "baseUrl": base_url,
        # 未传 / 空串 → 沿用落库值；显式传值 → 覆盖。
        "username": str(username).strip() if username else (stored.get("username") or ""),
        "password": str(password) if password else (stored.get("password") or ""),
        "insecureTls": bool(body.get("insecureTls", stored.get("insecureTls"))),
    }
    try:
        return prometheus_client.check_connection(endpoint)
    except prometheus_client.PrometheusError as e:
        raise HTTPException(502, f"连接 Prometheus 失败：{e}") from e


# --- 监控查询（monitoring 权限；走激活端点） ------------------------------


@router.get("/tenants/{tenant_id}/monitors/prometheus/query")
def prometheus_query(
    tenant_id: str, query: str, user: dict = Depends(get_current_user)
):
    """即时查询（面板最新值）。"""
    load_tenant_context(user, tenant_id, "monitoring")
    endpoint = _active_or_error()
    try:
        return {"query": query, "result": prometheus_client.instant_query(endpoint, query)}
    except prometheus_client.PrometheusError as e:
        raise HTTPException(502, str(e)) from e


@router.get("/tenants/{tenant_id}/monitors/prometheus/query-range")
def prometheus_query_range(
    tenant_id: str,
    query: str,
    start: float,
    end: float,
    step: str = "60s",
    user: dict = Depends(get_current_user),
):
    """范围查询（趋势图）；start/end 为 unix 秒。"""
    load_tenant_context(user, tenant_id, "monitoring")
    endpoint = _active_or_error()
    if end <= start:
        raise HTTPException(400, "end 必须大于 start")
    try:
        return {
            "query": query, "start": start, "end": end, "step": step,
            "result": prometheus_client.range_query(endpoint, query, start, end, step),
        }
    except prometheus_client.PrometheusError as e:
        raise HTTPException(502, str(e)) from e


@router.get("/tenants/{tenant_id}/monitors/prometheus/metrics")
def prometheus_metric_names(
    tenant_id: str, q: str = "", limit: int = 50, user: dict = Depends(get_current_user)
):
    """指标名补全（查询输入框）。"""
    load_tenant_context(user, tenant_id, "monitoring")
    endpoint = _active_or_error()
    try:
        return {"items": prometheus_client.metric_names(endpoint, q, limit)}
    except prometheus_client.PrometheusError as e:
        raise HTTPException(502, str(e)) from e


@router.get("/tenants/{tenant_id}/monitors/prometheus/targets")
def prometheus_targets(tenant_id: str, user: dict = Depends(get_current_user)):
    """target 巡检：Prometheus 抓取对象的健康状态。"""
    load_tenant_context(user, tenant_id, "monitoring")
    endpoint = _active_or_error()
    try:
        return {"items": prometheus_client.targets(endpoint)}
    except prometheus_client.PrometheusError as e:
        raise HTTPException(502, str(e)) from e


# --- 告警同步（monitoring 权限） -------------------------------------------


@router.post("/tenants/{tenant_id}/monitors/prometheus/sync")
def prometheus_sync_alerts(tenant_id: str, user: dict = Depends(get_current_user)):
    """把 Prometheus 活跃告警同步进告警中心（source='prometheus'）。

    非破坏性：只新增/合并 open 状态的行，不改已有行的状态——Prometheus
    侧恢复的清理动作由人在告警中心确认（保留 audit trail）。
    """
    ctx = load_tenant_context(user, tenant_id, "monitoring")
    endpoint = _active_or_error()
    try:
        alerts = prometheus_client.active_alerts(endpoint)
    except prometheus_client.PrometheusError as e:
        raise HTTPException(502, str(e)) from e

    created = []
    merged = 0
    for item in alerts:
        if item["state"] not in ("firing", "pending"):
            continue
        severity = "critical" if (item["severity"] == "critical" and item["state"] == "firing") \
            else "warning" if item["state"] == "firing" else "info"
        title = f"Prometheus 告警：{item['name']}"
        instance = item["labels"].get("instance") or ""
        job = item["labels"].get("job") or ""
        summary = (item["annotations"].get("summary")
                   or item["annotations"].get("description") or "")
        detail_lines = [f"状态 {item['state']} · 值 {item['value'] if item['value'] is not None else '—'}"]
        if job:
            detail_lines.append(f"job {job}")
        if instance:
            detail_lines.append(f"instance {instance}")
        if summary:
            detail_lines.append(str(summary))
        detail = "\n".join(detail_lines)[:4000]

        open_row = db.fetch_one(
            """SELECT * FROM alerts WHERE tenant_id=%s AND source='prometheus'
               AND status='open' AND title=%s""",
            (tenant_id, title),
        )
        if open_row:
            # 仍开着的同类告警：更新级别与详情（恢复的行让用户自己解决）。
            row = db.execute_returning(
                """UPDATE alerts SET severity=%s, detail=%s WHERE id=%s RETURNING *""",
                (severity, detail, open_row["id"]),
            )
            merged += 1
        else:
            row = db.execute_returning(
                """INSERT INTO alerts (tenant_id, severity, title, detail, source)
                   VALUES (%s, %s, %s, %s, 'prometheus') RETURNING *""",
                (tenant_id, severity, title, detail),
            )
            created.append(row)
    log_activity(ctx, "prometheus.alerts_synced", {
        "total": len(alerts), "created": len(created), "merged": merged,
    })
    # 推送沿用监控告警通道语义（event=monitor）。
    import alert_notify

    for row in created:
        alert_notify.notify(tenant_id, "monitor", row, actor_id=user["id"])
    enriched = [row for row in db.fetch_all(
        "SELECT * FROM alerts WHERE tenant_id=%s AND source='prometheus' AND status='open'",
        (tenant_id,),
    )]
    return {
        "synced": len(alerts), "created": len(created), "merged": merged,
        "open": [serializers.alert(r) for r in enriched],
    }

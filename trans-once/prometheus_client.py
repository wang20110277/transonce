"""Minimal Prometheus HTTP API client (standard library only).

镜像 gitlab_client / jenkins_client 的形态：所有失败抛 `PrometheusError`
并带可读的中文信息，成功返回纯 dict。端点与凭证来自集成配置页落库的
激活端点（prometheus_config），无 .env 回退。

覆盖的 API（官方 v1 文档）：
- GET /api/v1/status/buildinfo      —— 连接测试 / 版本识别
- GET /api/v1/label/__name__/values —— 指标名检索（自动补全）
- GET /api/v1/query                 —— 即时查询（面板最新值）
- GET /api/v1/query_range           —— 范围查询（趋势图）
- GET /api/v1/targets               —— target up/down（主机巡检）
- GET /api/v1/alerts                —— 活跃告警（同步进告警中心）
"""
from __future__ import annotations

import base64
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request

from config import PROMETHEUS_TIMEOUT_SECONDS

# 数据点数上限：query_range 按步长均分窗口时封顶，防止前端被巨型矩阵拖死。
MAX_RANGE_POINTS = 600


class PrometheusError(RuntimeError):
    """Prometheus API call failed (network, auth or unexpected response)."""


def normalize_base_url(url: str) -> str:
    """与 gitlab_client.normalize_base_url 同语义；Prometheus 常在内网裸 IP
    部署，缺协议时默认补 http:// 而不是 https://。"""
    url = (url or "").strip().rstrip("/")
    if not url:
        raise PrometheusError("Prometheus 地址不能为空")
    if not url.startswith(("http://", "https://")):
        url = "http://" + url
    if not urllib.parse.urlsplit(url).hostname:
        raise PrometheusError("Prometheus 地址格式不正确")
    return url


def _tls_context(insecure_tls: bool) -> ssl.SSLContext | None:
    if not insecure_tls:
        return None
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def request(
    endpoint: dict,
    path: str,
    params: dict | None = None,
    method: str = "GET",
    body: dict | None = None,
) -> dict:
    """对激活端点发一次 API 请求；endpoint 来自 prometheus_config.active_endpoint()。

    Basic Auth：配了 username 就携带（密码解密后使用）；无凭证则匿名。
    返回解析后的 JSON dict（Prometheus 的 {"status","data"} 信封）。
    """
    import prometheus_config

    if endpoint is None:
        endpoint = prometheus_config.active_endpoint()
    if not endpoint:
        raise PrometheusError("Prometheus 未配置——请到「集成配置」页添加并激活端点")
    base_url = endpoint.get("baseUrl") or ""
    if not base_url:
        raise PrometheusError("Prometheus 端点缺少地址")
    query = ("?" + urllib.parse.urlencode(params)) if params else ""
    headers = {"Accept": "application/json"}
    username = endpoint.get("username") or ""
    password = endpoint.get("password") or ""
    if username:
        token = base64.b64encode(f"{username}:{password}".encode()).decode()
        headers["Authorization"] = "Basic " + token
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        f"{base_url}{path}{query}", data=data, method=method, headers=headers
    )
    try:
        with urllib.request.urlopen(
            req,
            timeout=PROMETHEUS_TIMEOUT_SECONDS,
            context=_tls_context(bool(endpoint.get("insecureTls"))),
        ) as resp:
            raw = resp.read().decode()
            if not raw:
                return {}
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise PrometheusError("Prometheus 拒绝了认证（401），请检查用户名与密码") from exc
        if exc.code == 404:
            raise PrometheusError("Prometheus 返回 404，请确认地址指向 Prometheus 实例") from exc
        raise PrometheusError(f"Prometheus 返回 HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise PrometheusError(f"无法连接 Prometheus：{exc}") from exc
    except json.JSONDecodeError as exc:
        raise PrometheusError("Prometheus 返回了无法解析的内容，请确认地址指向 Prometheus 实例") from exc


def _unwrap(payload: dict, label: str) -> dict | list:
    """拆 v1 信封：status!=success 时把 error 抛成可读异常。"""
    if not isinstance(payload, dict) or payload.get("status") != "success":
        error = payload.get("error") if isinstance(payload, dict) else None
        raise PrometheusError(f"Prometheus {label} 查询失败：{error or '响应异常'}")
    return payload.get("data")


def check_connection(endpoint: dict) -> dict:
    """连接测试：/api/v1/status/buildinfo；老版本可能 404，退回 /-/ready。

    返回 {"version": str, "reachable": True}。
    """
    try:
        payload = request(endpoint, "/api/v1/status/buildinfo")
    except PrometheusError as exc:
        # buildinfo 是 2.14+ 才有的端点：404 不算不可达，退回 ready 探测。
        if "404" not in str(exc):
            raise
        req = urllib.request.Request(f"{endpoint.get('baseUrl')}/-/ready")
        try:
            with urllib.request.urlopen(
                req, timeout=PROMETHEUS_TIMEOUT_SECONDS,
                context=_tls_context(bool(endpoint.get("insecureTls"))),
            ) as resp:
                resp.read(64)
        except Exception as e:  # noqa: BLE001 - probe
            raise PrometheusError(f"无法连接 Prometheus：{e}") from e
        return {"version": "unknown", "reachable": True}
    data = _unwrap(payload, "buildinfo") or {}
    return {"version": str(data.get("version") or "unknown"), "reachable": True}


def metric_names(endpoint: dict, q: str = "", limit: int = 50) -> list[dict]:
    """指标名补全：/api/v1/label/__name__/values，q 做包含过滤。"""
    payload = request(endpoint, "/api/v1/label/__name__/values")
    names = _unwrap(payload, "指标名") or []
    q = (q or "").strip()
    matched = [n for n in names if isinstance(n, str) and (not q or q in n)]
    return [{"name": n} for n in matched[: max(1, limit)]]


def instant_query(endpoint: dict, query: str) -> list[dict]:
    """即时查询：返回统一后的 [{metric: {...}, value: float, ts: float}]。"""
    if not (query or "").strip():
        raise PrometheusError("查询语句不能为空")
    payload = request(endpoint, "/api/v1/query", {"query": query})
    data = _unwrap(payload, "即时") or {}
    result = data.get("result") or []
    out = []
    for item in result:
        sample = item.get("value") or [None, None]
        out.append({
            "metric": item.get("metric") or {},
            "value": _num(sample[1]) if len(sample) > 1 else None,
            "ts": sample[0] if len(sample) > 0 else None,
        })
    return out


def range_query(
    endpoint: dict, query: str, start: float, end: float, step: str = "60s"
) -> list[dict]:
    """范围查询：返回统一后的 [{metric, points: [{ts, value}]}]，点数封顶。"""
    if not (query or "").strip():
        raise PrometheusError("查询语句不能为空")
    payload = request(endpoint, "/api/v1/query_range", {
        "query": query, "start": start, "end": end, "step": step,
    })
    data = _unwrap(payload, "范围") or {}
    result = data.get("result") or []
    out = []
    for item in result:
        points = [
            {"ts": p[0], "value": _num(p[1])}
            for p in (item.get("values") or [])
        ]
        if len(points) > MAX_RANGE_POINTS:
            points = points[-MAX_RANGE_POINTS:]
        out.append({"metric": item.get("metric") or {}, "points": points})
    return out


def targets(endpoint: dict) -> list[dict]:
    """/api/v1/targets → 统一 target 列表（含 health / scrapeUrl / labels）。"""
    payload = request(endpoint, "/api/v1/targets")
    data = _unwrap(payload, "targets") or {}
    out = []
    for item in (data.get("activeTargets") or []):
        out.append({
            "scrapeUrl": item.get("scrapeUrl"),
            "health": item.get("health"),  # up | down | unknown
            "lastError": item.get("lastError") or None,
            "lastScrape": item.get("lastScrapeTimestamp"),
            "labels": item.get("labels") or {},
        })
    return out


def active_alerts(endpoint: dict) -> list[dict]:
    """/api/v1/alerts → 统一活跃告警列表（含 alertname/severity/state）。"""
    payload = request(endpoint, "/api/v1/alerts")
    data = _unwrap(payload, "alerts") or {}
    out = []
    for item in (data.get("alerts") or []):
        labels = item.get("labels") or {}
        out.append({
            "state": item.get("state"),  # pending | firing
            "name": labels.get("alertname") or "unnamed",
            "severity": labels.get("severity") or "warning",
            "labels": labels,
            "annotations": item.get("annotations") or {},
            "activeAt": item.get("activeAt"),
            "value": _num(item.get("value")),
        })
    return out


def _num(raw) -> float | None:
    """Prometheus 样本值是字符串（'NaN'/'Inf' 可能出现）。"""
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None

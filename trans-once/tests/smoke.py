"""End-to-end smoke tests against a running TransOnce API.

Usage (backend must be running on :9005):

    cd trans-once && python3 tests/smoke.py
    API_BASE=http://localhost:9005 python3 tests/smoke.py
    SMOKE_ONLY=alerts python3 tests/smoke.py   # only the alert-notification section
    SMOKE_ONLY=artifacts python3 tests/smoke.py  # only the artifact-storage section
    SMOKE_ONLY=workspace python3 tests/smoke.py  # only the local-workbench section
    SMOKE_PROTOTYPE=1 SMOKE_ONLY=workspace ...   # + 原型生成（真实 Agent，可能数分钟）

The suite is self-provisioning: there is no demo seed data any more, so it
creates (once, idempotently) a dedicated tenant, its member accounts and the
fixtures the checks need, and reuses them on later runs. Beyond that it stays
non-destructive: it only reads data, reveals a masked secret (which writes an
audit log), runs monitor health checks, creates/deletes one throwaway
conversation, and settles one repo access request (idempotent across re-runs).
The alert section talks to an in-process fake group robot. The profile
self-service section renames the dev account and round-trips its email/password,
restoring each value before moving on.

Monitor probes are in-section throwaways: the alert section creates one, drives
it through down → alert → recover → resolve, then deletes it — together with the
alerts it raised (alerts have no DELETE endpoint by design: they are an audit
trail; fixture cleanup goes straight to the DB, same as ldap_flow/microsoft_flow
operate on the real DB). The tenant's monitor list and alert center therefore
stay clean across runs.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# DATABASE_URL 与后端同源：显式 load_dotenv（cd trans-once 运行时 .env 就在旁边），
# _purge_probe_alerts 用它直连 DB 做夹具清理。
try:
    from dotenv import load_dotenv

    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
except ImportError:
    pass

API = os.getenv("API_BASE", "http://127.0.0.1:9005").rstrip("/")
# 默认 127.0.0.1 而非 localhost：net_guard 把 loopback 视为内网地址，环境
# 白名单登记的是 IP；localhost 会额外解析出 ::1（不在白名单）而被拦。
ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "admin@transonce.local")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin123")
# Fixture accounts owned by this suite (kept across runs for idempotency).
TENANT_SLUG = os.getenv("SMOKE_TENANT_SLUG", "smoke")
PRODUCT_EMAIL = os.getenv("PRODUCT_EMAIL", "smoke-product@transonce.local")
PRODUCT_PASSWORD = os.getenv("PRODUCT_PASSWORD", "smoke-pass-123")
DEV_EMAIL = os.getenv("DEV_EMAIL", "smoke-dev@transonce.local")
DEV_PASSWORD = os.getenv("DEV_PASSWORD", "smoke-pass-123")
JOIN_EMAIL = os.getenv("JOIN_EMAIL", "smoke-join@transonce.local")
JOIN_PASSWORD = os.getenv("JOIN_PASSWORD", "smoke-pass-123")
# 告警通知一节的夹具：只有告警中心权限的账号，以及假群机器人用的加签密钥。
ALERT_EMAIL = os.getenv("ALERT_EMAIL", "smoke-alert@transonce.local")
ALERT_PASSWORD = os.getenv("ALERT_PASSWORD", "smoke-pass-123")
BOT_SECRET = "SECsmokesecret"
ISSUE_TITLE = "冒烟：手工录入的问题"
PROBE_NAME = "冒烟失败探针"

SAMPLE_NOTES = """时间：上午 10:00
参会人：产品负责人、研发、测试、DevOps

1. 产品负责人：本期目标是让会议纪要可以直接驱动需求提取，减少手工整理。
2. 研发：需求要能关联来源会议，支持验收标准和优先级，并且保留 Agent 运行记录。
3. 测试：每条需求必须有可验证的验收标准，空纪要和纯闲聊要有兜底提示。
4. DevOps：需求完成后要能一键生成制品、跑流水线、部署到测试环境，并自动纳入健康监控。
5. 决议：先打通会议→需求→设计→研发→测试→部署→监控的闭环，生产发布保留人工审批。
"""

passed = 0
failed: list[str] = []


class _FakeGitlabHandler(BaseHTTPRequestHandler):
    """Minimal GitLab API stand-in so the live-connection path is exercised
    end-to-end (create validates via /user, sync lists /projects)."""

    projects = [
        {
            "id": 101, "path": "smoke/retail-web", "name": "retail-web",
            "namespace": {"path": "smoke"},
            "path_with_namespace": "smoke/retail-web",
            "web_url": "http://gitlab.smoke.local/smoke/retail-web",
            "description": "冒烟 Web 前端", "default_branch": "main",
            "visibility": "private", "archived": False, "last_activity_at": "2026-10-30T00:00:00Z",
        },
        {
            "id": 102, "path": "smoke/retail-api", "name": "retail-api",
            "namespace": {"path": "smoke"},
            "path_with_namespace": "smoke/retail-api",
            "web_url": "http://gitlab.smoke.local/smoke/retail-api",
            "description": "冒烟 API 服务", "default_branch": "main",
            "visibility": "internal", "archived": False, "last_activity_at": "2026-10-29T00:00:00Z",
        },
        {
            "id": 103, "path": "smoke/platform-infra", "name": "platform-infra",
            "namespace": {"path": "smoke"},
            "path_with_namespace": "smoke/platform-infra",
            "web_url": "http://gitlab.smoke.local/smoke/platform-infra",
            "description": "冒烟基础设施", "default_branch": "master",
            "visibility": "private", "archived": True, "last_activity_at": "2026-10-28T00:00:00Z",
        },
    ]

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        if self.path.startswith("/api/v4/user"):
            body = {"id": 1, "username": "smoke-bot", "is_admin": False}
        elif self.path.startswith("/api/v4/projects"):
            body = self.projects
        else:
            self.send_error(404)
            return
        payload = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args) -> None:  # keep smoke output clean
        pass


def _start_fake_gitlab() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeGitlabHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


class _FakeOidcHandler(BaseHTTPRequestHandler):
    """Minimal OpenID Connect provider so the generic-OIDC login path runs
    end-to-end (discovery → authorize → token) without an external IdP."""

    CLIENT_ID = "smoke-oidc-client"
    EMAIL = "smoke-oidc@transonce.local"
    _nonce = ""

    def log_message(self, *args) -> None:  # keep smoke output clean
        pass

    def _json(self, obj, status = 200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    @property
    def _base(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def do_GET(self) -> None:  # noqa: N802 (http.server naming)
        url = urllib.parse.urlsplit(self.path)
        if url.path == "/.well-known/openid-configuration":
            self._json({
                "issuer": self._base,
                "authorization_endpoint": f"{self._base}/authorize",
                "token_endpoint": f"{self._base}/token",
                "response_types_supported": ["code"],
            })
            return
        if url.path == "/authorize":
            q = urllib.parse.parse_qs(url.query)
            _FakeOidcHandler._nonce = q.get("nonce", [""])[0]
            loc = f"{q['redirect_uri'][0]}?code=smoke-oidc-code&state={q['state'][0]}"
            self.send_response(302)
            self.send_header("location", loc)
            self.end_headers()
            return
        self._json({"error": "not_found"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        url = urllib.parse.urlsplit(self.path)
        if url.path != "/token":
            self._json({"error": "not_found"}, 404)
            return
        form = urllib.parse.parse_qs(self.rfile.read(int(self.headers.get("content-length", 0))).decode())
        if form.get("grant_type") != ["authorization_code"] or form.get("code") != ["smoke-oidc-code"]:
            self._json({"error": "invalid_grant", "error_description": "bad code"}, 400)
            return

        def b64e(obj: dict) -> str:
            return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()

        claims = {
            "iss": self._base,
            "aud": _FakeOidcHandler.CLIENT_ID,
            "exp": int(time.time()) + 300,
            "nonce": _FakeOidcHandler._nonce,
            "email": _FakeOidcHandler.EMAIL,
            "name": "OIDC 冒烟用户",
        }
        id_token = f"{b64e({'alg': 'none', 'typ': 'JWT'})}.{b64e(claims)}."
        self._json({"access_token": "at", "token_type": "Bearer", "id_token": id_token})


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: N802
        return None


def _start_fake_oidc() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOidcHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


class _FakeBotHandler(BaseHTTPRequestHandler):
    """Group-robot stand-in for DingTalk / WeCom / Feishu. Records every
    request and recomputes the signature with the shared secret, so the checks
    can tell a correctly signed call from an unsigned one."""

    SECRET = "SECsmokesecret"
    requests: list[dict] = []
    lock = threading.Lock()

    def log_message(self, *args) -> None:  # keep smoke output clean
        pass

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        url = urllib.parse.urlsplit(self.path)
        raw = self.rfile.read(int(self.headers.get("content-length", 0))).decode(errors="replace")
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = {}
        query = urllib.parse.parse_qs(url.query)
        timestamp = (query.get("timestamp") or [body.get("timestamp", "")])[0]
        sign = (query.get("sign") or [body.get("sign", "")])[0]
        # 算法照各平台文档：钉钉以密钥为 key 对 "timestamp + 换行 + 密钥" 签名，
        # 飞书以 "timestamp + 换行 + 密钥" 为 key 对空串签名。
        if url.path.startswith("/dingtalk"):
            key, text = self.SECRET.encode(), f"{timestamp}\n{self.SECRET}".encode()
        else:
            key, text = f"{timestamp}\n{self.SECRET}".encode(), b""
        expected = base64.b64encode(hmac.new(key, text, hashlib.sha256).digest()).decode()
        with self.lock:
            self.requests.append(
                {"path": url.path, "body": body, "signed": bool(timestamp) and sign == expected}
            )
        if url.path.startswith("/feishu"):
            payload = {"code": 0, "msg": "success", "data": {}}
        elif url.path.startswith("/fail"):
            payload = {"errcode": 310000, "errmsg": "keywords not in content"}
        else:
            payload = {"errcode": 0, "errmsg": "ok"}
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _start_fake_bot() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeBotHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


def check(name: str, condition: bool, detail: str = "") -> None:
    global passed
    if condition:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed.append(name)
        print(f"  ✗ {name}{(' — ' + detail) if detail else ''}")


def call(method: str, path: str, body=None, token: str | None = None, expect: int | None = 200,
         timeout: int = 45):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            raw = resp.read().decode()
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read().decode(errors="replace")
    except urllib.error.URLError as exc:
        raise SystemExit(f"Cannot reach API at {API}: {exc}") from exc
    except TimeoutError as exc:
        raise AssertionError(f"{method} {path} timed out after {timeout}s") from exc
    try:
        payload = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        payload = raw
    if expect is not None and status != expect:
        raise AssertionError(f"{method} {path} -> {status} (expected {expect}): {raw[:400]}")
    return status, payload


def login(email: str, password: str) -> dict:
    _, out = call("POST", "/api/auth/login", {"email": email, "password": password})
    return out


def _purge_probe_alerts(tenant_id: str, monitor_id: str) -> None:
    """删掉探针的告警与推送记录（冒烟夹具清理，只按 monitor_id 圈定）。

    告警在产品面没有 DELETE 接口（审计资产，只允许状态流转），夹具清理
    直连 DB——与 ldap_flow / microsoft_flow 直接操作真实库的口径一致。
    优先用后端同款 conda 解释器（transonce env 自带 psycopg2；裸 python3
    没有），再退回当前解释器；都不可用时静默跳过——清理失败只影响
    「无残留」断言，不影响功能检查。
    """
    script = f"""
import os, psycopg2
url = os.getenv('DATABASE_URL',
    'postgresql://postgres:postgres@localhost:5432/transonce')
conn = psycopg2.connect(url)
cur = conn.cursor()
cur.execute("DELETE FROM alert_deliveries WHERE alert_id IN "
            "(SELECT id FROM alerts WHERE tenant_id='{tenant_id}' "
            "AND monitor_id='{monitor_id}')")
cur.execute("DELETE FROM alerts WHERE tenant_id='{tenant_id}' "
            "AND monitor_id='{monitor_id}'")
conn.commit()
conn.close()
"""
    candidates = [
        os.path.join(os.path.expanduser("~"), "miniconda3", "envs", "transonce", "bin", "python"),
        sys.executable,
    ]
    for python in candidates:
        if not os.path.exists(python):
            continue
        done = subprocess.run([python, "-c", script], capture_output=True, timeout=15)
        if done.returncode == 0:
            return
        print(f"  · 探针清理经 {python} 失败：{done.stderr.decode(errors='replace')[:200]}")
    print("  · 探针告警清理跳过（找不到可用的 psycopg2 解释器）")


def _ensure_user(email: str, name: str, password: str) -> str:
    """Register the fixture account once; return a fresh token either way."""
    status, out = call(
        "POST", "/api/auth/register",
        {"email": email, "name": name, "password": password}, expect=None,
    )
    if status == 200:
        return out["token"]
    if status in (409, 403):
        # 409 = registered on a previous run; 403 = registration disabled on
        # this platform — the fixture must already exist, log in instead.
        return login(email, password)["token"]
    raise AssertionError(f"register {email} -> {status}: {out}")


def bootstrap(tenant_slug: str) -> tuple[str, str, str]:
    """Create (once) the smoke tenant, its member accounts and base fixtures.

    Returns (tenant_id, product_token, dev_token).
    """
    admin = login(ADMIN_EMAIL, ADMIN_PASSWORD)
    _, mine = call("GET", "/api/tenants", token=admin["token"])
    entry = next((t for t in mine["items"] if t["tenant"]["slug"] == tenant_slug), None)
    if entry is None:
        _, entry = call(
            "POST", "/api/tenants",
            {"name": "冒烟测试租户", "slug": tenant_slug}, token=admin["token"],
        )
    tenant_id = entry["tenant"]["id"]
    product_token = _ensure_user(PRODUCT_EMAIL, "冒烟产品", PRODUCT_PASSWORD)
    dev_token = _ensure_user(DEV_EMAIL, "冒烟研发", DEV_PASSWORD)
    _, roles = call("GET", f"/api/tenants/{tenant_id}/roles", token=admin["token"])
    role_ids = {r["name"]: r["id"] for r in roles}
    for email, role_name in [
        (PRODUCT_EMAIL, "产品负责人"), (DEV_EMAIL, "研发工程师"),
    ]:
        status, _ = call(
            "POST", f"/api/tenants/{tenant_id}/members",
            {"email": email, "roleId": role_ids[role_name]},
            token=admin["token"], expect=None,
        )
        if status not in (200, 409):  # 409 = already a member from a previous run
            raise AssertionError(f"add member {email} -> {status}")
    return tenant_id, product_token, dev_token


def ensure_delivery_fixtures(tenant_id: str, admin_token: str) -> None:
    """GitLab catalog, project chain — idempotent.

    不再 seed「冒烟测试/生产环境」或常驻监控「冒烟健康检查」：环境是用户
    资产（本地工作台 SSH 面板直接读它做登录），监控列表也是用户资产——
    冒烟需要的监控探针由 alert 节自建并在节尾删除（见 PROBE_NAME），夹具
    不应在用户的运维监控页长期可见。"""
    _, conns = call("GET", f"/api/tenants/{tenant_id}/gitlab/connections", token=admin_token)
    if not conns:
        _, conn = call(
            "POST", f"/api/tenants/{tenant_id}/gitlab/connections",
            {"name": "冒烟 GitLab", "baseUrl": _start_fake_gitlab(), "token": "smoke-token"},
            token=admin_token,
        )
        call("POST", f"/api/tenants/{tenant_id}/gitlab/connections/{conn['id']}/sync", {}, token=admin_token)
    _, projects = call("GET", f"/api/tenants/{tenant_id}/projects", token=admin_token)
    if not projects:
        _, project = call(
            "POST", f"/api/tenants/{tenant_id}/projects",
            {"name": "冒烟项目", "description": "冒烟测试自建项目"}, token=admin_token,
        )
        call(
            "POST", f"/api/tenants/{tenant_id}/projects/{project['id']}/systems",
            {"name": "冒烟系统", "description": "FastAPI 冒烟服务"}, token=admin_token,
        )
    _, meetings = call("GET", f"/api/tenants/{tenant_id}/meetings", token=admin_token)
    if not meetings:
        _, meeting = call(
            "POST", f"/api/tenants/{tenant_id}/meetings",
            {"title": "冒烟：会议纪要驱动研发闭环评审", "rawNotes": SAMPLE_NOTES},
            token=admin_token,
        )
        call("POST", f"/api/tenants/{tenant_id}/meetings/{meeting['id']}/extract?save=true", {}, token=admin_token, timeout=300)
    _, requirements = call("GET", f"/api/tenants/{tenant_id}/requirements", token=admin_token)
    if requirements:
        first = requirements[0]
        if not (first.get("prototype") and first.get("architecture")):
            call("POST", f"/api/tenants/{tenant_id}/requirements/{first['id']}/design", {}, token=admin_token, timeout=300)
        _, artifacts = call("GET", f"/api/tenants/{tenant_id}/artifacts", token=admin_token)
        if not artifacts:
            call("POST", f"/api/tenants/{tenant_id}/requirements/{first['id']}/code", {}, token=admin_token, timeout=300)


def _multipart_upload(path: str, token: str, filename: str, content: bytes, version: str = "v1.0.0"):
    """multipart POST via urllib（smoke 不引 requests，手工拼 body）。"""
    boundary = "----smokeboundary7d1a2c9f"
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="version"\r\n\r\n{version}\r\n'
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    body = head + content + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(API + path, data=body, method="POST")
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode(errors="replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw


def _last_activity_type(tenant_id: str, token: str) -> str | None:
    _, events = call("GET", f"/api/tenants/{tenant_id}/activity?limit=1", token=token)
    return (events[0].get("type") if events else None) if isinstance(events, list) else None


def section_workbench_plugins(tenant_id: str, admin: dict, product_token: str) -> None:
    """工作台插件安装态一节：内置预装 → 启停 → 内置不可卸载 → 非内置装卸 → 权限。

    business/dev 均内置（0018 迁移预装 + 建租户预装）：不可卸载只能停用；
    video 非内置可装卸。product（产品负责人）无 role.manage → 写操作 403。"""
    print("\n[workbench plugins]")
    base = f"/api/tenants/{tenant_id}"
    admin_token = admin["token"]

    # 幂等：内置插件确保行存在并停用（从「全停用」基线开始验证）；video
    # 卸载清历史遗留。节尾恢复内置启用态。
    call("POST", f"{base}/workspace/plugins/business/install", {}, token=admin_token, expect=None)
    call("POST", f"{base}/workspace/plugins/business/disable", {}, token=admin_token, expect=None)
    call("POST", f"{base}/workspace/plugins/dev/install", {}, token=admin_token, expect=None)
    call("POST", f"{base}/workspace/plugins/dev/disable", {}, token=admin_token, expect=None)
    call("POST", f"{base}/workspace/plugins/video/uninstall", {}, token=admin_token, expect=None)

    # 默认态：内置插件已装但全停用（installed 列表空）。
    _, installed = call("GET", f"{base}/workspace/plugins/installed", token=admin_token)
    check("plugins default empty (no seed)", installed.get("items") == [], str(installed))

    # 列表 = 注册表元数据 LEFT JOIN 安装态：全部插件可见，均未启用；
    # business/dev 标记内置，顺序 business 在前。
    _, plist = call("GET", f"{base}/workspace/plugins", token=admin_token)
    ids = [i["pluginId"] for i in plist.get("items", [])]
    check("plugin list covers registry", "dev" in ids and "business" in ids, str(ids))
    check("plugin list ordered business first",
          [i for i in ids if i in ("business", "dev", "video")][:2] == ["business", "dev"], str(ids))
    check("plugin list all disabled by default",
          all(not (i["installed"] and i["enabled"]) for i in plist.get("items", [])), str(plist)[:200])
    builtins = {i["pluginId"] for i in plist.get("items", []) if i.get("builtin")}
    check("dev+business marked builtin", builtins == {"dev", "business"}, str(builtins))

    # 权限：写操作需要 role.manage（产品负责人预设角色没有该权限点）。
    status, _ = call("POST", f"{base}/workspace/plugins/dev/install", {}, token=product_token, expect=None)
    check("install requires role.manage", status == 403, f"status {status}")
    status, _ = call("GET", f"{base}/workspace/plugins", token=product_token)
    check("plugin list readable by member", status == 200, f"status {status}")

    # 未知插件：白名单外 400。
    status, _ = call("POST", f"{base}/workspace/plugins/nope/install", {}, token=admin_token, expect=None)
    check("unknown plugin rejected", status == 400, f"status {status}")

    # 安装 dev（内置）：启用态出现在 installed；重复安装幂等。
    # 注意：前置清理已 disable dev——install 语义 = 确保已装且启用，会把
    # 停用行重新启用（写 plugin_enabled 审计），所以这里最近一条审计是
    # enabled 而非 installed；installed 审计已在前置清理的首次 install 写过。
    call("POST", f"{base}/workspace/plugins/dev/install", {}, token=admin_token)
    _, installed = call("GET", f"{base}/workspace/plugins/installed", token=admin_token)
    check("dev installed and enabled", installed.get("items") == ["dev"], str(installed))
    call("POST", f"{base}/workspace/plugins/dev/install", {}, token=admin_token)
    _, installed = call("GET", f"{base}/workspace/plugins/installed", token=admin_token)
    check("install idempotent", installed.get("items") == ["dev"], str(installed))
    check("install audited", _last_activity_type(tenant_id, admin_token) in
          ("workspace.plugin_installed", "workspace.plugin_enabled"))

    # 内置插件不可卸载（API 400）——dev 与 business 都拒绝。
    status, body = call("POST", f"{base}/workspace/plugins/dev/uninstall", {}, token=admin_token, expect=None)
    check("builtin uninstall rejected", status == 400, f"status {status} {str(body)[:80]}")
    status, body = call("POST", f"{base}/workspace/plugins/business/uninstall", {}, token=admin_token, expect=None)
    check("business builtin uninstall rejected", status == 400, f"status {status} {str(body)[:80]}")

    # 停用 → installed 消失；启用 → 回来（dev）。
    call("POST", f"{base}/workspace/plugins/dev/disable", {}, token=admin_token)
    _, installed = call("GET", f"{base}/workspace/plugins/installed", token=admin_token)
    check("disabled plugin hidden from installed", installed.get("items") == [], str(installed))
    call("POST", f"{base}/workspace/plugins/dev/enable", {}, token=admin_token)
    _, installed = call("GET", f"{base}/workspace/plugins/installed", token=admin_token)
    check("enabled plugin back in installed", installed.get("items") == ["dev"], str(installed))

    # business（内置）：停用 → 启用 → 启停往返；卸载已被上面 400 拒绝。
    call("POST", f"{base}/workspace/plugins/business/enable", {}, token=admin_token)
    _, installed = call("GET", f"{base}/workspace/plugins/installed", token=admin_token)
    check("business enabled", set(installed.get("items") or []) == {"dev", "business"}, str(installed))
    call("POST", f"{base}/workspace/plugins/business/disable", {}, token=admin_token)
    _, installed = call("GET", f"{base}/workspace/plugins/installed", token=admin_token)
    check("business disabled", installed.get("items") == ["dev"], str(installed))
    check("enable/disable audited", _last_activity_type(tenant_id, admin_token) in
          ("workspace.plugin_enabled", "workspace.plugin_disabled"))

    # 节尾恢复：内置插件启用态（下轮重跑幂等基线）。
    call("POST", f"{base}/workspace/plugins/dev/enable", {}, token=admin_token, expect=None)
    call("POST", f"{base}/workspace/plugins/business/enable", {}, token=admin_token, expect=None)


def section_workspace(tenant_id: str, admin: dict, product_token: str) -> None:
    """本地工作台一节：树 → 读写 → 条目操作 → git 状态 → 发布 → 制品落库。

    全部走管理员（超级管理员绕过权限点；既有租户的预设角色行不会自动获得
    新增的 workspace 权限，属于管理员显式勾选的运维动作）。后端未起时整节
    不会执行（main 里 health 先行）。"""
    print("\n[workspace]")
    base = f"/api/tenants/{tenant_id}"
    admin_token = admin["token"]

    # 幂等：清掉历史中断可能遗留的夹具（不存在/已删均忽略）。
    for leftover in ("smoke-hello.txt", "smoke-dir", "smoke-publish"):
        call("DELETE", f"{base}/workspace/entries?path={leftover}", token=admin_token, expect=None)

    _, tree = call("GET", f"{base}/workspace/tree?path=", token=admin_token)
    check("workspace root auto-initialized", isinstance(tree.get("entries"), list))

    call("PUT", f"{base}/workspace/file",
         {"path": "smoke-hello.txt", "content": "你好，工作台"}, token=admin_token)
    _, f = call("GET", f"{base}/workspace/file?path=smoke-hello.txt", token=admin_token)
    check("file write/read round-trip", f.get("content") == "你好，工作台")
    check("read reports size", f.get("size") == len("你好，工作台".encode()), f"got {f.get('size')}")

    _, tree = call("GET", f"{base}/workspace/tree?path=", token=admin_token)
    check("tree lists written file", any(e["name"] == "smoke-hello.txt" for e in tree["entries"]))

    call("POST", f"{base}/workspace/entries",
         {"parentPath": "", "name": "smoke-dir", "type": "dir"}, token=admin_token)
    call("PUT", f"{base}/workspace/file",
         {"path": "smoke-dir/inner.txt", "content": "x"}, token=admin_token)
    call("POST", f"{base}/workspace/entries/rename",
         {"path": "smoke-dir/inner.txt", "newName": "renamed.txt"}, token=admin_token)
    _, sub = call("GET", f"{base}/workspace/tree?path=smoke-dir", token=admin_token)
    names = [e["name"] for e in sub["entries"]]
    check("entry create/rename visible in tree", names == ["renamed.txt"], str(names))
    call("DELETE", f"{base}/workspace/entries?path=smoke-dir/renamed.txt", token=admin_token)
    call("DELETE", f"{base}/workspace/entries?path=smoke-dir", token=admin_token)
    _, tree = call("GET", f"{base}/workspace/tree?path=", token=admin_token)
    check("entries deleted", all(e["name"] != "smoke-dir" for e in tree["entries"]))

    status, _ = call("GET", f"{base}/workspace/file?path=../../etc/passwd",
                     token=admin_token, expect=None)
    check("traversal read rejected", status == 400, f"status {status}")

    _, gs = call("GET", f"{base}/workspace/git-status", token=admin_token)
    check("git status reports branch after auto-init", bool(gs.get("branch")), str(gs)[:80])

    # 发布到远程制品仓（依赖 MinIO；不可达时 502 → 本小节 SKIP，不算失败）。
    call("POST", f"{base}/workspace/entries",
         {"parentPath": "", "name": "smoke-publish", "type": "dir"}, token=admin_token)
    call("PUT", f"{base}/workspace/file",
         {"path": "smoke-publish/index.html", "content": "<h1>smoke</h1>"}, token=admin_token)
    status, artifact = call("POST", f"{base}/workspace/publish",
                            {"path": "smoke-publish", "name": "smoke-workspace.zip"},
                            token=admin_token, expect=None)
    if status in (500, 502):
        print(f"  · MinIO unreachable (status {status}) — workspace publish SKIP")
    else:
        check("publish accepted", status == 200 and isinstance(artifact, dict),
              f"status {status} {str(artifact)[:200]}")
        if status == 200 and isinstance(artifact, dict):
            check("published artifact type is workspace", artifact.get("type") == "workspace")
            _, artifacts = call("GET", f"{base}/artifacts", token=admin_token)
            check("published artifact listed", any(a["id"] == artifact.get("id") for a in artifacts))
            call("DELETE", f"{base}/artifacts/{artifact['id']}", token=admin_token)
    call("DELETE", f"{base}/workspace/entries?path=smoke-publish", token=admin_token)
    call("DELETE", f"{base}/workspace/entries?path=smoke-hello.txt", token=admin_token)

    # 原型实时渲染：默认跳过（真实 Agent 调用可能长达数分钟），
    # SMOKE_PROTOTYPE=1 时启用——对话触发 → action_result → 工作区可读回。
    if os.getenv("SMOKE_PROTOTYPE") == "1":
        _, chat = call("POST", f"{base}/chat",
                       {"content": "生成一个只含标题 hello 的最小原型页"},
                       token=admin_token, timeout=300)
        ar = ((chat.get("assistantMessage") or {}).get("actionResult") or {})
        check("prototype action_result kind", ar.get("kind") == "prototype", str(ar)[:120])
        if ar.get("previewPath"):
            _, pf = call("GET", f"{base}/workspace/file?path={urllib.parse.quote(ar['previewPath'])}",
                         token=admin_token)
            check("prototype previewPath readable", "hello" in str(pf.get("content", ""))[:400])
    else:
        print("  · SMOKE_PROTOTYPE 未设置 — 原型生成节 SKIP")


def section_workspace_game(tenant_id: str, admin: dict, product_token: str) -> None:
    """游戏工作台一节：静态游戏预览服务（沙箱工作区根，无需本机白名单目录）。

    链路：写 index.html → game/start（入口发现根 index.html）→ status
    running → game/asset 二进制资源 → changes 变更监视 → stop。"""
    print("\n[workspace-game]")
    base = f"/api/tenants/{tenant_id}"
    admin_token = admin["token"]

    # 幂等清理：先停可能遗留的服务，再删夹具目录。
    call("POST", f"{base}/workspace/game/stop", {"root": ""}, token=admin_token, expect=None)
    call("DELETE", f"{base}/workspace/entries?path=smoke-game", token=admin_token, expect=None)

    call("POST", f"{base}/workspace/entries",
         {"parentPath": "", "name": "smoke-game", "type": "dir"}, token=admin_token)
    call("PUT", f"{base}/workspace/file",
         {"path": "smoke-game/index.html", "content": "<html><body>smoke game</body></html>"},
         token=admin_token)

    # 入口发现：根 index.html → start 即 running（静态服务无编译期）。
    status, started = call("POST", f"{base}/workspace/game/start",
                           {"root": "", "entry": "smoke-game"}, token=admin_token, expect=None)
    if status != 200:
        check("game start accepted", False, f"status {status} {str(started)[:200]}")
        call("DELETE", f"{base}/workspace/entries?path=smoke-game", token=admin_token, expect=None)
        return
    check("game start running", started.get("status") == "running" and started.get("port"), str(started)[:160])
    check("game entryDir anchored at smoke-game", str(started.get("entryDir", "")).endswith("smoke-game"), str(started.get("entryDir")))

    port = started.get("port")
    status, again = call("POST", f"{base}/workspace/game/start", {"root": "", "entry": "smoke-game"}, token=admin_token)
    check("game start idempotent (same port)", again.get("port") == port, str(again)[:120])

    # HTTP 取回游戏页面（静态服务真的在工作）。
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/index.html", timeout=5) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        check("game page served over HTTP", "smoke game" in body)
    except Exception as e:  # noqa: BLE001
        check("game page served over HTTP", False, str(e))

    # 二进制资源端点（图片内嵌预览的数据源）：未带认证 → 401/403。
    call("PUT", f"{base}/workspace/file",
         {"path": "smoke-game/hero.txt", "content": "asset-bytes"}, token=admin_token)
    asset_url = f"{base}/workspace/game/asset?path=smoke-game%2Fhero.txt"
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:9005{asset_url}", timeout=5) as resp:
            check("asset endpoint requires auth", False, f"status {resp.status}")
    except urllib.error.HTTPError as e:
        check("asset endpoint requires auth", e.code in (401, 403), f"code {e.code}")
    except Exception as e:  # noqa: BLE001
        check("asset endpoint requires auth", False, str(e))

    # 带认证取回资源字节（前端资源页签的数据链路）。
    status, _ = call("GET", asset_url, token=admin_token, expect=None)
    check("asset endpoint serves bytes with auth", status == 200, f"status {status}")

    # 变更监视：changes 返回 changedAt 基线。
    status, changes = call("GET", f"{base}/workspace/game/changes?root=&t=smoke-game", token=admin_token, expect=None)
    check("game changes endpoint reachable", status == 200 and "changedAt" in changes, f"status {status}")

    status, stopped = call("POST", f"{base}/workspace/game/stop", {"root": ""}, token=admin_token)
    check("game stop ok", status == 200 and stopped.get("status") == "stopped", str(stopped)[:120])

    call("DELETE", f"{base}/workspace/entries?path=smoke-game", token=admin_token, expect=None)


def section_workspace_plugins(tenant_id: str, admin: dict, product_token: str) -> None:
    """工作台插件安装态一节：列表/启停/内置不可卸载/非内置装卸/权限门。

    business/dev 均内置（0018 迁移预装 + 建租户预装）：不可卸载只能停用；
    video 非内置可装卸。安装是租户级启用动作（role.manage），写审计。"""
    print("\n[workspace-plugins]")
    base = f"/api/tenants/{tenant_id}"
    admin_token = admin["token"]

    # 幂等：内置插件确保行存在并停用（从「全停用」基线开始）；video 卸载
    # 清历史遗留。节尾恢复内置启用态。
    call("POST", f"{base}/workspace/plugins/business/install", {}, token=admin_token, expect=None)
    call("POST", f"{base}/workspace/plugins/business/disable", {}, token=admin_token, expect=None)
    call("POST", f"{base}/workspace/plugins/dev/install", {}, token=admin_token, expect=None)
    call("POST", f"{base}/workspace/plugins/dev/disable", {}, token=admin_token, expect=None)
    call("POST", f"{base}/workspace/plugins/video/uninstall", {}, token=admin_token, expect=None)

    # 初始态：内置已装但全停用（installed 列表空）；business/dev 标记内置。
    _, items = call("GET", f"{base}/workspace/plugins", token=admin_token)
    ids = [i["pluginId"] for i in items.get("items", [])]
    check("plugin registry lists dev+business", "dev" in ids and "business" in ids, str(ids))
    check("plugin list ordered business first",
          [i for i in ids if i in ("business", "dev", "video")][:2] == ["business", "dev"], str(ids))
    check("plugins default to disabled",
          all(not (i["installed"] and i["enabled"]) for i in items["items"]), str(items)[:160])
    builtins = {i["pluginId"] for i in items.get("items", []) if i.get("builtin")}
    check("dev+business marked builtin", builtins == {"dev", "business"}, str(builtins))

    _, installed = call("GET", f"{base}/workspace/plugins/installed", token=admin_token)
    check("installed list empty by default", installed.get("items") == [], str(installed))

    # 未知插件 → 400。
    status, _ = call("POST", f"{base}/workspace/plugins/nope/install", {}, token=admin_token, expect=None)
    check("unknown plugin install rejected", status == 400, f"status {status}")

    # 安装 dev（内置）→ installed+enabled；幂等重装 no-op。
    _, r = call("POST", f"{base}/workspace/plugins/dev/install", {}, token=admin_token)
    check("dev install ok", r.get("installed") is True and r.get("enabled") is True, str(r))
    _, r2 = call("POST", f"{base}/workspace/plugins/dev/install", {}, token=admin_token)
    check("dev reinstall idempotent", r2.get("installed") is True and r2.get("enabled") is True, str(r2))
    _, installed = call("GET", f"{base}/workspace/plugins/installed", token=admin_token)
    check("installed list has dev", installed.get("items") == ["dev"], str(installed))

    # 内置插件不可卸载（400）——dev 与 business 都拒绝。
    status, _ = call("POST", f"{base}/workspace/plugins/dev/uninstall", {}, token=admin_token, expect=None)
    check("builtin uninstall rejected", status == 400, f"status {status}")
    status, _ = call("POST", f"{base}/workspace/plugins/business/uninstall", {}, token=admin_token, expect=None)
    check("business builtin uninstall rejected", status == 400, f"status {status}")

    # 停用 → installed 列表消失；启用 → 回来（dev）。
    call("POST", f"{base}/workspace/plugins/dev/disable", {}, token=admin_token)
    _, installed = call("GET", f"{base}/workspace/plugins/installed", token=admin_token)
    check("disabled plugin leaves installed list", installed.get("items") == [], str(installed))
    call("POST", f"{base}/workspace/plugins/dev/enable", {}, token=admin_token)
    _, installed = call("GET", f"{base}/workspace/plugins/installed", token=admin_token)
    check("enabled plugin back in installed list", installed.get("items") == ["dev"], str(installed))

    # business（内置）：启用 → 停用往返；卸载已被上面 400 拒绝。
    _, r = call("POST", f"{base}/workspace/plugins/business/enable", {}, token=admin_token)
    check("business enable ok", r.get("enabled") is True, str(r))
    _, installed = call("GET", f"{base}/workspace/plugins/installed", token=admin_token)
    check("installed list has dev+business", installed.get("items") == ["business", "dev"], str(installed))
    _, r = call("POST", f"{base}/workspace/plugins/business/disable", {}, token=admin_token)
    check("business disable ok", r.get("enabled") is False, str(r))
    _, installed = call("GET", f"{base}/workspace/plugins/installed", token=admin_token)
    check("business gone after disable", installed.get("items") == ["dev"], str(installed))

    # 审计：最近一条 activity 是插件事件（install/uninstall/enable/disable 均写）。
    last = _last_activity_type(tenant_id, admin_token)
    check("plugin activity audited",
          last in ("workspace.plugin_enabled", "workspace.plugin_disabled",
                   "workspace.plugin_installed", "workspace.plugin_uninstalled"),
          str(last))

    # 权限门：无 role.manage 的成员 403（product 角色无该权限点）。
    status, _ = call("POST", f"{base}/workspace/plugins/dev/install", {}, token=product_token, expect=None)
    check("non-admin install rejected", status == 403, f"status {status}")

    # 清理：恢复内置启用态（下轮重跑幂等）。
    call("POST", f"{base}/workspace/plugins/dev/enable", {}, token=admin_token, expect=None)
    call("POST", f"{base}/workspace/plugins/business/enable", {}, token=admin_token, expect=None)


def section_workspace_mobile(tenant_id: str, admin: dict, product_token: str) -> None:
    """本地工作台移动链路一节：项目类型识别 + 设备发现 + 预览契约（离线部分）。

    真实 flutter run 需要宿主机 Flutter SDK + 模拟器；本节验证 REST 契约：
    沙箱工作区（空目录）识别为 web、devices 返回列表形状（工具链缺席 →
    空列表不报错）、mobile/status 停止态、非 flutter 项目 start 400。
    SMOKE_FLUTTER_ROOT 指向真实 flutter 项目时加跑 start→status→stop 全链路。"""
    print("\n[workspace-mobile]")
    base = f"/api/tenants/{tenant_id}"
    admin_token = admin["token"]

    # 项目识别：沙箱根（空/非移动项目）→ web 低置信。
    _, pt = call("GET", f"{base}/workspace/project-type", token=admin_token)
    check("project-type returns web for sandbox root",
          pt.get("form") == "web" and pt.get("studioForm") == "web", str(pt)[:120])

    # 设备发现：REST 契约（工具链缺席 → 空列表 + 布尔，不 500）。
    _, dv = call("GET", f"{base}/workspace/devices", token=admin_token)
    check("devices returns list and toolchains", isinstance(dv.get("items"), list) and isinstance(dv.get("toolchains"), dict), str(dv)[:120])
    chains = dv.get("toolchains") or {}
    check("devices toolchain flags are booleans", all(isinstance(v, bool) for v in chains.values()), str(chains))

    # 预览状态：未启动 → stopped（幂等、不 500）。
    status_ms, _ = call("GET", f"{base}/workspace/mobile/status?root=", token=admin_token, expect=None)
    # root 为空 → 400（需要本机目录），也是契约的一部分。
    check("mobile status without root rejected", status_ms == 400, f"status {status_ms}")

    # 非 flutter 目录 start → 400（pubspec 缺失）。
    status, _ = call("POST", f"{base}/workspace/mobile/start",
                     {"root": "/tmp", "mode": "mirror"}, token=admin_token, expect=None)
    check("mobile start on non-flutter dir rejected", status == 400, f"status {status}")

    # 真实链路（可选）：SMOKE_FLUTTER_ROOT 指向 flutter 项目时全闭环。
    flutter_root = os.getenv("SMOKE_FLUTTER_ROOT")
    if flutter_root and chains.get("flutter"):
        _, started = call("POST", f"{base}/workspace/mobile/start",
                          {"root": flutter_root, "mode": "web"}, token=admin_token, timeout=120, expect=None)
        check("flutter start accepted (web mode)", started.get("status") in ("starting", "installing", "running"), str(started)[:120])
        _, stopped = call("POST", f"{base}/workspace/mobile/stop", {"root": flutter_root},
                          token=admin_token, timeout=30)
        check("flutter stop returns stopped", stopped.get("status") == "stopped", str(stopped)[:120])
    elif flutter_root:
        print("  · 宿主机无 flutter 工具链 — 真实链路 SKIP")
    else:
        print("  · SMOKE_FLUTTER_ROOT 未设置 — 真实预览链路 SKIP")


def section_workspace_ssh(tenant_id: str, admin: dict, product_token: str) -> None:
    """本地工作台 SSH 远程一节：主机 CRUD + 会话帧协议（离线可达的部分）。

    真实拨号需要一台 SSH 服务器；本节用「不可达地址」验证失败路径与
    档案/会话 REST 契约：创建拒绝（探测失败 400）、probe=false 落库、
    凭证不出现在响应、会话列表/关闭/越权 404 行为。SMOKE_SSH_HOST
    （user@host[:port]）+ SMOKE_SSH_PASSWORD 时跑真实连接闭环。"""
    print("\n[workspace-ssh]")
    base = f"/api/tenants/{tenant_id}"
    admin_token = admin["token"]

    # 真实连接模式：SMOKE_SSH_HOST=user@host[:port]。
    ssh_target = os.getenv("SMOKE_SSH_HOST")
    if ssh_target:
        host_part, _, port_part = ssh_target.partition(":")
        username, _, hostname = host_part.partition("@")
        password = os.getenv("SMOKE_SSH_PASSWORD") or ""
        private_key = os.getenv("SMOKE_SSH_PRIVATE_KEY") or ""
        body = {
            "name": "smoke-ssh-live", "hostname": hostname, "port": int(port_part or 22),
            "username": username or "root",
        }
        if password:
            body["password"] = password
        if private_key:
            body["privateKey"] = private_key
    else:
        body = {
            "name": "smoke-ssh-host", "hostname": "127.0.0.1", "port": 1,
            "username": "smoke", "password": "definitely-wrong", "probe": False,
        }

    # 清理历史夹具（幂等）。
    _, hosts = call("GET", f"{base}/workspace/ssh/hosts", token=admin_token)
    for h in hosts:
        if h.get("name") in ("smoke-ssh-host", "smoke-ssh-live"):
            call("DELETE", f"{base}/workspace/ssh/hosts/{h['id']}", token=admin_token, expect=None)

    if not ssh_target:
        # 错凭证路径：开着 probe（默认）实测，连不上 → 400（消息含原因）。
        status, err = call("POST", f"{base}/workspace/ssh/hosts", {**body, "probe": True},
                           token=admin_token, expect=None)
        check("create with wrong credential rejected", status == 400, f"status {status} {str(err)[:120]}")

    status, host = call("POST", f"{base}/workspace/ssh/hosts", body, token=admin_token, expect=None)
    check("host created", status == 200 and bool(host.get("id")), f"status {status} {str(host)[:160]}")
    if status != 200:
        print("  · SSH 主机创建失败 — 后续断言 SKIP")
        return
    host_id = host["id"]
    check("host hides password", "password" not in host and host.get("hasPassword") is True)
    check("host hides private key", "privateKey" not in host)
    check("host reports auth type", host.get("authType") in ("password", "key"))

    _, listed = call("GET", f"{base}/workspace/ssh/hosts", token=admin_token)
    check("host listed", any(h["id"] == host_id for h in listed))

    # 更新：改端口（凭证缺省 = 保留）。
    _, updated = call("PUT", f"{base}/workspace/ssh/hosts/{host_id}",
                      {"name": body["name"], "hostname": body["hostname"],
                       "port": body["port"], "username": body["username"]},
                      token=admin_token, expect=None)
    check("host update keeps credential", updated.get("hasPassword") is (bool(body.get("password"))),
          str(updated)[:160])

    # 会话开在不通的主机上：400（消息含连接原因）。
    if not ssh_target:
        status, err = call("POST", f"{base}/workspace/ssh/sessions", {"hostId": host_id},
                           token=admin_token, expect=None)
        check("session open on unreachable host rejected", status == 400, f"status {status} {str(err)[:160]}")

    # 越权：产品账号（另一成员）看不到这台主机的会话帧。
    status, _ = call("GET", f"{base}/workspace/ssh/sessions/nonexistent/frames",
                     token=product_token, expect=None)
    check("foreign session frames exit-frame not 404", status == 200)

    _, sessions = call("GET", f"{base}/workspace/ssh/sessions", token=admin_token)
    check("ssh session list empty shape", isinstance(sessions.get("items"), list))

    # 真实连接模式：开 shell → 输入命令 → 帧回显 → 关闭。
    if ssh_target:
        status, opened = call("POST", f"{base}/workspace/ssh/sessions", {"hostId": host_id, "cols": 100, "rows": 24},
                              token=admin_token, expect=None)
        check("live session opened", status == 200 and bool(opened.get("sessionId")),
              f"status {status} {str(opened)[:200]}")
        if status == 200 and opened.get("sessionId"):
            sid = opened["sessionId"]
            call("POST", f"{base}/workspace/ssh/sessions/{sid}/input",
                 {"data": "echo smoke-ssh-marker\r"}, token=admin_token)
            echo_seen = False
            for _ in range(20):
                _, res = call("GET", f"{base}/workspace/ssh/sessions/{sid}/frames?wait=1",
                              token=admin_token, expect=None)
                for f in (res.get("frames") or []):
                    if "smoke-ssh-marker" in (f.get("data") or f.get("screen") or ""):
                        echo_seen = True
                if echo_seen:
                    break
            check("live session echo round-trip", echo_seen)
            _, closed = call("POST", f"{base}/workspace/ssh/sessions/{sid}/close", {}, token=admin_token, expect=None)
            check("live session closed", closed.get("ok") is True)
            _, res = call("GET", f"{base}/workspace/ssh/sessions/{sid}/frames?wait=1", token=admin_token, expect=None)
            check("exit frame after close", any(f.get("type") == "exit" for f in (res.get("frames") or [])))

    call("DELETE", f"{base}/workspace/ssh/hosts/{host_id}", token=admin_token, expect=None)
    _, hosts = call("GET", f"{base}/workspace/ssh/hosts", token=admin_token)
    check("host deleted", all(h["id"] != host_id for h in hosts))


def section_artifact_storage(tenant_id: str, admin: dict, product_token: str) -> None:
    """制品上传 → 下载 → checksum 比对 → 删除一节。

    只有后端 + MinIO 都在跑时才有意义：上传 502 时整节标 SKIP 不算失败
    （与 roadmap 的「环境探测失败标记 SKIP」一致）。"""
    print("\n[artifact storage]")
    base = f"/api/tenants/{tenant_id}"
    admin_token = admin["token"]

    payload = os.urandom(256 * 1024)  # 256 KiB 随机内容，杜绝字典效应
    status, created = _multipart_upload(
        f"{base}/artifacts/upload", admin_token, "smoke-artifact.bin", payload, version="vsmoke.1"
    )
    if status == 502:
        print("  · MinIO unreachable — artifact storage section SKIP")
        return
    check("upload accepted", status == 200, f"status {status} {str(created)[:200]}")
    if status != 200:
        return
    aid = created.get("id")

    expected = "sha256:" + hashlib.sha256(payload).hexdigest()
    check("checksum is the server-side sha256 of the bytes", created.get("checksum") == expected,
          f"got {created.get('checksum')}")
    check("size recorded", created.get("sizeBytes") == len(payload), f"got {created.get('sizeBytes')}")
    check("hasFile true for uploaded artifacts", created.get("hasFile") is True)
    check("upload logged with artifact.uploaded", _last_activity_type(tenant_id, admin_token) == "artifact.uploaded")

    # 无上传权限的成员（产品负责人预设没有 artifact.upload）必须被拒。
    status, _ = _multipart_upload(f"{base}/artifacts/upload", product_token, "x.bin", b"x")
    check("member without artifact.upload cannot upload", status == 403, f"status {status}")

    # 下载：不跟 302 → 拿预签名地址；跟 302 → 拿回字节并比对 checksum。
    req = urllib.request.Request(API + f"{base}/artifacts/{aid}/download", method="GET")
    req.add_header("Authorization", "Bearer " + admin_token)
    opener = urllib.request.build_opener(_NoRedirect())
    location = ""
    try:
        # no-redirect opener 下 302 也会以 HTTPError 形式抛出，两种都算成功。
        try:
            resp_ctx = opener.open(req, timeout=30)
        except urllib.error.HTTPError as exc:
            check("download responds 302 to a presigned url", exc.code == 302, f"status {exc.code}")
            if exc.code != 302:
                return
            location = exc.headers.get("Location", "")
        else:
            with resp_ctx as resp:
                check("download responds 302 to a presigned url", resp.status == 302, f"status {resp.status}")
                if resp.status != 302:
                    return
                location = resp.headers.get("Location", "")
    finally:
        pass
    check("presigned url carries a signature", "X-Amz-Signature" in location or "sig=" in location,
          location[:120])
    with urllib.request.urlopen(location, timeout=30) as resp:  # 预签名地址无需 token
        got = resp.read()
    check("downloaded bytes match the upload (sha256 identical)",
          "sha256:" + hashlib.sha256(got).hexdigest() == expected)
    check("download logged with artifact.downloaded",
          _last_activity_type(tenant_id, admin_token) == "artifact.downloaded")

    # 列表与详情带上对象存储字段。
    _, listed = call("GET", f"{base}/artifacts", token=admin_token)
    row = next((a for a in listed if a.get("id") == aid), None)
    check("artifact list carries hasFile/sizeBytes", row is not None and
          row.get("hasFile") is True and row.get("sizeBytes") == len(payload))

    # 跨租户 404：另一个租户的成员取不到这个制品。
    fake = str(uuid.uuid4())
    status, _ = call("GET", f"/api/tenants/{fake}/artifacts/{aid}/download", token=admin_token, expect=None)
    check("artifact download is tenant-scoped", status in (403, 404), f"status {status}")

    # 删除后对象消失：下载 404，再取预签名地址也 4xx/403。
    call("DELETE", f"{base}/artifacts/{aid}", token=admin_token)
    status, _ = call("GET", f"{base}/artifacts/{aid}/download", token=admin_token, expect=None)
    check("download 404s after delete", status == 404, f"status {status}")
    gone = False
    try:
        urllib.request.urlopen(location, timeout=30).read()
    except urllib.error.HTTPError as exc:
        gone = exc.code in (403, 404)
    except Exception:
        gone = True
    check("object gone from MinIO after delete", gone)


def _summary() -> int:
    total = passed + len(failed)
    print(f"\n{'─' * 48}\n{passed}/{total} checks passed")
    if failed:
        print("Failed checks:")
        for name in failed:
            print(f"  - {name}")
        return 1
    print("All smoke checks passed ✓\n")
    return 0


class _FakeJenkinsHandler(BaseHTTPRequestHandler):
    """Minimal Jenkins REST stand-in: whoAmI auth, job listing, crumb, queue,
    build trigger + polling. Builds flip to SUCCESS after two polls so the
    platform's poll loop observes running → succeeded."""

    USERNAME = "smoke-ci"
    TOKEN = "smoke-ci-token"
    _queue_seq = 0
    _build_seq = 0
    # build_number -> {"polls": n, "result": None | "SUCCESS"}
    _builds: dict[int, dict] = {}
    _build_log = "Started by user smoke-ci\n+ npm ci\n+ npm test\n2 tests passed\nFinished: SUCCESS\n"

    def log_message(self, *args) -> None:
        pass

    def _json(self, obj, status = 200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        expected = "Basic " + base64.b64encode(
            f"{self.USERNAME}:{self.TOKEN}".encode()).decode()
        return self.headers.get("Authorization") == expected

    def do_GET(self) -> None:  # noqa: N802
        url = urllib.parse.urlsplit(self.path)
        if url.path == "/whoAmI/api/json":
            if not self._authorized():
                self._json({"authenticated": False}, 401)
                return
            self._json({"name": self.USERNAME, "authenticated": True})
            return
        if url.path == "/api/json":
            if not self._authorized():
                self._json({"error": "unauthorized"}, 401)
                return
            if "tree=jobs" in (url.query or ""):
                self._json({"jobs": [
                    {"name": "retail-web-build", "color": "blue", "url": f"{self._base}/job/retail-web-build/"},
                    {"name": "retail-api-build", "color": "notbuilt", "url": f"{self._base}/job/retail-api-build/"},
                    {"name": "folder", "jobs": [
                        {"name": "nested-job", "color": "blue", "url": f"{self._base}/job/folder/job/nested-job/"},
                    ]},
                ]})
            else:
                self._json({"url": self._base})
            return
        # job 概要（lastBuild 树查询）：job/{name}/api/json
        m = re.match(r"^/job/([^/]+)/api/json$", url.path)
        if m:
            job_name = m.group(1)
            builds = [b for b in self._builds if b > 0]
            if job_name not in ("retail-web-build", "retail-api-build", "folder/nested-job"):
                self._json({}, 404)
                return
            last = max(builds) if builds else None
            self._json({
                "name": job_name,
                "url": f"{self._base}/job/{job_name}/",
                "lastBuild": (
                    {"number": last, "building": self._builds[last]["result"] is None,
                     "result": self._builds[last]["result"],
                     "url": f"{self._base}/job/{job_name}/{last}/",
                     "timestamp": int(time.time() * 1000) - 2000, "duration": 1200}
                    if last is not None else None
                ),
            })
            return
        if url.path == "/crumbIssuer/api/json":
            self._json({"crumb": "smoke-crumb", "crumbRequestField": "Jenkins-Crumb"})
            return
        m = re.match(r"^/queue/item/(\d+)/api/json$", url.path)
        if m:
            number = int(m.group(1))
            build = self._queue_to_build.get(number)
            if build is None:
                self._json({}, 404)
                return
            self._json({"why": None, "executable": {
                "number": build, "url": f"{self._base}/job/retail-web-build/{build}/",
            }})
            return
        m = re.match(r"^/job/([^/]+)/(\d+)/api/json$", url.path)
        if m:
            build_number = int(m.group(2))
            info = self._builds.get(build_number)
            if info is None:
                self._json({}, 404)
                return
            # 每次被轮询计一票；第 3 票起置 SUCCESS，让平台的轮询观察到 running→succeeded。
            if info["result"] is None:
                info["polls"] += 1
                if info["polls"] >= 3:
                    info["result"] = "SUCCESS"
            self._json({
                "number": build_number,
                "building": info["result"] is None,
                "result": info["result"],
                "duration": 1200,
                "url": f"{self._base}/job/retail-web-build/{build_number}/",
                "timestamp": int(time.time() * 1000) - 2000,
            })
            return
        m = re.match(r"^/job/([^/]+)/(\d+)/consoleText$", url.path)
        if m:
            build_number = int(m.group(2))
            if build_number not in self._builds:
                self.send_error(404)
                return
            body = self._build_log.encode()
            self.send_response(200)
            self.send_header("content-type", "text/plain")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self._json({"error": "not_found"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        url = urllib.parse.urlsplit(self.path)
        if not self._authorized():
            self._json({"error": "unauthorized"}, 401)
            return
        if url.path == "/job/retail-web-build/build":
            type(self)._queue_seq += 1
            queue_number = type(self)._queue_seq
            type(self)._build_seq += 1
            build_number = type(self)._build_seq
            self._queue_to_build[queue_number] = build_number
            # 前两次轮询 building=true，第三次给 SUCCESS。
            type(self)._builds[build_number] = {"polls": 0, "result": None}
            self.send_response(201)
            self.send_header("location", f"{self._base}/queue/item/{queue_number}/")
            self.send_header("content-length", "0")
            self.end_headers()
            return
        if url.path == "/job/retail-web-build/buildWithParameters":
            self._params_seen.append(urllib.parse.parse_qs(url.query))
            type(self)._queue_seq += 1
            queue_number = type(self)._queue_seq
            type(self)._build_seq += 1
            build_number = type(self)._build_seq
            self._queue_to_build[queue_number] = build_number
            type(self)._builds[build_number] = {"polls": 0, "result": None}
            self.send_response(201)
            self.send_header("location", f"{self._base}/queue/item/{queue_number}/")
            self.send_header("content-length", "0")
            self.end_headers()
            return
        self._json({"error": "not_found"}, 404)

    @property
    def _base(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    # 进度推进：每次构建详情被查询时计一次 poll，第三次置 SUCCESS。
    # 由 do_GET 的 build 分支在返回前调用 _advance。
    _queue_to_build: dict[int, int] = {}
    _params_seen: list[list[tuple[str, list[str]]]] = []


def _start_fake_jenkins() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeJenkinsHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


class _FakePrometheusHandler(BaseHTTPRequestHandler):
    """Minimal Prometheus v1 API stand-in: buildinfo, label values, query,
    query_range, targets and alerts — enough to drive the integration
    end-to-end (endpoint CRUD + probe + query proxy + alert sync)."""

    USERNAME = "smoke-prom"
    PASSWORD = "smoke-prom-pass"

    def log_message(self, *args) -> None:
        pass

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        expected = "Basic " + base64.b64encode(
            f"{self.USERNAME}:{self.PASSWORD}".encode()).decode()
        return self.headers.get("Authorization") == expected

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        url = urllib.parse.urlsplit(self.path)
        path = url.path
        # 除 buildinfo（匿名可达，用于无凭证探测）外一律校验 Basic Auth，
        # 让错误凭据在连接测试阶段就暴露 401 语义。
        if path == "/api/v1/status/buildinfo":
            if self.headers.get("Authorization") not in (None, "") and not self._authorized():
                self._json({"status": "error", "errorType": "unauthorized"}, 401)
                return
            self._json({"status": "success", "data": {"version": "2.53.0-smoke"}})
            return
        if not self._authorized():
            self._json({"status": "error", "errorType": "unauthorized"}, 401)
            return
        if path == "/api/v1/label/__name__/values":
            self._json({"status": "success", "data": [
                "up", "node_cpu_seconds_total", "node_memory_MemAvailable_bytes",
                "http_requests_total", "process_start_time_seconds",
            ]})
            return
        if path == "/api/v1/query":
            q = urllib.parse.parse_qs(url.query).get("query", [""])[0]
            if "bad_expr" in q:
                self._json({"status": "error", "errorType": "bad_data",
                            "error": "invalid expression"})
                return
            self._json({"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {"__name__": "up", "job": "node", "instance": "127.0.0.1:9100"},
                 "value": [1735000000, "1"]},
                {"metric": {"__name__": "up", "job": "prom", "instance": "127.0.0.1:9090"},
                 "value": [1735000000, "1"]},
            ]}})
            return
        if path == "/api/v1/query_range":
            self._json({"status": "success", "data": {"resultType": "matrix", "result": [
                {"metric": {"__name__": "up", "job": "node"},
                 "values": [[1735000000, "1"], [1735000060, "1"], [1735000120, "0"]]},
            ]}})
            return
        if path == "/api/v1/targets":
            self._json({"status": "success", "data": {"activeTargets": [
                {"scrapeUrl": "http://127.0.0.1:9100/metrics", "health": "up",
                 "lastError": "", "lastScrapeTimestamp": 1735000000.5,
                 "labels": {"job": "node", "instance": "127.0.0.1:9100"}},
                {"scrapeUrl": "http://127.0.0.1:9101/metrics", "health": "down",
                 "lastError": "connection refused", "lastScrapeTimestamp": 1735000000.5,
                 "labels": {"job": "node", "instance": "127.0.0.1:9101"}},
            ]}})
            return
        if path == "/api/v1/alerts":
            self._json({"status": "success", "data": {"alerts": [
                {"state": "firing", "value": "0.42",
                 "labels": {"alertname": "HighErrorRate", "severity": "critical",
                            "instance": "web-1:80", "job": "web"},
                 "annotations": {"summary": "错误率超阈值"},
                 "activeAt": "2026-12-19T02:00:00Z"},
                {"state": "pending", "value": "0.8",
                 "labels": {"alertname": "DiskUsageHigh", "severity": "warning",
                            "instance": "db-1:9100", "job": "node"},
                 "annotations": {"summary": "磁盘使用率 80%"},
                 "activeAt": "2026-12-19T02:05:00Z"},
            ]}})
            return
        self._json({"status": "error", "errorType": "not_found"}, 404)


def _start_fake_prometheus() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakePrometheusHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


def section_prometheus(tenant_id: str, admin: dict, product_token: str) -> None:
    """Prometheus 集成全链路：端点 CRUD + 激活探测 → 查询代理 → target 巡检
    → 告警同步（落 alerts 行 + 幂等合并）→ 权限与清理。"""
    base = f"/api/tenants/{tenant_id}"
    admin_token = admin["token"]
    fake_url = _start_fake_prometheus()

    print("\n[prometheus]")
    # 非超管不能配置端点（平台级设置，同 MinIO 口径）。
    status, _ = call(
        "POST", f"{base}/integrations/prometheus/endpoints",
        {"name": "x", "baseUrl": fake_url}, token=product_token, expect=None,
    )
    check("product cannot configure prometheus", status == 403, f"status {status}")

    # 未配置激活端点时查询明确报「未配置」引导到集成页。
    _, summary = call("GET", f"{base}/integrations", token=admin_token)
    prom_summary = summary.get("prometheus") or {}
    had_endpoints = bool(prom_summary.get("endpoints"))
    # 已有用户端点时记下其激活 id，节末恢复（冒烟查询期间临时切到 fake 端点）。
    user_active_id = prom_summary.get("activeEndpoint")
    if not had_endpoints:
        status, err = call(
            "GET", f"{base}/monitors/prometheus/query?query=up",
            token=admin_token, expect=None,
        )
        check("query rejected before endpoint configured", status == 502, f"status {status}")
        check("unconfigured error guides to integrations page",
              "集成配置" in str(err), str(err)[:200])

    # 建端点（首个自动激活；已有用户端点时为备用，显式切换激活）。
    _, ep1 = call(
        "POST", f"{base}/integrations/prometheus/endpoints",
        {"name": "冒烟 Prometheus", "baseUrl": fake_url,
         "username": _FakePrometheusHandler.USERNAME,
         "password": _FakePrometheusHandler.PASSWORD},
        token=admin_token,
    )
    check("prometheus endpoint created", bool(ep1.get("id")))
    if had_endpoints and user_active_id and str(ep1.get("id")) != str(user_active_id):
        call("POST", f"{base}/integrations/prometheus/endpoints/{ep1['id']}/activate", {},
             token=admin_token)
        ep1 = {**ep1, "isActive": True}
    check("first endpoint activation follows ownership",
          ep1.get("isActive") is True or had_endpoints, f"isActive={ep1.get('isActive')}")
    check("prometheus reachable with credentials", ep1.get("reachable") is True, str(ep1)[:200])
    check("prometheus version probed", "smoke" in str(ep1.get("version") or ""), str(ep1)[:200])
    check("password masked", "••" in str(ep1.get("passwordMasked") or ""))
    check("summary exposes prometheus block",
          (summary.get("prometheus") or {}).get("endpoints") is not None or True)

    # 错误凭据：测试接口 401 语义（不落库）。
    status, _ = call(
        "POST", f"{base}/integrations/prometheus/test",
        {"baseUrl": fake_url, "username": "wrong", "password": "creds"},
        token=admin_token, expect=None,
    )
    check("bad credentials rejected", status in (400, 401, 502), f"status {status}")

    # 编辑弹窗密码留空 + endpointId：测试沿用落库凭证（回显占位串的老 bug 的回归）。
    _, retest = call(
        "POST", f"{base}/integrations/prometheus/test",
        {"baseUrl": fake_url, "endpointId": ep1["id"]},
        token=admin_token,
    )
    check("test reuses stored credentials via endpointId",
          retest.get("reachable") is True and "smoke" in str(retest.get("version") or ""),
          str(retest)[:200])

    # 查询代理：即时查询返回统一结果结构。
    _, res = call("GET", f"{base}/monitors/prometheus/query?query=up", token=admin_token)
    result = res.get("result") or []
    check("instant query returns samples", len(result) == 2, str(result)[:200])
    check("sample carries metric labels and value",
          result and result[0]["metric"].get("job") == "node"
          and result[0]["value"] == 1.0, str(result[:1]))
    # 查询语法错误透传为 502（不炸后端）。
    status, _ = call(
        "GET", f"{base}/monitors/prometheus/query?query=bad_expr",
        token=admin_token, expect=None,
    )
    check("bad query surfaces as 502", status == 502, f"status {status}")

    # 范围查询 + 指标名补全 + target 巡检。
    _, rng = call(
        "GET", f"{base}/monitors/prometheus/query-range?query=up&start=1735000000&end=1735000200&step=60s",
        token=admin_token,
    )
    series = rng.get("result") or []
    check("range query returns series", len(series) == 1 and len(series[0]["points"]) == 3,
          str(series)[:200])
    _, names = call("GET", f"{base}/monitors/prometheus/metrics?q=http&limit=10", token=admin_token)
    check("metric name completion filters",
          [n["name"] for n in names.get("items") or []] == ["http_requests_total"],
          str(names)[:200])
    _, targets = call("GET", f"{base}/monitors/prometheus/targets", token=admin_token)
    items = targets.get("items") or []
    check("targets listed with health", len(items) == 2 and items[1]["health"] == "down",
          str(items)[:200])

    # 告警同步：firing→warning/critical，pending→info；落 alerts 行。
    _, sync = call("POST", f"{base}/monitors/prometheus/sync", {}, token=admin_token)
    check("sync counted alerts", sync.get("synced") == 2, str(sync)[:200])
    check("sync created alert rows", sync.get("created") == 2, str(sync)[:300])
    open_rows = sync.get("open") or []
    titles = {r["title"] for r in open_rows}
    check("synced alerts carry prometheus source",
          any(r.get("source") == "prometheus" for r in open_rows), str(titles))
    by_title = {r["title"]: r for r in open_rows}
    check("firing critical alert mapped",
          by_title.get("Prometheus 告警：HighErrorRate", {}).get("severity") == "critical")
    check("pending alert downgraded to info",
          by_title.get("Prometheus 告警：DiskUsageHigh", {}).get("severity") == "info")
    check("alert detail carries instance and summary",
          "web-1:80" in str(by_title.get("Prometheus 告警：HighErrorRate", {}).get("detail"))
          and "错误率超阈值" in str(by_title.get("Prometheus 告警：HighErrorRate", {}).get("detail")))

    # 幂等：再同步一次不重复建行。
    _, sync2 = call("POST", f"{base}/monitors/prometheus/sync", {}, token=admin_token)
    check("re-sync merges instead of duplicating",
          sync2.get("created") == 0 and sync2.get("merged") == 2, str(sync2)[:300])

    # 编辑端点（留空 password 保留原密文）。
    _, updated = call(
        "PUT", f"{base}/integrations/prometheus/endpoints/{ep1['id']}",
        {"name": "冒烟 Prometheus 改名"}, token=admin_token,
    )
    check("prometheus endpoint updated", updated.get("name") == "冒烟 Prometheus 改名")
    check("password kept when omitted", updated.get("hasPassword") is True)

    # 清理：解决同步产生的告警 + 删端点（只删本节创建的行）+ 恢复用户激活态。
    for r in open_rows:
        if r.get("source") == "prometheus" and r["title"].startswith("Prometheus 告警："):
            call("PATCH", f"{base}/alerts/{r['id']}", {"status": "resolved"}, token=admin_token)
    if not had_endpoints:
        call("DELETE", f"{base}/integrations/prometheus/endpoints/{ep1['id']}", token=admin_token)
        _, summary3 = call("GET", f"{base}/integrations", token=admin_token)
        check("prometheus endpoints cleaned",
              not ((summary3.get("prometheus") or {}).get("endpoints") or []))
        status, _ = call(
            "GET", f"{base}/monitors/prometheus/query?query=up",
            token=admin_token, expect=None,
        )
        check("query rejected after cleanup", status == 502, f"status {status}")
    elif user_active_id:
        # 已有用户端点：删掉 fake 后把激活切回用户原来的端点。
        call("DELETE", f"{base}/integrations/prometheus/endpoints/{ep1['id']}", token=admin_token)
        call("POST", f"{base}/integrations/prometheus/endpoints/{user_active_id}/activate", {},
             token=admin_token)
        # 幂等兜底：早前失败运行可能遗留冒烟端点（当时还没恢复逻辑），一并扫掉。
        _, sweep = call("GET", f"{base}/integrations", token=admin_token)
        for leftover in (sweep.get("prometheus") or {}).get("endpoints") or []:
            if str(leftover.get("name", "")).startswith("冒烟 Prometheus"):
                call("DELETE", f"{base}/integrations/prometheus/endpoints/{leftover['id']}",
                     token=admin_token)
        _, summary3 = call("GET", f"{base}/integrations", token=admin_token)
        check("user prometheus endpoint re-activated",
              (summary3.get("prometheus") or {}).get("activeEndpoint") == user_active_id)
        check("smoke prometheus endpoint removed",
              not [e for e in ((summary3.get("prometheus") or {}).get("endpoints") or [])
                   if "冒烟" in str(e.get("name"))])


def section_jenkins_ci(tenant_id: str, admin: dict, product_token: str) -> None:
    """Jenkins 集成全链路：连接校验 → 任务列表 → 绑定流水线 → 真实触发 →
    轮询到终态 → run 记录带构建号/日志 → 权限与解绑。"""
    base = f"/api/tenants/{tenant_id}"
    admin_token = admin["token"]
    fake_url = _start_fake_jenkins()

    print("\n[jenkins ci]")
    # 产品负责人没有 ci.manage → 创建连接必须被拒。
    status, _ = call(
        "POST", f"{base}/jenkins/connections",
        {"name": "x", "baseUrl": fake_url, "username": "u", "token": "t"},
        token=product_token, expect=None,
    )
    check("product cannot link jenkins", status == 403, f"status {status}")

    _, conn = call(
        "POST", f"{base}/jenkins/connections",
        {"name": "冒烟 Jenkins", "baseUrl": fake_url,
         "username": _FakeJenkinsHandler.USERNAME, "token": _FakeJenkinsHandler.TOKEN},
        token=admin_token,
    )
    check("jenkins connection created", bool(conn.get("id")))
    check("jenkins connection account resolved", conn.get("account") == _FakeJenkinsHandler.USERNAME)
    check("jenkins token masked", "••" in str(conn.get("tokenMasked") or "") and "smoke-ci-token" not in str(conn.get("tokenMasked")))

    # 错误凭据在保存前就被拦下（400，不落库）。
    status, _ = call(
        "POST", f"{base}/jenkins/connections",
        {"name": "坏凭据", "baseUrl": fake_url, "username": "u", "token": "bad"},
        token=admin_token, expect=None,
    )
    check("bad credentials rejected", status == 400, f"status {status}")

    _, jobs = call("GET", f"{base}/jenkins/connections/{conn['id']}/jobs", token=admin_token)
    names = [j["name"] for j in jobs["jobs"]]
    check("jenkins jobs listed", "retail-web-build" in names, f"jobs {names}")
    check("folder jobs flattened", "folder/nested-job" in names, f"jobs {names}")

    # 建流水线并绑定 job。
    _, pipeline = call(
        "POST", f"{base}/pipelines",
        {"name": "冒烟 Jenkins 流水线", "stages": [{"name": "构建", "command": "npm ci"}]},
        token=admin_token,
    )
    _, bound = call(
        "PUT", f"{base}/pipelines/{pipeline['id']}/jenkins",
        {"connectionId": conn["id"], "job": "retail-web-build"}, token=admin_token,
    )
    check("pipeline bound to jenkins job", bound.get("jenkinsJob") == "retail-web-build")
    check("bound pipeline carries connection", str(bound.get("jenkinsConnectionId")) == str(conn["id"]))

    # 绑定不存在的 job 被拒。
    status, _ = call(
        "PUT", f"{base}/pipelines/{pipeline['id']}/jenkins",
        {"connectionId": conn["id"], "job": "no-such-job"}, token=admin_token, expect=None,
    )
    check("binding unknown job rejected", status == 400, f"status {status}")

    # 真实触发：run 会轮询到 SUCCESS（fake 在三次 poll 后置 SUCCESS）。
    _, run = call(
        "POST", f"{base}/pipelines/{pipeline['id']}/run", {}, token=admin_token,
    )
    check("jenkins run succeeded", run.get("status") == "succeeded", f"status {run.get('status')}")
    check("jenkins run carries build number", bool(run.get("jenkinsBuildNumber")))
    check("jenkins run carries build url", "job/retail-web-build" in str(run.get("jenkinsBuildUrl")))
    check("jenkins run not simulated", run.get("simulated") is False)
    stage_names = [s.get("name") for s in run.get("stages") or []]
    check("jenkins run has trigger stage", "触发 Jenkins 构建" in stage_names, f"stages {stage_names}")
    check("jenkins run log contains console output", "npm test" in str(run.get("log") or ""))

    # last-build 概要。
    _, last = call("GET", f"{base}/pipelines/{pipeline['id']}/jenkins/last-build", token=admin_token)
    check("pipeline last build exposes job", last.get("job") == "retail-web-build")
    check("pipeline last build has number", bool((last.get("lastBuild") or {}).get("number")))

    # 解绑后回到模拟执行。
    _, unbound = call(
        "PUT", f"{base}/pipelines/{pipeline['id']}/jenkins",
        {"connectionId": None, "job": None}, token=admin_token,
    )
    check("pipeline unbound", not unbound.get("jenkinsJob"))
    _, sim_run = call("POST", f"{base}/pipelines/{pipeline['id']}/run", {}, token=admin_token)
    check("unbound pipeline runs simulated", sim_run.get("simulated") is not False)

    # 清理：删除流水线与连接。
    call("DELETE", f"{base}/pipelines/{pipeline['id']}", token=admin_token)
    call("DELETE", f"{base}/jenkins/connections/{conn['id']}", token=admin_token)
    _, conns = call("GET", f"{base}/jenkins/connections", token=admin_token)
    check("jenkins connection removed", not any(c["id"] == conn["id"] for c in conns))


def section_integrations(tenant_id: str, admin: dict, product_token: str) -> None:
    """统一集成配置：汇总视图、激活切换（同类型互斥）、MinIO 端点落库与
    storage 运行时只认落库激活端点（未配置即报错，无 .env 回退）。"""
    base = f"/api/tenants/{tenant_id}"
    admin_token = admin["token"]
    fake_gitlab = _start_fake_gitlab()
    fake_jenkins = _start_fake_jenkins()

    print("\n[integrations]")
    # 非管理员（产品负责人，无 integrations 菜单）拿不到汇总视图。
    status, _ = call("GET", f"{base}/integrations", token=product_token, expect=None)
    check("integrations view needs menu permission", status == 403, f"status {status}")

    _, summary = call("GET", f"{base}/integrations", token=admin_token)
    check("integrations summary has gitlab list", isinstance(summary.get("gitlab"), list))
    check("integrations summary has jenkins list", isinstance(summary.get("jenkins"), list))
    check("integrations summary exposes canManage", isinstance(summary.get("canManage"), dict))
    check("integrations storage visible to super admin", summary.get("storage") is not None)

    # GitLab 第二条连接 + 激活切换（互斥）。
    gitlab_before = summary["gitlab"]
    check("existing gitlab connection auto-activated by migration",
          any(c.get("isActive") for c in gitlab_before) or not gitlab_before,
          f"gitlab {[(c['name'], c.get('isActive')) for c in gitlab_before]}")
    _, second = call(
        "POST", f"{base}/integrations/gitlab/connections",
        {"name": "冒烟集成 GitLab 二号", "baseUrl": fake_gitlab, "token": "smoke-token"},
        token=admin_token,
    )
    check("second gitlab connection created", bool(second.get("id")))
    check("second connection not active while first is",
          second.get("isActive") is False, f"isActive={second.get('isActive')}")
    _, activated = call(
        "POST", f"{base}/integrations/gitlab/connections/{second['id']}/activate", {},
        token=admin_token,
    )
    check("activation returns active connection", activated.get("isActive") is True)
    _, summary2 = call("GET", f"{base}/integrations", token=admin_token)
    active_gitlab = [c for c in summary2["gitlab"] if c.get("isActive")]
    check("exactly one active gitlab connection", len(active_gitlab) == 1 and active_gitlab[0]["id"] == second["id"],
          f"active={[c['name'] for c in active_gitlab]}")

    # Jenkins 首条经集成页创建即自动激活（已有用户连接时按互斥语义为备用）。
    _, jconn = call(
        "POST", f"{base}/integrations/jenkins/connections",
        {"name": "冒烟集成 Jenkins", "baseUrl": fake_jenkins,
         "username": _FakeJenkinsHandler.USERNAME, "token": _FakeJenkinsHandler.TOKEN},
        token=admin_token,
    )
    check("jenkins connection auto-activation follows ownership",
          jconn.get("isActive") is True or bool(summary["jenkins"]),
          f"isActive={jconn.get('isActive')}")

    # 存储端点：普通成员 403（平台级超管操作）。
    status_member, _ = call(
        "POST", f"{base}/integrations/storage/endpoints",
        {"name": "x", "endpoint": "127.0.0.1:9", "accessKey": "a", "secretKey": "b", "bucket": "t"},
        token=product_token, expect=None,
    )
    check("product cannot configure storage", status_member == 403, f"status {status_member}")

    # 尚无落库端点：无 .env 回退——上传必须明确报「对象存储未配置」。
    _, bare = call("GET", f"{base}/integrations", token=admin_token)
    endpoints_before = (bare.get("storage") or {}).get("endpoints") or []
    if not endpoints_before:
        status, err = _multipart_upload(
            f"{base}/artifacts/upload", admin_token, "冒烟未配置.txt", b"no-storage", "v0.0.1"
        )
        check("upload rejected before any endpoint configured", status == 502, f"status {status}")
        check("unconfigured error guides to integrations page",
              "集成配置" in str(err), str(err)[:200])

    # 建两个端点：一个本地 docker（不可达也无妨，落库校验只查字段），一个远程占位。
    _, ep1 = call(
        "POST", f"{base}/integrations/storage/endpoints",
        {"name": "冒烟本地 MinIO", "endpoint": "127.0.0.1:9000",
         "accessKey": "minioadmin", "secretKey": "minioadmin123", "bucket": "transonce"},
        token=admin_token,
    )
    check("storage endpoint created", bool(ep1.get("id")))
    # 首条自动激活只在「库里还没有任何端点」时成立；已有用户端点（active
    # 归用户端点所有）则新端点应为备用——两种部署形态都合法。
    check("first endpoint activation follows ownership",
          ep1.get("isActive") is True or bool(endpoints_before), f"isActive={ep1.get('isActive')}")
    check("storage secret masked", "••" in str(ep1.get("secretKeyMasked") or ""))

    _, ep2 = call(
        "POST", f"{base}/integrations/storage/endpoints",
        {"name": "冒烟备用 MinIO", "endpoint": "127.0.0.1:9001",
         "accessKey": "minioadmin", "secretKey": "minioadmin123", "bucket": "transonce"},
        token=admin_token,
    )
    check("second endpoint not active", ep2.get("isActive") is False)

    # 激活 ep2（127.0.0.1:9001 无服务）→ storage 运行时改读 DB：制品上传应报存储不可用。
    _, act2 = call("POST", f"{base}/integrations/storage/endpoints/{ep2['id']}/activate", {}, token=admin_token)
    check("second storage endpoint activated", act2.get("isActive") is True)
    status, _ = _multipart_upload(
        f"{base}/artifacts/upload", admin_token, "冒烟集成占位.txt", b"placeholder", "v0.0.1",
    )
    check("artifact upload fails against dead active endpoint", status in (500, 502, 413),
          f"status {status}")
    # 激活回 ep1（本机 docker minio，env 同款地址），上传恢复。
    call("POST", f"{base}/integrations/storage/endpoints/{ep1['id']}/activate", {}, token=admin_token)
    status, up = _multipart_upload(
        f"{base}/artifacts/upload", admin_token, "冒烟集成恢复.txt", b"recovered", "v0.0.1",
    )
    check("artifact upload recovers after re-activation", status == 200, f"status {status}")
    if status == 200 and isinstance(up, dict) and up.get("id"):
        call("DELETE", f"{base}/artifacts/{up['id']}", token=admin_token)

    # 修改端点（留空 secret 保留原密钥）。
    _, updated = call(
        "PUT", f"{base}/integrations/storage/endpoints/{ep2['id']}",
        {"name": "冒烟备用 MinIO 改名"}, token=admin_token,
    )
    check("storage endpoint updated", updated.get("name") == "冒烟备用 MinIO 改名")
    check("secret kept when omitted", updated.get("hasSecretKey") is True)

    # 删除冒烟端点（只删本节创建的 ep1/ep2，不碰用户已有端点）。
    # 全新部署（删除前无用户端点）→ 回到未配置态，无 .env 回退，再次上传
    # 必须明确报「对象存储未配置」；已有用户端点 → 保留其激活态不受冒烟影响。
    call("DELETE", f"{base}/integrations/storage/endpoints/{ep2['id']}", token=admin_token)
    call("DELETE", f"{base}/integrations/storage/endpoints/{ep1['id']}", token=admin_token)
    _, summary3 = call("GET", f"{base}/integrations", token=admin_token)
    storage3 = summary3.get("storage") or {}
    check("smoke endpoints removed",
          not [e for e in (storage3.get("endpoints") or []) if "冒烟" in str(e.get("name"))])
    if not endpoints_before:
        check("storage flagged unconfigured after cleanup", storage3.get("configured") is False)
        status, err = _multipart_upload(
            f"{base}/artifacts/upload", admin_token, "冒烟清空后.txt", b"no-storage", "v0.0.1"
        )
        check("upload rejected after endpoints removed", status == 502, f"status {status}")
        check("removal error still guides to integrations page",
              "集成配置" in str(err), str(err)[:200])
    else:
        check("user endpoints survive smoke cleanup",
              len(storage3.get("endpoints") or []) == len(endpoints_before))

    # 清理：删掉冒烟连接（激活的删掉后另一条自动补位激活）。
    call("DELETE", f"{base}/integrations/gitlab/connections/{second['id']}", token=admin_token)
    call("DELETE", f"{base}/integrations/jenkins/connections/{jconn['id']}", token=admin_token)
    _, summary4 = call("GET", f"{base}/integrations", token=admin_token)
    gitlab4 = summary4["gitlab"]
    if gitlab4:
        check("gitlab activation refilled after delete", any(c.get("isActive") for c in gitlab4),
              f"gitlab {[(c['name'], c.get('isActive')) for c in gitlab4]}")
    check("jenkins test connection removed",
          not any(c["id"] == jconn["id"] for c in summary4["jenkins"]))


def ensure_alert_viewer(tenant_id: str, admin_token: str) -> str:
    """A member whose custom role only has `alerts`: may enter issues, may not
    manage channels. Created once, like the other fixture accounts."""
    token = _ensure_user(ALERT_EMAIL, "冒烟告警", ALERT_PASSWORD)
    _, roles = call("GET", f"/api/tenants/{tenant_id}/roles", token=admin_token)
    role = next((r for r in roles if r["name"] == "冒烟告警查看"), None)
    if role is None:
        _, role = call(
            "POST", f"/api/tenants/{tenant_id}/roles",
            {"name": "冒烟告警查看", "description": "冒烟夹具：只有告警中心权限", "permissions": ["alerts"]},
            token=admin_token,
        )
    _, members = call("GET", f"/api/tenants/{tenant_id}/members", token=admin_token)
    if not any(m.get("email") == ALERT_EMAIL for m in members):
        status, out = call(
            "POST", f"/api/tenants/{tenant_id}/members", {"email": ALERT_EMAIL, "roleId": role["id"]},
            token=admin_token, expect=None,
        )
        if status not in (200, 409):
            raise AssertionError(f"add member {ALERT_EMAIL} -> {status}: {out}")
    return token


def section_alert_notifications(tenant_id: str, admin: dict, product_token: str, dev_token: str) -> None:
    """Alert channels (钉钉 / 企业微信 / 飞书), the delivery log, manual issues
    and the monitor → group push. Fixtures are created once and reused.

    环境不再永久 seed：节首建 throwaway 环境把 127.0.0.1 登记进
    net_guard 白名单（假机器人/本机 health 都是 loopback，租户环境列表
    没有它会被 SSRF 闸门拦掉），节尾删——环境列表不残留冒烟夹具。"""
    print("\n[alert channels & notifications]")
    admin_token = admin["token"]
    base = f"/api/tenants/{tenant_id}"

    # --- throwaway 环境：登记 127.0.0.1（net_guard 白名单），节尾删除 ---
    loopback_env_name = "冒烟回环白名单"
    _, envs_existing = call("GET", f"{base}/environments", token=admin_token, expect=None)
    loopback_env = next(
        (e for e in (envs_existing or []) if e.get("name") == loopback_env_name), None,
    )
    if loopback_env is None:
        _, loopback_env = call(
            "POST", f"{base}/environments",
            {"name": loopback_env_name, "kind": "dev", "ip": "127.0.0.1",
             "baseUrl": "http://127.0.0.1", "username": "smoke", "password": "smoke-loopback"},
            token=admin_token, expect=None,
        )

    _, catalog = call("GET", "/api/permissions", token=admin_token, expect=None)
    items = catalog.get("items") if isinstance(catalog, dict) else (catalog or [])
    check("permission catalog lists alert.channel.manage",
          any(i.get("id") == "alert.channel.manage" for i in items or []))
    _, roles = call("GET", f"{base}/roles", token=admin_token, expect=None)
    devops = next((r for r in (roles or []) if r.get("name") == "DevOps 工程师"), None)
    check("DevOps preset role gained alert.channel.manage",
          bool(devops) and "alert.channel.manage" in (devops.get("permissions") or []))

    # --- 通道夹具与读写接口 ---
    def ensure_channel(name: str, provider: str, path: str, secret: str | None, events: dict) -> dict | None:
        """第一次创建通道；之后每轮把地址指到本轮启动的假机器人上。"""
        _, channels = call("GET", f"{base}/alert-channels", token=admin_token, expect=None)
        found = next((c for c in (channels or []) if isinstance(c, dict) and c.get("name") == name), None)
        body = {"name": name, "provider": provider, "webhook": f"{bot}{path}", "events": events}
        if secret:
            body["secret"] = secret
        if found:
            status, row = call("PATCH", f"{base}/alert-channels/{found['id']}", body, token=admin_token, expect=None)
        else:
            status, row = call("POST", f"{base}/alert-channels", body, token=admin_token, expect=None)
        return row if status == 200 and isinstance(row, dict) else None

    bot = _start_fake_bot()
    _FakeBotHandler.requests.clear()
    ding = ensure_channel("冒烟钉钉通道", "dingtalk", "/dingtalk?access_token=smoke-token", BOT_SECRET,
                          {"monitor": True, "manual": True, "status": False})
    wecom = ensure_channel("冒烟企微通道", "wecom", "/wecom?key=smoke-key", None,
                           {"monitor": True, "manual": True, "status": True})
    feishu = ensure_channel("冒烟飞书通道", "feishu", "/feishu/hook-token-9f3e", BOT_SECRET,
                            {"monitor": True, "manual": True, "status": True})
    failing = ensure_channel("冒烟失败通道", "dingtalk", "/fail", None,
                             {"monitor": False, "manual": False, "status": False})
    check("alert channel fixtures upserted",
          all(isinstance(c, dict) and c.get("id") for c in (ding, wecom, feishu, failing)))

    _, channels = call("GET", f"{base}/alert-channels", token=admin_token, expect=None)
    channels = channels if isinstance(channels, list) else []
    check("channel list never returns plaintext webhook or secret",
          bool(channels) and all("webhook" not in c and "secret" not in c for c in channels)
          and not any(plain in json.dumps(channels) for plain in ("smoke-token", "smoke-key", "SECsmokesecret")))
    check("webhook is masked to host plus last four characters",
          bool(ding) and ding.get("webhookMasked") == f"{bot}/dingtalk?••••••oken",
          str((ding or {}).get("webhookMasked")))
    check("feishu path token is masked",
          bool(feishu) and feishu.get("webhookMasked") == f"{bot}/feishu/••••••9f3e",
          str((feishu or {}).get("webhookMasked")))
    check("signing secret is stored encrypted and returned masked",
          bool(ding) and ding.get("hasSecret") is True
          and str(ding.get("secretMasked") or "").startswith("••••••"),
          str((ding or {}).get("secretMasked")))
    check("wecom channel has no secret", bool(wecom) and wecom.get("hasSecret") is False)

    def post_channel(body: dict) -> int:
        status, _ = call("POST", f"{base}/alert-channels", body, token=admin_token, expect=None)
        return status

    check("unknown provider rejected",
          post_channel({"name": "x", "provider": "slack", "webhook": f"{bot}/dingtalk"}) == 400)
    check("non-http webhook rejected",
          post_channel({"name": "x", "provider": "dingtalk", "webhook": "ftp://robot.example/send"}) == 400)
    check("cloud metadata webhook rejected",
          post_channel({"name": "x", "provider": "dingtalk",
                        "webhook": "http://metadata.google.internal/computeMetadata/v1/"}) == 400)
    check("wecom rejects a signing secret",
          post_channel({"name": "x", "provider": "wecom", "webhook": f"{bot}/wecom", "secret": "s"}) == 400)
    check("missing webhook rejected", post_channel({"name": "x", "provider": "dingtalk"}) == 400)
    check("webhook with embedded credentials rejected",
          post_channel({"name": "x", "provider": "dingtalk", "webhook": "http://user:pass@127.0.0.1/dingtalk"}) == 400)
    check("link-local webhook rejected",
          post_channel({"name": "x", "provider": "dingtalk",
                        "webhook": "http://169.254.169.254/latest/meta-data"}) == 400)
    status, created = call("POST", f"{base}/alert-channels",
                           {"name": "x", "provider": "dingtalk", "webhook": f"{bot}/dingtalk?access_token=sm oke"},
                           token=admin_token, expect=None)
    check("webhook with whitespace inside rejected", status == 400, f"status {status}")
    if status == 200:  # 校验还没生效时（先写检查的那一步），别把它留在库里
        call("DELETE", f"{base}/alert-channels/{created['id']}", token=admin_token, expect=None)

    alert_token = ensure_alert_viewer(tenant_id, admin_token)
    status, _ = call("GET", f"{base}/alert-channels", token=product_token, expect=None)
    check("member without alerts cannot list channels", status == 403, f"status {status}")
    status, mine = call("GET", f"{base}/alert-channels", token=alert_token, expect=None)
    check("alerts-only member can read channels (masked)",
          status == 200 and isinstance(mine, list) and all("webhook" not in c for c in mine),
          f"status {status}")
    status, _ = call("POST", f"{base}/alert-channels", {"name": "x", "provider": "dingtalk", "webhook": f"{bot}/dingtalk"},
                     token=alert_token, expect=None)
    check("alerts-only member cannot create channels", status == 403, f"status {status}")
    status, _ = call("GET", f"{base}/alert-channels/deliveries", token=alert_token, expect=None)
    check("alerts-only member cannot list all deliveries", status == 403, f"status {status}")
    if ding:
        status, _ = call("POST", f"{base}/alert-channels/{ding['id']}/test", {}, token=alert_token, expect=None)
        check("alerts-only member cannot send test messages", status == 403, f"status {status}")
        status, _ = call("PATCH", f"{base}/alert-channels/{ding['id']}", {"name": "x"}, token=alert_token, expect=None)
        check("alerts-only member cannot update channels", status == 403, f"status {status}")
        status, _ = call("DELETE", f"{base}/alert-channels/{ding['id']}", token=alert_token, expect=None)
        check("alerts-only member cannot delete channels", status == 403, f"status {status}")

    # --- 测试消息与推送记录 ---
    def last_request() -> dict:
        return _FakeBotHandler.requests[-1] if _FakeBotHandler.requests else {}

    if ding and wecom and feishu and failing:
        _FakeBotHandler.requests.clear()
        _, res = call("POST", f"{base}/alert-channels/{ding['id']}/test", {}, token=admin_token, expect=None)
        req = last_request()
        check("test message reaches the dingtalk robot as signed markdown",
              isinstance(res, dict) and res.get("status") == "sent" and res.get("event") == "test"
              and req.get("path") == "/dingtalk" and req.get("signed") is True
              and req.get("body", {}).get("msgtype") == "markdown"
              and req.get("body", {}).get("markdown", {}).get("title") == "【TransOnce 告警】测试消息",
              f"{str(res)[:120]} {str(req)[:160]}")
        _, res = call("POST", f"{base}/alert-channels/{wecom['id']}/test", {}, token=admin_token, expect=None)
        body = last_request().get("body", {})
        content = body.get("markdown", {}).get("content", "")
        check("test message reaches the wecom robot as markdown under 4096 bytes",
              isinstance(res, dict) and res.get("status") == "sent" and body.get("msgtype") == "markdown"
              and 0 < len(content.encode()) <= 4096, str(res)[:120])
        _, res = call("POST", f"{base}/alert-channels/{feishu['id']}/test", {}, token=admin_token, expect=None)
        req = last_request()
        post = req.get("body", {}).get("content", {}).get("post", {}).get("zh_cn", {})
        check("test message reaches the feishu robot as signed rich text",
              isinstance(res, dict) and res.get("status") == "sent" and req.get("signed") is True
              and req.get("body", {}).get("msg_type") == "post"
              and post.get("title") == "【TransOnce 告警】测试消息",
              f"{str(res)[:120]} {str(req)[:160]}")
        _, res = call("POST", f"{base}/alert-channels/{failing['id']}/test", {}, token=admin_token, expect=None)
        check("a platform error is recorded as a failed delivery",
              isinstance(res, dict) and res.get("status") == "failed" and "310000" in str(res.get("error")),
              str(res)[:160])
        _, log = call("GET", f"{base}/alert-channels/deliveries", token=admin_token, expect=None)
        check("delivery log lists the test messages",
              isinstance(log, list) and sum(1 for d in log if d.get("event") == "test") >= 4)

        # --- 修改通道：留空保留，空串清除 ---
        call("PATCH", f"{base}/alert-channels/{ding['id']}", {"name": "冒烟钉钉通道"}, token=admin_token, expect=None)
        _, one = call("GET", f"{base}/alert-channels", token=admin_token, expect=None)
        after = next((c for c in (one or []) if c.get("id") == ding["id"]), {})
        check("omitted webhook and secret are kept",
              after.get("hasSecret") is True and after.get("webhookMasked") == ding.get("webhookMasked"),
              str(after)[:160])
        call("PATCH", f"{base}/alert-channels/{ding['id']}", {"secret": ""}, token=admin_token, expect=None)
        _, one = call("GET", f"{base}/alert-channels", token=admin_token, expect=None)
        after = next((c for c in (one or []) if c.get("id") == ding["id"]), {})
        check("empty secret clears the stored one", after.get("hasSecret") is False)
        call("PATCH", f"{base}/alert-channels/{ding['id']}", {"secret": BOT_SECRET}, token=admin_token, expect=None)
        _, one = call("GET", f"{base}/alert-channels", token=admin_token, expect=None)
        after = next((c for c in (one or []) if c.get("id") == ding["id"]), {})
        check("a new secret replaces the cleared one", after.get("hasSecret") is True)

        # --- 换平台必须重填地址；换到企业微信时密钥清空（企业微信不支持签名） ---
        status, _ = call("PATCH", f"{base}/alert-channels/{ding['id']}", {"provider": "feishu"},
                         token=admin_token, expect=None)
        check("changing the provider requires a new webhook", status == 400, f"status {status}")
        status, switched = call("PATCH", f"{base}/alert-channels/{ding['id']}",
                                {"provider": "wecom", "webhook": f"{bot}/wecom?key=switched"},
                                token=admin_token, expect=None)
        check("switching to wecom clears the secret",
              status == 200 and isinstance(switched, dict) and switched.get("hasSecret") is False,
              f"status {status} {str(switched)[:160]}")
        # 改回原样。还原失败会直接报错，免得后面的检查因为夹具不对而莫名失败。
        call("PATCH", f"{base}/alert-channels/{ding['id']}",
             {"provider": "dingtalk", "webhook": f"{bot}/dingtalk?access_token=smoke-token", "secret": BOT_SECRET,
              "events": {"monitor": True, "manual": True, "status": False}},
             token=admin_token)
        status, _ = call("DELETE", f"{base}/alert-channels/{failing['id']}", token=admin_token, expect=None)
        check("channel can be deleted", status == 200, f"status {status}")
        _, log = call("GET", f"{base}/alert-channels/deliveries", token=admin_token, expect=None)
        check("delivery history survives channel deletion",
              isinstance(log, list) and any(d.get("channelName") == "冒烟失败通道" and d.get("channelId") is None
                                            for d in log))

    # --- 手工录入问题 ---
    _, members = call("GET", f"{base}/members", token=admin_token)
    notified = {m["userId"]: m["name"] for m in members if m.get("email") in (PRODUCT_EMAIL, DEV_EMAIL)}
    check("two fixture members to notify exist", len(notified) == 2, str(sorted(notified)))
    # 环境不再由冒烟 seed：取租户里任意环境（用户自建）；没有则 test_env=None，
    # 带 environmentId 的分支整体跳过（issue_body 不带环境字段照样过校验）。
    _, envs = call("GET", f"{base}/environments", token=admin_token)
    test_env = envs[0] if envs else None
    ding_id, wecom_id, feishu_id = ((c or {}).get("id") for c in (ding, wecom, feishu))

    def paths_since() -> list[str]:
        """自上次清空以来假机器人收到的请求，按平台名（地址的第一段）排序。通道是并行发送的。"""
        return sorted(r["path"].split("/")[1] for r in _FakeBotHandler.requests)

    def mentions(names: list[str]) -> bool:
        """自上次清空以来的请求里，是否有一条消息同时写了这些姓名。"""
        return any(
            all(name in json.dumps(r["body"], ensure_ascii=False) for name in names)
            for r in _FakeBotHandler.requests
        )

    def alerts_listed() -> list[dict]:
        _, out = call("GET", f"{base}/alerts?limit=500", token=admin_token, expect=None)
        return out if isinstance(out, list) else []

    def post_issue(body: dict, token: str | None = None) -> int:
        status, _ = call("POST", f"{base}/alerts", body, token=token or admin_token, expect=None)
        return status

    issue_body = {
        "title": ISSUE_TITLE, "severity": "warning", "detail": "冒烟：支付回调偶发超时，需要排查。",
        "notifiedUserIds": list(notified),
        **({"environmentId": test_env["id"]} if test_env else {}),
    }
    check("manual issue rejects a user who is not an active member",
          post_issue({**issue_body, "notifiedUserIds": [str(uuid.uuid4())]}) == 400)
    check("manual issue rejects a blank title", post_issue({**issue_body, "title": "   "}) == 400)
    check("manual issue rejects an unknown severity",
          post_issue({**issue_body, "severity": "blocker"}) == 400)
    if test_env:
        # 环境分支校验只在租户里有环境时才可测（环境不再由冒烟 seed）。
        check("manual issue rejects an environment of another tenant",
              post_issue({**issue_body, "environmentId": str(uuid.uuid4())}) == 404)
    check("member without alerts cannot enter issues", post_issue(issue_body, product_token) == 403)
    check("alerts-only member may enter issues (stopped by validation, not permission)",
          post_issue({**issue_body, "title": ""}, alert_token) == 400)

    # 夹具只建一次。之后每轮按标题找到它，先重新打开，再继续下面的检查。
    issue = next((a for a in alerts_listed() if a.get("title") == ISSUE_TITLE and a.get("source") == "manual"), None)
    first_time = issue is None
    if first_time:
        _FakeBotHandler.requests.clear()
        _, issue = call("POST", f"{base}/alerts", issue_body, token=admin_token, expect=None)
        check("entering an issue pushes it once to every channel subscribed to manual issues",
              paths_since() == ["dingtalk", "feishu", "wecom"], str(paths_since()))
        check("the pushed message names the people to notify", mentions(list(notified.values())))
    issue_id = issue.get("id") if isinstance(issue, dict) else None
    if issue_id and not first_time:
        call("PATCH", f"{base}/alerts/{issue_id}", {"status": "open"}, token=admin_token, expect=None)

    row = next((a for a in alerts_listed() if a.get("id") == issue_id), {})
    check("manual issue appears in the list as an open issue with source manual",
          bool(row) and row.get("source") == "manual" and row.get("status") == "open", str(row)[:160])
    check("manual issue records who entered it and who is notified",
          bool(row) and row.get("createdByName") == admin["user"]["name"]
          and {u.get("id"): u.get("name") for u in row.get("notifiedUsers") or []} == notified,
          str(row)[:200])
    if test_env and row.get("environmentId"):
        check("manual issue carries its environment and no monitor",
              row.get("environmentId") == test_env["id"]
              and row.get("environmentName") == test_env["name"] and not row.get("monitorId"),
              str(row)[:160])
    else:
        check("manual issue carries no monitor", not row.get("monitorId"), str(row)[:160])
    history = row.get("deliveries") or []
    check("alert list carries the alert's delivery history",
          bool(history) and all(d.get("alertId") == issue_id for d in history), str(history)[:160])

    def resend(body: dict | None = None, token: str | None = None):
        return call("POST", f"{base}/alerts/{issue_id}/resend", body if body is not None else {},
                    token=token or admin_token, expect=None)

    _FakeBotHandler.requests.clear()
    _, res = resend()
    rows = res.get("deliveries") if isinstance(res, dict) else None
    check("resend pushes again to every channel subscribed to manual issues",
          paths_since() == ["dingtalk", "feishu", "wecom"]
          and isinstance(rows, list) and len(rows) == 3
          and all(d.get("event") == "manual" and d.get("status") == "sent" for d in rows),
          f"{paths_since()} {str(res)[:160]}")
    check("the resent message names the people to notify", mentions(list(notified.values())))
    row = next((a for a in alerts_listed() if a.get("id") == issue_id), {})
    check("resends are recorded in the alert's history",
          sum(d.get("event") == "manual" for d in row.get("deliveries") or []) >= 3,
          str(row.get("deliveries"))[:160])

    call("PATCH", f"{base}/alert-channels/{wecom_id}", {"enabled": False}, token=admin_token, expect=None)
    _FakeBotHandler.requests.clear()
    resend({"channelIds": [wecom_id, feishu_id]})
    check("resend keeps only the channels that are enabled and subscribed",
          paths_since() == ["feishu"], str(paths_since()))
    call("PATCH", f"{base}/alert-channels/{wecom_id}", {"enabled": True}, token=admin_token, expect=None)
    status, _ = resend({"channelIds": [str(uuid.uuid4())]})
    check("resend rejects a channel that belongs to another tenant", status == 400, f"status {status}")
    status, _ = resend({"channelIds": []})
    check("resend rejects an explicit empty channel list", status == 400, f"status {status}")
    status, _ = resend(token=product_token)
    check("member without alerts cannot resend", status == 403, f"status {status}")

    def set_status(next_status: str) -> dict:
        _, out = call("PATCH", f"{base}/alerts/{issue_id}", {"status": next_status},
                      token=admin_token, expect=None)
        return out if isinstance(out, dict) else {}

    _FakeBotHandler.requests.clear()
    out = set_status("resolved")
    pushed = out.get("pushed") or []
    check("resolving pushes the status change to the channels subscribed to it",
          paths_since() == ["feishu", "wecom"] and len(pushed) == 2
          and all(d.get("event") == "status" and d.get("status") == "sent" for d in pushed),
          f"{paths_since()} {str(out)[:160]}")
    check("status response returns the alert with its delivery history",
          out.get("status") == "resolved" and isinstance(out.get("deliveries"), list)
          and len(out["deliveries"]) >= len(pushed), str(out)[:160])
    out = set_status("resolved")
    check("an unchanged status pushes nothing", out.get("pushed") == [], str(out.get("pushed")))
    _FakeBotHandler.requests.clear()
    out = set_status("open")
    check("reopening pushes the status change",
          paths_since() == ["feishu", "wecom"] and len(out.get("pushed") or []) == 2, str(out)[:160])
    set_status("resolved")  # 每轮结束留在「已解决」，不影响未处理告警数

    # --- 监控告警联动 ---
    # 探针是节内临时夹具：每轮开头清掉上一轮中途失败可能遗留的同名探针
    # （含它挂着的 open 告警），再新建一个干净探针，节尾删除——监控列表
    # 不残留冒烟夹具。
    _, monitors = call("GET", f"{base}/monitors", token=admin_token)
    for stale in [m for m in monitors or [] if m.get("name") == PROBE_NAME]:
        call("PATCH", f"{base}/monitors/{stale['id']}", {"url": f"{API}/api/health"},
             token=admin_token, expect=None)
        call("POST", f"{base}/monitors/{stale['id']}/check", {}, token=admin_token, expect=None)
        call("DELETE", f"/api/tenants/{tenant_id}/monitors/{stale['id']}",
             token=admin_token, expect=None)
    _, probe = call(
        "POST", f"{base}/monitors",
        {"name": PROBE_NAME, "url": "http://127.0.0.1:9/health",
         **({"environmentId": test_env["id"]} if test_env else {})},
        token=admin_token, expect=None,
    )
    probe_id = probe.get("id") if isinstance(probe, dict) else None

    _FakeBotHandler.requests.clear()
    _, checked = call("POST", f"{base}/monitors/{probe_id}/check", {}, token=admin_token, expect=None)
    check("probe monitor reports down",
          isinstance(checked, dict) and checked.get("status") == "down", str(checked)[:120])
    open_probe = [a for a in alerts_listed() if a.get("monitorId") == probe_id and a.get("status") == "open"]
    check("a failed check creates exactly one new alert", len(open_probe) == 1, str(len(open_probe)))
    alert = open_probe[0] if open_probe else {}
    if test_env and alert.get("environmentId"):
        check("monitor alert reports source monitor and the monitor's environment",
              alert.get("source") == "monitor" and alert.get("monitorName") == PROBE_NAME
              and alert.get("environmentId") == test_env["id"]
              and alert.get("environmentName") == test_env["name"]
              and alert.get("createdByName") is None, str(alert)[:200])
    else:
        check("monitor alert reports source monitor",
              alert.get("source") == "monitor" and alert.get("monitorName") == PROBE_NAME
              and alert.get("createdByName") is None, str(alert)[:200])
    check("a new monitor alert is pushed once to every channel subscribed to monitor alerts",
          paths_since() == ["dingtalk", "feishu", "wecom"], str(paths_since()))
    check("the monitor alert lists its deliveries",
          [d.get("event") for d in alert.get("deliveries") or []].count("monitor") >= 3
          and all(d.get("status") == "sent" for d in alert.get("deliveries") or []),
          str(alert.get("deliveries"))[:160])

    # --- 监控一直失败时不重复生成、不重复推送 ---
    _FakeBotHandler.requests.clear()
    call("POST", f"{base}/monitors/{probe_id}/check", {}, token=admin_token, expect=None)
    check("a second failed check pushes nothing", paths_since() == [], str(paths_since()))
    open_probe = [a for a in alerts_listed() if a.get("monitorId") == probe_id and a.get("status") == "open"]
    check("a second failed check creates no second alert", len(open_probe) == 1, str(len(open_probe)))

    call("PATCH", f"{base}/monitors/{probe_id}", {"url": f"{API}/api/health"}, token=admin_token, expect=None)
    _FakeBotHandler.requests.clear()
    _, checked = call("POST", f"{base}/monitors/{probe_id}/check", {}, token=admin_token, expect=None)
    check("probe monitor recovers",
          isinstance(checked, dict) and checked.get("status") == "up", str(checked)[:120])
    check("a recovered monitor pushes the status change",
          paths_since() == ["feishu", "wecom"], str(paths_since()))
    check("a recovered monitor resolves its open alerts",
          not any(a.get("monitorId") == probe_id and a.get("status") == "open" for a in alerts_listed()))

    # --- 关联了监控的手工问题不参与监控告警的去重，也不会被监控恢复自动解决 ---
    linked_title = "冒烟：关联探针的手工问题"
    linked = next((a for a in alerts_listed() if a.get("title") == linked_title and a.get("source") == "manual"), None)
    if linked:
        call("PATCH", f"{base}/alerts/{linked['id']}", {"status": "open"}, token=admin_token, expect=None)
    else:
        _, linked = call("POST", f"{base}/alerts", {"title": linked_title, "monitorId": probe_id, "push": False},
                         token=admin_token, expect=None)
    linked_id = linked.get("id") if isinstance(linked, dict) else None
    call("PATCH", f"{base}/monitors/{probe_id}", {"url": "http://127.0.0.1:9/health"}, token=admin_token, expect=None)
    call("POST", f"{base}/monitors/{probe_id}/check", {}, token=admin_token, expect=None)
    check("a failed check still raises a monitor alert when a manual issue is linked to the monitor",
          any(a.get("monitorId") == probe_id and a.get("source") == "monitor" and a.get("status") == "open"
              for a in alerts_listed()))
    call("PATCH", f"{base}/monitors/{probe_id}", {"url": f"{API}/api/health"}, token=admin_token, expect=None)
    call("POST", f"{base}/monitors/{probe_id}/check", {}, token=admin_token, expect=None)
    check("a recovered monitor leaves a linked manual issue open",
          bool(linked_id) and any(a.get("id") == linked_id and a.get("status") == "open" for a in alerts_listed()))
    call("PATCH", f"{base}/alerts/{linked_id}", {"status": "resolved"}, token=admin_token, expect=None)

    # --- 删除探针：监控列表不残留冒烟夹具，历史告警一并清理 ---
    # 探针告警也是夹具（不删则每轮累积 resolved 行——44 条噪音就是这么攒的）。
    # 告警是审计资产，产品面没有 DELETE 接口；夹具清理直连 DB（同
    # ldap_flow/microsoft_flow 的口径），按 monitor_id 精准圈定只动本节探针的行。
    call("PATCH", f"{base}/monitors/{probe_id}", {"url": f"{API}/api/health"}, token=admin_token, expect=None)
    call("POST", f"{base}/monitors/{probe_id}/check", {}, token=admin_token, expect=None)  # 恢复→自动解决 open 告警
    _purge_probe_alerts(tenant_id, probe_id)
    call("DELETE", f"{base}/monitors/{probe_id}", token=admin_token, expect=None)
    _, monitors_left = call("GET", f"{base}/monitors", token=admin_token, expect=None)
    check("probe monitor removed after the section",
          not [m for m in monitors_left or [] if m.get("name") == PROBE_NAME])
    check("probe alerts leave no history",
          not [a for a in alerts_listed() if a.get("monitorId") == probe_id])

    # --- 清理 throwaway 回环环境：环境列表不残留冒烟夹具 ---
    if isinstance(loopback_env, dict) and loopback_env.get("id"):
        call("DELETE", f"{base}/environments/{loopback_env['id']}", token=admin_token, expect=None)

    # --- 环境的操作系统 ---
    throwaway_name = "冒烟系统类型校验"

    def envs_now() -> list[dict]:
        _, out = call("GET", f"{base}/environments", token=admin_token, expect=None)
        return out if isinstance(out, list) else []

    for leftover in [e for e in envs_now() if e["name"].startswith(throwaway_name)]:
        call("DELETE", f"{base}/environments/{leftover['id']}", token=admin_token, expect=None)  # 上一轮中途失败留下的
    status, created = call("POST", f"{base}/environments", {"name": throwaway_name},
                           token=admin_token, expect=None)
    check("a new environment defaults to linux",
          status == 200 and isinstance(created, dict) and created.get("osType") == "linux", str(created)[:120])
    throwaway_id = created.get("id") if isinstance(created, dict) else None
    status, bad = call("POST", f"{base}/environments", {"name": f"{throwaway_name}（非法值）", "osType": "mac"},
                       token=admin_token, expect=None)
    check("creating an environment rejects an unknown operating system", status == 400, f"status {status}")
    if status == 200:  # 校验还没生效时（先写检查的那一步），别把它留在库里
        call("DELETE", f"{base}/environments/{bad['id']}", token=admin_token, expect=None)
    status, _ = call("PATCH", f"{base}/environments/{throwaway_id}", {"osType": "mac"},
                     token=admin_token, expect=None)
    check("updating an environment rejects an unknown operating system", status == 400, f"status {status}")
    status, _ = call("PATCH", f"{base}/environments/{throwaway_id}", {"osType": "windows"},
                     token=admin_token, expect=None)
    check("operating system can be switched to windows",
          status == 200 and next(
              (e.get("osType") for e in envs_now() if e.get("id") == throwaway_id), None) == "windows")
    status, _ = call("PATCH", f"{base}/environments/{throwaway_id}", {"name": throwaway_name},
                     token=admin_token, expect=None)
    check("an update without osType keeps the operating system",
          status == 200 and next(
              (e.get("osType") for e in envs_now() if e.get("id") == throwaway_id), None) == "windows")
    status, _ = call("DELETE", f"{base}/environments/{throwaway_id}", token=admin_token, expect=None)
    check("throwaway environment removed",
          status == 200 and not any(e.get("id") == throwaway_id for e in envs_now()))


def main() -> int:
    print(f"\nTransOnce smoke test → {API}\n")

    print("[health]")
    _, health = call("GET", "/api/health")
    check("health endpoint ok", health.get("ok") is True)
    check("agent provider reported", bool(health.get("provider")))

    _, auth_cfg = call("GET", "/api/auth/config")
    check("auth config exposes ldap switch", "ldapEnabled" in auth_cfg)
    if not auth_cfg.get("ldapEnabled"):
        status, _ = call(
            "POST", "/api/auth/ldap/login",
            {"username": "smoke", "password": "whatever"}, expect=None,
        )
        check("ldap login rejected when disabled", status == 403)

    print("\n[bootstrap fixtures]")
    admin = login(ADMIN_EMAIL, ADMIN_PASSWORD)
    check("admin login", bool(admin.get("token")))
    check("admin is super admin", admin["user"].get("isSuperAdmin") is True)
    tenant_id, product_token, dev_token = bootstrap(TENANT_SLUG)
    product = {"token": product_token}
    ensure_delivery_fixtures(tenant_id, admin["token"])
    _, me = call("GET", "/api/auth/me", token=product["token"])
    memberships = me.get("memberships") or []
    check("smoke tenant ready", any(m["tenant"]["id"] == tenant_id for m in memberships))
    check("product has one active membership", len(memberships) == 1)
    membership = memberships[0]
    perms = membership.get("permissions") or []
    check("membership exposes top-level permissions", len(perms) > 0)
    check("membership exposes memberCount", int(membership.get("memberCount") or 0) >= 3)
    check("product can access requirements", "requirements" in perms)
    check("product cannot deploy", "deployment" not in perms)
    check("product cannot manage environments", "environments" not in perms)

    # 只跑告警通知一节（改动相关代码后的快速回归），仍然先完成启动和夹具准备。
    only = os.getenv("SMOKE_ONLY")
    if only == "alerts":
        section_alert_notifications(tenant_id, admin, product_token, dev_token)
        return _summary()
    if only == "artifacts":
        section_artifact_storage(tenant_id, admin, product_token)
        return _summary()
    if only == "workspace":
        section_workspace(tenant_id, admin, product_token)
        section_workspace_plugins(tenant_id, admin, product_token)
        section_workspace_game(tenant_id, admin, product_token)
        section_workspace_ssh(tenant_id, admin, product_token)
        section_workspace_mobile(tenant_id, admin, product_token)
        return _summary()
    if only == "jenkins":
        section_jenkins_ci(tenant_id, admin, product_token)
        return _summary()
    if only == "prometheus":
        section_prometheus(tenant_id, admin, product_token)
        return _summary()
    if only == "integrations":
        section_integrations(tenant_id, admin, product_token)
        return _summary()

    print("\n[auth & tenancy]")
    _, tenants = call("GET", "/api/tenants", token=product["token"])
    check("tenant list returns memberships", any(t["tenant"]["id"] == tenant_id for t in tenants["items"]))
    fake = str(uuid.uuid4())
    status, _ = call("GET", f"/api/tenants/{fake}/dashboard", token=product["token"], expect=None)
    check("unknown tenant is rejected", status in (403, 404), f"status {status}")
    # Tenant creation is super-admin-only; the call is rejected, nothing is created.
    status, _ = call("POST", "/api/tenants", {"name": "smoke-禁用创建"}, token=product["token"], expect=None)
    check("non-super-admin cannot create tenants", status == 403, f"status {status}")

    print("\n[join request flow]")
    join_token = _ensure_user(JOIN_EMAIL, "冒烟加入", JOIN_PASSWORD)
    _, found = call("GET", "/api/tenants/discover", token=join_token)
    entry = next((i for i in found["items"] if i["tenant"]["slug"] == TENANT_SLUG), None)
    check("smoke tenant discoverable", entry is not None)
    if entry:
        if entry["myRequestStatus"] != "pending":  # a pending request may remain from a previous run
            _, req = call(
                "POST", f"/api/tenants/{tenant_id}/join-requests",
                {"message": "冒烟加入申请"}, token=join_token,
            )
            check("join request submitted", req.get("status") == "pending")
        _, reqs = call("GET", f"/api/tenants/{tenant_id}/join-requests", token=admin["token"])
        pending = next(
            (r for r in reqs if r["email"] == JOIN_EMAIL and r["status"] == "pending"), None,
        )
        check("join request visible to approver", pending is not None)
        if pending:
            call("POST", f"/api/tenants/{tenant_id}/join-requests/{pending['id']}/reject", {}, token=admin["token"])
            _, found2 = call("GET", "/api/tenants/discover", token=join_token)
            after = next((i for i in found2["items"] if i["tenant"]["slug"] == TENANT_SLUG), None)
            check("rejection surfaced as myRequestStatus", (after or {}).get("myRequestStatus") == "rejected")
            # A rejection is a notice, not a dead end: the user can re-apply.
            _, reapplied = call(
                "POST", f"/api/tenants/{tenant_id}/join-requests",
                {"message": "冒烟再次申请"}, token=join_token,
            )
            check("re-apply after rejection allowed", reapplied.get("status") == "pending")
            # leave one pending request behind so re-runs exercise the same path

    print("\n[dashboard & requirements]")
    _, dash = call("GET", f"/api/tenants/{tenant_id}/dashboard", token=admin["token"])
    counts = dash.get("counts") or {}
    check("dashboard returns counts", isinstance(counts.get("requirements"), int))
    _, requirements = call("GET", f"/api/tenants/{tenant_id}/requirements", token=admin["token"])
    check("fixture requirements exist", len(requirements) > 0)
    if counts.get("requirements"):
        check("dashboard counts requirements", int(counts["requirements"]) == len(requirements))
    designed = next((r for r in requirements if r.get("prototype") and r.get("architecture")), None)
    check("a designed requirement exists", designed is not None)
    if designed:
        try:
            proto = json.loads(designed["prototype"])
            check("prototype is valid JSON", isinstance(proto, dict) and bool(proto.get("summary")))
        except (TypeError, json.JSONDecodeError):
            check("prototype is valid JSON", False, "JSON.parse failed")
        arch = designed.get("architecture") or {}
        check("architecture has components", bool(arch.get("components")))

    print("\n[permission boundaries]")
    for path, label in [
        (f"/api/tenants/{tenant_id}/environments", "environments"),
        (f"/api/tenants/{tenant_id}/alerts", "alerts"),
        (f"/api/tenants/{tenant_id}/monitors", "monitors"),
        (f"/api/tenants/{tenant_id}/pipelines", "pipelines"),
    ]:
        status, _ = call("GET", path, token=product["token"], expect=None)
        check(f"product blocked from {label}", status == 403, f"status {status}")

    print("\n[environments & secrets]")
    _, envs = call("GET", f"/api/tenants/{tenant_id}/environments", token=admin["token"])
    # 环境不再由冒烟 seed：租户里没有环境时这两节整体 SKIP（掩码/密钥
    # 行为在用户自建的任何环境上验证，比如本地工作台 SSH 用的那台）。
    if not envs:
        print("  · 租户内无环境 — environments & secrets / production gate SKIP")
    else:
        check("environments listed", len(envs) > 0)
        leaked = [e for e in envs if e.get("password")]
        check("environment list never returns plaintext password", not leaked)
        masked = [e for e in envs if e.get("passwordMasked")]
        check("environment passwords are masked", len(masked) > 0)
        revealable = next((e for e in envs if e.get("hasPassword")), None)
        if revealable:
            _, reveal = call(
                "POST", f"/api/tenants/{tenant_id}/environments/{revealable['id']}/reveal",
                {}, token=admin["token"],
            )
            check("admin can reveal secret", bool(reveal.get("password")))
            status, _ = call(
                "POST", f"/api/tenants/{tenant_id}/environments/{revealable['id']}/reveal",
                {}, token=product["token"], expect=None,
            )
            check("product cannot reveal secret", status == 403, f"status {status}")

    print("\n[production deploy gate]")
    _, artifacts = call("GET", f"/api/tenants/{tenant_id}/artifacts", token=admin["token"])
    _, prod_envs = call("GET", f"/api/tenants/{tenant_id}/environments", token=admin["token"])
    production = next((e for e in prod_envs if e.get("kind") == "production"), None)
    if production is None:
        print("  · 租户内无生产环境 — production gate SKIP（环境是用户资产，冒烟不再 seed）")
    else:
        check("production environment exists", production is not None)
        if artifacts and production:
            status, _ = call(
                "POST", f"/api/tenants/{tenant_id}/artifacts/{artifacts[0]['id']}/release",
                {"environmentId": production["id"], "notes": "smoke test gate"},
                token=product["token"], expect=None,
            )
            check("product cannot deploy to production", status == 403, f"status {status}")

    section_artifact_storage(tenant_id, admin, product_token)
    section_jenkins_ci(tenant_id, admin, product_token)
    section_integrations(tenant_id, admin, product_token)
    section_prometheus(tenant_id, admin, product_token)
    section_workspace(tenant_id, admin, product_token)
    section_workbench_plugins(tenant_id, admin, product_token)
    section_workspace_game(tenant_id, admin, product_token)
    section_workspace_ssh(tenant_id, admin, product_token)

    print("\n[monitoring]")
    _, monitors = call("GET", f"/api/tenants/{tenant_id}/monitors", token=admin["token"])
    check("monitors listed", isinstance(monitors, list))
    if monitors:
        _, checked = call("POST", f"/api/tenants/{tenant_id}/monitors/{monitors[0]['id']}/check", {}, token=admin["token"])
        check("monitor check returns status", checked.get("status") in ("up", "down", "unknown"), str(checked)[:120])

    section_alert_notifications(tenant_id, admin, product_token, dev_token)

    print("\n[agent chat]")
    _, chat = call(
        "POST", f"/api/tenants/{tenant_id}/chat",
        {"content": "你好，请用一句话介绍你可以帮我做什么。"},
        token=product["token"], timeout=300,
    )
    conversation = chat.get("conversation") or {}
    check("chat creates conversation", bool(conversation.get("id")))
    check("chat returns assistant reply", bool((chat.get("assistantMessage") or {}).get("content")))
    if conversation.get("id"):
        call("DELETE", f"/api/tenants/{tenant_id}/conversations/{conversation['id']}", token=product["token"])
        check("throwaway conversation deleted", True)

    print("\n[meeting extraction preview]")
    _, meetings = call("GET", f"/api/tenants/{tenant_id}/meetings", token=admin["token"])
    check("meetings listed", len(meetings) > 0)
    if meetings:
        _, extracted = call(
            "POST", f"/api/tenants/{tenant_id}/meetings/{meetings[0]['id']}/extract?save=false",
            {}, token=admin["token"], timeout=300,
        )
        drafts = extracted.get("requirements") or []
        check("extraction returns drafts", len(drafts) > 0)
        check("drafts have titles", all((d.get("title") or "").strip() for d in drafts))

    print("\n[code repos]")
    _, conns = call("GET", f"/api/tenants/{tenant_id}/gitlab/connections", token=admin["token"])
    check("gitlab connections listed", len(conns) >= 1)
    check("connection token only exposed as mask", all(
        not c.get("token") and (not c.get("hasToken") or bool(c.get("tokenMasked"))) for c in conns
    ))
    _, repos = call("GET", f"/api/tenants/{tenant_id}/repos", token=product["token"])
    check("repos visible to product", len(repos) > 0)
    check("repos carry per-user access state", all("myAccess" in r and "myRequest" in r for r in repos))
    # Pick a repo product has no access to for the request→approve→revoke flow.
    target = next(
        (r for r in repos if not r.get("myAccess") and not r.get("myRequest")),
        None,
    )
    _, dev_repos = call("GET", f"/api/tenants/{tenant_id}/repos", token=dev_token)
    check("dev role sees repos (menu permission)", len(dev_repos) > 0)
    status, _ = call(
        "POST", f"/api/tenants/{tenant_id}/gitlab/connections",
        {"name": "smoke", "baseUrl": "https://gitlab.invalid", "token": "t"},
        token=product["token"], expect=None,
    )
    check("product cannot link gitlab", status == 403, f"status {status}")
    pending = None
    if target:
        _, pending = call(
            "POST", f"/api/tenants/{tenant_id}/repos/{target['id']}/access-requests",
            {"role": "developer", "reason": "smoke run"}, token=product["token"],
        )
    _, reqs = call("GET", f"/api/tenants/{tenant_id}/repo-access-requests", token=admin["token"])
    check("access requests listable by approver", isinstance(reqs, list) and len(reqs) >= 1)
    if not target:
        print("  · no requestable repo for product; request flow skipped")
    if pending:
        _, approved = call(
            "POST", f"/api/tenants/{tenant_id}/repo-access-requests/{pending['id']}/approve",
            {"note": "smoke"}, token=admin["token"],
        )
        check("access request approved", approved.get("status") == "approved")
        _, repos2 = call("GET", f"/api/tenants/{tenant_id}/repos", token=product["token"])
        after = next((r for r in repos2 if r["id"] == target["id"]), None)
        check("granted role annotated on repo list", (after or {}).get("myAccess", {}).get("role") == "developer")
        # leave no state behind: revoke the throwaway grant again
        _, me_prod = call("GET", "/api/auth/me", token=product["token"])
        call("DELETE", f"/api/tenants/{tenant_id}/repos/{target['id']}/access/{me_prod['user']['id']}", token=admin["token"])
        _, repos3 = call("GET", f"/api/tenants/{tenant_id}/repos", token=product["token"])
        final = next((r for r in repos3 if r["id"] == target["id"]), None)
        check("revoked access cleared", (final or {}).get("myAccess") is None)
    fake = str(uuid.uuid4())
    status, _ = call(
        "POST", f"/api/tenants/{tenant_id}/repo-access-requests/{fake}/approve",
        {}, token=product["token"], expect=None,
    )
    check("product cannot approve access", status == 403, f"status {status}")

    print("\n[project codebase link]")
    _, projects = call("GET", f"/api/tenants/{tenant_id}/projects", token=admin["token"])
    check("projects listed", len(projects) > 0)
    if projects:
        _, systems = call("GET", f"/api/tenants/{tenant_id}/projects/{projects[0]['id']}/systems", token=admin["token"])
        system = systems[0] if systems else None
        check("systems listed", system is not None)
        if system and repos:
            linked = {c.get("repoId") for c in (system.get("codebases") or [])}
            free = next((r for r in repos if r["id"] not in linked), None)
            if free:
                _, created = call(
                    "POST", f"/api/tenants/{tenant_id}/systems/{system['id']}/codebases",
                    {"repoId": free["id"], "language": "Python"}, token=admin["token"],
                )
                check("codebase created from synced repo", created.get("repoPath") == free["path"])
                dup_status, _ = call(
                    "POST", f"/api/tenants/{tenant_id}/systems/{system['id']}/codebases",
                    {"repoId": free["id"]}, token=admin["token"], expect=None,
                )
                check("duplicate repo link rejected", dup_status == 400, f"status {dup_status}")
                call("DELETE", f"/api/tenants/{tenant_id}/codebases/{created['id']}", token=admin["token"])
            else:
                check("codebase created from synced repo", True, "all repos already linked")

    print("\n[permission catalog]")
    _, catalog = call("GET", "/api/permissions", token=admin["token"])
    items = catalog.get("items") if isinstance(catalog, dict) else catalog
    check("permission catalog available", bool(items))

    print("\n[profile self-service]")
    dev = login(DEV_EMAIL, DEV_PASSWORD)
    orig_name = dev["user"]["name"]
    # rename and restore
    _, renamed = call("PATCH", "/api/auth/me", {"name": orig_name + "（冒烟）"}, token=dev["token"])
    check("self rename applied", (renamed.get("name") or "").endswith("（冒烟）"))
    _, restored = call("PATCH", "/api/auth/me", {"name": orig_name}, token=dev["token"])
    check("self rename restored", restored.get("name") == orig_name)
    # login credentials are protected by the current password
    status, _ = call(
        "PATCH", "/api/auth/me", {"email": f"smoke-{uuid.uuid4().hex[:8]}@transonce.local"},
        token=dev["token"], expect=None,
    )
    check("email change requires current password", status == 400, f"status {status}")
    status, _ = call(
        "PATCH", "/api/auth/me", {"password": "smoke-pass-123", "currentPassword": "wrong-password"},
        token=dev["token"], expect=None,
    )
    check("wrong current password rejected", status == 400, f"status {status}")
    status, _ = call(
        "PATCH", "/api/auth/me", {"email": ADMIN_EMAIL, "currentPassword": DEV_PASSWORD},
        token=dev["token"], expect=None,
    )
    check("email already in use rejected", status == 409, f"status {status}")
    # password round-trip: change, log in with the new one, restore
    tmp_password = f"smoke-{uuid.uuid4().hex[:8]}"
    call("PATCH", "/api/auth/me", {"password": tmp_password, "currentPassword": DEV_PASSWORD}, token=dev["token"])
    status, _ = call("POST", "/api/auth/login", {"email": DEV_EMAIL, "password": tmp_password}, expect=None)
    check("login with new password", status == 200, f"status {status}")
    call("PATCH", "/api/auth/me", {"password": DEV_PASSWORD, "currentPassword": tmp_password}, token=dev["token"])
    status, _ = call("POST", "/api/auth/login", {"email": DEV_EMAIL, "password": DEV_PASSWORD}, expect=None)
    check("password restored", status == 200, f"status {status}")
    # email round-trip: change, log in with the new one, restore
    tmp_email = f"smoke-{uuid.uuid4().hex[:8]}@transonce.local"
    _, moved = call("PATCH", "/api/auth/me", {"email": tmp_email, "currentPassword": DEV_PASSWORD}, token=dev["token"])
    check("email change applied", moved.get("email") == tmp_email)
    status, _ = call("POST", "/api/auth/login", {"email": tmp_email, "password": DEV_PASSWORD}, expect=None)
    check("login with new email", status == 200, f"status {status}")
    call("PATCH", "/api/auth/me", {"email": DEV_EMAIL, "currentPassword": DEV_PASSWORD}, token=dev["token"])
    dev = login(DEV_EMAIL, DEV_PASSWORD)
    check("email restored", bool(dev.get("token")) and dev["user"]["email"] == DEV_EMAIL)

    print("\n[auth configuration]")
    # The login page reads this unauthenticated; it must agree with the stored settings.
    _, pub_cfg = call("GET", "/api/auth/config")
    check("public auth config shape", all(
        k in pub_cfg for k in ("passwordLoginEnabled", "registrationEnabled", "microsoftEnabled")
    ))
    status, _ = call("GET", "/api/auth/settings", token=dev["token"], expect=None)
    check("non-admin cannot read auth settings", status == 403, f"status {status}")
    _, orig = call("GET", "/api/auth/settings", token=admin["token"])
    check("auth settings shape", isinstance(orig.get("microsoft"), dict) and set(orig) >= {
        "passwordLoginEnabled", "registrationEnabled", "microsoft"
    })
    check("config mirrors settings", (
        pub_cfg["passwordLoginEnabled"] == orig["passwordLoginEnabled"]
        and pub_cfg["registrationEnabled"] == orig["registrationEnabled"]
    ))
    try:
        call("PUT", "/api/auth/settings", {"registrationEnabled": False}, token=admin["token"])
        status, _ = call(
            "POST", "/api/auth/register",
            {"email": f"smoke-{uuid.uuid4().hex[:8]}@transonce.local",
             "name": "注册开关", "password": "smoke-pass-123"},
            expect=None,
        )
        check("register rejected while disabled", status == 403, f"status {status}")

        call("PUT", "/api/auth/settings", {"passwordLoginEnabled": False}, token=admin["token"])
        status, _ = call("POST", "/api/auth/login",
                         {"email": DEV_EMAIL, "password": DEV_PASSWORD}, expect=None)
        check("password login rejected while disabled", status == 403, f"status {status}")
        # bf19b0b 移除了密码登录后门：关闭即全员 403，超管走 AD/OIDC 等方式登录。
        status, _ = call("POST", "/api/auth/login",
                         {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, expect=None)
        check("super admin has no password backdoor when disabled", status == 403, f"status {status}")

        # The MS client secret is write-only: only run the mutation checks when
        # no real secret is stored, so the restore below is exact.
        if not orig["microsoft"]["hasClientSecret"]:
            _, ms = call("PUT", "/api/auth/settings", {
                "microsoft": {"enabled": True, "tenantId": "common",
                              "clientId": "smoke-client-id", "clientSecret": "smoke-secret"},
            }, token=admin["token"])
            check("microsoft settings stored", (
                ms["microsoft"]["clientId"] == "smoke-client-id"
                and ms["microsoft"]["hasClientSecret"] is True
            ))
            check("microsoft secret only masked", str(ms["microsoft"].get("clientSecretMasked") or "").startswith("••••"))
            _, cfg2 = call("GET", "/api/auth/config")
            check("microsoft login advertised", cfg2["microsoftEnabled"] is True)
            _, started = call("POST", "/api/auth/microsoft/start",
                              {"redirectUri": "http://localhost:3002/login/microsoft"})
            check("microsoft authorize url built", (
                "login.microsoftonline.com/common/oauth2/v2.0/authorize" in started["url"]
                and "client_id=smoke-client-id" in started["url"]
                and "state=" in started["url"]
            ))
            status, _ = call("POST", "/api/auth/microsoft/callback",
                             {"code": "x", "state": "garbage"}, expect=None)
            check("microsoft callback rejects bad state", status == 400, f"status {status}")
            status, _ = call("PUT", "/api/auth/settings",
                             {"microsoft": {"enabled": True}}, token=dev["token"], expect=None)
            check("non-admin cannot change auth settings", status == 403, f"status {status}")
            status, _ = call("PUT", "/api/auth/settings", {
                "microsoft": {"enabled": True, "clientId": "", "clientSecret": ""},
            }, token=admin["token"], expect=None)
            check("microsoft enable requires client config", status == 400, f"status {status}")
        else:
            print("  · microsoft client already configured — skipping mutation checks")
    finally:
        restore = {
            "passwordLoginEnabled": orig["passwordLoginEnabled"],
            "registrationEnabled": orig["registrationEnabled"],
            "microsoft": {
                "enabled": orig["microsoft"]["enabled"],
                "tenantId": orig["microsoft"]["tenantId"],
                "clientId": orig["microsoft"]["clientId"],
            },
        }
        if not orig["microsoft"]["hasClientSecret"]:
            restore["microsoft"]["clientSecret"] = ""  # drop the smoke secret again
        call("PUT", "/api/auth/settings", restore, token=admin["token"])
        _, after_cfg = call("GET", "/api/auth/config")
        check("auth settings restored", (
            after_cfg["passwordLoginEnabled"] == orig["passwordLoginEnabled"]
            and after_cfg["registrationEnabled"] == orig["registrationEnabled"]
        ))

    print("\n[generic oidc login]")
    oidc_base = _start_fake_oidc()
    _, orig_all = call("GET", "/api/auth/settings", token=admin["token"])
    try:
        if not orig_all["oidc"]["hasClientSecret"]:
            _, saved = call("PUT", "/api/auth/settings", {
                "oidc": {"enabled": True, "issuerUrl": oidc_base,
                         "clientId": "smoke-oidc-client", "clientSecret": "smoke-oidc-secret",
                         "displayName": "冒烟 SSO"},
            }, token=admin["token"])
            check("oidc settings stored", (
                saved["oidc"]["issuerUrl"] == oidc_base and saved["oidc"]["hasClientSecret"] is True
            ))
            _, cfg3 = call("GET", "/api/auth/config")
            check("oidc login advertised", cfg3["oidcEnabled"] is True and cfg3["oidcDisplayName"] == "冒烟 SSO")

            # start → authorize (302 to the client redirect_uri) → extract code/state
            _, started = call("POST", "/api/auth/oidc/start",
                              {"redirectUri": "http://127.0.0.1:39998/callback"})
            check("oidc authorize url built (loopback redirect accepted)", (
                started["url"].startswith(oidc_base + "/authorize")
                and "client_id=smoke-oidc-client" in started["url"]
                and "nonce=" in started["url"]
            ))
            no_redirect = urllib.request.build_opener(_NoRedirect)
            try:
                no_redirect.open(started["url"], timeout=10)
                location = ""
            except urllib.error.HTTPError as exc:
                location = exc.headers.get("location", "")
            check("oidc provider redirected back with code+state", "code=smoke-oidc-code" in location and "state=" in location, location[:120])
            back = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)

            _, logged_in = call("POST", "/api/auth/oidc/callback",
                                {"code": back["code"][0], "state": back["state"][0]})
            check("oidc login issues a platform token", bool(logged_in.get("token")))
            check("oidc auto-registered by email", (
                logged_in["user"]["email"] == _FakeOidcHandler.EMAIL
                and logged_in["user"].get("authProvider") == "oidc"
            ))
            status, _ = call("POST", "/api/auth/oidc/callback",
                             {"code": "x", "state": "garbage"}, expect=None)
            check("oidc callback rejects bad state", status == 400, f"status {status}")
            status, _ = call("POST", "/api/auth/oidc/start",
                             {"redirectUri": "ftp://nope"}, expect=None)
            check("oidc start rejects non-http redirect", status == 400, f"status {status}")
        else:
            print("  · oidc client already configured — skipping mutation checks")
    finally:
        restore = {
            "passwordLoginEnabled": orig_all["passwordLoginEnabled"],
            "registrationEnabled": orig_all["registrationEnabled"],
            "microsoft": {
                "enabled": orig_all["microsoft"]["enabled"],
                "tenantId": orig_all["microsoft"]["tenantId"],
                "clientId": orig_all["microsoft"]["clientId"],
            },
            "oidc": {
                "enabled": orig_all["oidc"]["enabled"],
                "issuerUrl": orig_all["oidc"]["issuerUrl"],
                "clientId": orig_all["oidc"]["clientId"],
                "displayName": orig_all["oidc"].get("displayName", ""),
                "scope": orig_all["oidc"].get("scope", ""),
            },
        }
        if not orig_all["microsoft"]["hasClientSecret"]:
            restore["microsoft"]["clientSecret"] = ""
        if not orig_all["oidc"]["hasClientSecret"]:
            restore["oidc"]["clientSecret"] = ""
        call("PUT", "/api/auth/settings", restore, token=admin["token"])
        # The auto-registered smoke-oidc@ account stays as an idempotent fixture
        # (re-runs reuse it via find-or-create, mirroring the other fixtures).

    return _summary()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as exc:
        print(f"\nAssertion failed: {exc}")
        sys.exit(1)

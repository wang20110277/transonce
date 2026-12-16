"""Minimal Jenkins REST client for CI/CD integration.

Standard library only (urllib), mirroring gitlab_client: every call raises
`JenkinsError` with a human-readable message on network / auth / parse
failures and returns plain dicts on success.

认证采用「用户名 + API Token」的 Basic Auth；对开启了 CSRF 保护的实例，
POST 前先取 crumb（Jenkins 要求 crumb 与 API Token 一起用时 Basic Auth
即可，无需会话 Cookie）。
"""
from __future__ import annotations

import base64
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request

from config import JENKINS_TIMEOUT_SECONDS


class JenkinsError(RuntimeError):
    """Jenkins API call failed (network, auth or unexpected response)."""


def normalize_base_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if not url:
        raise JenkinsError("Jenkins 地址不能为空")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    if not urllib.parse.urlsplit(url).hostname:
        raise JenkinsError("Jenkins 地址格式不正确")
    return url


def _tls_context(insecure_tls: bool) -> ssl.SSLContext | None:
    """Per-connection opt-out for self-signed / IP certificates."""
    if not insecure_tls:
        return None
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _auth_header(username: str, token: str) -> str:
    if not username or not token:
        raise JenkinsError("未配置 Jenkins 用户名或 API Token")
    return "Basic " + base64.b64encode(f"{username}:{token}".encode()).decode()


def _request(
    base_url: str,
    username: str,
    token: str,
    path: str,
    *,
    method: str = "GET",
    params: dict | None = None,
    data: bytes | None = None,
    headers: dict | None = None,
    insecure_tls: bool = False,
    allow_404: bool = False,
) -> dict | list:
    query = ("?" + urllib.parse.urlencode(params)) if params else ""
    req = urllib.request.Request(
        f"{base_url}{path}{query}",
        data=data,
        method=method,
        headers={
            "Authorization": _auth_header(username, token),
            "Accept": "application/json",
            **(headers or {}),
        },
    )
    try:
        with urllib.request.urlopen(
            req, timeout=JENKINS_TIMEOUT_SECONDS, context=_tls_context(insecure_tls)
        ) as resp:
            body = resp.read().decode()
            # 204（无内容）常见于 /crumbIssuer 以外的空响应，返回空 dict。
            if not body:
                return {}
            return json.loads(body)
    except urllib.error.HTTPError as exc:
        if allow_404 and exc.code == 404:
            return {}
        if exc.code == 401:
            raise JenkinsError("Jenkins 拒绝了认证（401），请检查用户名与 API Token") from exc
        if exc.code == 403:
            raise JenkinsError("Jenkins 拒绝访问（403），账号可能缺少 Overall/Read 或 Job/Build 权限") from exc
        raise JenkinsError(f"Jenkins 返回 HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise JenkinsError(f"无法连接 Jenkins：{exc}") from exc
    except json.JSONDecodeError as exc:
        raise JenkinsError("Jenkins 返回了无法解析的内容，请确认地址指向 Jenkins 实例") from exc


def fetch_current_user(base_url: str, username: str, token: str, insecure_tls: bool = False) -> dict:
    """Validate credentials; returns the account behind the token."""
    data = _request(
        base_url, username, token, "/whoAmI/api/json", insecure_tls=insecure_tls,
        allow_404=True,
    )
    if not data:
        # 老版本没有 whoAmI；退回 /api/json 根信息（仍验证 Basic Auth）。
        data = _request(base_url, username, token, "/api/json", insecure_tls=insecure_tls)
        if not isinstance(data, dict) or "url" not in data:
            raise JenkinsError("Jenkins /api/json 响应异常")
        return {"name": username, "authenticated": True}
    if not isinstance(data, dict) or "name" not in data:
        raise JenkinsError("Jenkins /whoAmI 响应异常")
    if data.get("authenticated") is False:
        raise JenkinsError("Jenkins 匿名访问（未认证），请检查用户名与 API Token")
    return data


def _fetch_crumb(base_url: str, username: str, token: str, insecure_tls: bool) -> dict:
    """CSRF crumb（crumb + crumbRequestField）；不可用时返回空 dict。

    匿名可读实例可能未开 CSRF 保护——此时 404/403 都不算错，POST 交给服务端裁决。
    """
    data = _request(
        base_url, username, token, "/crumbIssuer/api/json",
        insecure_tls=insecure_tls, allow_404=True,
    )
    if isinstance(data, dict) and data.get("crumb") and data.get("crumbRequestField"):
        return {data["crumbRequestField"]: data["crumb"]}
    return {}


def _job_path(job_name: str) -> str:
    """Job 名按文件夹段转义：folder/job → /job/folder/job。"""
    name = (job_name or "").strip().strip("/")
    if not name:
        raise JenkinsError("Jenkins 任务名不能为空")
    segments = [urllib.parse.quote(seg, safe="") for seg in name.split("/") if seg]
    if not segments or any(seg in (".", "..") for seg in segments):
        raise JenkinsError("Jenkins 任务名不合法")
    return "/job/" + "/job/".join(segments)


def fetch_jobs(base_url: str, username: str, token: str, insecure_tls: bool = False) -> list[dict]:
    """List jobs recursively (folder aware), ≤300 items, newest build info included."""
    data = _request(
        base_url, username, token, "/api/json",
        params={"tree": "jobs[name,color,url,jobs[recursion]{1}}"},
        insecure_tls=insecure_tls,
    )
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise JenkinsError("Jenkins /api/json jobs 响应异常")

    out: list[dict] = []
    # 递归展开一层文件夹（深度 2 足够覆盖 folder/job；更深的层级列出的是文件夹本身，由用户按全名绑定）。

    def _walk(items: list, prefix: str) -> None:
        for it in items:
            if not isinstance(it, dict) or not it.get("name"):
                continue
            full = f"{prefix}{it['name']}" if prefix else str(it["name"])
            if isinstance(it.get("jobs"), list) and it["jobs"]:
                _walk(it["jobs"], full + "/")
            else:
                out.append({
                    "name": full,
                    "url": it.get("url"),
                    "color": it.get("color"),
                })
            if len(out) >= 300:
                return

    _walk(data["jobs"], "")
    out.sort(key=lambda j: j["name"].lower())
    return out


def trigger_build(
    base_url: str,
    username: str,
    token: str,
    job_name: str,
    params: dict | None = None,
    insecure_tls: bool = False,
) -> int:
    """Trigger a job; returns the queue item number from the Location header.

    Parameterized jobs use /buildWithParameters; plain jobs /build.
    """
    path = _job_path(job_name)
    crumb = _fetch_crumb(base_url, username, token, insecure_tls)
    if params:
        tail = "buildWithParameters?" + urllib.parse.urlencode(params)
        data = None  # 参数在 query string，无 body
    else:
        tail = "build"
        data = b""  # 空 POST：带 Content-Length: 0，避免某些容器把无 body 的 POST 当坏请求
    req = urllib.request.Request(
        f"{base_url}{path}/{tail}",
        data=data,
        method="POST",
        headers={
            "Authorization": _auth_header(username, token),
            **crumb,
        },
    )
    try:
        with urllib.request.urlopen(
            req, timeout=JENKINS_TIMEOUT_SECONDS, context=_tls_context(insecure_tls)
        ) as resp:
            # 201 + Location: .../queue/item/123/ → 123
            location = resp.headers.get("Location", "")
            return _queue_number(location)
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise JenkinsError("Jenkins 拒绝了认证（401），请检查用户名与 API Token") from exc
        if exc.code == 403:
            raise JenkinsError(
                "Jenkins 拒绝触发（403），请确认账号有该任务的 Job/Build 权限且 CSRF crumb 配置正确"
            ) from exc
        if exc.code == 404:
            raise JenkinsError(f"Jenkins 任务不存在：{job_name}") from exc
        raise JenkinsError(f"Jenkins 触发构建返回 HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise JenkinsError(f"无法连接 Jenkins：{exc}") from exc


def _queue_number(location: str) -> int:
    # .../queue/item/123/ 或 .../queue/item/123
    for part in str(location).rstrip("/").split("/"):
        if part.isdigit():
            last = part
    try:
        return int(last)
    except (NameError, ValueError) as exc:
        raise JenkinsError(f"无法从 Location 解析排队号：{location or '（空）'}") from exc


def queue_item(
    base_url: str, username: str, token: str, queue_number: int, insecure_tls: bool = False
) -> dict:
    """Fetch a queue item: executable.number once an executor picks it up."""
    data = _request(
        base_url, username, token, f"/queue/item/{queue_number}/api/json",
        insecure_tls=insecure_tls, allow_404=True,
    )
    if not data:
        return {}
    executable = data.get("executable") or {}
    return {
        "number": executable.get("number"),
        "url": executable.get("url"),
        "why": data.get("why"),
    }


def fetch_job_info(
    base_url: str, username: str, token: str, job_name: str, insecure_tls: bool = False,
    tree: str = "lastBuild[number,building,result,url,timestamp,duration]",
) -> dict:
    """Job 概要（默认带 lastBuild）；job 不存在时返回空 dict。"""
    return _request(
        base_url, username, token, f"{_job_path(job_name)}/api/json",
        params={"tree": tree}, insecure_tls=insecure_tls, allow_404=True,
    )


def fetch_build(
    base_url: str, username: str, token: str, job_name: str, build_number: int,
    insecure_tls: bool = False,
) -> dict:
    """Fetch build status: result/ building/ duration/ url/ console log tail."""
    path = _job_path(job_name)
    data = _request(
        base_url, username, token, f"{path}/{build_number}/api/json",
        insecure_tls=insecure_tls,
    )
    if not isinstance(data, dict) or "number" not in data:
        raise JenkinsError("Jenkins 构建详情响应异常")
    return {
        "number": data["number"],
        "building": bool(data.get("building")),
        "result": data.get("result"),  # None while running, else SUCCESS/FAILURE/UNSTABLE/ABORTED
        "duration": data.get("duration"),
        "url": data.get("url"),
        "timestamp": data.get("timestamp"),
    }


def fetch_build_log_tail(
    base_url: str, username: str, token: str, job_name: str, build_number: int,
    insecure_tls: bool = False, max_chars: int = 20000,
) -> str:
    path = _job_path(job_name)
    req = urllib.request.Request(
        f"{base_url}{path}/{build_number}/consoleText",
        headers={"Authorization": _auth_header(username, token)},
    )
    try:
        with urllib.request.urlopen(
            req, timeout=JENKINS_TIMEOUT_SECONDS, context=_tls_context(insecure_tls)
        ) as resp:
            text = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise JenkinsError(f"Jenkins 日志返回 HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise JenkinsError(f"无法连接 Jenkins：{exc}") from exc
    if len(text) > max_chars:
        text = "…\n" + text[-max_chars:]
    return text

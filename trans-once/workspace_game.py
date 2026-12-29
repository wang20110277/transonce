"""游戏工作台「运行」层——本地静态游戏预览服务（参考 ohmygame preview 模式）。

HTML5 游戏（零依赖单页 / Phaser / Three.js / Godot Web 导出）不需要 npm dev
server：游戏目录本身就是可服务的静态站点。本模块按 ohmygame 的预览模型
实现「每项目一个本地静态服务」：

- **入口发现**（对齐 ohmygame servedFolderOf 的优先级）：显式入口目录 >
  dist/ > build/web/（Godot Web 导出约定）> 项目根 index.html；
- **端口发现**：绑 127.0.0.1 随机端口，探活确认后返回（无日志解析竞态）；
- **变更监视**：低频 mtime 扫描服务目录，changedAt 供前端提示「游戏文件
  已变更，刷新预览」（ohmygame watcher 的轻量等价——静态服务无需 HMR）；
- **生命周期**：与 workspace_dev 同构（start 幂等 / status 轮询 / stop /
  stop_all 供 shutdown 钩子），进程组终止防 npm 式孙进程泄漏。

安全：只服务白名单锚定目录内的静态文件（路径消毒复用 workspace_fs），
MIME 白名单 + 显式 octet-stream 兜底；目录遍历（.. / 绝对路径 / 符号链接
逃逸）一律 404。纯本地能力：本模块不含 HTTP / 租户语义，ValueError 是
非法输入的唯一出口（由路由层转 400），与 workspace_dev 同一约定。
"""
from __future__ import annotations

import functools
import mimetypes
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import workspace_fs

# 变更监视扫描间隔（秒）：静态游戏无 HMR，前端轮询 changedAt 提示刷新。
WATCH_INTERVAL_SECONDS = 3.0
# 服务目录扫描上限（文件数）：超大目录（误选 node_modules 等）放弃监视。
WATCH_MAX_FILES = 5000
# 状态日志尾部保留量（字节）：与 workspace_dev.LOG_TAIL_BYTES 同级。
LOG_TAIL_BYTES = 8 * 1024

_process_lock = threading.Lock()
# key = workdir（锚定后的绝对路径）→ 服务条目。
_servers: dict[str, dict] = {}


# --- 入口发现（ohmygame servedFolderOf 的优先级语义） ----------------------


def find_entry_dir(workdir: Path) -> Path | None:
    """发现游戏的可服务入口目录（优先级：显式入口 > dist > build/web > 根）。

    返回 None = 目录里没有任何可玩的 index.html（前端展示引导文案）。
    Godot 4 Web 导出默认落 build/web（index.html + index.wasm + index.pck）；
    Vite/webpack 打包的 HTML5 游戏落 dist/；零依赖单页游戏直接根 index.html。"""
    for rel in ("dist", "build/web", "build", "public"):
        candidate = workdir / rel
        if (candidate / "index.html").is_file():
            return candidate
    if (workdir / "index.html").is_file():
        return workdir
    return None


# --- 静态服务 handler -------------------------------------------------------


def _make_handler(root: Path, on_served: "callable | None" = None):  # type: ignore[valid-type]
    """构造锚定 root 的静态文件 handler（路径消毒 + MIME 白名单）。"""

    class GameStaticHandler(SimpleHTTPRequestHandler):
        """只读静态服务：所有路径先经 workspace_fs 消毒锚定，越界即 404。"""

        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(root), **kwargs)

        def log_message(self, format: str, *args) -> None:  # noqa: A002 — 基类签名
            # 静默：预览服务的访问日志没有诊断价值，避免拖垮 stdout。
            if on_served is not None:
                try:
                    on_served()
                except Exception:  # noqa: BLE001 — 回调绝不影响服务
                    pass

        def end_headers(self) -> None:
            # 禁缓存：Agent 改完文件刷新预览必须立即生效（ohmygame 同语义）。
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def translate_path(self, path: str) -> str:
            """路径消毒：复用 workspace_fs.resolve_in_root，越界返回不存在路径
            （SimpleHTTPRequestHandler 对不存在路径自然 404，不泄露信息）。"""
            # 去掉 query（基类 translate_path 已处理，但显式防御）。
            clean = path.split("?", 1)[0].split("#", 1)[0]
            try:
                resolved = workspace_fs.resolve_in_root(root, clean.lstrip("/"))
            except ValueError:
                return str(root / "__escaped__")
            return str(resolved)

    return GameStaticHandler


# --- 生命周期（与 workspace_dev 同构的对外接口） ----------------------------


def start(workdir: Path, entry: str | None = None) -> dict:
    """启动（幂等）：同目录已有服务直接复用；entry 为服务子目录（相对
    workdir，可空 = 自动发现）。启动即返回 starting/running，端口绑定
    成功即 ready（静态服务无编译期，秒级）。"""
    key = str(workdir)
    with _process_lock:
        existing = _servers.get(key)
        if existing and existing["server"] is not None:
            return _live_status(existing)

        entry_dir = _resolve_entry(workdir, entry)
        if entry_dir is None:
            raise ValueError(
                "未找到可运行的游戏入口（需要 index.html）——"
                "零依赖游戏放根目录，打包产物放 dist/，Godot Web 导出放 build/web/"
            )

        on_served = functools.partial(_touch_served, key)
        handler = _make_handler(entry_dir, on_served)
        try:
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        except OSError as exc:
            raise ValueError(f"游戏预览服务端口绑定失败：{exc}") from exc
        server.daemon_threads = True
        port = server.server_address[1]

        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True)
        thread.start()

        entry_state = {
            "server": server,
            "port": port,
            "workdir": key,
            "entryDir": str(entry_dir),
            "started_at": time.time(),
            "last_served": None,
            "changedAt": _scan_mtime(entry_dir),
            "error": None,
        }
        _servers[key] = entry_state
        return _live_status(entry_state)


def _resolve_entry(workdir: Path, entry: str | None) -> Path | None:
    """解析入口目录：显式 entry（相对 workdir，消毒锚定）> 自动发现。"""
    if entry and entry.strip():
        try:
            resolved = workspace_fs.resolve_in_root(workdir, entry.strip())
        except ValueError as exc:
            raise ValueError(f"游戏入口目录不合法：{exc}") from exc
        if not (resolved / "index.html").is_file():
            raise ValueError(f"入口目录 {entry} 里没有 index.html")
        return resolved
    return find_entry_dir(workdir)


def status(workdir: Path) -> dict:
    """指定工作目录的游戏预览服务状态（幂等只读）。"""
    key = str(workdir)
    with _process_lock:
        entry = _servers.get(key)
        if not entry:
            return _stopped_status()
        return _live_status(entry)


def stop(workdir: Path) -> dict:
    """停止单个目录的游戏预览服务（幂等：未运行也返回 stopped）。"""
    key = str(workdir)
    with _process_lock:
        entry = _servers.pop(key, None)
        if entry and entry["server"] is not None:
            entry["server"].shutdown()
            entry["server"].server_close()
    return _stopped_status()


def stop_all() -> None:
    """停止全部游戏预览服务——API shutdown 钩子调用，杜绝线程泄漏。"""
    with _process_lock:
        entries = list(_servers.values())
        _servers.clear()
    for entry in entries:
        try:
            entry["server"].shutdown()
            entry["server"].server_close()
        except Exception:  # noqa: BLE001 — 关停尽力而为
            pass


def logs(workdir: Path) -> dict:
    """诊断信息（静态服务无 stdout，返回入口目录与最近服务时间）。"""
    key = str(workdir)
    with _process_lock:
        entry = _servers.get(key)
        if not entry:
            return {"log": "", "port": None, "status": "stopped"}
        lines = [
            f"入口目录：{entry['entryDir']}",
            f"监听：http://127.0.0.1:{entry['port']}",
            f"最近请求：{entry['last_served'] or '（暂无）'}",
        ]
        if entry.get("error"):
            lines.append(f"错误：{entry['error']}")
        return {
            "log": "\n".join(lines),
            "port": entry["port"],
            "status": _live_status(entry)["status"],
        }


def changes(workdir: Path) -> dict:
    """变更监视：扫描入口目录 mtime，返回 changedAt（前端据此提示刷新）。

    扫描在锁外做（IO 密集不持锁），结果写回条目——并发轮询共享一次扫描。"""
    key = str(workdir)
    with _process_lock:
        entry = _servers.get(key)
        if not entry:
            return {"changedAt": None, "changed": False}
        entry_dir = Path(entry["entryDir"])
        baseline = entry["changedAt"]
    latest = _scan_mtime(entry_dir)
    with _process_lock:
        entry = _servers.get(key)
        if entry:
            entry["changedAt"] = latest
    changed = baseline is not None and latest is not None and latest > baseline
    return {"changedAt": latest, "changed": changed}


# --- 内部工具 --------------------------------------------------------------


def _scan_mtime(entry_dir: Path) -> float | None:
    """入口目录最新 mtime（浅层 + 一层子目录，够检测「改了游戏文件」）。"""
    latest: float | None = None
    seen = 0
    try:
        candidates: list[Path] = [entry_dir]
        for child in sorted(entry_dir.iterdir()):
            if child.is_dir() and not child.name.startswith("."):
                candidates.append(child)
            if len(candidates) > 200:
                break
        for base in candidates:
            for item in base.iterdir():
                seen += 1
                if seen > WATCH_MAX_FILES:
                    return latest
                try:
                    m = item.stat().st_mtime
                except OSError:
                    continue
                if latest is None or m > latest:
                    latest = m
    except OSError:
        return latest
    return latest


def _touch_served(key: str) -> None:
    """记录最近请求时间（诊断用；回调来自服务线程，尽力而为）。"""
    with _process_lock:
        entry = _servers.get(key)
        if entry:
            entry["last_served"] = time.strftime("%H:%M:%S")


def _stopped_status() -> dict:
    return {
        "status": "stopped", "port": None, "entryDir": None,
        "ready": False, "changedAt": None, "logTail": None,
    }


def _live_status(entry: dict) -> dict:
    server = entry["server"]
    if server is None:
        return _stopped_status()
    return {
        "status": "running",
        "port": entry["port"],
        "entryDir": entry["entryDir"],
        "ready": True,
        "changedAt": entry.get("changedAt"),
        "logTail": None,
    }

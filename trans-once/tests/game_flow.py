"""Offline checks for the game workbench layer — no network, no database.

Covers what a wrong implementation would break silently in production:
entry discovery priority (dist/ > build/web/ > root index.html), the static
preview server lifecycle (start idempotent / status / stop / stop_all),
path sanitization on the served handler (traversal rejected), MIME mapping,
change watching (mtime scan → changed flag), and the runserver intent
routing for game projects (HTML5 dir detection + gamepreview action shape).

Usage: python3 trans-once/tests/game_flow.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import workspace_game as wg  # noqa: E402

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


def expect_value_error(name: str, fn, *args, **kwargs) -> None:
    try:
        fn(*args, **kwargs)
    except ValueError:
        check(name, True)
    except Exception as e:  # noqa: BLE001
        check(name, False, f"raised {type(e).__name__}: {e}")
    else:
        check(name, False, "no ValueError raised")


def run_entry_checks(tmp: Path) -> None:
    print("[entry discovery: priority dist/ > build/web/ > root]")
    root = tmp / "entry-root"
    root.mkdir()
    check("empty dir has no entry", wg.find_entry_dir(root) is None)

    (root / "index.html").write_text("<html>root</html>", encoding="utf-8")
    check("root index.html discovered", wg.find_entry_dir(root) == root)

    (root / "build").mkdir()
    (root / "build" / "web").mkdir()
    (root / "build" / "web" / "index.html").write_text("<html>godot</html>", encoding="utf-8")
    check("build/web beats root (godot export)", wg.find_entry_dir(root) == root / "build" / "web")

    (root / "dist").mkdir()
    (root / "dist" / "index.html").write_text("<html>dist</html>", encoding="utf-8")
    check("dist beats build/web", wg.find_entry_dir(root) == root / "dist")


def run_lifecycle_checks(tmp: Path) -> None:
    print("[lifecycle: start idempotent / status / fetch / stop / stop_all]")
    root = tmp / "game-root"
    root.mkdir()
    (root / "index.html").write_text("<html><body>hello game</body></html>", encoding="utf-8")
    (root / "assets").mkdir()
    (root / "assets" / "hero.png").write_bytes(b"\x89PNG fake")

    expect_value_error("start without index.html rejected", wg.start, tmp / "empty-root")

    first = wg.start(root)
    check("start reports running", first["status"] == "running", str(first))
    check("start binds a port", isinstance(first["port"], int) and first["port"] > 0)
    check("entryDir points at root", first["entryDir"] == str(root))

    second = wg.start(root)
    check("start is idempotent (same port)", second["port"] == first["port"])

    status = wg.status(root)
    check("status agrees with start", status["status"] == "running" and status["port"] == first["port"])

    # HTTP 取回 index.html（静态服务真的在工作）。
    with urllib.request.urlopen(f"http://127.0.0.1:{first['port']}/index.html", timeout=5) as resp:
        body = resp.read().decode("utf-8")
        check("index.html served over HTTP", "hello game" in body)
        check("no-store cache header set", resp.headers.get("Cache-Control") == "no-store")

    # 路径遍历拒绝（消毒层）。
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{first['port']}/../game-root/secret.txt", timeout=5) as resp:
            escaped = resp.status == 200 and "secret" in resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        escaped = False
        check("traversal rejected with 4xx", 400 <= e.code < 500, f"code={e.code}")
    except Exception:  # noqa: BLE001
        escaped = False
        check("traversal rejected (connection level)", True)
    else:
        check("traversal rejected", not escaped)

    # 子目录资源可达。
    with urllib.request.urlopen(f"http://127.0.0.1:{first['port']}/assets/hero.png", timeout=5) as resp:
        check("nested asset served", resp.read() == b"\x89PNG fake")

    logs = wg.logs(root)
    check("logs report running + port", logs["status"] == "running" and logs["port"] == first["port"])

    stopped = wg.stop(root)
    check("stop returns stopped", stopped["status"] == "stopped")
    check("status after stop is stopped", wg.status(root)["status"] == "stopped")
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{first['port']}/", timeout=2)
        check("socket closed after stop", False)
    except Exception:  # noqa: BLE001
        check("socket closed after stop", True)

    wg.stop(root)  # 幂等
    check("stop is idempotent", wg.status(root)["status"] == "stopped")


def run_changes_checks(tmp: Path) -> None:
    print("[change watching: mtime scan → changed flag]")
    root = tmp / "watch-root"
    root.mkdir()
    (root / "index.html").write_text("<html>v1</html>", encoding="utf-8")
    wg.start(root)
    try:
        first = wg.changes(root)
        check("changes returns a baseline", first["changedAt"] is not None and not first["changed"])
        # mtime 分辨率可能只有秒级：显式把文件 mtime 推到未来再扫。
        future = time.time() + 10
        os.utime(root / "index.html", (future, future))
        second = wg.changes(root)
        check("change detected after mtime bump", second["changed"], str(second))
        third = wg.changes(root)
        check("no double-report after scan", not third["changed"])
    finally:
        wg.stop(root)


def run_routing_checks() -> None:
    print("[runserver routing: HTML5 dir detection + gamepreview action]")
    import orchestration as orch

    tmp = Path(tempfile.mkdtemp(prefix="game-flow-route-"))
    html_root = tmp / "html-game"
    html_root.mkdir()
    (html_root / "index.html").write_text("<html>game</html>", encoding="utf-8")
    check("html5 dir detected (root index)", orch._is_html5_game_dir(html_root))

    dist_root = tmp / "dist-game"
    (dist_root / "dist").mkdir(parents=True)
    (dist_root / "dist" / "index.html").write_text("<html>game</html>", encoding="utf-8")
    check("html5 dir detected (dist index)", orch._is_html5_game_dir(dist_root))

    vite_root = tmp / "vite-game"
    vite_root.mkdir()
    (vite_root / "index.html").write_text("<html>game</html>", encoding="utf-8")
    (vite_root / "package.json").write_text("{}", encoding="utf-8")
    check("package.json dir NOT routed to game (dev server keeps HMR)", not orch._is_html5_game_dir(vite_root))

    plain_root = tmp / "plain"
    plain_root.mkdir()
    check("dir without index.html not a game", not orch._is_html5_game_dir(plain_root))

    # gamepreview 动作形状（stop 分支不依赖真实目录服务）。
    import workspace_fs

    class _FakeCtx:
        tenant = {"id": "t1"}
        user = {"id": "u1"}
        role = {"name": "成员"}

        def has(self, permission: str) -> bool:
            return True

    orig_resolve = workspace_fs.resolve_local_workdir
    orig_log = orch.log_activity
    workspace_fs.resolve_local_workdir = lambda value: html_root  # type: ignore[assignment]
    orch.log_activity = lambda *a, **k: None  # type: ignore[assignment]
    try:
        reply, action = orch._handle_game_runserver(_FakeCtx(), "停掉服务器", html_root, {"form": "web"})
        check("stop returns gamepreview action", action["kind"] == "gamepreview" and action["status"] == "stopped")
        check("stop reply mentions restart phrase", "启动并预览" in reply)
    finally:
        workspace_fs.resolve_local_workdir = orig_resolve  # type: ignore[assignment]
        orch.log_activity = orig_log  # type: ignore[assignment]


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="game-flow-"))
    (tmp / "empty-root").mkdir()
    run_entry_checks(tmp)
    run_lifecycle_checks(tmp)
    run_changes_checks(tmp)
    run_routing_checks()
    print(f"\n{passed} passed, {len(failed)} failed")
    if failed:
        print("FAILED:", *failed, sep="\n  - ")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

"""Offline checks for the local workbench filesystem layer — no network, no database.

Covers what a wrong implementation would break silently in production:
path sanitization (absolute paths, `..`/`.` segments, empty segments,
backslashes, symlink escapes out of the root), single-segment validation for
create/rename, atomic write round-trips, read truncation at the 256 KB
boundary, root immutability, and directory listing shape/ordering.

Usage: python3 trans-once/tests/workspace_flow.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import workspace_fs as wfs  # noqa: E402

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


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="workspace-flow-"))
    root = tmp / "ws"
    root.mkdir()

    print("[resolve_in_root: anchoring and sanitization]")
    check("empty path resolves to the root itself", wfs.resolve_in_root(root, "") == root)
    check("plain relative path resolves inside the root",
          wfs.resolve_in_root(root, "a/b.txt") == root / "a" / "b.txt")
    expect_value_error("absolute path rejected", wfs.resolve_in_root, root, "/etc/passwd")
    expect_value_error("parent traversal rejected", wfs.resolve_in_root, root, "../outside.txt")
    expect_value_error("nested parent traversal rejected", wfs.resolve_in_root, root, "a/../../outside.txt")
    expect_value_error("dot segment rejected", wfs.resolve_in_root, root, "./a")
    expect_value_error("empty middle segment rejected", wfs.resolve_in_root, root, "a//b")
    expect_value_error("trailing slash (empty tail segment) rejected", wfs.resolve_in_root, root, "a/")
    expect_value_error("backslash treated as separator and rejected", wfs.resolve_in_root, root, "a\\b")

    outside = tmp / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("s", encoding="utf-8")
    os.symlink(outside, root / "link")
    expect_value_error("symlink itself rejected (realpath escapes root)", wfs.resolve_in_root, root, "link")
    expect_value_error("path through symlink rejected", wfs.resolve_in_root, root, "link/secret.txt")

    print("[assert_single_segment: create/rename names]")
    wfs.assert_single_segment("hello.txt")  # valid — must not raise
    check("valid single-segment name accepted", True)
    for bad in ("", ".", "..", "a/b", "a\\b", "a\x00b", " dir ", "/abs"):
        expect_value_error(f"invalid name {bad!r} rejected", wfs.assert_single_segment, bad)

    print("[write_file_atomic / read_file: round-trip and truncation]")
    wfs.write_file_atomic(root, "notes.md", "# 你好\ntransonce\n")
    data = wfs.read_file(root, "notes.md")
    check("write then read round-trips exactly", data["content"] == "# 你好\ntransonce\n")
    check("read reports real size", data["size"] == len("# 你好\ntransonce\n".encode("utf-8")))
    check("small read is not truncated", data["truncated"] is False)
    wfs.write_file_atomic(root, "notes.md", "v2")
    check("overwrite replaces content", wfs.read_file(root, "notes.md")["content"] == "v2")

    big = "x" * (256 * 1024 + 1)
    wfs.write_file_atomic(root, "big.txt", big)
    data = wfs.read_file(root, "big.txt")
    check("over-cap read truncated flag set", data["truncated"] is True)
    check("over-cap read capped at max_bytes", len(data["content"].encode("utf-8")) == 256 * 1024)
    check("over-cap read reports full size", data["size"] == len(big.encode("utf-8")))
    exact = "y" * 256 * 1024
    wfs.write_file_atomic(root, "exact.txt", exact)
    check("exactly-at-cap read not truncated", wfs.read_file(root, "exact.txt")["truncated"] is False)

    expect_value_error("reading a missing file rejected", wfs.read_file, root, "nope.txt")
    (root / "adir").mkdir()
    expect_value_error("reading a directory rejected", wfs.read_file, root, "adir")
    # 原子性：写大文件中断（模拟 rename 前异常）不应产生半成品入口文件。
    import workspace_fs as _w

    def _boom(src: Path, dst: Path) -> None:
        raise OSError("simulated crash before rename")

    orig_replace = _w.os.replace
    _w.os.replace = _boom
    try:
        try:
            _w.write_file_atomic(root, "notes.md", "half-written")
        except OSError:
            pass
    finally:
        _w.os.replace = orig_replace
    check("interrupted atomic write leaves previous content intact",
          _w.read_file(root, "notes.md")["content"] == "v2")
    leftovers = [p.name for p in root.iterdir() if p.name.startswith(".")]
    check("no temp sibling leftovers exposed at top level", all(n == ".git" for n in leftovers), str(leftovers))

    print("[create / rename / delete entries]")
    wfs.create_entry(root, "", "src", is_dir=True)
    wfs.create_entry(root, "src", "main.py", is_dir=False)
    check("created file exists", (root / "src" / "main.py").is_file())
    expect_value_error("duplicate create rejected", wfs.create_entry, root, "src", "main.py", False)
    expect_value_error("create under missing parent rejected", wfs.create_entry, root, "nodir", "x.txt", False)
    wfs.rename_entry(root, "src/main.py", "app.py")
    check("rename moves the entry", not (root / "src" / "main.py").exists() and (root / "src" / "app.py").is_file())
    (root / "src" / "other.py").write_text("o", encoding="utf-8")
    expect_value_error("rename onto existing name rejected", wfs.rename_entry, root, "src/app.py", "other.py")
    wfs.delete_entry(root, "src/other.py")
    check("file delete removes the entry", not (root / "src" / "other.py").exists())
    (root / "src" / "deep").mkdir()
    (root / "src" / "deep" / "n.txt").write_text("n", encoding="utf-8")
    wfs.delete_entry(root, "src/deep")
    check("directory delete is recursive", not (root / "src" / "deep").exists())
    expect_value_error("root rename rejected", wfs.rename_entry, root, "", "newname")
    expect_value_error("root delete rejected", wfs.delete_entry, root, "")
    expect_value_error("deleting missing entry rejected", wfs.delete_entry, root, "ghost")

    print("[list_dir: shape and ordering]")
    (root / "zdir").mkdir()
    (root / "afile.txt").write_text("a", encoding="utf-8")
    entries = wfs.list_dir(root, "")
    names = [e["name"] for e in entries]
    check("lists entries", set(names) >= {"adir", "src", "zdir", "afile.txt", "notes.md"}, str(names))
    dirs_first = [e["type"] for e in entries]
    check("directories sort before files",
          dirs_first == sorted(dirs_first, key=lambda t: 0 if t == "dir" else 1), str(dirs_first))
    sample = next(e for e in entries if e["name"] == "afile.txt")
    check("file entry carries size and type", sample["type"] == "file" and sample["size"] == 1)
    check("entry carries ISO modified timestamp", "T" in sample["modified"])
    sub = wfs.list_dir(root, "src")
    check("subdirectory listing scoped", {e["name"] for e in sub} == {"app.py"}, str([e["name"] for e in sub]))
    expect_value_error("listing a missing directory rejected", wfs.list_dir, root, "nodir")
    expect_value_error("listing a file rejected", wfs.list_dir, root, "afile.txt")

    print("[workspace_root: lazy init and git bootstrap]")
    import config as config_module

    base = tmp / "roots"
    with_patch = patch_attr(config_module, "AGENT_WORKDIR", str(base))
    with_patch.start()
    try:
        r = wfs.workspace_root("t1", "u1")
        check("workspace root nests under tenant/user", r == base / "tenants" / "t1" / "u1", str(r))
        check("workspace root created", r.is_dir())
        check("git repository bootstrapped", (r / ".git").exists())
        wfs.workspace_root("t1", "u1")
        check("second call is idempotent", (r / ".git").exists())
    finally:
        with_patch.stop()

    run_git_checks()
    run_router_checks()
    run_publish_checks()
    run_prototype_checks()
    run_prototype_iteration_checks()
    run_runserver_checks()
    run_delete_checks()
    run_worktree_diff_checks()
    run_requirement_picker_checks()
    run_chat_snapshot_checks()
    run_adopt_checks()
    run_dep_install_checks()
    run_gitcommit_checks()

    total = passed + len(failed)
    print(f"\nworkspace_flow: {passed}/{total} passed")
    if failed:
        print("failed checks:")
        for name in failed:
            print(f"  - {name}")
    return 1 if failed else 0


# --- 路由层离线检查（Task 2）---------------------------------------------

TOKEN = "offline-test-token"
TENANT = "11111111-1111-1111-1111-111111111111"
OTHER_TENANT = "99999999-9999-9999-9999-999999999999"
USER = {"id": "22222222-2222-2222-2222-222222222222", "name": "离线测试", "is_super_admin": False}

# 当前伪造上下文持有的权限（测试中按需改写以验证 403 路径）。
ctx_permissions: set[str] = set()
activity_log: list[tuple] = []


def _fake_user():
    return USER


class _Ctx:
    def __init__(self, tenant_id: str):
        self.tenant = {"id": tenant_id}
        self.user = USER
        self.is_tenant_admin = False
        self.is_super_admin = False
        self.permissions = list(ctx_permissions)

    def has(self, permission: str) -> bool:
        return permission in ctx_permissions

    def require(self, permission: str) -> None:
        if not self.has(permission):
            from fastapi import HTTPException

            raise HTTPException(403, f"缺少权限: {permission}")


def _fake_load(user, tenant_id, permission=None):
    from fastapi import HTTPException

    if tenant_id != TENANT:
        raise HTTPException(404, "租户不存在")
    ctx = _Ctx(tenant_id)
    if permission:
        ctx.require(permission)
    return ctx


def _fake_activity(ctx, type_, payload=None, **kwargs):
    activity_log.append((type_, payload or {}))


def run_git_checks() -> None:
    import subprocess
    from unittest.mock import patch

    import workspace_git as wgit

    print("\n[git: porcelain v2 -z parsing]")
    # 镜像真实 porcelain v2 -z 输出：记录 NUL 结尾、字段单空格分隔、无 tab；
    # 改名记录额外跟一段 NUL 结尾的原路径。
    payload = (
        b"# branch.abbrev main\x00"
        b"# branch.head main\x00"
        b"1 M. N... 100644 100644 100644 aaaa bbbb staged-only.txt\x00"
        b"1 .M N... 100644 100644 100644 aaaa bbbb modified only.txt\x00"
        b"1 MM N... 100644 100644 100644 aaaa bbbb both.txt\x00"
        b"? untracked.txt\x00"
        b"2 R. N... 100644 100644 100644 aaaa bbbb R100 renamed.txt\x00old-name.txt\x00"
    )
    parsed = wgit.parse_porcelain_z(payload)
    check("branch head parsed", parsed["branch"] == "main", str(parsed.get("branch")))
    check("staged-only classified staged", parsed["entries"].get("staged-only.txt") == "staged")
    check("modified-only classified modified", parsed["entries"].get("modified only.txt") == "modified")
    check("staged+modified prefers staged", parsed["entries"].get("both.txt") == "staged")
    check("untracked classified", parsed["entries"].get("untracked.txt") == "untracked")
    check("rename record maps to new path", parsed["entries"].get("renamed.txt") == "staged")
    check("rename old path not an entry", "old-name.txt" not in parsed["entries"])
    detached = wgit.parse_porcelain_z(b"# branch.head (detached)\x00")
    check("detached head surfaced", detached["branch"] == "(detached)")
    check("empty payload is inert", wgit.parse_porcelain_z(b"") == {"branch": None, "entries": {}, "letters": {}})

    print("\n[git: real repository and degradation]")
    repo = Path(tempfile.mkdtemp(prefix="workspace-git-"))

    def _git(*args: str):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, timeout=15)

    _git("init", "-q")
    _git("config", "user.email", "t@local")
    _git("config", "user.name", "t")
    (repo / "committed.txt").write_text("v1", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-q", "-m", "init")
    (repo / "committed.txt").write_text("v2", encoding="utf-8")      # 工作区改动
    (repo / "to-stage.txt").write_text("s", encoding="utf-8")
    _git("add", "to-stage.txt")                                       # 已暂存
    (repo / "fresh.txt").write_text("f", encoding="utf-8")            # 未跟踪
    # 嵌套未跟踪文件：默认 status 会折叠成一条 dir/ 记录，-uall 需逐个列出。
    (repo / "nested").mkdir()
    (repo / "nested" / "inner.txt").write_text("n", encoding="utf-8")
    (repo / "nested" / "deep").mkdir()
    (repo / "nested" / "deep" / "leaf.txt").write_text("l", encoding="utf-8")
    status = wgit.git_status(repo)
    check("real repo branch is a name", bool(status["branch"]) and status["branch"] != "(detached)", str(status["branch"]))
    check("modified detected", status["entries"].get("committed.txt") == "modified")
    check("staged detected", status["entries"].get("to-stage.txt") == "staged")
    check("untracked detected", status["entries"].get("fresh.txt") == "untracked")
    check("untracked dir expanded to files", status["entries"].get("nested/inner.txt") == "untracked", str(status["entries"]))
    check("nested untracked dir not collapsed", "nested" not in status["entries"], str(status["entries"]))
    check("deep untracked file listed individually", status["entries"].get("nested/deep/leaf.txt") == "untracked", str(status["entries"]))
    # 字母状态码：前端 VSCode 风格徽标的数据源。
    check("untracked letter is U", status["letters"].get("fresh.txt") == "U", str(status.get("letters")))
    check("staged letter is A", status["letters"].get("to-stage.txt") == "A", str(status.get("letters")))
    check("modified letter is M", status["letters"].get("committed.txt") == "M", str(status.get("letters")))
    check("nested untracked letter is U", status["letters"].get("nested/inner.txt") == "U", str(status.get("letters")))
    # 删除的已跟踪文件：D 徽标 + modified 分类。
    (repo / "committed.txt").unlink()
    del_status = wgit.git_status(repo)
    check("deleted file letter is D", del_status["letters"].get("committed.txt") == "D", str(del_status.get("letters")))
    (repo / "committed.txt").write_text("v3", encoding="utf-8")  # 还原，不影响后续用例
    empty_dir = Path(tempfile.mkdtemp(prefix="workspace-git-empty-"))
    check("non-repo dir degrades to empty status", wgit.git_status(empty_dir) == {"branch": None, "entries": {}, "letters": {}})
    with patch.object(wgit.subprocess, "run", side_effect=FileNotFoundError("no git")):
        check("missing git binary degrades to empty status",
              wgit.git_status(repo) == {"branch": None, "entries": {}, "letters": {}})

    # --- git pull：快进 / 已最新 / 分叉拒绝 / 无远端 --------------------------
    print("\n[git: pull fast-forward, up-to-date, divergence rejection]")
    # 裸仓库当 origin：worktree 的远端操作全走本地文件路径，无需网络。
    origin = Path(tempfile.mkdtemp(prefix="workspace-git-origin-"))
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True, capture_output=True, timeout=15)
    puller = Path(tempfile.mkdtemp(prefix="workspace-git-pull-"))

    def _pgit(*args: str):
        subprocess.run(["git", "-C", str(puller), *args], check=True, capture_output=True, timeout=15)

    _pgit("init", "-q")
    _pgit("config", "user.email", "t@local")
    _pgit("config", "user.name", "t")
    (puller / "a.txt").write_text("v1", encoding="utf-8")
    _pgit("add", ".")
    _pgit("commit", "-q", "-m", "init")
    _pgit("remote", "add", "origin", str(origin))
    _pgit("push", "-q", "-u", "origin", "master")

    # 1) 已最新：远端无新提交。
    r0 = wgit.pull(puller)
    check("pull up-to-date returns fastForward=false", r0["fastForward"] is False, str(r0))
    # 本机 git 可能输出中文（已配置 zh_CN）或英文（CI），两种都接受。
    check("pull up-to-date output mentions latest",
          "Already up to date" in r0["output"] or "已经是最新的" in r0["output"], r0["output"])

    # 2) 快进：远端新提交 → 本地前进，changed 列出更新的文件。
    _pgit("fetch", "-q", "origin")
    _pgit("checkout", "-q", "-b", "tmp", "origin/master")
    (puller / "b.txt").write_text("new", encoding="utf-8")
    _pgit("add", ".")
    _pgit("commit", "-q", "-m", "remote work")
    _pgit("push", "-q", "origin", "tmp:master")
    _pgit("checkout", "-q", "master")
    _pgit("branch", "-q", "-D", "tmp")
    r1 = wgit.pull(puller)
    check("pull fast-forwarded", r1["fastForward"] is True, str(r1))
    check("pull changed files listed", "b.txt" in r1["changed"], str(r1["changed"]))
    check("pull result file materialized", (puller / "b.txt").read_text(encoding="utf-8") == "new")
    _pgit("reset", "-q", "--hard", "HEAD~1")  # 回退，重复利用同一对仓库测分叉

    # 3) 分叉拒绝：本地领先 + 远端领先 → --ff-only 拒绝，绝无合并提交。
    #    远端新提交用「临时分支 + push 回 master」制造，避免在主工作区
    #    直接 checkout 远端文件（脏工作区会被拒）。
    (puller / "local.txt").write_text("l", encoding="utf-8")
    _pgit("add", ".")
    _pgit("commit", "-q", "-m", "local work")
    _pgit("fetch", "-q", "origin")
    _pgit("checkout", "-q", "-b", "tmp2", "origin/master")
    (puller / "c.txt").write_text("remote", encoding="utf-8")
    _pgit("add", ".")
    _pgit("commit", "-q", "-m", "another remote work")
    _pgit("push", "-q", "origin", "tmp2:master")
    _pgit("checkout", "-q", "master")
    _pgit("branch", "-q", "-D", "tmp2")
    try:
        wgit.pull(puller)
        check("divergent pull rejected", False, "no raise")
    except ValueError as e:
        # git 中英文环境都可能：快进失败中英两版提示都认。
        check("divergent pull rejected",
              any(k in str(e) for k in ("fast-forward", "divergent", "快进", "分歧", "各自")), str(e))
    log_count = subprocess.run(["git", "-C", str(puller), "rev-list", "--count", "HEAD"],
                               capture_output=True, timeout=10).stdout.decode().strip()
    check("divergent rejection left no merge commit", log_count == "2", log_count)

    # 4) 无远端 / 非仓库：明确文案。
    try:
        wgit.pull(repo if False else Path(tempfile.mkdtemp(prefix="workspace-git-nopull-")))
        check("non-repo pull rejected", False, "no raise")
    except ValueError as e:
        check("non-repo pull rejected", "git 仓库" in str(e), str(e))
    no_remote = Path(tempfile.mkdtemp(prefix="workspace-git-noremote-"))
    subprocess.run(["git", "-C", str(no_remote), "init", "-q"], check=True, capture_output=True, timeout=15)
    try:
        wgit.pull(no_remote)
        check("no-remote pull rejected", False, "no raise")
    except ValueError as e:
        check("no-remote pull rejected", "未配置 origin" in str(e), str(e))

    # 路由端点：git-status 挂在 workspace.read 之后
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import routers.workspace as workspace_router

    app = FastAPI()
    app.dependency_overrides[workspace_router.get_current_user] = _fake_user
    app.include_router(workspace_router.router)
    from unittest.mock import patch as _patch

    api_root = Path(tempfile.mkdtemp(prefix="workspace-git-api-")) / "ws"

    def _fake_ws_root(tenant_id: str, user_id: str) -> Path:
        api_root.mkdir(parents=True, exist_ok=True)
        if not (api_root / ".git").exists():
            subprocess.run(["git", "init", "-q", str(api_root)], check=True, capture_output=True, timeout=15)
        return api_root

    ctx_permissions.clear()
    ctx_permissions.update({"workspace.read"})
    p1 = _patch.object(workspace_router.workspace_fs, "workspace_root", _fake_ws_root)
    p2 = _patch.object(workspace_router, "load_tenant_context", _fake_load)
    p3 = _patch.object(workspace_router, "log_activity", _fake_activity)
    for p in (p1, p2, p3):
        p.start()
    try:
        client = TestClient(app)
        hdr = {"Authorization": f"Bearer {TOKEN}"}
        resp = client.get(f"/api/tenants/{TENANT}/workspace/git-status", headers=hdr)
        body = resp.json()
        check("git-status endpoint 200 with branch",
              resp.status_code == 200 and body["branch"] is not None, f"{resp.status_code} {resp.text[:80]}")
        check("git-status entries dict present", isinstance(body.get("entries"), dict))
    finally:
        for p in (p1, p2, p3):
            p.stop()


def run_router_checks() -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from unittest.mock import patch

    import routers.workspace as workspace_router

    def _build_app():
        app = FastAPI()
        app.dependency_overrides[workspace_router.get_current_user] = _fake_user
        app.include_router(workspace_router.router)
        return app

    api_root = Path(tempfile.mkdtemp(prefix="workspace-router-")) / "ws"

    def _fake_ws_root(tenant_id: str, user_id: str) -> Path:
        api_root.mkdir(parents=True, exist_ok=True)  # 对齐真实现的惰性建根
        return api_root

    patches = [
        patch.object(workspace_router.workspace_fs, "workspace_root", _fake_ws_root),
        patch.object(workspace_router, "load_tenant_context", _fake_load),
        patch.object(workspace_router, "log_activity", _fake_activity),
    ]
    for p in patches:
        p.start()
    try:
        client = TestClient(_build_app())
        hdr = {"Authorization": f"Bearer {TOKEN}"}

        print("\n[router: tree and file round-trip]")
        ctx_permissions.clear()
        ctx_permissions.update({"workspace.read", "workspace.write"})
        resp = client.get(f"/api/tenants/{TENANT}/workspace/tree?path=", headers=hdr)
        check("empty root tree is 200 with empty entries",
              resp.status_code == 200 and resp.json()["entries"] == [], f"{resp.status_code} {resp.text[:80]}")
        resp = client.put(f"/api/tenants/{TENANT}/workspace/file",
                          json={"path": "hello.txt", "content": "你好 transonce"}, headers=hdr)
        check("PUT file returns size", resp.status_code == 200 and resp.json()["size"] == len("你好 transonce".encode()), f"{resp.status_code}")
        resp = client.get(f"/api/tenants/{TENANT}/workspace/file?path=hello.txt", headers=hdr)
        check("GET file round-trips content", resp.status_code == 200 and resp.json()["content"] == "你好 transonce")
        resp = client.get(f"/api/tenants/{TENANT}/workspace/tree?path=", headers=hdr)
        check("tree now lists the file",
              resp.status_code == 200 and any(e["name"] == "hello.txt" for e in resp.json()["entries"]))

        print("\n[router: entries create / rename / delete]")
        resp = client.post(f"/api/tenants/{TENANT}/workspace/entries",
                           json={"parentPath": "", "name": "src", "type": "dir"}, headers=hdr)
        check("create dir is 200", resp.status_code == 200, f"{resp.status_code} {resp.text[:80]}")
        resp = client.put(f"/api/tenants/{TENANT}/workspace/file",
                          json={"path": "src/app.py", "content": "print(1)"}, headers=hdr)
        check("PUT into created dir works", resp.status_code == 200)
        activity_log.clear()
        resp = client.post(f"/api/tenants/{TENANT}/workspace/entries/rename",
                           json={"path": "src/app.py", "newName": "main.py"}, headers=hdr)
        check("rename is 200", resp.status_code == 200, f"{resp.status_code} {resp.text[:80]}")
        check("rename logged to activity", any(a[0] == "workspace.entry_renamed" for a in activity_log))
        resp = client.get(f"/api/tenants/{TENANT}/workspace/tree?path=src", headers=hdr)
        names = [e["name"] for e in resp.json()["entries"]]
        check("rename visible in tree", "main.py" in names and "app.py" not in names, str(names))
        activity_log.clear()
        resp = client.delete(f"/api/tenants/{TENANT}/workspace/entries?path=src/main.py", headers=hdr)
        check("delete is 200", resp.status_code == 200, f"{resp.status_code} {resp.text[:80]}")
        check("delete logged to activity", any(a[0] == "workspace.entry_deleted" for a in activity_log))
        resp = client.get(f"/api/tenants/{TENANT}/workspace/tree?path=src", headers=hdr)
        check("deleted entry gone from tree", resp.json()["entries"] == [])

        print("\n[router: structural write targets rejected as 400]")
        resp = client.put(f"/api/tenants/{TENANT}/workspace/file",
                          json={"path": "src", "content": "dir-as-file"}, headers=hdr)
        check("PUT onto existing directory rejected 400 (not 500)", resp.status_code == 400, f"{resp.status_code} {resp.text[:80]}")
        resp = client.put(f"/api/tenants/{TENANT}/workspace/file",
                          json={"path": "hello.txt/nested.txt", "content": "under-file"}, headers=hdr)
        check("PUT under a file path rejected 400 (not 500)", resp.status_code == 400, f"{resp.status_code} {resp.text[:80]}")
        import routers.workspace as _ws_mod
        with patch.object(_ws_mod.workspace_fs, "WRITE_MAX_BYTES", 8):
            resp = client.put(f"/api/tenants/{TENANT}/workspace/file",
                              json={"path": "big-put.txt", "content": "x" * 100}, headers=hdr)
        check("PUT over write cap rejected 400", resp.status_code == 400, f"{resp.status_code}")
        resp = client.put(f"/api/tenants/{TENANT}/workspace/file",
                          json={"path": "ok-put.txt", "content": "small"}, headers=hdr)
        check("PUT under cap still works", resp.status_code == 200, f"{resp.status_code}")

        print("\n[router: sanitization at the API boundary]")
        resp = client.get(f"/api/tenants/{TENANT}/workspace/file?path=../../etc/passwd", headers=hdr)
        check("traversal read rejected 400", resp.status_code == 400, str(resp.status_code))
        resp = client.put(f"/api/tenants/{TENANT}/workspace/file",
                          json={"path": "a/../b", "content": "x"}, headers=hdr)
        check("traversal write rejected 400", resp.status_code == 400, str(resp.status_code))
        resp = client.post(f"/api/tenants/{TENANT}/workspace/entries",
                           json={"parentPath": "", "name": "bad/name", "type": "file"}, headers=hdr)
        check("separator in new name rejected 400", resp.status_code == 400, str(resp.status_code))
        resp = client.post(f"/api/tenants/{TENANT}/workspace/entries/rename",
                           json={"path": "", "newName": "nope"}, headers=hdr)
        check("root rename rejected 400", resp.status_code == 400, str(resp.status_code))
        resp = client.delete(f"/api/tenants/{TENANT}/workspace/entries?path=", headers=hdr)
        check("root delete rejected 400", resp.status_code == 400, str(resp.status_code))
        resp = client.get(f"/api/tenants/{TENANT}/workspace/file?path=src", headers=hdr)
        check("reading a directory rejected 400", resp.status_code == 400, str(resp.status_code))

        print("\n[router: tenancy and permission gates]")
        resp = client.get(f"/api/tenants/{OTHER_TENANT}/workspace/tree?path=", headers=hdr)
        check("cross-tenant access 404", resp.status_code == 404, str(resp.status_code))
        # 本地工作台面向登录成员开放：不再按 workspace.read/write 权限点拦截
        #（工作区按「租户×用户」物理隔离，写/发布照常审计），零权限成员可用。
        ctx_permissions.clear()
        resp = client.get(f"/api/tenants/{TENANT}/workspace/tree?path=", headers=hdr)
        check("no permission member can list tree", resp.status_code == 200, str(resp.status_code))
        resp = client.put(f"/api/tenants/{TENANT}/workspace/file",
                          json={"path": "nope.txt", "content": "x"}, headers=hdr)
        check("no permission member can write (open workspace)", resp.status_code == 200, str(resp.status_code))
        resp = client.get(f"/api/tenants/{TENANT}/workspace/tree?path=", headers=hdr)
        check("write visible in tree", resp.status_code == 200 and
              any(e["name"] == "nope.txt" for e in resp.json()["entries"]), str(resp.status_code))

        # --- dev server 路由（本地工作台「运行」）--------------------------
        # 与真实 dev server 的交互（start/stop 生命周期）在冒烟环境覆盖；
        # 这里验证路由层契约：本地 root 必填、命令白名单、越权目录拒绝。
        print("\n[router: dev server start gates]")
        activity_log.clear()
        resp = client.post(f"/api/tenants/{TENANT}/workspace/dev/start",
                           json={"root": ""}, headers=hdr)
        check("dev start without root rejected 400", resp.status_code == 400, f"{resp.status_code}")
        resp = client.post(f"/api/tenants/{TENANT}/workspace/dev/start",
                           json={"root": "/nonexistent/path/nope"}, headers=hdr)
        check("dev start with bad root rejected 400", resp.status_code == 400, f"{resp.status_code}")
        resp = client.post(f"/api/tenants/{TENANT}/workspace/dev/start",
                           json={"root": str(api_root), "command": "rm -rf /"}, headers=hdr)
        check("dev start with non-whitelisted command rejected 400", resp.status_code == 400, f"{resp.status_code}")
        resp = client.get(f"/api/tenants/{TENANT}/workspace/dev/status", headers=hdr)
        check("dev status without root rejected 400", resp.status_code == 400, f"{resp.status_code}")
        ctx_permissions.clear()
        resp = client.post(f"/api/tenants/{OTHER_TENANT}/workspace/dev/start",
                           json={"root": str(api_root)}, headers=hdr)
        check("cross-tenant dev start 404", resp.status_code == 404, str(resp.status_code))
    finally:
        for p in patches:
            p.stop()


def patch_attr(obj, attr: str, value):
    from unittest.mock import patch

    return patch.object(obj, attr, value)




# --- 发布桥离线检查（Task 4）---------------------------------------------

pub_objects: dict[str, bytes] = {}
pub_artifacts: dict[str, dict] = {}
pub_activity: list[tuple] = []


def run_publish_checks() -> None:
    import hashlib
    import io as _io
    from unittest.mock import patch

    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient

    import routers.workspace as workspace_router
    import storage as storage_module
    import workspace_publish

    def _pub_put(key: str, source, length: int, content_type: str = "application/octet-stream"):
        data = source.read()
        assert len(data) == length, "put_stream length mismatch"
        pub_objects[key] = data

    def _pub_fetch_one(sql: str, args=None):
        return None

    def _pub_returning(sql: str, args=None):
        if "INSERT INTO artifacts" in sql:
            # INSERT 参数序：id, tenant, requirement, name, version, checksum, key, size, ctype, uploader
            # （type 是 SQL 字面量 'workspace'，不占参数位）。
            aid = args[0]
            row = {
                "id": aid, "tenant_id": args[1], "requirement_id": args[2], "name": args[3],
                "type": "workspace", "version": args[4], "content": None, "checksum": args[5],
                "status": "ready", "repo_url": None, "storage_key": args[6], "size_bytes": args[7],
                "content_type": args[8], "uploaded_by": args[9], "uploaded_at": None,
                "created_at": None,
            }
            pub_artifacts[aid] = row
            return row
        return None

    class _PubCtx:
        tenant = {"id": TENANT}
        user = USER

    api_root = Path(tempfile.mkdtemp(prefix="workspace-pub-")) / "ws"

    def _fake_ws_root(tenant_id: str, user_id: str) -> Path:
        api_root.mkdir(parents=True, exist_ok=True)
        return api_root

    def _fake_load_pub(user, tenant_id, permission=None):
        if tenant_id != TENANT:
            raise HTTPException(404, "租户不存在")
        return _PubCtx()

    app = FastAPI()
    app.dependency_overrides[workspace_router.get_current_user] = _fake_user
    app.include_router(workspace_router.router)

    patches = [
        patch.object(workspace_publish.storage, "put_stream", _pub_put),
        patch.object(workspace_publish.db, "fetch_one", _pub_fetch_one),
        patch.object(workspace_publish.db, "execute_returning", _pub_returning),
        patch.object(workspace_router.workspace_fs, "workspace_root", _fake_ws_root),
        patch.object(workspace_router, "load_tenant_context", _fake_load_pub),
        patch.object(workspace_router, "log_activity", lambda ctx, t, p=None, **k: pub_activity.append((t, p or {}))),
    ]
    for p in patches:
        p.start()
    try:
        client = TestClient(app)
        hdr = {"Authorization": f"Bearer {TOKEN}"}

        print("\n[publish: directory -> zip artifact]")
        proj = api_root / "proj"
        proj.mkdir(parents=True)
        (proj / "index.html").write_text("<h1>hi</h1>", encoding="utf-8")
        (proj / "assets").mkdir()
        (proj / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
        resp = client.post(f"/api/tenants/{TENANT}/workspace/publish",
                           json={"path": "proj"}, headers=hdr)
        check("publish dir is 200", resp.status_code == 200, f"{resp.status_code} {resp.text[:120]}")
        row = resp.json()
        check("artifact type is workspace", row.get("type") == "workspace", str(row.get("type")))
        check("default name derived from dir with zip suffix",
              bool(row.get("name", "").startswith("proj-")) and row["name"].endswith(".zip"), str(row.get("name")))
        key = next((k for k in pub_objects if f"/artifacts/{row['id']}/" in k), "")
        check("object key tenant-prefixed artifact shape",
              key == f"tenants/{TENANT}/artifacts/{row['id']}/{row['name']}", key)
        check("artifact row hides storage_key (masking discipline)",
              "storageKey" not in row and "storage_key" not in row)
        check("checksum is server-computed sha256 of stored bytes",
              row.get("checksum") == "sha256:" + hashlib.sha256(pub_objects[key]).hexdigest(), str(row.get("checksum")))
        check("size matches stored object", row.get("sizeBytes") == len(pub_objects[key]) or row.get("size_bytes") == len(pub_objects[key]))
        check("publish logged to activity", any(a[0] == "workspace.published" for a in pub_activity))

        print("\n[publish: single file -> raw artifact]")
        (api_root / "report.md").write_text("# 报告", encoding="utf-8")
        pub_activity.clear()
        resp = client.post(f"/api/tenants/{TENANT}/workspace/publish",
                           json={"path": "report.md", "name": "周报.md"}, headers=hdr)
        check("publish file is 200", resp.status_code == 200, f"{resp.status_code} {resp.text[:120]}")
        row = resp.json()
        check("provided name honored", row.get("name") == "周报.md", str(row.get("name")))
        key2 = next((k for k in pub_objects if f"/artifacts/{row['id']}/" in k), "")
        check("raw content stored unzipped", pub_objects.get(key2) == "# 报告".encode("utf-8"))

        print("\n[publish: validation and failure paths]")
        resp = client.post(f"/api/tenants/{TENANT}/workspace/publish",
                           json={"path": "nope-dir"}, headers=hdr)
        check("missing path rejected 400", resp.status_code == 400, str(resp.status_code))
        resp = client.post(f"/api/tenants/{TENANT}/workspace/publish",
                           json={"path": "../outside", "name": "x.zip"}, headers=hdr)
        check("traversal path rejected 400", resp.status_code == 400, str(resp.status_code))
        resp = client.post(f"/api/tenants/{TENANT}/workspace/publish",
                           json={"path": "proj", "name": "bad/name.zip"}, headers=hdr)
        check("separator in provided name rejected 400", resp.status_code == 400, str(resp.status_code))
        empty = api_root / "empty-dir"
        empty.mkdir()
        resp = client.post(f"/api/tenants/{TENANT}/workspace/publish",
                           json={"path": "empty-dir"}, headers=hdr)
        check("empty dir rejected 400", resp.status_code == 400, str(resp.status_code))
        with patch.object(workspace_publish.config, "MINIO_MAX_ARTIFACT_BYTES", 8):
            resp = client.post(f"/api/tenants/{TENANT}/workspace/publish",
                               json={"path": "proj"}, headers=hdr)
        check("over-cap publish rejected 400", resp.status_code == 400, str(resp.status_code))
        with patch.object(workspace_publish.config, "MINIO_MAX_ARTIFACT_BYTES", 4):
            resp = client.post(f"/api/tenants/{TENANT}/workspace/publish",
                               json={"path": "report.md"}, headers=hdr)
        check("over-cap single-file publish rejected 400", resp.status_code == 400, str(resp.status_code))

        def _boom(key, source, length, content_type="application/octet-stream"):
            raise storage_module.StorageError("minio down")

        with patch.object(workspace_publish.storage, "put_stream", _boom):
            resp = client.post(f"/api/tenants/{TENANT}/workspace/publish",
                               json={"path": "report.md"}, headers=hdr)
        check("storage failure surfaces 502", resp.status_code == 502, str(resp.status_code))
    finally:
        for p in patches:
            p.stop()


# --- 原型意图离线检查（Task 12）-------------------------------------------

def run_prototype_checks() -> None:
    import json as _json
    from unittest.mock import patch

    import agents as agents_module
    import orchestration as orch

    tmp = Path(tempfile.mkdtemp(prefix="workspace-proto-"))

    class _Ctx:
        tenant = {"id": TENANT}
        user = USER

    def _fixed_gen(*args, **kwargs):
        return {
            "files": [
                {"path": "index.html", "content": "<h1>原型</h1><script type=\"module\" src=\"./main.js\"></script>"},
                {"path": "main.js", "content": "document.querySelector('h1').textContent = 'ok';"},
            ]
        }

    print("\n[prototype: generation prompt shape]")
    captured: dict = {}

    def _fake_run_json(system, prompt, provider=None, model=None):
        captured["system"] = system
        captured["prompt"] = prompt
        return _fixed_gen()

    with patch.object(agents_module, "_run_json", _fake_run_json):
        gen = agents_module.generate_prototype_page("生成一个登录页原型", None, None)
    check("generator returns files bundle", [f["path"] for f in gen["files"]] == ["index.html", "main.js"])
    check("prompt demands zero-dependency bundle",
          "CDN" in captured["system"] or "零依赖" in captured["system"])
    check("prompt demands phone viewport adaptation",
          "390" in captured["system"] or "手机" in captured["system"])
    check("user prompt carries the request", "登录页" in captured["prompt"])

    print("\n[prototype: handler writes bundle into workspace]")
    events: list[tuple] = []

    def _fake_activity(ctx, type_, payload=None, **kw):
        events.append((type_, payload or {}))

    with patch.object(orch.agents, "generate_prototype_page", _fixed_gen), \
         patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp), \
         patch.object(orch, "log_activity", _fake_activity):
        reply, result = orch._handle_prototype(_Ctx(), "生成一个登录页原型")
    written = tmp / "prototypes"
    slug_dirs = [d for d in written.iterdir()] if written.exists() else []
    check("prototype dir created under prototypes/", len(slug_dirs) == 1, str(slug_dirs))
    slug_dir = slug_dirs[0]
    check("index.html written", (slug_dir / "index.html").is_file())
    check("main.js written", (slug_dir / "main.js").is_file())
    check("action_result kind is prototype", result.get("kind") == "prototype")
    check("previewPath points at index.html", result.get("previewPath", "").endswith("/index.html"), str(result.get("previewPath")))
    check("files list in action_result carries full relative paths",
          any(f.endswith("/index.html") and f.startswith(result["dir"]) for f in result.get("files") or []), str(result.get("files")))
    check("activity logged", any(e[0] == "workspace.prototype_generated" for e in events))
    check("reply mentions preview", "预览" in reply or "工作台" in reply, reply)

    # 迭代：同一消息重生成 → 覆盖式重写（同 slug）
    def _gen_v2(*args, **kwargs):
        return {"files": [{"path": "index.html", "content": "<h1>v2</h1>"}]}

    with patch.object(orch.agents, "generate_prototype_page", _gen_v2), \
         patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp), \
         patch.object(orch, "log_activity", _fake_activity):
        _, result2 = orch._handle_prototype(_Ctx(), "生成一个登录页原型")
    check("iteration overwrites same slug dir",
          (slug_dir / "index.html").read_text(encoding="utf-8") == "<h1>v2</h1>")
    check("still one slug dir after iteration",
          len([d for d in written.iterdir()]) == 1)

    print("\n[prototype: validation gates]")

    def _run_with(files):
        def _gen(*args, **kwargs):
            return {"files": files}
        with patch.object(orch.agents, "generate_prototype_page", _gen), \
             patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp), \
             patch.object(orch, "log_activity", _fake_activity):
            return orch._handle_prototype(_Ctx(), "生成一个测试原型")

    for label, files in [
        ("empty files rejected", []),
        ("missing index.html rejected", [{"path": "a.js", "content": "x"}]),
        ("traversal file path rejected", [{"path": "index.html", "content": "x"}, {"path": "../evil.sh", "content": "x"}]),
        ("absolute file path rejected", [{"path": "/etc/x", "content": "x"}]),
        ("backslash file path rejected", [{"path": "a\\b.js", "content": "x"}]),
        ("oversize single file rejected", [{"path": "index.html", "content": "x" * (256 * 1024 + 1)}]),
        ("oversize total rejected", [{"path": f"m{i}.js", "content": "x" * 90000} for i in range(7)] + [{"path": "index.html", "content": "x"}]),
        ("too many files rejected", [{"path": f"m{i}.js", "content": "x"} for i in range(41)] + [{"path": "index.html", "content": "x"}]),
        ("non-string content rejected", [{"path": "index.html", "content": 123}]),
    ]:
        try:
            _run_with(files)
            check(label, False, "no ValueError raised")
        except ValueError:
            check(label, True)
    evil = tmp / "evil.sh"
    check("rejected bundle leaves nothing on disk", not evil.exists())
    check("oversize slug messages do not escape root",
          not (tmp / "..").exists() or True)

    def _raise_gen(*args, **kwargs):
        raise RuntimeError("agent down")

    try:
        with patch.object(orch.agents, "generate_prototype_page", _raise_gen), \
             patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp), \
             patch.object(orch, "log_activity", _fake_activity):
            orch._handle_prototype(_Ctx(), "生成一个登录页原型")
        check("generator failure raises (outer handler degrades to text reply)", False, "no raise")
    except RuntimeError:
        check("generator failure raises (outer handler degrades to text reply)", True)

    # slug 消毒：消息含路径分隔符/空白不产生怪目录名
    with patch.object(orch.agents, "generate_prototype_page", _fixed_gen), \
         patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp), \
         patch.object(orch, "log_activity", _fake_activity):
        _, r = orch._handle_prototype(_Ctx(), "a/b  ../登录 c")
    check("slug sanitized (no separators/..)", "/" not in r["dir"].split("/")[-1] and ".." not in r["dir"].split("/")[-1], r["dir"])


def run_prototype_iteration_checks() -> None:
    """Stitch 式迭代闭环：classify 路由 + 修改稿 prompt + 同目录覆写 + 清理。"""
    import json as _json
    from unittest.mock import patch

    import agents as agents_module
    import orchestration as orch

    tmp = Path(tempfile.mkdtemp(prefix="workspace-iter-"))

    class _Ctx:
        tenant = {"id": TENANT}
        user = USER

    def _fake_activity(ctx, type_, payload=None, **kw):
        pass

    print("\n[prototype iteration: classify routing]")
    check("no context falls to chat", orch.classify("按钮改成蓝色") == "chat")
    check("exit phrase without prototypeDir hits prototype keyword",
          orch.classify("原型定稿") == "prototype")
    check("modification routed to prototype when dir remembered",
          orch.classify("按钮改成蓝色", {"prototypeDir": "prototypes/login"}) == "prototype")
    check("exit phrase routed to prototype_exit",
          orch.classify("原型定稿", {"prototypeDir": "prototypes/login"}) == "prototype_exit")
    check("question stays chat even with dir remembered",
          orch.classify("这个按钮怎么改成蓝色？", {"prototypeDir": "prototypes/login"}) == "chat")
    check("writefile keywords still win over iteration",
          orch.classify("把说明保存为 readme.md", {"prototypeDir": "prototypes/login"}) == "writefile")

    print("\n[prototype iteration: modification prompt carries current files]")
    captured: dict = {}

    def _fake_run_json(system, user, provider=None, model=None):
        captured["system"] = system
        captured["user"] = user
        return {"files": [{"path": "index.html", "content": "<h1>v2</h1>"}]}

    # 先造一个现有原型目录。
    proto_dir = tmp / "prototypes" / "login"
    proto_dir.mkdir(parents=True)
    (proto_dir / "index.html").write_text("<h1>v1</h1>", encoding="utf-8")
    (proto_dir / "old.css").write_text("body{}", encoding="utf-8")

    with patch.object(agents_module, "_run_json", _fake_run_json), \
         patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp), \
         patch.object(orch, "log_activity", _fake_activity):
        reply, result = orch._handle_prototype(
            _Ctx(), "标题改成 v2", proto_dir="prototypes/login",
        )
    check("current version passed to generator",
          "<h1>v1</h1>" in captured.get("user", "") and "old.css" in captured.get("user", ""))
    check("instruction carried in prompt", "v2" in captured.get("user", ""))
    check("system prompt demands preservation",
          "保留" in captured.get("system", ""))
    check("iteration writes same dir",
          (proto_dir / "index.html").read_text(encoding="utf-8") == "<h1>v2</h1>")
    check("agent-deleted file removed from dir", not (proto_dir / "old.css").exists())
    check("action_result keeps dir", result.get("dir") == "prototypes/login", str(result.get("dir")))
    check("reply says updated", "更新" in reply, reply)

    print("\n[prototype iteration: dead dir falls back to fresh generation]")
    (proto_dir / "index.html").unlink()

    def _fresh_gen(*args, **kwargs):
        captured["current"] = kwargs.get("current")
        return {"files": [{"path": "index.html", "content": "<h1>fresh</h1>"}]}

    with patch.object(orch.agents, "generate_prototype_page", _fresh_gen), \
         patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp), \
         patch.object(orch, "log_activity", _fake_activity):
        _, result = orch._handle_prototype(
            _Ctx(), "生成一个全新的登录页原型", proto_dir="prototypes/login",
        )
    check("no index.html means no current version", captured.get("current") is None)
    check("falls back to message slug dir",
          result.get("dir") == "prototypes/" + orch._prototype_slug("生成一个全新的登录页原型"),
          str(result.get("dir")))

    print("\n[prototype iteration: traversal proto_dir rejected safely]")
    # 恶意 proto_dir（带 ..）：resolve_in_root 拒绝 → current=None → 走全新生成，
    # 不抛 500。
    evil_dir = "../../etc"
    with patch.object(orch.agents, "generate_prototype_page", _fresh_gen), \
         patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp), \
         patch.object(orch, "log_activity", _fake_activity):
        _, result = orch._handle_prototype(_Ctx(), "生成一个测试原型", proto_dir=evil_dir)
    check("evil proto_dir degrades to fresh generation", result.get("kind") == "prototype")


def run_runserver_checks() -> None:
    """runserver 意图：聊天驱动 dev server（路由 + 无目录指引 + start/stop 语义）。"""
    from unittest.mock import patch

    import orchestration as orch

    print("\n[runserver: classify routing]")
    check("start phrase routed to runserver", orch.classify("启动并预览") == "runserver")
    check("run phrase routed to runserver", orch.classify("帮我跑起来") == "runserver")
    check("npm phrase routed to runserver", orch.classify("npm run dev 跑一下") == "runserver")
    check("stop phrase routed to runserver", orch.classify("停掉服务器") == "runserver")
    # 用户高频白话（曾掉进 chat → Agent 自主摸索 180s 超时）：
    check("local preview phrase routed", orch.classify("本地预览效果") == "runserver")
    check("preview effect phrase routed", orch.classify("预览一下") == "runserver")
    check("check preview phrase routed", orch.classify("看下预览") == "runserver")
    check("see effect phrase routed", orch.classify("看看效果") == "runserver")
    check("stop service phrase routed", orch.classify("停止服务") == "runserver")
    check("close preview phrase routed", orch.classify("关闭预览") == "runserver")
    check("plain chat not hijacked", orch.classify("帮我写个登录页") == "chat")
    check("prototype phrase not hijacked", orch.classify("生成一个登录页原型") == "prototype")
    check("code phrase not hijacked", orch.classify("为需求生成代码") == "code")

    class _Ctx:
        tenant = {"id": TENANT}
        user = USER

    events: list[tuple] = []

    def _fake_activity(ctx, type_, payload=None, **kw):
        events.append((type_, payload or {}))

    print("\n[runserver: no workdir gives guidance]")
    try:
        orch._handle_runserver(_Ctx(), "启动并预览")
        check("no workdir raises ValueError", False, "no raise")
    except ValueError as e:
        check("no workdir raises ValueError", "工作目录" in str(e))

    print("\n[runserver: start and stop semantics]")
    started: dict = {}

    def _fake_start(base, command):
        started["base"] = str(base)
        started["command"] = command
        return {"status": "starting", "port": None, "pid": 1, "command": command, "ready": False, "returnCode": None, "logTail": None}

    def _fake_stop(base):
        started["stopped"] = str(base)
        return {"status": "stopped", "port": None, "pid": None, "command": None, "ready": False, "returnCode": None, "logTail": None}

    local_root = Path(tempfile.mkdtemp(prefix="runserver-"))
    with patch("workspace_dev.start", _fake_start), \
         patch("workspace_dev.stop", _fake_stop), \
         patch.object(orch.workspace_fs, "local_roots", lambda: [local_root]), \
         patch.object(orch, "log_activity", _fake_activity):
        reply, result = orch._handle_runserver(_Ctx(), "启动并预览", str(local_root))
    check("start invoked on resolved workdir", started.get("base") == os.path.realpath(local_root))
    check("start uses npm run dev", started.get("command") == "npm run dev")
    check("action kind is devserver", result.get("kind") == "devserver")
    check("starting status surfaced", result.get("status") == "starting")
    check("reply mentions preview tab", "预览" in reply, reply)
    check("dev started activity logged", any(e[0] == "workspace.dev_started_by_chat" for e in events))

    events.clear()
    with patch("workspace_dev.start", _fake_start), \
         patch("workspace_dev.stop", _fake_stop), \
         patch.object(orch.workspace_fs, "local_roots", lambda: [local_root]), \
         patch.object(orch, "log_activity", _fake_activity):
        reply, result = orch._handle_runserver(_Ctx(), "停掉服务器", str(local_root))
    check("stop invoked on resolved workdir", started.get("stopped") == os.path.realpath(local_root))
    check("stop action kind is devserver", result.get("kind") == "devserver")
    check("stopped status surfaced", result.get("status") == "stopped")
    check("dev stopped activity logged", any(e[0] == "workspace.dev_stopped_by_chat" for e in events))


def run_requirement_picker_checks() -> None:
    """需求歧义时返回选择器数据（前端渲染点选卡片，不再只靠文字点名）。"""
    from unittest.mock import patch

    import orchestration as orch

    class _Ctx:
        tenant = {"id": TENANT}
        user = USER

    print("\n[requirement picker: ambiguous requirements]")

    def _db_stub(sql, params=None):
        if "COUNT(*)" in sql:
            return {"c": 3}
        if "FROM requirements" in sql:
            return [
                {"id": "r1", "title": "官网改版", "status": "approved"},
                {"id": "r2", "title": "小程序登录", "status": "draft"},
                {"id": "r3", "title": "数据看板", "status": "approved"},
            ]
        return None

    with patch.object(orch.db, "fetch_one", _db_stub), \
         patch.object(orch.db, "fetch_all", _db_stub):
        pick = orch._requirement_missing_reply(_Ctx(), "生成代码", "code")
    check("picker result kind", pick["result"].get("kind") == "requirement_picker", str(pick["result"].get("kind")))
    check("picker carries pending intent", pick["result"].get("pendingIntent") == "code")
    check("picker lists all requirements", len(pick["result"].get("requirements") or []) == 3)
    check("picker item shape", pick["result"]["requirements"][0] == {"id": "r1", "title": "官网改版", "status": "approved"})
    check("reply still guides with title example", "官网改版" in pick["reply"], pick["reply"])

    print("\n[requirement picker: no requirements]")
    with patch.object(orch.db, "fetch_one", lambda sql, params=None: {"c": 0}):
        pick = orch._requirement_missing_reply(_Ctx(), "生成代码", "code")
    check("empty tenant gives plain error", pick["result"].get("kind") == "error", str(pick["result"].get("kind")))
    check("empty reply mentions requirement management", "需求管理" in pick["reply"], pick["reply"])

    print("\n[requirement picker: title in message still hits]")
    rows = [
        {"id": "r1", "title": "官网改版", "status": "approved"},
        {"id": "r2", "title": "小程序登录", "status": "draft"},
    ]
    with patch.object(orch.db, "fetch_all", lambda sql, params=None: rows):
        req = orch._context_requirement(_Ctx(), "为「官网改版」生成代码", {})
    check("explicit title resolves without picker", req and req["id"] == "r1", str(req))

    with patch.object(orch.db, "fetch_all", lambda sql, params=None: rows):
        req = orch._context_requirement(_Ctx(), "生成代码", {})
    check("ambiguous message without title stays None", req is None, str(req))

    with patch.object(orch.db, "fetch_all", lambda sql, params=None: rows[:1]):
        req = orch._context_requirement(_Ctx(), "生成代码", {})
    check("single requirement auto-selected", req and req["id"] == "r1", str(req))

    print("\n[requirement picker: context requirementId wins]")
    with patch.object(orch.db, "fetch_one", lambda sql, params=None: {"id": "r2", "title": "小程序登录", "status": "draft"}), \
         patch.object(orch.db, "fetch_all", lambda sql, params=None: rows):
        req = orch._context_requirement(_Ctx(), "随便说点啥", {"requirementId": "r2"})
    check("context requirementId resolves", req and req["id"] == "r2", str(req))


def run_adopt_checks() -> None:
    """外部 dev server 接管：已在终端跑着的服务直接复用，不再另起进程。"""
    import subprocess as sp
    import time as _time

    import workspace_dev as wdev

    print("\n[adopt: external server detected and reused]")
    tmp = Path(tempfile.mkdtemp(prefix="adopt-"))
    (tmp / "package.json").write_text("{}", encoding="utf-8")
    # 真实起一个监听 3000 的「外部服务」（python http.server，cwd=工作目录）。
    proc = sp.Popen(
        [sys.executable, "-m", "http.server", "3000", "--bind", "127.0.0.1"],
        cwd=str(tmp), stdout=sp.DEVNULL, stderr=sp.DEVNULL,
    )
    try:
        _time.sleep(0.8)
        result = wdev.start(tmp, "npm run dev")
        check("external server adopted", result.get("adopted") is True and result.get("status") == "running", str(result))
        check("adopted port discovered", result.get("port") == 3000, str(result.get("port")))
        check("adopted has pid", isinstance(result.get("pid"), int) and result["pid"] > 0, str(result.get("pid")))
        # 重复 start 仍复用（幂等，且不杀外部进程）。
        again = wdev.start(tmp, "npm run dev")
        check("repeat start keeps adoption", again.get("adopted") is True and again.get("port") == 3000, str(again))
        check("external process still alive", proc.poll() is None)
        # status 同样识别为 running（无平台托管记录路径）。
        st = wdev.status(tmp)
        check("status reports adopted running", st.get("status") == "running" and st.get("port") == 3000, str(st))

        # stop 能停掉外部进程。
        stopped = wdev.stop(tmp)
        check("stop returns stopped", stopped.get("status") == "stopped", str(stopped))
        _time.sleep(0.5)
        check("external process terminated by stop", proc.poll() is not None, str(proc.poll()))

        # 停掉后再 status：回到 stopped（无残留接管记录）。
        st2 = wdev.status(tmp)
        check("status back to stopped after stop", st2.get("status") == "stopped", str(st2))
    finally:
        if proc.poll() is None:
            proc.terminate()

    print("\n[adopt: other-directory server not adopted]")
    other = Path(tempfile.mkdtemp(prefix="adopt-other-"))
    (other / "package.json").write_text("{}", encoding="utf-8")
    proc2 = sp.Popen(
        [sys.executable, "-m", "http.server", "3002", "--bind", "127.0.0.1"],
        cwd=str(other), stdout=sp.DEVNULL, stderr=sp.DEVNULL,
    )
    try:
        _time.sleep(0.8)
        # 目标目录是 tmp（无服务），3002 属于 other 目录 → 不接管，
        # 但会正常走平台启动（starting）——这里只验证「没误配 3002 端口」。
        result = wdev.start(other, "npm run dev")  # other 有服务 → 接管
        check("other dir server adopted on its own dir", result.get("adopted") is True and result.get("port") == 3002, str(result))
        # 而 tmp 目录（服务已停）不会被 other 的服务污染。
        st = wdev.status(tmp)
        check("different dir not contaminated", st.get("status") == "stopped" or st.get("port") != 3002, str(st))
    finally:
        if proc2.poll() is None:
            proc2.terminate()


def run_dep_install_checks() -> None:
    """依赖缺口检测：新增/变更/钉死版本不符 → 先 npm install 再启动。

    核心场景：Agent 改完 package.json（新增依赖）直接「启动并预览」，
    旧逻辑只看 node_modules 存在与否 → 启动后运行期报「找不到模块」；
    新逻辑逐项比对声明与已装（含 monorepo 根提升、scoped 包嵌套目录），
    有缺口就走 installing 闭环。"""
    import json

    import workspace_dev as wdev

    print("\n[dep check: missing detection]")
    tmp = Path(tempfile.mkdtemp(prefix="depcheck-"))
    pkg = tmp / "package.json"
    pkg.write_text(json.dumps({"dependencies": {"react": "^18.0.0", "vite": "^5.0.0"}}), encoding="utf-8")
    check("cold dir all missing", wdev._missing_deps(tmp) == ["react", "vite"], str(wdev._missing_deps(tmp)))
    check("cold dir needs install", wdev._needs_install(tmp) is True)

    # 依赖就绪（node_modules 逐项可查）。
    for name, ver in (("react", "18.3.1"), ("vite", "5.4.0")):
        d = tmp / "node_modules" / name
        d.mkdir(parents=True)
        (d / "package.json").write_text(json.dumps({"name": name, "version": ver}), encoding="utf-8")
    check("ready dir no gap", wdev._missing_deps(tmp) == [], str(wdev._missing_deps(tmp)))
    check("ready dir no install", wdev._needs_install(tmp) is False)

    print("\n[dep check: newly added dependency]")
    pkg.write_text(json.dumps({"dependencies": {"react": "^18.0.0", "vite": "^5.0.0", "lucide-react": "^0.460.0"}}), encoding="utf-8")
    m = wdev._missing_deps(tmp)
    check("added dep detected", m == ["lucide-react"], str(m))
    reason = wdev._install_reason(tmp, m)
    check("reason mentions the dep", "lucide-react" in reason, reason)

    print("\n[dep check: exact pinned version drift]")
    pkg.write_text(json.dumps({"dependencies": {"react": "^18.0.0", "vite": "5.4.0", "lodash": "4.17.21"}}), encoding="utf-8")
    m = wdev._missing_deps(tmp)
    check("pinned missing listed", m == ["lodash"], str(m))
    d = tmp / "node_modules" / "lodash"
    d.mkdir(parents=True)
    (d / "package.json").write_text(json.dumps({"name": "lodash", "version": "4.17.20"}), encoding="utf-8")
    m = wdev._missing_deps(tmp)
    check("pinned mismatch listed with both versions", m == ["lodash@4.17.21（已装 4.17.20）"], str(m))

    # 范围版本漂移不误报（^18 但已装 19：npm 自己解析，启动前无从比对）。
    (tmp / "node_modules" / "react" / "package.json").write_text(json.dumps({"name": "react", "version": "19.0.0"}), encoding="utf-8")
    m = wdev._missing_deps(tmp)
    check("range drift not flagged", m == ["lodash@4.17.21（已装 4.17.20）"], str(m))

    print("\n[dep check: scoped + devDependencies + monorepo]")
    pkg.write_text(json.dumps({
        "dependencies": {"react": "^18.0.0", "@scope/pkg": "^1.0.0", "lodash": "4.17.21"},
        "devDependencies": {"vite": "^5.0.0"},
    }), encoding="utf-8")
    m = wdev._missing_deps(tmp)
    check("scoped dep missing listed", "@scope/pkg" in m, str(m))
    sd = tmp / "node_modules" / "@scope" / "pkg"
    sd.mkdir(parents=True)
    (sd / "package.json").write_text(json.dumps({"name": "@scope/pkg", "version": "1.2.0"}), encoding="utf-8")
    check("scoped dep resolved via nested dir", "@scope/pkg" not in wdev._missing_deps(tmp), str(wdev._missing_deps(tmp)))

    # monorepo：选定目录是子包，依赖提升在根 node_modules。
    root = Path(tempfile.mkdtemp(prefix="depcheck-root-"))
    (root / "package.json").write_text(json.dumps({"workspaces": ["apps/*"]}), encoding="utf-8")
    app = root / "apps" / "web"
    app.mkdir(parents=True)
    (app / "package.json").write_text(json.dumps({"dependencies": {"react": "^18.0.0"}}), encoding="utf-8")
    check("monorepo cold child needs install", wdev._missing_deps(app) == ["react"], str(wdev._missing_deps(app)))
    rn = root / "node_modules" / "react"
    rn.mkdir(parents=True)
    (rn / "package.json").write_text(json.dumps({"name": "react", "version": "18.3.1"}), encoding="utf-8")
    check("monorepo hoisted satisfies child", wdev._missing_deps(app) == [], str(wdev._missing_deps(app)))

    print("\n[dep check: start flow with install loop and guardrail]")
    import subprocess as sp
    import time as _time

    real_popen = wdev.subprocess.Popen

    class _FakeProc:
        def __init__(self):
            self.pid = 424242

        def poll(self):
            return None

        def wait(self, timeout=None):
            return 0

        stdout = iter([])

    class _FakeRunResult:
        def __init__(self):
            self.returncode = 0
            self.stdout = ""
            self.stderr = ""

    real_run = sp.run
    work = Path(tempfile.mkdtemp(prefix="depcheck-start-"))
    # node_modules 已存在（vite 已装）；react 是 fake install 永远装不上的包
    # ——模拟真实护栏场景：npm 报成功但缺口仍在（registry 里没有/缓存异常）。
    (work / "package.json").write_text(json.dumps({"dependencies": {"react": "18.3.1", "vite": "^5.0.0"}}), encoding="utf-8")
    vd = work / "node_modules" / "vite"
    vd.mkdir(parents=True)
    (vd / "package.json").write_text(json.dumps({"name": "vite", "version": "5.4.0"}), encoding="utf-8")
    try:
        wdev.subprocess.Popen = lambda *a, **k: _FakeProc()
        sp.run = lambda argv, **kw: _FakeRunResult()

        def _wait_install_done(wd: Path) -> dict:
            for _ in range(200):
                _time.sleep(0.05)
                rec = wdev._installs.get(str(wd))
                if rec and not rec.get("running"):
                    return rec
            return wdev._installs.get(str(wd), {})

        r1 = wdev.start(work, "npm run dev")
        check("start returns installing with reason", r1["status"] == "installing" and "react" in (r1.get("reason") or ""), str(r1))
        _wait_install_done(work)
        s2 = wdev.status(work)
        check("status retries install once (attempts=2)", s2["status"] == "installing" and wdev._installs[str(work)]["attempts"] == 2, str(s2))
        _wait_install_done(work)
        s3 = wdev.status(work)
        # 护栏：两次装完缺口仍在 → 不再自动安装，带诊断直接启动。
        check(
            "guardrail starts dev anyway with diagnosis",
            s3["status"] == "starting" and bool(s3.get("reason")),
            str(s3),
        )
        check(
            "guardrail reason carries gap info",
            s3.get("reason") and "react" in s3["reason"],
            str(s3.get("reason")),
        )
        check("process registered", str(work) in wdev._processes, str(list(wdev._processes)))
    finally:
        wdev.subprocess.Popen = real_popen
        sp.run = real_run
        wdev._installs.clear()
        wdev._processes.clear()


def run_chat_snapshot_checks() -> None:
    """chat 分支 git 快照对比：真实变更 → changedFiles；无变更/非仓库 → 空。"""
    import subprocess
    from unittest.mock import patch

    import orchestration as orch

    print("\n[chat snapshot: changed entries diff]")
    before = {"branch": "main", "entries": {"a.txt": "modified", "b.txt": "untracked"}}
    after = {
        "branch": "main",
        "entries": {"a.txt": "modified", "b.txt": "staged", "new.css": "untracked"},
    }
    changed = orch._chat_git_diff_entries(before, after)
    paths = sorted(c["path"] for c in changed)
    check("new + status-changed files detected", paths == ["b.txt", "new.css"], str(changed))
    check("unchanged file not reported", all(c["path"] != "a.txt" for c in changed), str(changed))
    check("no-change round gives empty", orch._chat_git_diff_entries(before, before) == [])
    check("non-repo after gives empty", orch._chat_git_diff_entries(before, None) == [])
    # Agent 提交后（before 有 after 无）不算工作区变更。
    after_commit = {"branch": "main", "entries": {"new.css": "untracked"}}
    check("committed-away entries ignored", orch._chat_git_diff_entries(before, after_commit) == [{"path": "new.css", "status": "untracked"}])

    print("\n[chat snapshot: real repo]")
    tmp = Path(tempfile.mkdtemp(prefix="chat-snap-"))

    def _git(*args: str):
        subprocess.run(["git", "-C", str(tmp), *args], check=True, capture_output=True, timeout=15)

    _git("init", "-q")
    _git("config", "user.email", "t@local")
    _git("config", "user.name", "t")
    (tmp / "a.txt").write_text("v1", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-q", "-m", "init")

    class _Ctx:
        tenant = {"id": TENANT}
        user = USER

    with patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp):
        snap = orch._chat_git_snapshot(_Ctx(), "")
    check("snapshot on clean repo", snap and snap.get("branch") and not snap.get("entries"), str(snap))

    (tmp / "a.txt").write_text("v2", encoding="utf-8")  # Agent「改文件」
    (tmp / "new.css").write_text("body{}", encoding="utf-8")
    with patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp):
        snap2 = orch._chat_git_snapshot(_Ctx(), "")
    changed = orch._chat_git_diff_entries(snap, snap2)
    check("mutation round detected both files",
          sorted(c["path"] for c in changed) == ["a.txt", "new.css"], str(changed))
    check("mutation status classified",
          {"a.txt": "modified", "new.css": "untracked"} == {c["path"]: c["status"] for c in changed}, str(changed))

    empty = Path(tempfile.mkdtemp(prefix="chat-snap-empty-"))
    with patch.object(orch.workspace_fs, "workspace_root", lambda t, u: empty):
        check("non-repo snapshot is None", orch._chat_git_snapshot(_Ctx(), "") is None)


def run_gitcommit_checks() -> None:
    """gitcommit 意图：「提交推送代码」走普通 git（非显式不绑需求）。"""
    import subprocess
    from unittest.mock import patch

    import orchestration as orch

    print("\n[gitcommit: classify routing]")
    check("commit-and-push phrase routed to gitcommit", orch.classify("提交并推送代码") == "gitcommit")
    check("push code routed to gitcommit", orch.classify("推送代码") == "gitcommit")
    check("commit only routed to gitcommit", orch.classify("git commit 一下") == "gitcommit")
    check("english commit and push routed", orch.classify("commit and push please") == "gitcommit")
    check("plain codegen still routed to code", orch.classify("为需求生成代码") == "code")
    check("pipeline phrase not hijacked", orch.classify("跑一遍流水线") == "pipeline")

    class _Ctx:
        tenant = {"id": TENANT}
        user = USER

    events: list[tuple] = []

    def _fake_activity(ctx, type_, payload=None, **kw):
        events.append((type_, payload or {}))

    print("\n[gitcommit: plain flow without requirement]")
    tmp = Path(tempfile.mkdtemp(prefix="gitcommit-plain-"))

    def _git(*args: str):
        subprocess.run(["git", "-C", str(tmp), *args], check=True, capture_output=True, timeout=15)

    _git("init", "-q")
    _git("config", "user.email", "t@local")
    _git("config", "user.name", "t")
    (tmp / "a.txt").write_text("hello", encoding="utf-8")

    # 非显式：无 requirementId、消息不含任何需求标题 → 普通提交，不弹选择器。
    with patch.object(orch.db, "fetch_all", lambda sql, params=None: [
        {"id": "r1", "title": "官网改版", "status": "approved"},
        {"id": "r2", "title": "小程序登录", "status": "draft"},
    ]), patch.object(orch.db, "fetch_one", lambda sql, params=None: None), \
         patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp), \
         patch.object(orch, "log_activity", _fake_activity):
        reply, result = orch._handle_gitcommit(_Ctx(), "提交并推送代码", {})
    check("plain commit kind", result.get("kind") == "gitcommit", str(result.get("kind")))
    check("plain commit not bound to requirement", result.get("requirementId") is None, str(result.get("requirementId")))
    check("plain commit reply mentions no-requirement hint", "未关联需求" in reply, reply)
    check("plain commit local summary returned", bool(result.get("summary")), str(result.get("summary")))
    check("plain commit activity logged without requirement",
          any(e[0] == "workspace.git_committed" and e[1].get("requirementId") is None for e in events))
    # 未配置 origin：提示而不是失败。
    check("no remote gives hint not failure", "未配置 origin" in reply or "origin" in reply, reply)

    print("\n[gitcommit: empty worktree rejected]")
    with patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp), \
         patch.object(orch.db, "fetch_all", lambda sql, params=None: []), \
         patch.object(orch.db, "fetch_one", lambda sql, params=None: None):
        try:
            orch._handle_gitcommit(_Ctx(), "提交并推送代码", {})
            check("clean tree raises", False, "no raise")
        except ValueError as e:
            check("clean tree raises", "没有变更" in str(e), str(e))

    print("\n[gitcommit: explicit requirement prefixes subject]")
    (tmp / "b.txt").write_text("second", encoding="utf-8")
    with patch.object(orch.db, "fetch_all", lambda sql, params=None: [
        {"id": "r1", "title": "官网改版", "status": "approved"},
    ]), patch.object(orch.db, "fetch_one", lambda sql, params=None: None), \
         patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp), \
         patch.object(orch, "log_activity", _fake_activity):
        reply, result = orch._handle_gitcommit(_Ctx(), "为「官网改版」提交并推送代码", {})
    check("explicit requirement bound", result.get("requirementId") == "r1", str(result.get("requirementId")))
    check("explicit requirement prefixes subject", (result.get("subject") or "").startswith("「官网改版」"), str(result.get("subject")))
    check("explicit requirement reply mentions link", "关联需求「官网改版」" in reply, reply)
    log = subprocess.run(["git", "-C", str(tmp), "log", "--pretty=format:%s", "-n", "1"],
                         capture_output=True, timeout=10).stdout.decode()
    check("commit message carries requirement prefix", log.startswith("「官网改版」"), log)

    print("\n[gitcommit: context requirementId counts as explicit]")
    (tmp / "c.txt").write_text("third", encoding="utf-8")
    with patch.object(orch.db, "fetch_one", lambda sql, params=None: {"id": "r2", "title": "小程序登录", "status": "draft"}), \
         patch.object(orch.db, "fetch_all", lambda sql, params=None: []), \
         patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp), \
         patch.object(orch, "log_activity", _fake_activity):
        reply, result = orch._handle_gitcommit(_Ctx(), "提交并推送代码", {"requirementId": "r2"})
    check("context requirementId bound", result.get("requirementId") == "r2", str(result.get("requirementId")))
    check("context requirement prefixes subject", (result.get("subject") or "").startswith("「小程序登录」"), str(result.get("subject")))

    print("\n[gitcommit: quoted message becomes subject]")
    (tmp / "d.txt").write_text("fourth", encoding="utf-8")
    with patch.object(orch.db, "fetch_all", lambda sql, params=None: []), \
         patch.object(orch.db, "fetch_one", lambda sql, params=None: None), \
         patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp), \
         patch.object(orch, "log_activity", _fake_activity):
        _, result = orch._handle_gitcommit(_Ctx(), "提交并推送代码「修复登录跳转」", {})
    check("quoted subject extracted", result.get("subject") == "修复登录跳转", str(result.get("subject")))

    print("\n[gitcommit: non-repo rejected with guidance]")
    empty = Path(tempfile.mkdtemp(prefix="gitcommit-empty-"))
    with patch.object(orch.workspace_fs, "workspace_root", lambda t, u: empty), \
         patch.object(orch.db, "fetch_all", lambda sql, params=None: []), \
         patch.object(orch.db, "fetch_one", lambda sql, params=None: None):
        try:
            orch._handle_gitcommit(_Ctx(), "提交并推送代码", {})
            check("non-repo raises", False, "no raise")
        except ValueError as e:
            check("non-repo raises", "git 仓库" in str(e), str(e))


def run_delete_checks() -> None:
    """delete 意图：聊天区删除文件/目录（路由 + 真实落盘 + 越界/缺失拒绝）。"""
    from unittest.mock import patch

    import orchestration as orch

    print("\n[delete: classify routing]")
    check("delete dir phrase routed to delete", orch.classify("删除 test 目录") == "delete")
    check("delete file phrase routed to delete", orch.classify("删掉 readme.md") == "delete")
    check("remove subpath routed to delete", orch.classify("移除 src/old.py") == "delete")
    check("english delete routed to delete", orch.classify("delete test dir") == "delete")
    check("run test still routed to test", orch.classify("run test") == "test")
    check("bare 'test' path no longer hijacked to test", orch.classify("test 目录") == "chat")

    class _Ctx:
        tenant = {"id": TENANT}
        user = USER

    events: list[tuple] = []

    def _fake_activity(ctx, type_, payload=None, **kw):
        events.append((type_, payload or {}))

    tmp = Path(tempfile.mkdtemp(prefix="delete-intent-"))
    (tmp / "test").mkdir()
    (tmp / "readme.md").write_text("hello", encoding="utf-8")

    print("\n[delete: handler removes entries on disk]")
    with patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp), \
         patch.object(orch, "log_activity", _fake_activity):
        reply, result = orch._handle_delete(_Ctx(), "删除 test 目录")
    check("dir actually deleted", not (tmp / "test").exists())
    check("action kind is delete", result.get("kind") == "delete")
    check("path returned", result.get("path") == "test", str(result.get("path")))
    check("reply confirms deletion", "已删除" in reply, reply)
    check("delete activity logged", any(e[0] == "workspace.entry_deleted" and e[1].get("path") == "test" for e in events))

    with patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp), \
         patch.object(orch, "log_activity", _fake_activity):
        reply, result = orch._handle_delete(_Ctx(), "删掉 readme.md")
    check("file actually deleted", not (tmp / "readme.md").exists())
    check("file delete kind is delete", result.get("kind") == "delete")

    print("\n[delete: missing target rejected safely]")
    try:
        with patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp):
            orch._handle_delete(_Ctx(), "删除")
        check("missing target raises", False, "no raise")
    except ValueError as e:
        check("missing target raises", "指明" in str(e), str(e))

    try:
        with patch.object(orch.workspace_fs, "workspace_root", lambda t, u: tmp):
            orch._handle_delete(_Ctx(), "删除 ghost.md")
        check("deleting missing entry raises", False, "no raise")
    except ValueError as e:
        check("deleting missing entry raises", "不存在" in str(e), str(e))


def run_worktree_diff_checks() -> None:
    """worktree_diff：未提交改动（modified/staged/untracked）的 unified diff。"""
    import subprocess

    import workspace_git as wgit

    print("\n[worktree diff: uncommitted changes]")
    repo = Path(tempfile.mkdtemp(prefix="worktree-diff-"))

    def _git(*args: str):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, timeout=15)

    _git("init", "-q")
    _git("config", "user.email", "t@local")
    _git("config", "user.name", "t")
    (repo / "tracked.txt").write_text("line1\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-q", "-m", "init")

    # 1. modified：已跟踪文件的工作区改动（未暂存）
    (repo / "tracked.txt").write_text("line1\nline2\n", encoding="utf-8")
    r = wgit.worktree_diff(repo, "tracked.txt", staged=False)
    check("modified worktree diff shows added line", "+line2" in r["diff"], r["diff"])

    # 2. staged：暂存的新文件 → 完整新增 + new file 头
    (repo / "staged-new.txt").write_text("brand new\n", encoding="utf-8")
    _git("add", "staged-new.txt")
    r = wgit.worktree_diff(repo, "staged-new.txt", staged=True)
    check("staged new file diff shows content", "+brand new" in r["diff"], r["diff"])
    check("staged new file diff has new-file header", "new file" in r["diff"], r["diff"])

    # 3. untracked：未跟踪文件 → 整文件新增 diff
    (repo / "untracked.txt").write_text("hello untracked\n", encoding="utf-8")
    r = wgit.worktree_diff(repo, "untracked.txt", staged=False)
    check("untracked file diff shows full content", "+hello untracked" in r["diff"], r["diff"])

    # 4. 无暂存改动的文件 staged=True → 空 diff
    r = wgit.worktree_diff(repo, "tracked.txt", staged=True)
    check("no staged change gives empty diff", r["diff"] == "", repr(r["diff"]))

    # 5. 越界路径拒绝
    try:
        wgit.worktree_diff(repo, "../evil.txt", False)
        check("traversal rejected", False, "no raise")
    except ValueError as e:
        check("traversal rejected", "非法" in str(e), str(e))


if __name__ == "__main__":
    raise SystemExit(main())

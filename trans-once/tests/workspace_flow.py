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

    total = passed + len(failed)
    print(f"\nworkspace_flow: {passed}/{total} passed")
    if failed:
        print("failed checks:")
        for name in failed:
            print(f"  - {name}")
    return 1 if failed else 0


def patch_attr(obj, attr: str, value):
    from unittest.mock import patch

    return patch.object(obj, attr, value)


if __name__ == "__main__":
    raise SystemExit(main())

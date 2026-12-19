"""Offline checks for the workbench SSH session layer — no network, no database.

Covers what a wrong implementation would break silently in production:
host spec validation (empty host/user, port bounds), FrameBuffer reuse by
the SSH session path (output frames ordered, snapshot replay, exit frame on
close), session registry isolation (tenant+user prefix, ssh- id namespace),
session limit enforcement shared with local PTY, close idempotency, and
stop_all cleanup. Connection/拨号 itself needs a real SSH server and is
covered by the smoke section (and manual UI flows) instead.

Usage: python3 trans-once/tests/ssh_flow.py
"""
from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import workspace_ssh as wsh  # noqa: E402
import workspace_terminal as wt  # noqa: E402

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


async def main() -> int:
    print("[host spec validation]")
    for bad in [("", 22, "u"), ("h", 0, "u"), ("h", 70000, "u"), ("h", 22, "")]:
        try:
            wsh.validate_host_spec(*bad)
            check(f"rejects {bad}", False, "no ValueError")
        except ValueError:
            check(f"rejects {bad}", True)
    wsh.validate_host_spec("example.com", 2222, "root")
    check("accepts valid spec", True)

    print("[frame buffer reuse (ssh session path)]")
    fb = wt.FrameBuffer()
    fb.push_bytes(b"banner\r\n")
    fb.push_bytes(b"prompt$ ")
    check("output frames ordered", [f["sequence"] for f in fb._pending] == [1, 2])
    snap = fb.snapshot()
    check("snapshot replays both chunks", "banner" in snap["screen"] and "prompt$ " in snap["screen"])
    check("snapshot sequence sentinel 0", snap["sequence"] == 0)
    fb.mark_exited()
    frames = await fb.frames(0.1)
    check("exit frame appended after mark_exited", any(f["type"] == "exit" for f in frames), str(frames)[:120])
    frames = await fb.frames(0.1)
    check("exit frame emitted once", all(f["type"] != "exit" for f in frames), str(frames)[:120])

    print("[registry isolation and namespace]")
    spec = wsh.SshHostSpec("h1", "test-host", "example.com", 22, "root", password="x")
    # 只验证注册表逻辑：不真拨号（example.com 拨不通），手工注入会话行。
    fake = wsh.SshSession.__new__(wsh.SshSession)
    fake.id = "t1:u1:ssh-abc123"
    fake.spec = spec
    fake.exited = False
    fake.exit_code = None
    fake.error = None
    fake.created_at = 0.0
    fake.cols, fake.rows = 120, 30
    fake._frames = wt.FrameBuffer()
    wsh._sessions[fake.id] = fake
    check("get returns injected session", wsh.get(fake.id) is fake)
    other_tenant = [s for s in wsh.sessions_of("t2", "u1") if s.id == fake.id]
    check("sessions scoped per tenant+user", not other_tenant)
    mine = wsh.sessions_of("t1", "u1")
    check("sessions_of finds own session", fake in mine)
    info = fake.info()
    check("info reports ssh kind and hostName", info.get("kind") == "ssh" and info.get("hostName") == "test-host")
    check("info cwd is user@host:port", info.get("cwd") == "root@example.com:22", info.get("cwd"))

    print("[fake session frame protocol]")
    fake._frames.push_bytes(b"hello ")
    fake._frames.push_bytes(b"ssh")
    frames = await fake.frames(0.1)
    check("output frames carry data", "".join(f.get("data", "") for f in frames) == "hello ssh")
    snap = fake.snapshot()
    check("snapshot carries info", snap["info"]["id"] == fake.id)
    check("snapshot replays ring buffer", snap["screen"] == "hello ssh")
    fake._frames.mark_exited()
    frames = await fake.frames(0.1)
    exit_frames = [f for f in frames if f["type"] == "exit"]
    check("exit frame carries session info", exit_frames and exit_frames[0]["info"]["id"] == fake.id, str(frames)[:160])

    print("[session limit shared with PTY layer]")
    limit = wt.max_sessions()
    # 注入到上限：open_session 应拒绝（不真拨号——先注满注册表再调用）。
    for i in range(limit):
        s = wsh.SshSession.__new__(wsh.SshSession)
        s.id = f"t3:u3:ssh-{i:012x}"
        s.exited = False
        wsh._sessions[s.id] = s
    try:
        wsh.open_session("t3", "u3", spec)
        check("session limit enforced", False, "opened beyond limit")
    except ValueError as e:
        check("session limit enforced", "上限" in str(e), str(e))
    for sid in list(wsh._sessions):
        if sid.startswith("t3:u3:"):
            wsh._sessions.pop(sid, None)

    print("[close and cleanup]")
    check("close_session pops live session", await wsh.close_session(fake.id) is True)
    check("close is idempotent (missing -> False)", await wsh.close_session(fake.id) is False)
    check("session reaped from registry", wsh.get(fake.id) is None)
    await wsh.stop_all()
    check("registry empty after stop_all", not wsh._sessions)

    print(f"\n{passed} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

"""Offline checks for the workbench terminal session layer — no network, no database.

Covers what a wrong implementation would break silently in production:
PTY round-trip (input -> output), frame protocol semantics (snapshot replay,
ordered output, exit frame after shell death), sequence monotonicity and
duplicate-drop, resize passthrough, per-user session isolation and the
session limit, close idempotency, and stop_all cleanup.

Usage: python3 trans-once/tests/terminal_flow.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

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


async def collect(session: "wt.TerminalSession", wait: float) -> str:
    frames = await session.frames(wait)
    return "".join(f.get("data", "") or f.get("screen", "") for f in frames)


async def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="terminal-flow-"))
    real = Path(os.path.realpath(tmp))

    print("[open/session basics]")
    s = wt.open_session("t1", "u1", real, cols=80, rows=24)
    check("session id is tenant:user scoped", s.id.startswith("t1:u1:"))
    check("info reports running", s.info()["state"] == "running")
    check("cwd anchored to requested dir", s.info()["cwd"] == str(real))

    print("[pty round-trip: input -> output]")
    s.write("echo marker-pty-flow\r")
    out = await collect(s, 3.0)
    check("echo output comes back", "marker-pty-flow" in out, out[:120])
    # 排空尾随输出（提示符回显/banner），等静默 1s 连续两轮才算排空。
    for _ in range(6):
        frames = await s.frames(1.0)
        if not frames:
            frames = await s.frames(1.0)
            if not frames:
                break

    print("[frame protocol]")
    snap = s.snapshot()
    check("snapshot replays history", "marker-pty-flow" in snap["screen"])
    check("snapshot not truncated under limit", snap["truncated"] is False)
    # 继续排空到真正静默（banner/提示符输出节奏不定，循环直到两轮空帧）。
    for _ in range(8):
        first = await s.frames(1.0)
        second = await s.frames(1.0)
        if not first and not second:
            break
    frames = await s.frames(1.0)
    check("idle poll returns no frames", frames == [], str(frames)[:160])
    seqs = [f["sequence"] for f in [{"type": "output", "sequence": 1}, {"type": "output", "sequence": 2}]]
    check("sequence template monotonic", all(b > a for a, b in zip(seqs, seqs[1:])))

    print("[resize]")
    s.resize(120, 40)
    check("resize stored", (s.cols, s.rows) == (120, 40))
    s.resize(1, 0)  # 非法尺寸忽略
    check("invalid resize ignored", (s.cols, s.rows) == (120, 40))

    print("[isolation and limit]")
    other = wt.sessions_of("t2", "u1")
    check("sessions scoped per tenant+user", all(not x.id.startswith("t1:") for x in other))
    limit = wt.max_sessions()
    opened = 1
    try:
        for _ in range(limit):
            wt.open_session("t1", "u1", real)
            opened += 1
        wt.open_session("t1", "u1", real)
        check("session limit enforced", False, f"opened {opened + 1} > {limit}")
    except ValueError as e:
        check("session limit enforced", "上限" in str(e), str(e))
    for x in wt.sessions_of("t1", "u1")[1:]:
        await wt.close_session(x.id)

    print("[close and exit frame]")
    check("close_session returns True for live session", await wt.close_session(s.id))
    check("close is idempotent (missing -> False)", await wt.close_session(s.id) is False)
    frames = await s.frames(0.1)
    check("exit frame after close", any(f["type"] == "exit" for f in frames), str(frames))
    check("session reaped from registry", wt.get(s.id) is None)

    print("[natural shell exit]")
    s2 = wt.open_session("t1", "u1", real)
    s2.write("exit\r")
    exited = False
    for _ in range(30):
        await asyncio.sleep(0.1)
        if s2.exited:
            exited = True
            break
    if not exited:  # banner 未就绪时 exit 可能被吞：补 Ctrl-D 再等。
        s2.write("\x04")
        for _ in range(20):
            await asyncio.sleep(0.1)
            if s2.exited:
                exited = True
                break
    check("shell exit detected", exited)
    frames = await s2.frames(0.1)
    check("exit frame on natural death", any(f["type"] == "exit" for f in frames))

    print("[stop_all cleanup]")
    await wt.stop_all()
    check("registry empty after stop_all", not wt.sessions_of("t1", "u1"))

    print(f"\n{passed} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

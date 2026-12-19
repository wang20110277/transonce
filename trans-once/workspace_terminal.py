"""工作台终端会话层——PTY 进程管理 + 帧式输出协议，不含 HTTP/租户语义。

设计参考 dsh-better-sidebar 的宿主终端模型（src/client/terminal/），
但本平台后端自己持有 PTY（sidebar 是复用宿主服务，我们没有宿主）：

- **进程生命周期归服务端**：open() 起 shell，close() 才杀；视图（前端
  标签页）可以随意拆卸重装——挂载态与进程生死解耦，重开标签页能接回
  同一个活 shell（sidebar 的「a view survives DOM unmount」契约）。
- **帧式输出而非裸流**：每个会话维护一个有界环形缓冲（快照语料）+
  自增 sequence。attach 的第一帧是「snapshot」（缓冲整屏回放，前端
  reset+write），之后是「output」增量帧。sequence 单调递增，前端可识别
  乱序/重复帧；会话退出时发一个「exit」帧收尾。
- **回压模型**：输出先落环形缓冲（永不阻塞 IO 读），消费走长轮询
  frames()——没有新帧时挂起等待，被唤醒后整批取走。
- **尺寸**：open 可带初始 cols/rows；resize 原样透传 TIOCSWINSZ，
  shell 自己重排提示符。
- **多会话**：会话 id 形如 {tenant}:{user}:{rand}，天然按用户隔离；
  同一用户可开多个（上限 WORKSPACE_TERMINAL_MAX_SESSIONS，默认 6，
  超出报错提示关闭旧标签）。

平台退出清理：main.py lifespan 挂 stop_all()——PTY 是本进程子进程，
不回收会泄漏。

FrameBuffer 是帧协议的通用实现（环形缓冲 + sequence + 长轮询等待 +
exit 帧），与「输出来自 PTY master fd」解耦——SSH 会话层
（workspace_ssh.py）复用同一协议：channel 的输出推入 push_bytes()，
前端 xterm 视图无需感知两者的差别。

ValueError 是本模块对「非法输入」的唯一出口，路由层转 400。
"""
from __future__ import annotations

import asyncio
import os
import pty
import signal
import struct
import fcntl
import termios
import time
import uuid
from pathlib import Path

# 单会话环形缓冲上限（字节）——重连快照最多回放这么多历史输出。
SNAPSHOT_MAX_BYTES = 256 * 1024
# 单次输入上限（字节）——粘贴巨量文本截断。
WRITE_MAX_BYTES = 128 * 1024
# 关闭时 SIGTERM → SIGKILL 兜底等待秒数。
KILL_GRACE_SECONDS = 3.0


def _default_shell() -> str:
    """用户默认 shell（zsh/bash 优先），找不到回落 /bin/sh。"""
    value = os.environ.get("SHELL")
    if value and Path(value).exists():
        return value
    for candidate in ("/bin/zsh", "/bin/bash", "/bin/sh"):
        if Path(candidate).exists():
            return candidate
    return "/bin/sh"


def max_sessions() -> int:
    """每用户终端会话上限（WORKSPACE_TERMINAL_MAX_SESSIONS，默认 6）。"""
    raw = os.getenv("WORKSPACE_TERMINAL_MAX_SESSIONS")
    try:
        value = int(raw) if raw else 6
    except ValueError:
        value = 6
    return max(0, value)


class FrameBuffer:
    """帧式输出协议的通用缓冲（与数据来源解耦）。

    - push_bytes(data)：输出方（PTY 读回调 / SSH channel 读协程）调用，
      生成递增 sequence 的 output 帧并唤醒等待中的长轮询；
    - frames(timeout)：消费方取走整批帧；没有则最多等 timeout 秒；
    - mark_exited()：来源结束后调用一次，后续 frames() 补 exit 帧收尾；
    - snapshot()：环形缓冲整屏回放帧（attach 首帧）。

    环形缓冲有界（SNAPSHOT_MAX_BYTES）：不活跃会话不会无界吃内存。
    """

    def __init__(self) -> None:
        self._sequence = 0
        self._buffer = bytearray()
        self._buffer_truncated = False
        self._pending: list[dict] = []
        self._frame_waiter: asyncio.Future | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.exited = False
        self._exit_emitted = False
        self.last_active = time.time()

    def push_bytes(self, data: bytes) -> None:
        """输出转帧并唤醒消费方（同步非阻塞，任何回调/协程可安全调用）。"""
        if not data:
            return
        self.last_active = time.time()
        self._sequence += 1
        self._pending.append({"type": "output", "sequence": self._sequence, "data": data.decode("utf-8", errors="replace")})
        self._buffer.extend(data)
        if len(self._buffer) > SNAPSHOT_MAX_BYTES:
            del self._buffer[: len(self._buffer) - SNAPSHOT_MAX_BYTES]
            self._buffer_truncated = True
        self._wake()

    def _wake(self) -> None:
        waiter = self._frame_waiter
        if waiter is not None and not waiter.done():
            self._frame_waiter = None
            waiter.set_result(None)

    def mark_exited(self) -> None:
        if self.exited:
            return
        self.exited = True
        self._wake()

    async def frames(self, timeout: float) -> list[dict]:
        """取走所有待消费帧；没有则最多等 timeout 秒（长轮询）。

        会话已退出时补一个 exit 帧（sequence 兜底为 _sequence+1），前端
        据此显示「已退出 + 新建」。exit 帧的 info 由会话层注入。
        """
        if not self._pending and not self.exited:
            loop = self._loop or asyncio.get_running_loop()
            self._loop = loop
            waiter = loop.create_future()
            self._frame_waiter = waiter
            try:
                await asyncio.wait_for(waiter, timeout)
            except asyncio.TimeoutError:
                pass
        frames = self._pending
        self._pending = []
        if self.exited and not self._exit_emitted:
            self._exit_emitted = True
            frames = [*frames, {"type": "exit", "sequence": self._sequence + 1}]
        return frames

    def snapshot(self) -> dict:
        """整屏快照帧（attach 首帧）：回放环形缓冲（sidebar 的 snapshot 语义）。"""
        data = bytes(self._buffer).decode("utf-8", errors="replace")
        return {
            "type": "snapshot",
            "sequence": 0,
            "screen": data,
            "truncated": self._buffer_truncated,
        }

    def pending_count(self) -> int:
        """未消费增量帧数（attach 路由判断「快照外还有没有存货要一并带走」）。"""
        return len(self._pending)


class TerminalSession:
    """一个 PTY 会话：master fd + 读回调 + 帧缓冲。

    macOS 上 pty 的 master fd 是字符设备不是 socket，asyncio 的
    sock_recv/sock_sendall 不可用——读走 add_reader + os.read（selector
    不挑 fd 类型），写走非阻塞 os.write。
    """

    def __init__(self, sid: str, cwd: Path, cols: int, rows: int, env: dict | None = None):
        self.id = sid
        self.cwd = cwd
        self.cols = cols
        self.rows = rows
        self.created_at = time.time()
        self.exited = False
        self.exit_code: int | None = None
        self.master_fd: int | None = None
        self._proc_pid: int | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._frames = FrameBuffer()
        self._open(cwd, cols, rows, env)

    # --- 帧协议转发：路由层与前端视图统一按帧消费，不感知来源。 ----------

    def _exit_frame_info(self) -> dict:
        return self.info()

    @property
    def last_active(self) -> float:
        return self._frames.last_active

    def pending_count(self) -> int:
        return self._frames.pending_count()

    # --- 进程生命周期 ------------------------------------------------------

    def _open(self, cwd: Path, cols: int, rows: int, env: dict | None) -> None:
        pid, master = pty.fork()
        if pid == 0:
            # 子进程：slave 已是 controlling tty（pty.fork 自带 setsid）。
            try:
                os.chdir(cwd)
            except OSError:
                pass  # 目录被删/无权限：回落默认 cwd，不阻断
            merged = {**os.environ, **(env or {})}
            merged.setdefault("TERM", "xterm-256color")
            merged.setdefault("COLORTERM", "truecolor")
            shell = merged.get("SHELL") or _default_shell()
            # -l 走 login shell（用户 PATH/conda 等可用）；zsh 追加 +o promptsp：
            # 关掉 PROMPT_SP 的「提示符前反白 %」标记。那本是 zsh 给真实终端
            # 「上一条命令无换行结尾」的补救标记，在快照回放/帧协议里没有意义
            # （xterm 首屏永远干净），还会被用户当成多出来的字符。
            if shell.endswith("/zsh"):
                argv = [shell, "-l", "+o", "promptsp"]
            elif shell.endswith("/bash"):
                argv = [shell, "-l"]
            else:
                argv = [shell]
            try:
                os.execve(shell, argv, merged)
            except OSError:
                os.execv("/bin/sh", ["/bin/sh"])
            return  # pragma: no cover — exec 失败已兜底
        # 父进程：master 设非阻塞 + add_reader 读监听。
        self.master_fd = master
        self._proc_pid = pid
        self._set_winsize(master, cols, rows)
        os.set_blocking(master, False)
        self._loop = asyncio.get_running_loop()
        self._loop.add_reader(master, self._on_readable)

    def _set_winsize(self, fd: int, cols: int, rows: int) -> None:
        try:
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            pass

    def _on_readable(self) -> None:
        """master 可读回调：输出转帧并唤醒消费方（纯同步，绝不阻塞 loop）。"""
        fd = self.master_fd
        loop = self._loop
        if fd is None or loop is None:
            return
        try:
            data = os.read(fd, 65536)
        except BlockingIOError:
            return
        except OSError:
            self._teardown_fd()
            self._mark_exited()
            return
        if data:
            self._frames.push_bytes(data)
        else:
            # EOF：shell 退出。
            self._teardown_fd()
            self._mark_exited()

    def _teardown_fd(self) -> None:
        fd, self.master_fd = self.master_fd, None
        loop = self._loop
        if fd is not None:
            if loop is not None and not loop.is_closed():
                try:
                    loop.remove_reader(fd)
                except (OSError, ValueError):
                    pass
            try:
                os.close(fd)
            except OSError:
                pass

    def _mark_exited(self) -> None:
        if self.exited:
            return
        self.exited = True
        pid, self._proc_pid = self._proc_pid, None
        if pid is not None:
            try:
                self.exit_code = os.waitpid(pid, os.WNOHANG)[1]
            except OSError:
                pass
        self._frames.mark_exited()

    # --- 视图协议（attach / 帧消费 / 快照） --------------------------------

    async def frames(self, timeout: float) -> list[dict]:
        """取走所有待消费帧；没有则最多等 timeout 秒（长轮询）。

        会话退出后补一个 exit 帧（info 带退出码），前端据此显示
        「已退出 + 新建终端」——对应 sidebar 的 missingTerminal/exited 面板。
        """
        out = await self._frames.frames(timeout)
        return [self._with_exit_info(f) for f in out]

    def _with_exit_info(self, frame: dict) -> dict:
        if frame.get("type") == "exit":
            frame = {**frame, "info": self._exit_frame_info()}
        return frame

    def snapshot(self) -> dict:
        """整屏快照帧（attach 首帧）：回放环形缓冲（sidebar 的 snapshot 语义）。"""
        snap = self._frames.snapshot()
        snap["info"] = self._exit_frame_info()
        return snap

    def info(self) -> dict:
        return {
            "id": self.id,
            "cwd": str(self.cwd),
            "cols": self.cols,
            "rows": self.rows,
            "state": "exited" if self.exited else "running",
            "exitCode": self.exit_code,
            "createdAt": self.created_at,
        }

    # --- 输入与控制 ----------------------------------------------------------

    def write(self, data: str) -> None:
        if self.exited or self.master_fd is None:
            return
        payload = data.encode("utf-8", errors="replace")[:WRITE_MAX_BYTES]
        if not payload:
            return
        try:
            os.write(self.master_fd, payload)
        except (OSError, BlockingIOError):
            pass  # 输入缓冲满：丢弃这一段（比阻塞事件循环安全）

    def resize(self, cols: int, rows: int) -> None:
        if self.master_fd is None or cols < 2 or rows < 1:
            return
        self.cols, self.rows = cols, rows
        self._set_winsize(self.master_fd, cols, rows)

    def kill(self) -> None:
        """SIGTERM → 宽限 → SIGKILL 兜底（进程组整体终止，杀 npm 等子孙进程）。"""
        pid = self._proc_pid
        if pid is None:
            return
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except OSError:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                return
        loop = self._loop
        if loop is not None and not loop.is_closed():
            loop.create_task(self._kill_fallback(pid))

    async def _kill_fallback(self, pid: int) -> None:
        await asyncio.sleep(KILL_GRACE_SECONDS)
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except OSError:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    async def close(self) -> None:
        """显式关闭（杀进程 + 摘读监听 + 关 master）——对应 sidebar 的 close()。"""
        self.kill()
        self._teardown_fd()
        self._mark_exited()


# --- 会话注册表 ---------------------------------------------------------------

_sessions: dict[str, TerminalSession] = {}


def sessions_of(tenant_id: str, user_id: str) -> list[TerminalSession]:
    prefix = f"{tenant_id}:{user_id}:"
    return [s for sid, s in _sessions.items() if sid.startswith(prefix)]


def get(sid: str) -> TerminalSession | None:
    return _sessions.get(sid)


def _new_sid(tenant_id: str, user_id: str) -> str:
    return f"{tenant_id}:{user_id}:{uuid.uuid4().hex[:12]}"


def open_session(tenant_id: str, user_id: str, cwd: Path, cols: int = 120, rows: int = 30) -> TerminalSession:
    """新开 PTY 会话；能力关闭/超出上限 → ValueError（路由层转 400）。"""
    limit = max_sessions()
    if limit <= 0:
        raise ValueError("终端能力已被管理员关闭（WORKSPACE_TERMINAL_MAX_SESSIONS=0）")
    live = [s for s in sessions_of(tenant_id, user_id) if not s.exited]
    if len(live) >= limit:
        raise ValueError(f"终端会话已达上限（{limit}）：请先关闭旧终端标签页")
    sid = _new_sid(tenant_id, user_id)
    _sessions[sid] = TerminalSession(sid, cwd, cols, rows)
    return _sessions[sid]


async def close_session(sid: str) -> bool:
    session = _sessions.pop(sid, None)
    if session is None:
        return False
    await session.close()
    return True


async def stop_all() -> None:
    """进程退出钩子（main.py lifespan）：杀掉全部 PTY。"""
    for sid in list(_sessions):
        session = _sessions.pop(sid, None)
        if session is not None:
            try:
                await session.close()
            except Exception:  # noqa: BLE001
                pass

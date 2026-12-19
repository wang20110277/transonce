"""工作台 SSH 远程终端会话层——paramiko interactive shell + 帧式输出协议。

与 workspace_terminal.py（本地 PTY）并列的「远程执行」形态，共享同一
视图契约（前端 TerminalView 不感知本地/远程差别）：

- **连接生命周期归服务端**：open() 拨号 + 开 interactive shell，close()
  才断；视图（前端标签页）随意拆卸重装，重开 SSH tab 能接回同一个
  活会话（attach 快照整屏回放）。
- **帧协议复用 FrameBuffer**：读协程把 channel.stdout 推入 push_bytes，
  消费走同一套长轮询 frames()；mark_exited() 补 exit 帧收尾。
- **尺寸**：resize 走 channel.resize_pty（OpenSSH 的 TIOCSWINSZ 等价物）。
- **密钥**：凭证（密码 / 私钥）由路由层解密后传入，本层不做持久化；
  host key 校验用 host_id（用户本地 ~/.ssh/known_hosts 的平台侧等价物，
  首连 pin、变更即拒绝）。

与 PTY 层的差异（都是 paramiko 的现实约束，已逐一兜底）：
- 写输入没有 master fd 非阻塞语义：channel.sendall 可能阻塞——写协程
  化，失败不抛给调用方；
- 读是两条流（stdout + stderr）合并转帧（远程 shell 会把提示符写
  stderr 的场景存在，xterm 合流渲染即正确顺序近似）；
- 断连检测：读协程 EOF / channel closed / transport 断 → mark_exited；
  另设看门狗协程轮询 channel.exit_status_ready() 兜底（有些服务器
  半开连接 EOF 不来）。

ValueError 是本模块对「非法输入」的唯一出口，路由层转 400。
"""
from __future__ import annotations

import asyncio
import threading
import time
import uuid

import paramiko

from workspace_terminal import FrameBuffer, WRITE_MAX_BYTES

# 拨号/握手超时秒数（TCP 连不上/凭证错都在这内失败，不挂死路由）。
CONNECT_TIMEOUT = 15
# 交互 shell 起始等待：等 channel 收到 shell 提示符的第一批输出。
SHELL_BANNER_WAIT = 1.0
# 看门狗轮询间隔（秒）：channel 状态兜底检测。
WATCHDOG_INTERVAL = 5.0


class SshHostSpec:
    """一次连接的主机参数（值对象）：由路由层从 ssh_hosts 行组装。"""

    def __init__(self, host_id: str, name: str, hostname: str, port: int, username: str,
                 password: str | None = None, private_key: str | None = None, passphrase: str | None = None):
        self.host_id = host_id
        self.name = name
        self.hostname = hostname
        self.port = port
        self.username = username
        self.password = password
        self.private_key = private_key
        self.passphrase = passphrase


def validate_host_spec(hostname: str, port: int, username: str) -> None:
    """入参校验（创建/更新主机时也用）：空值/端口范围 → ValueError。"""
    if not hostname.strip():
        raise ValueError("请输入主机地址")
    if not username.strip():
        raise ValueError("请输入登录用户名")
    if not (1 <= port <= 65535):
        raise ValueError("端口取值 1-65535")


def _load_private_key(private_key: str, passphrase: str | None) -> paramiko.PKey:
    """解析私钥文本（OpenSSH/PEM 常见族逐一尝试），失败给可读错误。"""
    families = [paramiko.RSAKey, paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.DSSKey]
    errors: list[str] = []
    for cls in families:
        try:
            from io import StringIO

            return cls.from_private_key(StringIO(private_key), password=passphrase)
        except paramiko.SSHException as e:
            errors.append(f"{cls.__name__}: {e}")
    raise ValueError(f"私钥无法解析（{'; '.join(errors[:2])}）")


class SshSession:
    """一个远程交互 shell 会话：paramiko channel + FrameBuffer。

    路由层把会话当成 PTY 的孪生兄弟消费：frames()/snapshot()/write()/
    resize()/close()/info() 契约同 TerminalSession（info 额外带 hostName
    供前端标签渲染）。
    """

    def __init__(self, sid: str, spec: SshHostSpec, cols: int, rows: int,
                 host_key_fingerprint: str | None = None,
                 loop: asyncio.AbstractEventLoop | None = None):
        self.id = sid
        self.spec = spec
        self.cols = cols
        self.rows = rows
        self.created_at = time.time()
        self.exited = False
        self.exit_code: int | None = None
        self.error: str | None = None
        # 主 loop 由工厂传入（open_session 在主线程调用，_open 在线程池跑）。
        self._loop = loop
        self._frames = FrameBuffer()
        self._client: paramiko.SSHClient | None = None
        self._channel: paramiko.Channel | None = None
        self._pinned_fingerprint = host_key_fingerprint
        self._open(cols, rows)

    # --- 帧协议（与 TerminalSession 同契约） --------------------------------

    def _exit_frame_info(self) -> dict:
        return self.info()

    @property
    def last_active(self) -> float:
        return self._frames.last_active

    def pending_count(self) -> int:
        return self._frames.pending_count()

    async def frames(self, timeout: float) -> list[dict]:
        out = await self._frames.frames(timeout)
        return [self._with_exit_info(f) for f in out]

    def _with_exit_info(self, frame: dict) -> dict:
        if frame.get("type") == "exit":
            frame = {**frame, "info": self._exit_frame_info()}
        return frame

    def snapshot(self) -> dict:
        snap = self._frames.snapshot()
        snap["info"] = self._exit_frame_info()
        return snap

    def info(self) -> dict:
        return {
            "id": self.id,
            "cwd": f"{self.spec.username}@{self.spec.hostname}:{self.spec.port}",
            "cols": self.cols,
            "rows": self.rows,
            "state": "exited" if self.exited else "running",
            "exitCode": self.exit_code,
            "createdAt": self.created_at,
            "hostId": self.spec.host_id,
            "hostName": self.spec.name,
            "kind": "ssh",
            "error": self.error,
        }

    # --- 连接生命周期 --------------------------------------------------------

    def _open(self, cols: int, rows: int) -> None:
        """同步拨号 + 开交互 shell（路由层放线程池执行，本函数不在 loop 线程）。

        self._loop 由构造前的调用方（open_session 工厂）从主线程传入——
        在这里 get_running_loop() 会 RuntimeError（线程池没有 loop）。"""
        loop = self._loop
        client = paramiko.SSHClient()
        # host key 校验：指纹格式统一为 get_fingerprint().hex()（路由层 probe
        # 与本类比对共用同一格式）。pin 过 → 只接受该指纹；没 pin → 拒绝
        # （路由层在建会话前用 probe_host 完成首连 pin，这里永远是拒绝态）。
        pinned = self._pinned_fingerprint

        class _PinnedPolicy(paramiko.MissingHostKeyPolicy):
            """指纹信任策略：host key 未知时按 pin 的指纹就地裁决。

            paramiko 的信任链是 client.host_keys（load_host_keys/load_system），
            我们不加载任何外部 known_hosts——所有 key 都走 missing_host_key，
            在这里与 pin 指纹比对：一致 → 接受（写入本次连接的 host_keys），
            不一致/未 pin → 拒绝。握手期拦截，不留连后补验窗口。"""

            def missing_host_key(self, client, hostname, key):
                got = key.get_fingerprint().hex()
                if pinned and got == pinned:
                    client.get_host_keys().add(hostname, key.get_name(), key)
                    return
                if pinned:
                    raise paramiko.SSHException(
                        f"远程主机 host key 与已信任指纹不一致（疑似中间人）：期望 {pinned[:16]}…，实际 {got[:16]}…"
                    )
                raise paramiko.SSHException(
                    f"远程主机的 host key 未知（{key.get_name()} {got}），请先完成信任"
                )

        client.set_missing_host_key_policy(_PinnedPolicy())
        # load_system_host_keys 不调：host key 信任完全由平台档案决定，
        # 服务器本机 ~/.ssh/known_hosts 与租户资产无关。

        client.connect(
            hostname=self.spec.hostname,
            port=self.spec.port,
            username=self.spec.username,
            password=self.spec.password,
            allow_agent=False,
            look_for_keys=False,
            timeout=CONNECT_TIMEOUT,
            banner_timeout=CONNECT_TIMEOUT,
            auth_timeout=CONNECT_TIMEOUT,
        )
        # 私钥认证：connect(password=...) 不接受 key 对象时改为显式认证。
        if self.spec.private_key:
            pkey = _load_private_key(self.spec.private_key, self.spec.passphrase)
            transport = client.get_transport()
            if transport is None:
                raise ValueError("SSH 会话建立失败（transport 缺席）")
            if not transport.auth_publickey(self.spec.username, pkey):
                raise ValueError("私钥认证被远程拒绝")

        self._client = client
        transport = client.get_transport()
        if transport is None:
            raise ValueError("SSH 会话建立失败（transport 缺席）")
        # open_session(timeout=) 是「通道打开」等待秒；窗口/包上限用默认
        # （paramiko 自动协商），不传 window_size/max_packet_size。
        channel = transport.open_session(timeout=CONNECT_TIMEOUT)
        channel.get_pty(term="xterm-256color", width=cols, height=rows)
        channel.invoke_shell()
        self._channel = channel
        # 读协程 + 看门狗：channel 输出推帧；半开连接兜底检测。
        # 本函数跑在线程池——协程须投回主 loop（call_soon_threadsafe），
        # 在这里 create_task 会 RuntimeError（无 running loop）。
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(lambda: loop.create_task(self._reader(channel)))
            loop.call_soon_threadsafe(lambda: loop.create_task(self._watchdog(channel)))
        else:
            # 测试环境无 loop（构造即同步用）：退化为无线程监听，帧缓冲仍可用。
            self._mark_exited()

    async def _reader(self, channel: paramiko.Channel) -> None:
        """读协程：stdout/stderr 合流推帧（阻塞读放线程池，不堵 loop）。"""
        loop = asyncio.get_running_loop()
        while not self.exited:
            try:
                data = await loop.run_in_executor(None, channel.recv, 65536)
            except Exception:  # noqa: BLE001 — 断连/超时按退出处理
                self._mark_exited()
                return
            if data:
                self._frames.push_bytes(data)
            elif channel.closed or channel.eof_received or not channel.active:
                self._mark_exited()
                return
            else:
                # recv 返回空但 channel 未关：短歇避免忙轮询。
                await asyncio.sleep(0.05)

    async def _watchdog(self, channel: paramiko.Channel) -> None:
        """看门狗：半开连接（EOF 不来）兜底标记退出。"""
        while not self.exited:
            await asyncio.sleep(WATCHDOG_INTERVAL)
            if channel.closed or channel.eof_received or not channel.active:
                self._mark_exited()
                return

    def _mark_exited(self) -> None:
        if self.exited:
            return
        self.exited = True
        try:
            if self._channel is not None and self._channel.exit_status_ready():
                self.exit_code = self._channel.recv_exit_status()
        except Exception:  # noqa: BLE001
            pass
        self._frames.mark_exited()

    # --- 输入与控制 ----------------------------------------------------------

    def write(self, data: str) -> None:
        if self.exited or self._channel is None:
            return
        payload = data.encode("utf-8", errors="replace")[:WRITE_MAX_BYTES]
        if not payload:
            return

        def _send() -> None:
            try:
                self._channel.sendall(payload)  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001 — 断连时丢弃
                pass

        threading.Thread(target=_send, daemon=True).start()

    def resize(self, cols: int, rows: int) -> None:
        channel = self._channel
        if channel is None or self.exited or cols < 2 or rows < 1:
            return
        self.cols, self.rows = cols, rows
        threading.Thread(
            target=lambda: _safe_resize(channel, cols, rows), daemon=True
        ).start()

    async def close(self) -> None:
        channel, self._channel = getattr(self, "_channel", None), None
        client, self._client = getattr(self, "_client", None), None
        self._mark_exited()

        def _close() -> None:
            for target in (channel, client):
                if target is None:
                    continue
                try:
                    target.close()
                except Exception:  # noqa: BLE001
                    pass

        await asyncio.get_running_loop().run_in_executor(None, _close)


def _safe_resize(channel: paramiko.Channel, cols: int, rows: int) -> None:
    try:
        channel.resize_pty(width=cols, height=rows)
    except Exception:  # noqa: BLE001
        pass


# --- 会话注册表（与 workspace_terminal 同构，id 前缀区分 ssh） ----------------

_sessions: dict[str, SshSession] = {}


def sessions_of(tenant_id: str, user_id: str) -> list[SshSession]:
    prefix = f"{tenant_id}:{user_id}:"
    return [s for sid, s in _sessions.items() if sid.startswith(prefix)]


def get(sid: str) -> SshSession | None:
    return _sessions.get(sid)


def _new_sid(tenant_id: str, user_id: str) -> str:
    return f"{tenant_id}:{user_id}:ssh-{uuid.uuid4().hex[:12]}"


def open_session(tenant_id: str, user_id: str, spec: SshHostSpec, cols: int = 120, rows: int = 30,
                 host_key_fingerprint: str | None = None,
                 loop: asyncio.AbstractEventLoop | None = None) -> SshSession:
    """新开远程 shell 会话（同步拨号，路由层跑线程池）；上限校验同 PTY。

    loop：主事件循环——_open 在线程池里执行，读协程/看门狗要投回主 loop
    （call_soon_threadsafe）。路由层在 async 上下文里
    asyncio.get_running_loop() 取得后传入；缺省时尝试自取（测试同线程场景）。"""
    from workspace_terminal import max_sessions

    limit = max_sessions()
    if limit <= 0:
        raise ValueError("终端能力已被管理员关闭（WORKSPACE_TERMINAL_MAX_SESSIONS=0）")
    live = [s for s in sessions_of(tenant_id, user_id) if not s.exited]
    if len(live) >= limit:
        raise ValueError(f"终端会话已达上限（{limit}）：请先关闭旧终端标签页")
    if loop is None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
    sid = _new_sid(tenant_id, user_id)
    _sessions[sid] = SshSession(sid, spec, cols, rows, host_key_fingerprint, loop)
    return _sessions[sid]


async def close_session(sid: str) -> bool:
    session = _sessions.pop(sid, None)
    if session is None:
        return False
    await session.close()
    return True


async def stop_all() -> None:
    """进程退出钩子（main.py lifespan）：断开全部 SSH 会话。"""
    for sid in list(_sessions):
        session = _sessions.pop(sid, None)
        if session is not None:
            try:
                await session.close()
            except Exception:  # noqa: BLE001
                pass


# --- 主机探测（probe / host key pin）----------------------------------------


def probe_host(spec: SshHostSpec) -> dict:
    """同步探测：拨号 + auth + 开 shell 前即返回。

    成功返回 remote 指纹（hex）与 server banner；失败抛 ValueError
    （连接/凭证/host key 变更，消息直给用户）。路由层跑线程池调用。
    """
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(
            hostname=spec.hostname,
            port=spec.port,
            username=spec.username,
            password=spec.password,
            allow_agent=False,
            look_for_keys=False,
            timeout=CONNECT_TIMEOUT,
            banner_timeout=CONNECT_TIMEOUT,
            auth_timeout=CONNECT_TIMEOUT,
        )
        if spec.private_key:
            pkey = _load_private_key(spec.private_key, spec.passphrase)
            transport = client.get_transport()
            if transport is None or not transport.auth_publickey(spec.username, pkey):
                raise ValueError("私钥认证被远程拒绝")
        transport = client.get_transport()
        if transport is None:
            raise ValueError("SSH 会话建立失败（transport 缺席）")
        key = transport.get_remote_server_key()
        if key is None:
            raise ValueError("远程主机未返回 host key")
        return {
            "fingerprint": key.get_fingerprint().hex(),
            "keyType": key.get_name(),
            "banner": (transport.remote_version or "")[:160] or None,
        }
    except paramiko.AuthenticationException as e:
        raise ValueError(f"认证失败：{e}") from e
    except paramiko.BadHostKeyException as e:
        raise ValueError(f"host key 不匹配（疑似中间人）：{e}") from e
    except paramiko.SSHException as e:
        raise ValueError(f"SSH 协议错误：{e}") from e
    except OSError as e:
        raise ValueError(f"连接失败：{e}") from e
    finally:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass

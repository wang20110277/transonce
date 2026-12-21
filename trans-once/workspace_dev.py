"""研发工作台「运行」层——本地 dev server 进程生命周期管理。

本地工作台预览区不止能渲染静态 HTML：选定工作目录里的真实前端项目
（如 Vite/React 应用）可由后端拉起 `npm run dev`，前端用沙箱 iframe 直连
`http://127.0.0.1:<port>` 预览。沙箱 iframe 是 opaque origin（无 Origin 头），
实测可通过 Vite 6.4 的 WS 握手校验——保留 HMR（保存即刷新）。

设计要点（安全与生命周期）：
- 启动命令白名单（npm run dev / npm start / yarn dev / pnpm dev），argv 列表
  拼接无 shell 插值；不追加任何端口参数——workspace 包装脚本（如
  `npm run dev -w apps/web`）会吞掉透传参数（实测转成裸位置参数），端口控制
  不可靠，改为**端口发现**：启动日志解析 Local: 行 + 常见 dev 端口段扫描；
- 就绪判定：进程存活 + 发现的端口探活通过；
- 每工作目录一个 dev server（key = 锚定后的绝对路径），重复启动幂等返回；
- 进程异常退出保留退出码与日志尾部供诊断；启动日志上限 512KB 滚存；
- 清理分两档：stop 单停；stop_all 供 API shutdown 钩子全停——dev server 是
  uvicorn 的子进程，后端退出必须连带回收，否则端口与进程泄漏。

纯本地能力：本模块不含 HTTP / 租户语义，ValueError 是非法输入的唯一出口
（由路由层转 400），与 workspace_fs / workspace_git 同一约定。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path

import config

# 前端框架的 dev server 启动命令特征（用户可选其一；不支持任意命令防注入）。
ALLOWED_START_COMMANDS = ("npm run dev", "npm start", "yarn dev", "pnpm dev")

# 启动到 ready 的宽限（秒）：冷启动（workspace 脚本 + 依赖加载）偶尔较慢。
READY_TIMEOUT_SECONDS = 90.0
# 依赖自动安装的超时（秒）：冷装大 monorepo 可能到分钟级。
INSTALL_TIMEOUT_SECONDS = 300.0
# 依赖自动安装的最大自动重试次数（防死循环）：npm 报成功但缺口仍在
#（装不上）时最多自动重装这么多次，之后停止自动安装、带诊断直接启动，
# 把日志交给用户。进程成功拉起后会复位计数。
INSTALL_MAX_ATTEMPTS = 2
# 启动日志上限（字节）：滚存，防失控脚本拖垮内存。
STARTUP_LOG_MAX_BYTES = 512 * 1024
# 日志尾部诊断保留量（字节）：进程异常退出时带回问题现场。
LOG_TAIL_BYTES = 8 * 1024
# 已知 dev server 端口解析正则：Vite/webpack/Next/Umi 的 Local 行。
_PORT_RE = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\]):(\d{4,5})")

_process_lock = threading.Lock()
# key = workdir（锚定后的绝对路径）→ 进程条目。
_processes: dict[str, dict] = {}
# key = workdir → 依赖自动安装任务（install 是分钟级操作，不能卡住 start()
# 的 HTTP 调用；状态轮询从这读安装进度）。
_installs: dict[str, dict] = {}


def _monorepo_root(workdir: Path) -> Path | None:
    """向上找声明了 workspaces 的 package.json 所在目录（无则 None）。

    npm workspaces 的依赖提升在根 node_modules，选定目录可能是子包。"""
    for parent in [workdir, *workdir.parents]:
        pkg = parent / "package.json"
        if not pkg.exists():
            continue
        try:
            text = pkg.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if '"workspaces"' in text:
            return parent
    return None


def _load_pkg(workdir: Path) -> dict | None:
    pkg = workdir / "package.json"
    if not pkg.exists():
        return None
    try:
        return json.loads(pkg.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None


def _missing_deps(workdir: Path) -> list[str]:
    """列出当前 package.json 声明、但磁盘 node_modules 里找不到（或精确
    版本钉死且对不上）的依赖。

    覆盖两类场景：
    1. node_modules 整个缺失（或 monorepo 根没装）——原「冷装」路径；
    2. node_modules 在但依赖是后加的/版本改了（Agent 写完新 package.json
       直接启动会让 dev server 运行期报「找不到模块」）。

    范围判定：查不到任何已装包（全新目录）只报缺失，不报版本；能查到
    已装包（正常装过）才做精确版本的钉死比对——范围写法本来就没有唯一
    对应物可查，比对不了。"""
    pkg = _load_pkg(workdir)
    if not pkg:
        return []
    deps: dict[str, str] = {}
    for section in ("dependencies", "devDependencies"):
        value = pkg.get(section)
        if isinstance(value, dict):
            deps.update(value)
    if not deps:
        return []

    # node_modules 解析顺序：选定目录（无则视为冷装）→ monorepo 根提升。
    local_modules = workdir / "node_modules"
    root = _monorepo_root(workdir)
    root_modules = root / "node_modules" if root else None
    if not local_modules.is_dir() and not (root_modules and root_modules.is_dir()):
        return sorted(deps)

    def _installed(name: str) -> str | None:
        """已装版本号：选目录 → 根（提升）查找；scoped 包走嵌套目录。"""
        try:
            candidates = [workdir / "node_modules", root_modules] if root_modules else [workdir / "node_modules"]
            for base in candidates:
                if base is None:
                    continue
                pkg_dir = base.joinpath(*name.split("/"))
                installed = _load_pkg(pkg_dir)
                if installed is not None:
                    return installed.get("version")
        except OSError:
            return None
        return None

    # 「装过东西」才比对精确版本：全新目录（一个已装包都查不到）大概率
    # 还没跑过安装，全量装即可，把版本差异堆到安装日志里没有意义。
    any_installed = any(_installed(name) is not None for name in deps)
    missing: list[str] = []
    for name, want in deps.items():
        got = _installed(name)
        if got is None:
            missing.append(name)
        elif any_installed and got != want and _EXACT_VERSION_RE.fullmatch(want):
            # 仅精确版本（1.2.3 形态）钉死比对；范围/标签（^ ~/latest/*）
            # 交给 npm 自行解析，启动前无法机械验证，不误报。
            missing.append(f"{name}@{want}（已装 {got}）")
    return sorted(missing)


_EXACT_VERSION_RE = re.compile(r"^\d+(?:\.\d+){0,3}$")


def _needs_install(workdir: Path) -> bool:
    """依赖就绪判定（磁盘现状为准）：

    1. 无 package.json → False（start 入口另有存在性校验）；
    2. package.json 声明的依赖逐个能在 node_modules（含 monorepo 根提升）
       找到、且精确版本钉死的没有漂移 → False（直接启动）；
    3. 否则（目录缺失 / 新增依赖未装 / 钉死版本不符）→ True，先安装
       再启动（installing 闭环）。"""
    return bool(_missing_deps(workdir))


def _install_reason(workdir: Path, missing: list[str]) -> str | None:
    """安装原因的中文描述（installing 状态带给前端展示）。

    全量缺失且目录里没有任何已装包 → 冷装文案；否则逐项亮出缺口
    （Agent 新增依赖场景一眼能看出缺什么）。"""
    if not missing:
        return None
    root = _monorepo_root(workdir)
    nm = workdir / "node_modules"
    root_nm = root / "node_modules" if root is not None else None
    has_modules = nm.is_dir() or (root_nm is not None and root_nm.is_dir())
    if not has_modules:
        return "依赖未安装（未检测到 node_modules），先执行 npm install"
    # 目录有 node_modules：看里面是否真有已装包（空目录/只建了壳不算）。
    pkg = _load_pkg(workdir) or {}
    declared = [*(pkg.get("dependencies") or {}), *(pkg.get("devDependencies") or {})]
    def _probe_dir(base):
        try:
            return any(p.is_dir() for p in base.iterdir()) if base.is_dir() else False
        except OSError:
            return False
    any_installed = any(
        nm.joinpath(*name.split("/")).is_dir() or (root_nm is not None and root_nm.joinpath(*name.split("/")).is_dir())
        for name in declared
    ) or _probe_dir(nm) or (root_nm is not None and _probe_dir(root_nm))
    if not any_installed and len(missing) == len(declared):
        return f"依赖未安装（node_modules 为空，缺 {len(missing)} 项），先执行 npm install"
    shown = "、".join(missing[:10])
    more = len(missing) - 10
    return f"检测到新增/变更的依赖未安装：{shown}" + (f"（另 {more} 项）" if more > 0 else "")


def _run_install(workdir: Path, command: str = "npm run dev") -> None:
    """后台跑 npm install，进度写 _installs 供 status 轮询。

    装完自检依赖缺口（stillMissing）：npm 报成功但缺口仍在（缓存/registry
    异常）时，status 自动拉起链路据此停手并给出诊断，避免无限重装循环。"""
    key = str(workdir)
    with _process_lock:
        entry = _installs.get(key)
        if entry and entry.get("running"):
            return
        _installs[key] = {
            "running": True, "ok": None, "log": "", "command": command,
            "started_at": time.time(),
            "reason": (entry or {}).get("reason"),
            "attempts": (entry or {}).get("attempts") or 1,
        }
    try:
        proc = subprocess.run(
            ["npm", "install", "--no-audit", "--no-fund"],  # noqa: S603 — argv 白名单命令
            cwd=str(workdir), capture_output=True, text=True, timeout=INSTALL_TIMEOUT_SECONDS,
            env={**os.environ, "PATH": _node_dir_on_path()},
        )
        ok = proc.returncode == 0
        log = (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired:
        ok = False
        log = f"npm install 超时（{INSTALL_TIMEOUT_SECONDS}s）"
    except Exception as exc:  # noqa: BLE001 — 安装失败要带回原因而不是炸掉 start
        ok = False
        log = f"npm install 执行失败：{exc}"
    with _process_lock:
        prev = _installs.get(key) or {}
        _installs[key] = {
            "running": False, "ok": ok, "log": log, "command": command,
            "started_at": prev.get("started_at") or time.time(),
            "reason": prev.get("reason"),
            "attempts": prev.get("attempts") or 1,
            "stillMissing": _missing_deps(workdir) if ok else None,
        }


def start(workdir: Path, command: str) -> dict:
    """启动（幂等 + 接管）：同目录已有平台进程直接复用；否则先探测目录内
    **外部** dev server（用户在终端 / Agent 会话里自己跑的）——命中就接管
    （记录 PID/端口，stop 可停），绝不另起进程制造端口冲突（Vite 会因端口
    占用自动换端口，预览就错乱了）。

    command 必须是白名单成员；不传端口参数（见模块头），端口靠日志解析 +
    端口扫描发现。启动即返回 starting，前端轮询 status 拿 running/port。"""
    key = str(workdir)
    if command not in ALLOWED_START_COMMANDS:
        raise ValueError(f"不支持的启动命令「{command}」——可选：{' / '.join(ALLOWED_START_COMMANDS)}")
    if not (workdir / "package.json").exists():
        raise ValueError("该目录没有 package.json，无法启动前端 dev server")

    # 全程持锁一次：下面的分支要原子读写 _processes / _installs（_run_install
    # 在独立线程里拿锁，不与本处嵌套——非重入锁不能嵌套获取）。
    with _process_lock:
        existing = _processes.get(key)
        if existing:
            current = _live_status(existing)
            if current["status"] != "stopped":
                return current
            # 已停：清理旧记录后允许重启。
            _processes.pop(key, None)

        # 外部 dev server 接管：该目录下用户已自己跑起来的服务直接复用。
        # 优先于依赖安装判断——服务都已经在跑，装依赖没有意义。
        adopted = _adopt_external(workdir)
        if adopted:
            return _adopted_status(adopted)

        # 依赖未就绪：先自动 npm install（node_modules 缺失，或 package.json
        # 新增/变更了依赖——Agent 写完新 package.json 直接启动会让 dev
        # server 运行期报「找不到模块」，先装再起）。安装是分钟级操作，起
        # 后台线程并立即返回 installing 状态；装完由 status 轮询发现后自动
        # 拉起 dev server（见 status()），一次「启动并预览」无感闭环。
        install = _installs.get(key)
        attempts = int((install or {}).get("attempts") or 0)
        if _needs_install(workdir) and not (install and install.get("running")) and attempts < INSTALL_MAX_ATTEMPTS:
            # 判定以磁盘现状为准：node_modules 又被删了（用户清理/切分支），
            # 即使内存里记着「装成功过」也要重装。attempts 防死循环护栏：
            # npm 报成功但缺口仍在（装不上）时最多自动重装两次，之后停下
            # 把日志交给用户。进程成功拉起后计数复位（见下方）。
            reason = _install_reason(workdir, _missing_deps(workdir))
            _installs[key] = {
                "running": False, "ok": None, "log": "",
                "command": command, "reason": reason,
                "started_at": time.time(), "attempts": attempts + 1,
            }
            threading.Thread(target=_run_install, args=(workdir, command), daemon=True).start()
            return {
                "status": "installing",
                "port": None, "pid": None, "command": command,
                "ready": False, "returnCode": None, "logTail": None,
                "reason": reason,
            }
        # 未进入安装分支的可能：依赖已就绪，或达到护栏上限（缺口装不上，
        # 重复 install 无法解决）——后者带诊断直接启动，进程秒退时路由层
        # 会把 logTail 报给用户，活着则预览里能看到真实报错。
        gap_warning = (
            _install_reason(workdir, install["stillMissing"])
            if install and install.get("ok") is True and install.get("stillMissing") and attempts >= INSTALL_MAX_ATTEMPTS
            else None
        )

        launcher, *rest = command.split()
        proc = subprocess.Popen(
            [launcher, *rest],  # noqa: S603 — argv 列表拼接，无 shell 插值
            cwd=str(workdir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env={**os.environ, "PATH": _node_dir_on_path()},
            start_new_session=True,  # 自成进程组：整组终止（npm 会派生子进程）
        )
        entry = {
            "proc": proc,
            "port": None,
            "command": command,
            "workdir": key,
            "started_at": time.time(),
            "log": "",
        }
        _processes[key] = entry
        # 进程成功拉起：安装闭环走完，重试计数复位（下次 package.json 再变
        # 仍会正常触发自动安装）。
        if install is not None:
            install["attempts"] = 0
        threading.Thread(target=_consume_output, args=(entry,), daemon=True).start()
        # 后台发现端口：不打断本调用，前端轮询 status 获取结果。
        threading.Thread(target=_discover_port, args=(entry,), daemon=True).start()
        result = _live_status(entry)
        if gap_warning and result.get("status") == "starting":
            result["reason"] = gap_warning
        return result


def _adopted_status(adopted: dict) -> dict:
    """外部接管服务的状态返回结构（running + adopted 标记）。"""
    return {
        "status": "running",
        "port": adopted["port"],
        "pid": adopted["pid"],
        "command": None,
        "ready": True,
        "returnCode": None,
        "logTail": None,
        "adopted": True,
    }


def status(workdir: Path) -> dict:
    """指定工作目录的 dev server 状态（无则尝试探测外部进程后返回）。

    依赖自动安装阶段返回 installing（带安装日志尾部）；安装完成后无托管
    进程时自动拉起 dev server（start 发起的一次安装，轮询侧闭环）。"""
    key = str(workdir)
    with _process_lock:
        install = _installs.get(key)
        if install and install.get("running"):
            return {
                "status": "installing", "port": None, "pid": None, "command": None,
                "ready": False, "returnCode": None,
                "logTail": (install.get("log") or "")[-LOG_TAIL_BYTES:],
                "reason": install.get("reason"),
            }
        entry = _processes.get(key)
        if not entry:
            # 安装刚完成：锁外调 start 自动拉起 dev server（start 内部也要拿
            # _process_lock——持锁重入会死锁，status 端点会被挂死）。start
            # 内部会重新按磁盘现状判定依赖（装完又被删的场景走重装路径）；
            # 装完仍有缺口时 start 的 attempts 护栏会停住重装、带诊断启动。
            if install and install.get("ok") is True:
                resume_command = install.get("command") or "npm run dev"
                _process_lock.release()
                try:
                    return start(workdir, resume_command)
                finally:
                    _process_lock.acquire()
            if install and install.get("ok") is False:
                return {
                    "status": "stopped", "port": None, "pid": None, "command": None,
                    "ready": False, "returnCode": None,
                    "logTail": f"依赖自动安装失败：\n{(install.get('log') or '')[-LOG_TAIL_BYTES:]}",
                }
            # 无平台记录：探测该目录的外部 dev server（status 轮询的兜底，
            # start 已在入口接管，这里覆盖「先打开工作台后自己起服务」的场景）。
            adopted = _adopt_external(workdir)
            if adopted:
                return _adopted_status(adopted)
            return _stopped_status()
        current = _live_status(entry)
        # 托管进程已死：退回外部探测（可能用户手动 kill 后又在终端重启了）。
        if current["status"] == "stopped":
            _processes.pop(key, None)
            adopted = _adopt_external(workdir)
            if adopted:
                return _adopted_status(adopted)
        return current


def stop(workdir: Path) -> dict:
    """停止单个目录的 dev server（幂等：未运行也返回 stopped）。

    外部接管的服务同样能停——终止的是监听端口的进程树（SIGTERM）。"""
    key = str(workdir)
    with _process_lock:
        entry = _processes.get(key)
        if entry:
            _terminate(entry)
            _processes.pop(key, None)
            return _stopped_status()
        # 无平台记录：探测并停掉外部 dev server（「停掉服务器」语义闭环）。
        adopted = _adopt_external(workdir)
        if adopted:
            _terminate_pid_tree(adopted["pid"])
            return _stopped_status()
        return _stopped_status()


# --- 外部 dev server 接管 ------------------------------------------------


def _adopt_external(workdir: Path) -> dict | None:
    """探测工作目录下**非平台拉起**的 dev server 并登记接管。

    识别规则（三步收紧，杜绝误杀/误配）：
    1. lsof 列出常见 dev 端口段的监听进程；
    2. 逐个查进程的 cwd（lsof -p），必须等于本工作目录（同项目的服务）；
    3. 端口探活通过。

    命中 → 登记 {pid, port}（非 Popen 托管，探活判活），返回登记项；
    未命中 → None。平台已有同目录托管进程时由调用方先行短路，不会到这。"""
    try:
        listing = subprocess.run(
            ["lsof", "-nP", "-iTCP", "-sTCP:LISTEN"],  # noqa: S603 — 固定 argv
            capture_output=True, timeout=5, check=False, text=True,
        )
    except Exception:  # noqa: BLE001 — lsof 不可用/超时：无外部进程可接管
        return None
    if listing.returncode != 0:
        return None
    # realpath 归一：macOS /tmp ↔ /private/tmp 符号链接会让「传入路径」
    # 与「lsof 报的 cwd」前缀不一致，必须两边都归一后再比。
    key = str(Path(os.path.realpath(workdir)))
    want = set(range(3000, 3005)) | {5173, 5174, 8080} | set(range(3300, 3303))
    for line in listing.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 9:
            continue
        # name 形如 127.0.0.1:3000（[8]）；(LISTEN) 被 split 分到 [9]。
        name = parts[8]
        if ":" not in name:
            continue
        try:
            port = int(name.rsplit(":", 1)[1])
        except ValueError:
            continue
        if port not in want:
            continue
        try:
            pid = int(parts[1])
        except ValueError:
            continue
        # 校验监听进程的工作目录 == 本工作目录（realpath 归一后比较）。
        try:
            cwd_proc = subprocess.run(
                ["lsof", "-a", "-p", str(pid), "-d", "cwd"],  # noqa: S603 — 固定 argv
                capture_output=True, timeout=5, check=False, text=True,
            )
        except Exception:  # noqa: BLE001
            continue
        for cwd_line in (cwd_proc.stdout or "").splitlines()[1:]:
            fields = cwd_line.split()
            # 行形态：COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME
            if len(fields) >= 9 and fields[3] == "cwd":
                try:
                    cwd_real = str(Path(os.path.realpath(fields[-1])))
                except Exception:  # noqa: BLE001
                    continue
                if cwd_real == key and _probe(port):
                    return {"pid": pid, "port": port}
    return None


def _terminate_pid_tree(pid: int) -> None:
    """终止外部进程（SIGTERM 直发 PID；非平台子进程无进程组句柄）。"""
    try:
        os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass


def stop_all() -> None:
    """停止全部 dev server——API shutdown 钩子调用，杜绝进程泄漏。"""
    with _process_lock:
        for entry in list(_processes.values()):
            _terminate(entry)
        _processes.clear()


def logs(workdir: Path) -> dict:
    """启动日志（滚存截断到上限）。"""
    key = str(workdir)
    with _process_lock:
        entry = _processes.get(key)
        if not entry:
            return {"log": "", "port": None, "status": "stopped"}
        return {
            "log": entry["log"][-STARTUP_LOG_MAX_BYTES:],
            "port": entry["port"],
            "status": _live_status(entry)["status"],
        }


# --- 内部工具 ------------------------------------------------------------


def _stopped_status() -> dict:
    return {"status": "stopped", "port": None, "pid": None, "command": None, "ready": False, "returnCode": None, "logTail": None}


def _live_status(entry: dict) -> dict:
    proc: subprocess.Popen = entry["proc"]
    if proc.poll() is not None:
        # 进程已退出：保留退出码与日志尾部诊断。
        return {
            "status": "stopped",
            "port": entry["port"],
            "pid": None,
            "command": entry["command"],
            "ready": False,
            "returnCode": proc.returncode,
            "logTail": entry["log"][-LOG_TAIL_BYTES:],
        }
    if entry["port"] is None:
        # 尚未发现端口且超时 → 视为停止（可重试）。
        if time.time() - entry["started_at"] > READY_TIMEOUT_SECONDS:
            _terminate(entry)
            _processes.pop(entry["workdir"], None)
            return _stopped_status()
        return {"status": "starting", "port": None, "pid": proc.pid, "command": entry["command"], "ready": False, "returnCode": None, "logTail": None}
    # 端口在手：探活确认（用户手动 kill / 崩溃场景翻成 stopped）。
    if not _probe(entry["port"]):
        _terminate(entry)
        _processes.pop(entry["workdir"], None)
        return _stopped_status()
    return {"status": "running", "port": entry["port"], "pid": proc.pid, "command": entry["command"], "ready": True, "returnCode": None, "logTail": None}


def _consume_output(entry: dict) -> None:
    """后台读 stdout（合并 stderr）：滚存日志（截断）。

    端口发现不在这里做——解析 Local: 行只是必要条件，探活确认由
    _discover_port / _live_status 做。"""
    proc: subprocess.Popen = entry["proc"]
    try:
        for raw in proc.stdout:
            line = raw.decode("utf-8", errors="replace")
            entry["log"] = (entry["log"] + line)[-STARTUP_LOG_MAX_BYTES:]
    except Exception:
        pass


def _discover_port(entry: dict) -> None:
    """发现 dev server 的监听端口：日志解析 Local: 行 → 探活确认。

    日志解析是主路径（Vite/webpack/Next 都会打 Local: 行）；端口扫描仅在
    日志超 15s 仍无端口行时兜底（自定义脚本吞输出）——避免抢在日志前
    误配用户本机已占用的端口。超时未发现交由 _live_status 翻 stopped。"""
    deadline = time.time() + READY_TIMEOUT_SECONDS
    scan_since = None  # 日志无端口行满 15s 后才启用扫描兜底
    while time.time() < deadline:
        # 1) 日志解析（主路径）
        m = _PORT_RE.search(entry["log"])
        if m:
            port = int(m.group(1))
            if _probe(port):
                entry["port"] = port
                return
        # 2) 端口扫描兜底（吞日志脚本场景；避开启动瞬间的既有占用）
        if scan_since is None and time.time() - entry["started_at"] > 15.0:
            scan_since = time.time()
        if scan_since is not None and time.time() - scan_since > 2.0:
            port = _scan_for_listener()
            if port and _probe(port):
                entry["port"] = port
                return
        # 进程已死：诊断交 _live_status
        if entry["proc"].poll() is not None:
            return
        time.sleep(0.5)


def _scan_for_listener() -> int | None:
    """扫常见 dev 端口段：返回第一个有监听的端口（无归属校验，尽力而为）。

    已知局限：若用户本机 3000 等端口被别的服务占着，可能误配端口——影响仅是
    预览显示错误页面，stop/清理仍按进程组，无泄漏；日志解析（路径 1）通常
    已给出正确端口，这里只是吞日志脚本的兜底。"""
    for port in (3000, 3001, 3002, 3003, 5173, 5174, 8080, 3300, 3301, 3302):
        if _probe(port):
            return port
    return None


def _terminate(entry: dict) -> None:
    """终止进程组（SIGTERM → 3s 后 SIGKILL 兜底）。"""
    proc: subprocess.Popen = entry["proc"]
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _probe(port: int, timeout: float = 0.3) -> bool:
    """端口探活：有监听即视为健康（够用且零依赖）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _node_dir_on_path() -> str:
    """PATH 前置 node 所在目录：npm 派生的子进程需要同前 node。"""
    node = shutil.which("node")
    if not node:
        return os.environ.get("PATH", "")
    return f"{Path(node).parent}{os.pathsep}{os.environ.get('PATH', '')}"

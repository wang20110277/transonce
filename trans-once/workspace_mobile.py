"""研发工作台「移动预览」层——flutter run 进程托管 + 屏幕镜像帧泵。

与 workspace_dev.py（Node dev server）并列的移动链路：选定工作目录是
Flutter / Android 项目时，后端拉起 `flutter run -d <deviceId>`（或
`flutter run -d chrome --web-port` 降级 Web 壳），预览区渲染：

- L1 真机/模拟器镜像：Android 侧 `adb exec-out screencap -p` 循环拍帧
  （1–4 fps 起步，够「确认界面长相」），MJPEG 流推给前端 `<img>` 直连；
- L2 Web 壳预览：flutter 的 web-dev-server 监听端口（日志解析发现，
  预览区 iframe 直连——复用 workspace_dev 的端口发现思路）。

设计要点（对齐 workspace_dev）：
- 每工作目录一个预览进程（key = 锚定后的绝对路径），重复启动幂等返回；
- 依赖缺口（.dart_tool 缺失 / pubspec.lock 与 pubspec.yaml 时间戳不一致）
  → 后台 `flutter pub get`，状态 installing，装完 status 自动拉起；
- 启动命令白名单（flutter run 形态），argv 列表拼接无 shell 插值；
- stop 单停、stop_all 供 lifespan 关停——进程是 uvicorn 子进程必须回收；
- 帧泵是 daemon 线程 + 环形缓冲（最新一帧优先，慢消费者不堆积）。

纯本地能力：本模块不含 HTTP / 租户语义，ValueError 是非法输入的唯一出口
（由路由层转 400）。
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path

# 允许的启动形态（前端传 mode：mirror = 设备镜像；web = flutter web 壳）。
ALLOWED_MODES = ("mirror", "web")

# flutter run 启动到 ready 的宽限（秒）：首帧出现前都算 starting。
READY_TIMEOUT_SECONDS = 180.0
# flutter pub get 超时（秒）：冷装依赖可能到分钟级。
PUBGET_TIMEOUT_SECONDS = 300.0
# 依赖自动 pub get 的最大重试次数（防死循环）。
PUBGET_MAX_ATTEMPTS = 2
# 启动日志上限（字节）：滚存。
STARTUP_LOG_MAX_BYTES = 512 * 1024
LOG_TAIL_BYTES = 8 * 1024
# 帧泵节流（秒）：拍帧间隔下限——adb screencap 单帧 100–300ms，1.5s 一帧
# 平衡 CPU 与流畅度（够确认界面长相；交互预览是 v2 的事）。
FRAME_INTERVAL_SECONDS = 1.5
# screencap 单次超时（秒）：拿不到帧就跳过本轮——实测模拟器单帧 3–4s
# （渲染慢），超时须盖过真实耗时，否则帧泵永远空转；让路主要靠 pending-tap
# 跳帧 + tap 侧重试，不靠压缩截图超时。
SCREENCAP_TIMEOUT_SECONDS = 8.0
# tap / wm size 命令超时（秒）：排队 + 执行，取帧让路后仍给足余量。
TAP_TIMEOUT_SECONDS = 12.0
# 单帧尺寸上限（字节）：异常大图（截图失败输出文本）丢弃。
FRAME_MAX_BYTES = 4 * 1024 * 1024

# flutter web-dev-server / dart debug 端口行解析。
_PORT_RE = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\]):(\d{4,5})")
# flutter run 设备就绪行（帧泵启动条件）。
_FLUTTER_READY_RE = re.compile(r"Flutter run key commands|Dart VM Service|is being served at")

_process_lock = threading.Lock()
# key = workdir（锚定后的绝对路径）→ 预览进程条目（含帧泵）。
_processes: dict[str, dict] = {}
# key = workdir → flutter pub get 安装任务。
_installs: dict[str, dict] = {}
# Android 交互让路计数（key = device_id → 在途 tap 数）：帧泵看到 >0 即跳过
# 本轮拍帧——adb server 对同一设备的命令是串行队列，screencap 长连接会把
# input tap 饿到超时。计数而非布尔：tap 成功后还挂一段「settle 窗口」（软渲
# 染模拟器 UI 反应慢），期间同样让路，连续点击自然叠加。
_PENDING_TAP_LOCK = threading.Lock()
_PENDING_TAP_COUNT: dict[str, int] = {}
# 设备分辨率缓存（key = device_id → (w, h)）：tap 不再每次 wm size 排队。
_SCREEN_SIZE_CACHE: dict[str, tuple[int, int]] = {}


def _mark_pending_tap(device_id: str, on: bool) -> None:
    """在途 tap 计数 ±1（on=True 置位，False 释放）。"""
    with _PENDING_TAP_LOCK:
        cur = _PENDING_TAP_COUNT.get(device_id, 0)
        _PENDING_TAP_COUNT[device_id] = max(0, cur + (1 if on else -1))


def _tap_pending(device_id: str) -> bool:
    with _PENDING_TAP_LOCK:
        return _PENDING_TAP_COUNT.get(device_id, 0) > 0


def _resolve_android_device_id() -> str | None:
    """找当前在线的 Android 模拟器 adb id（emulator-xxx 形态）。

    AVD 名拉起成功后 adb 才知道分配的端口号——这里扫 adb devices 取
    第一个在线模拟器。多模拟器同开时取列表首个（预览单会话语义）。"""
    import workspace_project

    result = workspace_project.list_devices()
    for item in result.get("items", []):
        if item.get("platform") == "android" and item.get("type") == "emulator" and item.get("id", "").startswith("emulator-"):
            return str(item["id"])
    return None


def start(workdir: Path, mode: str, device_id: str | None = None) -> dict:
    """启动移动预览（幂等 + 依赖自动闭环）。

    mode="mirror"：`flutter run -d <device_id> --machine -r`（--machine 输出
    JSON 行便于解析就绪信号；不传 --machine 时日志解析兜底）——Android 设备
    起帧泵 screencap 循环；iOS 模拟器起 xcrun simctl io 截图循环。
    mode="web"：`flutter run -d chrome --web-port 0`，日志解析端口，预览区
    iframe 直连（L2 降级）。
    Flutter 项目必须有 pubspec.yaml，否则 ValueError（原生 Android gradle
    链路 v1.5 再做，本模块只服务 flutter）。"""
    if mode not in ALLOWED_MODES:
        raise ValueError(f"不支持的预览形态「{mode}」——可选：{' / '.join(ALLOWED_MODES)}")
    if not (workdir / "pubspec.yaml").is_file():
        raise ValueError("该目录不是 Flutter 项目（缺 pubspec.yaml），移动预览暂只支持 Flutter 项目")

    key = str(workdir)
    # iOS 模拟器（UDID 形态）：flutter run 不自动 boot 关机状态的模拟器
    # （flutter_tools 设备发现只认 booted），先由平台引导 + 等就绪，否则
    # flutter 报 "No supported devices" 或首个 install 被 SIGTERM。放锁外：
    # bootstatus 冷启动可达数十秒，别阻塞 status 轮询（持有同一把锁）。
    if mode == "mirror" and device_id and re.fullmatch(r"[0-9A-Fa-f-]{36}", device_id):
        import workspace_project

        workspace_project._boot_simulator(device_id)
        workspace_project._wait_simulator_ready(device_id)
    # Android AVD 名形态（设备列表把未启动 AVD 也列出，id = AVD 名）：
    # flutter run 需要在线的 emulator-xxx，先 headless 拉起 + 等 boot 完成
    # （冷启动 30-90s），再把翻译后的 adb 设备 id 交给 flutter。拉起失败
    # 报可读错。emulator-xxx / 序列号形态原样直通（已在线/真机）。
    if mode == "mirror" and device_id and not (
        device_id.startswith("emulator-") or device_id.replace("-", "").isdigit()
    ) and not re.fullmatch(r"[0-9A-Fa-f-]{36}", device_id):
        import workspace_project

        if not workspace_project._boot_android_emulator(device_id):
            raise ValueError(
                f"Android 模拟器 {device_id} 启动超时——重试一次；仍失败请检查 AVD 磁盘/内存占用"
            )
        # 拉起后把 AVD 名翻译成 adb 设备 id（emulator-5554 形态）
        device_id = _resolve_android_device_id() or device_id
    with _process_lock:
        existing = _processes.get(key)
        if existing:
            current = _live_status(existing)
            if current["status"] != "stopped":
                # 幂等例外：同进程活着但目标（mode/device）变了 → 先停旧的
                # 再拉新的（2026-12-23 实测踩坑：旧的超时 web 预览会把新的
                # mirror 请求原样吞掉，用户以为切了模式实际还是旧预览）。
                same_target = existing.get("mode") == mode and (existing.get("device_id") or None) == (device_id or None)
                if same_target:
                    return current
                _terminate(existing)
                _processes.pop(key, None)

        # 依赖缺口：.dart_tool 缺失（没跑过 pub get）或 pubspec.lock 比声明旧。
        install = _installs.get(key)
        attempts = int((install or {}).get("attempts") or 0)
        if _needs_pubget(workdir) and not (install and install.get("running")) and attempts < PUBGET_MAX_ATTEMPTS:
            reason = "依赖未就绪（缺 .dart_tool 或 pubspec.yaml 有新变更）"
            _installs[key] = {
                "running": True, "ok": None, "log": "", "mode": mode,
                "device_id": device_id,
                "started_at": time.time(), "reason": reason,
                "attempts": attempts + 1,
            }
            threading.Thread(target=_run_pubget, args=(workdir,), daemon=True).start()
            return _stopped_like_status("installing", reason)

        # 命令组装（argv 列表，无 shell 插值）。
        argv = ["flutter", "run"]
        if mode == "web":
            argv += ["-d", "chrome", "--web-port", "0"]
        else:
            argv += ["-d", device_id or ""] if device_id else ["-d", "auto"]
        flutter = shutil.which("flutter")
        if flutter:
            argv[0] = flutter
        proc = subprocess.Popen(
            argv,  # noqa: S603 — argv 白名单形态，无 shell 插值
            cwd=str(workdir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env={**os.environ, "PATH": _flutter_dir_on_path()},
            start_new_session=True,
        )
        entry = {
            "proc": proc,
            "mode": mode,
            "device_id": device_id,
            "port": None,
            "command": " ".join(argv),
            "workdir": key,
            "started_at": time.time(),
            "log": "",
            "frame": None,           # 最新一帧（JPEG bytes）——镜像模式
            "frame_at": 0.0,
            "frames": 0,
            "pump": None,            # 帧泵线程 stop 事件
        }
        _processes[key] = entry
        if install is not None:
            install["attempts"] = 0
        threading.Thread(target=_consume_output, args=(entry,), daemon=True).start()
        if mode == "web":
            threading.Thread(target=_discover_port, args=(entry,), daemon=True).start()
        else:
            threading.Thread(target=_pump_frames, args=(entry,), daemon=True).start()
        return _live_status(entry)


def status(workdir: Path) -> dict:
    """指定工作目录的移动预览状态（含帧计数与端口）。

    install 失败记录不压过活进程：flutter 软链修好等场景下，start()
    已把进程拉起来（帧泵在跑），旧失败残留只作历史信息丢弃——
    否则前端轮询永远 stopped，镜像渲染不出来。"""
    key = str(workdir)
    with _process_lock:
        entry = _processes.get(key)
        if entry:
            live = _live_status(entry)
            _installs.pop(key, None)  # 有 entry 就清 install 残留（活/停都清）
            return live
        install = _installs.get(key)
        if install and install.get("running"):
            return _stopped_like_status("installing", install.get("reason"))
        if install and install.get("ok") is False:
            result = _stopped_like_status("stopped", "依赖安装失败（flutter pub get）")
            result["logTail"] = f"flutter pub get 失败：\n{(install.get('log') or '')[-LOG_TAIL_BYTES:]}"
            return result
        if install and install.get("ok") is True:
            # pub get 完成：锁外重入 start 自动拉起（见 workspace_dev.status 同款注释）。
            resume = install.get("mode") or "mirror"
            device = install.get("device_id")
            _process_lock.release()
            try:
                return start(workdir, resume, device)
            finally:
                _process_lock.acquire()
        return _stopped_like_status("stopped", None)


def stop(workdir: Path) -> dict:
    """停止单个目录的移动预览（幂等）：flutter run 进程 + 视频流 +
    该会话设备的模拟器（防资源占用——软渲染模拟器常驻 20-40% CPU）。"""
    key = str(workdir)
    devices: list[str] = []
    with _process_lock:
        entry = _processes.get(key)
        if entry:
            _terminate(entry)
            devices.append(entry.get("device_id") or "")
            _processes.pop(key, None)
    stream_stop(workdir)
    for device_id in devices:
        _shutdown_device(device_id)
    return _stopped_like_status("stopped", None)


def stop_all() -> None:
    """停止全部移动预览——lifespan 关停钩子，杜绝进程泄漏（含模拟器回收）。"""
    devices: list[str] = []
    with _process_lock:
        for entry in list(_processes.values()):
            _terminate(entry)
            devices.append(entry.get("device_id") or "")
        _processes.clear()
    for key in list(_STREAMS.keys()):
        try:
            stream_stop(Path(key))
        except Exception:  # noqa: BLE001 — 关停兜底，单会话失败不拖垮其余
            pass
    for device_id in devices:
        _shutdown_device(device_id)


def _shutdown_device(device_id: str) -> None:
    """关闭模拟器（防资源占用）：Android `adb emu kill`；iOS `simctl shutdown`。

    只关模拟器（emulator-* / UDID 形态）——真机（序列号）绝不碰。
    幂等：设备已关/掉线时命令失败静默忽略。"""
    try:
        if device_id.startswith("emulator-") or (device_id and device_id.replace("-", "").isdigit()):
            subprocess.run(
                ["adb", "-s", device_id, "emu", "kill"],  # noqa: S603 — argv 白名单
                capture_output=True, timeout=10, check=False,
            )
        elif device_id and re.fullmatch(r"[0-9A-Fa-f-]{36}", device_id):
            subprocess.run(
                ["xcrun", "simctl", "shutdown", device_id],  # noqa: S603 — argv 白名单
                capture_output=True, timeout=15, check=False,
            )
    except (subprocess.TimeoutExpired, OSError, FileNotFoundError):
        pass  # 关停兜底：模拟器已关/工具缺席，静默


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


def latest_frame(workdir: Path) -> bytes | None:
    """最新一帧（镜像模式；无帧/未启动返回 None）。流端点据此取帧。"""
    key = str(workdir)
    with _process_lock:
        entry = _processes.get(key)
        if not entry:
            return None
        return entry.get("frame")


def tap(workdir: Path, x: float, y: float) -> dict:
    """镜像预览交互：把镜像相对坐标 (0..1) 点击到设备屏幕。

    平台分链路（镜像的设备类型由 device_id 形态判定）：

    - Android（emulator-xxx / 序列号）：`adb -s <id> shell input tap x y`
      ——官方触控注入，后台直达（InputManager 层），零弹窗、零焦点依赖，
      与帧泵（screencap）同一条 adb 通道。坐标按设备实际分辨率换算：
      `adb shell wm size` → "Physical size: 1080x2400"。

    - iOS 模拟器（UDID）：simctl 无触控子命令，合成鼠标事件只投焦点
      窗口（CGEventPostToPid / targetUnixProcessID / 移窗全部实测无效），
      唯一可靠链路：记原前台 app → activate Simulator → 350ms →
      CGEvent 点击（bin/tap）→ 350ms → activate 还原原前台 app。
      窗口短暂到前台 <1s 后自动退回。

    坐标语义统一：x/y 是相对镜像画面的 0..1，按目标设备分辨率/屏幕
    区域换算成绝对像素后注入。"""
    key = str(workdir)
    with _process_lock:
        entry = _processes.get(key)
    if not entry or entry.get("mode") != "mirror":
        raise ValueError("移动预览未在镜像模式运行——先启动镜像预览再交互")
    device_id = entry.get("device_id") or ""
    if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
        raise ValueError("点击坐标越界（应为 0..1 相对坐标）")

    if device_id.startswith("emulator-") or (device_id and device_id.replace("-", "").isdigit()):
        return _tap_android(device_id, x, y)
    if re.fullmatch(r"[0-9A-Fa-f-]{36}", device_id):
        return _tap_ios_simulator(x, y)
    raise ValueError("无法识别镜像设备类型——交互暂支持 Android 设备与 iOS 模拟器")


def _tap_android(device_id: str, x: float, y: float) -> dict:
    """Android 链路：adb input tap（后台注入，无窗口/焦点依赖）。

    通道协调（2026-12-23 修复「没法交互」）：adb server 对同一设备的 shell
    命令是串行队列，帧泵每 1.5s 一轮 `exec-out screencap` 长连接会占住队列，
    tap 的 wm size/input tap 排队 5s 超时 → 500 → 前端点击无响应。三个手段：
    1. pending-tap 标记：tap 全程置位，帧泵看到即跳过本轮拍帧（让路）；
    2. 分辨率缓存（_SCREEN_SIZE_CACHE）：wm size 只查一次，tap 只剩一条命令；
    3. 超时 12s + 失败自动重试一次（帧泵正在流式拍帧时也能挤过去）。"""
    adb = shutil.which("adb")
    if not adb:
        raise ValueError("宿主机未安装 adb 命令——Android 交互注入需要 platform-tools")
    # 分辨率发现（wm size）：带缓存（分辨率不常变），失败用帧图 9:19.5 兜底
    # 比例不合适——直接报错更诚实。
    _mark_pending_tap(device_id, True)
    try:
        cached = _SCREEN_SIZE_CACHE.get(device_id)
        if cached:
            w, h = cached
        else:
            w, h = _wm_size(adb, device_id)
            _SCREEN_SIZE_CACHE[device_id] = (w, h)
        abs_x, abs_y = int(w * x), int(h * y)
        last_rc: int | None = None
        for _attempt in range(2):
            proc = subprocess.run(
                [adb, "-s", device_id, "shell", "input", "tap", str(abs_x), str(abs_y)],  # noqa: S603 — argv 白名单
                capture_output=True, timeout=TAP_TIMEOUT_SECONDS, check=False,
            )
            last_rc = proc.returncode
            if proc.returncode == 0:
                # 成功：pending 计数交给 settle timer 延迟释放（见其 docstring）。
                _schedule_tap_settle(device_id)
                return {"ok": True, "x": abs_x, "y": abs_y, "settle": POST_TAP_SETTLE_SECONDS}
        raise ValueError(f"点击注入失败（adb input tap exit {last_rc}）")
    except Exception:
        _mark_pending_tap(device_id, False)  # 失败路径：立刻释放（无 settle）
        raise


# 注入后等 UI 反应的静默窗口（秒）：软渲染模拟器（headless + swiftshader
# + debug JIT）一帧可慢到十几秒（实测 2.5–25s），帧泵若立刻拍帧只能拍到
# 「点击前」画面，前端看到的就是「点了没反应」。tap 返回后保持 pending
# 计数一小段时间（后台定时释放，不阻塞 HTTP 响应），让下一帧拍到的是
# 点击后的新画面。
POST_TAP_SETTLE_SECONDS = 6.0


def _schedule_tap_settle(device_id: str) -> None:
    """tap 成功后延迟释放 pending 计数：期间帧泵跳过拍帧（等 UI 反应）。"""
    def _release() -> None:
        time.sleep(POST_TAP_SETTLE_SECONDS)
        _mark_pending_tap(device_id, False)

    threading.Thread(target=_release, daemon=True).start()


def _wm_size(adb: str, device_id: str) -> tuple[int, int]:
    """设备分辨率（adb shell wm size），超时放宽（帧泵并发时排队久）。"""
    proc = subprocess.run(
        [adb, "-s", device_id, "shell", "wm", "size"],  # noqa: S603 — argv 白名单
        capture_output=True, timeout=TAP_TIMEOUT_SECONDS, check=False, text=True,
    )
    m = re.search(r"(\d+)x(\d+)", proc.stdout or "")
    if proc.returncode != 0 or not m:
        raise ValueError(f"无法读取设备分辨率（adb wm size）——设备在线吗？{device_id}")
    return int(m.group(1)), int(m.group(2))


def _tap_ios_simulator(x: float, y: float) -> dict:
    """iOS 模拟器链路：activate → CGEvent 注入 → 还焦点（详见 tap 文档）。"""
    bounds = _simulator_screen_bounds()
    if bounds is None:
        raise ValueError("无法定位 Simulator 窗口屏幕区域——请确保 Simulator.app 已打开")
    sx, sy, sw, sh = bounds
    abs_x, abs_y = sx + sw * x, sy + sh * y

    tap_bin = Path(__file__).parent / "bin" / "tap"
    if not tap_bin.is_file():
        raise ValueError("交互注入工具缺失（trans-once/bin/tap）——请重新构建部署")
    # 记住原前台 app（注入完还焦点，Simulator 只短暂到前台）。
    prev_app = _frontmost_bundle_id()
    # 前台化 + 注入（activate 是必要的：CGEvent 按焦点路由）。
    subprocess.run(
        ["osascript", "-e", 'tell application "Simulator" to activate'],  # noqa: S603 — 固定脚本
        capture_output=True, timeout=5, check=False,
    )
    time.sleep(0.35)
    proc = subprocess.run(
        [str(tap_bin), str(abs_x), str(abs_y)],  # noqa: S603 — argv 白名单（自家二进制）
        capture_output=True, timeout=5, check=False,
    )
    if proc.returncode != 0:
        raise ValueError(f"点击注入失败（exit {proc.returncode}）")
    # 还原焦点（mouseup 后 350ms 再还，事件序列已完整投递——实测 3 轮
    # tab 交替 100% 命中）。Simulator 是原前台（用户正点镜像里的它）就不折腾。
    if prev_app and prev_app != "com.apple.Simulator":
        time.sleep(0.35)
        subprocess.run(
            ["osascript", "-e", f'tell application id "{prev_app}" to activate'],  # noqa: S603 — 固定脚本
            capture_output=True, timeout=5, check=False,
        )
    return {"ok": True, "x": round(abs_x, 1), "y": round(abs_y, 1)}


def _frontmost_bundle_id() -> str | None:
    """当前前台应用的 bundle id（None = 查询失败）。"""
    script = (
        'tell application "System Events" to get bundle identifier of '
        "first application process whose frontmost is true"
    )
    try:
        proc = subprocess.run(
            ["osascript", "-e", script],  # noqa: S603 — 固定脚本
            capture_output=True, timeout=5, check=False, text=True,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    return (proc.stdout or "").strip() or None


def _simulator_screen_bounds() -> tuple[int, int, int, int] | None:
    """Simulator 窗口的模拟器屏幕区域（屏幕坐标）：System Events AXGroup。

    布局实测（Xcode 15.2）：window 1 的第 5 个 UI 元素是 AXGroup（即
    模拟器屏幕，不含工具栏/标题栏）。失败返回 None（窗口未开/辅助权限）。"""
    script = (
        'tell application "System Events"\n'
        '  tell process "Simulator"\n'
        '    tell window 1\n'
        "      get {position, size} of UI element 5\n"
        "    end tell\n"
        "  end tell\n"
        "end tell"
    )
    try:
        proc = subprocess.run(
            ["osascript", "-e", script],  # noqa: S603 — 固定脚本
            capture_output=True, timeout=5, check=False, text=True,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    # 输出形如 "565, 113, 309, 670"
    try:
        parts = [int(v.strip()) for v in (proc.stdout or "").split(",")]
        if len(parts) != 4:
            return None
        return parts[0], parts[1], parts[2], parts[3]
    except ValueError:
        return None


# --- 内部工具 ------------------------------------------------------------


def _needs_pubget(workdir: Path) -> bool:
    """依赖就绪判定：.dart_tool 目录缺失，或 pubspec.lock 比 pubspec.yaml 旧
    （Agent 改了依赖声明没跑 pub get——对齐 workspace_dev 的缺口检测语义）。"""
    if not (workdir / ".dart_tool").is_dir():
        return True
    lock = workdir / "pubspec.lock"
    pubspec = workdir / "pubspec.yaml"
    try:
        return lock.stat().st_mtime < pubspec.stat().st_mtime
    except OSError:
        return True


def _run_pubget(workdir: Path) -> None:
    """后台跑 flutter pub get，进度写 _installs 供 status 轮询。"""
    key = str(workdir)
    try:
        proc = subprocess.run(
            ["flutter", "pub", "get"],  # noqa: S603 — argv 白名单
            cwd=str(workdir), capture_output=True, text=True, timeout=PUBGET_TIMEOUT_SECONDS,
            env={**os.environ, "PATH": _flutter_dir_on_path()},
        )
        ok = proc.returncode == 0
        log = (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired:
        ok, log = False, f"flutter pub get 超时（{PUBGET_TIMEOUT_SECONDS}s）"
    except FileNotFoundError:
        ok, log = False, "宿主机未安装 flutter 命令"
    except Exception as exc:  # noqa: BLE001 — 安装失败带回原因而不是炸 status
        ok, log = False, f"flutter pub get 执行失败：{exc}"
    with _process_lock:
        prev = _installs.get(key) or {}
        _installs[key] = {**prev, "running": False, "ok": ok, "log": log}


def _consume_output(entry: dict) -> None:
    """后台读 stdout（合并 stderr）：滚存日志（截断）+ 就绪信号解析。"""
    proc: subprocess.Popen = entry["proc"]
    try:
        for raw in proc.stdout:
            line = raw.decode("utf-8", errors="replace")
            entry["log"] = (entry["log"] + line)[-STARTUP_LOG_MAX_BYTES:]
            if entry.get("port") is None and entry["mode"] == "web":
                m = _PORT_RE.search(line)
                if m:
                    entry["port"] = int(m.group(1))
    except Exception:  # noqa: BLE001 — 读流断开只影响日志，不终止进程
        pass


def _discover_port(entry: dict) -> None:
    """web 模式端口发现兜底：整段日志正则重扫（flutter 偶发慢打端口行）。"""
    deadline = time.time() + READY_TIMEOUT_SECONDS
    while time.time() < deadline:
        if entry["proc"].poll() is not None:
            return
        if entry.get("port") is None:
            m = _PORT_RE.search(entry["log"])
            if m:
                entry["port"] = int(m.group(1))
                return
        time.sleep(0.5)


def _pump_frames(entry: dict) -> None:
    """镜像模式帧泵：循环拍帧写 entry["frame"]（环形一格，慢消费者不堆积）。

    Android：`adb -s <id> exec-out screencap -p`（PNG，直接推——浏览器 <img>
    原生解 PNG；MJPEG 分帧在流端点做转码懒招：PNG 帧 boundary 透传即可，
    实际用 multipart/x-mixed-replace + image/jpeg 需转码——权衡后 v1 直接
    推 PNG 并声明 image/png 逐帧（`<img>` 会自动刷新整图）改用长轮询接口
    简化为 latest_frame 拉取 + 前端定时刷新；iOS：xcrun simctl io <udid>
    screenshot。帧间隔 FRAME_INTERVAL_SECONDS 节流。"""
    import workspace_project

    dev_id = entry.get("device_id") or ""
    platform = None
    # 设备平台判定：flutter 设备 id 约定（emulator-* / 设备序列号 = android；
    # UDID（UUID 形态）= ios 模拟器）。查不到就尝试两侧工具。
    if dev_id.startswith("emulator-") or (dev_id and "-" in dev_id and dev_id.replace("-", "").isdigit()):
        platform = "android"
    elif re.fullmatch(r"[0-9A-F-]{36}", dev_id or ""):
        platform = "ios"
    chains = workspace_project.toolchains()
    if platform is None:
        if chains["adb"]:
            platform = "android"
        elif dev_id and chains["xcodebuild"]:
            platform = "ios"
    if platform is None or (platform == "android" and not chains.get("adb")) or (platform == "ios" and not chains.get("xcodebuild")):
        # 平台不可判定 / 工具链缺席：帧泵无事可做，直接挂 stop 事件退出
        # （start 传来的设备 id 形态不可识别时避免每 1.5s 空转一轮工具调用）。
        stop_event = threading.Event()
        entry["pump"] = stop_event
        return
    stop_event = threading.Event()
    entry["pump"] = stop_event
    try:
        while not stop_event.is_set() and entry["proc"].poll() is None:
            # 交互让路（Android）：有 tap 在途时跳过本轮拍帧——adb server 对
            # 同一设备的命令串行排队，screencap 占住通道会把 input tap 饿到
            # 超时（用户点击镜像无响应）。交互通常 <1s，跳一两帧无感。
            if platform == "android" and _tap_pending(dev_id):
                stop_event.wait(0.3)
                continue
            frame = _capture_frame(dev_id, platform, chains)
            if frame:
                entry["frame"] = frame
                entry["frame_at"] = time.time()
                entry["frames"] = int(entry.get("frames") or 0) + 1
            else:
                # 连续取不到帧（设备掉线/截图失败）：指数退避到 5s，避免
                # 每拍都空跑子进程；取到帧即复位节奏。
                entry["misses"] = int(entry.get("misses") or 0) + 1
            wait = FRAME_INTERVAL_SECONDS if frame else min(FRAME_INTERVAL_SECONDS * (1 + int(entry.get("misses") or 0)), 5.0)
            if frame:
                entry["misses"] = 0
            stop_event.wait(wait)
    except Exception:  # noqa: BLE001 — 帧泵崩溃不影响预览进程
        pass


def _capture_frame(dev_id: str, platform: str | None, chains: dict) -> bytes | None:
    """单帧捕获：Android 走 adb screencap；iOS 模拟器走 simctl screenshot。"""
    if platform == "android" and chains.get("adb"):
        return _screencap_adb(dev_id)
    if platform == "ios" and chains.get("xcodebuild"):
        return _screenshot_simctl(dev_id)
    return None


def _screencap_adb(dev_id: str) -> bytes | None:
    argv = ["adb"]
    if dev_id:
        argv += ["-s", dev_id]
    argv += ["exec-out", "screencap", "-p"]
    try:
        proc = subprocess.run(
            argv,  # noqa: S603 — argv 白名单形态
            capture_output=True, timeout=SCREENCAP_TIMEOUT_SECONDS, check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    data = proc.stdout or b""
    if proc.returncode != 0 or not data.startswith(b"\x89PNG") or len(data) > FRAME_MAX_BYTES:
        return None
    return data


def _screenshot_simctl(udid: str) -> bytes | None:
    if not udid:
        return None
    try:
        proc = subprocess.run(
            ["xcrun", "simctl", "io", udid, "screenshot", "-"],  # noqa: S603 — argv 白名单
            capture_output=True, timeout=10, check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    data = proc.stdout or b""
    if proc.returncode != 0 or not data.startswith(b"\x89PNG") or len(data) > FRAME_MAX_BYTES:
        return None
    return data


def _live_status(entry: dict) -> dict:
    proc: subprocess.Popen = entry["proc"]
    if proc.poll() is not None:
        return {
            "status": "stopped", "mode": entry["mode"], "port": entry["port"],
            "pid": None, "command": entry["command"], "ready": False,
            "returnCode": proc.returncode,
            "logTail": entry["log"][-LOG_TAIL_BYTES:], "reason": None,
            "deviceId": entry.get("device_id"), "frames": entry.get("frames") or 0,
        }
    if entry["mode"] == "web":
        ready = entry.get("port") is not None
        if not ready and time.time() - entry["started_at"] > READY_TIMEOUT_SECONDS:
            # web 壳同样要超时兜底：flutter 拉的 Chrome 调试实例若中途被杀
            # （进程组级联 / 浏览器崩溃），dart 父进程会永远停在
            # "Waiting for connection from debug service"——曾经只有 mirror
            # 分支有超时，web 卡 starting 十几分钟不翻 stopped。
            _terminate(entry)
            _processes.pop(entry["workdir"], None)
            return _stopped_like_status("stopped", f"启动超时（{int(READY_TIMEOUT_SECONDS)}s 内未发现 Web 壳端口）")
        return {
            "status": "running" if ready else "starting", "mode": "web",
            "port": entry["port"], "pid": proc.pid, "command": entry["command"],
            "ready": ready, "returnCode": None, "logTail": None, "reason": None,
            "deviceId": None, "frames": 0,
        }
    # 镜像模式：有帧即 running。
    ready = (entry.get("frames") or 0) > 0
    if not ready and time.time() - entry["started_at"] > READY_TIMEOUT_SECONDS:
        _terminate(entry)
        _processes.pop(entry["workdir"], None)
        return _stopped_like_status("stopped", f"启动超时（{int(READY_TIMEOUT_SECONDS)}s 内未出现首帧）")
    return {
        "status": "running" if ready else "starting", "mode": "mirror",
        "port": None, "pid": proc.pid, "command": entry["command"],
        "ready": ready, "returnCode": None, "logTail": None, "reason": None,
        "deviceId": entry.get("device_id"), "frames": entry.get("frames") or 0,
    }


def _stopped_like_status(status: str, reason: str | None) -> dict:
    return {
        "status": status, "mode": None, "port": None, "pid": None,
        "command": None, "ready": False, "returnCode": None,
        "logTail": None, "reason": reason, "deviceId": None, "frames": 0,
    }


def _terminate(entry: dict) -> None:
    """终止进程组 + 帧泵线程（SIGTERM → 3s 后 SIGKILL 兜底）。"""
    pump = entry.get("pump")
    if pump is not None:
        pump.set()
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


def _flutter_dir_on_path() -> str:
    """PATH 前置 flutter 所在目录：子进程需要同前 flutter/dart。"""
    flutter = shutil.which("flutter")
    if not flutter:
        return os.environ.get("PATH", "")
    return f"{Path(flutter).parent}{os.pathsep}{os.environ.get('PATH', '')}"


# --- 实时视频流镜像（L1+，2026-12-24）-------------------------------------
#
# 背景：PNG 帧泵（screencap 长轮询）在软渲染模拟器上端到端 8–10s 出图，
# 根因是「截图进程冷启动 + PNG 压缩 + 前端轮询间隔」三段开销。换
# screenrecord H264 流后实测：tap 注入后 1.6–4s 增量数据就进流（编码器
# 常驻，只编码变化帧——静止画面零流量），画面更新无需等任何轮询节拍。
#
# 架构：Android `adb exec-out screenrecord --output-format=h264`（--time-limit
# 到期自动重启循环，单段上限 179s 避开 3min 硬限）→ 后端透传 H264 裸流
# （annexb：SPS/PPS/IDR 起头，P 帧增量）→ SSE 分块推送 → 前端 WebCodecs
# VideoDecoder 解码 → canvas 渲染。点击交互与流共存（tap 走 adb 串行队列
# 与 exec-out 独立通道，实测不互相饿死）。
#
# iOS 模拟器：simctl recordVideo 不支持 stdout（QuickTime 容器 + 必须
# SIGINT 收尾才落盘，无实时性），保持 PNG 帧泵路径不动。

# H264 流会话表：key = workdir → {proc, stop_event, subscribers, lock}
# subscribers 是「读出流历史 + 逐块读取」的消费者队列（SSE 端点注册/注销）。
_STREAMS: dict[str, dict] = {}
_STREAMS_LOCK = threading.Lock()

# 流历史缓冲上限（字节）：新订阅者先收这段再进实时段（无历史则首屏要等
# 下一帧——静止画面可能很久不出帧）。SPS+PPS+IDR 约 20KB，64KB 足够。
_STREAM_HISTORY_BYTES = 64 * 1024

# screenrecord 单段时间上限（秒）：3min 硬限内留余量，到期 bash 循环重启。
_SCREENRECORD_SEGMENT_SECONDS = 179


def stream_start(workdir: Path, device_id: str) -> dict:
    """启动（或复用）指定设备的 H264 镜像流，返回会话信息。

    只支持 Android（emulator-* / 序列号）；iOS 模拟器走不了 exec-out
    screenrecord，调用方应回退 PNG 帧泵。"""
    key = str(workdir)
    adb = shutil.which("adb")
    if not adb:
        raise ValueError("宿主机未安装 adb 命令——视频流镜像需要 platform-tools")
    if not (device_id.startswith("emulator-") or (device_id and device_id.replace("-", "").isdigit())):
        raise ValueError("视频流镜像暂只支持 Android 设备（iOS 模拟器请用帧镜像模式）")

    with _STREAMS_LOCK:
        session = _STREAMS.get(key)
        if session and session["proc"].poll() is None:
            session["refs"] += 1
            return {"ok": True, "codec": "h264", "reused": True}

        # bash 循环包 screenrecord：单段 179s 到期自动续段（annexb 每段
        # 重新发 SPS/PPS/IDR，前端解码器无感接续）。
        loop = (
            "while true; do "
            f'"{adb}" -s {device_id} exec-out screenrecord '
            "--output-format=h264 "
            f"--time-limit {_SCREENRECORD_SEGMENT_SECONDS} "
            "--bit-rate 800000 --size 540x1200 - 2>/dev/null || true; "
            "sleep 1; done"
        )
        proc = subprocess.Popen(
            ["/bin/bash", "-c", loop],  # noqa: S603 — 固定 argv 模板 + adb 绝对路径
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        session = {
            "proc": proc,
            "device_id": device_id,
            "refs": 1,
            "history": bytearray(),
            "subscribers": [],  # 每个 = {queue, event}
        }
        _STREAMS[key] = session
        threading.Thread(target=_stream_pump, args=(key,), daemon=True).start()
        return {"ok": True, "codec": "h264", "reused": False}


def stream_subscribe(workdir: Path) -> object:
    """订阅流：返回逐块产出 bytes 的生成器（含历史缓冲回放）。

    生成器随会话结束/停止自然终止——SSE 端点 for-in 消费即可。"""
    import queue

    key = str(workdir)
    with _STREAMS_LOCK:
        session = _STREAMS.get(key)
        if not session or session["proc"].poll() is not None:
            raise ValueError("视频流未启动——先启动流镜像再订阅")
        q: queue.Queue = queue.Queue(maxsize=256)
        session["subscribers"].append(q)
    # 历史回放（锁外拷贝，避免长时间持锁）
    history = bytes(session["history"])

    def _gen():
        try:
            if history:
                # 历史按 16KB 分块吐出（SSE data 块尺寸友好）
                for i in range(0, len(history), 16384):
                    yield history[i:i + 16384]
            while True:
                try:
                    chunk = q.get(timeout=30)
                except queue.Empty:
                    # 心跳空块：SSE 端点转 comment 行，保连接
                    yield b""
                    continue
                if chunk is None:
                    return
                yield chunk
        finally:
            with _STREAMS_LOCK:
                s = _STREAMS.get(key)
                if s:
                    try:
                        s["subscribers"].remove(q)
                    except ValueError:
                        pass

    return _gen()


def stream_stop(workdir: Path) -> None:
    """停止流会话（幂等）：杀 screenrecord 循环 + 唤醒所有订阅者退出。"""
    key = str(workdir)
    with _STREAMS_LOCK:
        session = _STREAMS.pop(key, None)
        if not session:
            return
        session["refs"] = 0
        for q in session["subscribers"]:
            q.put(None)  # 唤醒订阅生成器退出
        session["subscribers"].clear()
        proc = session["proc"]
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass


def stream_status(workdir: Path) -> dict:
    """流会话状态（供 status 聚合与前端提示）。"""
    key = str(workdir)
    with _STREAMS_LOCK:
        session = _STREAMS.get(key)
        if not session:
            return {"active": False}
        return {
            "active": session["proc"].poll() is None,
            "codec": "h264",
            "subscribers": len(session["subscribers"]),
            "historyBytes": len(session["history"]),
        }


def _stream_pump(key: str) -> None:
    """流泵线程：adb stdout → 历史环形缓冲 + 分发全部订阅者。"""
    import fcntl
    import queue as _queue
    import select as _select

    with _STREAMS_LOCK:
        session = _STREAMS.get(key)
        if not session:
            return
        proc = session["proc"]
    # 读 fd 用 select 非阻塞轮询，进程退出即结束
    fd = proc.stdout.fileno()
    fl = fcntl.fcntl(fd, fcntl.F_GETFL)
    fcntl.fcntl(fd, fcntl.F_SETFL, fl | os.O_NONBLOCK)
    while True:
        with _STREAMS_LOCK:
            session = _STREAMS.get(key)
        if not session:
            return  # 会话被 stop
        if proc.poll() is not None:
            # bash 循环进程意外退出（adb 掉线等）：清会话并唤醒订阅者
            with _STREAMS_LOCK:
                if _STREAMS.get(key) is session:
                    _STREAMS.pop(key, None)
                    for q in session["subscribers"]:
                        q.put(None)
                    session["subscribers"].clear()
            return
        try:
            r, _, _ = _select.select([fd], [], [], 0.5)
            if not r:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                time.sleep(0.2)
                continue
            with _STREAMS_LOCK:
                session["history"].extend(chunk)
                if len(session["history"]) > _STREAM_HISTORY_BYTES:
                    del session["history"][: len(session["history"]) - _STREAM_HISTORY_BYTES]
                for q in list(session["subscribers"]):
                    try:
                        q.put_nowait(chunk)
                    except _queue.Full:
                        pass  # 慢消费者丢块（有历史缓冲兜底，解码器可容错）
        except OSError:
            time.sleep(0.5)

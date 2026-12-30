"""研发工作台「项目类型识别 + 移动设备发现」层——纯函数模块。

本地工作台的 Studio 形态切换（Web / Android / iOS）需要两个只读事实：

1. **项目类型**：选定目录是什么技术栈（web / flutter / android / ios / rn），
   供前端自动切形态与运行命令面板。判定只看磁盘证据文件，不执行项目代码。
2. **移动设备**：宿主机上 flutter / adb 能看到哪些在线设备（模拟器或真机），
   供预览面板的设备下拉。子进程调用一律 argv 白名单 + 短超时 + 无 shell，
   工具链不存在时返回空列表而不是报错（前端据此展示引导安装）。

纯本地能力：本模块不含 HTTP / 租户语义，ValueError 是非法输入的唯一出口
（由路由层转 400），与 workspace_fs / workspace_git 同一约定。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

# 设备发现子进程的超时（秒）：工具不存在会 FileNotFoundError，慢也只是几秒。
DEVICE_TIMEOUT_SECONDS = 8.0
# flutter devices 单独收紧（秒）：flutter_tools 冷启动实测 25s+（扫 pub cache +
# analytics），超时就丢弃 flutter 侧结果——adb(0.1s)/simctl(1s) 兜底足够，
# 不能让设备发现整体被拖到 10s+（前端空态误导「检测不到设备」）。
FLUTTER_DEVICES_TIMEOUT_SECONDS = 3.0

# form → Studio 形态（flutter 项目双端可预览，前端默认按 android 面板展示）。
FORM_TO_STUDIO_FORM = {"web": "web", "rn": "web", "flutter": "android", "android": "android", "ios": "ios"}

# form → 工作台插件建议（安装制下只作「建议安装/切换」提示，不强制）。
# web/flutter/android/ios/rn 都归 dev（开发工作台）；游戏引擎目录归 game
# ——game 插件已从注册表退役（升级为 business），建议值保留 game 语义但
# 前端 pluginById 查不到时不弹建议（WorkbenchSlot 已有该容错）。
FORM_TO_WORKBENCH = {
    "web": "dev", "rn": "dev", "flutter": "dev", "android": "dev", "ios": "dev",
    "godot": "game", "unity": "game", "unreal": "game",
}


def detect_project_type(workdir: Path) -> dict:
    """识别工作目录的技术栈（顺序判定，命中即返回）。

    返回 {"form": "web"|"flutter"|"android"|"ios"|"rn"|"godot"|"unity"|"unreal",
          "studioForm": "web"|"android"|"ios",
          "workbench": "dev"|"game",
          "confidence": "high"|"low",
          "evidence": [证据文件相对路径],
          "suggestedCommand": str}
    空目录/无法判定 → web + low（Studio 默认形态）。"""
    evidence: list[str] = []

    # 游戏引擎：godot（project.godot）/ unity（ProjectSettings）/
    # unreal（*.uproject）——归 game 工作台（安装制下仅作建议）。
    if (workdir / "project.godot").is_file():
        return {
            "form": "godot", "studioForm": "web", "workbench": "game", "confidence": "high",
            "evidence": ["project.godot"],
            "suggestedCommand": "godot --path .",
        }
    if (workdir / "ProjectSettings" / "ProjectVersion.txt").is_file():
        return {
            "form": "unity", "studioForm": "web", "workbench": "game", "confidence": "high",
            "evidence": ["ProjectSettings/ProjectVersion.txt"],
            "suggestedCommand": "unity-editor -project .",
        }
    try:
        for child in workdir.iterdir():
            if child.is_file() and child.name.lower().endswith(".uproject"):
                return {
                    "form": "unreal", "studioForm": "web", "workbench": "game", "confidence": "high",
                    "evidence": [child.name],
                    "suggestedCommand": "open " + child.name,
                }
    except OSError:
        pass

    # Flutter：pubspec.yaml 声明 flutter 依赖（sdk: flutter 或 flutter 包名）。
    pubspec = workdir / "pubspec.yaml"
    if pubspec.is_file():
        try:
            text = pubspec.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        if "flutter:" in text or "sdk: flutter" in text:
            return {
                "form": "flutter", "studioForm": "android", "workbench": "dev", "confidence": "high",
                "evidence": ["pubspec.yaml"],
                "suggestedCommand": "flutter run",
            }
        evidence.append("pubspec.yaml")

    # 原生 Android：任一 gradle 工程证据。
    for rel in ("gradlew", "settings.gradle", "settings.gradle.kts", "build.gradle", "build.gradle.kts"):
        if (workdir / rel).is_file():
            return {
                "form": "android", "studioForm": "android", "workbench": "dev", "confidence": "high",
                "evidence": [rel],
                "suggestedCommand": "./gradlew installDebug",
            }
    if (workdir / "app" / "build.gradle").is_file() or (workdir / "app" / "build.gradle.kts").is_file():
        return {
            "form": "android", "studioForm": "android", "workbench": "dev", "confidence": "high",
            "evidence": ["app/build.gradle"],
            "suggestedCommand": "./gradlew installDebug",
        }
    # AndroidManifest 顶层（无 gradle 的纯视图项目罕见，仍算证据）。
    if (workdir / "app" / "src" / "main" / "AndroidManifest.xml").is_file():
        return {
            "form": "android", "studioForm": "android", "workbench": "dev", "confidence": "low",
            "evidence": ["app/src/main/AndroidManifest.xml"],
            "suggestedCommand": "./gradlew installDebug",
        }

    # iOS（Xcode）：*.xcodeproj / *.xcworkspace 目录（排除 build 产物目录里嵌的）。
    try:
        children = list(workdir.iterdir())
    except OSError:
        children = []
    for child in children:
        name = child.name.lower()
        if child.is_dir() and (name.endswith(".xcodeproj") or name.endswith(".xcworkspace")) and name != "pod.xcodeproj":
            return {
                "form": "ios", "studioForm": "ios", "workbench": "dev", "confidence": "high",
                "evidence": [child.name],
                "suggestedCommand": "xcodebuild -scheme Debug",
            }

    # React Native / Expo：package.json 依赖里声明。
    pkg_path = workdir / "package.json"
    if pkg_path.is_file():
        try:
            pkg = json.loads(pkg_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            pkg = None
        deps: dict[str, str] = {}
        if isinstance(pkg, dict):
            for section in ("dependencies", "devDependencies"):
                value = pkg.get(section)
                if isinstance(value, dict):
                    deps.update(value)
        if "react-native" in deps or "expo" in deps or "npx-expo" in deps:
            return {
                "form": "rn", "studioForm": "web", "workbench": "dev", "confidence": "high",
                "evidence": ["package.json"],
                "suggestedCommand": "npm run start",
            }
        evidence.append("package.json")

    return {
        "form": "web", "studioForm": "web", "workbench": "dev", "confidence": "low",
        "evidence": evidence,
        "suggestedCommand": "npm run dev",
    }


def toolchains() -> dict:
    """宿主机移动工具链可用性（只查可执行文件存在，不跑命令）。"""
    return {
        "flutter": shutil.which("flutter") is not None,
        "adb": shutil.which("adb") is not None,
        "xcodebuild": shutil.which("xcodebuild") is not None,
    }


def list_devices() -> dict:
    """合并 flutter devices / simctl / adb 的可用移动设备（去重）。

    返回 {"items": [{"id", "name", "platform": "android"|"ios", "type":
    "emulator"|"device"}], "toolchains": {...}}。工具链缺席 → 空列表 +
    toolchains 布尔（不抛错：前端展示引导安装）。子进程 argv 白名单、
    超时 DEVICE_TIMEOUT_SECONDS、无 shell。

    iOS 模拟器补充（2026-12-22 踩坑）：flutter devices 只认 booted 模拟器
    （flutter_tools 的 IOSSimulators 走 `simctl list devices booted`），
    本机 flutter 3.24 的 `flutter emulators` 对 iOS 又硬编码不列出——
    刚装完 runtime 设备全 Shutdown 时列表为空，前端误判「无设备」
    降级 Web 壳（浏览器）。这里用 `simctl list devices available --json`
    把未启动的模拟器也并入，预览启动时按需自动 boot。"""
    chains = toolchains()
    items: list[dict] = []
    seen: dict[str, dict] = {}

    # 三路并行发现（2026-12-23 修复「设备检测不到」：串行时 flutter devices
    # 实测 25s+ 必超时，接口整体拖到 10s，前端空态误导用户以为没有设备。
    # 并行后总耗时 = 最慢一路；flutter 侧超时就靠 adb/simctl 兜底）。
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=3) as ex:
        flutter_task = ex.submit(_run, ["flutter", "devices", "--machine"], FLUTTER_DEVICES_TIMEOUT_SECONDS) if chains["flutter"] else None
        simctl_task = ex.submit(_run, ["xcrun", "simctl", "list", "devices", "available", "--json"]) if chains["xcodebuild"] else None
        adb_task = ex.submit(_run, ["adb", "devices", "-l"]) if chains["adb"] else None

    flutter_out = flutter_task.result() if flutter_task else None
    simctl_out = simctl_task.result() if simctl_task else None
    adb_out = adb_task.result() if adb_task else None

    if flutter_out is not None:
        for dev in _parse_flutter_devices(flutter_out):
            seen[dev["id"]] = dev
    if simctl_out is not None:
        for dev in _parse_simctl_devices(simctl_out):
            seen.setdefault(dev["id"], dev)
    if adb_out is not None:
        for dev in _parse_adb_devices(adb_out):
            # 同一设备 adb 显示 emulator-5554，flutter 显示带 (emulator-5554) 尾注：
            # 按 id 精确或名称尾注对齐去重，保留 flutter 侧的友好名称。
            merged = False
            for existing in seen.values():
                if existing["id"] == dev["id"] or dev["id"] in existing.get("name", ""):
                    merged = True
                    if existing["platform"] == "unknown":
                        existing["platform"] = dev["platform"]
                    if not existing.get("state"):
                        existing["state"] = dev.get("state")
                    break
            if not merged:
                seen[dev["id"]] = dev
    # Android AVD 补充（对齐 iOS simctl 的「未启动也列出」语义）：adb 只见
    # 已启动的模拟器，AVD 关机时列表为空 → 前端无可选项无法预览。这里把
    # emulator -list-avds 的 AVD 名单并入（id = avd 名，state = Shutdown，
    # 预览启动时按需 headless 拉起）。同 AVD 已在线则跳过（adb 侧已有）。
    if chains["adb"]:
        online_avd_ids = {d["id"] for d in seen.values() if d.get("platform") == "android" and d.get("type") == "emulator"}
        for avd in _list_avds():
            if avd in online_avd_ids or any(
                d.get("platform") == "android" and avd in d.get("name", "") for d in seen.values()
            ):
                continue
            seen[avd] = {
                "id": avd,  # AVD 名即 id：start 按 AVD 名拉起
                "name": avd,
                "platform": "android",
                "type": "emulator",
                "state": "Shutdown",
            }
    items = list(seen.values())
    items.sort(key=lambda d: (0 if d["type"] == "emulator" else 1, d["name"]))
    return {"items": items, "toolchains": chains}


def _run(argv: list[str], timeout: float | None = None) -> str | None:
    """白名单子进程执行：失败/超时返回 None（设备发现是尽力而为）。"""
    try:
        proc = subprocess.run(
            argv,  # noqa: S603 — argv 白名单（flutter/adb 固定形态），无 shell 插值
            capture_output=True, timeout=timeout or DEVICE_TIMEOUT_SECONDS, check=False, text=True,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout or ""


def _parse_flutter_devices(payload: str | None) -> list[dict]:
    """flutter devices --machine 的 JSON 行解析（独立可测的纯函数）。

    输出形如 [{"id": ..., "name": ..., "targetPlatform": "android-arm64" |
    "ios" | "macos" | "web-javascript", "type": "emulator"|"device"|"..."}]。"""
    if not payload:
        return []
    try:
        data = json.loads(payload.strip().splitlines()[-1] if payload.strip().startswith("[") is False else payload)
    except ValueError:
        return []
    # 稳妥路径：逐行尝试（flutter 偶尔在 JSON 前打日志行）。
    if not isinstance(data, list):
        for line in payload.splitlines():
            line = line.strip()
            if not line.startswith("["):
                continue
            try:
                data = json.loads(line)
                break
            except ValueError:
                continue
    if not isinstance(data, list):
        return []
    out: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        dev_id = str(item.get("id") or "").strip()
        name = str(item.get("name") or "").strip()
        if not dev_id or not name:
            continue
        target = str(item.get("targetPlatform") or "")
        platform = "ios" if target.startswith("ios") else "android" if target.startswith("android") else "unknown"
        if platform == "unknown":
            continue  # macos/web 设备不属于移动预览
        dev_type = "emulator" if str(item.get("type") or "") == "emulator" else "device"
        out.append({"id": dev_id, "name": name, "platform": platform, "type": dev_type})
    return out


def _parse_simctl_devices(payload: str | None) -> list[dict]:
    """`xcrun simctl list devices available --json` 解析（纯函数）。

    输出形如 {"devices": {"com.apple.CoreSimulator.SimRuntime.iOS-17-2": [
    {"udid": ..., "name": ..., "isAvailable": true, "state": "Shutdown"|
    "Booted", "deviceTypeIdentifier": ...}]}}——只收 iOS runtime（watchOS/
    tvOS/runtime 版本号非 iOS 的跳过），Shutdown/Booted 都收（供上层按需
    boot），type 恒为 emulator。"""
    if not payload:
        return []
    try:
        data = json.loads(payload)
    except ValueError:
        return []
    devices = data.get("devices") if isinstance(data, dict) else None
    if not isinstance(devices, dict):
        return []
    out: list[dict] = []
    for runtime, entries in devices.items():
        if not isinstance(entries, list) or ".iOS-" not in str(runtime):
            continue
        for item in entries:
            if not isinstance(item, dict):
                continue
            dev_id = str(item.get("udid") or "").strip()
            name = str(item.get("name") or "").strip()
            if not dev_id or not name or not item.get("isAvailable"):
                continue
            state = str(item.get("state") or "")
            out.append({
                "id": dev_id,
                "name": name,
                "platform": "ios",
                "type": "emulator",
                "state": state,
            })
    return out


def _boot_simulator(udid: str) -> bool:
    """按需启动 iOS 模拟器（幂等：已 booted 时 simctl 返回 0 或报
    "already booted" 都算成功）。flutter run 不会自动 boot 关机状态的
    模拟器（设备发现只认 booted），启动预览前由平台引导。"""
    try:
        proc = subprocess.run(
            ["xcrun", "simctl", "boot", udid],  # noqa: S603 — argv 白名单
            capture_output=True, timeout=DEVICE_TIMEOUT_SECONDS, check=False, text=True,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False
    if proc.returncode == 0:
        return True
    combined = f"{proc.stderr or ''} {proc.stdout or ''}".lower()
    return "already booted" in combined or "state: booted" in combined


def _wait_simulator_ready(udid: str, timeout_seconds: float = 60.0) -> bool:
    """等模拟器 boot 完成（state 变 Booted 且 install 服务就绪）。

    背景：刚 boot 的设备立即可用是假象——首个 `simctl install` 可能被
    SIGTERM（服务未就绪，实测 2026-12-22：boot 后立刻装 app 退出码 -15，
    稍候重试即成功）。轮询 simctl bootstatus 到 0 为止。"""
    deadline = time.time() + timeout_seconds
    try:
        while time.time() < deadline:
            proc = subprocess.run(
                ["xcrun", "simctl", "bootstatus", udid, "-b"],  # noqa: S603 — argv 白名单
                capture_output=True, timeout=DEVICE_TIMEOUT_SECONDS, check=False, text=True,
            )
            if proc.returncode == 0:
                return True
            time.sleep(2)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False
    return False


def _parse_adb_devices(payload: str | None) -> list[dict]:
    """adb devices -l 输出解析（独立可测的纯函数）。

    行形态：`emulator-5554   device product:sdk_gphone64_arm64 model:sdk_gphone64_arm64 ...`；
    ` unauthorized` / ` offline` 状态行跳过（无法预览）。model: 缺失时用 transport id。"""
    if not payload:
        return []
    out: list[dict] = []
    for line in payload.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2 or parts[1] != "device":
            continue
        dev_id = parts[0]
        model = ""
        for token in parts[2:]:
            if token.startswith("model:"):
                model = token[len("model:"):].strip()
                break
        name = model or dev_id
        dev_type = "emulator" if dev_id.startswith("emulator-") or dev_id.startswith("host-") else "device"
        out.append({"id": dev_id, "name": name, "platform": "android", "type": dev_type, "state": "Booted"})
    return out


def _list_avds() -> list[str]:
    """本机 Android AVD 名单（`emulator -list-avds`，每行一个名字）。

    工具缺席/失败返回空（尽力而为——与设备发现同语义）。"""
    out = _run([_emulator_binary(), "-list-avds"], timeout=10)
    if not out:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def _emulator_binary() -> str:
    """emulator 二进制路径：优先 which，缺席退 SDK 标准位置（brew cask 安装
    的 commandlinetools 不在 PATH，uvicorn 子进程找不到——软链 adb 有，
    emulator 没有，这里显式兜底）。"""
    found = shutil.which("emulator")
    if found:
        return found
    candidates = [
        "/usr/local/share/android-commandlinetools/emulator/emulator",
        f"{Path.home()}/Library/Android/sdk/emulator/emulator",
    ]
    for c in candidates:
        if Path(c).is_file():
            return c
    return "emulator"


def _boot_android_emulator(avd_name: str) -> bool:
    """按需拉起 Android 模拟器（headless，预览镜像形态不需要窗口）。

    幂等：adb 已见 emulator-xxx 在线时直接成功（模拟器是用户手动开的）。
    拉起后等 sys.boot_completed=1（adb wait-for-device + getprop 轮询，
    冷启动 30-90s——软渲染机更慢，超时 120s 返回 False 让 start 报可读错。"""
    adb = shutil.which("adb")
    if not adb:
        return False
    # 已有在线模拟器（用户手动开的同 AVD）→ 视为成功
    try:
        proc = subprocess.run(["adb", "devices"], capture_output=True, timeout=8, check=False, text=True)  # noqa: S603
        for line in (proc.stdout or "").splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[0].startswith("emulator-") and parts[1] == "device":
                return True
    except (subprocess.TimeoutExpired, OSError):
        pass
    try:
        subprocess.Popen(
            [_emulator_binary(), "-avd", avd_name, "-no-window", "-no-audio", "-no-boot-anim", "-gpu", "swiftshader_indirect"],  # noqa: S603 — argv 白名单
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,  # 脱离进程组：后端重启不连带杀模拟器
        )
    except (FileNotFoundError, OSError):
        return False
    # 等 boot 完成
    deadline = time.time() + 120.0
    while time.time() < deadline:
        try:
            proc = subprocess.run(
                [adb, "shell", "getprop", "sys.boot_completed"],  # noqa: S603 — argv 白名单
                capture_output=True, timeout=8, check=False, text=True,
            )
            if proc.returncode == 0 and "1" in (proc.stdout or ""):
                return True
        except (subprocess.TimeoutExpired, OSError):
            pass
        time.sleep(3)
    return False

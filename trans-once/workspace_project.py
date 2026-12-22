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
from pathlib import Path

# 设备发现子进程的超时（秒）：工具不存在会 FileNotFoundError，慢也只是几秒。
DEVICE_TIMEOUT_SECONDS = 8.0

# form → Studio 形态（flutter 项目双端可预览，前端默认按 android 面板展示）。
FORM_TO_STUDIO_FORM = {"web": "web", "rn": "web", "flutter": "android", "android": "android", "ios": "ios"}


def detect_project_type(workdir: Path) -> dict:
    """识别工作目录的技术栈（顺序判定，命中即返回）。

    返回 {"form": "web"|"flutter"|"android"|"ios"|"rn",
          "studioForm": "web"|"android"|"ios",
          "confidence": "high"|"low",
          "evidence": [证据文件相对路径],
          "suggestedCommand": str}
    空目录/无法判定 → web + low（Studio 默认形态）。"""
    evidence: list[str] = []

    # Flutter：pubspec.yaml 声明 flutter 依赖（sdk: flutter 或 flutter 包名）。
    pubspec = workdir / "pubspec.yaml"
    if pubspec.is_file():
        try:
            text = pubspec.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        if "flutter:" in text or "sdk: flutter" in text:
            return {
                "form": "flutter", "studioForm": "android", "confidence": "high",
                "evidence": ["pubspec.yaml"],
                "suggestedCommand": "flutter run",
            }
        evidence.append("pubspec.yaml")

    # 原生 Android：任一 gradle 工程证据。
    for rel in ("gradlew", "settings.gradle", "settings.gradle.kts", "build.gradle", "build.gradle.kts"):
        if (workdir / rel).is_file():
            return {
                "form": "android", "studioForm": "android", "confidence": "high",
                "evidence": [rel],
                "suggestedCommand": "./gradlew installDebug",
            }
    if (workdir / "app" / "build.gradle").is_file() or (workdir / "app" / "build.gradle.kts").is_file():
        return {
            "form": "android", "studioForm": "android", "confidence": "high",
            "evidence": ["app/build.gradle"],
            "suggestedCommand": "./gradlew installDebug",
        }
    # AndroidManifest 顶层（无 gradle 的纯视图项目罕见，仍算证据）。
    if (workdir / "app" / "src" / "main" / "AndroidManifest.xml").is_file():
        return {
            "form": "android", "studioForm": "android", "confidence": "low",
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
                "form": "ios", "studioForm": "ios", "confidence": "high",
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
                "form": "rn", "studioForm": "web", "confidence": "high",
                "evidence": ["package.json"],
                "suggestedCommand": "npm run start",
            }
        evidence.append("package.json")

    return {
        "form": "web", "studioForm": "web", "confidence": "low",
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
    """合并 flutter devices 与 adb devices 的在线设备（去重）。

    返回 {"items": [{"id", "name", "platform": "android"|"ios", "type":
    "emulator"|"device"}], "toolchains": {...}}。工具链缺席 → 空列表 +
    toolchains 布尔（不抛错：前端展示引导安装）。子进程 argv 白名单、
    超时 DEVICE_TIMEOUT_SECONDS、无 shell。"""
    chains = toolchains()
    items: list[dict] = []
    seen: dict[str, dict] = {}

    if chains["flutter"]:
        for dev in _parse_flutter_devices(_run(["flutter", "devices", "--machine"])):
            seen[dev["id"]] = dev
    if chains["adb"]:
        for dev in _parse_adb_devices(_run(["adb", "devices", "-l"])):
            # 同一设备 adb 显示 emulator-5554，flutter 显示带 (emulator-5554) 尾注：
            # 按 id 精确或名称尾注对齐去重，保留 flutter 侧的友好名称。
            merged = False
            for existing in seen.values():
                if existing["id"] == dev["id"] or dev["id"] in existing.get("name", ""):
                    merged = True
                    if existing["platform"] == "unknown":
                        existing["platform"] = dev["platform"]
                    break
            if not merged:
                seen[dev["id"]] = dev
    items = list(seen.values())
    items.sort(key=lambda d: (0 if d["type"] == "emulator" else 1, d["name"]))
    return {"items": items, "toolchains": chains}


def _run(argv: list[str]) -> str | None:
    """白名单子进程执行：失败/超时返回 None（设备发现是尽力而为）。"""
    try:
        proc = subprocess.run(
            argv,  # noqa: S603 — argv 白名单（flutter/adb 固定形态），无 shell 插值
            capture_output=True, timeout=DEVICE_TIMEOUT_SECONDS, check=False, text=True,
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
        out.append({"id": dev_id, "name": name, "platform": "android", "type": dev_type})
    return out

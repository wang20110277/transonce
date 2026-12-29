"""Offline checks for the mobile workbench layer — no network, no database.

Covers what a wrong implementation would break silently in production:
project type detection across stacks (flutter / android / ios / rn / web),
device list parsing and merge dedup (flutter --machine JSON, adb -l lines,
offline/unauthorized filtering, transport-id alignment), workspace_mobile
process registry semantics (idempotent start, stop, pub get auto-close,
frame buffer), and the runserver intent routing to the mobile link.

Usage: python3 trans-once/tests/mobile_flow.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import workspace_project as wp  # noqa: E402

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


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="mobile-flow-"))

    # --- detect_project_type 全表 ------------------------------------------
    print("[detect_project_type: evidence-based routing]")

    flutter_dir = tmp / "flutter-app"
    flutter_dir.mkdir()
    (flutter_dir / "pubspec.yaml").write_text(
        "name: demo\nenvironment:\n  sdk: '>=3.0.0 <4.0.0'\ndependencies:\n  flutter:\n    sdk: flutter\n",
        encoding="utf-8",
    )
    info = wp.detect_project_type(flutter_dir)
    check("flutter pubspec detected as flutter", info["form"] == "flutter", str(info))
    check("flutter maps to android studio form", info["studioForm"] == "android")
    check("flutter confidence high", info["confidence"] == "high")
    check("flutter suggested command is flutter run", info["suggestedCommand"] == "flutter run")

    android_dir = tmp / "android-app"
    android_dir.mkdir()
    (android_dir / "gradlew").write_text("#!/bin/sh\n", encoding="utf-8")
    (android_dir / "settings.gradle").write_text("", encoding="utf-8")
    info = wp.detect_project_type(android_dir)
    check("gradlew detected as android", info["form"] == "android", str(info))
    check("android maps to android studio form", info["studioForm"] == "android")

    android_kts = tmp / "android-kts"
    android_kts.mkdir()
    (android_kts / "app").mkdir()
    (android_kts / "app" / "build.gradle.kts").write_text("", encoding="utf-8")
    info = wp.detect_project_type(android_kts)
    check("app/build.gradle.kts detected as android", info["form"] == "android", str(info))

    ios_dir = tmp / "ios-app"
    ios_dir.mkdir()
    (ios_dir / "Demo.xcodeproj").mkdir()
    info = wp.detect_project_type(ios_dir)
    check("xcodeproj detected as ios", info["form"] == "ios", str(info))
    check("ios maps to ios studio form", info["studioForm"] == "ios")

    rn_dir = tmp / "expo-app"
    rn_dir.mkdir()
    (rn_dir / "package.json").write_text('{"dependencies": {"expo": "~51.0.0"}}', encoding="utf-8")
    info = wp.detect_project_type(rn_dir)
    check("expo package detected as rn", info["form"] == "rn", str(info))
    check("rn maps to web studio form (v1)", info["studioForm"] == "web")

    web_dir = tmp / "web-app"
    web_dir.mkdir()
    (web_dir / "package.json").write_text('{"dependencies": {"vite": "^6.0.0"}}', encoding="utf-8")
    info = wp.detect_project_type(web_dir)
    check("vite package detected as web", info["form"] == "web", str(info))

    empty_dir = tmp / "empty"
    empty_dir.mkdir()
    info = wp.detect_project_type(empty_dir)
    check("empty dir falls back to web low confidence", info["form"] == "web" and info["confidence"] == "low", str(info))

    dart_only = tmp / "dart-only"
    dart_only.mkdir()
    (dart_only / "pubspec.yaml").write_text("name: pure_dart\n", encoding="utf-8")
    info = wp.detect_project_type(dart_only)
    check("pubspec without flutter dependency is not flutter", info["form"] != "flutter", str(info))

    # --- 工作台插件建议字段（插件化：识别结果 → 建议安装/切换的工作台） ------
    print("[detect_project_type: workbench suggestion]")

    godot_dir = tmp / "godot-app"
    godot_dir.mkdir()
    (godot_dir / "project.godot").write_text("config_version=5\n", encoding="utf-8")
    info = wp.detect_project_type(godot_dir)
    check("godot detected", info["form"] == "godot", str(info))
    check("godot suggests game workbench", info["workbench"] == "game", str(info))

    unity_dir = tmp / "unity-app"
    unity_dir.mkdir()
    (unity_dir / "ProjectSettings").mkdir()
    (unity_dir / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 2022.3.10f1\n", encoding="utf-8")
    info = wp.detect_project_type(unity_dir)
    check("unity detected", info["form"] == "unity", str(info))
    check("unity suggests game workbench", info["workbench"] == "game", str(info))

    unreal_dir = tmp / "unreal-app"
    unreal_dir.mkdir()
    (unreal_dir / "Demo.uproject").write_text("{}", encoding="utf-8")
    info = wp.detect_project_type(unreal_dir)
    check("unreal detected", info["form"] == "unreal", str(info))
    check("unreal suggests game workbench", info["workbench"] == "game", str(info))

    for label, d in (("flutter", flutter_dir), ("android", android_dir), ("ios", ios_dir), ("rn", rn_dir), ("web", web_dir), ("empty", empty_dir)):
        info = wp.detect_project_type(d)
        check(f"{label} suggests dev workbench", info.get("workbench") == "dev", str(info))

    # --- 设备解析纯函数 -----------------------------------------------------
    print("[device parsing: flutter --machine and adb -l]")

    flutter_json = """[
      {"id": "emulator-5554", "name": "sdk gphone64 arm64 (emulator-5554)", "targetPlatform": "android-arm64", "type": "emulator"},
      {"id": "00008030-001A2D3E4F5G6H7", "name": "林达的 iPhone", "targetPlatform": "ios", "type": "device"},
      {"id": "macos", "name": "MacBook Pro", "targetPlatform": "darwin-x64", "type": "device"},
      {"id": "chrome", "name": "Chrome", "targetPlatform": "web-javascript", "type": "device"}
    ]"""
    devs = wp._parse_flutter_devices(flutter_json)
    check("flutter parse keeps android emulator", any(d["id"] == "emulator-5554" and d["platform"] == "android" for d in devs), str(devs))
    check("flutter parse keeps ios device", any(d["platform"] == "ios" for d in devs), str(devs))
    check("flutter parse drops macos/web devices", all(d["platform"] in ("android", "ios") for d in devs), str(devs))
    check("flutter parse empty payload", wp._parse_flutter_devices(None) == [])
    check("flutter parse invalid json", wp._parse_flutter_devices("not json at all") == [])

    adb_out = """List of devices attached
emulator-5554   device product:sdk_gphone64_arm64 model:sdk_gphone64_arm64 device:emu64xa64
ABC123XYZ       device usb:1-1 product: Pixel 8 model: Pixel_8
DEV000          unauthorized
DEV001          offline
"""
    devs = wp._parse_adb_devices(adb_out)
    check("adb parse emulator with model", devs[0]["name"] == "sdk_gphone64_arm64" and devs[0]["type"] == "emulator", str(devs))
    check("adb parse physical device", any(d["id"] == "ABC123XYZ" and d["type"] == "device" for d in devs), str(devs))
    check("adb parse skips unauthorized/offline", len(devs) == 2, str(devs))
    check("adb parse empty payload", wp._parse_adb_devices(None) == [])

    # simctl 可用设备解析（含未 booted 的 iOS 模拟器——flutter devices 看不到它们）。
    simctl_json = """{
  "devices" : {
    "com.apple.CoreSimulator.SimRuntime.iOS-17-2" : [
      { "udid" : "117AB54D-2256-411B-A8A1-E0A6932B1D66", "name" : "TransGlass iPhone 14", "isAvailable" : true, "state" : "Shutdown" },
      { "udid" : "00A17264-F7D4-488E-ACD3-812A4668BD07", "name" : "iPhone SE", "isAvailable" : false, "state" : "Shutdown" },
      { "udid" : "FFDA4E24-496E-4FD7-8E11-820F8C1F93D5", "name" : "iPhone 15", "isAvailable" : true, "state" : "Booted" }
    ],
    "com.apple.CoreSimulator.SimRuntime.watchOS-10-1" : [
      { "udid" : "00000000-0000-0000-0000-000000000001", "name" : "Apple Watch", "isAvailable" : true, "state" : "Shutdown" }
    ]
  }
}"""
    devs = wp._parse_simctl_devices(simctl_json)
    ids = [d["id"] for d in devs]
    check("simctl parse keeps shutdown simulator", "117AB54D-2256-411B-A8A1-E0A6932B1D66" in ids, str(devs))
    check("simctl parse keeps booted simulator", "FFDA4E24-496E-4FD7-8E11-820F8C1F93D5" in ids, str(devs))
    check("simctl parse drops unavailable device", "00A17264-F7D4-488E-ACD3-812A4668BD07" not in ids, str(devs))
    check("simctl parse drops watchos runtime", all("watchos" not in str(d).lower() for d in devs) and len(devs) == 2, str(devs))
    check("simctl parse marks all as ios emulators", all(d["platform"] == "ios" and d["type"] == "emulator" for d in devs), str(devs))
    check("simctl parse empty payload", wp._parse_simctl_devices(None) == [])
    check("simctl parse invalid json", wp._parse_simctl_devices("junk") == [])

    # boot 幂等语义：already booted 的报错文本也算成功（模拟器已起时 simctl 返回非 0）。
    class _Proc:
        def __init__(self, rc, err):
            self.returncode = rc
            self.stderr = err
            self.stdout = ""

    with patch.object(wp.subprocess, "run", lambda argv, **kw: _Proc(0, "")):
        check("boot returns ok on rc 0", wp._boot_simulator("117AB54D") is True)
    with patch.object(wp.subprocess, "run", lambda argv, **kw: _Proc(149, "unable to boot device with state: already Booted")):
        check("boot returns ok when already booted", wp._boot_simulator("117AB54D") is True)
    with patch.object(wp.subprocess, "run", lambda argv, **kw: _Proc(1, "device not found")):
        check("boot fails on other errors", wp._boot_simulator("117AB54D") is False)

    # simctl 并入 list_devices：flutter 只见 booted 时，Shutdown 的也从 simctl 侧补进来。
    simctl_only = """{"devices": {"com.apple.CoreSimulator.SimRuntime.iOS-17-2": [
      {"udid": "117AB54D-2256-411B-A8A1-E0A6932B1D66", "name": "TransGlass iPhone 14", "isAvailable": true, "state": "Shutdown"}
    ]}}"""
    with patch.object(wp, "toolchains", lambda: {"flutter": True, "adb": False, "xcodebuild": True}), \
         patch.object(wp, "_run", lambda argv, timeout=None: "[]" if argv[0] == "flutter" else simctl_only):
        merged = wp.list_devices()
    ids = [d["id"] for d in merged["items"]]
    check("simctl complements flutter with shutdown simulators", "117AB54D-2256-411B-A8A1-E0A6932B1D66" in ids, str(merged))

    # 合并去重：flutter 侧 emulator-5554 + adb 侧同设备 → 一条。
    with patch.object(wp, "toolchains", lambda: {"flutter": True, "adb": True, "xcodebuild": False}), \
         patch.object(wp, "_run", lambda argv, timeout=None: flutter_json if argv[0] == "flutter" else adb_out):
        merged = wp.list_devices()
    ids = [d["id"] for d in merged["items"]]
    check("merge dedups emulator-5554 across flutter and adb", ids.count("emulator-5554") == 1, str(ids))
    check("merge keeps physical device from adb only", "ABC123XYZ" in ids, str(ids))
    check("merge drops non-mobile flutter entries", all(d["platform"] in ("android", "ios") for d in merged["items"]), str(merged))

    # 工具链缺席 → 空列表 + 布尔（不抛错）。
    with patch.object(wp, "toolchains", lambda: {"flutter": False, "adb": False, "xcodebuild": False}):
        empty = wp.list_devices()
    check("no toolchain yields empty items", empty["items"] == [], str(empty))
    check("no toolchain reports booleans", empty["toolchains"] == {"flutter": False, "adb": False, "xcodebuild": False})

    # --- workspace_mobile：注册表语义（mock 掉真实子进程） ------------------
    print("[workspace_mobile: registry semantics with fake subprocess]")
    import workspace_mobile as wm

    fl_dir = tmp / "flutter-run"
    fl_dir.mkdir()
    (fl_dir / "pubspec.yaml").write_text("name: demo\ndependencies:\n  flutter:\n    sdk: flutter\n", encoding="utf-8")
    (fl_dir / ".dart_tool").mkdir()
    (fl_dir / "pubspec.lock").write_text("{}", encoding="utf-8")

    class _FakeProc:
        pid = 424242
        returncode = None

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.returncode = -9

        stdout = iter([b"Launching lib/main.dart ...\n"])

    created: list[list[str]] = []

    def _fake_popen(argv, **kwargs):
        created.append(argv)
        return _FakeProc()

    # stop 链路会顺带关模拟器（adb emu kill / simctl shutdown）——测试环境
    # 无真设备，subprocess.run 拦截成空操作（记录调用断言形态）。
    emu_kills: list[list[str]] = []

    def _fake_run(argv, **kwargs):
        emu_kills.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, b"", b"")  # type: ignore[arg-type]

    with patch.object(wm.subprocess, "Popen", _fake_popen), \
         patch.object(wm.subprocess, "run", _fake_run), \
         patch.object(wm.shutil, "which", lambda name: f"/usr/local/bin/{name}" if name in ("flutter", "adb") else None), \
         patch.object(wp, "toolchains", lambda: {"flutter": True, "adb": False, "xcodebuild": False}):
        r1 = wm.start(fl_dir, "mirror", "emulator-5554")
        check("start returns starting for mirror mode", r1["status"] == "starting", str(r1))
        check("start argv targets the device", created[0][-1] == "emulator-5554" and created[0][0].endswith("flutter"), str(created))
        r2 = wm.start(fl_dir, "mirror", "emulator-5554")
        check("second start is idempotent (same pid)", r2["pid"] == r1["pid"] and len(created) == 1, f"{r1.get('pid')} vs {r2.get('pid')}")
        # 注入一帧 → running。
        with wm._process_lock:
            for entry in wm._processes.values():
                if entry["workdir"] == str(fl_dir):
                    entry["frame"] = b"\x89PNG fake frame"
                    entry["frames"] = 1
        r3 = wm.status(fl_dir)
        check("frame presence flips status to running", r3["status"] == "running", str(r3))
        frame = wm.latest_frame(fl_dir)
        check("latest_frame returns injected png", frame == b"\x89PNG fake frame")
        r4 = wm.stop(fl_dir)
        check("stop returns stopped", r4["status"] == "stopped")
        check("stop clears the entry", str(fl_dir) not in wm._processes)
        # stop 顺带关闭会话设备的模拟器（adb emu kill，防资源占用）。
        check("stop shuts down the session emulator", any(
            argv[:4] == ["adb", "-s", "emulator-5554", "emu"] and argv[4] == "kill" for argv in emu_kills
        ), str(emu_kills))
        r5 = wm.status(fl_dir)
        check("status after stop is stopped", r5["status"] == "stopped")

    # AVD 名形态（未启动模拟器的按需拉起）：boot 成功后翻译成 adb 设备 id。
    booted_avd: dict = {}

    def _fake_boot_android(avd):
        booted_avd["avd"] = avd
        return True

    def _fake_resolve():
        return "emulator-5556"

    with patch.object(wm.subprocess, "Popen", _fake_popen), \
         patch.object(wm.subprocess, "run", _fake_run), \
         patch.object(wm.shutil, "which", lambda name: f"/usr/local/bin/{name}" if name in ("flutter", "adb") else None), \
         patch.object(wp, "toolchains", lambda: {"flutter": True, "adb": True, "xcodebuild": False}), \
         patch.object(wp, "_boot_android_emulator", _fake_boot_android), \
         patch.object(wm, "_resolve_android_device_id", _fake_resolve):
        r = wm.start(fl_dir, "mirror", "TransGlass_Pixel")
        check("avd name triggers boot", booted_avd.get("avd") == "TransGlass_Pixel", str(booted_avd))
        check("start uses resolved adb device id", created[-1][-1] == "emulator-5556", str(created[-1]))
        wm.stop(fl_dir)

    # 非法输入：不支持的模式 / 非 flutter 项目。
    try:
        wm.start(fl_dir, "badmode")
        check("unsupported mode raises ValueError", False, "no raise")
    except ValueError as e:
        check("unsupported mode raises ValueError", "不支持" in str(e))

    plain = tmp / "plain-web"
    plain.mkdir()
    (plain / "package.json").write_text("{}", encoding="utf-8")
    try:
        wm.start(plain, "mirror")
        check("non-flutter dir raises ValueError", False, "no raise")
    except ValueError as e:
        check("non-flutter dir raises ValueError", "pubspec" in str(e))

    # 依赖缺口 → installing（.dart_tool 缺失场景）。
    pub_dir = tmp / "flutter-pubget"
    pub_dir.mkdir()
    (pub_dir / "pubspec.yaml").write_text("name: demo\ndependencies:\n  flutter:\n    sdk: flutter\n", encoding="utf-8")
    # pub get 也不能真跑：patch _run_pubget 为空操作。
    with patch.object(wm, "_run_pubget", lambda workdir: None):
        r = wm.start(pub_dir, "mirror", None)
    check("missing .dart_tool triggers installing", r["status"] == "installing", str(r))
    check("installing carries reason", bool(r.get("reason")))

    # 帧泵捕获函数：坏数据（非 PNG）丢弃。
    class _FakeRun:
        def __init__(self, rc, out):
            self.returncode = rc
            self.stdout = out

    with patch.object(wm.subprocess, "run", lambda argv, **kw: _FakeRun(0, b"error text not png")):
        check("screencap non-png output dropped", wm._screencap_adb("emulator-5554") is None)
    with patch.object(wm.subprocess, "run", lambda argv, **kw: _FakeRun(0, b"\x89PNG real frame")):
        check("screencap png output kept", wm._screencap_adb("emulator-5554") == b"\x89PNG real frame")
    with patch.object(wm.subprocess, "run", lambda argv, **kw: _FakeRun(1, b"")):
        check("screencap nonzero rc dropped", wm._screencap_adb("emulator-5554") is None)

    # --- tap 交互注入：几何换算 + 前置条件 ----------------------------------
    print("[tap: mirror interaction injection]")

    class _FakeProc2:
        def __init__(self, rc, out=""):
            self.returncode = rc
            self.stdout = out
            self.stderr = ""

    # _simulator_screen_bounds 解析 osascript 输出 "565, 113, 309, 670"。
    with patch.object(wm.subprocess, "run", lambda argv, **kw: _FakeProc2(0, "565, 113, 309, 670")):
        check("screen bounds parsed", wm._simulator_screen_bounds() == (565, 113, 309, 670), str(wm._simulator_screen_bounds()))
    with patch.object(wm.subprocess, "run", lambda argv, **kw: _FakeProc2(1)):
        check("screen bounds failure returns none", wm._simulator_screen_bounds() is None)
    with patch.object(wm.subprocess, "run", lambda argv, **kw: _FakeProc2(0, "junk")):
        check("screen bounds junk returns none", wm._simulator_screen_bounds() is None)

    # 镜像会话 + 相对坐标 → 绝对坐标换算 + tap 二进制被调。
    tap_calls: list[list[str]] = []
    fl_mirror = tmp / "flutter-mirror-tap"
    fl_mirror.mkdir()
    (fl_mirror / "pubspec.yaml").write_text("name: demo\ndependencies:\n  flutter:\n    sdk: flutter\n", encoding="utf-8")
    (fl_mirror / ".dart_tool").mkdir()
    (fl_mirror / "pubspec.lock").write_text("{}", encoding="utf-8")

    def _fake_tap_run(argv, **kw):
        tap_calls.append(argv)
        return _FakeProc2(0, "565, 113, 309, 670")

    import workspace_project as wproj
    with patch.object(wm.subprocess, "Popen", _fake_popen), \
         patch.object(wm.shutil, "which", lambda name: f"/usr/local/bin/{name}" if name == "flutter" else None), \
         patch.object(wm, "_simulator_screen_bounds", lambda: (565, 113, 309, 670)), \
         patch.object(wm.subprocess, "run", _fake_tap_run), \
         patch.object(wm, "_pump_frames", lambda entry: None), \
         patch.object(wm, "_consume_output", lambda entry: None), \
         patch.object(wproj, "_boot_simulator", lambda udid: True), \
         patch.object(wproj, "_wait_simulator_ready", lambda udid, timeout=60: True):
        wm.start(fl_mirror, "mirror", "117AB54D-2256-411B-A8A1-E0A6932B1D66")
        tap_calls.clear()  # boot 引导阶段的调用不计
        r = wm.tap(fl_mirror, 0.5, 0.5)
        check("tap returns ok with abs coords", r.get("ok") is True and r.get("x") == 719.5 and r.get("y") == 448.0, str(r))
        tap_bin_calls = [c for c in tap_calls if c and str(c[0]).endswith("/bin/tap")]
        check("tap invoked binary once", len(tap_bin_calls) == 1, str(tap_bin_calls))
        # 越界拒绝（会话活着）。
        try:
            wm.tap(fl_mirror, 1.5, 0.5)
            check("tap rejects out of range", False, "no raise")
        except ValueError as e:
            check("tap rejects out of range", "越界" in str(e))
        wm.stop(fl_mirror)
    # 无会话拒绝。
    empty_dir = tmp / "flutter-no-session"
    empty_dir.mkdir()
    try:
        wm.tap(empty_dir, 0.5, 0.5)
        check("tap requires running mirror session", False, "no raise")
    except ValueError as e:
        check("tap requires running mirror session", "镜像" in str(e))

    # Android 链路：adb input tap（后台注入、零弹窗）。
    def taps_args(argv: list[str]) -> list[str]:
        """取 adb input tap 的坐标参数（argv 尾两元素）。"""
        return [str(v) for v in argv[-2:]]

    fl_android = tmp / "flutter-android-tap"
    fl_android.mkdir()
    (fl_android / "pubspec.yaml").write_text("name: demo\ndependencies:\n  flutter:\n    sdk: flutter\n", encoding="utf-8")
    (fl_android / ".dart_tool").mkdir()
    (fl_android / "pubspec.lock").write_text("{}", encoding="utf-8")

    class _FakeAdbProc:
        def __init__(self, rc, out):
            self.returncode = rc
            self.stdout = out
            self.stderr = ""

    adb_calls: list[list[str]] = []

    def _fake_adb_run(argv, **kw):
        adb_calls.append(argv)
        if "wm" in argv and "size" in argv:
            return _FakeAdbProc(0, "Physical size: 1080x2400\n")
        if "emu" in argv and "kill" in argv:
            return _FakeAdbProc(0, "")  # stop 链路关模拟器：测试环境空操作
        return _FakeAdbProc(0, "")

    with patch.object(wm.subprocess, "Popen", _fake_popen), \
         patch.object(wm.shutil, "which", lambda name: f"/usr/local/bin/{name}" if name in ("flutter", "adb") else None), \
         patch.object(wm.subprocess, "run", _fake_adb_run), \
         patch.object(wm, "_pump_frames", lambda entry: None), \
         patch.object(wm, "_consume_output", lambda entry: None):
        wm.start(fl_android, "mirror", "emulator-5554")
        adb_calls.clear()
        r = wm.tap(fl_android, 0.5, 0.5)
        check("android tap returns ok with pixel coords", r.get("ok") is True and r.get("x") == 540 and r.get("y") == 1200, str(r))
        tap_cmds = [c for c in adb_calls if "input" in c and "tap" in c]
        check("android tap invoked adb input tap", len(tap_cmds) == 1 and taps_args(tap_cmds[0]) == ["540", "1200"], str(tap_cmds))
        wm.stop(fl_android)
    # 分辨率读取失败拒绝（先清模块级分辨率缓存——上一用例已缓存成功值）。
    wm._SCREEN_SIZE_CACHE.clear()
    with patch.object(wm.shutil, "which", lambda name: "/usr/local/bin/adb"), \
         patch.object(wm.subprocess, "Popen", _fake_popen), \
         patch.object(wm.subprocess, "run", lambda argv, **kw: _FakeAdbProc(1, "")), \
         patch.object(wm, "_pump_frames", lambda entry: None), \
         patch.object(wm, "_consume_output", lambda entry: None):
        wm.start(fl_android, "mirror", "emulator-5554")
        try:
            wm.tap(fl_android, 0.5, 0.5)
            check("android tap fails on wm size error", False, "no raise")
        except ValueError as e:
            check("android tap fails on wm size error", "分辨率" in str(e))
        wm.stop(fl_android)
    # adb 缺席拒绝。
    with patch.object(wm.shutil, "which", lambda name: "/usr/local/bin/flutter" if name == "flutter" else None), \
         patch.object(wm.subprocess, "Popen", _fake_popen), \
         patch.object(wm.subprocess, "run", lambda argv, **kw: _FakeAdbProc(0, "")), \
         patch.object(wm, "_pump_frames", lambda entry: None), \
         patch.object(wm, "_consume_output", lambda entry: None):
        wm.start(fl_android, "mirror", "emulator-5554")
        try:
            wm.tap(fl_android, 0.5, 0.5)
            check("android tap fails without adb", False, "no raise")
        except ValueError as e:
            check("android tap fails without adb", "adb" in str(e))
        wm.stop(fl_android)

    # --- runserver 意图路由（orchestration 联动） ---------------------------
    print("[runserver intent: routes to mobile link]")
    import orchestration as orch

    class _Ctx:
        tenant = {"id": "00000000-0000-0000-0000-000000000001"}
        user = {"id": "00000000-0000-0000-0000-000000000002"}

    events: list[tuple] = []

    def _fake_activity(ctx, type_, payload=None, **kw):
        events.append((type_, payload or {}))

    fl_root = tmp / "flutter-orch"
    fl_root.mkdir()
    (fl_root / "pubspec.yaml").write_text("name: demo\ndependencies:\n  flutter:\n    sdk: flutter\n", encoding="utf-8")
    (fl_root / ".dart_tool").mkdir()
    (fl_root / "pubspec.lock").write_text("{}", encoding="utf-8")

    fake_result = {
        "status": "starting", "mode": "mirror", "port": None, "pid": 1,
        "command": "flutter run", "ready": False, "returnCode": None,
        "logTail": None, "reason": None, "deviceId": "emulator-5554", "frames": 0,
    }

    with patch.object(orch.workspace_fs, "local_roots", lambda: [tmp]), \
         patch.object(orch, "log_activity", _fake_activity), \
         patch.object(wp, "list_devices", lambda: {
             "items": [{"id": "emulator-5554", "name": "Pixel 8 模拟器", "platform": "android", "type": "emulator"}],
             "toolchains": {"flutter": True, "adb": True, "xcodebuild": False},
         }), \
         patch.object(wm, "start", lambda base, mode, device: {**fake_result, "mode": mode, "deviceId": device}):
        reply, result = orch._handle_runserver(_Ctx(), "启动并预览", str(fl_root))
    check("flutter dir routes to mobilepreview kind", result.get("kind") == "mobilepreview", str(result))
    check("mobile start got mirror mode with device", result.get("mode") == "mirror" and result.get("deviceId") == "emulator-5554", str(result))
    check("mobile activity logged", any(e[0] == "workspace.mobile_preview_started_by_chat" for e in events))
    check("reply mentions the device", "Pixel 8 模拟器" in reply, reply)

    # 无设备 → L2 Web 壳。
    with patch.object(orch.workspace_fs, "local_roots", lambda: [tmp]), \
         patch.object(orch, "log_activity", _fake_activity), \
         patch.object(wp, "list_devices", lambda: {"items": [], "toolchains": {"flutter": True, "adb": False, "xcodebuild": False}}), \
         patch.object(wm, "start", lambda base, mode, device: {**fake_result, "mode": mode, "deviceId": device}):
        reply, result = orch._handle_runserver(_Ctx(), "启动并预览", str(fl_root))
    check("no device falls back to web shell (L2)", result.get("mode") == "web" and result.get("level") == "L2", str(result))
    check("L2 reply mentions web preview", "Web" in reply, reply)

    # 停止语义走移动链路。
    stopped_at: dict = {}

    def _fake_mstop(base):
        stopped_at["base"] = str(base)
        return {"status": "stopped", "mode": None, "port": None, "pid": None, "command": None, "ready": False, "returnCode": None, "logTail": None, "reason": None, "deviceId": None, "frames": 0}

    with patch.object(orch.workspace_fs, "local_roots", lambda: [tmp]), \
         patch.object(orch, "log_activity", _fake_activity), \
         patch.object(wm, "stop", _fake_mstop):
        reply, result = orch._handle_runserver(_Ctx(), "停掉服务器", str(fl_root))
    check("stop routes to mobile link", stopped_at.get("base") == os.path.realpath(fl_root), str(stopped_at))
    check("stop result kind mobilepreview stopped", result.get("kind") == "mobilepreview" and result.get("status") == "stopped")

    # Web 项目照旧走 dev server（不回退）。
    web_root = tmp / "web-orch"
    web_root.mkdir()
    (web_root / "package.json").write_text('{"dependencies": {"vite": "^6.0.0"}}', encoding="utf-8")
    dev_started: dict = {}

    def _fake_devstart(base, command):
        dev_started["base"] = str(base)
        dev_started["command"] = command
        return {"status": "starting", "port": None, "pid": 1, "command": command, "ready": False, "returnCode": None, "logTail": None}

    with patch.object(orch.workspace_fs, "local_roots", lambda: [tmp]), \
         patch.object(orch, "log_activity", _fake_activity), \
         patch("workspace_dev.start", _fake_devstart):
        reply, result = orch._handle_runserver(_Ctx(), "启动并预览", str(web_root))
    check("web dir still routes to devserver kind", result.get("kind") == "devserver", str(result))
    check("web dir starts npm run dev", dev_started.get("command") == "npm run dev")

    print()
    if failed:
        print(f"FAILED: {len(failed)} checks failed ({passed} passed)")
        for name in failed:
            print(f"  - {name}")
        return 1
    print(f"OK: all {passed} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""研发工作台 git 只读状态——porcelain v2 (-z) 解析，供文件树着色。

命令一律 argv 列表字面拼接（-C <root>，无 shell 插值）。任何失败
（非仓库 / 无 git / 超时）都降级为空状态，绝不抛错——着色是增强，
不是文件功能的前置条件。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

# 检测命令硬超时：git 卡死（大仓库 / 挂载抖动）不能拖垮请求。
GIT_TIMEOUT_SECONDS = 5


def git_status(root: Path) -> dict:
    """返回 {branch: str|None, entries: {相对路径: "staged"|"modified"|"untracked"}}。"""
    try:
        proc = subprocess.run(  # noqa: S603 — argv 字面列表，无插值
            ["git", "-C", str(root), "status", "--porcelain=v2", "-z", "--branch"],
            capture_output=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except Exception:  # noqa: BLE001 — 无 git / 超时：降级为空状态
        return {"branch": None, "entries": {}}
    if proc.returncode != 0:
        return {"branch": None, "entries": {}}
    return parse_porcelain_z(proc.stdout)


def parse_porcelain_z(payload: bytes) -> dict:
    """解析 porcelain v2 -z 输出。

    -z 模式下每条记录以 NUL 结尾；改名记录（"2 "）额外跟一段 NUL 结尾
    的原路径，必须吞掉否则后续记录错位。
    """
    result: dict = {"branch": None, "entries": {}}
    tokens = payload.split(b"\x00")
    i = 0
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if not token:
            continue
        if token.startswith(b"# branch.head "):
            head = token[len(b"# branch.head "):].decode("utf-8", errors="replace").strip()
            result["branch"] = head or "(detached)"
        elif token.startswith(b"? "):
            path = token[2:].decode("utf-8", errors="replace")
            result["entries"][path] = "untracked"
        elif token.startswith(b"1 "):
            # 1 <XY> <sub> <mH> <mI> <mW> <hH> <hI> <path> —— 9 字段，空格分隔，
            # 路径可能含空格，maxsplit 保余量。
            parts = token.split(b" ", 8)
            if len(parts) < 9:
                continue
            _classify(result, parts[1], parts[8])
        elif token.startswith(b"2 "):
            # 2 <XY> <sub> <mH> <mI> <mW> <hH> <hI> <score> <path>，且下一 token 是原路径。
            parts = token.split(b" ", 9)
            if len(parts) < 10:
                continue
            if i < len(tokens):
                i += 1  # 吞掉原路径 token
            _classify(result, parts[1], parts[9])
    return result


def _classify(result: dict, xy: bytes, raw_path: bytes) -> None:
    path = raw_path.decode("utf-8", errors="replace")
    if xy[:1] != b".":
        result["entries"][path] = "staged"
    elif xy[1:2] != b".":
        result["entries"][path] = "modified"

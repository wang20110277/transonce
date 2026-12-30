"""研发工作台文件层——纯函数，不含任何 HTTP / 租户语义。

职责（TRANS.md 迭代 2 前半）：
- 工作区根定位与惰性初始化（幂等 git init，失败不阻断）；
- 路径消毒：所有相对路径必须锚定在工作区根内，拒绝绝对路径、
  `..` / `.` / 空段 / 反斜杠 / 符号链接出根（多租户红线，路线图 D7）；
- 原子写（temp sibling + os.replace，失败清理残片）；
- 目录列表 / 截断读 / 条目新建/改名/删除（新建与改名单段名校验）。

纯本地定位（对话级工作目录）：workdir 是本机绝对路径，须落在
WORKSPACE_LOCAL_ROOTS 白名单（默认用户主目录）内；沙箱工作区
（tenants/{tid}/{uid}）继续保留用于远程/无 workdir 场景。

ValueError 是本模块对"非法输入"的唯一出口，由路由层转 400。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from datetime import datetime
from pathlib import Path

import config

# 单次读取的最大字节数；超出仅返回前 max_bytes 并置 truncated=True。
READ_MAX_BYTES = 256 * 1024
# 单次写入的最大字节数（读 256 KB、原型 256 KB、制品 2 GB 各有闸，手写亦设闸）。
WRITE_MAX_BYTES = 10 * 1024 * 1024


def local_roots() -> list[Path]:
    """本地工作台允许访问的根目录（白名单）。

    WORKSPACE_LOCAL_ROOTS 逗号分隔绝对路径；默认用户主目录。
    服务器部署时设为空列表可彻底关闭本地目录能力。"""
    raw = os.getenv("WORKSPACE_LOCAL_ROOTS")
    if raw is None or raw.strip() == "":
        return [Path.home()]
    return [Path(p.strip()).expanduser() for p in raw.split(",") if p.strip()]


def resolve_local_workdir(workdir: str | None) -> Path | None:
    """把对话工作目录（本机绝对路径）锚定到白名单内。

    返回锚定后的 Path；不在白名单内 / 不存在 / 非目录 → ValueError。"""
    if not workdir:
        return None
    if not os.path.isabs(workdir):
        raise ValueError("工作目录必须是绝对路径")
    real = Path(os.path.realpath(workdir))
    if not real.exists() or not real.is_dir():
        raise ValueError("工作目录不存在或不是目录")
    for allowed in local_roots():
        if real == allowed or real.is_relative_to(Path(os.path.realpath(allowed))):
            return real
    raise ValueError(f"工作目录不在允许范围内（{', '.join(str(r) for r in local_roots())}）")


def workspace_root(tenant_id: str, user_id: str) -> Path:
    """返回 (租户, 用户) 的沙箱工作区根，惰性创建并幂等初始化 git 仓库。

    根 = {AGENT_WORKDIR 或 trans-once/data/workspaces}/tenants/{tid}/{uid}。
    git init 失败（无 git / 磁盘满）只静默跳过——文件功能不依赖 git，
    着色端点对非仓库已有优雅降级。"""
    base = Path(config.AGENT_WORKDIR) if config.AGENT_WORKDIR else Path(__file__).resolve().parent / "data" / "workspaces"
    root = base / "tenants" / tenant_id / user_id
    root.mkdir(parents=True, exist_ok=True)
    _git_init_if_absent(root)
    return root


def _git_init_if_absent(root: Path) -> None:
    if (root / ".git").exists():
        return
    try:
        subprocess.run(  # noqa: S603 — argv 列表字面拼接，无 shell 插值
            ["git", "init", str(root)],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except Exception:  # noqa: BLE001 — git 不可用时文件功能照常，仅失去状态着色
        pass


def git_init(root: Path) -> bool:
    """显式初始化 git 仓库（工作台「初始化 git」按钮）。

    已是仓库 → False（幂等）；init 成功 → True；git 不可用/失败 → ValueError。"""
    if (root / ".git").exists():
        return False
    try:
        proc = subprocess.run(  # noqa: S603 — argv 字面列表拼接，无 shell 插值
            ["git", "init", str(root)],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001 — git 不可用/超时
        raise ValueError(f"git 初始化失败：{exc}") from exc
    if proc.returncode != 0:
        raise ValueError(f"git init 失败：{proc.stderr.decode(errors='replace')[:120]}")
    return True


def resolve_in_root(root: Path, rel_path: str) -> Path:
    """把用户提供的相对路径锚定在工作区根内；任何越界企图抛 ValueError。"""
    if "\\" in rel_path:
        raise ValueError("路径不允许包含反斜杠")
    if rel_path == "":
        return root
    parts = rel_path.split("/")
    for seg in parts:
        if seg == "":
            raise ValueError("路径包含空路径段")
        if seg in (".", ".."):
            raise ValueError("路径不允许包含 . 或 .. 段")
    candidate = root.joinpath(*parts)
    # 真实路径比对：中间任何符号链接指向根外都算越界。
    real_root = Path(os.path.realpath(root))
    real_candidate = Path(os.path.realpath(candidate))
    if not real_candidate.is_relative_to(real_root):
        raise ValueError("路径越出工作区根")
    return candidate


def assert_single_segment(name: str) -> None:
    """新建 / 改名的单段名校验：非空、无分隔符、无控制字符、首尾无空白。"""
    if not name or name in (".", ".."):
        raise ValueError("名称不能为空、. 或 ..")
    if "/" in name or "\\" in name:
        raise ValueError("名称不允许包含路径分隔符")
    if any(ord(c) < 32 for c in name):
        raise ValueError("名称不允许包含控制字符")
    if name != name.strip():
        raise ValueError("名称首尾不允许空白")


def list_dir(root: Path, rel_path: str = "") -> list[dict]:
    """列目录：目录优先、按名排序；返回前端树所需的最小字段集。"""
    target = resolve_in_root(root, rel_path)
    if not target.exists() or not target.is_dir():
        raise ValueError("目录不存在")
    entries = []
    for p in target.iterdir():
        is_dir = p.is_dir()
        entries.append(
            {
                "name": p.name,
                "type": "dir" if is_dir else "file",
                "size": 0 if is_dir else p.stat().st_size,
                "modified": datetime.fromtimestamp(p.stat().st_mtime).isoformat(),
            }
        )
    entries.sort(key=lambda e: (0 if e["type"] == "dir" else 1, e["name"]))
    return entries


def read_file(root: Path, rel_path: str, max_bytes: int = READ_MAX_BYTES) -> dict:
    """读文件；超过 max_bytes 只回前 max_bytes 并标 truncated，绝不整体读大文件。"""
    target = resolve_in_root(root, rel_path)
    if not target.exists():
        raise ValueError("文件不存在")
    if target.is_dir():
        raise ValueError("目标是目录，不是文件")
    size = target.stat().st_size
    with target.open("rb") as f:
        chunk = f.read(max_bytes)
    return {
        "content": chunk.decode("utf-8", errors="replace"),
        "size": size,
        "truncated": size > max_bytes,
    }


def write_file_atomic(root: Path, rel_path: str, content: str) -> dict:
    """原子写：temp sibling + os.replace；失败时清理残片，目标文件保持原样。

    结构性非法目标（目录当文件写、路径中段是文件）与超限一律 ValueError
    ——绝不以 OSError 漏成 500。"""
    target = resolve_in_root(root, rel_path)
    if target.exists() and target.is_dir():
        raise ValueError("目标是目录，不能按文件写入")
    payload = content.encode("utf-8")
    if len(payload) > WRITE_MAX_BYTES:
        raise ValueError(f"写入内容超过上限 {WRITE_MAX_BYTES // (1024 * 1024)} MiB")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(f"路径中存在非目录段：{exc}") from exc
    tmp = target.parent / f".{target.name}.tmp-{uuid.uuid4().hex[:8]}"
    try:
        with tmp.open("wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    return {"size": len(payload)}


def write_bytes_atomic(root: Path, rel_path: str, payload: bytes) -> int:
    """二进制原子写：temp sibling + os.replace；失败时目标文件保持原样。

    业务工作台专用（Office/PDF/图片等二进制格式）——write_file_atomic 是
    UTF-8 文本语义，二进制会损坏。超限/非法路径一律 ValueError。"""
    target = resolve_in_root(root, rel_path)
    if target.exists() and target.is_dir():
        raise ValueError("目标是目录，不能按文件写入")
    if len(payload) > WRITE_MAX_BYTES:
        raise ValueError(f"写入内容超过上限 {WRITE_MAX_BYTES // (1024 * 1024)} MiB")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(f"路径中存在非目录段：{exc}") from exc
    tmp = target.parent / f".{target.name}.tmp-{uuid.uuid4().hex[:8]}"
    try:
        with tmp.open("wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    return len(payload)


def create_entry(root: Path, parent: str, name: str, is_dir: bool) -> None:
    """在工作区内新建文件或目录；父目录必须已存在，重名冲突拒绝。"""
    assert_single_segment(name)
    parent_path = resolve_in_root(root, parent)
    if not parent_path.is_dir():
        raise ValueError("父目录不存在")
    target = parent_path / name
    if target.exists():
        raise ValueError("同名条目已存在")
    if is_dir:
        target.mkdir()
    else:
        target.touch()


def rename_entry(root: Path, rel_path: str, new_name: str) -> None:
    """条目改名（同目录单段名）；工作区根本身不可改名。

    名字没变（原样确认）→ 幂等成功，不误报「目标名称已存在」。"""
    if rel_path == "":
        raise ValueError("工作区根不可改名")
    assert_single_segment(new_name)
    target = resolve_in_root(root, rel_path)
    if not target.exists():
        raise ValueError("条目不存在")
    if target.name == new_name:
        return  # 未改名：视作确认成功
    new_path = target.parent / new_name
    if new_path.exists():
        raise ValueError("目标名称已存在")
    target.rename(new_path)


def move_entry(root: Path, rel_path: str, dest_dir: str) -> None:
    """移动条目到目标目录（文件树拖拽）。保持原名，仅换父目录。

    校验：目标必须是目录；不能移动到自己内部（父目录移动进子目录会
    造成树断裂）；目标下同名冲突拒绝；原地不动幂等成功。"""
    if rel_path == "":
        raise ValueError("工作区根不可移动")
    target = resolve_in_root(root, rel_path)
    if not target.exists():
        raise ValueError("条目不存在")
    dest = resolve_in_root(root, dest_dir)
    if not dest.is_dir():
        raise ValueError("目标不是目录")
    new_path = dest / target.name
    if new_path == target:
        return  # 原地（含目标就是当前父目录）：幂等成功
    # 防环/自移：目标目录在待移动目录内部或就是它本身 → 拒绝
    #（a 移到 a 或 a/b 会造成树断裂/无效操作）。
    if target.is_dir() and dest.is_relative_to(target):
        raise ValueError("不能移动到自身内部")
    if new_path.exists():
        raise ValueError("目标目录下已存在同名条目")
    target.rename(new_path)


def delete_entry(root: Path, rel_path: str) -> None:
    """删除条目（目录递归）；工作区根本身不可删除。"""
    if rel_path == "":
        raise ValueError("工作区根不可删除")
    target = resolve_in_root(root, rel_path)
    if not target.exists():
        raise ValueError("条目不存在")
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()

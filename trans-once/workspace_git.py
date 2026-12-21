"""研发工作台 git 状态与操作——porcelain v2 (-z) 解析 + 手动暂存/提交/推送。

命令一律 argv 列表字面拼接（-C <root>，无 shell 插值）。状态读取失败
（非仓库 / 无 git / 超时）降级为空状态，绝不抛错；**写操作**（stage/
commit/push）失败抛 ValueError（含 git 原始 stderr 摘要），由路由层
转 400——用户需要知道失败原因（凭证 / 无远端 / 冲突）。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

# 检测命令硬超时：git 卡死（大仓库 / 挂载抖动）不能拖垮请求。
GIT_TIMEOUT_SECONDS = 5
# 写操作超时：commit 通常瞬间，push 走网络需要更长时间。
GIT_WRITE_TIMEOUT_SECONDS = 120


def _run(root: Path, args: list[str], timeout: int = GIT_TIMEOUT_SECONDS) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 — argv 字面列表拼接，无 shell 插值
        ["git", "-C", str(root), *args],
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def git_status(root: Path) -> dict:
    """返回 {branch, entries: {路径: 状态}, letters: {路径: 字母码}}。

    entries 三分类不变（staged/modified/untracked）；letters 额外保留
    porcelain 的字母状态码（A=新增 M=修改 D=删除 R=改名 U=未跟踪），
    供前端渲染 VSCode 风格的彩色徽标。

    --untracked-files=all：未跟踪目录不折叠成一条 dir/ 记录，里面的文件
    逐个列出（VSCode 源代码管理面板同款行为）——否则目录里有文件也看不到。"""
    try:
        proc = _run(root, ["status", "--porcelain=v2", "-z", "--branch", "--untracked-files=all"])
    except Exception:  # noqa: BLE001 — 无 git / 超时：降级为空状态
        return {"branch": None, "entries": {}, "letters": {}}
    if proc.returncode != 0:
        return {"branch": None, "entries": {}, "letters": {}}
    return parse_porcelain_z(proc.stdout)


def parse_porcelain_z(payload: bytes) -> dict:
    """解析 porcelain v2 -z 输出。

    -z 模式下每条记录以 NUL 结尾；改名记录（"2 "）额外跟一段 NUL 结尾
    的原路径，必须吞掉否则后续记录错位。

    letters 字段：X（暂存侧）/Y（工作区侧）字母取「更显著」的一个——
    staged 侧非 "." 优先（用户刚暂存的动作最重要），否则取工作区侧；
    双方均为 M 时显示 M。例：A=新增、M=修改、D=删除、R=改名、U=未跟踪。
    """
    result: dict = {"branch": None, "entries": {}, "letters": {}}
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
            result["letters"][path] = "U"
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
    x, y = xy[:1].decode("utf-8", errors="replace"), xy[1:2].decode("utf-8", errors="replace")
    # 字母码：staged 侧优先（暂存动作最显著），否则工作区侧；'?'→'U'。
    letter = "U" if x == "?" else (x if x != "." else (y if y != "." else "M"))
    result["letters"][path] = letter
    if x != ".":
        result["entries"][path] = "staged"
    elif y != ".":
        result["entries"][path] = "modified"


def remote_url(root: Path) -> str | None:
    """origin 远端地址；无远端返回 None（推送按钮据此提示先配置 remote）。"""
    try:
        proc = _run(root, ["remote", "get-url", "origin"])
    except Exception:  # noqa: BLE001
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", errors="replace").strip() or None


def log(root: Path, limit: int = 50) -> list[dict]:
    """提交历史（GitPanel「历史」区）：hash/短hash/作者/时间/说明。

    非仓库/无提交 → 空列表（前端显示「暂无历史」），绝不抛错。"""
    if not (root / ".git").exists():
        return []
    # \x1f 字段分隔（值内含空格不炸）；%at = Unix 秒。
    fmt = "%H%x1f%h%x1f%an%x1f%at%x1f%s"
    try:
        proc = _run(root, ["log", f"--pretty=format:{fmt}", f"-n", str(limit)], timeout=10)
    except Exception:  # noqa: BLE001
        return []
    if proc.returncode != 0:
        return []
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    commits = []
    for line in out.splitlines():
        parts = line.split("\x1f")
        if len(parts) != 5:
            continue
        sha, short, author, ts, subject = parts
        commits.append({
            "hash": sha,
            "short": short,
            "author": author,
            "timestamp": int(ts) if ts.isdigit() else 0,
            "subject": subject,
        })
    return commits


def show_commit(root: Path, sha: str) -> dict:
    """单个提交的变更文件列表（GitPanel 历史条目点击展开）。

    返回 {files: [{status: A|M|D|R, path, oldPath?}]}；sha 非法/仓库无此
    提交抛 ValueError（转 400）。R 记录的原路径在 rename-from 段解析。"""
    if not (root / ".git").exists():
        raise ValueError("非 git 仓库")
    sha = _validate_sha(sha)
    try:
        proc = _run(root, ["show", "--name-status", "--pretty=format:", "-z", sha], timeout=10)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"git show 失败：{exc}") from exc
    if proc.returncode != 0:
        raise ValueError(_stderr_hint(proc))
    files = []
    tokens = proc.stdout.decode("utf-8", errors="replace").split("\x00")
    i = 0
    while i < len(tokens):
        token = tokens[i].strip()
        i += 1
        if not token:
            continue
        if token.startswith("R"):
            # -z 模式：R100 \0 old \0 new —— 状态后跟两个独立 token。
            old_path = tokens[i].strip() if i < len(tokens) else ""
            new_path = tokens[i + 1].strip() if i + 1 < len(tokens) else ""
            i += 2
            if new_path:
                files.append({"status": "R", "oldPath": old_path, "path": new_path})
        elif token[:1] in ("A", "M", "D", "C"):
            status = token[0]
            # 普通：M\0path（两 token）；偶发 M\tpath（单 token）。
            if "\t" in token:
                files.append({"status": status, "path": token.split("\t", 1)[1]})
            else:
                path = tokens[i].strip() if i < len(tokens) else ""
                i += 1
                if path:
                    files.append({"status": status, "path": path})
    return {"files": files}


def stage(root: Path, paths: list[str]) -> None:
    """暂存指定文件（git add --）；paths 为空 = 全部（git add -A）。"""
    if not (root / ".git").exists():
        raise ValueError("非 git 仓库，请先初始化")
    args = ["add", "--"] + paths if paths else ["add", "-A"]
    try:
        proc = _run(root, args)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"git add 失败：{exc}") from exc
    if proc.returncode != 0:
        raise ValueError(_stderr_hint(proc))


def unstage(root: Path, paths: list[str]) -> None:
    """取消暂存（git reset HEAD --）；保持工作区内容不变。"""
    if not (root / ".git").exists():
        raise ValueError("非 git 仓库，请先初始化")
    args = ["reset", "HEAD", "--"] + paths if paths else ["reset", "HEAD"]
    try:
        proc = _run(root, args)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"git reset 失败：{exc}") from exc
    if proc.returncode != 0:
        # 首提交前没有 HEAD，reset 退化为 rm --cached（仅清索引不动文件）。
        proc = _run(root, ["rm", "--cached", "-r", "--", *paths] if paths else ["rm", "--cached", "-r", "."])
        if proc.returncode != 0:
            raise ValueError(_stderr_hint(proc))


def commit(root: Path, message: str) -> str:
    """提交暂存区（-m，message 必填非空）；返回提交摘要。"""
    message = (message or "").strip()
    if not message:
        raise ValueError("请输入提交说明")
    if not (root / ".git").exists():
        raise ValueError("非 git 仓库，请先初始化")
    try:
        proc = _run(root, ["commit", "-m", message])
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"git commit 失败：{exc}") from exc
    if proc.returncode != 0:
        raise ValueError(_stderr_hint(proc))
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    first = out.splitlines()[0] if out else ""
    return first[:120] or "已提交"


def pull(root: Path) -> dict:
    """拉取远端并合并到当前分支（git pull --ff-only origin <branch>）。

    只接受快进合并——远端与本地的历史分叉时拒绝，绝不静默产生合并提交；
    用户需要先提交本地变更或手动处理冲突，git 原话透传（ValueError）。
    空仓库（无提交）/分离 HEAD / 无远端 / 无上游分支给出明确文案。
    返回 {output, fastForward, changed}: fastForward 标识本次是否真的前进
    （比较前后 HEAD），changed 列出被更新的文件（有 diff 时非空）。
    """
    if not (root / ".git").exists():
        raise ValueError("非 git 仓库，请先初始化")
    if remote_url(root) is None:
        raise ValueError("未配置 origin 远端，请先在终端执行 git remote add origin <url>")
    branch = git_status(root).get("branch")
    if not branch or branch == "(detached)":
        raise ValueError("当前处于分离 HEAD 状态，无法拉取")
    before = _head(root)
    # 先探测远端是否有该分支（无上游时 pull 会给含混的「no tracking
    # information」报错）；git ls-remote 快速失败且不改本地状态。
    try:
        ls = _run(root, ["ls-remote", "--heads", "origin", branch], timeout=GIT_WRITE_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"git ls-remote 失败（超时或网络不可达）：{exc}") from exc
    if ls.returncode != 0:
        raise ValueError(_stderr_hint(ls))
    if not ls.stdout.strip():
        raise ValueError(f"远端 origin 上没有分支 {branch}（先推送建立，或检查分支名）")
    try:
        proc = _run(root, ["pull", "--ff-only", "origin", branch], timeout=GIT_WRITE_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"git pull 失败（超时或网络不可达）：{exc}") from exc
    if proc.returncode != 0:
        # 冲突/分叉/工作区脏导致的拒绝：git 原话最有用，透传。
        raise ValueError(_stderr_hint(proc))
    after = _head(root)
    out = (proc.stdout + proc.stderr).decode("utf-8", errors="replace").strip()
    changed = _changed_files(root, before, after) if before and after and before != after else []
    return {
        "output": "\n".join(out.splitlines()[:6])[:300] or "已是最新",
        "fastForward": bool(before and after and before != after),
        "changed": changed,
    }


def _head(root: Path) -> str | None:
    """当前 HEAD 的完整 sha（无提交返回 None）。"""
    try:
        proc = _run(root, ["rev-parse", "HEAD"])
    except Exception:  # noqa: BLE001
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", errors="replace").strip() or None


def _changed_files(root: Path, before: str, after: str, limit: int = 200) -> list[str]:
    """两个提交之间被改动的文件（pull 后给用户看「更新了什么」）。"""
    try:
        proc = _run(root, ["diff", "--name-only", before, after], timeout=10)
    except Exception:  # noqa: BLE001
        return []
    if proc.returncode != 0:
        return []
    return [l.strip() for l in proc.stdout.decode("utf-8", errors="replace").splitlines()
            if l.strip()][:limit]


def push(root: Path) -> str:
    """推送当前分支到 origin（首次自动 -u 建立跟踪）；返回结果摘要。"""
    if not (root / ".git").exists():
        raise ValueError("非 git 仓库，请先初始化")
    if remote_url(root) is None:
        raise ValueError("未配置 origin 远端，请先在终端执行 git remote add origin <url>")
    branch = git_status(root).get("branch")
    if not branch or branch == "(detached)":
        raise ValueError("当前处于分离 HEAD 状态，无法推送")
    try:
        proc = _run(root, ["push", "-u", "origin", branch], timeout=GIT_WRITE_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"git push 失败（超时或网络不可达）：{exc}") from exc
    if proc.returncode != 0:
        raise ValueError(_stderr_hint(proc))
    out = (proc.stdout + proc.stderr).decode("utf-8", errors="replace").strip()
    # push 的进度信息在 stderr；取前几行做摘要。
    return "\n".join(out.splitlines()[:6])[:300] or "已推送"


def _stderr_hint(proc: subprocess.CompletedProcess) -> str:
    err = proc.stderr.decode("utf-8", errors="replace").strip()
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    detail = err or out or "未知错误"
    return detail[:200]


def _validate_sha(sha: str) -> str:
    """sha 形态校验（hex 4-40 位）——拼 argv 虽无注入面，仍挡脏输入。"""
    sha = (sha or "").strip()
    if not sha or len(sha) > 40 or any(c not in "0123456789abcdefABCDEF" for c in sha):
        raise ValueError("非法的提交标识")
    return sha


def commit_diff(root: Path, sha: str, path: str) -> dict:
    """单个提交中某文件的 unified diff（历史展开区点击文件）。

    diff-tree -p --root 兼容首提交；路径经 resolve_in_root 同款段校验
    （拒绝 .. / 绝对路径 / 反斜杠）。返回 {diff: str}；二进制文件返回
    提示文本。空 diff（路径不在该提交内）也返回空串由前端提示。"""
    if not (root / ".git").exists():
        raise ValueError("非 git 仓库")
    sha = _validate_sha(sha)
    # 路径段校验（与 workspace_fs.resolve_in_root 一致的规则，但不锚定
    # 磁盘——diff 针对的是提交对象，文件可能已不在工作区）。
    rel = (path or "").strip()
    if not rel or "\\" in rel or rel.startswith("/"):
        raise ValueError("非法的文件路径")
    for seg in rel.split("/"):
        if seg in ("", ".", ".."):
            raise ValueError("非法的文件路径")
    try:
        proc = _run(
            root,
            ["diff-tree", "-p", "--root", "--no-color", sha, "--", rel],
            timeout=10,
        )
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"git diff 失败：{exc}") from exc
    if proc.returncode != 0:
        raise ValueError(_stderr_hint(proc))
    out = proc.stdout.decode("utf-8", errors="replace")
    # diff-tree 首行是提交 sha（噪声）——从 diff --git 起保留。
    lines = out.splitlines()
    start = next((i for i, l in enumerate(lines) if l.startswith("diff --git")), 0)
    return {"diff": "\n".join(lines[start:]).strip()}


def worktree_diff(root: Path, path: str, staged: bool = False) -> dict:
    """工作区未提交改动的 unified diff（GitPanel 变更列表点击文件）。

    staged=True → 暂存区 vs HEAD（`git diff --cached`，含暂存的新增/删除）；
    staged=False → 工作区 vs 暂存区（`git diff`）；未跟踪文件 git diff 无输出，
    退化为 `git diff --no-index /dev/null <file>` 生成整文件新增 diff。

    `git diff` 有差异时 returncode==1 属正常，与 no-index 同，仅 returncode
    >1（真错误）转 ValueError。返回 {diff: str}；无差异返回空串。"""
    if not (root / ".git").exists():
        raise ValueError("非 git 仓库")
    rel = (path or "").strip()
    if not rel or "\\" in rel or rel.startswith("/"):
        raise ValueError("非法的文件路径")
    for seg in rel.split("/"):
        if seg in ("", ".", ".."):
            raise ValueError("非法的文件路径")
    try:
        if staged:
            proc = _run(root, ["diff", "--cached", "--no-color", "--", rel], timeout=10)
        else:
            tracked = _run(root, ["ls-files", "--error-unmatch", "--", rel], timeout=10)
            if tracked.returncode == 0:
                proc = _run(root, ["diff", "--no-color", "--", rel], timeout=10)
            else:
                # 未跟踪：与空文件比较，生成整文件新增 diff（no-index 有差异 exit 1）。
                proc = _run(
                    root,
                    ["diff", "--no-index", "--no-color", "--", "/dev/null", str(root / rel)],
                    timeout=10,
                )
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"git diff 失败：{exc}") from exc
    if proc.returncode not in (0, 1):
        raise ValueError(_stderr_hint(proc))
    out = proc.stdout.decode("utf-8", errors="replace")
    lines = out.splitlines()
    start = next((i for i, l in enumerate(lines) if l.startswith("diff --git")), 0)
    return {"diff": "\n".join(lines[start:]).strip()}


def range_diff(root: Path, sha_a: str, sha_b: str, path: str | None = None) -> dict:
    """任意两个提交之间的 unified diff（GitPanel 历史勾选 A/B 比较）。

    git diff-tree -p --root A B [-- path]：A 为基准（旧），B 为目标（新）；
    path 非空 = 文件级比较（GitPanel 文件历史里两两比较）。
    返回 {diff: str, a, b}；同一提交/无差异返回空 diff。"""
    if not (root / ".git").exists():
        raise ValueError("非 git 仓库")
    sha_a = _validate_sha(sha_a)
    sha_b = _validate_sha(sha_b)
    argv = ["diff-tree", "-p", "--root", "--no-color", sha_a, sha_b]
    if path:
        rel = path.strip()
        if not rel or "\\" in rel or rel.startswith("/"):
            raise ValueError("非法的文件路径")
        for seg in rel.split("/"):
            if seg in ("", ".", ".."):
                raise ValueError("非法的文件路径")
        argv += ["--", rel]
    try:
        proc = _run(
            root,
            argv,
            timeout=15,
        )
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"git diff 失败：{exc}") from exc
    if proc.returncode != 0:
        raise ValueError(_stderr_hint(proc))
    out = proc.stdout.decode("utf-8", errors="replace")
    lines = out.splitlines()
    # diff-tree 双提交形态无首行 sha 噪声，但防御性保留截取逻辑。
    start = next((i for i, l in enumerate(lines) if l.startswith("diff --git")), 0)
    return {"diff": "\n".join(lines[start:]).strip(), "a": sha_a, "b": sha_b}


def file_log(root: Path, path: str, limit: int = 50) -> list[dict]:
    """单个文件的提交历史（GitPanel 文件级视图）：--follow 跟踪改名。

    返回同 log() 的条目结构；路径校验同 commit_diff。非仓库/无历史 → 空列表。"""
    if not (root / ".git").exists():
        return []
    rel = (path or "").strip()
    if not rel or "\\" in rel or rel.startswith("/"):
        raise ValueError("非法的文件路径")
    for seg in rel.split("/"):
        if seg in ("", ".", ".."):
            raise ValueError("非法的文件路径")
    fmt = "%H%x1f%h%x1f%an%x1f%at%x1f%s"
    try:
        proc = _run(
            root,
            ["log", "--follow", f"--pretty=format:{fmt}", f"-n", str(limit), "--", rel],
            timeout=10,
        )
    except Exception:  # noqa: BLE001
        return []
    if proc.returncode != 0:
        return []
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    commits = []
    for line in out.splitlines():
        parts = line.split("\x1f")
        if len(parts) != 5:
            continue
        sha, short, author, ts, subject = parts
        commits.append({
            "hash": sha,
            "short": short,
            "author": author,
            "timestamp": int(ts) if ts.isdigit() else 0,
            "subject": subject,
        })
    return commits


def branches(root: Path) -> dict:
    """本地分支列表（GitPanel 分支选择器）。

    返回 {current, branches: [str]}；非仓库 → 空。含 detached 状态
    （HEAD 项由 status 解析，这里只列 refs/heads/ 下的真分支）。"""
    if not (root / ".git").exists():
        return {"current": None, "branches": []}
    try:
        proc = _run(root, ["branch", "--format=%(refname:short)"], timeout=5)
    except Exception:  # noqa: BLE001
        return {"current": None, "branches": []}
    if proc.returncode != 0:
        return {"current": None, "branches": []}
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    names = [l.strip() for l in out.splitlines() if l.strip()]
    return {"current": git_status(root).get("branch"), "branches": names}


def branch_create(root: Path, name: str, from_ref: str | None = None) -> None:
    """新建分支（默认从 HEAD）；单段名校验防路径注入（refs/heads/<name>）。"""
    if not (root / ".git").exists():
        raise ValueError("非 git 仓库")
    name = (name or "").strip()
    if not name or "/" in name or ".." in name or name.startswith("-") or any(ord(c) < 32 for c in name):
        raise ValueError("分支名不合法（不允许分隔符/点号串/控制字符）")
    argv = ["branch", name]
    if from_ref and from_ref.strip():
        argv.append(from_ref.strip())
    try:
        proc = _run(root, argv, timeout=10)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"git branch 失败：{exc}") from exc
    if proc.returncode != 0:
        raise ValueError(_stderr_hint(proc))


def branch_checkout(root: Path, name: str) -> None:
    """切换分支；本地未提交变更冲突时 git 会拒绝并透传原因。"""
    if not (root / ".git").exists():
        raise ValueError("非 git 仓库")
    name = (name or "").strip()
    if not name or name.startswith("-") or "/" in name and ".." in name:
        # 允许 feature/x 形态（分支可含单斜杠），只挡危险串。
        pass
    if not name or name.startswith("-"):
        raise ValueError("分支名不合法")
    try:
        proc = _run(root, ["checkout", name], timeout=15)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"git checkout 失败：{exc}") from exc
    if proc.returncode != 0:
        raise ValueError(_stderr_hint(proc))


def branch_delete(root: Path, name: str, force: bool = False) -> None:
    """删除本地分支（默认 -d：未合并的分支拒绝删除，force 用 -D）。"""
    if not (root / ".git").exists():
        raise ValueError("非 git 仓库")
    name = (name or "").strip()
    if not name or name.startswith("-") or ".." in name or any(ord(c) < 32 for c in name):
        raise ValueError("分支名不合法")
    current = git_status(root).get("branch")
    if name == current:
        raise ValueError("不能删除当前所在的分支")
    argv = ["branch", "-D" if force else "-d", name]
    try:
        proc = _run(root, argv, timeout=10)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"git branch 失败：{exc}") from exc
    if proc.returncode != 0:
        raise ValueError(_stderr_hint(proc))


def reset_to(root: Path, sha: str, mode: str = "soft") -> None:
    """提交记录回退：soft（默认，变更回到暂存区）/ mixed（回到工作区）/ hard（丢弃）。

    hard 会丢失该提交之后的全部工作区变更——前端必须二次确认。"""
    if not (root / ".git").exists():
        raise ValueError("非 git 仓库")
    sha = _validate_sha(sha)
    if mode not in ("soft", "mixed", "hard"):
        raise ValueError("mode 取 soft/mixed/hard")
    try:
        proc = _run(root, ["reset", f"--{mode}", sha], timeout=15)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"git reset 失败：{exc}") from exc
    if proc.returncode != 0:
        raise ValueError(_stderr_hint(proc))


def discard_changes(root: Path, paths: list[str]) -> None:
    """丢弃工作区变更（git checkout -- / clean）：未暂存的修改还原、未跟踪文件删除。

    staged 的内容不受影响（丢弃暂存走 unstage）。"""
    if not (root / ".git").exists():
        raise ValueError("非 git 仓库")
    # 校验路径段（与 workspace_fs 规则一致）。
    clean_paths = []
    for p in paths:
        rel = (p or "").strip()
        if not rel or "\\" in rel or rel.startswith("/"):
            raise ValueError("非法的文件路径")
        for seg in rel.split("/"):
            if seg in ("", ".", ".."):
                raise ValueError("非法的文件路径")
        clean_paths.append(rel)
    try:
        if clean_paths:
            # 已跟踪文件的修改还原 + 指定路径下的未跟踪文件删除。
            _run(root, ["checkout", "--", *clean_paths], timeout=10)
            _run(root, ["clean", "-fd", "--", *clean_paths], timeout=10)
        else:
            raise ValueError("未指定要丢弃的路径")
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"git checkout 失败：{exc}") from exc
